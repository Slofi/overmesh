"""S555-R2: honest Ping wording when a login gets no answer.

Upstream fact, verified against meshcore-dev/MeshCore
examples/simple_repeater/MyMesh.cpp:
  * handleLoginReq (line 103) returns 0 for an invalid password (line 125);
  * onAnonDataRecv (line 699) calls it at line 711 and then does
    `if (reply_len == 0) return;` at line 722.
So a login the repeater does not accept sends NO reply at all. OM cannot tell
"wrong/blank password refused" from "the repeater did not hear the login", and
must never call a silent login refused or claim a guest password as fact.

Armed: on the R wording (status_state='needs_login' with "this repeater has a
guest password: status needs a login" / "saved login was refused: ...") every
test below FAILS.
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

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s555r2-")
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

RADIO = "mc_s555r2"
KEY = "aa" * 32
NOW = int(time.time())

REACHABLE_TEXT = (
    "No answer to the guest login: this repeater most likely has a guest "
    "password. Status needs a login."
)
UNREACHABLE_TEXT = (
    "No answer: the repeater did not hear us, or it has a guest password."
)
SAVED_TEXT = "No answer to the saved login (wrong password, or not heard)."


def _contact(ctype=2, **over):
    c = {
        "public_key": KEY,
        "adv_name": "Krim RPTR",
        "type": ctype,
        "out_path_len": 0,
        "out_path": "",
        "out_path_hash_size": 1,
    }
    c.update(over)
    return c


class S555R2PingWordingTests(unittest.TestCase):
    def setUp(self):
        self._old_config = dict(CONFIG)
        CONFIG["silent_mode"] = False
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

    def _seed(self, out_path_len=0):
        contact = _contact(out_path_len=out_path_len,
                           out_path="" if out_path_len == 0 else "aa")
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "S555R2 radio",
                "status": "connected",
                "mc": SimpleNamespace(commands=SimpleNamespace()),
                "node_info": {"path_hash_mode": 0},
                "contacts": {KEY: dict(contact)},
                "live_contacts": {KEY: dict(contact)},
            }

    def _run_ping(self, password=None, trace_state="skipped", owner_ok=True):
        self._seed(out_path_len=0 if owner_ok else -1)
        login_calls = []

        async def fake_login(config_id, prefix, password=None, do_login=False,
                             login_only=False, capture_reply=False, **kw):
            login_calls.append(password)
            return {"login": {"ok": False, "error": "Login timed out (no reply)"}}

        async def fake_owner(*a, **k):
            return {
                "reachable": True, "rate_limited": False,
                "owner": {"name": "Krim RPTR", "owner": "Krim team", "clock": NOW},
                "rtt_ms": 80.0, "reply": {}, "error": None, "sent": True,
            }

        async def fake_regions(*a, **k):
            return {"ok": True, "state": "ok", "sent": True, "names": ["si"]}

        async def fake_trace(*a, **k):
            if trace_state == "ok":
                return {"state": "ok", "sent": True, "it_hears_us_snr": 6.0,
                        "we_hear_it_snr": 5.0, "relays": [], "path": []}
            return {"state": "skipped", "sent": False,
                    "reason": "no known route, trace skipped"}

        with mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=fake_owner), \
             mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=fake_regions), \
             mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=fake_trace):
            out = asyncio.run(mesh_mc._ping_mc_node_async(
                RADIO, KEY[:12], password=password))
        return out, login_calls

    def _assert_no_refused(self, out):
        blob = json.dumps(out, default=str).lower()
        self.assertNotIn("refused", blob,
                         "a silent login must never be called refused")
        self.assertNotIn("refusal", blob,
                         "a silent login must never be called a refusal")

    def test_guest_silent_login_with_another_reply_uses_reachable_wording(self):
        out, calls = self._run_ping(password=None)
        self.assertEqual(calls, [""])
        self.assertTrue(out["reachable"],
                        "anonymous owner/regions proved the repeater hears us")
        self.assertEqual(out["status_state"], "login_no_answer_reachable")
        self.assertEqual(out["status_message"], REACHABLE_TEXT)
        self.assertEqual(out["status_error"], REACHABLE_TEXT)
        self.assertEqual(out["note"], REACHABLE_TEXT)
        self.assertEqual(out["summary"], REACHABLE_TEXT)
        self._assert_no_refused(out)

    def test_guest_silent_login_with_nothing_else_uses_unreachable_wording(self):
        out, _ = self._run_ping(password=None, owner_ok=False)
        self.assertFalse(out["reachable"], "nothing answered")
        self.assertEqual(out["status_state"], "login_no_answer_unreachable")
        self.assertEqual(out["status_message"], UNREACHABLE_TEXT)
        self.assertEqual(out["status_error"], UNREACHABLE_TEXT)
        self.assertEqual(out["note"], UNREACHABLE_TEXT)
        self.assertEqual(out["summary"], UNREACHABLE_TEXT)
        self._assert_no_refused(out)

    def test_saved_silent_login_uses_saved_login_wording(self):
        # Even when anonymous steps prove the repeater hears us, a saved
        # password with no answer has its own honest wording.
        out, calls = self._run_ping(password="saved-secret")
        self.assertEqual(calls, ["saved-secret"])
        self.assertTrue(out["reachable"])
        self.assertEqual(out["login"]["source"], "saved")
        self.assertEqual(out["status_state"], "saved_login_no_answer")
        self.assertEqual(out["status_message"], SAVED_TEXT)
        self.assertEqual(out["status_error"], SAVED_TEXT)
        self.assertEqual(out["note"], SAVED_TEXT)
        self.assertEqual(out["summary"], SAVED_TEXT)
        self._assert_no_refused(out)

    def test_summary_falls_back_to_the_exact_three_wordings(self):
        cases = {
            "login_no_answer_reachable": REACHABLE_TEXT,
            "login_no_answer_unreachable": UNREACHABLE_TEXT,
            "saved_login_no_answer": SAVED_TEXT,
        }
        for state, expected in cases.items():
            got = mesh_mc._mc_ping_summary_text({
                "status_state": state, "reachable": True,
            })
            self.assertEqual(got, expected, f"summary fallback for {state}")
            self.assertNotIn("refused", got.lower())
        self.assertIn("most likely", REACHABLE_TEXT)
        self.assertIn("did not hear us", UNREACHABLE_TEXT)
        self.assertIn("wrong password, or not heard", SAVED_TEXT)
        for text in cases.values():
            self.assertNotIn("refused", text.lower())
            self.assertNotIn("refusal", text.lower())


if __name__ == "__main__":
    unittest.main()
