"""S555-Q2: full repeater/room-server Ping panel (trace + anon + guest).

Verified against meshcore-dev/MeshCore (examples/simple_repeater/MyMesh.cpp):
  * blank login = guest on a stock repeater: guest_password defaults to ""
    (src/helpers/CommonCLI.h:228-234, line 231) and handleLoginReq accepts
    strcmp(data, _prefs.guest_password)==0 -> PERM_ACL_GUEST (lines 90-111);
  * ANON_REQ REGIONS/OWNER/BASIC only answer direct and share
    anon_limiter(4, 180) (lines 147-209, 584-589, 869);
  * OWNER reply carries node_name + owner_info and the repeater clock
    (lines 165-182); STATUS includes batt_milli_volts and every counter
    (lines 216-239); TELEMETRY gives guest battery V + MCU temperature
    (lines 240-261); NEIGHBOURS has no role check (lines 276-371);
  * TRACE path is out + target + reversed out; each hop appends the SNR it
    heard and the companion adds the final SNR we heard (src/Mesh.cpp:42-67,
    693-715; companion MyMesh.cpp:855-886).

Armed:
  * blank guest login not used when no saved password -> FAILS;
  * saved login not preferred / replaced by blank -> FAILS;
  * silent guest login not reported as "No answer to the guest login: this
    repeater most likely has a guest password. Status needs a login." or
    status packets still sent -> FAILS;
  * battery % not clamped at 3.30 V / 4.20 V -> FAILS;
  * clock >5 min off not flagged "clock wrong" -> FAILS;
  * any section without data not showing "no answer" -> FAILS;
  * summary line missing "Hears us at ... · battery ... · up ..." -> FAILS;
  * no known route still transmitting a trace -> FAILS;
  * guest logout missing -> FAILS.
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

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s555q2-")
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

RADIO = "mc_s555q2"
KEY = "aa" * 32
NOW = int(time.time())


class _Sub:
    def __init__(self):
        self.unsubscribed = False

    def unsubscribe(self):
        self.unsubscribed = True


class _TraceMC:
    """Fake MeshCore for the TRACE query only."""

    def __init__(self, trace_path=None):
        self.trace_path = trace_path
        self.subs = {}
        self.sent = []
        self.commands = self

    def subscribe(self, event_type, cb):
        self.subs[event_type] = cb
        return _Sub()

    async def send_trace(self, auth_code=0, tag=None, flags=None, path=None):
        self.sent.append({
            "auth_code": auth_code, "tag": tag, "flags": flags,
            "path": bytes(path or b""),
        })
        if self.trace_path is not None:
            self.subs[mesh_mc.EventType.TRACE_DATA](SimpleNamespace(payload={
                "tag": tag, "path": self.trace_path,
                "path_len": len([x for x in self.trace_path if x.get("hash")]),
                "flags": flags,
            }))
        return SimpleNamespace(type=mesh_mc.EventType.MSG_SENT, payload={})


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


class S555Q2PingTests(unittest.TestCase):
    def setUp(self):
        self._old_config = dict(CONFIG)
        CONFIG["silent_mode"] = False
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "S555Q2 radio", "enabled": True}]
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
            mc = SimpleNamespace(commands=SimpleNamespace())
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "S555Q2 radio",
                "status": "connected",
                "mc": mc,
                "node_info": {"path_hash_mode": 0},
                "contacts": {KEY: dict(contact)},
                "live_contacts": {KEY: dict(contact)},
            }
        return contact, mc

    def _owner_ok(self, clock=NOW):
        async def fake(*a, **k):
            return {
                "reachable": True, "rate_limited": False,
                "owner": {"name": "Krim RPTR", "owner": "Krim team", "clock": clock},
                "rtt_ms": 100.0,
                "reply": {"reply_path": "", "reply_path_len": 0, "reply_path_hash_size": 1,
                          "reply_rssi": -70, "reply_snr": 7.5, "reply_route_type": "DIRECT"},
                "error": None, "sent": True,
            }
        return fake

    def _trace_plan(self, state="ok"):
        async def fake(*a, **k):
            if state == "skipped":
                return {"state": "skipped", "sent": False,
                        "reason": "no known route, trace skipped",
                        "it_hears_us_snr": None, "we_hear_it_snr": None}
            if state != "ok":
                return {"state": "no_answer", "sent": True,
                        "note": "no answer (no trace came back)",
                        "it_hears_us_snr": None, "we_hear_it_snr": None}
            return {"state": "ok", "sent": True, "it_hears_us_snr": 8.25,
                    "we_hear_it_snr": -3.5, "relays": [], "path": []}
        return fake

    def _regions_ok(self):
        async def fake(*a, **k):
            return {"ok": True, "state": "ok", "sent": True, "names": ["si"]}
        return fake

    def _status(self, state="ok", status=None):
        async def fake(*a, **k):
            return {"state": state, "sent": state == "ok",
                    "status": status if status is not None else {
                        "pubkey_pre": KEY[:12], "bat": 3900, "uptime": 3660,
                        "noise_floor": -83, "last_rssi": -51, "last_snr": 13.5,
                        "nb_recv": 10, "nb_sent": 9,
                    },
                    "error": None if state == "ok" else "No answer to the status request."}
        return fake

    def _telemetry(self, state="ok"):
        async def fake(*a, **k):
            return {"state": state, "sent": state == "ok",
                    "readings": [{"channel": 1, "type": "voltage", "value": 3.91},
                                 {"channel": 1, "type": "temperature", "value": 22.5}],
                    "battery_v": 3.91 if state == "ok" else None,
                    "mcu_temp_c": 22.5 if state == "ok" else None,
                    "error": None if state == "ok" else "No answer to the telemetry request."}
        return fake

    def _neighbours(self, state="ok"):
        async def fake(*a, **k):
            return {"state": state, "sent": state == "ok",
                    "count": 2, "results_count": 2,
                    "list": [{"pubkey": "bbbb", "snr": 6.5},
                             {"pubkey": "cccc", "snr": 2.0}],
                    "error": None if state == "ok" else "No answer to the neighbours request."}
        return fake

    def _run_ping(self, password=None, login=None, owner_clock=NOW,
                  trace_state="ok", status_state="ok", telemetry_state="ok",
                  neighbours_state="ok", logout_mock=None):
        mc = SimpleNamespace(commands=SimpleNamespace())
        if logout_mock is not None:
            mc.commands.send_logout = logout_mock
        self._seed(mc=mc, ctype=2, out_path_len=0)
        login_calls = []

        async def fake_login(config_id, prefix, password=None, do_login=False, login_only=False):
            login_calls.append({"password": password, "do_login": do_login, "login_only": login_only})
            if login is not None:
                return {"login": login}
            return {"login": {"ok": True, "is_admin": False, "permissions": 0}}

        with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_plan(trace_state)), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=self._owner_ok(owner_clock)), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=self._regions_ok()), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=self._status(status_state)), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=self._telemetry(telemetry_state)), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=self._neighbours(neighbours_state)):
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password=password))
        return out, login_calls

    # -- guest / saved login ------------------------------------------------
    def test_blank_guest_login_used_when_no_saved_login_and_logged_out(self):
        logout = mock.AsyncMock(return_value=SimpleNamespace(type=mesh_mc.EventType.OK))
        out, login_calls = self._run_ping(password=None, logout_mock=logout)
        self.assertEqual(login_calls[0]["password"], "",
                         "no saved password -> blank guest login")
        self.assertEqual(out["login"]["source"], "guest")
        self.assertTrue(out["login"]["blank_guest_login"])
        self.assertEqual(out["status_state"], "ok")
        self.assertEqual(logout.await_count, 1,
                         "guest session must be closed with the library send_logout")
        logout.assert_awaited_with(KEY)
        self.assertTrue(out["logout"]["ok"])

    def test_saved_login_preferred_over_blank_and_no_guest_logout(self):
        logout = mock.AsyncMock()
        out, login_calls = self._run_ping(
            password="saved-secret", logout_mock=logout,
            login={"ok": True, "is_admin": True, "permissions": 3},
        )
        self.assertEqual(login_calls[0]["password"], "saved-secret",
                         "saved RPTR Manage password must be used instead of blank")
        self.assertEqual(out["login"]["source"], "saved")
        self.assertFalse(out["login"]["blank_guest_login"])
        self.assertEqual(logout.await_count, 0)
        self.assertNotIn("logout", out)

    def test_silent_guest_login_says_most_likely_guest_password_needs_login(self):
        out, _ = self._run_ping(
            password=None,
            login={"ok": False, "error": "Login timed out (no reply)"},
        )
        expected = ("No answer to the guest login: this repeater most likely has a "
                    "guest password. Status needs a login.")
        self.assertEqual(out["status_state"], "login_no_answer_reachable")
        self.assertIsNone(out["status"])
        self.assertEqual(out["status_message"], expected)
        self.assertEqual(out["summary"], expected)
        self.assertEqual(out["note"], expected)
        self.assertEqual(out["telemetry_state"], "needs_login")
        self.assertEqual(out["neighbours_state"], "needs_login")
        self.assertFalse(out["tx_breakdown"]["status"],
                         "no STATUS packet may be sent after a silent guest login")
        self.assertFalse(out["tx_breakdown"]["telemetry"])
        self.assertFalse(out["tx_breakdown"]["neighbours"])

    def test_room_server_skips_anonymous_and_neighbours_packets(self):
        # Stock room-server MyMesh.cpp:324-410 has no ANON_REQ dispatch and
        # :151-217 has no NEIGHBOURS handler -> do not waste air; show no answer.
        logout = mock.AsyncMock()
        mc = SimpleNamespace(commands=SimpleNamespace(send_logout=logout))
        self._seed(mc=mc, ctype=3, out_path_len=0)
        owner_mock = mock.AsyncMock()
        regions_mock = mock.AsyncMock()
        clock_mock = mock.AsyncMock()

        async def fake_login(*a, **k):
            return {"login": {"ok": True, "is_admin": True, "permissions": 3}}

        with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_plan("skipped")), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=owner_mock), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=regions_mock), \
             mock.patch.object(mesh_mc, "_mc_anon_clock_query", new=clock_mock), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=self._status("ok")), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=self._telemetry("ok")):
            out = asyncio.run(mesh_mc._ping_mc_node_async(
                RADIO, KEY[:12], password="room-secret"))
        self.assertEqual(owner_mock.await_count, 0)
        self.assertEqual(regions_mock.await_count, 0)
        self.assertEqual(clock_mock.await_count, 0)
        self.assertEqual(out["anonymous"]["owner"]["state"], "no_answer")
        self.assertEqual(out["anonymous"]["clock"]["state"], "no_answer")
        self.assertEqual(out["anonymous"]["regions"]["state"], "no_answer")
        self.assertIn("room server", out["anonymous"]["owner"]["error"])
        self.assertEqual(out["neighbours_state"], "no_answer")
        self.assertIn("room server", out["neighbours_error"].lower())
        self.assertEqual(out["tx_breakdown"]["anon_owner"], 0)
        self.assertEqual(out["tx_breakdown"]["anon_clock"], 0)
        self.assertEqual(out["tx_breakdown"]["anon_regions"], 0)
        self.assertEqual(out["tx_breakdown"]["neighbours"], 0)
        self.assertEqual(out["status_state"], "ok")

    # -- battery % ----------------------------------------------------------
    def test_battery_pct_estimate_and_clamp(self):
        self.assertEqual(mesh_mc._mc_battery_approx_pct(4200), 100)
        self.assertEqual(mesh_mc._mc_battery_approx_pct(3300), 0)
        self.assertEqual(mesh_mc._mc_battery_approx_pct(4500), 100, "above 4.20 V clamps to 100")
        self.assertEqual(mesh_mc._mc_battery_approx_pct(3000), 0, "below 3.30 V clamps to 0")
        self.assertEqual(mesh_mc._mc_battery_approx_pct(3750), 50)
        self.assertIsNone(mesh_mc._mc_battery_approx_pct(None))

    def test_telemetry_parser_picks_battery_and_mcu_temperature(self):
        parsed = mesh_mc._mc_parse_telemetry_payload([
            {"channel": 1, "type": "voltage", "value": 3.91},
            {"channel": 1, "type": "temperature", "value": 22.5},
            {"channel": 2, "type": "temperature", "value": 9.0},
        ])
        self.assertEqual(parsed["battery_v"], 3.91)
        self.assertEqual(parsed["mcu_temp_c"], 22.5,
                         "the built-in MCU temperature is channel 1 (TELEM_CHANNEL_SELF)")

    # -- clock --------------------------------------------------------------
    def test_clock_wrong_flag_more_than_5_minutes(self):
        boot = 1715760000  # 15 May 2024: Filip's T114s after a boot
        info = mesh_mc._mc_ping_clock_info(boot, now=boot + 1000)
        self.assertTrue(info["wrong"])
        self.assertTrue(info["clock_wrong"])
        self.assertEqual(info["note"], "clock wrong")
        near = mesh_mc._mc_ping_clock_info(1000000, now=1000000 + 300)
        self.assertFalse(near["wrong"], "exactly 5 minutes is not more than 5 minutes")
        over = mesh_mc._mc_ping_clock_info(1000000, now=1000000 + 301)
        self.assertTrue(over["wrong"])
        behind = mesh_mc._mc_ping_clock_info(1000000, now=1000000 + 500)
        self.assertTrue(behind["clock_wrong"])
        self.assertLess(behind["delta_s"], 0)

    def test_clock_section_comes_from_owner_reply_without_extra_basic_packet(self):
        out, _ = self._run_ping(owner_clock=NOW - 1000)
        self.assertEqual(out["anonymous"]["clock"]["state"], "ok")
        self.assertEqual(out["anonymous"]["clock"]["source"], "owner")
        self.assertFalse(out["tx_breakdown"]["anon_clock"],
                         "OWNER already carries the clock: BASIC must not be sent")
        self.assertTrue(out["anonymous"]["clock"]["wrong"])

    def test_basic_clock_fallback_when_owner_has_zero_clock(self):
        self._seed(ctype=2, out_path_len=0)
        async def fake_owner(*a, **k):
            return {"reachable": True, "rate_limited": False,
                    "owner": {"name": "Krim RPTR", "owner": "", "clock": 0},
                    "rtt_ms": 90.0, "reply": {}, "error": None, "sent": True}
        async def fake_basic(*a, **k):
            return {"ok": True, "state": "ok", "sent": True,
                    "clock": NOW - 400, "features": 0}
        async def fake_regions(*a, **k):
            return {"ok": True, "state": "ok", "sent": True, "names": []}
        async def fake_login(*a, **k):
            return {"login": {"ok": True, "is_admin": False, "permissions": 0}}
        with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_plan("skipped")), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=fake_owner), \
             mock.patch.object(mesh_mc, "_mc_anon_clock_query", new=fake_basic), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=fake_regions), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=self._status("ok")), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=self._telemetry("ok")), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=self._neighbours("ok")):
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password=None))
        self.assertEqual(out["anonymous"]["clock"]["state"], "ok")
        self.assertEqual(out["anonymous"]["clock"]["source"], "basic")
        self.assertTrue(out["anonymous"]["clock"]["wrong"])
        self.assertTrue(out["tx_breakdown"]["anon_clock"])

    # -- each section's no answer ------------------------------------------
    def test_each_section_reports_its_own_no_answer(self):
        out, _ = self._run_ping(
            trace_state="no_answer", status_state="no_answer",
            telemetry_state="no_answer", neighbours_state="no_answer",
        )
        # Owner/regions mocks above succeeded; make the full no-answer case
        # explicit by checking the returning section states.
        self.assertEqual(out["trace"]["state"], "no_answer")
        self.assertEqual(out["status_state"], "no_answer")
        self.assertIsNone(out["status"])
        self.assertEqual(out["telemetry_state"], "no_answer")
        self.assertIsNone(out["telemetry"])
        self.assertEqual(out["neighbours_state"], "no_answer")
        self.assertFalse(out["tx_breakdown"]["neighbours"],
                         "a no-answer neighbours call must not claim a sent packet")

    def test_all_sections_no_answer_is_not_reachable(self):
        # Flood-only contact and silent login: no route, so anonymous sections
        # are skipped with the direct-route note and spend no 4/180 s slot.
        self._seed(ctype=2, out_path_len=-1)
        async def no_owner(*a, **k):
            return {"reachable": False, "rate_limited": False,
                    "error": "No answer to the anonymous owner request.",
                    "owner": None, "reply": {}, "rtt_ms": None, "sent": True}
        async def no_regions(*a, **k):
            return {"ok": False, "state": "no_answer", "sent": True,
                    "names": [], "error": "No answer to the anonymous regions request."}
        async def no_basic(*a, **k):
            return {"ok": False, "state": "no_answer", "sent": True,
                    "clock": None, "features": 0, "error": "No answer to the anonymous basic request."}
        async def no_login(*a, **k):
            return {"login": {"ok": False, "error": "Login timed out (no reply)"}}
        with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_plan("skipped")), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=no_owner), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=no_regions), \
             mock.patch.object(mesh_mc, "_mc_anon_clock_query", new=no_basic), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=no_login):
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password=None))
        self.assertFalse(out["reachable"], "nothing came back -> never reachable")
        self.assertEqual(out["trace"]["state"], "skipped")
        for sec in ("owner", "clock", "regions"):
            self.assertEqual(out["anonymous"][sec]["state"], "skipped")
            self.assertEqual(out["anonymous"][sec]["note"],
                             "skipped: needs a direct route")
        self.assertEqual(out["tx_breakdown"]["anon_owner"], 0)
        self.assertEqual(out["tx_breakdown"]["anon_clock"], 0)
        self.assertEqual(out["tx_breakdown"]["anon_regions"], 0)
        self.assertEqual(mesh_mc._mc_anon_req_history, {},
                         "no anonymous request budget may be spent when skipped")
        self.assertEqual(out["status_state"], "login_no_answer_unreachable")
        expected = "No answer: the repeater did not hear us, or it has a guest password."
        self.assertEqual(out["status_message"], expected)
        self.assertEqual(out["summary"], expected)

    def test_anonymous_rate_limit_says_limited_without_transmitting(self):
        mesh_mc._mc_anon_req_history[(RADIO, KEY.lower())] = [time.monotonic()] * 4
        fake_mc = SimpleNamespace()
        res = asyncio.run(mesh_mc._mc_anon_regions_query(RADIO, fake_mc, KEY, _contact()))
        self.assertEqual(res["state"], "limited")
        self.assertTrue(res["rate_limited"])
        self.assertFalse(res["sent"])
        self.assertIn("4 per 180 s", res["error"])

    def test_full_ping_reports_anonymous_limit_in_each_section(self):
        self._seed(ctype=2, out_path_len=0)
        mesh_mc._mc_anon_req_history[(RADIO, KEY.lower())] = [time.monotonic()] * 4

        async def fake_login(*a, **k):
            return {"login": {"ok": True, "is_admin": False, "permissions": 0}}

        with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_plan("skipped")), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=self._status("ok")), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=self._telemetry("ok")), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=self._neighbours("ok")):
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password=None))
        anon = out["anonymous"]
        self.assertTrue(out["rate_limited"])
        self.assertEqual(anon["owner"]["state"], "limited")
        self.assertEqual(anon["clock"]["state"], "limited")
        self.assertEqual(anon["regions"]["state"], "limited")
        for sec in (anon["owner"], anon["clock"], anon["regions"]):
            self.assertIn("4 per 180 s", sec["note"])
        self.assertEqual(out["tx_breakdown"]["anon_owner"], 0)
        self.assertEqual(out["tx_breakdown"]["anon_clock"], 0)
        self.assertEqual(out["tx_breakdown"]["anon_regions"], 0)
        self.assertEqual(out["status_state"], "ok",
                         "the limit must not stop the independent guest step")

    # -- trace --------------------------------------------------------------
    def test_trace_skipped_without_known_route(self):
        plan = mesh_mc._mc_ping_trace_plan(
            KEY, _contact(out_path_len=-1, out_path=""),
            {KEY: _contact(out_path_len=-1)}, {"path_hash_mode": 0},
        )
        self.assertIsNone(plan)
        res = asyncio.run(mesh_mc._mc_ping_trace_query(
            RADIO, _TraceMC(), KEY, _contact(out_path_len=-1),
            {KEY: _contact(out_path_len=-1)}, {"path_hash_mode": 0},
        ))
        self.assertEqual(res["state"], "skipped")
        self.assertFalse(res["sent"])
        self.assertEqual(res["reason"], "no known route, trace skipped")

    def test_trace_direct_path_collects_it_hears_us_and_we_hear_it(self):
        contact = _contact(out_path_len=0)
        target_hash = KEY[:2]
        mc = _TraceMC(trace_path=[{"hash": target_hash, "snr": 8.25}, {"snr": -3.5}])
        res = asyncio.run(mesh_mc._mc_ping_trace_query(
            RADIO, mc, KEY, contact, {KEY: contact}, {"path_hash_mode": 0},
        ))
        self.assertEqual(res["state"], "ok")
        self.assertTrue(res["sent"])
        self.assertEqual(mc.sent[0]["path"].hex(), target_hash,
                         "direct neighbour trace path is the target hash")
        self.assertEqual(mc.sent[0]["flags"], 0)
        self.assertEqual(res["it_hears_us_snr"], 8.25)
        self.assertEqual(res["we_hear_it_snr"], -3.5)

    def test_trace_stored_out_path_is_out_then_target_then_back(self):
        relay = "bb" * 32
        contact = _contact(out_path_len=2, out_path="bbcc", out_path_hash_size=1)
        contacts = {KEY: contact, relay: {"public_key": relay, "adv_name": "Relay"}}
        plan = mesh_mc._mc_ping_trace_plan(KEY, contact, contacts, {"path_hash_mode": 0})
        self.assertEqual(plan["path_hashes"], ["bb", "cc", KEY[:2], "cc", "bb"],
                         "TRACE path must be out relays + target + reversed relays")
        self.assertEqual(plan["target_index"], 2)
        mc = _TraceMC(trace_path=[
            {"hash": "bb", "snr": 1.0}, {"hash": "cc", "snr": 2.0},
            {"hash": KEY[:2], "snr": 3.0}, {"hash": "cc", "snr": 4.0},
            {"hash": "bb", "snr": 5.0}, {"snr": 6.0},
        ])
        res = asyncio.run(mesh_mc._mc_ping_trace_query(
            RADIO, mc, KEY, contact, contacts, {"path_hash_mode": 0},
        ))
        self.assertTrue(res.get("relayed"), "two relays must be reported as a relayed trace")
        self.assertIsNone(res.get("it_hears_us_snr"),
                          "with relays the far hop's SNR is not 'it hears us'")
        self.assertIsNone(res.get("we_hear_it_snr"),
                          "with relays the final SNR is the last relay -> us link")
        self.assertEqual(
            res.get("hop_text"),
            "us → Relay +1.0 dB · Relay → cc +2.0 dB · cc → Krim RPTR +3.0 dB · "
            "Krim RPTR → cc +4.0 dB · cc → Relay +5.0 dB · Relay → us +6.0 dB",
        )
        self.assertEqual(res.get("via_text"), "Relay → cc")

    # -- summary line -------------------------------------------------------
    def test_summary_line_matches_panel_format(self):
        result = {
            "trace": {"state": "ok", "it_hears_us_snr": 8.25},
            "status": {"bat": 3900, "uptime": 3 * 86400 + 120},
            "reachable": True,
        }
        summary = mesh_mc._mc_ping_summary_text(result)
        self.assertIn("Hears us at 8.3 dB", summary)
        self.assertIn("battery 3.90 V (~67 %)", summary)
        self.assertIn("up 3 d", summary)
        self.assertEqual(summary, "Hears us at 8.3 dB · battery 3.90 V (~67 %) · up 3 d")

    def test_full_ping_result_has_summary_and_air_packet_count(self):
        out, _ = self._run_ping()
        self.assertEqual(out["summary"], mesh_mc._mc_ping_summary_text(out))
        self.assertIn("Hears us at 8.3 dB", out["summary"])
        self.assertIn("battery 3.90 V (~67 %)", out["summary"])
        self.assertIn("up 1 h", out["summary"])
        self.assertEqual(out["air_packets"], 7)
        self.assertEqual(out["trace"]["state"], "ok")
        self.assertEqual(out["anonymous"]["state"], "ok")
        self.assertEqual(out["neighbours_state"], "ok")
        self.assertEqual(out["neighbours"]["list"][0]["snr"], 6.5)


if __name__ == "__main__":
    unittest.main()
