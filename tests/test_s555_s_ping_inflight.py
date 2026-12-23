"""S555-S: one Ping per (radio config_id, target full key) at a time.

Armed:
  * removing the server in-flight guard -> the concurrent second Ping starts a
    second login/send sequence instead of returning 409, so the test FAILS;
  * a guard that is not released in finally -> the success/exception retry
    tests FAIL;
  * a guard without the 120 s hard expiry -> the expiry test FAILS.
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s555s-")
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

RADIO = "mc_s555s"
KEY = "aa" * 32
KEY2 = "bb" * 32
INFLIGHT_ERROR = "A Ping to this node is already running."


def _contact(key=KEY, ctype=2, **over):
    c = {
        "public_key": key,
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


class S555SPingInflightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if mesh_mc._mc_loop is None or not mesh_mc._mc_loop.is_running():
            mesh_mc.start_mc_loop()

    def setUp(self):
        self._old_config = dict(CONFIG)
        CONFIG["silent_mode"] = False
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "S555S radio", "enabled": True}]
        with mc_connections_lock:
            mc_connections.clear()
        with mesh_mc._ping_inflight_lock:
            mesh_mc._ping_inflight_guard.clear()
        mesh_mc._mc_anon_req_history.clear()
        mesh_mc._remote_login_clock_floor.clear()
        mesh_mc._remote_cmd_clock_floor.clear()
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

    def _seed(self, **over):
        contact = _contact(**over)
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "S555S radio",
                "status": "connected",
                "mc": SimpleNamespace(commands=SimpleNamespace()),
                "node_info": {"path_hash_mode": 0},
                "contacts": {contact["public_key"]: dict(contact)},
                "live_contacts": {contact["public_key"]: dict(contact)},
            }

    def _guard_empty(self):
        with mesh_mc._ping_inflight_lock:
            return not mesh_mc._ping_inflight_guard

    def _no_send_patches(self, stack, login_fn=None, sends=None):
        """Patch every Ping step so a test run sends nothing over RF."""
        login_calls = []
        sends = sends if sends is not None else []

        async def fake_login(config_id, prefix, password=None, **kw):
            login_calls.append(prefix)
            sends.append("login")
            if login_fn is not None:
                return await login_fn(config_id, prefix, password=password, **kw)
            return {"login": {"ok": False, "error": "Login timed out (no reply)"}}

        async def fake_owner(*a, **k):
            sends.append("anon_owner")
            return {"reachable": False, "rate_limited": False, "owner": None,
                    "reply": {}, "rtt_ms": None, "error": None, "sent": False}

        async def fake_clock(*a, **k):
            sends.append("anon_clock")
            return {"ok": False, "state": "no_answer", "sent": False,
                    "clock": None, "error": None}

        async def fake_regions(*a, **k):
            sends.append("anon_regions")
            return {"ok": False, "state": "no_answer", "sent": False,
                    "names": [], "error": None}

        async def fake_status(*a, **k):
            sends.append("status")
            return {"state": "no_answer", "sent": False, "status": None,
                    "error": None}

        async def fake_telem(*a, **k):
            sends.append("telemetry")
            return {"state": "no_answer", "sent": False, "readings": [],
                    "battery_v": None, "mcu_temp_c": None, "error": None}

        async def fake_nb(*a, **k):
            sends.append("neighbours")
            return {"state": "no_answer", "sent": False, "count": 0,
                    "results_count": 0, "list": [], "error": None}

        async def fake_owner_info(*a, **k):
            sends.append("owner_info")
            return {"state": "no_answer", "sent": False, "name": "",
                    "owner": "", "firmware": "", "error": None, "rtt_ms": None}

        async def fake_trace(*a, **k):
            sends.append("trace")
            return {"state": "skipped", "sent": False,
                    "reason": "no known route, trace skipped"}

        for name, fn in (
            ("_remote_read_async", fake_login),
            ("_mc_anon_owner_query", fake_owner),
            ("_mc_anon_clock_query", fake_clock),
            ("_mc_anon_regions_query", fake_regions),
            ("_mc_ping_status_query", fake_status),
            ("_mc_ping_telemetry_query", fake_telem),
            ("_mc_ping_neighbours_query", fake_nb),
            ("_mc_ping_owner_info_query", fake_owner_info),
            ("_mc_ping_trace_query", fake_trace),
        ):
            stack.enter_context(mock.patch.object(mesh_mc, name, new=fn))
        return login_calls

    # -- 1. concurrent second Ping -> 409 and zero sends --------------------
    def test_concurrent_second_ping_returns_409_and_sends_nothing(self):
        self._seed()
        started = threading.Event()
        release = threading.Event()
        login_calls = []
        sends = []

        async def blocking_login(config_id, prefix, password=None, **kw):
            login_calls.append(prefix)
            started.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            return {"login": {"ok": False, "error": "Login timed out (no reply)"}}

        def run_first():
            first["result"] = mesh_mc.ping_mc_node(
                RADIO, KEY[:12], password=None, timeout=10
            )

        first = {}
        second = {}
        t1 = t2 = None
        with ExitStack() as stack:
            self._no_send_patches(stack, login_fn=blocking_login, sends=sends)
            t1 = threading.Thread(target=run_first, daemon=True)
            t1.start()
            self.assertTrue(started.wait(3.0), "first Ping never reached login")

            def run_second():
                # Own Flask app/client: the route is called concurrently from
                # another thread, exactly like a second browser request.
                app = Flask("s555s_second")
                app.register_blueprint(mc_routes.bp)
                with app.test_client() as client:
                    res = client.post(f"/api/mc/{RADIO}/ping/{KEY}", json={})
                    second["status"] = res.status_code
                    second["body"] = res.get_json()

            try:
                t2 = threading.Thread(target=run_second, daemon=True)
                t2.start()
                t2.join(2.0)
                self.assertFalse(
                    t2.is_alive(),
                    "concurrent second Ping must be refused immediately, not start "
                    "a second sequence",
                )
                self.assertEqual(second.get("status"), 409,
                                 f"expected HTTP 409, got {second!r}")
                self.assertEqual(second.get("body"), {
                    "error": INFLIGHT_ERROR,
                    "in_flight": True,
                })
                self.assertEqual(login_calls, [KEY[:12]],
                                 "second Ping must not log in or send anything")
                self.assertEqual(sends, ["login"],
                                 "only the first Ping may send; second must send nothing")
            finally:
                release.set()
                if t1 is not None:
                    t1.join(5.0)
                if t2 is not None:
                    t2.join(5.0)
        self.assertFalse(t1.is_alive(), "first Ping did not finish after release")
        self.assertIn("result", first, "first Ping failed")
        self.assertTrue(self._guard_empty(),
                        "guard must be released when the first Ping finishes")

    # -- 2. guard released after success ------------------------------------
    def test_guard_released_after_success(self):
        self._seed()
        with ExitStack() as stack:
            login_calls = self._no_send_patches(stack)
            res1 = self.client.post(f"/api/mc/{RADIO}/ping/{KEY[:12]}", json={})
            self.assertEqual(res1.status_code, 200, res1.get_json())
            self.assertTrue(self._guard_empty(),
                            "success must release the in-flight guard")
            res2 = self.client.post(f"/api/mc/{RADIO}/ping/{KEY[:12]}", json={})
            self.assertEqual(res2.status_code, 200,
                             "a Ping after a finished one must not be 409")
            self.assertEqual(len(login_calls), 2,
                             "both sequential Pings must run")

    # -- 3. guard released after an exception -------------------------------
    def test_guard_released_after_exception(self):
        self._seed()
        with ExitStack() as stack:
            self._no_send_patches(stack)
            with mock.patch.object(
                mesh_mc, "_ensure_mc_tx_allowed",
                side_effect=RuntimeError("ping boom"),
            ):
                res1 = self.client.post(f"/api/mc/{RADIO}/ping/{KEY[:12]}", json={})
                self.assertEqual(res1.status_code, 503)
            self.assertTrue(self._guard_empty(),
                            "an exception must release the in-flight guard")
            res2 = self.client.post(f"/api/mc/{RADIO}/ping/{KEY[:12]}", json={})
            self.assertEqual(res2.status_code, 200,
                             "a Ping after an exception must not be stuck")

    # -- 3b. run_mc timeout releases when the coroutine really ends ---------
    def test_guard_released_when_run_mc_timeout_cancels_ping(self):
        self._seed()
        started = threading.Event()
        ended = threading.Event()

        async def slow_login(config_id, prefix, password=None, **kw):
            started.set()
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                # Simulate cleanup that outlives the timeout signal; the guard
                # must stay until this coroutine actually ends (finally).
                await asyncio.sleep(0.15)
                ended.set()
                raise

        with ExitStack() as stack:
            self._no_send_patches(stack, login_fn=slow_login)
            with self.assertRaises(RuntimeError) as cm:
                mesh_mc.ping_mc_node(RADIO, KEY[:12], password=None, timeout=0.05)
            self.assertIn("timed out", str(cm.exception).lower())
            self.assertTrue(started.is_set(), "Ping coroutine must have started")
            self.assertTrue(ended.is_set(),
                            "Ping coroutine must have ended before the guard frees")
            self.assertTrue(self._guard_empty(),
                            "run_mc timeout must not leave the guard stuck")

    # -- 4. hard 120 s expiry ------------------------------------------------
    def test_guard_expires_after_120s_even_without_release(self):
        with mock.patch.object(mesh_mc, "_ping_inflight_now", return_value=1000.0):
            token = mesh_mc._ping_inflight_acquire(RADIO, KEY)
            self.assertIsNotNone(token)
            self.assertIsNone(mesh_mc._ping_inflight_acquire(RADIO, KEY),
                              "a live guard must refuse a second Ping")
        with mock.patch.object(mesh_mc, "_ping_inflight_now", return_value=1121.0):
            token2 = mesh_mc._ping_inflight_acquire(RADIO, KEY)
            self.assertIsNotNone(
                token2,
                "a guard older than 120 s must expire and allow a new Ping",
            )
            # The stale coroutine's late release must not free the new owner.
            mesh_mc._ping_inflight_release(RADIO, KEY, token)
            self.assertIsNone(mesh_mc._ping_inflight_acquire(RADIO, KEY),
                              "old token must not release the new guard")
            mesh_mc._ping_inflight_release(RADIO, KEY, token2)
            self.assertTrue(self._guard_empty())

    # -- 5. different target is not blocked ----------------------------------
    def test_different_target_same_radio_is_not_blocked(self):
        self._seed()
        # Add a second contact on the same radio.
        with mc_connections_lock:
            mc_connections[RADIO]["contacts"][KEY2] = _contact(KEY2)
            mc_connections[RADIO]["live_contacts"][KEY2] = _contact(KEY2)
        with mock.patch.object(mesh_mc, "_ping_inflight_now", return_value=2000.0):
            tok_a = mesh_mc._ping_inflight_acquire(RADIO, KEY)
            self.assertIsNotNone(tok_a)
            tok_b = mesh_mc._ping_inflight_acquire(RADIO, KEY2)
            self.assertIsNotNone(tok_b,
                                 "the guard is per target, not per radio")
            mesh_mc._ping_inflight_release(RADIO, KEY, tok_a)
            mesh_mc._ping_inflight_release(RADIO, KEY2, tok_b)


if __name__ == "__main__":
    unittest.main()
