"""S555-R: Ping fixes after the Q/Q2 review (login-first, reply matching).

Verified against meshcore-dev/MeshCore main:
  * repeater onAnonDataRecv (examples/simple_repeater/MyMesh.cpp:699-748):
    ANON_REQ REGIONS/OWNER/BASIC answer ONLY when packet->isRouteDirect(); a
    LOGIN is accepted by flood too: handleLoginReq(..., packet->isRouteFlood())
    and a flood reply is createPathReturn() (line ~728-735). LOGIN_OK reply
    starts with the repeater clock `now` (handleLoginReq ~149-150), which the
    companion copies into LOGIN_SUCCESS.server_timestamp
    (examples/companion_radio/MyMesh.cpp:678-703; meshcore reader.py
    LOGIN_SUCCESS).
  * BaseChatMesh::onContactPathRecv stores the learned out_path
    (src/helpers/BaseChatMesh.cpp:364-370) and companion onContactPathUpdated
    pushes 0x81 PATH_UPDATE (companion MyMesh.cpp:396-401); reader.py
    dispatches EventType.PATH_UPDATE.
  * requester tag: sendAnonReq sets tag = getRTCClock()->getCurrentTimeUnique()
    in temp[0:4] (BaseChatMesh.cpp:655-663); repeater echoes sender_timestamp
    first; companion matches tag == pending_req and emits BINARY_RESPONSE with
    that same tag + data[4:] (companion MyMesh.cpp:737-745); reader.py exposes
    MSG_SENT expected_ack and BINARY_RESPONSE payload/attribute tag.
  * RESPONSE/PATH_RETURN payload layout is [dest_hash:1][src_hash:1][MAC:2]
    [cipher] (src/Packet.h:34 PAYLOAD_VER_1, src/Mesh.cpp createDatagram
    503-505 / createPathReturn 462-464, docs/payloads.md); Identity::copyHashTo
    copies the first byte of pub_key (src/Identity.h:19-21, PATH_HASH_SIZE=1
    in src/MeshCore.h:18). The packet path hash size (1/2/3 bytes) is a
    separate field used for packet.path[].
  * logged-in owner info: REQ_TYPE_GET_OWNER_INFO = 0x07 (repeater MyMesh.cpp
    ~61, 453-456) replies "<firmware>\n<node_name>\n<owner_info>" after the
    echoed timestamp the companion strips.

Armed (each test fails on the old Q/Q2 behaviour):
  * order not login-first, or flood anonymous requests still sent -> FAILS;
  * flood-only contact not reported reachable from LOGIN_OK -> FAILS;
  * anonymous not skipped with "skipped: needs a direct route" or an anon
    budget slot spent when skipped -> FAILS;
  * owner info not fetched through logged-in REQ 0x07 when not direct -> FAILS;
  * an unrelated BINARY_RESPONSE taken as the owner/anonymous reply -> FAILS;
  * an overheard RESPONSE row for another node used for SNR/route -> FAILS;
  * RX matching ignoring the path hash size when reading a full packet -> FAILS;
  * login reply SNR/route/RTT not captured -> FAILS;
  * login reply clock not used when anonymous BASIC cannot go -> FAILS.
"""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s555r-")
_TEST_ROOT = Path(_TEST_DIR.name)
_CONFIG_PATH = _TEST_ROOT / "config.json"
_DATA_DIR = _TEST_ROOT / "data"
_DATA_DIR.mkdir(parents=True, exist_ok=True)
_CONFIG_PATH.write_text(
    json.dumps({"nodes": [], "mc_nodes": [], "gps": {}, "silent_mode": False}),
    encoding="utf-8",
)
os.environ.setdefault("OVERMESH_CONFIG", str(_CONFIG_PATH))
os.environ.setdefault("OVERMESH_DATA_DIR", str(_DATA_DIR))
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import mesh_mc  # noqa: E402
from config import CONFIG  # noqa: E402
from state import mc_connections, mc_connections_lock  # noqa: E402

RADIO = "mc_s555r"
KEY = "aa" * 32
OWN_KEY = "11" * 32
NOW = int(time.time())


class _Sub:
    def __init__(self):
        self.unsubscribed = False

    def unsubscribe(self):
        self.unsubscribed = True


class _FakeMC:
    """Minimal fake MeshCore with tag-aware binary events."""

    def __init__(self, anon_plan=None, binary_plan=None):
        self.commands = self
        self.subs = {}
        self.anon_calls = []
        self.binary_calls = []
        self.anon_plan = anon_plan or []      # list of (tag, data_hex)
        self.binary_plan = binary_plan or []  # list of (tag, data_hex)

    def subscribe(self, event_type, cb):
        self.subs.setdefault(event_type, []).append(cb)
        return _Sub()

    def fire(self, event_type, payload, attributes=None):
        ev = SimpleNamespace(payload=dict(payload), attributes=dict(attributes or {}))
        for cb in list(self.subs.get(event_type, [])):
            cb(ev)

    async def send_anon_req(self, contact, req_type, min_timeout=0):
        self.anon_calls.append((dict(contact), req_type, min_timeout))
        for tag, data in self.anon_plan:
            self.fire(mesh_mc.EventType.BINARY_RESPONSE,
                      {"tag": tag, "data": data}, {"tag": tag})
        return SimpleNamespace(
            type=mesh_mc.EventType.MSG_SENT,
            payload={"expected_ack": "aabbccdd"},
            attributes={"expected_ack": "aabbccdd"},
        )

    async def send_binary_req(self, contact, request_type, data=None,
                              context=None, timeout=None, min_timeout=0):
        self.binary_calls.append((dict(contact), request_type, min_timeout))
        for tag, resp_hex in self.binary_plan:
            self.fire(mesh_mc.EventType.BINARY_RESPONSE,
                      {"tag": tag, "data": resp_hex}, {"tag": tag})
        return SimpleNamespace(
            type=mesh_mc.EventType.MSG_SENT,
            payload={"expected_ack": "0a0b0c0d"},
            attributes={"expected_ack": "0a0b0c0d"},
        )


def _contact(ctype=2, **over):
    c = {
        "public_key": KEY,
        "adv_name": "Krim RPTR",
        "type": ctype,
        "out_path_len": 0,
        "out_path": "",
        "out_path_hash_size": 1,
        "out_path_hash_mode": 0,
        "latitude": 46.0,
        "longitude": 14.0,
    }
    c.update(over)
    return c


def _reply_payload_hex(dest_key, src_key, body=b"ciphertext", path_hash_size=1):
    # Payload v1 dest/src hashes are 1-byte (first byte of the pubkey).
    # path_hash_size is deliberately independent of those payload hashes.
    return (bytes.fromhex(dest_key[:2] + src_key[:2]) + b"\x00\x00" + body).hex()


def _owner_data_hex(clock=NOW, name="Krim RPTR", owner="Krim team"):
    return (clock.to_bytes(4, "little")
            + f"{name}\n{owner}".encode("utf-8")).hex()


class S555RPingFixTests(unittest.TestCase):
    def setUp(self):
        self._old_config = dict(CONFIG)
        CONFIG["silent_mode"] = False
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "S555R radio", "enabled": True}]
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_anon_req_history.clear()
        mesh_mc._remote_login_clock_floor.clear()
        mesh_mc._remote_cmd_clock_floor.clear()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_anon_req_history.clear()
        CONFIG.clear()
        CONFIG.update(self._old_config)

    def _seed(self, mc=None, ctype=2, **over):
        contact = _contact(ctype, **over)
        if mc is None:
            mc = _FakeMC()
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "S555R radio",
                "status": "connected",
                "mc": mc,
                "node_info": {"public_key": OWN_KEY, "path_hash_mode": 0},
                "contacts": {KEY: dict(contact)},
                "live_contacts": {KEY: dict(contact)},
            }
        return contact, mc

    # -- 1. unrelated BINARY_RESPONSE must not be taken ----------------------
    def test_unrelated_binary_response_during_anon_wait_is_not_taken(self):
        self._seed()
        mc = _FakeMC(anon_plan=[
            ("deadbeef", _owner_data_hex(name="WRONG NODE", owner="not ours")),
        ])
        out = asyncio.run(mesh_mc._mc_anon_owner_query(
            RADIO, mc, KEY, _contact(2), timeout=0.25
        ))
        self.assertFalse(out["reachable"],
                         "an unrelated BINARY_RESPONSE tag must not count as our reply")
        self.assertIsNone(out["owner"])
        self.assertIn("No answer", out["error"])

        # Unrelated first, then OUR tag: only ours is parsed.
        mc2 = _FakeMC(anon_plan=[
            ("deadbeef", _owner_data_hex(name="WRONG NODE", owner="not ours")),
            ("aabbccdd", _owner_data_hex(name="Krim RPTR", owner="Krim team")),
        ])
        out2 = asyncio.run(mesh_mc._mc_anon_owner_query(
            RADIO, mc2, KEY, _contact(2), timeout=0.25
        ))
        self.assertTrue(out2["reachable"])
        self.assertEqual(out2["owner"]["name"], "Krim RPTR")
        self.assertEqual(out2["owner"]["owner"], "Krim team")

    # -- 2. RX row matching by dest/src hash, path hash size aware -----------
    def test_overheard_response_row_for_another_node_is_not_used_for_snr(self):
        overheard = {
            "payload_typename": "RESPONSE", "payload_type": 1, "payload_ver": 0,
            "path_hash_size": 1, "path_len": 1, "path": "bb",
            "pkt_payload": _reply_payload_hex(OWN_KEY, "ff" * 32),
            "snr": -120.0, "rssi": -130, "route_typename": "DIRECT",
            "recv_time": NOW,
        }
        matching = {
            "payload_typename": "RESPONSE", "payload_type": 1, "payload_ver": 0,
            "path_hash_size": 1, "path_len": 1, "path": "aa",
            "pkt_payload": _reply_payload_hex(OWN_KEY, KEY),
            "snr": 7.5, "rssi": -71, "route_typename": "DIRECT",
            "recv_time": NOW,
        }
        now_wall = int(time.time())
        overheard["recv_time"] = now_wall
        matching["recv_time"] = now_wall
        self.assertIsNone(
            mesh_mc._mc_pick_owner_reply_rx(
                [(time.monotonic(), overheard)], now_wall, own_key=OWN_KEY,
                peer_key=KEY, sent_mono=0.0,
            ),
            "an overheard RESPONSE from another node must never be picked",
        )
        picked = mesh_mc._mc_pick_owner_reply_rx(
            [(time.monotonic(), overheard), (time.monotonic(), matching)],
            now_wall, own_key=OWN_KEY, peer_key=KEY, sent_mono=0.0,
        )
        self.assertEqual(picked["snr"], 7.5)
        self.assertEqual(picked["path"], "aa")
        fields = mesh_mc._mc_owner_rx_fields(None)
        self.assertFalse(fields["reply_captured"])
        self.assertIsNone(fields["reply_snr"])
        self.assertIsNone(fields["reply_path_len"])

    def test_rx_match_uses_path_hash_size_when_parsing_full_packet(self):
        # Full raw MeshCore packet: header (DIRECT + RESPONSE) | path_byte with
        # 1 hop at 2 bytes/hash | 2-byte relay hash | payload.
        payload = bytes.fromhex(_reply_payload_hex(OWN_KEY, KEY))
        full = (bytes([0x02 | (1 << 2), ((2 - 1) << 6) | 1])
                + bytes.fromhex("aabb") + payload)
        row = {
            "payload_typename": "RESPONSE", "payload_type": 1, "payload_ver": 0,
            "path_hash_size": 2, "path_len": 1, "payload": full.hex(),
            "snr": 4.25, "rssi": -80, "route_typename": "DIRECT",
            "recv_time": NOW,
        }
        self.assertTrue(
            mesh_mc._mc_reply_rx_matches(row, OWN_KEY, KEY),
            "path_hash_size must be used to skip packet.path[] when extracting "
            "the payload from the full packet (payload dest/src hashes stay 1B)",
        )
        wrong_src = dict(row)
        wrong_src["payload"] = (
            bytes([0x02 | (1 << 2), ((2 - 1) << 6) | 1])
            + bytes.fromhex("aabb")
            + bytes.fromhex(_reply_payload_hex(OWN_KEY, "ee" * 32))
        ).hex()
        self.assertFalse(mesh_mc._mc_reply_rx_matches(wrong_src, OWN_KEY, KEY))

    # -- 3. login reply capture: SNR/RSSI/route/RTT and clock ---------------
    def test_login_ok_captures_own_reply_and_clock(self):
        class _Dispatcher:
            async def wait_for_event(self, event_type, attribute_filters=None, timeout=None):
                await asyncio.sleep(0.01)
                return SimpleNamespace(
                    type=mesh_mc.EventType.LOGIN_SUCCESS,
                    payload={
                        "permissions": 1, "is_admin": False,
                        "pubkey_prefix": KEY[:12],
                        "server_timestamp": NOW - 5,
                    },
                )

        class _Commands:
            dispatcher = _Dispatcher()

            async def send_login(self, dst, password):
                # Simulate the companion pushing RX_LOG_DATA for the PATH_RETURN
                # reply with matching outer dest/src hashes.
                mc.fire(mesh_mc.EventType.RX_LOG_DATA, {
                    "payload_typename": "PATH", "payload_type": 8,
                    "payload_ver": 0, "path_hash_size": 1, "path_len": 1,
                    "path": "aa",
                    "pkt_payload": _reply_payload_hex(OWN_KEY, KEY),
                    "snr": 9.25, "rssi": -77, "route_typename": "FLOOD",
                    "recv_time": int(time.time()),
                })
                return SimpleNamespace(type=mesh_mc.EventType.MSG_SENT, payload={})

        class _Mc:
            commands = _Commands()
            subs = {}

            def subscribe(self, event_type, cb):
                self.subs.setdefault(event_type, []).append(cb)
                return _Sub()

            def fire(self, event_type, payload):
                for cb in list(self.subs.get(event_type, [])):
                    cb(SimpleNamespace(payload=dict(payload)))

        mc = _Mc()
        out = asyncio.run(mesh_mc._remote_login_async(
            mc, KEY, "", timeout=1, capture_reply=True, own_key=OWN_KEY,
        ))
        self.assertTrue(out["ok"])
        self.assertEqual(out["server_timestamp"], NOW - 5)
        self.assertGreaterEqual(out["rtt_ms"], 0)
        self.assertTrue(out["reply"]["reply_captured"])
        self.assertEqual(out["reply"]["reply_snr"], 9.25)
        self.assertEqual(out["reply"]["reply_rssi"], -77)
        self.assertEqual(out["reply"]["reply_path_len"], 1)

    def test_unrelated_login_success_from_other_prefix_is_not_accepted(self):
        class _Dispatcher:
            async def wait_for_event(self, event_type, attribute_filters=None, timeout=None):
                return SimpleNamespace(
                    type=mesh_mc.EventType.LOGIN_SUCCESS,
                    payload={"permissions": 1, "is_admin": False,
                             "pubkey_prefix": "bbbbbbbbbbbb",
                             "server_timestamp": NOW},
                )

        class _Commands:
            dispatcher = _Dispatcher()

            async def send_login(self, dst, password):
                return SimpleNamespace(type=mesh_mc.EventType.MSG_SENT, payload={})

        mc = SimpleNamespace(commands=_Commands())
        out = asyncio.run(mesh_mc._remote_login_async(
            mc, KEY, "", timeout=1, capture_reply=False, own_key=OWN_KEY,
        ))
        self.assertFalse(out["ok"],
                         "another node's LOGIN_SUCCESS must never be our reachability")
        self.assertIn("no reply", out["error"].lower())

    # -- 4. logged-in owner info REQ 0x07 matching ---------------------------
    def test_logged_in_owner_info_uses_req_0x07_and_matches_tag(self):
        self._seed()
        resp = ("v1.18\nKrim RPTR\nKrim team").encode("utf-8").hex()
        mc = _FakeMC(binary_plan=[
            ("deadbeef", "WRONG\nWrong node\nnot ours".encode("utf-8").hex()),
            ("0a0b0c0d", resp),
        ])
        out = asyncio.run(mesh_mc._mc_ping_owner_info_query(
            RADIO, mc, KEY, _contact(2), timeout=0.25
        ))
        self.assertEqual(out["state"], "ok")
        self.assertEqual(out["name"], "Krim RPTR")
        self.assertEqual(out["owner"], "Krim team")
        self.assertEqual(out["firmware"], "v1.18")
        self.assertEqual(mc.binary_calls[0][1].value, 0x07)

        mc_none = _FakeMC(binary_plan=[("deadbeef", resp)])
        out_none = asyncio.run(mesh_mc._mc_ping_owner_info_query(
            RADIO, mc_none, KEY, _contact(2), timeout=0.2
        ))
        self.assertEqual(out_none["state"], "no_answer")

    # -- 5. flood-only contact: LOGIN first, anon skipped, owner via REQ -----
    def test_flood_only_ping_login_first_anon_skipped_owner_via_login_req(self):
        contact, mc = self._seed(out_path_len=-1, out_path="")
        order = []
        login_calls = []

        login_reply = {
            "reply_path": "", "reply_path_len": 0, "reply_path_hash_size": 1,
            "reply_rssi": -88, "reply_snr": 6.5, "reply_route_type": "FLOOD",
            "reply_payload_type": "PATH", "reply_recv_time": NOW,
            "reply_captured": True,
        }

        async def fake_login(config_id, prefix, password=None, do_login=False,
                             login_only=False, capture_reply=False, **kw):
            order.append("login")
            login_calls.append({"password": password, "capture_reply": capture_reply})
            return {"login": {
                "ok": True, "is_admin": False, "permissions": 0,
                "server_timestamp": NOW - 12,
                "rtt_ms": 42.0,
                "reply": dict(login_reply),
            }}

        async def fake_refresh(config_id, mc, full_key, contact, wait_s=2.0):
            return contact, {KEY: contact}

        async def fake_status(*a, **k):
            order.append("status")
            return {"state": "ok", "sent": True,
                    "status": {"bat": 3900, "uptime": 3600}, "error": None}

        async def fake_telem(*a, **k):
            order.append("telemetry")
            return {"state": "ok", "sent": True, "readings": [],
                    "battery_v": 3.9, "mcu_temp_c": 21.0, "error": None}

        async def fake_nb(*a, **k):
            order.append("neighbours")
            return {"state": "ok", "sent": True, "count": 0, "results_count": 0,
                    "list": [], "error": None}

        async def fake_owner_req(*a, **k):
            order.append("owner_info")
            return {"state": "ok", "sent": True, "name": "Krim RPTR",
                    "owner": "Krim team", "firmware": "v1.18", "rtt_ms": 55.0,
                    "error": None}

        async def fake_trace(*a, **k):
            order.append("trace")
            return {"state": "skipped", "sent": False,
                    "reason": "no known route, trace skipped"}

        anon_owner = mock.AsyncMock()
        anon_regions = mock.AsyncMock()
        anon_clock = mock.AsyncMock()

        with mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_refresh_contact", new=fake_refresh), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=fake_status), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=fake_telem), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=fake_nb), \
             mock.patch.object(mesh_mc, "_mc_ping_owner_info_query", new=fake_owner_req), \
             mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=fake_trace), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=anon_owner), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=anon_regions), \
             mock.patch.object(mesh_mc, "_mc_anon_clock_query", new=anon_clock):
            out = asyncio.run(mesh_mc._ping_mc_node_async(
                RADIO, KEY[:12], password=None))

        self.assertEqual(order, ["login", "status", "telemetry", "neighbours",
                                 "owner_info", "trace"])
        self.assertEqual(login_calls[0]["password"], "",
                         "no saved password -> blank guest login first")
        self.assertTrue(login_calls[0]["capture_reply"],
                        "Ping must ask the login helper to capture its reply")
        self.assertTrue(out["reachable"], "LOGIN_OK alone proves reachable")
        self.assertEqual(out["login"]["source"], "guest")
        self.assertEqual(out["login"]["rtt_ms"], 42.0)
        self.assertEqual(out["login"]["reply"]["reply_snr"], 6.5)
        self.assertEqual(out["login"]["reply"]["reply_rssi"], -88)
        self.assertEqual(out["owner"]["name"], "Krim RPTR")
        self.assertEqual(out["owner"]["source"], "login_req")
        for sec in ("owner", "regions"):
            self.assertEqual(out["anonymous"][sec]["state"], "skipped")
            self.assertEqual(out["anonymous"][sec]["note"],
                             "skipped: needs a direct route")
        # Anonymous BASIC could not go: clock comes from the login reply.
        self.assertEqual(out["anonymous"]["clock"]["state"], "ok")
        self.assertEqual(out["anonymous"]["clock"]["source"], "login")
        self.assertEqual(out["anonymous"]["clock"]["clock"], NOW - 12)
        self.assertEqual(anon_owner.await_count, 0)
        self.assertEqual(anon_regions.await_count, 0)
        self.assertEqual(anon_clock.await_count, 0)
        self.assertEqual(out["tx_breakdown"]["anon_owner"], 0)
        self.assertEqual(out["tx_breakdown"]["anon_clock"], 0)
        self.assertEqual(out["tx_breakdown"]["anon_regions"], 0)
        self.assertEqual(out["tx_breakdown"]["owner_info"], 1)
        self.assertEqual(mesh_mc._mc_anon_req_history, {},
                         "skipped anonymous steps must spend no 4/180 s budget")
        self.assertEqual(out["air_packets"], 5,
                         "login + status + telemetry + neighbours + owner_info")

    # -- 6. PATH_RETURN/PATH_UPDATE makes later steps direct ----------------
    def test_login_path_update_makes_anon_and_trace_run_direct(self):
        self._seed(out_path_len=-1, out_path="")
        order = []

        async def fake_login(config_id, prefix, password=None, do_login=False,
                             login_only=False, capture_reply=False, **kw):
            order.append("login")
            # Companion PATH_RETURN -> PATH_UPDATE -> OM contact refresh.
            with mc_connections_lock:
                c = mc_connections[RADIO]["contacts"][KEY]
                c["out_path_len"] = 0
                c["out_path"] = ""
            return {"login": {"ok": True, "server_timestamp": NOW,
                              "rtt_ms": 30.0,
                              "reply": {"reply_captured": True, "reply_snr": 5.0,
                                        "reply_rssi": -90, "reply_path": "",
                                        "reply_path_len": 0, "reply_path_hash_size": 1}}}

        async def fake_owner(*a, **k):
            order.append("owner")
            return {"reachable": True, "rate_limited": False,
                    "owner": {"name": "Krim RPTR", "owner": "Krim team", "clock": NOW},
                    "rtt_ms": 50.0, "reply": {"reply_captured": True, "reply_snr": 7.0,
                                               "reply_rssi": -70, "reply_path": "",
                                               "reply_path_len": 0, "reply_path_hash_size": 1},
                    "error": None, "sent": True}

        async def fake_regions(*a, **k):
            order.append("regions")
            return {"ok": True, "state": "ok", "sent": True, "names": ["si"]}

        async def fake_status(*a, **k):
            order.append("status")
            return {"state": "ok", "sent": True, "status": {"bat": 4000}, "error": None}

        async def fake_telem(*a, **k):
            order.append("telemetry")
            return {"state": "ok", "sent": True, "readings": [],
                    "battery_v": 4.0, "mcu_temp_c": 20.0, "error": None}

        async def fake_nb(*a, **k):
            order.append("neighbours")
            return {"state": "ok", "sent": True, "count": 0, "results_count": 0,
                    "list": [], "error": None}

        async def fake_trace(*a, **k):
            order.append("trace")
            return {"state": "ok", "sent": True, "it_hears_us_snr": 6.0,
                    "we_hear_it_snr": 5.0, "relays": [], "path": []}

        with mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=fake_status), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=fake_telem), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=fake_nb), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=fake_owner), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=fake_regions), \
             mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=fake_trace):
            out = asyncio.run(mesh_mc._ping_mc_node_async(
                RADIO, KEY[:12], password=None))

        self.assertTrue(out["route_after_login"]["direct"])
        self.assertEqual(order, ["login", "status", "telemetry", "neighbours",
                                 "owner", "regions", "trace"])
        self.assertEqual(out["anonymous"]["owner"]["state"], "ok")
        self.assertEqual(out["owner_source"], "anonymous")
        self.assertEqual(out["trace"]["state"], "ok")

    # -- 7. silent login on a direct contact still runs anonymous ------------
    def test_silent_guest_login_direct_contact_still_runs_anonymous(self):
        self._seed(out_path_len=0)
        order = []

        async def fake_login(config_id, prefix, password=None, do_login=False,
                             login_only=False, capture_reply=False, **kw):
            order.append("login")
            return {"login": {"ok": False, "error": "Login timed out (no reply)"}}

        async def fake_owner(*a, **k):
            order.append("owner")
            return {"reachable": True, "rate_limited": False,
                    "owner": {"name": "Krim RPTR", "owner": "Krim team", "clock": NOW},
                    "rtt_ms": 80.0, "reply": {}, "error": None, "sent": True}

        async def fake_regions(*a, **k):
            order.append("regions")
            return {"ok": True, "state": "ok", "sent": True, "names": ["si"]}

        async def fake_trace(*a, **k):
            order.append("trace")
            return {"state": "skipped", "sent": False,
                    "reason": "no known route, trace skipped"}

        with mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=fake_owner), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=fake_regions), \
             mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=fake_trace):
            out = asyncio.run(mesh_mc._ping_mc_node_async(
                RADIO, KEY[:12], password=None))

        self.assertEqual(order, ["login", "owner", "regions", "trace"],
                         "silent login must not stop direct anonymous steps")
        self.assertTrue(out["reachable"])
        self.assertEqual(out["status_state"], "login_no_answer_reachable")
        self.assertEqual(out["status_message"],
                         "No answer to the guest login: this repeater most likely has a "
                         "guest password. Status needs a login.")
        self.assertEqual(out["anonymous"]["owner"]["state"], "ok")


if __name__ == "__main__":
    unittest.main()
