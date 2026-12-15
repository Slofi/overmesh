"""
Meshtastic interface management — connect, receive, reconnect, helpers.
"""
import gc
import glob
import json
import logging
import math
import os
import threading
import time

import meshtastic.serial_interface
import meshtastic.tcp_interface
from meshtastic import config_pb2
from meshtastic.protobuf import portnums_pb2, telemetry_pb2
from pubsub import pub

from bot import handle_bot_command
from config import CONFIG, CONFIG_LOCK, DATA_DIR, save_config
import lora_log
from db import get_prefs_db, init_msgs_db, load_messages, save_message, save_neighbor_report, update_message_status
from bridge import publish_inbound_message
from helpers import _next_msg_id, _radio_id_for_iface, get_node_name, mt_channel_name, push_to_sse
from hw_models import hw_model_name
from sense import _sense_lock, _sense_state
from state import (
    chat_lock, chat_messages,
    connections, connections_lock,
    mt_last_heard, mt_last_heard_lock, mt_via_mqtt, mt_last_relay, mt_node_position,
    mt_own_stats, mt_own_stats_lock, mt_own_stats_cond,
    pending_acks, pending_acks_lock,
    waypoints_cache, waypoints_lock,
    _tr_pending, _tr_pending_lock,
)

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Meshtastic enum maps (protobuf int values ↔ display names)
# ---------------------------------------------------------------------------

DEVICE_ROLES = {
    value: name
    for name, value in sorted(
        config_pb2.Config.DeviceConfig.Role.items(),
        key=lambda kv: kv[1],
    )
}

LORA_REGIONS = {
    0: "UNSET", 1: "US", 2: "EU_433", 3: "EU_868", 4: "CN",
    5: "JP", 6: "ANZ", 7: "KR", 8: "TW", 9: "RU", 10: "IN",
    11: "NZ_865", 12: "TH", 13: "LORA_24", 14: "UA_433",
    15: "UA_868", 16: "MY_433", 17: "MY_919", 18: "SG_923",
}

MODEM_PRESETS = {
    0: "LONG_FAST",
    1: "LONG_SLOW",
    2: "VERY_LONG_SLOW",
    3: "MEDIUM_SLOW",
    4: "MEDIUM_FAST",
    5: "SHORT_SLOW",
    6: "SHORT_FAST",
    7: "LONG_MODERATE",
    8: "SHORT_TURBO",
}


def _packet_rx_ts(packet):
    try:
        ts = int(packet.get("rxTime") or 0)
    except (TypeError, ValueError):
        ts = 0
    now = int(time.time())
    return max(0, min(ts or now, now))


def _merge_dict(dst, src):
    if not isinstance(dst, dict):
        dst = {}
    if not isinstance(src, dict):
        return dst
    for key, value in src.items():
        if value is not None:
            dst[key] = value
    return dst


def _node_num_from_id(node_id):
    try:
        if isinstance(node_id, str) and node_id.startswith("!"):
            return int(node_id[1:], 16)
        return int(node_id)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Neighbor Info (portnum NEIGHBORINFO_APP) — S543 OM-MT2
# ---------------------------------------------------------------------------

def _mt_node_id_str(value):
    """Normalise a node number / id to the NodeDB form '!xxxxxxxx'."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.startswith("!"):
            try:
                return f"!{int(raw[1:], 16) & 0xFFFFFFFF:08x}"
            except (TypeError, ValueError):
                return raw
        try:
            return f"!{int(raw) & 0xFFFFFFFF:08x}"
        except (TypeError, ValueError):
            return raw
    try:
        return f"!{int(value) & 0xFFFFFFFF:08x}"
    except (TypeError, ValueError):
        return None


def _dict_any(d, *keys):
    if not isinstance(d, dict):
        return None
    for key in keys:
        if key in d and d[key] is not None:
            return d[key]
    return None


def _proto_int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _proto_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def parse_neighbor_info(decoded, packet=None, now=None):
    """Parse a decoded NEIGHBORINFO_APP packet into one stored report.

    Verified against the installed meshtastic protobufs (mesh_pb2.pyi):
      NeighborInfo: node_id, last_sent_by_id, node_broadcast_interval_secs,
                    neighbors (repeated Neighbor)
      Neighbor:     node_id, snr, last_rx_time, node_broadcast_interval_secs
    The library registers NEIGHBORINFO_APP with protocol name "neighborinfo"
    (meshtastic/__init__.py:281) and puts MessageToDict(...) under
    decoded["neighborinfo"], whose keys are camelCase (nodeId, lastSentById,
    nodeBroadcastIntervalSecs, lastRxTime); snake_case is accepted too.

    Returns None when there is no NeighborInfo payload or no reporter id.
    Never transmits anything — this is a pure read of what arrived.
    """
    if not isinstance(decoded, dict):
        return None
    nb = decoded.get("neighborinfo")
    if nb is None:
        nb = decoded.get("neighborInfo")
    if not isinstance(nb, dict):
        return None
    packet = packet if isinstance(packet, dict) else {}

    reporter_raw = _dict_any(nb, "nodeId", "node_id")
    reporter_num = _proto_int(reporter_raw)
    reporter_id = _mt_node_id_str(packet.get("fromId"))
    if reporter_id is None:
        reporter_id = _mt_node_id_str(reporter_num)
    if not reporter_id:
        return None
    if reporter_num is None:
        reporter_num = _node_num_from_id(reporter_id)

    last_sent_by = _proto_int(_dict_any(nb, "lastSentById", "last_sent_by_id"))
    interval = _proto_int(_dict_any(nb, "nodeBroadcastIntervalSecs",
                                    "node_broadcast_interval_secs"))

    neighbors = []
    raw_neighbors = _dict_any(nb, "neighbors") or []
    if isinstance(raw_neighbors, (list, tuple)):
        for item in raw_neighbors:
            if not isinstance(item, dict):
                continue
            nid = _mt_node_id_str(_dict_any(item, "nodeId", "node_id"))
            if not nid:
                continue
            neighbors.append({
                "node_id": nid,
                "snr": _proto_float(_dict_any(item, "snr")),
                "last_rx_time": _proto_int(_dict_any(item, "lastRxTime", "last_rx_time")),
                "node_broadcast_interval_secs": _proto_int(
                    _dict_any(item, "nodeBroadcastIntervalSecs", "node_broadcast_interval_secs")
                ),
            })

    try:
        received_ts = int(now if now is not None else time.time())
    except (TypeError, ValueError):
        received_ts = int(time.time())
    return {
        "reporter_id": reporter_id,
        "reporter_num": reporter_num,
        "last_sent_by_id": last_sent_by,
        "broadcast_interval_secs": interval,
        "neighbors": neighbors,
        "received_ts": received_ts,
    }


def store_neighbor_info(decoded, packet, radio_id, now=None):
    """Parse + persist a NeighborInfo packet for this radio (replace-per-reporter)."""
    report = parse_neighbor_info(decoded, packet, now=now)
    if not report:
        return None
    report["radio_id"] = radio_id
    if radio_id:
        save_neighbor_report(radio_id, report)
    return report


# ---------------------------------------------------------------------------
# "Heard via" (MeshPacket.relay_node) + radio metadata
# ---------------------------------------------------------------------------

def packet_relay_node(packet):
    """Return MeshPacket.relay_node as an int (1..255), or None.

    The meshtastic library builds the packet dict with MessageToDict, so the
    protobuf field `relay_node` reaches OM as `relayNode` (camelCase). The
    value is the LAST BYTE of the relaying node's number (firmware 2.6+
    next-hop routing); 0 / missing means direct, unknown, or old firmware.
    Also accepts `relay_node` so synthetic/test dicts work either way.
    """
    if not isinstance(packet, dict):
        return None
    raw = packet.get("relayNode")
    if raw is None:
        raw = packet.get("relay_node")
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return value & 0xFF


def _node_num_of(node, fallback_key=None):
    if not isinstance(node, dict):
        return None
    num = node.get("num")
    if num is not None:
        try:
            return int(num)
        except (TypeError, ValueError):
            pass
    for candidate in ((node.get("user") or {}).get("id"), fallback_key):
        if candidate is not None:
            parsed = _node_num_from_id(candidate)
            if parsed is not None:
                return parsed
    return None


def _node_display_name(node, node_id=None):
    user = (node or {}).get("user") or {}
    for key in ("longName", "long_name", "shortName", "short_name"):
        value = user.get(key)
        if value and value != "null":
            return str(value)
    return node_id or "?"


def _role_is_relay(role):
    # ROUTER=2, ROUTER_CLIENT=3, REPEATER=4 in Config.DeviceConfig.Role
    if isinstance(role, str):
        raw = role.strip().upper()
        if raw.isdigit():
            role = int(raw)
        else:
            return raw in ("ROUTER", "ROUTER_CLIENT", "REPEATER", "ROUTER_LATE")
    try:
        return int(role) in (2, 3, 4)
    except (TypeError, ValueError):
        return False


def _relay_candidate_sort_key(candidate):
    return (
        1 if candidate.get("heard_direct") else 0,
        1 if candidate.get("is_relay_role") else 0,
        float(candidate.get("last_heard") or 0),
    )


def resolve_mt_relay(relay_byte, nodes, local_num=None):
    """Resolve a 1-byte relay_node against an MT NodeDB.

    A relay_node byte matches EVERY node whose node number ends in that byte,
    so >1 match is reported as ambiguous ("via ? (N candidates)"), never as a
    certain name. Candidates are ordered by preference: heard directly, then
    ROUTER/REPEATER roles, then most recently heard. The local node itself is
    never a relay. 0 / missing -> status "none" (nothing extra shown).
    """
    if relay_byte is None:
        return {"relay_node": None, "status": "none", "label": "", "candidates": []}
    try:
        relay = int(relay_byte)
    except (TypeError, ValueError):
        return {"relay_node": None, "status": "none", "label": "", "candidates": []}
    if relay <= 0:
        return {"relay_node": None, "status": "none", "label": "", "candidates": []}
    relay &= 0xFF

    items = nodes.items() if isinstance(nodes, dict) else enumerate(nodes or [])
    candidates = []
    for key, node in items:
        if not isinstance(node, dict):
            continue
        num = _node_num_of(node, key)
        if num is None or (num & 0xFF) != relay:
            continue
        if local_num is not None:
            try:
                if num == int(local_num):
                    continue
            except (TypeError, ValueError):
                pass
        user = node.get("user") or {}
        node_id = user.get("id") or (f"!{num:08x}" if num is not None else str(key))
        hops = node.get("hopsAway")
        try:
            heard = float(node.get("lastHeard") or 0)
        except (TypeError, ValueError):
            heard = 0.0
        candidates.append({
            "id": node_id,
            "num": num,
            "name": _node_display_name(node, node_id),
            "short_name": user.get("shortName") or user.get("short_name") or "",
            "role": user.get("role"),
            "hops_away": hops,
            "last_heard": heard,
            "heard_direct": hops is not None and hops == 0,
            "is_relay_role": _role_is_relay(user.get("role")),
        })
    candidates.sort(key=_relay_candidate_sort_key, reverse=True)

    if not candidates:
        return {"relay_node": relay, "status": "unknown", "label": "via ?", "candidates": []}
    if len(candidates) == 1:
        return {
            "relay_node": relay,
            "status": "exact",
            "label": f"via {candidates[0]['name']}",
            "candidates": candidates,
        }
    return {
        "relay_node": relay,
        "status": "ambiguous",
        "label": f"via ? ({len(candidates)} candidates)",
        "candidates": candidates,
    }


_RADIO_INFO_UNKNOWN = {
    "firmware_version": "unknown",
    "hardware_model": "unknown",
    "role": "unknown",
}


def _metadata_get(meta, *keys):
    if meta is None:
        return None
    if isinstance(meta, dict):
        for key in keys:
            if key in meta and meta[key] is not None:
                return meta[key]
        return None
    for key in keys:
        try:
            value = getattr(meta, key)
        except Exception:
            continue
        if value is not None:
            return value
    return None


def get_mt_radio_info(iface):
    """Firmware version / hardware model / role the radio reported at connect.

    The meshtastic library fills `iface.metadata` (DeviceMetadata) from the
    FromRadio.metadata message the radio sends during the config handshake
    (mesh_interface.py `_handleFromRadio`). No extra admin request is made.
    connect_node records it after the constructor returns and the config/settings
    endpoints re-read it lazily, so metadata arriving a moment after the config
    wait unblocks is still picked up. Anything not reported is "unknown".
    """
    meta = getattr(iface, "metadata", None) if iface is not None else None
    if meta is None or isinstance(meta, bool):
        return dict(_RADIO_INFO_UNKNOWN)

    fw_raw = _metadata_get(meta, "firmware_version", "firmwareVersion")
    firmware = fw_raw.strip() if isinstance(fw_raw, str) else ""

    hw_raw = _metadata_get(meta, "hw_model", "hwModel")
    hardware = "unknown"
    # Accept real protobuf ints, enum-name strings and plain ints/strings from
    # test doubles; reject Mock/arbitrary objects (not reported metadata).
    if isinstance(hw_raw, str):
        hw_raw = hw_raw.strip()
    elif isinstance(hw_raw, bool) or not isinstance(hw_raw, int):
        hw_raw = None
    if hw_raw is not None and hw_raw not in ("", "UNSET", "0", 0):
        try:
            name = hw_model_name(hw_raw)
        except Exception:
            name = None
        if name and str(name).lower() != "unknown" and str(name) != "0":
            hardware = str(name)

    role_raw = _metadata_get(meta, "role")
    role = "unknown"
    if isinstance(role_raw, str):
        raw = role_raw.strip()
        if raw.isdigit():
            role = DEVICE_ROLES.get(int(raw), "unknown")
        elif raw:
            role = raw
    elif isinstance(role_raw, int) and not isinstance(role_raw, bool):
        role = DEVICE_ROLES.get(role_raw, "unknown")

    return {
        "firmware_version": firmware or "unknown",
        "hardware_model": hardware,
        "role": role,
    }


_NEIGHBOR_INFO_UNREADABLE = {
    "readable": False,
    "enabled": None,
    "update_interval": None,
    "transmit_over_lora": None,
}


def get_mt_neighbor_info_config(iface):
    """Read-only state of the OWN radio's Neighbor Info module config.

    The module config lives in iface.localNode.moduleConfig.neighbor_info
    (LocalModuleConfig field `neighbor_info`; protobuf fields enabled,
    update_interval, transmit_over_lora). Only reads in-memory state from the
    config handshake — never requests or writes anything over the air.
    Unreadable (no iface / no protobuf moduleConfig) -> readable False.
    """
    try:
        node = getattr(iface, "localNode", None) if iface is not None else None
        mc = getattr(node, "moduleConfig", None) if node is not None else None
        ni = getattr(mc, "neighbor_info", None) if mc is not None else None
    except Exception:
        ni = None
    if ni is None:
        return dict(_NEIGHBOR_INFO_UNREADABLE)
    enabled = getattr(ni, "enabled", None)
    interval = getattr(ni, "update_interval", None)
    lora = getattr(ni, "transmit_over_lora", None)
    # Reject Mock/arbitrary objects: protobuf bool is a real bool, int a real int.
    if not isinstance(enabled, bool):
        return dict(_NEIGHBOR_INFO_UNREADABLE)
    if isinstance(interval, bool) or not isinstance(interval, int):
        interval = None
    if not isinstance(lora, bool):
        lora = None
    return {
        "readable": True,
        "enabled": enabled,
        "update_interval": interval,
        "transmit_over_lora": lora,
    }


# ---------------------------------------------------------------------------
# Own-radio telemetry (S543 OM-INFO: LocalStats + deviceMetrics)
# ---------------------------------------------------------------------------
# How the Meshtastic firmware delivers these to a connected client (verified in
# meshtastic/firmware v2.7.8 / v2.7.10; v2.8.3 keeps the same shape):
#   * DeviceTelemetryModule::runOnce() (src/modules/Telemetry/DeviceTelemetry.cpp
#     :33-40) sends deviceMetrics to the PHONE every 60 s and LocalStats to the
#     PHONE every 15 min (`sendStatsToPhoneIntervalMs`, DeviceTelemetry.h:48-49;
#     sendLocalStatsToPhone(), DeviceTelemetry.cpp:157-165). Both carry
#     from == own node number and never need a LoRa transmission by us.
#   * A local, NON-RF request exists too: DeviceTelemetryModule::allocReply()
#     (DeviceTelemetry.cpp:64-88) answers a TELEMETRY_APP packet carrying the
#     local_stats variant and want_response. Router::sendLocal()
#     (src/mesh/Router.cpp:178-187) sends any packet addressed to the own node
#     (isToUs() = p->to == nodeDB->getNodeNum(), src/mesh/NodeDB.cpp:450-454)
#     straight into the local receive queue and never calls send()/the radio.
#     The reply is addressed to our own node too and reaches the client via
#     RoutingModule -> handleFromRadio -> sendToPhone
#     (src/modules/RoutingModule.cpp:35-38, src/mesh/MeshService.cpp:113).
#   * The firmware rate-limits TELEMETRY_APP packets from the phone to one per
#     10 s (src/mesh/PhoneAPI.cpp:693-703); _MT_STATS_MIN_REQUEST_INTERVAL mirrors
#     that so the UI does not silently lose a request.
# NOTE: noise_floor is in LocalStats since the proto has it, but firmware starts
# filling it in 2.7.25; older radios send 0/omit it -> UI shows "-".

_MT_STATS_MIN_REQUEST_INTERVAL = 10.0
_MT_STATS_FETCH_TIMEOUT = 3.0


def _mt_pick(d, *keys):
    if not isinstance(d, dict):
        return None
    for key in keys:
        if key in d and d[key] is not None:
            return d[key]
    return None


def _mt_packet_from_num(packet):
    """Seed sender node number from a received packet (int `from`, else fromId)."""
    if not isinstance(packet, dict):
        return None
    raw = packet.get("from")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if raw is not None and not isinstance(raw, bool):
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    return _node_num_from_id(packet.get("fromId"))


def parse_mt_local_stats(telemetry):
    """Normalise decoded Telemetry.localStats (camelCase or snake_case)."""
    if not isinstance(telemetry, dict):
        return None
    ls = _mt_pick(telemetry, "localStats", "local_stats")
    if not isinstance(ls, dict) or not ls:
        return None
    out = {
        "uptime_seconds": _proto_int(_mt_pick(ls, "uptimeSeconds", "uptime_seconds")),
        "channel_utilization": _proto_float(_mt_pick(ls, "channelUtilization", "channel_utilization")),
        "air_util_tx": _proto_float(_mt_pick(ls, "airUtilTx", "air_util_tx")),
        "num_packets_tx": _proto_int(_mt_pick(ls, "numPacketsTx", "num_packets_tx")),
        "num_packets_rx": _proto_int(_mt_pick(ls, "numPacketsRx", "num_packets_rx")),
        "num_packets_rx_bad": _proto_int(_mt_pick(ls, "numPacketsRxBad", "num_packets_rx_bad")),
        "num_online_nodes": _proto_int(_mt_pick(ls, "numOnlineNodes", "num_online_nodes")),
        "num_total_nodes": _proto_int(_mt_pick(ls, "numTotalNodes", "num_total_nodes")),
        "num_rx_dupe": _proto_int(_mt_pick(ls, "numRxDupe", "num_rx_dupe")),
        "num_tx_relay": _proto_int(_mt_pick(ls, "numTxRelay", "num_tx_relay")),
        "num_tx_relay_canceled": _proto_int(_mt_pick(ls, "numTxRelayCanceled", "num_tx_relay_canceled")),
        "num_tx_dropped": _proto_int(_mt_pick(ls, "numTxDropped", "num_tx_dropped")),
        "heap_total_bytes": _proto_int(_mt_pick(ls, "heapTotalBytes", "heap_total_bytes")),
        "heap_free_bytes": _proto_int(_mt_pick(ls, "heapFreeBytes", "heap_free_bytes")),
        "noise_floor": _proto_int(_mt_pick(ls, "noiseFloor", "noise_floor")),
    }
    return out if any(v is not None for v in out.values()) else None


def parse_mt_device_metrics(telemetry):
    """Normalise decoded Telemetry.deviceMetrics (camelCase or snake_case)."""
    if not isinstance(telemetry, dict):
        return None
    dm = _mt_pick(telemetry, "deviceMetrics", "device_metrics")
    if not isinstance(dm, dict) or not dm:
        return None
    out = {
        "battery_level": _proto_int(_mt_pick(dm, "batteryLevel", "battery_level")),
        "voltage": _proto_float(_mt_pick(dm, "voltage")),
        "channel_utilization": _proto_float(_mt_pick(dm, "channelUtilization", "channel_utilization")),
        "air_util_tx": _proto_float(_mt_pick(dm, "airUtilTx", "air_util_tx")),
        "uptime_seconds": _proto_int(_mt_pick(dm, "uptimeSeconds", "uptime_seconds")),
    }
    return out if any(v is not None for v in out.values()) else None


def capture_own_telemetry(radio_id, decoded, packet, own_num, now=None):
    """Capture LocalStats/deviceMetrics ONLY from the radio's own node.

    The sender must equal this radio's myInfo.my_node_num; a packet from any
    other node (even another node running firmware that sends LocalStats) is
    ignored, never shown as ours.
    """
    if not radio_id or not isinstance(decoded, dict) or not isinstance(packet, dict):
        return False
    if isinstance(own_num, bool) or not isinstance(own_num, int) or own_num <= 0:
        return False
    if decoded.get("portnum") not in (None, "", "TELEMETRY_APP"):
        return False
    from_num = _mt_packet_from_num(packet)
    if from_num is None or from_num != own_num:
        return False
    telemetry = decoded.get("telemetry")
    if not isinstance(telemetry, dict):
        telemetry = decoded
    local_stats = parse_mt_local_stats(telemetry)
    device_metrics = parse_mt_device_metrics(telemetry)
    if local_stats is None and device_metrics is None:
        return False
    ts = int(time.time() if now is None else now)
    mono = time.monotonic()
    with mt_own_stats_cond:
        entry = mt_own_stats.setdefault(radio_id, {})
        entry["node_num"] = own_num
        if local_stats is not None:
            entry["local_stats"] = local_stats
            entry["local_stats_ts"] = ts
            entry["local_stats_mono"] = mono
        if device_metrics is not None:
            entry["device_metrics"] = device_metrics
            entry["device_metrics_ts"] = ts
            entry["device_metrics_mono"] = mono
        mt_own_stats_cond.notify_all()
    return True


def get_mt_stats_snapshot(radio_id, now=None):
    """API view of the latest own-radio stats (memory only; restart clears)."""
    now = int(time.time() if now is None else now)
    with mt_own_stats_lock:
        raw = dict(mt_own_stats.get(radio_id) or {})
    ls = raw.get("local_stats") if isinstance(raw.get("local_stats"), dict) else None
    dm = raw.get("device_metrics") if isinstance(raw.get("device_metrics"), dict) else None
    ls_ts = raw.get("local_stats_ts") if ls is not None else None
    dm_ts = raw.get("device_metrics_ts") if dm is not None else None
    return {
        "node_num": raw.get("node_num"),
        "has_local_stats": ls is not None,
        "local_stats": dict(ls) if ls else None,
        "local_stats_ts": ls_ts,
        "local_stats_age_secs": (max(0, now - int(ls_ts)) if ls_ts else None),
        "device_metrics": dict(dm) if dm else None,
        "device_metrics_ts": dm_ts,
        "device_metrics_age_secs": (max(0, now - int(dm_ts)) if dm_ts else None),
        "fetch_supported": True,
    }


def request_mt_own_stats(radio_id, timeout=None):
    """Ask the OWN radio for fresh LocalStats over the LOCAL link only.

    Returns (fetched: bool, error: str|None). Raises RuntimeError when the
    radio is unavailable or has no own node number.

    The request is addressed to the radio's own node number; firmware
    Router::sendLocal() handles isToUs() locally and never transmits it over
    LoRa (see the header comment above). No sendTelemetry/sendText is used.
    """
    iface = get_iface_by_radio(radio_id)
    if not iface:
        raise RuntimeError("Radio not connected")
    myinfo = getattr(iface, "myInfo", None)
    own_num = getattr(myinfo, "my_node_num", None)
    if isinstance(own_num, bool) or not isinstance(own_num, int) or own_num <= 0:
        raise RuntimeError("Radio has not reported its own node number yet")
    send = getattr(iface, "sendData", None)
    if not callable(send):
        raise RuntimeError("This radio connection cannot request local statistics")
    now = time.time()
    with mt_own_stats_cond:
        entry = mt_own_stats.get(radio_id) or {}
        last = entry.get("last_fetch_attempt_ts") or 0
        wait = _MT_STATS_MIN_REQUEST_INTERVAL - (now - last)
        if wait > 0:
            return False, (
                "Requested less than 10 s ago; the radio accepts one telemetry "
                f"request every 10 s (try again in {int(wait) + 1} s)."
            )
        mt_own_stats.setdefault(radio_id, {})["last_fetch_attempt_ts"] = now
        started_mono = time.monotonic()
    req = telemetry_pb2.Telemetry()
    req.local_stats.CopyFrom(telemetry_pb2.LocalStats())
    try:
        send(
            req,
            destinationId=own_num,
            portNum=portnums_pb2.PortNum.TELEMETRY_APP,
            wantResponse=True,
            wantAck=False,
            channelIndex=0,
        )
    except Exception as e:
        # Nothing reached the radio, so do not hold the 10 s cooldown.
        with mt_own_stats_cond:
            target = mt_own_stats.get(radio_id)
            if isinstance(target, dict):
                target["last_fetch_attempt_ts"] = last
        return False, f"Local statistics request failed: {e}"
    wait_for = _MT_STATS_FETCH_TIMEOUT if timeout is None else float(timeout)
    deadline = time.monotonic() + max(0.0, wait_for)
    with mt_own_stats_cond:
        while True:
            cur = mt_own_stats.get(radio_id) or {}
            if ((cur.get("local_stats_mono") or 0) > started_mono
                    and cur.get("local_stats") is not None):
                return True, None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, f"No answer from the radio within {wait_for:g} s."
            mt_own_stats_cond.wait(remaining)


# ---------------------------------------------------------------------------
# Packet handler
# ---------------------------------------------------------------------------

def on_text_receive(packet, interface):
    try:
        decoded = packet.get("decoded", {})
        portnum = decoded.get("portnum", "")
        _rid = None
        _from_name = None
        # Firmware 2.6+ relay byte (last byte of the relaying node's number).
        # 0 / missing -> None: direct, old firmware, or unknown.
        _relay = packet_relay_node(packet)

        # The meshtastic library only updates lastHeard for TEXT + NODEINFO packets.
        # Update it here for ALL packet types so Nodes tab reflects any received response.
        _fid = packet.get("fromId")
        if _fid:
            _new_ts = _packet_rx_ts(packet)
            _rid = _radio_id_for_iface(interface)
            if _rid:
                with mt_last_heard_lock:
                    mt_last_heard[(_rid, _fid)] = _new_ts
                    mt_via_mqtt[(_rid, _fid)] = bool(packet.get("viaMqtt"))
                    mt_last_relay[(_rid, _fid)] = _relay
            _nodes = getattr(interface, "nodes", None)
            if _nodes is None:
                _nodes = {}
                try:
                    interface.nodes = _nodes
                except Exception:
                    pass
            _hop_start = packet.get("hopStart")
            _hop_limit = packet.get("hopLimit")
            _hops = (_hop_start - _hop_limit) if (_hop_start is not None and _hop_limit is not None) else None
            _node = None
            if _fid in _nodes:
                _node = _nodes[_fid]
            else:
                for _node in _nodes.values():
                    if (_node or {}).get("user", {}).get("id") == _fid:
                        break
                else:
                    _node = {"user": {"id": _fid}}
                    _num = _node_num_from_id(_fid)
                    if _num is not None:
                        _node["num"] = _num
                    _nodes[_fid] = _node
            if isinstance(_node, dict):
                _node["lastHeard"] = _new_ts
                if _hops is not None:
                    _node["hopsAway"] = _hops
                if packet.get("rxSnr") is not None:
                    _node["snr"] = packet.get("rxSnr")
                if packet.get("rxRssi") is not None:
                    _node["rssi"] = packet.get("rxRssi")
                _node["user"] = _merge_dict(_node.get("user", {}), decoded.get("user"))
                _from_name = (_node.get("user") or {}).get("longName")
                _node["position"] = _merge_dict(_node.get("position", {}), decoded.get("position"))
                # Light position-source capture: the lib's nodeDB drops the proto
                # locationSource field, so grab it + the coords here while the raw
                # packet still has them. Used to tell real-GPS positions
                # (LOC_INTERNAL/EXTERNAL) from fixed/user-set ones (LOC_MANUAL) and
                # to spot position changes (trackers / moving nodes).
                _pos = decoded.get("position") or {}
                # Raw packets carry latitudeI/longitudeI (proto int32 × 1e-7);
                # some paths already converted to latitude/longitude floats.
                _plat = _pos.get("latitude")
                if _plat is None and _pos.get("latitudeI") is not None:
                    _plat = _pos["latitudeI"] * 1e-7
                _plon = _pos.get("longitude")
                if _plon is None and _pos.get("longitudeI") is not None:
                    _plon = _pos["longitudeI"] * 1e-7
                if _plat is not None and _plon is not None:
                    with mt_last_heard_lock:
                        _prev = mt_node_position.get((_rid, _fid)) or {}
                        mt_node_position[(_rid, _fid)] = {
                            "source": _pos.get("locationSource") or _pos.get("location_source") or "",
                            "lat": _plat,
                            "lon": _plon,
                            "ts": _new_ts,
                            # Prior coords so consumers can detect real movement
                            # (a tracker's position change vs a fixed manual spot).
                            "prev_lat": _prev.get("lat"),
                            "prev_lon": _prev.get("lon"),
                        }
                tel = decoded.get("telemetry", {}) or {}
                _node["deviceMetrics"] = _merge_dict(
                    _node.get("deviceMetrics", {}),
                    tel.get("deviceMetrics") or decoded.get("deviceMetrics"),
                )
            # Always push SSE for non-ACK packets so frontend can refresh map colours.
            # The frontend uses a debounced loadLive() as fallback for nodes without user.id.
            if portnum != "ROUTING_APP":
                push_to_sse(json.dumps({
                    "type": "node_last_heard",
                    "from_id": _fid,
                    "ts": _new_ts,
                    "hops_away": _hops,
                    "snr": packet.get("rxSnr"),
                    "rssi": packet.get("rxRssi"),
                    "relay_node": _relay,
                }))

        # Own-radio telemetry (S543 OM-INFO: LocalStats + deviceMetrics).
        # Only the radio whose myInfo.my_node_num matches the sender is ours;
        # a LocalStats packet from any other node is ignored, never shown as ours.
        if portnum == "TELEMETRY_APP":
            try:
                _srid = _rid or _radio_id_for_iface(interface)
                _own_num = getattr(getattr(interface, "myInfo", None), "my_node_num", None)
                capture_own_telemetry(_srid, decoded, packet, _own_num)
            except Exception as _e:
                log.debug(f"[mt-stats] own telemetry capture skipped: {_e}")

        # Heard-log: one row per decoded packet, every portnum. Formatting +
        # queueing only (no disk I/O here); a disabled log does nothing at all.
        # The enabled() check avoids even the radio-id lookup when it is off.
        # log_mt_packet de-duplicates the dual-topic delivery of position packets.
        # Review (Claude): guarded here too, because ACK and text handling follow below: a
        # logger fault (a bad interface lookup, anything) must never cost a message or an ACK.
        try:
            if lora_log.enabled():
                lora_log.log_mt_packet(
                    lora_log.radio_name("MT", _rid or _radio_id_for_iface(interface)),
                    packet, sender_name=_from_name,
                )
        except Exception as _e:
            log.debug(f"[lora-log] MT row skipped: {_e}")

        if portnum == "ROUTING_APP":
            request_id = decoded.get("requestId")
            if request_id:
                with pending_acks_lock:
                    ack_entry = pending_acks.pop(request_id, None)
                if ack_entry:
                    msg_id, r_id, _ts = ack_entry
                    error   = decoded.get("routing", {}).get("errorReason", "NONE")
                    success = (error == "NONE")
                    update_message_status(msg_id, "delivered" if success else "failed", r_id)
                    push_to_sse(json.dumps({"type": "ack", "msg_id": msg_id, "success": success}))
            return

        # Capture any packet during active window OR passive listening mode
        with _sense_lock:
            _should_capture = (
                (_sense_state["active"] and time.time() < _sense_state["window_end"])
                or _sense_state["passive"]
            )
        if _should_capture:
            from_id   = packet.get("fromId", "?")
            snr       = packet.get("rxSnr")
            hop_limit = packet.get("hopLimit")
            hop_start = packet.get("hopStart")
            hops      = (hop_start - hop_limit) if (hop_start is not None and hop_limit is not None) else None
            name     = get_node_name(from_id)
            pos      = decoded.get("position", {}) or {}
            tel      = decoded.get("telemetry", {}) or {}
            dev      = tel.get("deviceMetrics", {}) or {}
            env      = tel.get("environmentMetrics", {}) or {}
            user     = decoded.get("user", {}) or {}
            tr       = decoded.get("traceroute", {}) or {}
            nb       = decoded.get("neighborinfo", {}) or {}
            tr_route = tr.get("route", [])
            nb_list  = nb.get("neighbors", [])
            entry = {
                "from_id":        from_id,
                "name":           name,
                "portnum":        portnum,
                "snr":            snr,
                "hops":           hops,
                "lat":            pos.get("latitude") or None,
                "lon":            pos.get("longitude") or None,
                "alt":            pos.get("altitude") or None,
                "sats":           pos.get("satsInView") or None,
                "speed":          pos.get("speed") or None,
                "battery":        dev.get("batteryLevel") or None,
                "voltage":        dev.get("voltage") or None,
                "ch_util":        dev.get("channelUtilization") or None,
                "air_util":       dev.get("airUtilTx") or None,
                "hw_model":       user.get("hwModel") or None,
                "role":           user.get("role") or None,
                "short_name":     user.get("shortName") or None,
                "temp":           env.get("temperature") or None,
                "humidity":       env.get("relativeHumidity") or None,
                "pressure":       env.get("barometricPressure") or None,
                "route":          [get_node_name(f"!{r:08x}") or f"!{r:08x}" for r in tr_route] if tr_route else None,
                "neighbor_count": len(nb_list) if nb_list else None,
                "text":           decoded.get("text") if portnum == "TEXT_MESSAGE_APP" else None,
                "pkt_id":         int(packet.get("id", 0) or 0),
                # Non-zero relay byte (last byte of relaying node's number);
                # None when the packet was direct / old firmware.
                "relay_node":     _relay,
                "ts":             int(time.time()),
            }
            with _sense_lock:
                existing = next((r for r in _sense_state["responses"] if r["from_id"] == from_id), None)
                if existing:
                    existing.update({k: v for k, v in entry.items() if v is not None})
                    # A newer direct packet clears the previous "via".
                    existing["relay_node"] = _relay
                    node_out = dict(existing)
                else:
                    if len(_sense_state["responses"]) >= 500:
                        _sense_state["responses"].sort(key=lambda r: r.get("ts", 0))
                        _sense_state["responses"].pop(0)
                    _sense_state["responses"].append(entry)
                    node_out = dict(entry)
            push_to_sse(json.dumps({"type": "sense_response", "node": node_out,
                                    "radio_id": _radio_id_for_iface(interface)}))

        # Signal pending traceroute if this is the awaited TRACEROUTE_APP response.
        # This is the authoritative callback path — does not rely on per-request
        # pub.subscribe/unsubscribe which can miss packets after the first TR.
        if portnum == "TRACEROUTE_APP":
            with _tr_pending_lock:
                pend = _tr_pending
                if (pend["done"] is not None and
                        not pend["done"].is_set() and
                        packet.get("fromId") == pend["node_id"]):
                    _rid = _radio_id_for_iface(interface)
                    if pend["radio_id"] is None or _rid == pend["radio_id"]:
                        tr_data = decoded.get("traceroute", {}) or {}
                        pend["result"].update({
                            "route":      tr_data.get("route", []),
                            "routeBack":  tr_data.get("routeBack", []),
                            "snrTowards": tr_data.get("snrTowards", []),
                            "snrBack":    tr_data.get("snrBack", []),
                        })
                        pend["done"].set()
                        log.debug(f"[TR] done.set() for {pend['node_id']} via radio {_rid!r}")

        if portnum == "WAYPOINT_APP":
            try:
                wp_data = decoded.get("waypoint", {})
                wp_id   = wp_data.get("id", 0) or 0
                wp_name = wp_data.get("name", "Waypoint") or "Waypoint"
                wp_desc = wp_data.get("description", "") or ""
                lat_i   = wp_data.get("latitudeI") or wp_data.get("latitude_i", 0) or 0
                lon_i   = wp_data.get("longitudeI") or wp_data.get("longitude_i", 0) or 0
                wp_lat  = lat_i * 1e-7
                wp_lon  = lon_i * 1e-7
                wp_exp  = wp_data.get("expire", 0) or 0
                wp_icon = wp_data.get("icon", 0) or 0
                try:
                    marker_emoji = chr(wp_icon) if wp_icon else "📍"
                except (ValueError, OverflowError):
                    marker_emoji = "📍"
                from_id = packet.get("fromId", "")
                r_id    = _radio_id_for_iface(interface)
                if wp_id:
                    if wp_exp == 1:
                        # DB delete first: if we crash between the two operations,
                        # restarting from DB is correct (cache rebuilds from DB).
                        with get_prefs_db() as conn:
                            conn.cursor().execute("DELETE FROM waypoints WHERE id=?", (wp_id,))
                        with waypoints_lock:
                            waypoints_cache.pop(wp_id, None)
                        push_to_sse(json.dumps({"type": "waypoint_deleted", "id": wp_id}))
                    elif wp_lat != 0 or wp_lon != 0:
                        wp_entry = {
                            "id": wp_id, "name": wp_name, "description": wp_desc,
                            "lat": wp_lat, "lon": wp_lon, "expire": wp_exp,
                            "icon": wp_icon, "from_id": from_id, "radio_id": r_id,
                            "ts": int(time.time()), "channel_index": 0, "destination_id": None,
                            "marker_emoji": marker_emoji
                        }
                        with waypoints_lock:
                            waypoints_cache[wp_id] = wp_entry
                        with get_prefs_db() as conn:
                            conn.cursor().execute(
                                "INSERT OR REPLACE INTO waypoints "
                                "(id,name,description,lat,lon,expire,icon,from_id,radio_id,ts,channel_index,destination_id,marker_emoji) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (wp_id, wp_name, wp_desc, wp_lat, wp_lon, wp_exp, wp_icon,
                                 from_id, r_id, int(time.time()), 0, None, marker_emoji)
                            )
                        push_to_sse(json.dumps({"type": "waypoint", "waypoint": wp_entry}))
            except Exception as e:
                log.warning(f"Mark parse: {e}")
            return

        # Neighbor Info report (report-only: store what arrived, never request
        # or transmit anything). One row per (radio, reporter); a newer report
        # replaces the previous one.
        if portnum == "NEIGHBORINFO_APP":
            try:
                nrid = _radio_id_for_iface(interface)
                report = store_neighbor_info(decoded, packet, nrid)
                if report:
                    push_to_sse(json.dumps({
                        "type": "neighbor_report",
                        "radio_id": nrid,
                        "reporter_id": report["reporter_id"],
                        "received_ts": report["received_ts"],
                    }))
            except Exception as e:
                log.warning(f"NeighborInfo store error: {e}")
            return

        if portnum != "TEXT_MESSAGE_APP":
            return
        from_id  = packet.get("fromId", "?")
        to_id    = packet.get("toId", "^all")
        channel  = packet.get("channel", 0)
        text     = decoded.get("text", "")
        ts       = packet.get("rxTime") or int(time.time())
        snr      = packet.get("rxSnr")
        hop_limit = packet.get("hopLimit")
        hop_start = packet.get("hopStart")
        hops     = (hop_start - hop_limit) if (hop_start is not None and hop_limit is not None) else None
        is_dm    = to_id != "^all"
        radio_id = _radio_id_for_iface(interface)
        msg = {
            "id":           _next_msg_id(),
            "from_id":      from_id,
            "from_name":    get_node_name(from_id),
            "to_id":        to_id,
            "to_name":      get_node_name(to_id) if is_dm else "All",
            "channel":      channel,
            # Channel NAME (e.g. "Don't Panic"), not just the index — the chat
            # notification titles match the MC side, which shows the channel name.
            "channel_name": mt_channel_name(interface, channel),
            "text":         text,
            "ts":           ts,
            "snr":          snr,
            "sent":         False,
            "is_dm":        is_dm,
            "radio_id":     radio_id,
            "pkt_id":       int(packet.get("id", 0)),
            "is_emoji":     bool(int(decoded.get("emoji", 0))),
            "reply_pkt_id": int(decoded.get("replyId", 0)),
            "hop_start":    hop_start,
            "hop_limit":    hop_limit,
            "hops":         hops,
            # Non-zero relay byte (last byte of relaying node's number), or
            # None when direct / old firmware. Stored so history shows "via".
            "relay_node":   _relay,
        }
        with chat_lock:
            chat_messages.append(msg)
            if len(chat_messages) > 500:
                chat_messages.pop(0)
        save_message(msg)
        push_to_sse(json.dumps(msg))
        publish_inbound_message(msg)
        handle_bot_command(packet, interface)
    except Exception as e:
        log.warning(f"Chat receive error: {e}")


def on_connection_lost(interface, topic=pub.AUTO_TOPIC):
    lost_id = None
    lost_name = None
    with _sense_lock:
        sense_active = _sense_state["active"]
    with connections_lock:
        for node_id, state in connections.items():
            if state.get("iface") is interface:
                if sense_active:
                    log.warning(f"[{node_id}] Connection lost during Sense (USB-CDC reset) — suppressing UI event, reconnecting.")
                else:
                    log.warning(f"[{node_id}] Connection lost.")
                state["status"] = "disconnected"
                state["status_ts"] = time.time()
                state["iface"] = None
                lost_id = node_id
                lost_name = state.get("config", {}).get("name", node_id)
                break
    if lost_id and not sense_active:
        push_to_sse(json.dumps({"type": "node_status", "radio_id": lost_id,
                                "status": "disconnected", "status_ts": time.time(), "name": lost_name}))
    try:
        interface.close()
    except Exception:
        pass
    # Fallback: explicitly close the underlying serial stream in case close() silently failed.
    # Without this, the FD stays open and the exclusive port lock is never released,
    # causing every subsequent reconnect attempt to fail with EAGAIN.
    try:
        stream = getattr(interface, 'stream', None)
        if stream and hasattr(stream, 'close'):
            stream.close()
    except Exception:
        pass
    if lost_id and sense_active:
        # Reconnect immediately (1s settle time for USB) instead of waiting for reconnect_loop
        threading.Timer(1.0, _reconnect_disconnected).start()


# ---------------------------------------------------------------------------
# Port discovery
# ---------------------------------------------------------------------------

def find_port_by_usb_serial(usb_serial, preferred_port=None):
    """Find the current tty device path for a given USB hardware serial number.

    When multiple ports share the same usb_serial (e.g. cheap CP2102 clones that
    all report "0001"), prefer the configured port if it is among the matches so
    two nodes on different physical ports don't both resolve to the same device.
    """
    import serial.tools.list_ports
    matches = [p.device for p in serial.tools.list_ports.comports() if p.serial_number == usb_serial]
    if not matches:
        return None
    if preferred_port and preferred_port in matches:
        return preferred_port
    return matches[0]


# ---------------------------------------------------------------------------
# Connection management
# ---------------------------------------------------------------------------

def _release_port_fds(port):
    """Close any leaked FDs in this process that point to the given serial port.

    When meshtastic.SerialInterface(port) raises or times out, the partially-
    constructed object holds an open serial FD. If that object is not yet GC'd,
    the port stays exclusively locked (EAGAIN) for every subsequent open().
    Scanning /proc/self/fd is the only reliable way to find and close these leaks.
    """
    try:
        real_port = os.path.realpath(port)
        for fd_path in glob.glob('/proc/self/fd/*'):
            try:
                fd_num = int(os.path.basename(fd_path))
                link = os.readlink(fd_path)
                if link == port or link == real_port:
                    os.close(fd_num)
                    log.info(f"Released leaked FD {fd_num} → {link}")
            except (OSError, ValueError):
                pass
    except Exception as e:
        log.debug(f"_release_port_fds({port}): {e}")


# ---------------------------------------------------------------------------
# meshtastic CLI-exit guard
# ---------------------------------------------------------------------------
# meshtastic's util.our_exit() prints a message and raises SystemExit. It is
# CLI-only behaviour, but the library also calls it from code that runs inside
# the serial reader thread (onResponsePosition on a NO_RESPONSE NAK, channel
# config timeouts, sendData validation, node lookups...). The reader catches
# `Exception`, NOT `BaseException`, so a SystemExit there kills the reader
# silently - the interface then publishes connection.lost and OM reconnects.
#
# Symptom seen 2026-09-10: pressing Sense (sendPosition(wantResponse=True))
# made MT radios disconnect/reconnect every time, with no USB event and no
# logged exception. Traceback showed:
#   onResponsePosition -> our_exit -> sys.exit(1)  inside __reader
#
# Replace our_exit with something that raises a normal exception: the reader
# logs it and carries on, and no CLI-only path can ever kill our server again.

def _om_suppress_cli_exit(msg=None, return_value=None, *args, **kwargs):
    text = str(msg) if msg is not None else "meshtastic CLI exit suppressed"
    log.warning("[MT] suppressed meshtastic CLI exit (kept link alive): %s", text)
    raise RuntimeError(text)

def _om_install_cli_exit_guard():
    """Patch every meshtastic module that binds our_exit by name.

    They each do `from meshtastic.util import our_exit`, so patching only the
    util attribute is not enough - the imported name in each module must be
    replaced. Covered: mesh_interface (reader thread!), node, remote_hardware,
    serial_interface, util.
    """
    import importlib
    patched = []
    for modname in ("meshtastic.mesh_interface", "meshtastic.node",
                    "meshtastic.remote_hardware", "meshtastic.serial_interface",
                    "meshtastic.util"):
        try:
            mod = importlib.import_module(modname)
        except Exception as e:  # pragma: no cover - defensive
            log.warning("our_exit guard: could not import %s: %s", modname, e)
            continue
        if hasattr(mod, "our_exit"):
            mod.our_exit = _om_suppress_cli_exit
            patched.append(modname)
    log.info("meshtastic CLI-exit guard installed on: %s", ", ".join(patched) or "none")



def _om_install_serial_close_guard():
    """Swallow the library's close error when OM already closed the stream.

    On disconnect the library's reader thread calls `_disconnected()`, whose body
    closes the stream. OM's reconnect path may have closed it first, and closing a
    closed fd raises `OSError: [Errno 9] Bad file descriptor` - which Python then
    dumps as a full traceback for the thread (seen in the field on every MT
    reconnect). The close is best-effort, so ignore that specific failure.
    """
    try:
        from meshtastic import stream_interface as _si
    except Exception as e:  # pragma: no cover - defensive
        log.warning("serial-close guard: could not import stream_interface: %s", e)
        return
    original = getattr(_si.StreamInterface, "_disconnected", None)
    if original is None or getattr(original, "_om_guarded", False):
        return

    def _guarded(self, *args, **kwargs):
        try:
            return original(self, *args, **kwargs)
        except OSError as e:
            log.debug("[MT] ignored close error on an already-closed serial stream: %s", e)

    _guarded._om_guarded = True
    _si.StreamInterface._disconnected = _guarded
    log.info("meshtastic serial-close guard installed")

_om_install_cli_exit_guard()
_om_install_serial_close_guard()


def send_position_request(iface, channel_index=0):
    """Ask the mesh for positions WITHOUT the library's blocking wait.

    meshtastic's sendPosition(wantResponse=True) transmits, then calls
    waitForPosition(), which raises MeshInterfaceError("Timed out waiting for
    position") when peers do not answer — normal on a mesh where nodes run older
    firmware or simply are not listening. Its response handler is also the CLI one
    that calls util.our_exit() (that killed the serial reader until we guarded it,
    2026-09-10).

    sendData() performs the same transmission (empty Position + want_response on
    the packet) but returns immediately. We pass a no-op response handler, so
    replies arrive as ordinary POSITION_APP packets, which the Sense collector
    already consumes — no stall, no error, no CLI exit.
    """
    from meshtastic.protobuf import mesh_pb2, portnums_pb2
    return iface.sendData(
        mesh_pb2.Position(),
        portNum=portnums_pb2.PortNum.POSITION_APP,
        wantResponse=True,
        onResponse=lambda _packet: None,
        channelIndex=channel_index,
    )


def connect_node(node_cfg):
    node_id = node_cfg["id"]
    node_type = node_cfg.get("type", "serial")
    # Pre-check serial device existence before broadcasting "connecting".
    # If the port file is gone (radio powered off via hardware switch), stay
    # grey (disconnected) instead of flickering yellow on every reconnect retry.
    if node_type == "serial":
        usb_serial_pre = node_cfg.get("usb_serial")
        if usb_serial_pre:
            if not find_port_by_usb_serial(usb_serial_pre, preferred_port=node_cfg.get("port")):
                with connections_lock:
                    connections[node_id] = {"iface": None, "status": "disconnected",
                                            "status_ts": time.time(), "config": node_cfg}
                return
        else:
            pre_port = node_cfg.get("port", "")
            if pre_port and not os.path.exists(pre_port):
                with connections_lock:
                    connections[node_id] = {"iface": None, "status": "disconnected",
                                            "status_ts": time.time(), "config": node_cfg}
                return
    with connections_lock:
        connections[node_id] = {"iface": None, "status": "connecting", "status_ts": time.time(), "config": node_cfg}
        status_ts = connections[node_id]["status_ts"]
    push_to_sse(json.dumps({"type": "node_status", "radio_id": node_id,
                            "status": "connecting", "status_ts": status_ts,
                            "name": node_cfg.get("name", node_id)}))
    iface = None
    if node_type == "tcp":
        host     = node_cfg.get("host", "").strip()
        tcp_port = int(node_cfg.get("tcp_port") or 4403)
        if not host:
            log.warning(f"[{node_id}] TCP node has no host configured")
            with connections_lock:
                connections[node_id]["status"] = "disconnected"
            return
        log.info(f"[{node_id}] Connecting to {host}:{tcp_port} (TCP)...")
        try:
            iface = meshtastic.tcp_interface.TCPInterface(hostname=host, portNumber=tcp_port)
        except Exception as e:
            log.warning(f"[{node_id}] TCP connection failed: {e}")
            with connections_lock:
                connections[node_id]["status"] = "disconnected"
                connections[node_id]["status_ts"] = time.time()
            return
    else:
        usb_serial = node_cfg.get("usb_serial")
        if usb_serial:
            port = find_port_by_usb_serial(usb_serial, preferred_port=node_cfg.get("port"))
            if not port:
                log.info(f"[{node_id}] Device (USB serial {usb_serial}) not found, will retry")
                with connections_lock:
                    connections[node_id]["status"] = "disconnected"
                    connections[node_id]["status_ts"] = time.time()
                return
        else:
            port = node_cfg.get("port", "")
        log.info(f"[{node_id}] Connecting to {port} (serial)...")
        iface = None
        try:
            iface = meshtastic.serial_interface.SerialInterface(port)
        except Exception as e:
            log.warning(f"[{node_id}] Serial connection failed: {e}")
            if iface is not None:
                try:
                    iface.close()
                except Exception:
                    pass
            # Force-release any leaked FDs left by the partially-constructed
            # SerialInterface (the constructor may have opened the port before raising).
            gc.collect()
            _release_port_fds(port)
            with connections_lock:
                connections[node_id]["status"] = "disconnected"
                connections[node_id]["status_ts"] = time.time()
            return
    try:
        msgs_db = None
        try:
            local_num = getattr(iface.myInfo, "my_node_num", None)
            if local_num:
                hex_id  = hex(local_num)[2:]
                msgs_db = os.path.join(DATA_DIR, f"overmesh_msgs_{hex_id}.db")
                init_msgs_db(msgs_db)
        except Exception as e:
            log.warning(f"[{node_id}] Could not set up per-radio DB: {e}")
        # Firmware / hardware / role the radio reported at connect (DeviceMetadata).
        # The library fills iface.metadata during the config handshake; anything
        # it did not report is "unknown".
        radio_info = get_mt_radio_info(iface)
        neighbor_info_cfg = get_mt_neighbor_info_config(iface)
        with connections_lock:
            connections[node_id]["iface"] = iface
            connections[node_id]["status"] = "connected"
            connections[node_id]["status_ts"] = time.time()
            connections[node_id]["radio_info"] = radio_info
            connections[node_id]["neighbor_info"] = neighbor_info_cfg
            if msgs_db:
                connections[node_id]["msgs_db"] = msgs_db
        push_to_sse(json.dumps({"type": "node_status", "radio_id": node_id,
                                "status": "connected", "status_ts": time.time(), "name": node_cfg.get("name", node_id)}))
        if msgs_db:
            node_cfg_live = next((n for n in CONFIG.get("nodes", []) if n["id"] == node_id), None)
            if node_cfg_live and node_cfg_live.get("msgs_db") != msgs_db:
                with CONFIG_LOCK:
                    node_cfg_live["msgs_db"] = msgs_db
                    save_config()
        log.info(f"[{node_id}] Connected.")
        # A radio that appears must match the current Silent Running state: it is
        # silenced if Silent Running is on (it may well have been away when it was
        # switched on), and handed its own tx_enabled back if it was silenced
        # while it was away. See sync_silent_running_on_mt_connect().
        sync_silent_running_on_mt_connect(iface, node_id)
        if msgs_db:
            try:
                loaded = load_messages(node_id)
                with chat_lock:
                    chat_messages[:] = [m for m in chat_messages if m.get("radio_id") != node_id]
                    chat_messages.extend(loaded)
                    chat_messages.sort(key=lambda m: m.get("ts", 0))
                    if len(chat_messages) > 500:
                        chat_messages[:] = chat_messages[-500:]
                log.info(f"[{node_id}] msgs_db={msgs_db}, loaded {len(loaded)} messages")
                # S543 OM-G: node_status "connected" was pushed BEFORE this load,
                # so a page whose SSE opened at a restart fetched an empty list.
                # Tell pages the MT history is now in chat_messages so they fetch
                # it again. A tiny wake-up only: the SSE queue holds 100 events,
                # never push the 500 rows themselves.
                push_to_sse(json.dumps({"type": "mt_history_ready", "radio_id": node_id}))
            except Exception as e:
                log.warning(f"[{node_id}] Could not load messages: {e}")
    except Exception as e:
        log.warning(f"[{node_id}] Connection failed: {e}")
        if iface is not None:
            try:
                iface.close()
            except Exception:
                pass
        with connections_lock:
            connections[node_id]["status"] = "disconnected"


def _is_iface_alive(iface):
    """Check if a serial interface is still open."""
    try:
        if hasattr(iface, 'stream') and iface.stream:
            return iface.stream.is_open
        return iface.myInfo is not None
    except Exception:
        return False


def _reconnect_disconnected():
    """Trigger immediate reconnect for any nodes currently marked disconnected."""
    with connections_lock:
        to_reconnect = [
            state["config"] for state in connections.values()
            if state.get("status") == "disconnected" and state.get("config")
        ]
    for node_cfg in to_reconnect:
        threading.Thread(target=connect_node, args=(node_cfg,), daemon=True).start()


def _check_and_reconnect_iface(iface):
    """Post-Sense health check: handles both clean and silent disconnects for a given iface.
    - If iface is still alive: does nothing.
    - If silent disconnect (status=connected but iface dead): marks disconnected, pushes SSE.
    - Either way, calls _reconnect_disconnected() to start reconnect if needed.
    """
    if _is_iface_alive(iface):
        return
    # Silent disconnect — status is still "connected" but iface is dead
    with connections_lock:
        for node_id, state in connections.items():
            if state.get("iface") is iface and state.get("status") == "connected":
                log.warning(f"[{node_id}] Post-Sense: silent disconnect detected, forcing reconnect.")
                state["status"] = "disconnected"
                state["status_ts"] = time.time()
                state["iface"] = None
                push_to_sse(json.dumps({"type": "node_status", "radio_id": node_id,
                                        "status_ts": state["status_ts"],
                                        "status": "disconnected",
                                        "name": state.get("config", {}).get("name", node_id)}))
                break
    try:
        iface.close()
    except Exception:
        pass
    _reconnect_disconnected()


def health_check_loop():
    """Detect silent disconnects that don't fire the connection.lost event."""
    while True:
        time.sleep(5)
        now = time.time()
        with pending_acks_lock:
            stale = [k for k, v in pending_acks.items() if now - v[2] > 300]
            for k in stale:
                del pending_acks[k]
        with connections_lock:
            to_check = [
                (nid, state.get("iface"))
                for nid, state in connections.items()
                if state.get("status") == "connected" and state.get("iface")
            ]
        reconnect_needed = False
        for node_id, iface in to_check:
            if not iface or _is_iface_alive(iface):
                continue
            log.warning(f"[{node_id}] Health check: silent disconnect detected, forcing reconnect.")
            # Atomically claim ownership before touching the iface so no other
            # thread can use or double-close it.
            node_name = node_id
            with connections_lock:
                if connections.get(node_id, {}).get("iface") is not iface:
                    continue  # another thread already handled this iface
                connections[node_id]["status"] = "disconnected"
                connections[node_id]["status_ts"] = time.time()
                connections[node_id]["iface"] = None
                node_name = connections[node_id].get("config", {}).get("name", node_id)
            reconnect_needed = True
            push_to_sse(json.dumps({
                "type": "node_status",
                "radio_id": node_id,
                "status": "disconnected",
                "status_ts": time.time(),
                "name": node_name,
            }))
            try:
                iface.close()
            except Exception:
                pass
            try:
                stream = getattr(iface, 'stream', None)
                if stream and hasattr(stream, 'close'):
                    stream.close()
            except Exception:
                pass
        if reconnect_needed:
            _reconnect_disconnected()


def reconnect_loop():
    while True:
        time.sleep(5)
        with connections_lock:
            to_reconnect = [
                cfg for cfg in CONFIG["nodes"]
                if cfg.get("enabled", True) and connections.get(cfg["id"], {}).get("status") not in ("connected", "connecting")
            ]
        for node_cfg in to_reconnect:
            threading.Thread(target=connect_node, args=(node_cfg,), daemon=True).start()


# ---------------------------------------------------------------------------
# Interface accessors
# ---------------------------------------------------------------------------

def get_any_iface():
    with connections_lock:
        for state in connections.values():
            if state.get("status") == "connected" and state.get("iface"):
                return state["iface"]
    return None


def get_any_iface_with_id():
    """Return (iface, radio_id) for the first connected radio."""
    with connections_lock:
        for rid, state in connections.items():
            if state.get("status") == "connected" and state.get("iface"):
                return state["iface"], rid
    return None, None


def get_iface_by_radio(radio_id):
    with connections_lock:
        state = connections.get(radio_id)
        if state and state.get("status") == "connected":
            return state.get("iface")
    return None


# --------------------------------------------------------------- Silent Running
# MT is silenced at the FIRMWARE level (lora.tx_enabled = False), unlike MC where
# the gate lives in this app. That makes the flag state on the DEVICE, so it has
# to be reconciled every time a radio appears — which is what these three helpers
# are for. Until 2026-10-16 (S453) the enable path only walked radios that were
# connected at that instant, so a radio that was unplugged or rebooting was never
# silenced, was not in the snapshot, and came back transmitting; and a snapshotted
# radio that was away when Silent Running was switched off kept tx_enabled=False
# for good. Both directions now reconcile on connect.
def _mt_silent_snapshot_read():
    return CONFIG.get("silent_snapshot") or {}


def silence_mt_radio(iface, radio_id):
    """Write tx_enabled=False to one MT radio, remembering its own value first.

    The FIRST value seen is kept: on a reconnect the radio already carries the
    False we wrote, and that must not overwrite the value to restore later.
    Returns True when the radio is silenced.
    """
    try:
        lc = iface.localNode.localConfig
        tx_enabled = bool(getattr(lc.lora, "tx_enabled", True))
        role = int(getattr(lc.device, "role", 0))
    except Exception as e:
        log.warning(f"[silent] MT {radio_id}: cannot read config: {e}")
        return False
    with CONFIG_LOCK:
        snap = CONFIG.setdefault("silent_snapshot", {})
        entry = snap.setdefault(radio_id, {})
        if "tx_enabled" not in entry:
            entry["tx_enabled"] = tx_enabled
            entry["role"] = role        # recorded for diagnosis only, never restored
            save_config()
    if not tx_enabled:
        log.info(f"[silent] MT {radio_id}: already silent (tx_enabled=False)")
        return True
    try:
        lc.lora.tx_enabled = False
        iface.localNode.writeConfig("lora")
    except Exception as e:
        log.warning(f"[silent] MT {radio_id}: silence failed: {e}")
        return False
    log.info(f"[silent] MT {radio_id}: tx_enabled → False (was {entry['tx_enabled']})")
    return True


def restore_mt_radio(iface, radio_id, tx_enabled):
    """Hand a radio its own tx_enabled back and drop it from the snapshot."""
    try:
        lc = iface.localNode.localConfig
        lc.lora.tx_enabled = bool(tx_enabled)
        iface.localNode.writeConfig("lora")
    except Exception as e:
        log.warning(f"[silent] MT {radio_id}: restore failed: {e}")
        return False
    with CONFIG_LOCK:
        snap = CONFIG.get("silent_snapshot") or {}
        snap.pop(radio_id, None)
        if not snap:
            CONFIG.pop("silent_snapshot", None)
        save_config()
    log.info(f"[silent] MT {radio_id}: tx_enabled → {bool(tx_enabled)} (restored)")
    return True


def sync_silent_running_on_mt_connect(iface, radio_id):
    """Make a freshly connected MT radio match the current Silent Running state.

    Called from connect_node for every successful MT connection:
      * Silent Running ON  → silence it now (covers the radio that was away when
        it was switched on, and every reconnect);
      * Silent Running OFF but the radio is in the snapshot → it was silenced
        while it was away and missed the restore, so put its own value back.
    """
    if CONFIG.get("silent_mode"):
        return silence_mt_radio(iface, radio_id)
    saved = _mt_silent_snapshot_read().get(radio_id)
    if not saved:
        return False
    return restore_mt_radio(iface, radio_id, bool(saved.get("tx_enabled", True)))


def resolve_node_name(num):
    """Resolve an integer node number to a short name."""
    hex_id = f"!{num:08x}"
    with connections_lock:
        for state in connections.values():
            iface = state.get("iface")
            if iface and iface.nodes:
                node = iface.nodes.get(num) or iface.nodes.get(str(num))
                if not node:
                    for n in iface.nodes.values():
                        if n.get("user", {}).get("id") == hex_id:
                            node = n
                            break
                if node:
                    user = node.get("user", {})
                    return user.get("shortName") or user.get("longName") or hex_id
    return hex_id
