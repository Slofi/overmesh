"""S556-V: permanent tests for the 2026-12-25.1 bug sweep findings (V1-V9).

Each finding gets its own test:
  V1 direct-login timeout keeps the flood retry but snapshots/restores the
     stored route on the radio (local update_contact/CMD_ADD_UPDATE_CONTACT)
     and in OM state/archive when the retry also gets no reply;
  V2 Ping binary sends hold meshcore's per-radio _mesh_request_lock through
     MSG_SENT only, so overlapping sends cannot cross-consume replies;
  V3 route-after-login carries out_path_hash_mode and route_back prefers
     precomputed relays (2-byte/3-byte hops stay intact);
  V4 short passwords never rewrite full_key or OM-built labels, while a long
     password quoted by an exception is redacted from result and logs;
  V5 the pre-send local contact lookup is bounded and cached per Ping;
  V6 RPTR Manage's read route redacts the password and the raw debug log
     filter masks CMD_SEND_LOGIN (0x1a) password bytes only;
  V7 route-back wording comes from facts and never contradicts the Hops row;
  V8 the login wait uses suggested_timeout / 800 capped by the deadline;
  V9 spent Ping budget skips sections instead of transmitting.

Armed: removing any fix makes the matching test fail (documented in the S556-V
report; V2 and V4 were armed explicitly).
"""
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s556v-")
_TEST_ROOT = Path(_TEST_DIR.name)
_CONFIG_PATH = _TEST_ROOT / "config.json"
_DATA_DIR = _TEST_ROOT / "data"
_DATA_DIR.mkdir(parents=True, exist_ok=True)
_CONFIG_PATH.write_text(json.dumps({"nodes": [], "mc_nodes": [], "gps": {}, "silent_mode": False}))
os.environ.setdefault("OVERMESH_CONFIG", str(_CONFIG_PATH))
os.environ.setdefault("OVERMESH_DATA_DIR", str(_DATA_DIR))
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import mesh_mc  # noqa: E402
from config import CONFIG  # noqa: E402
from routes import mc as mc_routes  # noqa: E402
from state import mc_connections, mc_connections_lock  # noqa: E402

RADIO = "mc_s556v"
KEY = "aa" * 32
OTHER_KEY = "bb" * 32
SECRET = "S3cret-Guest-Pass-!"


def _ev(name, payload=None):
    return SimpleNamespace(type=getattr(mesh_mc.EventType, name),
                           payload={} if payload is None else payload)


class _Sub:
    def unsubscribe(self):
        pass


def _contact(**over):
    c = {
        "public_key": KEY,
        "adv_name": "Krim RPTR",
        "type": 2,
        "flags": 0,
        "out_path_len": -1,
        "out_path": "",
        "out_path_hash_mode": -1,
        "out_path_hash_size": 1,
        "last_advert": 0,
        "adv_lat": 46.0,
        "adv_lon": 14.0,
    }
    c.update(over)
    return c


class _Dispatcher:
    def __init__(self, mc):
        self.mc = mc

    async def wait_for_event(self, event_type, attribute_filters=None, timeout=None):
        ev = self.mc.next_event
        if ev is not None and ev.type == event_type:
            return ev
        await asyncio.sleep(0.001)
        return None


class S556VSweepFixTests(unittest.TestCase):
    def setUp(self):
        self._old_config = dict(CONFIG)
        self._old_archive_path = mesh_mc.MC_CONTACT_ARCHIVE_PATH
        CONFIG["silent_mode"] = False
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "S556V radio", "enabled": True}]
        mesh_mc.MC_CONTACT_ARCHIVE_PATH = str(_DATA_DIR / "mc_contacts_archive.json")
        try:
            os.unlink(mesh_mc.MC_CONTACT_ARCHIVE_PATH)
        except OSError:
            pass
        mesh_mc._mc_contact_archive_cache = None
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
        mesh_mc.MC_CONTACT_ARCHIVE_PATH = self._old_archive_path
        mesh_mc._mc_contact_archive_cache = None
        CONFIG.clear()
        CONFIG.update(self._old_config)

    def _seed(self, contact, *, live=True):
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "S556V radio",
                "status": "connected",
                "node_info": {"path_hash_mode": 0},
                "contacts": {KEY: dict(contact)},
                "live_contacts": ({KEY: dict(contact)} if live else {}),
            }

    # -- V1: failed direct login keeps the stored route ----------------------
    def test_v1_silent_flood_retry_restores_route_everywhere(self):
        contact = _contact(out_path_len=1, out_path="bb",
                           out_path_hash_mode=0, out_path_hash_size=1)
        self._seed(contact)
        mesh_mc._mc_archive_merge_contacts(RADIO, {KEY: dict(contact)})

        class MC:
            def __init__(self):
                self.commands = self
                self.next_event = None
                self.reset_calls = []
                self.update_calls = []
                self.add_calls = []
                self.login_calls = []

            def subscribe(self, *a, **k):
                return _Sub()

            async def send_login(self, dst, password):
                self.login_calls.append((dst, password))
                # first attempt DIRECT (type 0), retry FLOOD (type 1); both silent
                return _ev("MSG_SENT", {"type": 0 if len(self.login_calls) == 1 else 1})

            async def reset_path(self, key):
                self.reset_calls.append(key)
                return _ev("OK", {})

            async def update_contact(self, c):
                self.update_calls.append(dict(c))
                return _ev("OK", {})

            async def get_contact_by_key(self, pubkey):
                # Claude, S556 review: the radio's OWN record is newer than
                # OM's copy (other name, position, last_advert); the restore
                # must write it back with only the route changed.
                return _ev("NEXT_CONTACT", {
                    "public_key": KEY, "adv_name": "Krim RPTR v2", "type": 2,
                    "flags": 1, "out_path_len": -1, "out_path": "",
                    "out_path_hash_mode": 0, "last_advert": 1766660000,
                    "adv_lat": 46.123456, "adv_lon": 14.654321,
                })

            async def add_contact(self, c):
                self.add_calls.append(dict(c))
                return _ev("OK", {})

            def __getattr__(self, name):
                if name == "dispatcher":
                    return self._dispatcher
                raise AttributeError(name)

            @property
            def _dispatcher(self):
                if not hasattr(self, "_disp"):
                    self._disp = _Dispatcher(self)
                return self._disp

        mc = MC()
        with self.assertLogs(mesh_mc.log, level="INFO") as logs:
            out = asyncio.run(mesh_mc._remote_login_async(
                mc, KEY, "wrong-password", timeout=0.02, config_id=RADIO,
                contact=contact))
        self.assertFalse(out["ok"])
        self.assertTrue(out.get("timed_out"))
        self.assertTrue(out.get("flood_retry"))
        self.assertTrue(out.get("route_restored"))
        written = mc.update_calls[0] if mc.update_calls else {}
        self.assertEqual(written.get("adv_name"), "Krim RPTR v2",
                         "the radio's own name is kept, never OM's older copy")
        self.assertEqual(written.get("adv_lat"), 46.123456)
        self.assertEqual(written.get("last_advert"), 1766660000)
        self.assertEqual(written.get("flags"), 1)
        self.assertEqual(mc.reset_calls, [KEY])
        self.assertEqual(len(mc.login_calls), 2,
                         "the single flood retry after a direct timeout is kept")
        self.assertEqual(len(mc.update_calls), 1,
                         "silent flood retry must restore the radio route")
        restored = mc.update_calls[0]
        self.assertEqual(restored["out_path_len"], 1)
        self.assertEqual(restored["out_path"], "bb")
        self.assertEqual(restored["out_path_hash_mode"], 0)
        self.assertEqual(mc.add_calls, [], "update_contact must update, never add")
        with mc_connections_lock:
            for bucket in ("contacts", "live_contacts"):
                c = mc_connections[RADIO][bucket][KEY]
                self.assertEqual(c["out_path_len"], 1)
                self.assertEqual(c["out_path"], "bb")
        archived = mesh_mc.get_mc_contact_archive(RADIO)[KEY]
        self.assertEqual(archived["out_path_len"], 1)
        self.assertEqual(archived["out_path"], "bb")
        joined = "\n".join(logs.output)
        self.assertIn("restored stored route", joined)
        self.assertNotIn("flood retry answered", joined)

    def test_v1_unreadable_radio_record_writes_nothing_and_keeps_reset(self):
        # Claude, S556 review: without the radio's own record a restore would
        # write OM's (possibly stale or partial) copy over the radio's name and
        # position. No fresh record -> no write, and OM shows the reset too.
        contact = _contact(out_path_len=1, out_path="bb",
                           out_path_hash_mode=0, out_path_hash_size=1)
        self._seed(contact)
        mesh_mc._mc_archive_merge_contacts(RADIO, {KEY: dict(contact)})

        class MC:
            def __init__(self):
                self.commands = self
                self.next_event = None
                self.reset_calls = []
                self.update_calls = []
                self.login_calls = []

            def subscribe(self, *a, **k):
                return _Sub()

            async def send_login(self, dst, password):
                self.login_calls.append((dst, password))
                return _ev("MSG_SENT", {"type": 0 if len(self.login_calls) == 1 else 1})

            async def reset_path(self, key):
                self.reset_calls.append(key)
                return _ev("OK", {})

            async def update_contact(self, c):
                self.update_calls.append(dict(c))
                return _ev("OK", {})

            async def get_contact_by_key(self, pubkey):
                raise RuntimeError("local read failed")

            async def get_contacts(self):
                raise RuntimeError("local read failed")

            def __getattr__(self, name):
                if name == "dispatcher":
                    return self._dispatcher
                raise AttributeError(name)

            @property
            def _dispatcher(self):
                if not hasattr(self, "_disp"):
                    self._disp = _Dispatcher(self)
                return self._disp

        mc = MC()
        with self.assertLogs(mesh_mc.log, level="INFO") as logs:
            out = asyncio.run(mesh_mc._remote_login_async(
                mc, KEY, "wrong-password", timeout=0.02, config_id=RADIO,
                contact=contact))
        self.assertTrue(out.get("timed_out"))
        self.assertTrue(out.get("flood_retry"))
        self.assertFalse(out.get("route_restored"))
        self.assertEqual(mc.update_calls, [], "nothing may be written to the radio")
        with mc_connections_lock:
            for bucket in ("contacts", "live_contacts"):
                c = mc_connections[RADIO][bucket][KEY]
                self.assertEqual(c["out_path_len"], -1, "OM follows the radio: reset")
        self.assertIn("route left reset to flood", "\n".join(logs.output))

    def test_v4_any_error_suffix_key_is_scrubbed_structural_untouched(self):
        # Claude, S556 review: a section's own *_error / *_note text is error
        # text even when its key is not in the fixed list.
        secret = "Sup3r-Secret-Guest!"
        res = {
            "full_key": KEY,
            "owner_info": {"owner_info_error": f"boom {secret}", "name": "Krim"},
            "trace_note": f"x {secret} y",
            "label": "saved login · password: saved",
        }
        out = mesh_mc._mc_redact_secret_obj(res, secret)
        self.assertNotIn(secret, json.dumps(out))
        self.assertEqual(out["full_key"], KEY)
        self.assertEqual(out["owner_info"]["name"], "Krim")
        self.assertEqual(out["label"], res["label"])

    def test_v1_answered_flood_retry_keeps_new_state(self):
        contact = _contact(out_path_len=1, out_path="bb",
                           out_path_hash_mode=0, out_path_hash_size=1)
        self._seed(contact)

        class MC:
            def __init__(self):
                self.commands = self
                self.next_event = None
                self.update_calls = []
                self.login_calls = []

            def subscribe(self, *a, **k):
                return _Sub()

            async def send_login(self, dst, password):
                self.login_calls.append((dst, password))
                if len(self.login_calls) == 1:
                    self.next_event = None
                    return _ev("MSG_SENT", {"type": 0})
                self.next_event = _ev("LOGIN_SUCCESS", {
                    "permissions": 1, "is_admin": False,
                    "pubkey_prefix": KEY[:12], "server_timestamp": int(time.time()),
                })
                return _ev("MSG_SENT", {"type": 1})

            async def reset_path(self, key):
                return _ev("OK", {})

            async def update_contact(self, c):
                self.update_calls.append(dict(c))
                return _ev("OK", {})

            def __getattr__(self, name):
                if name == "dispatcher":
                    return self._dispatcher
                raise AttributeError(name)

            @property
            def _dispatcher(self):
                if not hasattr(self, "_disp"):
                    self._disp = _Dispatcher(self)
                return self._disp

        mc = MC()
        with self.assertLogs(mesh_mc.log, level="INFO") as logs:
            out = asyncio.run(mesh_mc._remote_login_async(
                mc, KEY, "", timeout=0.02, config_id=RADIO, contact=contact))
        self.assertTrue(out["ok"])
        self.assertTrue(out.get("flood_retry"))
        self.assertNotIn("route_restored", out)
        self.assertEqual(mc.update_calls, [],
                         "an answering flood retry keeps the new flood route")
        with mc_connections_lock:
            self.assertEqual(mc_connections[RADIO]["contacts"][KEY]["out_path_len"], -1)
        self.assertIn("keeping new route state", "\n".join(logs.output))

    # -- V2: overlapping Ping binary sends serialise through MSG_SENT --------
    def test_v2_overlapping_ping_binary_requests_serialise_through_lock(self):
        async def run():
            class MC:
                def __init__(self):
                    self.commands = self
                    self._reader = object()
                    self._mesh_request_lock = asyncio.Lock()
                    self.subs = {}
                    self.active = 0
                    self.max_active = 0
                    self.lock_held = []
                    self.first_tag = None

                def subscribe(self, etype, cb):
                    self.subs.setdefault(etype, []).append(cb)
                    return _Sub()

                def dispatch(self, payload):
                    for cb in list(self.subs.get(mesh_mc.EventType.BINARY_RESPONSE, [])):
                        cb(_ev("BINARY_RESPONSE", payload))

                async def send_binary_req(self, contact, req_type, data=None,
                                          context=None, timeout=None, min_timeout=0):
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                    self.lock_held.append(self._mesh_request_lock.locked())
                    tag = "a1b2c3d4" if req_type == mesh_mc.BinaryReqType.STATUS else "b1b2b3b4"
                    if self.active > 1:
                        # meshcore send() subscribes before sending and both
                        # waiters receive the FIRST MSG_SENT when two sends
                        # overlap; serialised sends each get their own tag.
                        tag = self.first_tag
                    else:
                        self.first_tag = tag
                    await asyncio.sleep(0.03)
                    self.active -= 1
                    data_hex = "cafe" if tag == "a1b2c3d4" else "beef"
                    asyncio.get_running_loop().call_later(
                        0.02, lambda t=tag, d=data_hex: self.dispatch(
                            {"tag": t, "data": d}))
                    return _ev("MSG_SENT", {
                        "expected_ack": bytes.fromhex(tag),
                        "suggested_timeout": 1000,
                    })

            mc = MC()
            contact = _contact()
            r1 = asyncio.create_task(mesh_mc._mc_ping_binary_sync(
                mc, contact, mesh_mc.BinaryReqType.STATUS,
                mesh_mc.EventType.STATUS_RESPONSE, timeout_s=1.0,
                full_key=KEY, generic_parser=lambda raw: raw))
            await asyncio.sleep(0)
            r2 = asyncio.create_task(mesh_mc._mc_ping_binary_sync(
                mc, contact, mesh_mc.BinaryReqType.TELEMETRY,
                mesh_mc.EventType.TELEMETRY_RESPONSE, timeout_s=1.0,
                full_key=KEY, generic_parser=lambda raw: raw))
            out1, out2 = await asyncio.gather(r1, r2)
            return mc, out1, out2

        mc, r1, r2 = asyncio.run(run())
        self.assertEqual(r1["payload"], b"\xca\xfe")
        self.assertEqual(r2["payload"], b"\xbe\xef",
                         "overlapping Ping sends cross-consumed MSG_SENT tags")
        self.assertLessEqual(mc.max_active, 1,
                             "Ping binary sends overlapped inside the radio send")
        self.assertTrue(all(mc.lock_held),
                        "the library request lock must be held through MSG_SENT")

    # -- V3: multi-byte path hashes survive route-back -----------------------
    def test_v3_route_back_keeps_multibyte_hops_and_prefers_precomputed(self):
        contact = _contact(out_path_len=2, out_path="aabbccdd",
                           out_path_hash_mode=1, out_path_hash_size=None)
        result = {
            "full_key": KEY,
            "route_after_login": {
                "out_path": "aabbccdd", "out_path_len": 2,
                "out_path_hash_size": None, "direct": True, "hops": 2,
                "relays": [],
            },
            "trace": None,
            "reply": {"reply_route_type": "DIRECT", "reply_path_len": 0},
        }
        info = mesh_mc._mc_ping_route_back_info(result, contact, {})
        self.assertEqual(info["relay_hashes"], ["aabb", "ccdd"],
                         "mode 1 means 2-byte hops, not 1-byte slices")
        self.assertEqual(info["relay_names"], ["aabb", "ccdd"])

        result2 = {
            "full_key": KEY,
            "route_after_login": {
                "out_path": "aabbccdd", "out_path_len": 2,
                "out_path_hash_size": None, "out_path_hash_mode": 1,
                "direct": True, "hops": 2,
                "relays": [
                    {"hash": "aabb", "name": "Relay One"},
                    {"hash": "ccdd", "name": "Relay Two"},
                ],
                "relay_names": ["Relay One", "Relay Two"],
                "via_text": "Relay One → Relay Two",
            },
            "trace": None,
            "reply": {"reply_route_type": "DIRECT", "reply_path_len": 0},
        }
        info2 = mesh_mc._mc_ping_route_back_info(result2, contact, {})
        self.assertEqual(info2["relay_names"], ["Relay One", "Relay Two"])
        self.assertEqual(info2["via"], "Relay One → Relay Two")

    def test_v3_ping_result_carries_out_path_hash_mode(self):
        contact = _contact(out_path_len=2, out_path="aabbccdd",
                           out_path_hash_mode=1, out_path_hash_size=None)
        contacts = {KEY: dict(contact)}

        async def fake_login(*a, **k):
            return {"login": {"ok": True, "is_admin": False, "packets_sent": 1}}

        async def fake_refresh(*a, **k):
            return contact, contacts

        async def skipped_query(*a, **k):
            return {"state": "skipped", "sent": False}

        async def fake_anon(*a, **k):
            return {"reachable": False, "rate_limited": False, "owner": None,
                    "reply": {}, "rtt_ms": None, "sent": False, "error": "skip"}

        async def fake_anon_regions(*a, **k):
            return {"ok": False, "state": "skipped", "sent": False, "names": []}

        mc = SimpleNamespace(commands=SimpleNamespace(), subscribe=lambda *a, **k: _Sub())
        with mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
                mock.patch.object(mesh_mc, "_mc_ping_refresh_contact", new=fake_refresh), \
                mock.patch.object(mesh_mc, "_mc_ping_status_query", new=skipped_query), \
                mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=skipped_query), \
                mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=skipped_query), \
                mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=skipped_query), \
                mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=fake_anon), \
                mock.patch.object(mesh_mc, "_mc_anon_clock_query", new=fake_anon), \
                mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=fake_anon_regions):
            out = asyncio.run(mesh_mc._ping_mc_node_impl_async(
                RADIO, KEY[:12], None, mc, KEY, contact, contacts,
                {"path_hash_mode": 1}))
        self.assertEqual(out["route_after_login"]["out_path_hash_mode"], 1)
        self.assertEqual(out["request"]["out_path_hash_mode"], 1)

    # -- V4: scoped redaction -------------------------------------------------
    def test_v4_short_password_does_not_corrupt_structural_fields_or_labels(self):
        result = {
            "full_key": KEY,
            "pubkey_pre": KEY[:12],
            "login": {
                "label": "saved login · guest · password: saved",
                "error": "dynamic boom aa",
            },
            "request": {"out_path": "aa" * 4, "out_path_len": 4},
            "route_back": {"relay_names": ["aa", "guest"], "via": "aa → guest"},
            "summary": "battery 3.90 V",
        }
        out = mesh_mc._mc_redact_secret_obj(result, "aa")
        self.assertEqual(out["full_key"], KEY)
        self.assertEqual(out["pubkey_pre"], KEY[:12])
        self.assertEqual(out["login"]["label"], "saved login · guest · password: saved")
        self.assertEqual(out["request"]["out_path"], "aa" * 4)
        self.assertEqual(out["route_back"]["relay_names"], ["aa", "guest"])
        self.assertEqual(out["summary"], "battery 3.90 V")
        self.assertNotIn("aa", out["login"]["error"])
        out_guest = mesh_mc._mc_redact_secret_obj(result, "guest")
        self.assertEqual(out_guest["login"]["label"],
                         "saved login · guest · password: saved")
        self.assertEqual(out_guest["route_back"]["relay_names"], ["aa", "guest"])

    def test_v4_long_password_in_exception_is_redacted_from_result_and_logs(self):
        self._seed(_contact())

        async def fake_login(config_id, prefix, password=None, **kw):
            raise RuntimeError(f"device rejected send_login for {SECRET}")

        async def fake_query(*a, **k):
            return {"state": "skipped", "sent": False}

        async def fake_anon(*a, **k):
            return {"reachable": False, "rate_limited": False, "owner": None,
                    "reply": {}, "rtt_ms": None, "sent": False, "error": "skip"}

        async def fake_regions(*a, **k):
            return {"ok": False, "state": "skipped", "sent": False, "names": []}

        mc = SimpleNamespace(commands=SimpleNamespace(), subscribe=lambda *a, **k: _Sub())
        with mc_connections_lock:
            mc_connections[RADIO]["mc"] = mc
        with mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
                mock.patch.object(mesh_mc, "_mc_ping_refresh_contact", new=lambda *a, **k: (_ for _ in ()).throw(AssertionError())), \
                mock.patch.object(mesh_mc, "_mc_ping_status_query", new=fake_query), \
                mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=fake_query), \
                mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=fake_query), \
                mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=fake_query), \
                mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=fake_anon), \
                mock.patch.object(mesh_mc, "_mc_anon_clock_query", new=fake_anon), \
                mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=fake_regions):
            with self.assertLogs(mesh_mc.log, level="DEBUG") as logs:
                out = asyncio.run(mesh_mc._ping_mc_node_async(
                    RADIO, KEY[:12], password=SECRET, password_source="typed"))
        joined = "\n".join(logs.output)
        blob = json.dumps(out, default=str)
        self.assertNotIn(SECRET, joined)
        self.assertNotIn(SECRET, blob)
        self.assertIn("[redacted]", out["login"].get("error", ""))

    # -- V5: bounded + cached pre-send lookup --------------------------------
    def test_v5_pre_send_lookup_is_bounded_and_not_repeated(self):
        self._seed(_contact(), live=False)
        getter_calls = []
        op_calls = []

        class Commands:
            async def get_contact_by_key(self, pubkey):
                getter_calls.append(bytes(pubkey))
                await asyncio.sleep(5)
                return _ev("ERROR", {"error_code": 2})

            async def get_contacts(self):
                await asyncio.sleep(5)
                return _ev("CONTACTS", {})

        mc = SimpleNamespace(commands=Commands())

        async def op(ct):
            op_calls.append(1)
            return _ev("OK", {})

        async def run():
            cache = {}
            t0 = time.monotonic()
            out1 = await mesh_mc._mc_run_with_radio_contact_async(
                RADIO, mc, KEY, _contact(), op, lookup_cache=cache)
            elapsed = time.monotonic() - t0
            out2 = await mesh_mc._mc_run_with_radio_contact_async(
                RADIO, mc, KEY, _contact(), op, lookup_cache=cache)
            return out1, out2, elapsed

        with mock.patch.object(mesh_mc, "_MC_RADIO_LOOKUP_TIMEOUT_S", 0.05):
            out1, out2, elapsed = asyncio.run(run())
        self.assertTrue(out1.get("ok"))
        self.assertTrue(out2.get("ok"))
        self.assertLess(elapsed, 0.4,
                        "the pre-send lookup blocked past its timeout")
        self.assertEqual(op_calls, [1, 1],
                         "a timed-out lookup must not block the send")
        self.assertEqual(len(getter_calls), 1,
                         "a timed-out lookup must not be repeated for every section")

    def test_v5_remaining_ping_deadline_bounds_lookup(self):
        self._seed(_contact(), live=False)

        class Commands:
            async def get_contact_by_key(self, pubkey):
                await asyncio.sleep(5)
                return _ev("ERROR", {"error_code": 2})

        mc = SimpleNamespace(commands=Commands())

        async def op(ct):
            return _ev("OK", {})

        async def run():
            t0 = time.monotonic()
            out = await mesh_mc._mc_run_with_radio_contact_async(
                RADIO, mc, KEY, _contact(), op,
                deadline_mono=time.monotonic() + 0.08)
            return out, time.monotonic() - t0

        with mock.patch.object(mesh_mc, "_MC_RADIO_LOOKUP_TIMEOUT_S", 3.0):
            out, elapsed = asyncio.run(run())
        self.assertTrue(out.get("ok"))
        self.assertLess(elapsed, 0.4)

    # -- V6: RPTR Manage redaction + raw debug log filter --------------------
    def test_v6_remote_read_route_redacts_password_in_body_and_logs(self):
        for exc, want_status in (
            (RuntimeError(f"boom {SECRET}"), 503),
            (Exception(f"unexpected {SECRET}"), 500),
        ):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(mc_routes, "remote_repeater_read",
                                       side_effect=exc):
                    if want_status == 500:
                        with self.assertLogs("routes.mc", level="DEBUG") as logs:
                            res = self.client.post(
                                f"/api/mc/{RADIO}/remote/{KEY[:12]}/read",
                                json={"login": True, "password": SECRET},
                            )
                        self.assertNotIn(SECRET, "\n".join(logs.output))
                    else:
                        res = self.client.post(
                            f"/api/mc/{RADIO}/remote/{KEY[:12]}/read",
                            json={"login": True, "password": SECRET},
                        )
                body = res.get_data(as_text=True)
                self.assertEqual(res.status_code, want_status)
                self.assertNotIn(SECRET, body)
                self.assertIn("[redacted]", body)

    def test_v6_raw_debug_log_filter_masks_only_login_password_bytes(self):
        frame = bytes([mesh_mc._MC_CMD_SEND_LOGIN]) + bytes.fromhex(KEY) + SECRET.encode("utf-8")
        login_msg = "Sending raw data: " + frame.hex()
        rec = logging.LogRecord("meshcore", logging.DEBUG, __file__, 1,
                                login_msg, (), None)
        self.assertTrue(mesh_mc._McRawLogPasswordFilter().filter(rec))
        masked = rec.getMessage()
        self.assertNotIn(SECRET, masked)
        self.assertNotIn(SECRET.encode("utf-8").hex(), masked)
        self.assertTrue(masked.startswith("Sending raw data: 1a" + KEY))
        self.assertIn("<login-password-redacted>", masked)

        other_frame = bytes([0x03, 0x00, 0x01, 0x02]) + SECRET.encode("utf-8")
        other_msg = "Sending raw data: " + other_frame.hex()
        rec2 = logging.LogRecord("meshcore", logging.DEBUG, __file__, 1,
                                 other_msg, (), None)
        mesh_mc._McRawLogPasswordFilter().filter(rec2)
        self.assertEqual(rec2.getMessage(), other_msg,
                         "non-login frames must be left exactly as they were")

        empty_pwd_frame = bytes([mesh_mc._MC_CMD_SEND_LOGIN]) + bytes.fromhex(KEY)
        empty_msg = "Sending raw data: " + empty_pwd_frame.hex()
        rec3 = logging.LogRecord("meshcore", logging.DEBUG, __file__, 1,
                                 empty_msg, (), None)
        mesh_mc._McRawLogPasswordFilter().filter(rec3)
        self.assertEqual(rec3.getMessage(), empty_msg)

    # -- V7: route-back wording comes from facts -----------------------------
    def test_v7_route_back_wording_never_contradicts_hops(self):
        contacts = {OTHER_KEY: _contact(public_key=OTHER_KEY, adv_name="Relay One")}

        known = _contact(out_path_len=1, out_path="bb",
                         out_path_hash_mode=0, out_path_hash_size=1)
        result_known = {
            "full_key": KEY,
            "request": {"out_path": "", "out_path_len": -1},
            "route_after_login": {
                "out_path": "bb", "out_path_len": 1, "out_path_hash_mode": 0,
                "out_path_hash_size": 1, "direct": True, "hops": 1, "relays": [],
            },
            "trace": None,
            "reply": {"reply_route_type": "DIRECT", "reply_path_len": 0},
        }
        info_known = mesh_mc._mc_ping_route_back_info(result_known, known, contacts)
        self.assertEqual(info_known["route_back_text"],
                         "stored route (hops not visible in a direct reply) via Relay One")
        self.assertEqual(info_known["hops_text"], "1 hop via Relay One")

        zero = _contact(out_path_len=0, out_path="",
                        out_path_hash_mode=0, out_path_hash_size=1)
        result_zero = {
            "full_key": KEY,
            "request": {"out_path": "", "out_path_len": 0},
            "route_after_login": {
                "out_path": "", "out_path_len": 0, "out_path_hash_mode": 0,
                "out_path_hash_size": 1, "direct": True, "hops": 0, "relays": [],
            },
            "trace": None,
            "reply": {"reply_route_type": "DIRECT", "reply_path_len": 0},
        }
        info_zero = mesh_mc._mc_ping_route_back_info(result_zero, zero, contacts)
        self.assertEqual(info_zero["route_back_text"], "0 hops (direct reply)")
        self.assertEqual(info_zero["hops_text"], "0 hops")
        self.assertEqual(info_zero["route_type_text"], "direct route (0 hops)")

        unknown = _contact(out_path_len=-1, out_path="",
                           out_path_hash_mode=-1, out_path_hash_size=1)
        result_unknown = {
            "full_key": KEY,
            "request": {"out_path": "", "out_path_len": -1},
            "route_after_login": {
                "out_path": "", "out_path_len": -1, "out_path_hash_mode": -1,
                "out_path_hash_size": None, "direct": False, "hops": None,
                "relays": [],
            },
            "trace": None,
            "reply": {"reply_route_type": "DIRECT", "reply_path_len": 0},
        }
        info_unknown = mesh_mc._mc_ping_route_back_info(
            result_unknown, unknown, contacts)
        self.assertEqual(info_unknown["route_back_text"],
                         "direct reply (hops not visible; no stored route)")
        self.assertEqual(info_unknown["hops_text"], "unknown")
        self.assertIsNone(info_unknown["hops"])
        self.assertIn("no stored route", info_unknown["route_back_text"])
        self.assertNotIn("stored route (hops not visible", info_unknown["route_back_text"])

    # -- V8: login wait uses suggested_timeout and deadlines -----------------
    def test_v8_login_wait_uses_suggested_timeout_and_deadline_cap(self):
        self._seed(_contact())

        class Disp:
            async def wait_for_event(self, etype, attribute_filters=None, timeout=None):
                if timeout:
                    await asyncio.sleep(timeout)
                return None

        class Commands:
            def __init__(self, suggested):
                self.dispatcher = Disp()
                self.suggested = suggested

            async def send_login(self, dst, password):
                return _ev("MSG_SENT", {"type": 1,
                                        "suggested_timeout": self.suggested})

        class MC:
            def __init__(self, suggested):
                self.commands = Commands(suggested)

            def subscribe(self, *a, **k):
                return _Sub()

        t0 = time.monotonic()
        out = asyncio.run(mesh_mc._remote_login_async(
            MC(400), KEY, "", timeout=0.05, config_id=RADIO, contact=_contact()))
        elapsed = time.monotonic() - t0
        self.assertFalse(out["ok"])
        self.assertGreaterEqual(elapsed, 0.3,
                                "suggested_timeout 400 / 800 = 0.5 s was not used")

        t0 = time.monotonic()
        out = asyncio.run(mesh_mc._remote_login_async(
            MC(8000), KEY, "", timeout=0.05, config_id=RADIO, contact=_contact(),
            ping_deadline=time.monotonic() + 0.12))
        elapsed = time.monotonic() - t0
        self.assertFalse(out["ok"])
        self.assertLess(elapsed, 0.6,
                        "login wait was not capped by the Ping deadline")
        self.assertGreaterEqual(elapsed, 0.08)

    # -- V9: spent Ping budget skips sections without transmitting -----------
    def test_v9_spent_budget_marks_sections_skipped_without_sending(self):
        contact = _contact(out_path_len=0, out_path="",
                           out_path_hash_mode=0, out_path_hash_size=1)
        self._seed(contact)
        seen = []

        async def fake_login(*a, **k):
            await asyncio.sleep(0.16)
            return {"login": {"ok": True, "is_admin": False, "packets_sent": 1}}

        async def fake_refresh(*a, **k):
            return contact, {KEY: contact}

        def recorder(name):
            async def _f(*a, **k):
                seen.append(name)
                return {"state": "no_answer", "sent": True,
                        "reachable": False, "ok": False, "names": [],
                        "owner": None, "reply": {}, "rtt_ms": None}
            return _f

        mc = SimpleNamespace(commands=SimpleNamespace(),
                             subscribe=lambda *a, **k: _Sub())
        with mock.patch.object(mesh_mc, "_MC_PING_BUDGET_S", 0.2), \
                mock.patch.object(mesh_mc, "_MC_PING_BUDGET_SAFETY_S", 0.05), \
                mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login), \
                mock.patch.object(mesh_mc, "_mc_ping_refresh_contact", new=fake_refresh), \
                mock.patch.object(mesh_mc, "_mc_ping_status_query", new=recorder("status")), \
                mock.patch.object(mesh_mc, "_mc_ping_telemetry_query", new=recorder("telemetry")), \
                mock.patch.object(mesh_mc, "_mc_ping_neighbours_query", new=recorder("neighbours")), \
                mock.patch.object(mesh_mc, "_mc_ping_trace_query", new=recorder("trace")), \
                mock.patch.object(mesh_mc, "_mc_anon_owner_query", new=recorder("anon_owner")), \
                mock.patch.object(mesh_mc, "_mc_anon_clock_query", new=recorder("anon_clock")), \
                mock.patch.object(mesh_mc, "_mc_anon_regions_query", new=recorder("anon_regions")):
            out = asyncio.run(mesh_mc._ping_mc_node_impl_async(
                RADIO, KEY[:12], None, mc, KEY, contact, {KEY: contact},
                {"path_hash_mode": 0}))
        self.assertEqual(seen, [], "a spent budget must not transmit a section")
        self.assertEqual(out["status_state"], "not_sent")
        self.assertEqual(out["status_message"], mesh_mc._MC_PING_TIME_UP)
        self.assertEqual(out["telemetry_state"], "not_sent")
        self.assertEqual(out["telemetry_error"], mesh_mc._MC_PING_TIME_UP)
        self.assertEqual(out["neighbours_state"], "not_sent")
        self.assertEqual(out["neighbours_error"], mesh_mc._MC_PING_TIME_UP)
        self.assertEqual(out["trace"]["state"], "skipped")
        self.assertEqual(out["trace"]["note"], mesh_mc._MC_PING_TIME_UP)
        for section in ("owner", "clock", "regions"):
            self.assertEqual(out["anonymous"][section]["state"], "skipped")
            self.assertEqual(out["anonymous"][section]["note"], mesh_mc._MC_PING_TIME_UP)
        self.assertEqual(out["tx_breakdown"]["login"], 1)

    def test_v9_budget_already_spent_skips_login_too(self):
        contact = _contact(out_path_len=0, out_path="")
        self._seed(contact)
        calls = []

        async def fake_login(*a, **k):
            calls.append("login")
            return {"login": {"ok": True, "packets_sent": 1}}

        mc = SimpleNamespace(commands=SimpleNamespace(),
                             subscribe=lambda *a, **k: _Sub())
        with mock.patch.object(mesh_mc, "_MC_PING_BUDGET_S", 0.0), \
                mock.patch.object(mesh_mc, "_MC_PING_BUDGET_SAFETY_S", 0.0), \
                mock.patch.object(mesh_mc, "_remote_read_async", new=fake_login):
            out = asyncio.run(mesh_mc._ping_mc_node_impl_async(
                RADIO, KEY[:12], None, mc, KEY, contact, {KEY: contact},
                {"path_hash_mode": 0}))
        self.assertEqual(calls, [], "a spent budget must not even send the login")
        self.assertEqual(out["air_packets"], 0)
        self.assertEqual(out["status_state"], "not_sent")
        self.assertIn("Ping time used up", out["note"])


if __name__ == "__main__":
    unittest.main()
