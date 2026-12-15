"""S543 round OM-Q — MC DM ticks tell the truth: sent, heard N×, ✓✓ delivered only on ACK.

Filip (2026-12-15): DMs to a far contact (SI-STA-PRO) all showed ✓, yet the
contact received nothing (his RX: -126 dBm, SNR -13.5). Cause: the DM send
route stored "delivered" as soon as the radio accepted the packet (MSG_SENT);
no ACK was ever awaited. Decision: "✓ sent · heard N× · ✓✓ delivered".

What this file pins (backend):
  * a successful DM send stores/pushes status "sent" (never "delivered"),
    with ack_timeout_s and an in-memory wait keyed by (radio, expected_ack);
  * an EventType.ACK whose code equals expected_ack -> archive + SSE
    "delivered" on the same row id; another code changes nothing;
  * after the timeout (suggested_timeout clamped to 5..60 s) -> "not_confirmed"
    (not "failed"); a late ACK still upgrades it to "delivered";
  * radio ERROR / exception -> row stored/pushed "failed";
  * restart loses the in-memory waits: the row stays "sent";
  * old "delivered" rows are not rewritten; load marks them legacy_delivered
    so the UI keeps their single ✓;
  * DM heard repeats are NOT guessed: a TEXT_MSG RX entry cannot be proven
    ours, so heard_count stays 0 and no rx_copies are attached;
  * EventType.ACK is subscribed on every MC connection.

Armed:
  * storing "delivered" on send again -> FAIL "DM marked delivered without an ACK";
  * accepting any ACK code -> FAIL (got 'delivered', want 'sent').
"""
import ast
import asyncio
import copy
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
from meshcore.events import Event, EventType

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-omq-test-")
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

import db  # noqa: E402
import mesh_mc  # noqa: E402
from config import CONFIG  # noqa: E402
from routes import mc as mc_routes  # noqa: E402
from state import mc_connections, mc_connections_lock  # noqa: E402

RADIO_ID = "omqradio"
SELF_NAME = "ERA-3"
SELF_KEY = "a1b2c3d4e5f60718" * 4
TARGET_FULL = "aabbccddeeff" + "00" * 26
TARGET_PREFIX = TARGET_FULL[:12]
ACK_CODE = "a1b2c3d4"
ACK_BYTES = bytes.fromhex(ACK_CODE)


def _msg_sent(code=ACK_CODE, timeout_ms=12000):
    return Event(
        EventType.MSG_SENT,
        {"type": 0, "expected_ack": bytes.fromhex(code), "suggested_timeout": timeout_ms},
        {"type": 0, "expected_ack": code},
    )


class _FakeDmCommands:
    def __init__(self, result=None, error=None):
        self.result = result if result is not None else _msg_sent()
        self.error = error
        self.sent = []

    async def send_msg(self, contact, text):
        self.sent.append((dict(contact), text))
        if self.error is not None:
            raise self.error
        return self.result


def _route_source(name):
    path = Path(mc_routes.__file__)
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(src, node)
    raise AssertionError(f"{name} not found in routes/mc.py")


def _mutated_mesh_mc(old, new):
    src = Path(mesh_mc.__file__).read_text(encoding="utf-8")
    if old not in src:
        raise AssertionError(f"ARM setup: source needle not found: {old!r}")
    mutated = src.replace(old, new, 1)
    ns = dict(mesh_mc.__dict__)
    exec(compile(mutated, "<mutated_mesh_mc>", "exec"), ns)
    return ns


class McDmAckStatusTests(unittest.TestCase):
    def setUp(self):
        self._old_db_dir = db.DATA_DIR
        db.DATA_DIR = str(_DATA_DIR)
        db._mc_msgs_db_registry.pop(RADIO_ID, None)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(db.mc_msgs_db_path(RADIO_ID) + suffix)
            except FileNotFoundError:
                pass
        with mesh_mc._mc_dm_ack_lock:
            mesh_mc._mc_dm_ack_waits.pop(RADIO_ID, None)
        with mc_connections_lock:
            mc_connections.clear()
        self._old_config = copy.deepcopy(CONFIG)
        CONFIG["mc_nodes"] = [{"id": RADIO_ID, "name": SELF_NAME, "enabled": True}]
        CONFIG["silent_mode"] = False
        self.app = Flask(__name__)
        self.app.register_blueprint(mc_routes.bp)
        self.client = self.app.test_client()
        self.addCleanup(self._clear)

    def _clear(self):
        with mesh_mc._mc_dm_ack_lock:
            mesh_mc._mc_dm_ack_waits.pop(RADIO_ID, None)
        with mc_connections_lock:
            mc_connections.clear()
        db.DATA_DIR = self._old_db_dir
        CONFIG.clear()
        CONFIG.update(self._old_config)

    def _connected(self, result=None, error=None):
        self.commands = _FakeDmCommands(result=result, error=error)
        fake_mc = SimpleNamespace(commands=self.commands)
        contact = {
            "public_key": TARGET_FULL,
            "out_path": "aabb",
            "out_path_len": 2,
            "adv_name": "SI-STA-PRO",
        }
        with mc_connections_lock:
            mc_connections[RADIO_ID] = {
                "mc": fake_mc,
                "status": "connected",
                "node_id": SELF_KEY[:12],
                "node_info": {"name": SELF_NAME, "public_key": SELF_KEY},
                "config": {"id": RADIO_ID, "name": SELF_NAME},
                "contacts": {TARGET_FULL: dict(contact)},
                "live_contacts": {TARGET_FULL: dict(contact)},
            }
        return fake_mc

    def _post_dm(self, text="hello far contact", client_msg_id=None):
        pushes = []
        body = {"target": TARGET_PREFIX, "text": text}
        if client_msg_id:
            body["client_msg_id"] = client_msg_id
        with mock.patch.object(mesh_mc, "run_mc",
                               side_effect=lambda coro, timeout=10: asyncio.run(coro)), \
             mock.patch.object(mc_routes, "push_to_sse", side_effect=pushes.append), \
             mock.patch.object(mesh_mc, "push_to_sse", side_effect=pushes.append):
            res = self.client.post(f"/api/mc/{RADIO_ID}/send_dm", json=body)
        return res, pushes

    def _send_ok(self, text="hello far contact", client_msg_id="mc-q-sent"):
        res, pushes = self._post_dm(text, client_msg_id=client_msg_id)
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        msg = res.get_json()["message"]
        self.assertEqual(msg["status"], "sent")
        self.assertNotEqual(msg["status"], "delivered")
        return msg, pushes

    def _ack(self, code):
        pushes = []
        with mock.patch.object(mesh_mc, "push_to_sse", side_effect=pushes.append):
            updated = mesh_mc._mc_handle_ack(RADIO_ID, code)
        return updated, pushes

    # -- 1. send -> sent (not delivered) + wait remembered -------------------
    def test_send_dm_msg_sent_stores_and_pushes_sent_not_delivered(self):
        self._connected()
        msg, pushes = self._send_ok("hello far contact", "mc-q-sent-1")
        self.assertEqual(msg["id"], "mc-q-sent-1")
        self.assertEqual(msg["ack_timeout_s"], 12.0)

        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["id"], "mc-q-sent-1")
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["ack_timeout_s"], 12.0)
        self.assertEqual(row["heard_count"], 0)
        self.assertEqual(row["rx_copies"], [])
        self.assertFalse(row["legacy_delivered"])
        self.assertTrue(pushes, "send must push the live row")
        self.assertEqual(pushes[-1]["id"], "mc-q-sent-1")
        self.assertEqual(pushes[-1]["status"], "sent")

        waits = mesh_mc._mc_dm_ack_waits.get(RADIO_ID) or []
        self.assertEqual(len(waits), 1)
        self.assertEqual(waits[0]["expected_ack"], ACK_CODE)
        self.assertEqual(waits[0]["timeout_s"], 12.0)
        self.assertEqual(waits[0]["msg"]["id"], "mc-q-sent-1")
        self.assertEqual(waits[0]["status"], "sent")

    def test_timeout_bounds_clamp_suggested_timeout(self):
        self.assertEqual(mesh_mc._mc_dm_ack_timeout_seconds(12000), 12.0)
        self.assertEqual(mesh_mc._mc_dm_ack_timeout_seconds(500), 5.0)
        self.assertEqual(mesh_mc._mc_dm_ack_timeout_seconds(120000), 60.0)
        self.assertEqual(mesh_mc._mc_dm_ack_timeout_seconds(None), 15.0)
        self.assertEqual(mesh_mc._mc_dm_ack_timeout_seconds("nonsense"), 15.0)

    # -- 2. ACK matching -----------------------------------------------------
    def test_matching_ack_sets_delivered_archive_and_push(self):
        self._connected()
        self._send_ok("hello", "mc-q-ack-1")
        updated, pushes = self._ack(ACK_CODE)
        self.assertIsNotNone(updated)
        self.assertEqual(updated["status"], "delivered")

        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(rows[0]["status"], "delivered")
        self.assertFalse(rows[0]["legacy_delivered"],
                         "ACK-confirmed row must never read as a legacy delivered row")
        self.assertTrue(pushes)
        self.assertEqual(pushes[-1]["id"], "mc-q-ack-1")
        self.assertEqual(pushes[-1]["status"], "delivered")
        self.assertFalse(mesh_mc._mc_dm_ack_waits.get(RADIO_ID),
                         "a delivered wait is removed")

    def test_ack_with_another_code_changes_nothing(self):
        self._connected()
        self._send_ok("hello", "mc-q-ack-2")
        updated, pushes = self._ack("ffffffff")
        self.assertIsNone(updated)
        self.assertEqual(pushes, [])
        row = db.load_mc_messages(RADIO_ID)[0]
        self.assertEqual(row["status"], "sent")
        self.assertEqual(len(mesh_mc._mc_dm_ack_waits.get(RADIO_ID) or []), 1)

    # -- 3. timeout -> not_confirmed; late ACK -> delivered ------------------
    def test_timeout_sets_not_confirmed_not_failed(self):
        self._connected()
        self._send_ok("hello", "mc-q-timeout-1")
        wait = mesh_mc._mc_dm_ack_waits[RADIO_ID][0]
        sent_at = wait["sent_at"]

        # Just before the timeout: still "sent", no push.
        pushes = []
        with mock.patch.object(mesh_mc, "push_to_sse", side_effect=pushes.append):
            early = mesh_mc._mc_check_dm_ack_timeouts(RADIO_ID, now=sent_at + 11.9)
        self.assertEqual(early, [])
        self.assertEqual(pushes, [])
        self.assertEqual(db.load_mc_messages(RADIO_ID)[0]["status"], "sent")

        # At/after the timeout: not_confirmed (neutral, never "failed").
        with mock.patch.object(mesh_mc, "push_to_sse", side_effect=pushes.append):
            updated = mesh_mc._mc_check_dm_ack_timeouts(RADIO_ID, now=sent_at + 12.1)
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0]["status"], "not_confirmed")
        row = db.load_mc_messages(RADIO_ID)[0]
        self.assertEqual(row["status"], "not_confirmed")
        self.assertNotEqual(row["status"], "failed")
        self.assertEqual(pushes[-1]["id"], "mc-q-timeout-1")
        self.assertEqual(pushes[-1]["status"], "not_confirmed")
        waits = mesh_mc._mc_dm_ack_waits.get(RADIO_ID) or []
        self.assertEqual(len(waits), 1)
        self.assertEqual(waits[0]["status"], "not_confirmed")

    def test_late_ack_after_timeout_still_upgrades_to_delivered(self):
        self._connected()
        self._send_ok("hello", "mc-q-late-1")
        sent_at = mesh_mc._mc_dm_ack_waits[RADIO_ID][0]["sent_at"]
        with mock.patch.object(mesh_mc, "push_to_sse"):
            mesh_mc._mc_check_dm_ack_timeouts(RADIO_ID, now=sent_at + 12.1)
        self.assertEqual(db.load_mc_messages(RADIO_ID)[0]["status"], "not_confirmed")

        updated, pushes = self._ack(ACK_CODE)
        self.assertIsNotNone(updated)
        self.assertEqual(updated["status"], "delivered")
        self.assertEqual(db.load_mc_messages(RADIO_ID)[0]["status"], "delivered")
        self.assertEqual(pushes[-1]["status"], "delivered")
        self.assertFalse(mesh_mc._mc_dm_ack_waits.get(RADIO_ID))

    def test_ack_after_late_window_is_ignored(self):
        self._connected()
        self._send_ok("hello", "mc-q-late-2")
        sent_at = mesh_mc._mc_dm_ack_waits[RADIO_ID][0]["sent_at"]
        late = sent_at + 12.0 + mesh_mc.MC_DM_LATE_ACK_WINDOW_S + 1.0
        with mock.patch.object(mesh_mc, "push_to_sse"):
            mesh_mc._mc_check_dm_ack_timeouts(RADIO_ID, now=late)
        self.assertFalse(mesh_mc._mc_dm_ack_waits.get(RADIO_ID),
                         "expired wait is pruned")
        updated, pushes = self._ack(ACK_CODE)
        self.assertIsNone(updated)
        self.assertEqual(pushes, [])
        self.assertEqual(db.load_mc_messages(RADIO_ID)[0]["status"], "not_confirmed")

    # -- 4. radio ERROR / exception -> failed --------------------------------
    def test_error_stores_failed_row(self):
        self._connected(result=Event(EventType.ERROR, {"error_code": 4}))
        res, pushes = self._post_dm("refused", client_msg_id="mc-q-fail-1")
        self.assertEqual(res.status_code, 502)
        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "mc-q-fail-1")
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(pushes[-1]["id"], "mc-q-fail-1")
        self.assertEqual(pushes[-1]["status"], "failed")
        self.assertFalse(mesh_mc._mc_dm_ack_waits.get(RADIO_ID))

    def test_exception_stores_failed_row(self):
        self._connected(error=RuntimeError("radio gone"))
        res, pushes = self._post_dm("boom", client_msg_id="mc-q-fail-2")
        self.assertEqual(res.status_code, 503)
        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(rows[0]["id"], "mc-q-fail-2")
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(pushes[-1]["status"], "failed")

    # -- 5. restart / old rows / DM heard repeats ----------------------------
    def test_restart_forgets_wait_and_row_stays_sent(self):
        self._connected()
        self._send_ok("hello", "mc-q-restart-1")
        with mesh_mc._mc_dm_ack_lock:
            mesh_mc._mc_dm_ack_waits.pop(RADIO_ID, None)
        updated, pushes = self._ack(ACK_CODE)
        self.assertIsNone(updated, "no wait after restart: an ACK cannot be matched")
        self.assertEqual(pushes, [])
        self.assertEqual(db.load_mc_messages(RADIO_ID)[0]["status"], "sent")

    def test_old_delivered_row_is_not_rewritten_and_reads_legacy(self):
        old = {
            "id": "mc-q-old-delivered", "type": "mc_message", "radio_id": RADIO_ID,
            "radio_name": SELF_NAME, "network": "mc", "subtype": "dm",
            "channel": 0, "from_id": "me", "to_id": TARGET_PREFIX,
            "text": "old row", "ts": 1700000000, "sent": True, "status": "delivered",
        }
        db.save_mc_message(old)
        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "delivered")
        self.assertIsNone(rows[0]["ack_timeout_s"])
        self.assertTrue(rows[0]["legacy_delivered"])
        with db.get_mc_msgs_db(RADIO_ID) as conn:
            stored = conn.execute(
                "SELECT status FROM messages WHERE id=?", ("mc-q-old-delivered",)
            ).fetchone()[0]
        self.assertEqual(stored, "delivered", "old rows are kept, never rewritten")

    def test_dm_heard_repeat_is_not_guessed(self):
        self._connected()
        self._send_ok("hello", "mc-q-heard-1")
        rx = {
            "payload_typename": "TEXT_MSG",
            "route_typename": "FLOOD",
            "path": "aa",
            "path_len": 1,
            "path_hash_size": 1,
            "pkt_payload": b"\xaa\xbb\x01\x02\x03\x04",
            "pkt_hash": 123,
            "recv_time": int(time.time()),
        }
        with mock.patch.object(mesh_mc, "push_to_sse") as push:
            got = mesh_mc._mc_handle_heard_repeat(RADIO_ID, rx)
        self.assertIsNone(got, "a DM repeat must not be guessed")
        self.assertFalse(push.called)
        row = db.load_mc_messages(RADIO_ID)[0]
        self.assertEqual(row["heard_count"], 0)
        self.assertEqual(row["rx_copies"], [])

    # -- 6. ACK subscription wiring ------------------------------------------
    def test_ack_event_subscription_wired(self):
        handlers = {}

        class FakeSubMc:
            def subscribe(self, event_type, fn):
                handlers[event_type] = fn

        mesh_mc._subscribe_mc_events(FakeSubMc(), RADIO_ID, "TEST")
        self.assertIn(EventType.ACK, handlers)
        seen = []
        with mock.patch.object(mesh_mc, "_mc_handle_ack",
                               side_effect=lambda cid, code, **kw: seen.append((cid, code))):
            handlers[EventType.ACK](
                Event(EventType.ACK, {"code": ACK_CODE, "trip_time": 1200}, {"code": ACK_CODE})
            )
        self.assertEqual(seen, [(RADIO_ID, ACK_CODE)])

    # -- ARMED ---------------------------------------------------------------
    def _send_status_errors(self, client):
        self._arm_seq = getattr(self, "_arm_seq", 0) + 1
        cid = f"mc-q-armed-status-{self._arm_seq}"
        res = client.post(
            f"/api/mc/{RADIO_ID}/send_dm",
            json={"target": TARGET_PREFIX, "text": "arm status", "client_msg_id": cid},
        )
        if res.status_code != 200:
            return [f"send_dm success: got HTTP {res.status_code}, want 200"]
        rows = db.load_mc_messages(RADIO_ID)
        row = next((r for r in rows if r.get("id") == cid), None)
        if not row:
            return ["DM marked delivered without an ACK"]
        if row["status"] == "delivered":
            return ["DM marked delivered without an ACK"]
        if row["status"] != "sent":
            return [f"send_dm success: got status {row['status']!r}, want 'sent'"]
        return []

    def test_arm_storing_delivered_on_send_fails(self):
        self._connected()
        with mock.patch.object(mesh_mc, "run_mc",
                               side_effect=lambda coro, timeout=10: asyncio.run(coro)), \
             mock.patch.object(mc_routes, "push_to_sse", side_effect=lambda *a, **k: None):
            good = self._send_status_errors(self.client)
        self.assertEqual(good, [])

        fn_src = _route_source("api_mc_send_dm")
        needle = 'msg = _store_and_push("sent", ack_timeout_s=ack_timeout_s)'
        self.assertIn(needle, fn_src, "ARM setup: success store line not found")
        bad_src = fn_src.replace(
            needle, 'msg = _store_and_push("delivered", ack_timeout_s=ack_timeout_s)', 1
        )
        ns = dict(mc_routes.__dict__)
        exec(compile(bad_src, "<mutated_api_mc_send_dm>", "exec"), ns)
        app = Flask(__name__)
        app.add_url_rule(f"/api/mc/<radio_id>/send_dm",
                         view_func=ns["api_mc_send_dm"], methods=["POST"])
        with mock.patch.object(mesh_mc, "run_mc",
                               side_effect=lambda coro, timeout=10: asyncio.run(coro)), \
             mock.patch.object(mc_routes, "push_to_sse", side_effect=lambda *a, **k: None):
            try:
                bad = self._send_status_errors(app.test_client())
            except Exception as e:
                bad = [f"DM marked delivered without an ACK (raised {e!r})"]
        self.assertEqual(
            bad, ["DM marked delivered without an ACK"],
            f"ARM: storing delivered on send must FAIL \"DM marked delivered without an ACK\", got {bad!r}",
        )

    def _wrong_ack_errors(self, register, handle):
        self._arm_seq = getattr(self, "_arm_seq", 0) + 1
        cid = f"mc-q-armed-ack-{self._arm_seq}"
        msg = {
            "id": cid, "type": "mc_message", "radio_id": RADIO_ID,
            "radio_name": SELF_NAME, "network": "mc", "subtype": "dm",
            "channel": 0, "from_id": "me", "to_id": TARGET_PREFIX,
            "text": "arm ack", "ts": int(time.time()), "sent": True,
            "status": "sent", "ack_timeout_s": 12.0,
        }
        db.save_mc_message(dict(msg))
        register(RADIO_ID, dict(msg), ACK_CODE, timeout_s=12.0)
        handle(RADIO_ID, "ffffffff")
        row = next(r for r in db.load_mc_messages(RADIO_ID) if r["id"] == cid)
        if row["status"] == "delivered":
            return ["wrong ACK code accepted: got status 'delivered', want 'sent'"]
        if row["status"] != "sent":
            return [f"wrong ACK code: got status {row['status']!r}, want 'sent'"]
        return []

    def test_arm_accepting_any_ack_code_fails(self):
        self._connected()
        with mock.patch.object(mesh_mc, "push_to_sse", side_effect=lambda *a, **k: None):
            good = self._wrong_ack_errors(
                mesh_mc._mc_register_dm_ack_wait, mesh_mc._mc_handle_ack
            )
        self.assertEqual(good, [])

        needle = '            if rec.get("expected_ack") != ack:'
        ns = _mutated_mesh_mc(needle, "            if False:")
        ns["_ensure_mc_dm_ack_reaper"] = lambda: None
        ns["push_to_sse"] = lambda *a, **k: None
        bad = self._wrong_ack_errors(
            ns["_mc_register_dm_ack_wait"], ns["_mc_handle_ack"]
        )
        self.assertEqual(
            bad, ["wrong ACK code accepted: got status 'delivered', want 'sent'"],
            f"ARM: accepting any ACK code must FAIL with got/want, got {bad!r}",
        )


if __name__ == "__main__":
    unittest.main()
