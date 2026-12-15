import base64
import json
import threading
import time
from urllib.parse import urlencode

from flask import Blueprint, jsonify, request
from pubsub import pub
from meshtastic.protobuf import mesh_pb2, portnums_pb2
from config import CONFIG, _valid_node_id
from db import get_db_nodes, get_position_history, get_prefs_db, get_traceroute_history, save_message, save_traceroute, delete_channel_messages, delete_mt_all_messages, set_node_note, get_mc_note, set_mc_note, get_all_mc_notes, get_favorites, get_ignored, load_neighbor_reports, NEIGHBOR_REPORT_MAX_AGE_SECS
from helpers import (
    _as_bool, _format_last_heard, _next_msg_id, _node_ts, _radio_id_for_iface,
    get_node_data, get_node_name, push_to_sse,
)
from hw_models import hw_model_name
from mesh import (
    get_any_iface, get_any_iface_with_id, get_iface_by_radio,
    resolve_node_name, _reconnect_disconnected,
)
from state import (
    chat_lock, chat_messages,
    connections, connections_lock,
    mt_last_heard, mt_last_heard_lock,
    pending_acks, pending_acks_lock,
    traceroute_lock,
    _tr_pending, _tr_pending_lock,
)
from routes.mc import _qr_svg
import logging
log = logging.getLogger(__name__)

bp = Blueprint('nodes', __name__)


def _clear_tr_pending_locked(cancel=False):
    """Clear the pending TR slot. Caller must hold _tr_pending_lock."""
    done = _tr_pending.get("done")
    result = _tr_pending.get("result")
    if cancel and isinstance(result, dict):
        result["_cancelled"] = True
    if cancel and done is not None:
        try:
            done.set()
        except Exception:
            pass
    _tr_pending.update({"node_id": None, "radio_id": None,
                        "done": None, "result": None,
                        "started_at": None, "timeout": 30,
                        "token": None, "cancelled": False})


def _release_tr_lock():
    try:
        traceroute_lock.release()
        return True
    except RuntimeError:
        return False


def _tr_state_snapshot_locked():
    """Return active TR timing state. Caller must hold _tr_pending_lock."""
    started_at = _tr_pending.get("started_at")
    timeout    = int(_tr_pending.get("timeout") or 30)
    done       = _tr_pending.get("done")
    active     = done is not None and not done.is_set()
    elapsed    = max(0, time.time() - started_at) if started_at else 0
    remaining  = max(0, int(timeout - elapsed)) if active else 0
    stale      = active and started_at is not None and elapsed >= timeout + 5
    return {
        "started_at": started_at,
        "timeout": timeout,
        "done": done,
        "active": active,
        "elapsed": elapsed,
        "remaining": remaining,
        "stale": stale,
        "node_id": _tr_pending.get("node_id"),
        "radio_id": _tr_pending.get("radio_id"),
    }


def _clear_stale_tr_if_needed():
    """Recover from a TR slot that outlived its request window."""
    cleared = False
    with _tr_pending_lock:
        snap = _tr_state_snapshot_locked()
        if snap["stale"]:
            _clear_tr_pending_locked(cancel=True)
            cleared = True
    if cleared:
        _release_tr_lock()
    return cleared


def _tr_hop_id(node_num):
    """Return a frontend node id for a TR hop, or None for broadcast/unknown sentinels."""
    try:
        n = int(node_num)
    except (TypeError, ValueError):
        return None
    if n in (0, 0xFFFFFFFF):
        return None
    return f"!{n:08x}"


def _tr_hop_name(node_num):
    hop_id = _tr_hop_id(node_num)
    if not hop_id:
        return "Unknown hop"
    name = resolve_node_name(int(node_num))
    if name == hop_id:
        return f"Unknown node ({hop_id})"
    return name


def _send_traceroute_probe(iface, node_id, hop_limit):
    """Send TR without Meshtastic's blocking waitForTraceRoute helper."""
    iface.sendData(
        mesh_pb2.RouteDiscovery(),
        destinationId=node_id,
        portNum=portnums_pb2.PortNum.TRACEROUTE_APP,
        wantResponse=True,
        onResponse=getattr(iface, "onResponseTraceRoute", None),
        channelIndex=0,
        hopLimit=hop_limit,
    )


@bp.route("/api/nodes")
def api_nodes():
    radio_id = request.args.get("radio_id")
    nodes = get_node_data()
    if radio_id:
        nodes = [n for n in nodes if n.get("radio_id") == radio_id]
    return jsonify(nodes)


@bp.route("/api/mt/neighbors")
def api_mt_neighbors():
    """Neighbor Info reports (S543 OM-MT2): read-only, fresh (<= 24 h) only.

    One report per (radio, reporter) — replaced by each newer report from the
    same node. `heard_by` is the reverse lookup: for each neighbour node id,
    the reporters whose current report lists it. Reports older than
    NEIGHBOR_REPORT_MAX_AGE_SECS (24 h) are dropped here and again in the UI.
    OM never sends a Neighbor Info request; this only shows what arrived.
    """
    now_ts = int(time.time())
    max_age = NEIGHBOR_REPORT_MAX_AGE_SECS
    stored = load_neighbor_reports(max_age_secs=max_age, now=now_ts)
    with connections_lock:
        radio_names = {
            rid: ((state.get("config") or {}).get("name") or rid)
            for rid, state in connections.items()
        }
    reports = []
    heard_by = {}
    for rep in stored:
        reporter_id = rep.get("reporter_id")
        reporter_name = get_node_name(reporter_id) if reporter_id else reporter_id
        radio_id = rep.get("radio_id")
        received_ts = int(rep.get("received_ts") or 0)
        age_secs = max(0, now_ts - received_ts)
        neighbors = []
        for nb in rep.get("neighbors") or []:
            if not isinstance(nb, dict):
                continue
            nid = nb.get("node_id")
            if not nid:
                continue
            name = get_node_name(nid) or nid
            neighbors.append({
                "node_id": nid,
                "name": name,
                "snr": nb.get("snr"),
                "last_rx_time": nb.get("last_rx_time"),
                "node_broadcast_interval_secs": nb.get("node_broadcast_interval_secs"),
            })
            heard_by.setdefault(nid, []).append({
                "radio_id": radio_id,
                "reporter_id": reporter_id,
                "reporter_name": reporter_name,
                "snr": nb.get("snr"),
                "received_ts": received_ts,
                "age_secs": age_secs,
            })
        reports.append({
            "radio_id": radio_id,
            "radio_name": radio_names.get(radio_id, radio_id),
            "reporter_id": reporter_id,
            "reporter_num": rep.get("reporter_num"),
            "reporter_name": reporter_name,
            "last_sent_by_id": rep.get("last_sent_by_id"),
            "broadcast_interval_secs": rep.get("broadcast_interval_secs"),
            "received_ts": received_ts,
            "age_secs": age_secs,
            "neighbors": neighbors,
        })
    return jsonify({
        "max_age_secs": max_age,
        "now": now_ts,
        "reports": reports,
        "heard_by": heard_by,
    })


def _node_user_pubkey_hex(user):
    pubkey = (user or {}).get("publicKey")
    if isinstance(pubkey, (bytes, bytearray)):
        return bytes(pubkey).hex()
    if isinstance(pubkey, str):
        raw = pubkey.removeprefix("base64:")
        compact = raw.replace(":", "").replace(" ", "")
        if compact and len(compact) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in compact):
            return compact.lower()
        try:
            padded = raw + ("=" * (-len(raw) % 4))
            return base64.b64decode(padded, validate=True).hex()
        except Exception:
            return pubkey
    return ""


def _find_live_mt_node(node_id, radio_id=None):
    """Return a live node snapshot and its radio metadata."""
    with connections_lock:
        items = list(connections.items())
    for rid, state in items:
        if radio_id and rid != radio_id:
            continue
        iface = state.get("iface")
        nodes = dict(getattr(iface, "nodes", None) or {}) if iface else {}
        for key, node in nodes.items():
            user = (node or {}).get("user", {}) or {}
            candidates = {str(key), str(user.get("id") or "")}
            node_num = (node or {}).get("num")
            if node_num is not None:
                try:
                    candidates.add(f"!{int(node_num):08x}")
                except (TypeError, ValueError):
                    candidates.add(str(node_num))
            if node_id in candidates:
                return rid, state, dict(node or {})
    return None, None, None


def _mt_node_share_details(node_id, radio_id, state, node):
    user = (node or {}).get("user", {}) or {}
    pos = (node or {}).get("position", {}) or {}
    metrics = (node or {}).get("deviceMetrics", {}) or {}
    node_num = (node or {}).get("num")
    resolved_id = user.get("id") or node_id
    return {
        "network": "Meshtastic",
        "name": user.get("longName") or "",
        "short_name": user.get("shortName") or "",
        "node_id": resolved_id,
        "node_num": node_num,
        "public_key_hex": _node_user_pubkey_hex(user),
        "hardware": hw_model_name(user.get("hwModel")),
        "role": user.get("role"),
        "radio_id": radio_id,
        "radio_name": (state or {}).get("config", {}).get("name", radio_id),
        "snr": (node or {}).get("snr"),
        "rssi": (node or {}).get("rssi"),
        "hops_away": (node or {}).get("hopsAway"),
        "battery": metrics.get("batteryLevel"),
        "voltage": metrics.get("voltage"),
        "channel_util": metrics.get("channelUtilization"),
        "air_util_tx": metrics.get("airUtilTx"),
        "latitude": pos.get("latitude"),
        "longitude": pos.get("longitude"),
        "altitude": pos.get("altitude"),
        "last_heard_ts": _node_ts((node or {}).get("lastHeard")),
    }


def _mt_contact_share_uri(details):
    params = {
        "v": "1",
        "id": details.get("node_id") or "",
        "num": "" if details.get("node_num") is None else str(details.get("node_num")),
        "pk": details.get("public_key_hex") or "",
        "name": details.get("name") or "",
        "short": details.get("short_name") or "",
        "hw": details.get("hardware") or "",
    }
    return "overmesh://mt/contact?" + urlencode({k: v for k, v in params.items() if v})


@bp.route("/api/nodes/<node_id>/share")
def api_mt_node_share(node_id):
    if not _valid_node_id(node_id):
        return jsonify({"error": "Invalid node ID"}), 400
    radio_id = request.args.get("radio_id") or None
    rid, state, node = _find_live_mt_node(node_id, radio_id)
    if not node:
        return jsonify({"error": "Node not found in connected MT radios"}), 404
    details = _mt_node_share_details(node_id, rid, state, node)
    uri = _mt_contact_share_uri(details)
    try:
        qr_svg = _qr_svg(uri)
    except Exception as e:
        return jsonify({"error": f"QR generation failed: {e}", "details": details, "uri": uri}), 500
    return jsonify({
        "ok": True,
        "uri": uri,
        "qr_svg": qr_svg,
        "details": details,
        "json": json.dumps(details, separators=(",", ":"), sort_keys=True),
    })


@bp.route("/api/debug/patch_pubkey/<node_hex>", methods=["POST"])
def api_debug_patch_pubkey(node_hex):
    """Inject/update a node's publicKey in both iface.nodes and iface.nodesByNum."""
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return jsonify({"error": "Debug endpoints are localhost-only"}), 403
    import base64
    data = request.get_json(silent=True) or {}
    pubkey_b64 = data.get("publicKey", "")
    node_num = data.get("node_num")  # integer node number
    try:
        pubkey_bytes = base64.b64decode(pubkey_b64)
    except Exception:
        return jsonify({"error": "Invalid base64 publicKey"}), 400
    patched = 0
    with connections_lock:
        for state in connections.values():
            iface = state.get("iface")
            if not iface:
                continue
            if iface.nodes is not None:
                if node_hex not in iface.nodes:
                    iface.nodes[node_hex] = {"num": node_num, "user": {"id": node_hex}}
                iface.nodes[node_hex].setdefault("user", {})["publicKey"] = pubkey_bytes
            if node_num and hasattr(iface, "nodesByNum") and iface.nodesByNum is not None:
                if node_num not in iface.nodesByNum:
                    iface.nodesByNum[node_num] = iface.nodes.get(node_hex, {"num": node_num, "user": {"id": node_hex}})
                iface.nodesByNum[node_num].setdefault("user", {})["publicKey"] = pubkey_bytes
            patched += 1
    if patched:
        return jsonify({"ok": True, "node": node_hex, "node_num": node_num, "patched_radios": patched})
    return jsonify({"error": "No iface available"}), 503


@bp.route("/api/debug/node_keys")
def api_debug_node_keys():
    """List all keys in iface.nodes — to find the right key format."""
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return jsonify({"error": "Debug endpoints are localhost-only"}), 403
    with connections_lock:
        for state in connections.values():
            iface = state.get("iface")
            if iface and iface.nodes:
                return jsonify(list(iface.nodes.keys()))
    return jsonify([])


@bp.route("/api/debug/raw_node/<node_hex>")
def api_debug_raw_node(node_hex):
    """Dump raw iface.nodes entry for a node — for debugging PKI key exchange."""
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return jsonify({"error": "Debug endpoints are localhost-only"}), 403
    with connections_lock:
        for state in connections.values():
            iface = state.get("iface")
            if iface and iface.nodes:
                node = iface.nodes.get(node_hex)
                if node:
                    # publicKey is bytes, convert to hex string for display
                    raw = dict(node)
                    user = dict(raw.get("user", {}))
                    if "publicKey" in user and isinstance(user["publicKey"], (bytes, bytearray)):
                        user["publicKey"] = user["publicKey"].hex()
                    raw["user"] = user
                    return jsonify(raw)
    return jsonify({"error": "node not found"}), 404


@bp.route("/api/status")
def api_status():
    with connections_lock:
        status = {
            nid: {
                "status": s["status"],
                "status_ts": s.get("status_ts"),
                "name": s["config"]["name"],
                "enabled": s["config"].get("enabled", True),
            }
            for nid, s in connections.items()
        }
    return jsonify(status)


@bp.route("/api/db/nodes")
def api_db_nodes():
    sort_by      = request.args.get("sort", "last_seen")
    sort_dir     = request.args.get("dir", "desc")
    fav_first    = request.args.get("fav_first", "1") == "1"
    show_ignored = request.args.get("show_ignored", "0") == "1"
    return jsonify(get_db_nodes(sort_by, sort_dir, fav_first, show_ignored))


@bp.route("/api/db/radio/<radio_id>/nodes/reset", methods=["POST"])
def api_db_radio_nodes_reset(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 404

    removed_db = 0
    removed_live = 0

    with get_prefs_db() as conn:
        cur = conn.execute(
            "DELETE FROM nodes WHERE radio_id=? AND COALESCE(is_local, 0)=0",
            (radio_id,),
        )
        removed_db = cur.rowcount or 0

    local_info = getattr(iface, "myInfo", None)
    local_node_num = getattr(local_info, "my_node_num", None) if local_info else None

    with connections_lock:
        state = connections.get(radio_id, {})
        iface = state.get("iface")
        if iface:
            nodes = getattr(iface, "nodes", None) or {}
            nodes_by_num = getattr(iface, "nodesByNum", None) or {}

            for key, node in list(nodes.items()):
                if (node or {}).get("num") == local_node_num:
                    continue
                nodes.pop(key, None)
                removed_live += 1

            for num, node in list(nodes_by_num.items()):
                if (node or {}).get("num") == local_node_num:
                    continue
                nodes_by_num.pop(num, None)

    return jsonify({"ok": True, "removed_db": removed_db, "removed_live": removed_live})


def _collect_stale_nodes(cutoff):
    """List nodes across all connected radios not heard from since <cutoff>
    (epoch seconds). Never includes the local node or favorites, and skips nodes
    whose last-heard time is unknown. Returns descriptor dicts (oldest first)."""
    favorites = get_favorites()
    now = int(time.time())
    stale = []
    with connections_lock:
        items = list(connections.items())
    for radio_id, state in items:
        iface = state.get("iface")
        if not iface:
            continue
        radio_name = state.get("config", {}).get("name", radio_id)
        local_info = getattr(iface, "myInfo", None)
        local_node_num = getattr(local_info, "my_node_num", None) if local_info else None
        for node_key, node in list((getattr(iface, "nodes", None) or {}).items()):
            if not node:
                continue
            node_num = node.get("num")
            if local_node_num is not None and node_num == local_node_num:
                continue  # never the local node
            user = node.get("user") or {}
            node_id_str = user.get("id") or node_key
            if (node_id_str, radio_id) in favorites or (node_id_str, "") in favorites:
                continue  # never favorites
            # Effective last-heard, mirroring get_node_data(): prefer an observed
            # live-packet timestamp, else the nodeDB lastHeard.
            last_heard = _node_ts(node.get("lastHeard"))
            with mt_last_heard_lock:
                observed = mt_last_heard.get((radio_id, node_id_str)) or 0
            if observed:
                last_heard = observed
            if not last_heard:
                continue  # unknown last-heard -> leave it, don't delete blindly
            if last_heard < cutoff:
                stale.append({
                    "id": node_id_str,
                    "radio_id": radio_id,
                    "radio_name": radio_name,
                    "long_name": user.get("longName") or "Unknown",
                    "short_name": user.get("shortName") or "?",
                    "last_heard_ts": last_heard,
                    "last_heard": _format_last_heard(last_heard, now),
                    "network": "mt",
                })
    stale.sort(key=lambda n: n["last_heard_ts"])  # oldest first
    return stale


def _parse_cleanup_days(data):
    """Returns (cutoff_epoch, days, None) or (None, None, error_response)."""
    try:
        days = float(data.get("days"))
    except (TypeError, ValueError):
        return None, None, (jsonify({"error": "Enter a number of days"}), 400)
    if days <= 0:
        return None, None, (jsonify({"error": "Days must be greater than 0"}), 400)
    cutoff = int(time.time()) - int(days * 86400)
    return cutoff, days, None


@bp.route("/api/db/nodes/cleanup/preview", methods=["POST"])
def api_db_nodes_cleanup_preview():
    """List the nodes a cleanup would remove for the given <days>, WITHOUT
    deleting anything. Powers the selectable confirm modal."""
    data = request.get_json(silent=True) or {}
    cutoff, days, err = _parse_cleanup_days(data)
    if err:
        return err
    return jsonify({"ok": True, "days": days, "nodes": _collect_stale_nodes(cutoff)})


@bp.route("/api/db/nodes/cleanup", methods=["POST"])
def api_db_nodes_cleanup():
    """Delete the explicit list of nodes chosen in the cleanup modal. Each entry
    is {id, radio_id}. The local node and favorites are refused even if listed.
    Each node is evicted from the live nodeDB, purged from the radio's flash
    nodeDB, and its OverMesh DB cache row removed — mirroring the single-node
    delete so it actually leaves the list."""
    data = request.get_json(silent=True) or {}
    requested = data.get("nodes")
    if not isinstance(requested, list) or not requested:
        return jsonify({"error": "No nodes selected"}), 400

    favorites = get_favorites()
    ignored = get_ignored()
    # Group requested ids by radio so we look up each iface once.
    by_radio = {}
    for item in requested:
        if not isinstance(item, dict):
            continue
        nid = item.get("id")
        rid = item.get("radio_id")
        if nid and rid:
            by_radio.setdefault(rid, set()).add(nid)

    removed = 0
    for radio_id, ids in by_radio.items():
        with connections_lock:
            state = connections.get(radio_id)
        iface = state.get("iface") if state else None
        local_info = getattr(iface, "myInfo", None) if iface else None
        local_node_num = getattr(local_info, "my_node_num", None) if local_info else None
        for node_id_str in ids:
            if (node_id_str, radio_id) in favorites or (node_id_str, "") in favorites:
                continue  # refuse favorites even if the client asked
            if iface:
                node = (getattr(iface, "nodes", None) or {}).get(node_id_str)
                node_num = node.get("num") if node else None
                if local_node_num is not None and node_num == local_node_num:
                    continue  # refuse the local node
                # Evict from library in-memory dicts (under lock so the helpers.py snapshot loop doesn't race)
                with connections_lock:
                    if getattr(iface, "nodes", None):
                        iface.nodes.pop(node_id_str, None)
                    if node_num is not None and getattr(iface, "nodesByNum", None):
                        iface.nodesByNum.pop(node_num, None)
                # Purge from radio flash nodeDB so stale PKI keys don't persist across restarts
                try:
                    iface.localNode.removeNode(node_id_str)
                except Exception as e:
                    log.warning(f"cleanup: removeNode {node_id_str} failed: {e}")
            if (node_id_str, radio_id) in ignored or (node_id_str, "") in ignored:
                # Ignored/muted: cleared from the radio above, OM row kept so it stays muted.
                log.info(f"cleanup: {node_id_str} is ignored/muted — kept in OM, removed from radio")
            else:
                try:
                    with get_prefs_db() as conn:
                        conn.execute("DELETE FROM nodes WHERE id=? AND radio_id=?", (node_id_str, radio_id))
                except Exception as e:
                    log.warning(f"cleanup: db delete {node_id_str} failed: {e}")
            removed += 1

    return jsonify({"ok": True, "removed": removed})


@bp.route("/api/db/node/<node_id>", methods=["PATCH"])
def api_db_node_update(node_id):
    data = request.get_json(silent=True) or {}
    radio_id = data.get("radio_id") or request.args.get("radio_id")
    where = "id=? AND radio_id=?" if radio_id else "id=?"
    params = (node_id, radio_id) if radio_id else (node_id,)
    updated = 0
    with get_prefs_db() as conn:
        c = conn.cursor()
        if "is_favorite" in data:
            c.execute(f"UPDATE nodes SET is_favorite=? WHERE {where}",
                      (1 if data["is_favorite"] else 0, *params))
        if "is_ignored" in data:
            c.execute(f"UPDATE nodes SET is_ignored=? WHERE {where}",
                      (1 if data["is_ignored"] else 0, *params))
        updated = c.rowcount if c.rowcount is not None else 0
    if "notes" in data:
        set_node_note(node_id, data["notes"])
    return jsonify({"ok": True, "updated": updated})


@bp.route("/api/db/node/<node_id>", methods=["DELETE"])
def api_db_node_delete(node_id):
    radio_id = request.args.get("radio_id") or None
    with get_prefs_db() as conn:
        if radio_id:
            conn.execute("DELETE FROM nodes WHERE id=? AND radio_id=?", (node_id, radio_id))
        else:
            conn.execute("DELETE FROM nodes WHERE id=?", (node_id,))
    radio_errors = []
    with connections_lock:
        items = list(connections.items())
    for rid, state in items:
        if radio_id and rid != radio_id:
            continue
        iface = state.get("iface")
        if not iface:
            continue
        try:
            node = (iface.nodes or {}).get(node_id)
            node_num = node.get("num") if node else None
            # Evict from library in-memory dicts (under lock so helpers.py snapshot loop doesn't race)
            with connections_lock:
                if iface.nodes:
                    iface.nodes.pop(node_id, None)
                if node_num is not None and iface.nodesByNum:
                    iface.nodesByNum.pop(node_num, None)
            # Also purge from radio flash nodeDB so stale PKI keys don't persist across restarts
            iface.localNode.removeNode(node_id)
        except Exception as e:
            radio_errors.append(str(e))
    return jsonify({"ok": True, "radio_errors": radio_errors})


# ---------------------------------------------------------------------------
# Node actions
# ---------------------------------------------------------------------------

@bp.route("/api/node/<node_id>/traceroute", methods=["POST"])
def api_traceroute(node_id):
    if not _valid_node_id(node_id):
        return jsonify({"error": "Invalid node ID"}), 400
    data     = request.get_json(silent=True) or {}
    radio_id = data.get("radio_id") or request.args.get("radio_id")
    if radio_id:
        iface = get_iface_by_radio(radio_id)
        if not iface:
            return jsonify({"error": "Requested radio not connected"}), 503
    else:
        iface = get_any_iface()
        if iface:
            radio_id = _radio_id_for_iface(iface)
    if not iface:
        return jsonify({"error": "No radio connected"}), 503
    _clear_stale_tr_if_needed()
    if not traceroute_lock.acquire(blocking=False):
        with _tr_pending_lock:
            snap = _tr_state_snapshot_locked()
            remaining = max(1, snap["remaining"]) if snap["active"] else 30
        return jsonify({"error": "Traceroute is temporarily unavailable. A previous TR is still finishing.",
                        "locked": True, "remaining": remaining}), 429

    # Read configurable hop limit (default 7 if not set)
    try:
        hop_limit = int(iface.localNode.localConfig.lora.hop_limit) or 7
    except Exception:
        hop_limit = 7

    result = {}
    done   = threading.Event()
    token  = object()

    # Register pending TR slot — on_text_receive in mesh.py will set done when
    # the TRACEROUTE_APP response arrives. This avoids per-request pub.subscribe
    # which can silently stop working after the first TR.
    with _tr_pending_lock:
        _tr_pending.update({"node_id": node_id, "radio_id": radio_id,
                            "done": done, "result": result,
                            "started_at": time.time(), "timeout": 30,
                            "token": token, "cancelled": False})
    try:
        if CONFIG.get("silent_mode"):
            return jsonify({"error": "Silent Running active: transmissions are blocked"}), 409
        try:
            _send_traceroute_probe(iface, node_id, hop_limit)
        except Exception as e:
            log.warning(f"Traceroute send failed for {node_id} via {radio_id}: {e}")
            return jsonify({"error": f"Traceroute send failed: {e}"}), 503
        done.wait(timeout=30)
    finally:
        with _tr_pending_lock:
            if _tr_pending.get("token") is token:
                _clear_tr_pending_locked()
        _release_tr_lock()  # May already be force-released by /api/traceroute/reset

    if result.get("_cancelled"):
        return jsonify({"error": "Traceroute was cancelled."}), 409
    if not done.is_set():
        return jsonify({"error": "Timeout: node did not respond (30s)"}), 504

    my_name    = "You"
    dest_name  = get_node_name(node_id)
    route      = [my_name] + [_tr_hop_name(n) for n in result.get("route", [])]     + [dest_name]
    route_back = [dest_name] + [_tr_hop_name(n) for n in result.get("routeBack", [])] + [my_name]
    # SNR values are stored as int * 4 in the protobuf
    snr_towards = [round(s / 4, 1) for s in result.get("snrTowards", [])]
    snr_back    = [round(s / 4, 1) for s in result.get("snrBack", [])]
    # Node IDs for map path drawing (hex format matching frontend node IDs)
    local_id = "local"
    try:
        local_num = getattr(getattr(iface, "myInfo", None), "my_node_num", None)
        if local_num:
            local_id = f"!{local_num:08x}"
    except Exception:
        pass
    route_ids      = [local_id] + [_tr_hop_id(n) for n in result.get("route", [])]     + [node_id]
    route_back_ids = [node_id]  + [_tr_hop_id(n) for n in result.get("routeBack", [])] + [local_id]
    tr = {"route": route, "routeBack": route_back,
          "snrTowards": snr_towards, "snrBack": snr_back,
          "routeIds": route_ids, "routeBackIds": route_back_ids}
    try:
        save_traceroute(node_id, get_node_name(node_id), radio_id or "", tr)
    except Exception as e:
        log.warning(f"Failed to save traceroute history: {e}")
    return jsonify(tr)


@bp.route("/api/traceroute/reset", methods=["POST"])
def api_traceroute_reset():
    """Force-release the traceroute lock if it got stuck (e.g. node disconnected during TR)."""
    data = request.get_json(silent=True) or {}
    force = _as_bool(data.get("force")) or request.args.get("force") in ("1", "true", "yes")
    with _tr_pending_lock:
        snap = _tr_state_snapshot_locked()
        if snap["active"] and not (force or snap["stale"]):
            remaining = max(1, snap["remaining"])
            return jsonify({"ok": False, "locked": True, "remaining": remaining,
                            "error": "Traceroute is still running. Wait for it to finish before releasing the lock."}), 409
        if force or snap["stale"]:
            _clear_tr_pending_locked(cancel=True)
    if traceroute_lock.locked():
        _release_tr_lock()
        return jsonify({"ok": True, "msg": "Lock released"})
    return jsonify({"ok": True, "msg": "Lock was not held"})


@bp.route("/api/traceroute/status")
def api_traceroute_status():
    """Return current TR lock state so the frontend can warn before attempting."""
    stale_cleared = _clear_stale_tr_if_needed()
    locked = traceroute_lock.locked()
    with _tr_pending_lock:
        snap = _tr_state_snapshot_locked()
    return jsonify({"locked": locked, "active": snap["active"],
                    "remaining": snap["remaining"],
                    "stale_cleared": stale_cleared,
                    "node_id": snap["node_id"], "radio_id": snap["radio_id"]})


@bp.route("/api/node/<node_id>/dm", methods=["POST"])
def api_dm(node_id):
    if not _valid_node_id(node_id):
        return jsonify({"error": "Invalid node ID"}), 400
    data         = request.get_json(silent=True) or {}
    msg          = (data.get("message") or data.get("text") or "").strip()
    if not msg:
        return jsonify({"error": "Empty message"}), 400
    radio_id_req = data.get("radio_id")
    if radio_id_req:
        iface = get_iface_by_radio(radio_id_req)
        if not iface:
            return jsonify({"error": "Requested radio not connected"}), 503
        radio_id = radio_id_req
    else:
        iface, radio_id = get_any_iface_with_id()
    if not iface:
        return jsonify({"error": "No radio connected"}), 503
    try:
        if CONFIG.get("silent_mode"):
            return jsonify({"error": "Silent Running active: transmissions are blocked"}), 409
        sent    = iface.sendText(msg, destinationId=node_id, wantAck=True)
        pkt_id  = sent.id if hasattr(sent, "id") else (sent.get("id") if isinstance(sent, dict) else None)
        chat_msg = {
            "id":        _next_msg_id(),
            "from_id":   "local",
            "from_name": "You",
            "to_id":     node_id,
            "to_name":   get_node_name(node_id),
            "channel":   0,
            "text":      msg,
            "ts":        int(time.time()),
            "sent":      True,
            "is_dm":     True,
            "status":    "pending",
            "radio_id":  radio_id,
        }
        with chat_lock:
            chat_messages.append(chat_msg)
        save_message(chat_msg)
        if pkt_id:
            with pending_acks_lock:
                pending_acks[pkt_id] = (chat_msg["id"], radio_id, time.time())
        push_to_sse(json.dumps(chat_msg))
        return jsonify({"ok": True, "message": chat_msg})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/node/<node_id>/position", methods=["POST"])
def api_request_position(node_id):
    if not _valid_node_id(node_id):
        return jsonify({"error": "Invalid node ID"}), 400
    data     = request.get_json(silent=True) or {}
    radio_id = data.get("radio_id") or request.args.get("radio_id")
    if radio_id:
        iface = get_iface_by_radio(radio_id)
        if not iface:
            return jsonify({"error": "Requested radio not connected"}), 503
    else:
        iface = get_any_iface()
    if not iface:
        return jsonify({"error": "No radio connected"}), 503
    try:
        if CONFIG.get("silent_mode"):
            return jsonify({"error": "Silent Running active: transmissions are blocked"}), 409
        iface.sendPosition(destinationId=node_id, wantResponse=True)
        return jsonify({"ok": True})
    except Exception as e:
        # Some radios (e.g. Heltec Wireless Tracker with internal GPS) disconnect after
        # processing a position request — kick reconnect immediately rather than waiting
        # for the health_check_loop's 5-second poll.
        threading.Thread(target=_reconnect_disconnected, daemon=True).start()
        return jsonify({"error": str(e)}), 500


@bp.route("/api/mc/contact/<pubkey_id>/notes", methods=["GET"])
def api_mc_contact_notes_get(pubkey_id):
    return jsonify({"notes": get_mc_note(pubkey_id)})


@bp.route("/api/mc/contact/<pubkey_id>/notes", methods=["PATCH"])
def api_mc_contact_notes_set(pubkey_id):
    data = request.get_json(silent=True) or {}
    notes = data.get("notes", "{}")
    if isinstance(notes, dict):
        notes_json = json.dumps(notes)
    elif isinstance(notes, str):
        notes_json = notes
    else:
        return jsonify({"error": "notes must be a string or object"}), 400
    set_mc_note(pubkey_id, notes_json)
    return jsonify({"ok": True})


@bp.route("/api/mc/notes", methods=["GET"])
def api_mc_notes_all():
    return jsonify(get_all_mc_notes())


@bp.route("/api/node/<node_id>/info", methods=["POST"])
def api_node_info(node_id):
    if not _valid_node_id(node_id):
        return jsonify({"error": "Invalid node ID"}), 400
    data     = request.get_json(silent=True) or {}
    radio_id = data.get("radio_id") or request.args.get("radio_id")
    if radio_id:
        iface = get_iface_by_radio(radio_id)
        if not iface:
            return jsonify({"error": "Requested radio not connected"}), 503
    else:
        iface = get_any_iface()
    if not iface:
        return jsonify({"error": "No radio connected"}), 503

    # Pick which telemetry to refresh: if this node is known to carry an
    # environment sensor (we already have cached environmentMetrics for it),
    # ask for a fresh environment reading so Node Details shows live
    # temperature/humidity/pressure; otherwise refresh universal device metrics.
    tele_type = "device_metrics"
    try:
        for _n in (iface.nodes or {}).values():
            if (_n.get("user") or {}).get("id") == node_id and _n.get("environmentMetrics"):
                tele_type = "environment_metrics"
                break
    except Exception:
        pass
    want_env = tele_type == "environment_metrics"

    # Request fresh telemetry from the node and wait for the response
    done = threading.Event()

    def on_receive(packet, interface):
        try:
            if interface is not iface:
                return  # ignore packets from other radios
            if packet.get("fromId") == node_id:
                decoded = packet.get("decoded", {})
                if decoded.get("portnum") == "TELEMETRY_APP":
                    tel = decoded.get("telemetry", {}) or {}
                    # When refreshing environment data, settle only on a packet
                    # that carries it — ignore unrelated device broadcasts.
                    if not want_env or "environmentMetrics" in tel:
                        done.set()
        except Exception:
            pass

    try:
        if CONFIG.get("silent_mode"):
            return jsonify({"error": "Silent Running active: transmissions are blocked"}), 409
        pub.subscribe(on_receive, "meshtastic.receive")
        iface.sendTelemetry(destinationId=node_id, wantResponse=True,
                            telemetryType=tele_type)
        done.wait(timeout=15)
    except Exception as e:
        log.warning(f"Info request error: {e}")
    finally:
        try:
            pub.unsubscribe(on_receive, "meshtastic.receive")
        except Exception:
            pass

    # Read the (now updated) node data from iface.nodes
    try:
        nodes = iface.nodes or {}
        host_now = int(time.time())
        newest_node_ts = max((_node_ts(n.get("lastHeard")) for n in nodes.values()), default=0)
        last_heard_now = newest_node_ts if newest_node_ts > host_now + 300 else host_now
        for node_num, node in nodes.items():
            user = node.get("user", {})
            if user.get("id") == node_id:
                pos     = node.get("position", {}) or {}
                metrics = node.get("deviceMetrics", {}) or {}
                env     = node.get("environmentMetrics", {}) or {}
                last_heard = _node_ts(node.get("lastHeard"))
                with mt_last_heard_lock:
                    observed_last_heard = mt_last_heard.get((_radio_id_for_iface(iface), node_id)) or 0
                if observed_last_heard:
                    last_heard = observed_last_heard
                    last_heard_now_for_node = host_now
                else:
                    last_heard_now_for_node = last_heard_now
                last_heard_str = _format_last_heard(last_heard, last_heard_now_for_node)
                uptime = metrics.get("uptimeSeconds")
                uptime_str = None
                if uptime:
                    h, m = divmod(uptime, 3600)
                    m, s = divmod(m, 60)
                    uptime_str = f"{h}h {m}m {s}s" if h else f"{m}m {s}s"
                fresh = done.is_set()
                return jsonify({
                    "fresh":        fresh,
                    "long_name":    user.get("longName"),
                    "short_name":   user.get("shortName"),
                    "hw_model":     hw_model_name(user.get("hwModel")),
                    "role":         user.get("role"),
                    "snr":          node.get("snr"),
                    "rssi":         node.get("rssi"),
                    "hops_away":    node.get("hopsAway"),
                    "last_heard":   last_heard_str,
                    "battery":      metrics.get("batteryLevel"),
                    "voltage":      metrics.get("voltage"),
                    "channel_util": metrics.get("channelUtilization"),
                    "air_util_tx":  metrics.get("airUtilTx"),
                    "uptime":       uptime_str,
                    "latitude":     pos.get("latitude"),
                    "longitude":    pos.get("longitude"),
                    "altitude":     pos.get("altitude"),
                    "temperature":  env.get("temperature"),
                    "humidity":     env.get("relativeHumidity"),
                    "pressure":     env.get("barometricPressure"),
                })
        return jsonify({"error": "Node not found in radio memory"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/node/<node_id>/gps_history")
def api_node_gps_history(node_id):
    if not _valid_node_id(node_id):
        return jsonify({"error": "Invalid node ID"}), 400
    hours = request.args.get("hours", 24, type=int)
    hours = max(1, min(hours, 24 * 7))   # clamp 1h – 168h
    return jsonify(get_position_history(node_id, hours))


@bp.route("/api/traceroute/history")
def api_traceroute_history():
    limit = request.args.get("limit", 20, type=int)
    limit = max(1, min(limit, 50))
    return jsonify(get_traceroute_history(limit))


@bp.route("/api/nodes/<radio_id>/messages", methods=["DELETE"])
def api_mt_delete_all_messages(radio_id):
    removed = delete_mt_all_messages(radio_id)
    return jsonify({"ok": True, "removed_db": removed})


@bp.route("/api/nodes/<radio_id>/messages/channel/<int:idx>", methods=["DELETE"])
def api_mt_delete_channel_messages(radio_id, idx):
    if not (0 <= idx <= 7):
        return jsonify({"error": "channel index must be 0–7"}), 400
    return jsonify({"ok": True, "removed_db": delete_channel_messages(radio_id, idx)})


@bp.route("/api/db/gps_history/clear", methods=["POST"])
def api_clear_gps_history():
    from db import clear_position_history
    data    = request.get_json(silent=True) or {}
    node_id = data.get("node_id")   # optional — omit to clear all
    clear_position_history(node_id or None)
    return jsonify({"ok": True, "node_id": node_id or "all"})


# ---- MT auto stale-node cleanup (radio + OM DB hygiene) ----
def _mt_auto_evict_node(radio_id, node_id_str, keep_om_row=False):
    """Evict one MT node: live lib dicts, radio flash nodeDB, OM db row.

    keep_om_row=True for ignored/muted nodes: they are removed from the radio but
    their OM row stays, so the ignore flag survives and they remain muted
    (Filip, 2026-09-11)."""
    with connections_lock:
        state = connections.get(radio_id)
        iface = state.get("iface") if state else None
    if not iface:
        return False
    node = (getattr(iface, "nodes", None) or {}).get(node_id_str)
    node_num = node.get("num") if node else None
    with connections_lock:
        if getattr(iface, "nodes", None):
            iface.nodes.pop(node_id_str, None)
        if node_num is not None and getattr(iface, "nodesByNum", None):
            iface.nodesByNum.pop(node_num, None)
    removed = False
    try:
        iface.localNode.removeNode(node_id_str)
        removed = True
    except Exception as e:
        log.warning(f"[MT:{radio_id}] auto cleanup removeNode {node_id_str} failed: {e}")
    if keep_om_row:
        log.info(f"[MT:{radio_id}] auto cleanup: {node_id_str} is ignored/muted — "
                 f"removed from the radio, OM row kept so it stays muted")
    else:
        try:
            with get_prefs_db() as conn:
                conn.execute("DELETE FROM nodes WHERE id=? AND radio_id=?", (node_id_str, radio_id))
        except Exception as e:
            log.warning(f"[MT:{radio_id}] auto cleanup db delete {node_id_str} failed: {e}")
    return removed


def run_mt_auto_cleanup_once():
    """Hygiene pass: purge nodes not heard in N days on radios with
    auto_cleanup enabled. _collect_stale_nodes already excludes favorites and
    the local node. Uses only local serial admin commands - no RF traffic."""
    results = {}
    now = int(time.time())
    cfgs = [dict(n) for n in CONFIG.get("nodes", []) if n.get("auto_cleanup")]
    for cfg in cfgs:
        rid = cfg.get("id")
        if not rid:
            continue
        days = max(7, min(365, int(cfg.get("auto_cleanup_days", 30) or 30)))
        cutoff = now - days * 86400
        try:
            stale = [s for s in _collect_stale_nodes(cutoff) if s.get("radio_id") == rid]
        except Exception as e:
            log.warning(f"[MT:{rid}] auto cleanup collect failed: {e}")
            results[rid] = {"error": str(e)}
            continue
        removed = 0
        ignored = get_ignored()
        for s in stale:
            nid = s.get("id")
            keep_row = (nid, rid) in ignored or (nid, "") in ignored
            try:
                if _mt_auto_evict_node(rid, nid, keep_om_row=keep_row):
                    removed += 1
            except Exception as e:
                log.warning(f"[MT:{rid}] auto cleanup evict {s.get('id')} failed: {e}")
        if stale:
            log.info(f"[MT:{rid}] auto cleanup: removed {removed}/{len(stale)} stale nodes (not heard >={days}d)")
        results[rid] = {"candidates": len(stale), "removed": removed}
    return results


def mt_auto_cleanup_loop():
    """Background loop: first pass shortly after boot, then every 6 hours."""
    while True:
        time.sleep(120)
        try:
            run_mt_auto_cleanup_once()
        except Exception as e:
            log.warning(f"[MT] auto cleanup loop error: {e}")
        time.sleep(6 * 3600)
