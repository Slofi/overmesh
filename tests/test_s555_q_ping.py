"""S555-Q: honest MeshCore Ping for repeaters/room servers vs companions.

Verified against meshcore-dev/MeshCore:
  * repeater ACL / login rules: examples/simple_repeater/MyMesh.cpp:103-148,
    searchPeersByHash 751-759 (only ACL entries), handleAnonOwnerReq 185-202,
    onAnonDataRecv dispatch 699-748, anon_limiter(4, 180) 1004;
  * default guest_password empty: src/helpers/CommonCLI.h:267-273;
  * companions only answer telemetry REQ: src/helpers/BaseChatMesh.cpp:322-342,
    examples/companion_radio/MyMesh.cpp:626-675; no onAnonDataRecv override
    (src/Mesh.h:130 is a no-op).

Armed:
  * if the anonymous owner query is skipped/reordered -> order test FAILS;
  * if blank guest login is not attempted without a saved password -> FAILS;
  * if a stored password is dropped/replaced -> FAILS;
  * if a silent login or missing status is reported ok -> FAILS;
  * if the 4/180s limiter is removed -> FAILS;
  * if a companion triggers an anonymous request -> FAILS;
  * if statusreq logs "sync success" without a STATUS_RESPONSE -> FAILS.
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

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s555q-")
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
from routes import mc as mc_routes  # noqa: E402
from state import mc_connections, mc_connections_lock  # noqa: E402

RADIO = "mc_s555q"
KEY = "aa" * 32
OWN_KEY = "11" * 32
NOW = int(time.time())


class _Sub:
    def __init__(self):
        self.unsubscribed = False

    def unsubscribe(self):
        self.unsubscribed = True


class _FakeMC:
    """Minimal MeshCore object for the anonymous owner query."""

    def __init__(self, binary_data_hex=None, rx_payload=None, send_error=None):
        self.binary_data_hex = binary_data_hex
        self.rx_payload = rx_payload
        self.send_error = send_error
        self.subs = {}
        self.sent = []
        self.commands = self

    def subscribe(self, event_type, cb):
        self.subs[event_type] = cb
        return _Sub()

    async def send_anon_req(self, contact, req_type, min_timeout=0):
        self.sent.append((dict(contact), req_type, min_timeout))
        if self.send_error:
            raise self.send_error
        if self.binary_data_hex is not None:
            self.subs[mesh_mc.EventType.BINARY_RESPONSE](
                SimpleNamespace(
                    payload={"tag": "12345678", "data": self.binary_data_hex},
                    attributes={"tag": "12345678"},
                )
            )
        if self.rx_payload is not None:
            self.subs[mesh_mc.EventType.RX_LOG_DATA](
                SimpleNamespace(payload=dict(self.rx_payload))
            )
        return SimpleNamespace(
            type=mesh_mc.EventType.MSG_SENT,
            payload={"expected_ack": "12345678"},
            attributes={"expected_ack": "12345678"},
        )


def _contact(ctype=2, **over):
    c = {
        "public_key": KEY,
        "adv_name": "Krim RPTR",
        "type": ctype,
        "out_path_len": 1,
        "out_path": "aa",
        "out_path_hash_size": 1,
        "latitude": 46.0,
        "longitude": 14.0,
    }
    c.update(over)
    return c


class S555QPingBackendTests(unittest.TestCase):
    def setUp(self):
        self._old_config = dict(CONFIG)
        CONFIG["silent_mode"] = False
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "S555Q radio", "enabled": True}]
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_anon_req_history.clear()
        mesh_mc._mc_legacy_statusreq_unsupported.clear()
        mesh_mc._remote_login_clock_floor.clear()
        mesh_mc._remote_cmd_clock_floor.clear()
        self.app = Flask(__name__)
        self.app.register_blueprint(mc_routes.bp)
        self.client = self.app.test_client()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_anon_req_history.clear()
        CONFIG.clear()
        CONFIG.update(self._old_config)

    def _seed(self, ctype=2, **over):
        contact = _contact(ctype, **over)
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "S555Q radio",
                "status": "connected",
                "mc": SimpleNamespace(commands=SimpleNamespace()),
                "node_info": {"public_key": OWN_KEY, "path_hash_mode": 0},
                "contacts": {KEY: dict(contact)},
                "live_contacts": {KEY: dict(contact)},
            }
        return contact

    # -- anonymous owner request -------------------------------------------
    def test_anon_owner_query_sends_owner_first_and_parses_reply_and_route(self):
        clock = (1_700_000_000).to_bytes(4, "little")
        data_hex = (clock + b"Krim RPTR\nFilip & team").hex()
        rx = {
            "payload_typename": "RESPONSE", "payload_type": 1,
            "payload_ver": 0,
            "pkt_payload": (bytes.fromhex(OWN_KEY[:2] + KEY[:2])
                            + b"\x00\x00" + b"encrypted-reply").hex(),
            "path": "aabbcc", "path_len": 3, "path_hash_size": 1,
            "rssi": -71, "snr": 8.25, "route_typename": "DIRECT",
            "recv_time": int(time.time()),
        }
        self._seed()   # node_info.public_key = OWN_KEY, needed to match our reply hash
        mc = _FakeMC(binary_data_hex=data_hex, rx_payload=rx)
        out = asyncio.run(mesh_mc._mc_anon_owner_query(
            RADIO, mc, KEY, _contact(2), timeout=0.5
        ))
        self.assertEqual(len(mc.sent), 1)
        self.assertEqual(mc.sent[0][1], mesh_mc.AnonReqType.OWNER,
                         "the anonymous OWNER request must be sent")
        self.assertTrue(out["reachable"])
        self.assertEqual(out["owner"]["name"], "Krim RPTR")
        self.assertEqual(out["owner"]["owner"], "Filip & team")
        self.assertEqual(out["reply"]["reply_path"], "aabbcc")
        self.assertEqual(out["reply"]["reply_path_len"], 3)
        self.assertEqual(out["reply"]["reply_rssi"], -71)
        self.assertEqual(out["reply"]["reply_snr"], 8.25)
        self.assertGreaterEqual(out["rtt_ms"], 0)

    def test_anon_rate_limit_is_4_per_180s_and_blocks_without_sending(self):
        for i in range(4):
            allowed, retry = mesh_mc._mc_anon_rate_check(RADIO, KEY, now=1000.0 + i)
            self.assertTrue(allowed, f"anon call {i + 1} must be allowed")
            self.assertEqual(retry, 0)
        allowed, retry = mesh_mc._mc_anon_rate_check(RADIO, KEY, now=1004.0)
        self.assertFalse(allowed, "the 5th anonymous request in 180 s must be refused")
        self.assertGreaterEqual(retry, 170)
        self.assertLessEqual(retry, 180)
        allowed, _ = mesh_mc._mc_anon_rate_check(RADIO, KEY, now=1180.0)
        self.assertTrue(allowed, "after 180 s the window frees a slot again")

        # The query itself refuses before transmitting when the window is full.
        mesh_mc._mc_anon_req_history[(RADIO, KEY.lower())] = [time.monotonic()] * 4
        mc = _FakeMC(binary_data_hex="00" * 8)
        out = asyncio.run(mesh_mc._mc_anon_owner_query(RADIO, mc, KEY, _contact(2), timeout=0.2))
        self.assertTrue(out["rate_limited"])
        self.assertFalse(out["reachable"])
        self.assertEqual(mc.sent, [], "a rate-limited ping must not transmit")
        self.assertIn("4 per 180 s", out["error"])

    # -- full ping sequence (Q2: trace -> anonymous -> guest, independent) ---
    def _owner_ok(self, order, clock=NOW, name="Krim RPTR", owner="Krim team"):
        async def fake_owner(config_id, mc, full_key, contact, timeout=8, **kw):
            order.append("owner")
            return {
                "reachable": True, "rate_limited": False,
                "owner": {"name": name, "owner": owner, "clock": clock},
                "rtt_ms": 123.4,
                "reply": {
                    "reply_path": "bbcc", "reply_path_len": 2, "reply_path_hash_size": 1,
                    "reply_rssi": -71, "reply_snr": 8.25,
                    "reply_route_type": "DIRECT", "reply_payload_type": "RESPONSE",
                    "reply_recv_time": NOW,
                },
                "error": None, "sent": True,
            }
        return fake_owner

    def _trace_ok(self, order, state="ok"):
        async def fake_trace(*a, **k):
            order.append("trace")
            if state == "skipped":
                return {"state": "skipped", "sent": False,
                        "reason": "no known route, trace skipped",
                        "it_hears_us_snr": None, "we_hear_it_snr": None}
            return {"state": "ok", "sent": True, "it_hears_us_snr": 8.25,
                    "we_hear_it_snr": 7.5, "relays": [], "path": []}
        return fake_trace

    def _regions_ok(self, order):
        async def fake_regions(*a, **k):
            order.append("regions")
            return {"ok": True, "state": "ok", "sent": True, "names": ["si"]}
        return fake_regions

    def _status_ok(self, order, status=None):
        async def fake_status(*a, **k):
            order.append("status")
            return {"state": "ok", "sent": True,
                    "status": status or {"pubkey_pre": KEY[:12], "bat": 4100, "uptime": 3600},
                    "error": None}
        return fake_status

    def _telem_ok(self, order):
        async def fake_telem(*a, **k):
            order.append("telemetry")
            return {"state": "ok", "sent": True, "readings": [],
                    "battery_v": 4.0, "mcu_temp_c": 23.5, "error": None}
        return fake_telem

    def _nb_ok(self, order):
        async def fake_nb(*a, **k):
            order.append("neighbours")
            return {"state": "ok", "sent": True, "count": 1,
                    "results_count": 1, "list": [{"pubkey": "bbbb", "snr": 5.0}],
                    "error": None}
        return fake_nb

    def test_repeater_ping_logs_in_first_then_reads_then_anonymous_then_trace(self):
        self._seed(2)
        order, login_calls = [], []
        login_resp = {"ok": True, "is_admin": True, "permissions": 3, "server_timestamp": NOW}

        async def fake_login(config_id, prefix, password=None, do_login=False, login_only=False):
            order.append("login")
            login_calls.append({"password": password, "do_login": do_login, "login_only": login_only})
            return {"login": login_resp}

        with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=self._owner_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=self._regions_ok(order)), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=self._status_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=self._telem_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=self._nb_ok(order)):
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password="saved-secret"))

        self.assertEqual(order, ["login", "status", "telemetry", "neighbours", "owner", "regions", "trace"],
                         "S555-R Ping order: LOGIN first, logged-in reads, anonymous (direct), TRACE last")
        self.assertEqual(login_calls[0]["password"], "saved-secret",
                         "the saved RPTR Manage password must be reused")
        self.assertTrue(login_calls[0]["do_login"] and login_calls[0]["login_only"])
        self.assertTrue(out["reachable"])
        self.assertEqual(out["owner"]["name"], "Krim RPTR")
        self.assertEqual(out["status_state"], "ok")
        self.assertEqual(out["status"]["bat"], 4100)
        self.assertEqual(out["login"]["source"], "saved")
        self.assertEqual(out["air_packets"], 7,
                         "1 trace + OWNER + REGIONS + login + STATUS + TELEMETRY + NEIGHBOURS")

    def test_repeater_ping_tries_blank_guest_login_when_no_password_saved(self):
        self._seed(2)
        order, login_calls = [], []

        async def fake_login(config_id, prefix, password=None, do_login=False, login_only=False):
            order.append("login")
            login_calls.append({"password": password, "do_login": do_login, "login_only": login_only})
            return {"login": {"ok": True, "is_admin": False, "permissions": 0}}

        with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=self._owner_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=self._regions_ok(order)), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=self._status_ok(order, {"bat": 4000})), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=self._telem_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=self._nb_ok(order)):
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password=None))

        self.assertEqual(order[:4], ["login", "status", "telemetry", "neighbours"],
                         "LOGIN must be attempted first, before the logged-in reads")
        self.assertEqual(login_calls[0]["password"], "",
                         "no saved password -> a blank guest login")
        self.assertEqual(out["login"]["source"], "guest")
        self.assertTrue(out["login"]["blank_guest_login"])
        self.assertEqual(out["status_state"], "ok")

    def test_silent_guest_login_reports_most_likely_guest_password_without_status_request(self):
        self._seed(2)
        order, status_calls = [], []

        async def fake_login(config_id, prefix, password=None, do_login=False, login_only=False):
            order.append("login")
            return {"login": {"ok": False, "error": "Login timed out (no reply)"}}

        async def fake_status(*a, **k):
            status_calls.append(1)
            return {"state": "ok", "sent": True, "status": {"bat": 4000}}

        with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_ok(order, "skipped")), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=self._owner_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=self._regions_ok(order)), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=fake_status), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=fake_status), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=fake_status):
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password=None))

        self.assertTrue(out["reachable"])
        self.assertEqual(out["status_state"], "login_no_answer_reachable")
        self.assertIsNone(out["status"])
        expected = ("No answer to the guest login: this repeater most likely has a "
                    "guest password. Status needs a login.")
        self.assertEqual(out["note"], expected)
        self.assertEqual(out["status_message"], expected)
        self.assertEqual(status_calls, [], "status/telemetry/neighbours must not be requested after a silent guest login")

    def test_login_ok_but_no_status_response_is_never_success(self):
        self._seed(2)
        order = []

        async def fake_login(config_id, prefix, password=None, do_login=False, login_only=False):
            order.append("login")
            return {"login": {"ok": True, "is_admin": False, "permissions": 0}}

        for state in ("no_answer",):
            async def fake_status(*a, **k):
                order.append("status")
                return {"state": state, "sent": True, "status": None,
                        "error": "No answer to the status request."}
            async def fake_telem(*a, **k):
                return {"state": "no_answer", "sent": True, "readings": [],
                        "battery_v": None, "mcu_temp_c": None}
            async def fake_nb(*a, **k):
                return {"state": "no_answer", "sent": True, "count": 0, "list": []}

            with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_ok(order, "skipped")), \
                 mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=self._owner_ok(order)), \
                 mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=self._regions_ok(order)), \
                 mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
                 mock.patch.object(mesh_mc, "_mc_ping_status_query", new=fake_status), \
                 mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=fake_telem), \
                 mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=fake_nb):
                out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password=None))
            self.assertEqual(out["status_state"], "no_answer",
                             "login ok but no status payload must not be reported as ok")
            self.assertIsNone(out["status"])
            self.assertNotEqual(out.get("status_state"), "ok")

    def test_owner_no_reply_does_not_stop_remaining_steps(self):
        self._seed(2)
        order = []
        async def fake_owner(*a, **k):
            order.append("owner")
            return {"reachable": False, "rate_limited": False,
                    "error": "No reply to the anonymous owner request.",
                    "owner": None, "reply": {}, "rtt_ms": None, "sent": True}

        async def fake_login(*a, **k):
            order.append("login")
            return {"login": {"ok": True, "is_admin": False, "permissions": 0}}

        with mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=self._trace_ok(order, "skipped")), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=fake_owner), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=self._regions_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_anon_clock_query", new=mock.AsyncMock(return_value={
                 "ok": True, "state": "ok", "sent": True, "clock": NOW, "features": 0})), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_status_query", new=self._status_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=self._telem_ok(order)), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=self._nb_ok(order)):
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password=None))

        self.assertIn("login", order, "one failing anonymous step must not stop the guest step")
        self.assertEqual(out["anonymous"]["owner"]["state"], "no_answer")
        self.assertTrue(out["reachable"], "other steps answered, so the node is reachable")
        self.assertEqual(out["status_state"], "ok")

    def test_companion_target_explains_and_transmits_nothing(self):
        self._seed(1)
        owner_mock = mock.AsyncMock()
        login_mock = mock.AsyncMock()
        with mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=owner_mock), \
             mock.patch.object(mesh_mc, "_remote_read_async", new=login_mock):
            out = asyncio.run(mesh_mc._ping_mc_node_async(RADIO, KEY[:12], password=None))
        self.assertTrue(out["companion"])
        self.assertEqual(out["status_state"], "unsupported")
        self.assertIsNone(out["reachable"])
        self.assertIn("do not answer", out["note"])
        self.assertEqual(owner_mock.await_count, 0,
                         "stock companions do not answer status/anon: send nothing")
        self.assertEqual(login_mock.await_count, 0)

    # -- routes -------------------------------------------------------------
    def test_statusreq_route_never_logs_success_when_nothing_came_back(self):
        with mock.patch.object(mc_routes, "req_node_status", return_value=None):
            with self.assertLogs("routes.mc", level="INFO") as cm:
                res = self.client.post(f"/api/mc/{RADIO}/statusreq/{KEY[:12]}", json={})
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.get_json()["response"])
        joined = "\n".join(cm.output)
        self.assertNotIn("statusreq sync success", joined)
        self.assertIn("returned no response", joined)

        fallback = {"mode": "reachability", "reachable": True, "pubkey_pre": KEY[:12],
                    "observed_path": "aa"}
        with mock.patch.object(mc_routes, "req_node_status", return_value=fallback):
            with self.assertLogs("routes.mc", level="INFO") as cm:
                res = self.client.post(f"/api/mc/{RADIO}/statusreq/{KEY[:12]}", json={})
        self.assertEqual(res.status_code, 200)
        joined = "\n".join(cm.output)
        self.assertNotIn("statusreq sync success", joined,
                         "a reachability fallback is not a STATUS_RESPONSE")
        self.assertIn("NO STATUS_RESPONSE", joined)

        real = {"pubkey_pre": KEY[:12], "bat": 4000, "uptime": 100}
        with mock.patch.object(mc_routes, "req_node_status", return_value=real):
            with self.assertLogs("routes.mc", level="INFO") as cm:
                res = self.client.post(f"/api/mc/{RADIO}/statusreq/{KEY[:12]}", json={})
        self.assertEqual(res.status_code, 200)
        self.assertIn("statusreq sync success", "\n".join(cm.output))

    def test_ping_route_passes_saved_password_and_maps_errors(self):
        with mock.patch.object(mc_routes, "ping_mc_node", return_value={"ok": True, "reachable": True}) as m:
            res = self.client.post(f"/api/mc/{RADIO}/ping/{KEY[:12]}", json={"password": "pw"})
            self.assertEqual(res.status_code, 200)
            m.assert_called_once_with(RADIO, KEY[:12], password="pw")
        with mock.patch.object(mc_routes, "ping_mc_node", return_value={"ok": True}) as m:
            self.client.post(f"/api/mc/{RADIO}/ping/{KEY[:12]}", json={})
            m.assert_called_once_with(RADIO, KEY[:12], password=None)
        with mock.patch.object(mc_routes, "ping_mc_node", side_effect=RuntimeError("Silent Running active: MC ping blocked")):
            res = self.client.post(f"/api/mc/{RADIO}/ping/{KEY[:12]}", json={})
            self.assertEqual(res.status_code, 409)
        with mock.patch.object(mc_routes, "ping_mc_node", side_effect=ValueError("Contact nope not found")):
            res = self.client.post(f"/api/mc/{RADIO}/ping/nope", json={})
            self.assertEqual(res.status_code, 400)
        res = self.client.post(f"/api/mc/{RADIO}/ping/{KEY[:12]}", json={"password": 123})
        self.assertEqual(res.status_code, 400)


if __name__ == "__main__":
    unittest.main()
