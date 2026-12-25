"""S555-T4 (Filip): a repeater/room server missing from the radio's contact table.

Correction to round T: OM must NOT add its stored contact to the radio on its
own (no CMD_ADD_UPDATE_CONTACT / update_contact / add_contact before Ping or
RPTR Manage login, and no retry that adds it).  Instead, when the target is
not on the radio — either OM's live set already knows it is app-only, or the
device answers ERR_CODE_NOT_FOUND — NOTHING is transmitted and every surface
shows the notice:

  Not sent: this repeater is not on the radio's contact list. Add it to the
  radio first, then Ping.

The existing "Add to radio" action (storeMcContact +
POST /api/mc/<radio>/contacts/<id>/store) is offered in the UI; OM never runs
it automatically.

Armed (re-introduce the round-T auto-add, or drop the notice -> these FAIL):
  * stale live set + radio holds the key (S555-T6) -> the local
    get_contact_by_key check refreshes OM's live entry and the request is
    sent (no update_contact/add_contact call);
  * stale live set + radio locally confirms absence -> the radio is asked
    locally before refusing, then the notice with zero sends and no add;
  * stale live set + local query fails -> the send is still attempted and the
    device's NOT_FOUND fallback gives the notice (never block on the query);
  * stale live set + NOT_FOUND from send_login -> notice, ONE companion
    attempt (no RF), NO retry, no add call, OM's own live set reconciled;
  * RPTR Manage read returns 503 with the same notice + not_on_radio flag and
    no add call;
  * RPTR Manage's real device error text is kept (ERR_CODE_ILLEGAL_ARG...);
  * a stale direct out_path whose login times out is still reset locally and
    retried ONCE by flood (no contact add);
  * a status send the library reports as None after NOT_FOUND checks the
    radio locally, reports the notice, and does not retry or add.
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

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s555t4-")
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

RADIO = "mc_s555t"
KEY = "aa" * 32
NOW = int(time.time())
NOT_SENT_PREFIX = "Not sent: "
NOTICE = ("Not sent: this repeater is not on the radio's contact list. "
          "Add it to the radio first, then Ping.")


class _Sub:
    def __init__(self):
        self.unsubscribed = False

    def unsubscribe(self):
        self.unsubscribed = True


def _event(name, payload=None):
    return SimpleNamespace(type=getattr(mesh_mc.EventType, name),
                           payload={} if payload is None else payload)


def _contact(**over):
    c = {
        "public_key": KEY,
        "adv_name": "SI-LJ-Trnovo II",
        "type": 2,
        "flags": 0,
        "out_path_len": -1,
        "out_path": "",
        "out_path_hash_mode": 0,
        "out_path_hash_size": 1,
        "last_advert": 0,
        "adv_lat": 46.05,
        "adv_lon": 14.5,
    }
    c.update(over)
    return c


class _Dispatcher:
    def __init__(self, mc):
        self.mc = mc

    async def wait_for_event(self, event_type, attribute_filters=None, timeout=None):
        ev = self.mc.next_event
        if ev is None:
            return None
        if ev.type == event_type:
            return ev
        # Real dispatcher waits for a matching push; this fake waits out the
        # short test timeout for the other (LOGIN_FAILED/SUCCESS) task.
        await asyncio.sleep(timeout if timeout is not None else 0.05)
        return None


class _FakeRadioMC:
    """Companion fake with a contact table, login plan and local commands.

    update_contact/add_contact are traps: calling either records the call so
    the tests prove OM never adds a contact on its own.
    """

    def __init__(self, *, on_radio=False, login_plan=None, status_plan=None,
                 local_query_fails=False):
        self.commands = self
        self.dispatcher = _Dispatcher(self)
        self.on_radio = bool(on_radio)
        self.local_query_fails = bool(local_query_fails)
        self.login_plan = list(login_plan or [])
        self.status_plan = list(status_plan or [])
        self.attempt = 0
        self.status_attempt = 0
        self.next_event = None
        self.radio_contact = None
        self.update_calls = []
        self.add_calls = []
        self.login_calls = []
        self.reset_calls = []
        self.status_calls = []
        self.telem_calls = []
        self.nb_calls = []
        self.owner_info_calls = []
        self.logout_calls = []
        self.set_time_calls = []
        self.get_contact_by_key_calls = []
        self.get_contacts_calls = 0

    def subscribe(self, event_type, cb):
        return _Sub()

    async def set_time(self, ts):
        self.set_time_calls.append(ts)
        return _event("OK", {})

    async def update_contact(self, contact):
        self.update_calls.append(dict(contact or {}))
        return _event("ERROR", {"error_code": 5, "code_string": "ERR_CODE_FILE_IO"})

    async def add_contact(self, contact):
        self.add_calls.append(dict(contact or {}))
        return await self.update_contact(contact)

    async def get_contacts(self):
        self.get_contacts_calls += 1
        if self.local_query_fails:
            raise RuntimeError("local get_contacts failed")
        payload = {}
        if self.on_radio and self.radio_contact:
            payload = {KEY: dict(self.radio_contact)}
        return _event("CONTACTS", payload)

    async def get_contact_by_key(self, pubkey):
        self.get_contact_by_key_calls.append(bytes(pubkey))
        if self.local_query_fails:
            raise RuntimeError("local get_contact_by_key failed")
        if self.on_radio:
            return _event("NEXT_CONTACT", dict(self.radio_contact or {"public_key": KEY}))
        return _event("ERROR", {"error_code": 2, "code_string": "ERR_CODE_NOT_FOUND"})

    async def send_login(self, dst, password):
        self.login_calls.append((dst, password))
        mode = (self.login_plan[self.attempt]
                if self.attempt < len(self.login_plan) else "OK")
        self.attempt += 1
        self.next_event = None
        if mode == "NOT_FOUND":
            return _event("ERROR", {"error_code": 2,
                                    "code_string": "ERR_CODE_NOT_FOUND"})
        if mode == "ILLEGAL_ARG":
            return _event("ERROR", {"error_code": 6,
                                    "code_string": "ERR_CODE_ILLEGAL_ARG"})
        if mode == "TABLE_FULL":
            return _event("ERROR", {"error_code": 3,
                                    "code_string": "ERR_CODE_TABLE_FULL"})
        if mode == "DIRECT_TIMEOUT":
            return _event("MSG_SENT", {"type": 0})
        if mode == "TIMEOUT_NO_FLAG":
            return _event("MSG_SENT", {})
        if mode == "FLOOD_TIMEOUT":
            return _event("MSG_SENT", {"type": 1})
        # "OK" (or default): LOGIN_SUCCESS reply after a flood login.
        self.next_event = _event("LOGIN_SUCCESS", {
            "permissions": 1, "is_admin": False,
            "pubkey_prefix": KEY[:12], "server_timestamp": NOW,
        })
        return _event("MSG_SENT", {"type": 1})

    async def reset_path(self, key):
        self.reset_calls.append(key)
        if self.radio_contact:
            self.radio_contact["out_path_len"] = -1
            self.radio_contact["out_path"] = ""
        return _event("OK", {})

    async def send_logout(self, key):
        self.logout_calls.append(key)
        return _event("OK", {})

    async def req_status_sync(self, contact, min_timeout=0):
        self.status_calls.append(dict(contact or {}))
        mode = (self.status_plan[self.status_attempt]
                if self.status_attempt < len(self.status_plan) else "OK")
        self.status_attempt += 1
        if mode == "NOT_FOUND_NONE":
            # meshcore binary.py req_status_sync turns EventType.ERROR into None
            return None
        if mode == "TIMEOUT_NONE":
            return None
        return {"pubkey_pre": KEY[:12], "bat": 3900, "uptime": 3600,
                "last_rssi": -60, "last_snr": 7.5}

    async def req_telemetry_sync(self, contact, min_timeout=0):
        self.telem_calls.append(dict(contact or {}))
        return []

    async def req_neighbours_sync(self, contact, **kw):
        self.nb_calls.append(dict(contact or {}))
        return {"neighbours_count": 0, "results_count": 0, "neighbours": []}

    async def send_binary_req(self, contact, request_type, **kw):
        self.owner_info_calls.append(dict(contact or {}))
        return _event("MSG_SENT", {"expected_ack": "0a0b0c0d"})


class S555T4PingRadioContactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if mesh_mc._mc_loop is None or not mesh_mc._mc_loop.is_running():
            mesh_mc.start_mc_loop()

    def setUp(self):
        self._old_config = dict(CONFIG)
        CONFIG["silent_mode"] = False
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "S555T radio", "enabled": True}]
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_anon_req_history.clear()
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

    def _seed(self, mc, contact=None, *, live=True):
        contact = dict(contact or _contact())
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "S555T radio",
                "status": "connected",
                "mc": mc,
                "node_info": {"public_key": "11" * 32, "path_hash_mode": 0},
                "contacts": {KEY: dict(contact)},
                "live_contacts": ({KEY: dict(contact)} if live else {}),
            }
        return contact

    def _ping_patches(self, contact):
        seen = {"status": [], "telemetry": [], "neighbours": [],
                "owner_info": [], "trace": []}

        async def fake_refresh(config_id, mc, full_key, c, wait_s=2.0):
            return c, {full_key: c}

        async def fake_status(config_id, mc, full_key, c, *a, **k):
            seen["status"].append(dict(c))
            return {"state": "ok", "sent": True,
                    "status": {"bat": 3900, "uptime": 3600}, "error": None}

        async def fake_telem(config_id, mc, full_key, c, *a, **k):
            seen["telemetry"].append(dict(c))
            return {"state": "ok", "sent": True, "readings": [],
                    "battery_v": 3.9, "mcu_temp_c": 21.0, "error": None}

        async def fake_nb(config_id, mc, full_key, c, *a, **k):
            seen["neighbours"].append(dict(c))
            return {"state": "ok", "sent": True, "count": 0,
                    "results_count": 0, "list": [], "error": None}

        async def fake_owner_info(config_id, mc, full_key, c, *a, **k):
            seen["owner_info"].append(dict(c))
            return {"state": "ok", "sent": True, "name": "SI-LJ-Trnovo II",
                    "owner": "Filip", "firmware": "v1.18", "rtt_ms": 30.0,
                    "error": None}

        async def fake_trace(config_id, mc, full_key, c, *a, **k):
            seen["trace"].append(dict(c))
            return {"state": "skipped", "sent": False,
                    "reason": "no known route, trace skipped"}

        return seen, [
            mock.patch.object(mesh_mc, "_mc_ping_refresh_contact", new=fake_refresh),
            mock.patch.object(mesh_mc, "_mc_ping_status_query", new=fake_status),
            mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=fake_telem),
            mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=fake_nb),
            mock.patch.object(mesh_mc, "_mc_ping_owner_info_query", new=fake_owner_info),
            mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=fake_trace),
        ]

    def _assert_not_sent_clean(self, out, logs, *, expected_message=NOTICE,
                               not_on_radio=True):
        self.assertEqual(out["air_packets"], 0)
        self.assertTrue(all(v == 0 for v in out["tx_breakdown"].values()))
        self.assertEqual(out["status_state"], "not_sent")
        self.assertEqual(out["not_on_radio"], not_on_radio)
        self.assertEqual(out["summary"], expected_message)
        self.assertEqual(out["status_message"], expected_message)
        self.assertEqual(out["status_error"], expected_message)
        self.assertEqual(out["note"], expected_message)
        self.assertTrue(out["summary"].startswith(NOT_SENT_PREFIX))
        blob = json.dumps(out, default=str).lower()
        self.assertNotIn("did not hear us", blob,
                         "tx_packets == 0 must never claim the repeater did not hear us")
        self.assertNotIn("no answer", blob,
                         "tx_packets == 0 must never say no answer anywhere")
        self.assertNotIn("no reply", blob,
                         "tx_packets == 0 must never say no reply anywhere")
        self.assertTrue(any("tx_packets=0" in msg and "Not sent:" in msg
                            for msg in logs.output),
                        f"the log summary must carry Not sent / tx_packets=0, got {logs.output}")

    # -- 1. live set lacks key + radio confirms absent: NOTHING is attempted ---
    def test_ping_app_only_target_sends_nothing_shows_notice_and_no_add(self):
        mc = _FakeRadioMC(on_radio=False)
        contact = self._seed(mc, _contact(), live=False)
        seen, patches = self._ping_patches(contact)
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            with self.assertLogs(mesh_mc.log, level="INFO") as logs:
                out = asyncio.run(mesh_mc._ping_mc_node_async(
                    RADIO, KEY[:12], password=None))

        self._assert_not_sent_clean(out, logs)
        self.assertTrue(out["login"]["not_sent"])
        self.assertTrue(out["login"]["not_on_radio"])
        self.assertEqual(out["login"]["error"], NOTICE)
        self.assertEqual(out["login"]["packets_sent"], 0)
        self.assertEqual(mc.login_calls, [],
                         "radio confirmed absent: no login request may be attempted")
        self.assertEqual(mc.status_calls, [])
        self.assertEqual(mc.telem_calls, [])
        self.assertEqual(mc.nb_calls, [])
        self.assertEqual(mc.owner_info_calls, [])
        self.assertEqual(mc.update_calls, [],
                         "OM must not add its stored contact to the radio")
        self.assertEqual(mc.add_calls, [],
                         "OM must not add its stored contact to the radio")
        self.assertEqual(mc.reset_calls, [])
        self.assertEqual(len(mc.get_contact_by_key_calls), 1,
                         "the stale live set must be checked against the radio locally")
        self.assertEqual(mc.get_contacts_calls, 0,
                         "an explicit local NOT_FOUND needs no get_contacts fallback")
        for kind in seen:
            self.assertEqual(seen[kind], [], f"no {kind} query may run")

    def test_shared_helper_skips_op_and_add_when_live_set_says_app_only(self):
        mc = _FakeRadioMC(on_radio=False)
        self._seed(mc, _contact(), live=False)
        called = []

        async def op(_contact):
            called.append(1)
            return _event("OK", {})

        outcome = asyncio.run(mesh_mc._mc_run_with_radio_contact_async(
            RADIO, mc, KEY, _contact(), op, label="test"))
        self.assertFalse(outcome.get("ok"))
        self.assertTrue(outcome.get("not_sent"))
        self.assertTrue(outcome.get("not_on_radio"))
        self.assertEqual(outcome.get("reason"), NOTICE)
        self.assertEqual(len(mc.get_contact_by_key_calls), 1,
                         "the live set alone must not decide; ask the radio locally")
        self.assertEqual(called, [], "the pre-send check must prevent the request")
        self.assertEqual(mc.update_calls, [])
        self.assertEqual(mc.add_calls, [])

    # -- 2. stale live set + NOT_FOUND fallback: no retry, no add, notice -----
    def test_ping_stale_live_not_found_fallback_shows_notice_no_retry_no_add(self):
        mc = _FakeRadioMC(on_radio=False, login_plan=["NOT_FOUND"])
        contact = self._seed(mc, _contact(), live=True)
        seen, patches = self._ping_patches(contact)
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            with self.assertLogs(mesh_mc.log, level="INFO") as logs:
                out = asyncio.run(mesh_mc._ping_mc_node_async(
                    RADIO, KEY[:12], password=None))

        self._assert_not_sent_clean(out, logs)
        self.assertEqual(len(mc.login_calls), 1,
                         "the companion refused the first login; NO retry may follow")
        self.assertEqual(mc.update_calls, [],
                         "NOT_FOUND must never trigger a contact add")
        self.assertEqual(mc.add_calls, [],
                         "NOT_FOUND must never trigger a contact add")
        self.assertEqual(mc.reset_calls, [])
        self.assertEqual(mc.status_calls, [])
        self.assertEqual(mc.get_contact_by_key_calls, [],
                         "explicit ERR_CODE_NOT_FOUND needs no extra local check")
        with mc_connections_lock:
            live = dict(mc_connections[RADIO]["live_contacts"])
        self.assertNotIn(KEY, live,
                         "OM's own live set must be reconciled to app-only")
        for kind in seen:
            self.assertEqual(seen[kind], [], f"no {kind} query may run")

    # -- 3. real device error text kept + tx==0 wording ------------------------
    def test_ping_device_error_reports_real_text_not_sent_tx_zero(self):
        mc = _FakeRadioMC(on_radio=True, login_plan=["ILLEGAL_ARG"])
        self._seed(mc, _contact(), live=True)
        with self.assertLogs(mesh_mc.log, level="INFO") as logs:
            out = asyncio.run(mesh_mc._ping_mc_node_async(
                RADIO, KEY[:12], password=None))
        expected = ("Not sent: Device rejected remote login: "
                    "ERR_CODE_ILLEGAL_ARG (error_code 6)")
        self._assert_not_sent_clean(out, logs, expected_message=expected,
                                   not_on_radio=False)
        self.assertIn("ERR_CODE_ILLEGAL_ARG", out["summary"])
        self.assertIn("error_code 6", out["summary"])
        self.assertEqual(len(mc.login_calls), 1)
        self.assertEqual(mc.update_calls, [])
        self.assertEqual(mc.add_calls, [])

    # -- 4. RPTR Manage: notice in 503, no sends/retries/adds -----------------
    def test_rptr_manage_app_only_503_shows_notice_no_sends_no_add(self):
        mc = _FakeRadioMC(on_radio=False)
        self._seed(mc, _contact(), live=False)
        res = self.client.post(
            f"/api/mc/{RADIO}/remote/{KEY[:12]}/read",
            json={"login": True, "login_only": True},
        )
        self.assertEqual(res.status_code, 503,
                         "RPTR Manage read must return 503 when the contact is not on the radio")
        body = res.get_json() or {}
        self.assertEqual(body.get("error"), NOTICE)
        self.assertTrue(body.get("not_on_radio"))
        self.assertTrue(body.get("not_sent"))
        self.assertEqual(mc.login_calls, [])
        self.assertEqual(mc.update_calls, [])
        self.assertEqual(mc.add_calls, [])
        self.assertEqual(mc.reset_calls, [])

    def test_rptr_manage_stale_live_not_found_503_shows_notice_no_retry_no_add(self):
        mc = _FakeRadioMC(on_radio=False, login_plan=["NOT_FOUND"])
        self._seed(mc, _contact(), live=True)
        res = self.client.post(
            f"/api/mc/{RADIO}/remote/{KEY[:12]}/read",
            json={"login": True, "login_only": True},
        )
        self.assertEqual(res.status_code, 503)
        body = res.get_json() or {}
        self.assertEqual(body.get("error"), NOTICE)
        self.assertTrue(body.get("not_on_radio"))
        self.assertTrue(body.get("not_sent"))
        self.assertEqual(len(mc.login_calls), 1,
                         "NOT_FOUND from the device must not be retried")
        self.assertEqual(mc.update_calls, [])
        self.assertEqual(mc.add_calls, [])
        with mc_connections_lock:
            self.assertNotIn(KEY, mc_connections[RADIO]["live_contacts"])

    def test_rptr_manage_real_device_error_text_503_no_add(self):
        mc = _FakeRadioMC(on_radio=True, login_plan=["ILLEGAL_ARG"])
        self._seed(mc, _contact(), live=True)
        res = self.client.post(
            f"/api/mc/{RADIO}/remote/{KEY[:12]}/read",
            json={"login": True, "login_only": True},
        )
        self.assertEqual(res.status_code, 503)
        body = res.get_json() or {}
        err = body.get("error", "")
        self.assertIn("Device rejected remote login", err)
        self.assertIn("ERR_CODE_ILLEGAL_ARG", err)
        self.assertIn("error_code 6", err)
        self.assertNotIn("did not hear us", err.lower())
        self.assertNotEqual(body.get("not_on_radio"), True)
        self.assertEqual(len(mc.login_calls), 1)
        self.assertEqual(mc.update_calls, [])
        self.assertEqual(mc.add_calls, [])

    # -- 5. stale direct out_path -> local reset_path -> ONE flood retry -----
    def test_stale_direct_login_timeout_resets_path_and_retries_flood_once(self):
        mc = _FakeRadioMC(on_radio=True,
                          login_plan=["DIRECT_TIMEOUT", "OK"])
        self._seed(mc, _contact(out_path_len=1, out_path="bb"), live=True)
        out = asyncio.run(mesh_mc._remote_read_async(
            RADIO, KEY[:12], password="", do_login=True, login_only=True))
        self.assertEqual(mc.reset_calls, [KEY],
                         "a direct login timeout must reset the path locally once")
        self.assertEqual(len(mc.login_calls), 2,
                         "exactly one flood retry after the reset")
        self.assertTrue(out["login"]["ok"])
        self.assertTrue(out["login"].get("flood_retry"))
        self.assertTrue(out["login"].get("direct_timed_out"))
        self.assertEqual(out["login"].get("packets_sent"), 2,
                         "direct login + one flood retry")
        self.assertEqual(mc.update_calls, [],
                         "the contact was on the radio; no add may happen")
        self.assertEqual(mc.add_calls, [])
        with mc_connections_lock:
            c = mc_connections[RADIO]["contacts"][KEY]
        self.assertEqual(c["out_path_len"], -1,
                         "the stale stored path must be cleared in OM state")
        self.assertEqual(c["out_path"], "")

    def test_direct_timeout_retries_flood_only_once_then_reports_no_answer(self):
        mc = _FakeRadioMC(on_radio=True,
                          login_plan=["DIRECT_TIMEOUT", "FLOOD_TIMEOUT"])
        self._seed(mc, _contact(out_path_len=1, out_path="bb"), live=True)
        # The radio's own full record (this fake's update_contact always
        # answers ERR_CODE_FILE_IO, i.e. the radio refuses the write).
        mc.radio_contact = dict(_contact(out_path_len=-1, out_path=""),
                                adv_name="Radio's own name", flags=0,
                                last_advert=1, adv_lat=46.0, adv_lon=14.0,
                                out_path_hash_mode=0)
        out = asyncio.run(mesh_mc._remote_read_async(
            RADIO, KEY[:12], password="", do_login=True, login_only=True))
        self.assertEqual(mc.reset_calls, [KEY])
        self.assertEqual(len(mc.login_calls), 2,
                         "the flood fallback is attempted ONCE, never more")
        self.assertFalse(out["login"]["ok"])
        self.assertIn("Login timed out", out["login"]["error"])
        # S556-V (finding 1) + Claude's review: the flood retry also got no
        # reply, so the stored route is written back with update_contact
        # (local CMD_ADD_UPDATE_CONTACT, zero RF), built from the RADIO's own
        # record. This radio refuses the write, so OM keeps showing the reset
        # (OM's view follows the radio, never the other way round).
        self.assertEqual(len(mc.update_calls), 1,
                         "a silent flood retry must try to restore the stored route")
        self.assertEqual(mc.update_calls[0]["out_path_len"], 1)
        self.assertEqual(mc.update_calls[0]["out_path"], "bb")
        self.assertEqual(mc.update_calls[0]["adv_name"], "Radio's own name")
        self.assertEqual(mc.add_calls, [])
        with mc_connections_lock:
            self.assertEqual(mc_connections[RADIO]["contacts"][KEY]["out_path_len"], -1)
            self.assertEqual(mc_connections[RADIO]["contacts"][KEY]["out_path"], "")
            self.assertEqual(mc_connections[RADIO]["live_contacts"][KEY]["out_path"], "")

    def test_stale_direct_path_detected_from_contact_when_sent_flag_absent(self):
        mc = _FakeRadioMC(on_radio=True,
                          login_plan=["TIMEOUT_NO_FLAG", "OK"])
        self._seed(mc, _contact(out_path_len=2, out_path="aabb"), live=True)
        out = asyncio.run(mesh_mc._remote_read_async(
            RADIO, KEY[:12], password="", do_login=True, login_only=True))
        self.assertEqual(mc.reset_calls, [KEY],
                         "out_path_len >= 0 must trigger the flood fallback even "
                         "when the MSG_SENT payload carries no flood flag")
        self.assertTrue(out["login"]["ok"])
        self.assertEqual(mc.update_calls, [])
        self.assertEqual(mc.add_calls, [])

    # -- 6. library swallowed NOT_FOUND -> local check, notice, no retry/add --
    def test_status_send_swallowed_not_found_reports_notice_no_retry_no_add(self):
        mc = _FakeRadioMC(on_radio=False, status_plan=["NOT_FOUND_NONE", "OK"])
        contact = self._seed(mc, _contact(), live=True)  # stale live set

        async def fake_login(config_id, prefix, password=None, **kw):
            return {"login": {"ok": True, "is_admin": False, "permissions": 0,
                              "sent": True, "packets_sent": 1}}

        async def fake_refresh(config_id, m, full_key, c, wait_s=2.0):
            return c, {full_key: c}

        async def fake_telem(*a, **k):
            raise AssertionError("telemetry must not be attempted after the radio says absent")

        async def fake_nb(*a, **k):
            raise AssertionError("neighbours must not be attempted after the radio says absent")

        async def fake_owner_info(*a, **k):
            raise AssertionError("owner info must not be attempted after the radio says absent")

        async def fake_trace(*a, **k):
            raise AssertionError("trace must not be attempted after the radio says absent")

        with mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
             mock.patch.object(mesh_mc, "_mc_ping_refresh_contact", new=fake_refresh), \
             mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=fake_telem), \
             mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=fake_nb), \
             mock.patch.object(mesh_mc, "_mc_ping_owner_info_query", new=fake_owner_info), \
             mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=fake_trace):
            out = asyncio.run(mesh_mc._ping_mc_node_async(
                RADIO, KEY[:12], password=None))

        # req_status_sync returned None (library swallowed NOT_FOUND) -> the
        # helper checked the radio's own table locally (zero RF), found it
        # absent and returned the notice. NO retry, NO contact add. Later
        # sections re-check the radio locally before refusing as well.
        self.assertEqual(len(mc.status_calls), 1,
                         "the status send must NOT be retried")
        self.assertGreaterEqual(len(mc.get_contact_by_key_calls), 1,
                                "the swallowed ERROR must be verified locally")
        self.assertEqual(mc.update_calls, [])
        self.assertEqual(mc.add_calls, [])
        self.assertEqual(out["status_state"], "not_sent")
        self.assertEqual(out["status_error"], NOTICE)
        self.assertEqual(out["status_message"], NOTICE)
        self.assertTrue(out["not_on_radio"])
        self.assertEqual(out["summary"], NOTICE)
        self.assertIsNone(out["status"])
        self.assertEqual(mc.telem_calls, [])
        self.assertEqual(mc.nb_calls, [])
        self.assertEqual(mc.owner_info_calls, [])
        with mc_connections_lock:
            self.assertNotIn(KEY, mc_connections[RADIO]["live_contacts"])
        self.assertEqual(contact["public_key"], KEY)

    # -- 7. S555-T6: stale live set + local radio contact check --------------
    def test_stale_live_set_radio_holds_key_sends_and_refreshes_live_entry(self):
        mc = _FakeRadioMC(on_radio=True)
        radio_contact = _contact(adv_name="SI-LJ-Trnovo II (on radio)",
                                 out_path_len=1, out_path="cc")
        mc.radio_contact = radio_contact
        self._seed(mc, _contact(), live=False)

        out = asyncio.run(mesh_mc._remote_read_async(
            RADIO, KEY[:12], password="", do_login=True, login_only=True))

        self.assertEqual(len(mc.login_calls), 1,
                         "the radio holds the key; the login request must be sent")
        self.assertTrue(out["login"]["ok"])
        self.assertEqual(len(mc.get_contact_by_key_calls), 1,
                         "a stale live set must be checked against the radio locally")
        self.assertEqual(mc.update_calls, [],
                         "OM must not add or change the radio's contact")
        self.assertEqual(mc.add_calls, [],
                         "OM must not add or change the radio's contact")
        with mc_connections_lock:
            live = dict(mc_connections[RADIO]["live_contacts"])
        self.assertIn(KEY, live,
                      "OM's live entry must be refreshed when the radio holds the key")
        self.assertEqual(live[KEY].get("adv_name"), "SI-LJ-Trnovo II (on radio)")
        self.assertEqual(live[KEY].get("out_path"), "cc")

    def test_stale_live_set_radio_lacks_key_notice_zero_sends(self):
        mc = _FakeRadioMC(on_radio=False)
        contact = self._seed(mc, _contact(), live=False)
        seen, patches = self._ping_patches(contact)
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            with self.assertLogs(mesh_mc.log, level="INFO") as logs:
                out = asyncio.run(mesh_mc._ping_mc_node_async(
                    RADIO, KEY[:12], password=None))

        self._assert_not_sent_clean(out, logs)
        self.assertEqual(len(mc.get_contact_by_key_calls), 1,
                         "the radio must be asked locally before refusing")
        self.assertEqual(mc.login_calls, [],
                         "the radio confirmed absence: zero sends")
        self.assertEqual(mc.status_calls, [])
        self.assertEqual(mc.update_calls, [])
        self.assertEqual(mc.add_calls, [])
        for kind in seen:
            self.assertEqual(seen[kind], [], f"no {kind} query may run")

    def test_stale_live_set_local_query_fails_sends_not_found_gives_notice(self):
        mc = _FakeRadioMC(on_radio=False, login_plan=["NOT_FOUND"],
                          local_query_fails=True)
        contact = self._seed(mc, _contact(), live=False)
        seen, patches = self._ping_patches(contact)
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            with self.assertLogs(mesh_mc.log, level="INFO") as logs:
                out = asyncio.run(mesh_mc._ping_mc_node_async(
                    RADIO, KEY[:12], password=None))

        self._assert_not_sent_clean(out, logs)
        self.assertEqual(len(mc.get_contact_by_key_calls), 1,
                         "the pre-send local query was attempted")
        self.assertEqual(mc.get_contacts_calls, 1,
                         "the get_contact_by_key failure fell back to get_contacts")
        self.assertEqual(len(mc.login_calls), 1,
                         "a failed local query must not block the send attempt")
        self.assertEqual(mc.update_calls, [],
                         "NOT_FOUND must never trigger a contact add")
        self.assertEqual(mc.add_calls, [],
                         "NOT_FOUND must never trigger a contact add")
        for kind in seen:
            self.assertEqual(seen[kind], [], f"no {kind} query may run")
        with mc_connections_lock:
            self.assertNotIn(KEY, mc_connections[RADIO]["live_contacts"])


if __name__ == "__main__":
    unittest.main()
