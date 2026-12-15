"""
Shared mutable globals — imported by every other module.
This module must NOT import from any other overmesh module (except config)
to keep the dependency graph acyclic.
"""
import threading

# ---------------------------------------------------------------------------
# Node connections (Meshtastic)
# ---------------------------------------------------------------------------

connections      = {}
connections_lock = threading.Lock()

# Real packet receive times observed by OverMesh, keyed by (radio_id, node_id).
# Meshtastic's nodeDB lastHeard can be radio-clock based and may look fresh again
# after a browser refresh; this cache keeps the UI on host-observed packet time.
mt_last_heard      = {}
mt_last_heard_lock = threading.Lock()

# How each MT node was last heard: (radio_id, node_id) -> True if the most
# recent packet arrived via an MQTT uplink, False if heard directly over RF.
# Guarded by mt_last_heard_lock (written in the same critical section).
mt_via_mqtt        = {}

# Last relay byte (MeshPacket.relay_node, non-zero only) seen on a packet from
# each MT node: (radio_id, node_id) -> int 1..255 or None. Firmware 2.6+ puts
# the LAST BYTE of the relaying node's number here (0 = direct/unknown/old
# firmware). Guarded by mt_last_heard_lock.
mt_last_relay      = {}

# Last position packet info per node, keyed by (radio_id, node_id):
# {source, lat, lon, ts}. The meshtastic lib's nodeDB drops the proto
# locationSource field, so OM captures it here from the raw packet path to
# tell real-GPS positions (LOC_INTERNAL/EXTERNAL) from fixed/user-set ones
# (LOC_MANUAL) and to notice when a node's position actually changes
# (trackers / moving nodes). Guarded by mt_last_heard_lock.
mt_node_position   = {}

# ---------------------------------------------------------------------------
# MeshCore connections
# mc_connections[config_id] = {
#   "mc": MeshCore instance (or None),
#   "status": "connected" | "disconnected" | "connecting",
#   "config": node_cfg dict,
#   "node_id": pubkey prefix (12 hex chars) once connected,
#   "node_info": SELF_INFO payload dict,
#   "contacts": {pubkey: contact_dict},
# }
# ---------------------------------------------------------------------------

mc_connections      = {}
mc_connections_lock = threading.Lock()

# ---------------------------------------------------------------------------
# Chat + SSE
# ---------------------------------------------------------------------------

chat_messages     = []          # rolling buffer, last 500
chat_lock         = threading.Lock()
sse_clients       = []          # queues, evicted only when stale in push_to_sse()
sse_lock          = threading.Lock()
_sse_queue_last_ok  = {}          # id(q) -> last successful enqueue; tracks stale/full ghost queues
pending_acks      = {}          # packet_id -> (msg_id, radio_id, ts)
pending_acks_lock = threading.Lock()

# ---------------------------------------------------------------------------
# Waypoints + Notes
# ---------------------------------------------------------------------------

waypoints_cache = {}
waypoints_lock  = threading.Lock()

notes_cache = {}
notes_lock  = threading.Lock()

# ---------------------------------------------------------------------------
# Traceroute
# ---------------------------------------------------------------------------

traceroute_lock = threading.Lock()

# Pending traceroute response slot.
# api_traceroute sets this before sending the TR request; on_text_receive in
# mesh.py reads it and calls done.set() when the TRACEROUTE_APP packet arrives.
# This avoids per-request pub.subscribe/unsubscribe which can silently fail.
_tr_pending_lock = threading.Lock()
_tr_pending      = {"node_id": None, "radio_id": None, "done": None, "result": None,
                    "started_at": None, "timeout": 30, "token": None,
                    "cancelled": False}

# ---------------------------------------------------------------------------
# Bot
# ---------------------------------------------------------------------------

bot_activity      = []
bot_activity_lock = threading.Lock()

_bot_config_cache      = {}     # {radio_id_or_None: config_dict}
_bot_config_cache_lock = threading.Lock()

_motd_last_sent_per_radio = {}          # {radio_id: last_fired_timestamp}
_motd_event               = threading.Event()   # wake scheduler early on config change

# ---------------------------------------------------------------------------
# Own-radio telemetry (S543 OM-INFO)
# ---------------------------------------------------------------------------
# Latest LocalStats + deviceMetrics captured from TELEMETRY_APP packets sent by
# EACH OWN Meshtastic radio (packet from == that radio's myInfo.my_node_num).
# Memory only: last values survive a page reload (served by the API) but a
# process restart clears them until the radio sends again.
#   {radio_id: {
#       "node_num": int,
#       "local_stats": {...} | None, "local_stats_ts": int, "local_stats_mono": float,
#       "device_metrics": {...} | None, "device_metrics_ts": int, "device_metrics_mono": float,
#       "last_fetch_attempt_ts": float,
#   }}
mt_own_stats      = {}
mt_own_stats_lock = threading.Lock()
mt_own_stats_cond = threading.Condition(mt_own_stats_lock)
