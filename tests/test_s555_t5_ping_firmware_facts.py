"""S555-T5 (Filip, 2026-12-25): Ping labels + timing follow MeshCore facts.

Firmware evidence (MeshCore checkout on this host):
  * TRACE: src/Mesh.cpp:42-67 appends each hops' heard SNR to pkt->path and
    calls onTraceRecv only when every payload path entry was consumed;
    examples/companion_radio/MyMesh.cpp:855-886 puts [path_hashes][path_snrs]
    [final_snr] on the wire. So each entry's SNR is what THAT hop heard from
    the previous transmitter, and only a direct neighbour's first/last hop
    equals "it hears us / we hear it". With relays, label every hop.
  * DIRECT replies: src/Mesh.cpp:78-110, 334-342 removeSelfFromPath() strips
    each forwarder from packet->path before retransmitting, so a direct-routed
    reply arrives with path '' however many relays it crossed. Only FLOOD
    paths record the hops (src/Mesh.cpp:344-352 routeRecvPacket).
  * REGIONS: src/helpers/RegionMap.cpp:319-353 exportNamesTo() writes '*'
    then ',' then each name + ',' (comma-separated). A glued '*name' must
    still become separate ['*', name] tokens.
  * LOGIN: examples/simple_repeater/MyMesh.cpp:90-140 handleLoginReq with a
    blank password first looks the sender up in the ACL; a blank login that
    returns admin/read-only permissions is an ACL identity, not the guest
    password granting admin.
  * TEMPERATURE: src/MeshCore.h:48 default getMCUTemperature() returns NAN;
    NRF52Board.cpp:298-330 (inherited by T114Board) returns NAN on failure;
    examples/simple_repeater/MyMesh.cpp:253-256 adds a temperature channel
    ONLY when !isnan(). An unsupported board omits the channel; it never sends
    0.0. Therefore 0.0 °C is kept as reported.
  * TIMEOUT: companion RESP_CODE_SENT carries est_timeout ms (MyMesh.cpp:
    888-895, 1583-1593, 1634-1645, 1684-1694, 1725-1735); the library exposes
    it as MSG_SENT.payload['suggested_timeout'] (reader.py:206-214) and its
    req_*_sync uses suggested/800 with min_timeout (commands/binary.py:33-34).
    Ping must not floor that at 6 s on a multi-hop route; it uses the
    suggested timeout with margin, at least login RTT x 1.5, capped under 95 s.

Armed (on pre-T5 code these checks FAIL):
  * relayed trace reports it_hears_us_snr=-10.25 with no per-hop list -> FAILS;
  * direct reply with path '' shows direct/0 hops and no via relay -> FAILS;
  * '*sisi-notsi-goreueurope' parser drops the names -> FAILS;
  * blank admin login has no ACL role/label helper -> FAILS;
  * status timeout has no suggested/RTT-derived wait or wait_s -> FAILS;
  * no late-reply watcher exists -> FAILS.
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

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s555t5-")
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

RADIO = "mc_s555t5"
TARGET_KEY = "6736" + "aa" * 30
RELAY_KEY = "ead8" + "bb" * 30
NOW = int(time.time())


class _Sub:
    def __init__(self):
        self.unsubscribed = False

    def unsubscribe(self):
        self.unsubscribed = True


def _contact(key=TARGET_KEY, name="SI-Krim", ctype=2, **over):
    c = {
        "public_key": key,
        "adv_name": name,
        "type": ctype,
        "out_path_len": 0,
        "out_path": "",
        "out_path_hash_size": 1,
        "out_path_hash_mode": 0,
        "latitude": 46.1,
        "longitude": 14.1,
    }
    c.update(over)
    return c


class _TraceMC:
    def __init__(self, trace_path):
        self.trace_path = trace_path
        self.subs = {}
        self.sent = []
        self.commands = self

    def subscribe(self, event_type, cb):
        self.subs[event_type] = cb
        return _Sub()

    async def send_trace(self, auth_code=0, tag=None, flags=None, path=None):
        self.sent.append({"tag": tag, "flags": flags, "path": bytes(path or b"")})
        if self.trace_path is not None:
            self.subs[mesh_mc.EventType.TRACE_DATA](SimpleNamespace(payload={
                "tag": tag,
                "path": self.trace_path,
                "path_len": len([x for x in self.trace_path if x.get("hash")]),
                "flags": flags,
            }))
        return SimpleNamespace(type=mesh_mc.EventType.MSG_SENT, payload={})


class S555T5FirmwareFactsTests(unittest.TestCase):
    def setUp(self):
        self._old_config = dict(CONFIG)
        CONFIG["silent_mode"] = False
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "T5 radio", "enabled": True}]
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_anon_req_history.clear()
        with mesh_mc._ping_inflight_lock:
            mesh_mc._ping_inflight_guard.clear()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_anon_req_history.clear()
        with mesh_mc._ping_inflight_lock:
            mesh_mc._ping_inflight_guard.clear()
        CONFIG.clear()
        CONFIG.update(self._old_config)

    def _seed(self, mc, contact):
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "T5 radio",
                "status": "connected",
                "mc": mc,
                "node_info": {"public_key": "11" * 32, "path_hash_mode": 1},
                "contacts": {TARGET_KEY: dict(contact), RELAY_KEY: _contact(RELAY_KEY, "SI-LJ Askerceva")},
                "live_contacts": {TARGET_KEY: dict(contact), RELAY_KEY: _contact(RELAY_KEY, "SI-LJ Askerceva")},
            }

    # -- 1. relayed TRACE ----------------------------------------------------
    def test_relayed_trace_lists_each_hop_and_does_not_claim_hears_us(self):
        contact = _contact(out_path_len=1, out_path="ead8", out_path_hash_size=2,
                           out_path_hash_mode=1)
        contacts = {
            TARGET_KEY: contact,
            RELAY_KEY: _contact(RELAY_KEY, "SI-LJ Askerceva"),
        }
        mc = _TraceMC([
            {"hash": "ead8", "snr": -7.0},
            {"hash": "6736", "snr": -10.25},
            {"hash": "ead8", "snr": 1.5},
            {"snr": 7.0},
        ])
        res = asyncio.run(mesh_mc._mc_ping_trace_query(
            RADIO, mc, TARGET_KEY, contact, contacts, {"path_hash_mode": 1},
        ))
        self.assertEqual(res["state"], "ok")
        self.assertTrue(res.get("relayed"), "a relayed trace must be marked relayed")
        self.assertFalse(res.get("direct_neighbour"))
        self.assertIsNone(res.get("it_hears_us_snr"),
                          "a relay hop's SNR must not be claimed as 'it hears us'")
        self.assertIsNone(res.get("we_hear_it_snr"),
                          "the final relay's SNR must not be claimed as 'we hear it'")
        expected = ("us → SI-LJ Askerceva -7.0 dB · "
                    "SI-LJ Askerceva → SI-Krim -10.3 dB · "
                    "SI-Krim → SI-LJ Askerceva +1.5 dB · "
                    "SI-LJ Askerceva → us +7.0 dB")
        self.assertEqual(res.get("hop_text"), expected)
        self.assertEqual(res.get("via_text"), "SI-LJ Askerceva")
        summary = mesh_mc._mc_ping_summary_text({
            "trace": res, "status": {"bat": 4170, "uptime": 3600},
            "reachable": True,
        })
        self.assertIn("Trace via SI-LJ Askerceva", summary)
        self.assertNotIn("Hears us", summary)

    def test_direct_neighbour_trace_keeps_it_hears_us_wording(self):
        contact = _contact(out_path_len=0)
        mc = _TraceMC([{"hash": "6736", "snr": 8.25}, {"snr": -3.5}])
        res = asyncio.run(mesh_mc._mc_ping_trace_query(
            RADIO, mc, TARGET_KEY, contact, {TARGET_KEY: contact},
            {"path_hash_mode": 1},
        ))
        self.assertEqual(res["state"], "ok")
        self.assertTrue(res.get("direct_neighbour"))
        self.assertFalse(res.get("relayed"))
        self.assertEqual(res.get("it_hears_us_snr"), 8.25)
        self.assertEqual(res.get("we_hear_it_snr"), -3.5)
        summary = mesh_mc._mc_ping_summary_text({"trace": res, "reachable": True})
        self.assertIn("Hears us at 8.3 dB", summary)

    # -- 2. direct reply with empty path ------------------------------------
    def test_direct_reply_empty_path_route_info_names_relays_and_never_zero_hops(self):
        fn = getattr(mesh_mc, "_mc_ping_route_back_info", None)
        self.assertIsNotNone(fn, "backend must expose _mc_ping_route_back_info")
        contact = _contact(out_path_len=1, out_path="ead8", out_path_hash_size=2,
                           out_path_hash_mode=1)
        contacts = {TARGET_KEY: contact, RELAY_KEY: _contact(RELAY_KEY, "SI-LJ Askerceva")}
        result = {
            "request": {"out_path": "ead8", "out_path_len": 1, "out_path_hash_size": 2,
                        "direct": True, "flood": False},
            "route_after_login": {"out_path": "ead8", "out_path_len": 1,
                                  "out_path_hash_size": 2, "direct": True},
            "reply": {"reply_captured": True, "reply_path": "", "reply_path_len": 0,
                      "reply_path_hash_size": 2, "reply_rssi": -105, "reply_snr": 6.75,
                      "reply_route_type": "DIRECT"},
            "trace": {"state": "ok", "relayed": True,
                      "relays": [{"hash": "ead8", "name": "SI-LJ Askerceva"}]},
        }
        info = fn(result, contact, contacts)
        self.assertTrue(info.get("direct_routed"))
        self.assertEqual(info.get("hops"), 1)
        self.assertEqual(info.get("relay_names"), ["SI-LJ Askerceva"])
        self.assertIn("stored route (hops not visible in a direct reply)", info.get("route_back_text", ""))
        self.assertIn("via SI-LJ Askerceva", info.get("route_back_text", ""))
        self.assertEqual(info.get("hops_text"), "1 hop via SI-LJ Askerceva")
        self.assertNotIn("direct", info.get("hops_text", "").lower())
        self.assertIn("hops not visible", info.get("route_type_text", "").lower())

    def test_direct_reply_unknown_hops_says_unknown_not_direct(self):
        fn = getattr(mesh_mc, "_mc_ping_route_back_info", None)
        self.assertIsNotNone(fn, "backend must expose _mc_ping_route_back_info")
        result = {
            "request": {"out_path": "", "out_path_len": -1, "flood": True},
            "route_after_login": None,
            "reply": {"reply_captured": True, "reply_path": "", "reply_path_len": 0,
                      "reply_route_type": "DIRECT"},
            "trace": {"state": "skipped"},
        }
        info = fn(result, _contact(), {TARGET_KEY: _contact()})
        self.assertEqual(info.get("hops"), None)
        self.assertEqual(info.get("hops_text"), "unknown")

    def test_full_ping_direct_empty_path_does_not_mutate_stored_route(self):
        class _FakeMC:
            def __init__(self):
                self.commands = self
                self.reset_calls = []
                self.update_calls = []
                self.add_calls = []
                self.logout_calls = []
                self.status_calls = []

            def subscribe(self, event_type, cb):
                return _Sub()

            async def reset_path(self, key):
                self.reset_calls.append(key)
                return SimpleNamespace(type=mesh_mc.EventType.OK, payload={})

            async def update_contact(self, contact):
                self.update_calls.append(contact)
                return SimpleNamespace(type=mesh_mc.EventType.OK, payload={})

            async def add_contact(self, contact):
                self.add_calls.append(contact)
                return SimpleNamespace(type=mesh_mc.EventType.OK, payload={})

            async def send_logout(self, key):
                self.logout_calls.append(key)
                return SimpleNamespace(type=mesh_mc.EventType.OK, payload={})

            async def req_status_sync(self, contact, min_timeout=0, **kw):
                self.status_calls.append(dict(contact or {}))
                return {"pubkey_pre": TARGET_KEY[:12], "bat": 4170, "uptime": 3600,
                        "last_rssi": -105, "last_snr": 6.75}

        mc = _FakeMC()
        contact = _contact(out_path_len=1, out_path="ead8", out_path_hash_size=2,
                           out_path_hash_mode=1, out_path_hash_mode_int=1)
        contact.pop("out_path_hash_mode_int", None)
        self._seed(mc, contact)

        async def fake_login(config_id, prefix, password=None, **kw):
            return {"login": {
                "ok": True, "source": "guest", "blank_guest_login": True,
                "is_admin": False, "acl_permissions": 0,
                "rtt_ms": 3163.8,
                "reply": {"reply_captured": True, "reply_path": "", "reply_path_len": 0,
                          "reply_path_hash_size": 2, "reply_rssi": -105,
                          "reply_snr": 6.75, "reply_route_type": "DIRECT"},
            }}

        async def fake_trace(config_id, mc, full_key, c, contacts, node_info):
            return {
                "state": "ok", "sent": True, "relayed": True,
                "direct_neighbour": False,
                "relays": [{"hash": "ead8", "name": "SI-LJ Askerceva"}],
                "hops": [
                    {"from": "us", "to": "SI-LJ Askerceva", "snr": -7.0},
                    {"from": "SI-LJ Askerceva", "to": "SI-Krim", "snr": -10.25},
                    {"from": "SI-Krim", "to": "SI-LJ Askerceva", "snr": 1.5},
                    {"from": "SI-LJ Askerceva", "to": "us", "snr": 7.0},
                ],
                "hop_text": ("us → SI-LJ Askerceva -7.0 dB · "
                             "SI-LJ Askerceva → SI-Krim -10.3 dB · "
                             "SI-Krim → SI-LJ Askerceva +1.5 dB · "
                             "SI-LJ Askerceva → us +7.0 dB"),
                "via_text": "SI-LJ Askerceva",
                "it_hears_us_snr": None, "we_hear_it_snr": None,
                "path": [], "entries": 3, "target_index": 1,
            }

        async def fake_refresh(config_id, mc, full_key, c, wait_s=2.0):
            return c, {full_key: c, RELAY_KEY: _contact(RELAY_KEY, "SI-LJ Askerceva")}

        async def fake_telemetry(*a, **k):
            return {"state": "no_answer", "sent": True, "readings": [],
                    "battery_v": None, "mcu_temp_c": None,
                    "error": "No answer to the telemetry request.", "wait_s": 12.0}

        async def fake_neighbours(*a, **k):
            return {"state": "no_answer", "sent": True, "count": 0,
                    "results_count": 0, "list": [],
                    "error": "No answer to the neighbours request.", "wait_s": 12.0}

        async def fake_anon_owner(*a, **k):
            return {"reachable": True, "rate_limited": False,
                    "owner": {"name": "SI-Krim", "owner": "", "clock": NOW},
                    "rtt_ms": 3511.8,
                    "reply": {"reply_captured": True, "reply_path": "",
                              "reply_path_len": 0, "reply_path_hash_size": 2,
                              "reply_rssi": -105, "reply_snr": 6.75,
                              "reply_route_type": "DIRECT"},
                    "error": None, "sent": True}

        async def fake_regions(*a, **k):
            return {"ok": True, "state": "ok", "sent": True,
                    "names": ["*", "sisi-notsi-goreueurope"]}

        async def fake_clock(*a, **k):
            return {"ok": True, "state": "ok", "sent": True, "clock": NOW, "features": 0}

        from contextlib import ExitStack
        with ExitStack() as stack:
            for p in [
                mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login),
                mock.patch.object(mesh_mc, "_mc_ping_refresh_contact", new=fake_refresh),
                mock.patch.object(mesh_mc, "_mc_ping_status_query", new=lambda *a, **k: _async_val({
                    "state": "no_answer", "sent": True, "status": None,
                    "error": "No answer to the status request.", "wait_s": 12.0,
                })),
                mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=fake_telemetry),
                mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=fake_neighbours),
                mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=fake_anon_owner),
                mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=fake_regions),
                mock.patch.object(mesh_mc, "_mc_anon_clock_query", new=fake_clock),
                mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=fake_trace),
            ]:
                stack.enter_context(p)
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, TARGET_KEY[:12], password=None))

        self.assertEqual(mc.reset_calls, [], "an empty direct reply path must not reset the stored route")
        self.assertEqual(mc.update_calls, [], "OM must not rewrite the stored route from a direct reply path")
        self.assertEqual(mc.add_calls, [])
        rb = out.get("route_back") or {}
        self.assertEqual(rb.get("hops"), 1)
        self.assertEqual(rb.get("relay_names"), ["SI-LJ Askerceva"])
        self.assertIn("stored route (hops not visible in a direct reply)", rb.get("route_back_text", ""))
        self.assertIn("via SI-LJ Askerceva", rb.get("route_back_text", ""))
        self.assertEqual(out.get("route_after_login", {}).get("hops"), 1)
        self.assertEqual(out.get("route_after_login", {}).get("relay_names"), ["SI-LJ Askerceva"])
        self.assertIn("status_wait_s", out)
        self.assertEqual(out["status_wait_s"], 12.0)
        self.assertEqual(out["telemetry_wait_s"], 12.0)

    # -- 4. regions ---------------------------------------------------------
    def test_regions_parsed_from_real_shaped_payload_and_glued_wildcard(self):
        import struct
        tag = b"\x2a\x00\x00\x00"
        # handleAnonRegionsReq reply after companion strips echoed tag:
        # [clock 4B][exportNamesTo output][NUL]. RegionMap::exportNamesTo
        # writes '*' then ',' then each name + ','.
        raw = tag[:0] + struct.pack("<I", 1700000000) + b"*,sisi-notsi-goreueurope\x00"
        self.assertEqual(mesh_mc._mc_parse_regions_reply(raw.hex()),
                         ["*", "sisi-notsi-goreueurope"])
        # Some replies carry the wildcard glued to the first name.
        glued = struct.pack("<I", 1700000000) + b"*sisi-notsi-goreueurope\x00"
        self.assertEqual(mesh_mc._mc_parse_regions_reply(glued.hex()),
                         ["*", "sisi-notsi-goreueurope"])
        self.assertEqual(
            mesh_mc._mc_parse_regions_reply(
                (struct.pack("<I", 1) + b"*,si,si-lj\x00").hex()),
            ["*", "si", "si-lj"],
        )

    # -- 5. login label -----------------------------------------------------
    def test_blank_acl_admin_login_label(self):
        fn = getattr(mesh_mc, "_mc_ping_login_label", None)
        self.assertIsNotNone(fn, "backend must expose _mc_ping_login_label")
        self.assertEqual(
            fn({"ok": True, "source": "guest", "is_admin": True,
                "permissions": 1, "acl_permissions": 3}),
            "blank login · known to this repeater as admin",
        )
        self.assertEqual(
            fn({"ok": True, "source": "guest", "is_admin": False,
                "permissions": 1, "acl_permissions": 1}),
            "blank login · read-only",
        )
        self.assertEqual(
            fn({"ok": True, "source": "guest", "is_admin": False,
                "permissions": 0, "acl_permissions": 0}),
            "blank login · guest",
        )
        self.assertEqual(
            fn({"ok": True, "source": "saved", "is_admin": True,
                "permissions": 1, "acl_permissions": 3}),
            "saved login · admin",
        )
        self.assertNotIn("blank guest login", fn({
            "ok": True, "source": "guest", "is_admin": True,
            "permissions": 1, "acl_permissions": 3,
        }))

    # -- 6. temperature rule ------------------------------------------------
    def test_temperature_rule_keep_zero_and_absent_is_none(self):
        only_volt = mesh_mc._mc_parse_telemetry_payload([
            {"channel": 1, "type": "voltage", "value": 4.17},
        ])
        self.assertIsNone(only_volt["mcu_temp_c"],
                          "an absent LPP temperature channel must stay None (never 0.0)")
        zero = mesh_mc._mc_parse_telemetry_payload([
            {"channel": 1, "type": "voltage", "value": 4.17},
            {"channel": 1, "type": "temperature", "value": 0.0},
        ])
        self.assertEqual(zero["mcu_temp_c"], 0.0,
                         "0.0 °C is a reported reading; firmware omits unsupported channels")

    # -- 3b. timeout calculation + wait reporting + late replies ------------
    def test_link_wait_uses_suggested_margin_and_login_rtt_cap(self):
        fn = getattr(mesh_mc, "_mc_ping_link_wait_s", None)
        self.assertIsNotNone(fn, "backend must expose _mc_ping_link_wait_s")
        # 21:21 evidence: login rtt 8836.6 ms -> not below 13.25 s
        self.assertAlmostEqual(fn(4000, 8836.6, deadline_mono=time.monotonic() + 90.0),
                               8836.6 / 1000.0 * 1.5, places=2)
        # suggested timeout 12000 ms with 1.25 margin -> 15 s
        self.assertAlmostEqual(fn(12000, 3163.8, deadline_mono=time.monotonic() + 90.0),
                               15.0, places=2)
        # capped by the remaining Ping budget (under the 95 s route limit)
        self.assertLessEqual(fn(60000, 8000, deadline_mono=time.monotonic() + 2.0),
                             2.0)
        # never below the 6 s floor when no data
        self.assertGreaterEqual(fn(0, 0, deadline_mono=time.monotonic() + 90.0), 6.0)

    def test_status_wait_uses_msg_sent_suggested_timeout_and_reports_wait(self):
        class _FakeLibMC:
            def __init__(self):
                self._reader = object()
                self.dispatcher = object()
                self.commands = self
                self.sent = []

            def subscribe(self, event_type, cb):
                return _Sub()

            async def send_binary_req(self, contact, req_type, **kw):
                self.sent.append((dict(contact or {}), req_type, kw))
                return SimpleNamespace(
                    type=mesh_mc.EventType.MSG_SENT,
                    payload={"type": 0, "expected_ack": "01020304",
                             "suggested_timeout": 80},
                )

            async def req_status_sync(self, contact, min_timeout=0, **kw):
                raise AssertionError("real-library path must not fall back to req_status_sync")

        mc = _FakeLibMC()
        old_floor = getattr(mesh_mc, "_MC_PING_LINK_TIMEOUT_FLOOR_S", None)
        mesh_mc._MC_PING_LINK_TIMEOUT_FLOOR_S = 0.05
        try:
            t0 = time.monotonic()
            res = asyncio.run(mesh_mc._mc_ping_status_query(
                RADIO, mc, TARGET_KEY, _contact(), timeout=6.0,
                login_rtt_ms=40.0,
                ping_deadline=time.monotonic() + 80.0,
            ))
            elapsed = time.monotonic() - t0
        finally:
            if old_floor is None:
                try:
                    del mesh_mc._MC_PING_LINK_TIMEOUT_FLOOR_S
                except AttributeError:
                    pass
            else:
                mesh_mc._MC_PING_LINK_TIMEOUT_FLOOR_S = old_floor
        self.assertEqual(res["state"], "no_answer")
        self.assertEqual(len(mc.sent), 1)
        self.assertAlmostEqual(res.get("wait_s", 0.0), 0.1, delta=0.02,
                               msg="80 ms suggested x 1.25 margin = 0.10 s")
        self.assertGreaterEqual(elapsed, 0.09)

    def test_status_accepts_reply_that_arrives_before_msg_sent_returns(self):
        class _RaceMC:
            def __init__(self):
                self._reader = object()
                self.dispatcher = object()
                self.commands = self
                self.cbs = {}

            def subscribe(self, event_type, cb):
                self.cbs[event_type] = cb
                return _Sub()

            async def send_binary_req(self, contact, req_type, **kw):
                raw = bytearray(56)
                raw[0:2] = (4170).to_bytes(2, "little")
                # Generic BINARY_RESPONSE arrives BEFORE MSG_SENT returns.
                self.cbs[mesh_mc.EventType.BINARY_RESPONSE](SimpleNamespace(
                    type=mesh_mc.EventType.BINARY_RESPONSE,
                    payload={"tag": "01020304", "data": raw.hex()},
                ))
                return SimpleNamespace(
                    type=mesh_mc.EventType.MSG_SENT,
                    payload={"type": 0, "expected_ack": "01020304",
                             "suggested_timeout": 80},
                )

        mc = _RaceMC()
        old_floor = getattr(mesh_mc, "_MC_PING_LINK_TIMEOUT_FLOOR_S", None)
        mesh_mc._MC_PING_LINK_TIMEOUT_FLOOR_S = 0.05
        try:
            res = asyncio.run(mesh_mc._mc_ping_status_query(
                RADIO, mc, TARGET_KEY, _contact(), timeout=6.0,
                login_rtt_ms=None, ping_deadline=time.monotonic() + 80.0,
            ))
        finally:
            if old_floor is None:
                try:
                    del mesh_mc._MC_PING_LINK_TIMEOUT_FLOOR_S
                except AttributeError:
                    pass
            else:
                mesh_mc._MC_PING_LINK_TIMEOUT_FLOOR_S = old_floor
        self.assertEqual(res["state"], "ok",
                         "a reply that arrives before the tag is known must not be dropped")
        self.assertEqual(res["status"]["bat"], 4170)

    def test_late_reply_is_logged_not_dropped(self):
        cls = getattr(mesh_mc, "_McPingLateReplies", None)
        self.assertIsNotNone(cls, "backend must expose _McPingLateReplies watcher")

        class _LateMC:
            def __init__(self):
                self.cb = None

            def subscribe(self, event_type, cb):
                self.cb = cb
                return _Sub()

            def fire(self, payload):
                self.cb(SimpleNamespace(type=mesh_mc.EventType.BINARY_RESPONSE,
                                        payload=payload))

        mc = _LateMC()
        watcher = cls(mc, RADIO, TARGET_KEY)
        try:
            watcher.watch("01020304", "status", 12.0, sent_mono=time.monotonic() - 13.0)
            with self.assertLogs(mesh_mc.log, level="INFO") as logs:
                mc.fire({"tag": "01020304", "data": "00" * 56})
            blob = "\n".join(logs.output).lower()
            self.assertIn("late reply", blob)
            self.assertIn("status", blob)
            self.assertIn("12", blob)
        finally:
            watcher.close()


async def _async_val(v):
    return v


if __name__ == "__main__":
    unittest.main()
