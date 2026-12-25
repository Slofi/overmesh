"""S556-U: the Ping password never appears in logs or the response JSON.

The password travels only in the POST body of /api/mc/<radio>/ping/<node>.
These tests arm the promise:
  * the ping runner is driven with a typed password and with a library
    exception whose message quotes the password — every log line (INFO/
    WARNING/DEBUG) and the whole returned result are searched for the secret;
  * the /ping route is driven with a typed password and a ping_mc_node that
    raises (ValueError/RuntimeError/Exception) quoting it, and a success result
    whose summary quotes it — the HTTP body and every route log are searched;
  * the typed no-answer result uses the honest "Not saved: no answer to this
    password." wording and still never contains the secret;
  * the result JSON has no field named "password" at any depth.

Armed: put the password into a log line (or stop scrubbing the error) and
these tests FAIL.
"""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s556u-")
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

RADIO = "mc_s556u"
KEY = "aa" * 32
NOW = int(time.time())
SECRET = "S3cret-Guest-Pass-!"   # distinctive: any leak is unambiguous
TYPED_NO_ANSWER = "Not saved: no answer to this password."


def _contact(ctype=2, **over):
    c = {
        "public_key": KEY,
        "adv_name": "Krim RPTR",
        "type": ctype,
        "out_path_len": -1,
        "out_path": "",
        "out_path_hash_size": 1,
        "out_path_hash_mode": 0,
        "latitude": 46.0,
        "longitude": 14.0,
    }
    c.update(over)
    return c


def _password_keys(obj, out=None):
    """Every dict key named exactly 'password' anywhere in obj."""
    if out is None:
        out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "password":
                out.append(v)
            _password_keys(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _password_keys(v, out)
    return out


class S556UPingPasswordSecretTests(unittest.TestCase):
    def setUp(self):
        self._old_config = dict(CONFIG)
        CONFIG["silent_mode"] = False
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "S556U radio", "enabled": True}]
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_anon_req_history.clear()
        mesh_mc._mc_legacy_statusreq_unsupported.clear()
        mesh_mc._remote_login_clock_floor.clear()
        mesh_mc._remote_cmd_clock_floor.clear()
        with mesh_mc._ping_inflight_lock:
            mesh_mc._ping_inflight_guard.clear()
        self.app = Flask(__name__)
        self.app.register_blueprint(mc_routes.bp)
        self.client = self.app.test_client()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        with mc_connections_lock:
            mc_connections.clear()
        with mesh_mc._ping_inflight_lock:
            mesh_mc._ping_inflight_guard.clear()
        mesh_mc._mc_anon_req_history.clear()
        CONFIG.clear()
        CONFIG.update(self._old_config)

    def _seed(self, **contact_over):
        contact = _contact(**contact_over)
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "S556U radio",
                "status": "connected",
                "mc": SimpleNamespace(commands=SimpleNamespace()),
                "node_info": {"path_hash_mode": 0},
                "contacts": {KEY: dict(contact)},
                "live_contacts": {KEY: dict(contact)},
            }
        return contact

    def _fake_sections(self, stack):
        async def fake_trace(*a, **k):
            return {"state": "skipped", "sent": False,
                    "reason": "no known route, trace skipped",
                    "it_hears_us_snr": None, "we_hear_it_snr": None}

        async def fake_owner(*a, **k):
            return {"reachable": False, "rate_limited": False,
                    "owner": {}, "error": "no answer", "sent": True}

        async def fake_regions(*a, **k):
            return {"ok": False, "state": "no_answer", "sent": True,
                    "names": [], "error": "no answer"}

        async def fake_status(*a, **k):
            return {"state": "ok", "sent": True,
                    "status": {"pubkey_pre": KEY[:12], "bat": 3900, "uptime": 3600},
                    "error": None}

        async def fake_telemetry(*a, **k):
            return {"state": "ok", "sent": True, "readings": [],
                    "battery_v": 3.9, "mcu_temp_c": 22.0, "error": None}

        async def fake_neighbours(*a, **k):
            return {"state": "ok", "sent": True, "count": 0,
                    "results_count": 0, "list": [], "error": None}

        stack.enter_context(mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=fake_trace))
        stack.enter_context(mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=fake_owner))
        stack.enter_context(mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=fake_regions))
        stack.enter_context(mock.patch.object(mesh_mc, "_mc_ping_status_query", new=fake_status))
        stack.enter_context(mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=fake_telemetry))
        stack.enter_context(mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=fake_neighbours))

    # -- ping runner: success with a typed password ---------------------------
    def test_ping_runner_logs_and_result_never_contain_password(self):
        self._seed()
        seen_login = []

        async def fake_login(config_id, prefix, password=None, **kw):
            seen_login.append(password)
            return {"login": {"ok": True, "is_admin": False, "permissions": 0}}

        with ExitStack() as stack:
            self._fake_sections(stack)
            stack.enter_context(mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login))
            with self.assertLogs(mesh_mc.log, level="DEBUG") as logs:
                out = asyncio.run(mesh_mc._ping_mc_node_async(
                    RADIO, KEY[:12], password=SECRET, password_source="typed"))

        self.assertEqual(seen_login, [SECRET],
                         "the typed password must reach the login for this Ping")
        blob = json.dumps(out, default=str)
        joined = "\n".join(logs.output)
        self.assertNotIn(SECRET, joined,
                         "the Ping password must never appear in any server log line")
        self.assertNotIn(SECRET, blob,
                         "the Ping password must never be echoed in the response JSON")
        self.assertEqual(_password_keys(out), [],
                         "the result JSON must not carry a 'password' field")
        self.assertEqual(out["login"]["password_source"], "typed")
        self.assertEqual(out["login"]["label"], "typed login · guest · password: typed")

    # -- ping runner: exception text quoting the password ---------------------
    def test_ping_runner_exception_with_password_is_redacted(self):
        self._seed()

        async def fake_login(config_id, prefix, password=None, **kw):
            raise RuntimeError(f"device rejected send_login for {SECRET}")

        with ExitStack() as stack:
            self._fake_sections(stack)
            stack.enter_context(mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login))
            with self.assertLogs(mesh_mc.log, level="DEBUG") as logs:
                out = asyncio.run(mesh_mc._ping_mc_node_async(
                    RADIO, KEY[:12], password=SECRET, password_source="typed"))

        joined = "\n".join(logs.output)
        blob = json.dumps(out, default=str)
        self.assertNotIn(SECRET, joined,
                         "a library exception quoting the password must be redacted from logs")
        self.assertNotIn(SECRET, blob,
                         "a library exception quoting the password must be redacted from JSON")
        self.assertIn("[redacted]", out["login"].get("error", ""),
                      "the returned error should carry the redaction marker")
        self.assertEqual(_password_keys(out), [])

    # -- ping runner: typed password with no answer ---------------------------
    def test_typed_password_no_answer_is_not_saved_and_wording_is_honest(self):
        self._seed()

        async def fake_login(config_id, prefix, password=None, **kw):
            return {"login": {"ok": False,
                              "error": f"Login timed out (no reply) for {SECRET}"}}

        with ExitStack() as stack:
            self._fake_sections(stack)
            stack.enter_context(mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login))
            with self.assertLogs(mesh_mc.log, level="DEBUG") as logs:
                out = asyncio.run(mesh_mc._ping_mc_node_async(
                    RADIO, KEY[:12], password=SECRET, password_source="typed"))

        self.assertEqual(out["status_state"], "saved_login_no_answer")
        self.assertEqual(out["status_message"], TYPED_NO_ANSWER)
        self.assertEqual(out["status_error"], TYPED_NO_ANSWER)
        self.assertEqual(out["summary"], TYPED_NO_ANSWER)
        self.assertEqual(out["login"]["source"], "typed")
        self.assertEqual(out["login"]["password_source"], "typed")
        self.assertEqual(_password_keys(out), [])
        self.assertNotIn(SECRET, "\n".join(logs.output))
        self.assertNotIn(SECRET, json.dumps(out, default=str))

    # -- route: exceptions quoting the password never escape in JSON or logs --
    def test_route_redacts_password_in_exception_logs_and_json(self):
        cases = [
            (RuntimeError(f"boom {SECRET}"), 503),
            (ValueError(f"bad input {SECRET}"), 400),
            (Exception(f"unexpected {SECRET}"), 500),
        ]
        for exc, want_status in cases:
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(mc_routes, "ping_mc_node", side_effect=exc):
                    with self.assertLogs("routes.mc", level="DEBUG") as logs:
                        res = self.client.post(
                            f"/api/mc/{RADIO}/ping/{KEY[:12]}",
                            json={"password": SECRET, "password_source": "typed"},
                        )
                body = res.get_data(as_text=True)
                joined = "\n".join(logs.output)
                self.assertEqual(res.status_code, want_status)
                self.assertNotIn(SECRET, body,
                                 "the route must never echo the password in its JSON error")
                self.assertNotIn(SECRET, joined,
                                 "the route must never log the password")
                self.assertIn("[redacted]", body)

    # -- route: success result quoting the password is scrubbed --------------
    def test_route_redacts_password_in_success_result_and_passes_source(self):
        leaked = {
            "ok": True,
            "summary": f"leaked {SECRET}",
            "login": {"ok": True, "password_source": "typed"},
        }
        with mock.patch.object(mc_routes, "ping_mc_node", return_value=leaked) as m:
            with self.assertLogs("routes.mc", level="DEBUG") as logs:
                res = self.client.post(
                    f"/api/mc/{RADIO}/ping/{KEY[:12]}",
                    json={"password": SECRET, "password_source": "typed"},
                )
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        self.assertNotIn(SECRET, body,
                         "the route must scrub the password even from a success result")
        self.assertNotIn(SECRET, "\n".join(logs.output))
        m.assert_called_once_with(RADIO, KEY[:12], password=SECRET,
                                  password_source="typed")
        parsed = json.loads(body)
        self.assertEqual(_password_keys(parsed), [])

    # -- route: default saved password body still does not add source ---------
    def test_route_default_saved_password_keeps_existing_call_shape(self):
        with mock.patch.object(mc_routes, "ping_mc_node",
                               return_value={"ok": True}) as m:
            res = self.client.post(
                f"/api/mc/{RADIO}/ping/{KEY[:12]}",
                json={"password": SECRET},
            )
        self.assertEqual(res.status_code, 200)
        m.assert_called_once_with(RADIO, KEY[:12], password=SECRET)
        self.assertNotIn(SECRET, res.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
