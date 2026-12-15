import json
import logging
import queue as _queue
import threading
import time

from db import get_db_node, get_favorites, get_ignored, upsert_node, get_all_node_notes
from hw_models import hw_model_name
from config import CONFIG, CONFIG_LOCK, save_config
from state import (
    connections, connections_lock,
    mt_last_heard, mt_last_heard_lock, mt_via_mqtt, mt_last_relay, mt_node_position,
    sse_clients, sse_lock, _sse_queue_last_ok,
)

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Value coercion
# ---------------------------------------------------------------------------

def _as_bool(value):
    """Coerce a request value to a bool, avoiding `bool("false") == True`.

    The UI sends real JSON booleans, but anything else talking to these endpoints
    (curl, Home Assistant, a script) may send the string "false" - which `bool()`
    happily turns into True. Sweep finding 2026-09-12. Shared by every route that
    reads a boolean from request JSON (moved here from routes/radio.py, EST-82).
    """
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


# ---------------------------------------------------------------------------
# SSE message ID counter (local to this module — only _next_msg_id uses it)
# ---------------------------------------------------------------------------

_msg_counter      = 0
_msg_counter_lock = threading.Lock()


def _next_msg_id():
    global _msg_counter
    with _msg_counter_lock:
        _msg_counter += 1
        return f"{int(time.time())}-{_msg_counter}"


_SSE_QUEUE_TTL = 600  # seconds before a persistently full queue is treated as a ghost

# Sentinel put into an evicted client's queue so its stream generator ends.
# Removing the queue alone left the HTTP response open: the browser saw a
# healthy connection, never reconnected, and stopped receiving anything.
SSE_CLOSE = object()

def push_to_sse(data):
    if isinstance(data, (dict, list)):
        data = json.dumps(data)
    now = time.time()
    with sse_lock:
        dead = []
        for q in sse_clients:
            try:
                q.put_nowait(data)
                _sse_queue_last_ok[id(q)] = now
            except _queue.Full:
                # Don't evict immediately — client may be momentarily slow.
                # Only evict if the queue has been unable to accept any event for a long time.
                if now - _sse_queue_last_ok.get(id(q), now) > _SSE_QUEUE_TTL:
                    dead.append(q)
            except Exception:
                dead.append(q)
        for q in dead:
            try:
                sse_clients.remove(q)
            except ValueError:
                pass
            _sse_queue_last_ok.pop(id(q), None)
            # Close the response instead of leaving a live-but-unfed stream.
            # The browser reconnects, and its onopen handler pulls stored rows.
            try:
                while True:
                    q.get_nowait()
            except _queue.Empty:
                pass
            try:
                q.put_nowait(SSE_CLOSE)
            except _queue.Full:
                pass


# ---------------------------------------------------------------------------
# Node / iface lookup helpers
# ---------------------------------------------------------------------------

def _radio_id_for_iface(interface):
    """Return the config radio_id for a given meshtastic interface object."""
    with connections_lock:
        for rid, state in connections.items():
            if state.get("iface") is interface:
                return rid
    return None


def mt_node_id_from_num(node_num):
    try:
        return f"!{int(node_num):08x}"
    except (TypeError, ValueError):
        return None


def get_fixed_node_position(node_id):
    if not node_id:
        return None
    with CONFIG_LOCK:
        pos = (CONFIG.get("fixed_node_positions") or {}).get(str(node_id))
        if not isinstance(pos, dict):
            return None
        try:
            lat = float(pos["lat"])
            lon = float(pos["lon"])
            alt = int(pos.get("alt", 0) or 0)
        except (KeyError, TypeError, ValueError):
            return None
    if lat < -90 or lat > 90 or lon < -180 or lon > 180:
        return None
    return {"lat": lat, "lon": lon, "alt": alt}


def remember_fixed_node_position(node_id, lat, lon, alt=0, precision_bits=None):
    if not node_id or lat is None or lon is None:
        return
    try:
        lat = float(lat)
        lon = float(lon)
        alt = int(alt or 0)
    except (TypeError, ValueError):
        return
    if lat < -90 or lat > 90 or lon < -180 or lon > 180:
        return
    changed = False
    with CONFIG_LOCK:
        positions = CONFIG.setdefault("fixed_node_positions", {})
        entry = {"lat": lat, "lon": lon, "alt": alt}
        if precision_bits is not None:
            try:
                entry["precision_bits"] = int(precision_bits)
            except (TypeError, ValueError):
                pass
        if positions.get(str(node_id)) != entry:
            positions[str(node_id)] = entry
            changed = True
    if changed:
        save_config()


def forget_fixed_node_position(node_id):
    if not node_id:
        return
    changed = False
    with CONFIG_LOCK:
        positions = CONFIG.get("fixed_node_positions") or {}
        if str(node_id) in positions:
            positions.pop(str(node_id), None)
            changed = True
    if changed:
        save_config()


def get_node_name(from_id):
    with connections_lock:
        for state in connections.values():
            iface = state.get("iface")
            if iface and iface.nodes:
                for node in iface.nodes.values():
                    if node.get("user", {}).get("id") == from_id:
                        u  = node["user"]
                        ln = u.get("longName")
                        sn = u.get("shortName")
                        return (
                            (ln if ln and ln != "null" else None)
                            or (sn if sn and sn != "null" else None)
                            or from_id
                        )
    row = get_db_node(from_id)
    if row:
        return row.get("long_name") or row.get("short_name") or from_id
    return from_id


def get_node_short_name(from_id):
    with connections_lock:
        for state in connections.values():
            iface = state.get("iface")
            if iface and iface.nodes:
                for node in iface.nodes.values():
                    if node.get("user", {}).get("id") == from_id:
                        sn = node["user"].get("shortName")
                        return sn if sn and sn != "null" else from_id
    row = get_db_node(from_id)
    if row:
        return row.get("short_name") or row.get("long_name") or from_id
    return from_id


def _node_ts(ts):
    if not ts:
        return 0
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return 0
    return max(0, ts)


def _format_last_heard(ts, now_ts=None):
    ts = _node_ts(ts)
    if not ts:
        return None
    now_ts = int(now_ts if now_ts is not None else time.time())
    delta = max(0, now_ts - ts)
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        return f"{delta // 3600}h ago"
    return f"{delta // 86400}d ago"


def get_node_data():
    result    = []
    favorites = get_favorites()
    ignored   = get_ignored()
    node_notes = get_all_node_notes()

    with connections_lock:
        items = list(connections.items())

    for node_id, state in items:
        iface      = state.get("iface")
        status     = state.get("status")
        node_name  = state.get("config", {}).get("name", node_id)

        if status != "connected" or iface is None:
            result.append({
                "radio_id": node_id, "radio_name": node_name,
                "radio_status": status, "id": None,
                "long_name": "-", "short_name": "-",
                "snr": None, "rssi": None, "battery": None,
                "last_heard": None, "last_heard_ts": 0,
                "hops_away": None, "latitude": None, "longitude": None,
                "is_local": False, "is_favorite": False,
            })
            continue

        try:
            nodes          = dict(iface.nodes or {})   # snapshot to avoid RuntimeError if deleted concurrently
            local_id       = getattr(iface, "myInfo", None)
            local_node_num = getattr(local_id, "my_node_num", None) if local_id else None
            host_now       = int(time.time())
            newest_node_ts = max((_node_ts(n.get("lastHeard")) for n in nodes.values()), default=0)
            # Some radios keep a nodeDB clock ahead of the host. For nodeDB-derived
            # "last seen", use that radio snapshot's newest timestamp as the clock
            # instead of making every future value look freshly heard on refresh.
            last_heard_now = newest_node_ts if newest_node_ts > host_now + 300 else host_now

            for node_num, node in nodes.items():
                user     = node.get("user", {})
                pos      = node.get("position", {})
                metrics  = node.get("deviceMetrics", {})
                snr      = node.get("snr")
                last_heard = _node_ts(node.get("lastHeard"))
                battery  = metrics.get("batteryLevel")
                lat      = pos.get("latitude")
                lon      = pos.get("longitude")

                is_local    = (node.get("num") == local_node_num)
                node_id_str = user.get("id") or node_num  # fall back to iface.nodes key if user.id is empty
                if is_local:
                    last_heard = host_now
                else:
                    with mt_last_heard_lock:
                        observed_last_heard = mt_last_heard.get((node_id, node_id_str)) or 0
                    if observed_last_heard:
                        last_heard = observed_last_heard
                        last_heard_now_for_node = host_now
                    else:
                        last_heard_now_for_node = last_heard_now

                last_seen_str = _format_last_heard(
                    last_heard,
                    host_now if is_local else last_heard_now_for_node,
                )

                # For the local node with fixed position: use cached coords to prevent
                # stale firmware broadcasts from overriding what the user set.
                if is_local:
                    cached_lat = state.get("fixed_lat")
                    cached_lon = state.get("fixed_lon")
                    if cached_lat is not None:
                        lat = cached_lat
                        lon = cached_lon
                    else:
                        try:
                            if iface.localNode.localConfig.position.fixed_position and lat is not None:
                                with connections_lock:
                                    if connections.get(node_id):
                                        connections[node_id]["fixed_lat"] = lat
                                        connections[node_id]["fixed_lon"] = lon
                        except Exception as e:
                            log.debug("[MT] could not cache the fixed position for %s: %r", node_id, e)

                fixed_override = get_fixed_node_position(node_id_str)
                if fixed_override:
                    lat = fixed_override["lat"]
                    lon = fixed_override["lon"]
                elif is_local:
                    try:
                        if iface.localNode.localConfig.position.fixed_position and lat is not None and lon is not None:
                            remember_fixed_node_position(node_id_str, lat, lon, pos.get("altitude", 0), pos.get("precisionBits"))
                    except Exception as e:
                        log.debug("[MT] could not remember the fixed position for %s: %r", node_id_str, e)

                fav_key = (node_id_str, node_id)
                legacy_key = (node_id_str, "")
                with mt_last_heard_lock:
                    via_mqtt = bool(mt_via_mqtt.get((node_id, node_id_str), False))
                    relay_node = mt_last_relay.get((node_id, node_id_str))
                    pos_info = mt_node_position.get((node_id, node_id_str)) or {}
                # Position source/movement from the raw-packet capture (Light B):
                # pos_source ∈ {"LOC_INTERNAL","LOC_EXTERNAL","LOC_MANUAL",""}
                # tells whether the shown position is a real fix or a fixed/user-set
                # one. pos_moved is true when the node's last raw position packet
                # differed from the previous one (trackers / moving nodes).
                pos_source = pos_info.get("source") or ""
                pos_moved = False
                if pos_info.get("lat") is not None and pos_info.get("prev_lat") is not None:
                    pos_moved = (abs(pos_info["lat"] - pos_info["prev_lat"]) > 1e-6
                                 or abs(pos_info["lon"] - pos_info["prev_lon"]) > 1e-6)
                node_entry = {
                    "radio_id":     node_id,    "radio_name":   node_name,
                    "radio_status": status,
                    "id":           node_id_str,
                    "node_num":     node.get("num"),
                    "long_name":    user.get("longName",  "Unknown"),
                    "short_name":   user.get("shortName", "?"),
                    "hw_model":     hw_model_name(user.get("hwModel")),
                    "role":         user.get("role"),
                    "snr":          snr,         "rssi":    node.get("rssi"),
                    "battery":      battery,
                    "last_heard":   last_seen_str,
                    "last_heard_ts": last_heard or 0,
                    "hops_away":    node.get("hopsAway", 0),
                    "latitude":     lat,         "longitude": lon,
                    "is_local":     is_local,
                    "is_favorite":  fav_key in favorites or legacy_key in favorites,
                    "is_ignored":   fav_key in ignored or legacy_key in ignored,
                    "via_mqtt":     via_mqtt,
                    # Last packet's relay byte (last byte of relaying node's
                    # number); None when direct / old firmware.
                    "relay_node":   relay_node,
                    "pos_source":   pos_source,
                    "pos_moved":    pos_moved,
                    "air_util":     metrics.get("airUtilTx"),
                    "ch_util":      metrics.get("channelUtilization"),
                    "notes":        node_notes.get(node_id_str, '{}'),
                }

                if node_id_str:
                    upsert_node(node_entry)

                # Ignored nodes stay in the list (is_ignored travels on the entry)
                # so they can be shown red + un-ignored. Blocking from map / messages
                # / counts is done client-side; dropping them here would hide them
                # from the Nodes tab entirely.
                result.append(node_entry)

        except Exception as e:
            log.warning(f"[{node_id}] Error reading nodes: {e}")
            with connections_lock:
                if connections.get(node_id, {}).get("status") == "connected":
                    log.warning(f"[{node_id}] Marking disconnected due to error.")
                    connections[node_id]["status"] = "disconnected"
                    connections[node_id]["iface"]  = None

    return result


def mt_channel_name(iface, index):
    """Display name of a Meshtastic channel on this interface, by index.

    Mirrors the naming the chat UI uses in /api/chat/channels (same fallbacks:
    the channel's own settings.name, else "Primary" for index 0, else "CH<index>"),
    so a message notification can show the channel name the way the MC side does.
    Never raises — a notification must not fail because a radio object is odd.
    """
    idx = 0 if index is None else index
    try:
        ln = getattr(iface, "localNode", None)
        for ch in (getattr(ln, "channels", None) or []):
            if getattr(ch, "index", None) != idx:
                continue
            settings = getattr(ch, "settings", None)
            name = (getattr(settings, "name", "") or "") if settings else ""
            if name:
                return name
            break
    except Exception as e:
        log.debug("[MT] channel-name lookup failed for index %s: %r", idx, e)
    return "Primary" if idx == 0 else f"CH{idx}"
