"""S543 round OM-K — MC channel sends show "sent" and heard repeats.

Filip (2026-12-15): "Why is there no checkmarks under my MSGs, but they did
get out, I received them on L2.." MeshCore channel messages have no receipt by
design. Decision: "✓ sent + heard repeats".

What this file pins (backend):
  * send_chan success -> the archive row AND the SSE push carry status "sent"
    under the same row id (client_msg_id), with the exact on-air timestamp
    pinned into the library command;
  * a radio refusal / failed send -> the same row id is stored and pushed as
    "failed" (never left "queued"/pending);
  * a heard repeat is only counted when RX_LOG_DATA is a GRP_TXT on the
    channel hash whose MAC verifies with the channel secret and whose
    decrypted payload is EXACTLY our timestamp + "our node name: text";
  * distinct repeater paths count once each (the same repeater twice is still
    one), a different message / other sender / bad MAC is never counted, and
    nothing after the 60 s window is counted;
  * the count + copies (same shape as received rows) are written to the same
    row id and pushed; the RX handler calls the matcher.
  * old rows with "queued" are not rewritten.

Armed:
  * counting any GRP_TXT on the channel -> FAIL "foreign packet counted";
  * leaving the send status "queued" -> FAIL got 'queued', want 'sent'.
"""
import ast
import asyncio
import copy
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from Crypto.Cipher import AES
from flask import Flask
from meshcore.events import Event, EventType

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-omk-test-")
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

RADIO_ID = "omkradio"
SELF_NAME = "ERA-3"
SELF_KEY = "a1b2c3d4e5f60718" * 4
CHANNEL = 1
SECRET = bytes.fromhex("00112233445566778899aabbccddeeff")
CHAN_HASH = hashlib.sha256(SECRET).hexdigest()[:2]


class _FakeCommands:
    def __init__(self, result=None, error=None):
        self.result = result if result is not None else Event(EventType.OK, {})
        self.error = error
        self.sent = []

    async def send_chan_msg(self, chan_idx, text, timestamp=None):
        self.sent.append((chan_idx, text, timestamp))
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


def _make_grp_txt_rx(ts, text, sender=SELF_NAME, path="aa", path_len=1,
                     path_hash_size=1, rssi=-80, snr=5.0, stored_at=None,
                     secret=SECRET, payload_typename="GRP_TXT",
                     chan_hash=None, mac_ok=True, bad_ts=False):
    """One RX_LOG_DATA GRP_TXT payload as the library parser emits it."""
    wire = f"{sender}: {text}".encode("utf-8")
    plain = (ts + (1 if bad_ts else 0)).to_bytes(4, "little") + b"\x00" + wire
    plain += b"\x00" * ((-len(plain)) % 16)
    ciphertext = AES.new(secret, AES.MODE_ECB).encrypt(plain)
    mac = hmac.new(secret, ciphertext, hashlib.sha256).digest()[:2]
    if not mac_ok:
        mac = bytes([mac[0] ^ 0xFF, mac[1]])
    rx = {
        "payload_typename": payload_typename,
        "payload_type": 0x05,
        "route_typename": "FLOOD",
        "chan_hash": CHAN_HASH if chan_hash is None else chan_hash,
        "cipher_mac": mac.hex(),
        "crypted": ciphertext.hex(),
        "path": path,
        "path_len": path_len,
        "path_hash_size": path_hash_size,
        "rssi": rssi,
        "snr": snr,
        "recv_time": int(stored_at if stored_at is not None else time.time()),
    }
    if stored_at is not None:
        rx["stored_at"] = stored_at
    return rx


class McChannelSentAndRepeatsTests(unittest.TestCase):
    def setUp(self):
        self._old_db_dir = db.DATA_DIR
        db.DATA_DIR = str(_DATA_DIR)
        db._mc_msgs_db_registry.pop(RADIO_ID, None)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(db.mc_msgs_db_path(RADIO_ID) + suffix)
            except FileNotFoundError:
                pass
        mesh_mc._mc_channel_hashes.pop(RADIO_ID, None)
        mesh_mc._mc_channel_names.pop(RADIO_ID, None)
        mesh_mc._mc_channel_secrets.pop(RADIO_ID, None)
        mesh_mc._mc_sent_channel_watches.pop(RADIO_ID, None)
        mesh_mc._mc_recent_rx_logs.pop(RADIO_ID, None)
        with mc_connections_lock:
            mc_connections.clear()
        self._old_config = copy.deepcopy(CONFIG)
        CONFIG["mc_nodes"] = [{"id": RADIO_ID, "name": "ERA-3", "enabled": True}]
        CONFIG["silent_mode"] = False
        self.app = Flask(__name__)
        self.app.register_blueprint(mc_routes.bp)
        self.client = self.app.test_client()
        self.addCleanup(self._clear)

    def _clear(self):
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_channel_hashes.pop(RADIO_ID, None)
        mesh_mc._mc_channel_names.pop(RADIO_ID, None)
        mesh_mc._mc_channel_secrets.pop(RADIO_ID, None)
        mesh_mc._mc_sent_channel_watches.pop(RADIO_ID, None)
        db.DATA_DIR = self._old_db_dir
        CONFIG.clear()
        CONFIG.update(self._old_config)

    def _connected(self, commands=None):
        self.commands = commands or _FakeCommands()
        fake_mc = SimpleNamespace(commands=self.commands)
        with mc_connections_lock:
            mc_connections[RADIO_ID] = {
                "mc": fake_mc,
                "status": "connected",
                "node_id": SELF_KEY[:12],
                "node_info": {"name": SELF_NAME, "public_key": SELF_KEY},
                "config": {"id": RADIO_ID, "name": "ERA-3"},
                "contacts": {},
                "live_contacts": {},
            }
        mesh_mc._remember_mc_channel_hashes(RADIO_ID, [{
            "channel_idx": CHANNEL,
            "channel_name": "Ops",
            "channel_secret": SECRET,
        }])
        return fake_mc

    def _post_send(self, text, channel=CHANNEL, client_msg_id=None):
        pushes = []
        body = {"channel": channel, "text": text}
        if client_msg_id:
            body["client_msg_id"] = client_msg_id
        with mock.patch.object(mesh_mc, "run_mc",
                               side_effect=lambda coro, timeout=10: asyncio.run(coro)), \
             mock.patch.object(mc_routes, "push_to_sse", side_effect=pushes.append), \
             mock.patch.object(mesh_mc, "push_to_sse", side_effect=pushes.append):
            res = self.client.post(f"/api/mc/{RADIO_ID}/send_chan", json=body)
        return res, pushes

    def _send_ok(self, text, client_msg_id):
        res, pushes = self._post_send(text, client_msg_id=client_msg_id)
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        msg = res.get_json()["message"]
        self.assertEqual(msg["status"], "sent")
        return msg, pushes

    # -- 1. status "sent" on success ----------------------------------------
    def test_send_chan_success_stores_and_pushes_sent_same_id(self):
        self._connected()
        msg, pushes = self._send_ok("hello world", "mc-k-success-1")
        self.assertEqual(msg["id"], "mc-k-success-1")
        self.assertEqual(msg["status"], "sent")
        self.assertNotEqual(msg["status"], "queued", "success must not stay queued")
        # The exact timestamp handed to the library is the stored row's ts.
        chan_idx, sent_text, sent_ts = self.commands.sent[-1]
        self.assertEqual(chan_idx, CHANNEL)
        self.assertEqual(sent_text, "hello world")
        self.assertIsInstance(sent_ts, int)
        self.assertEqual(sent_ts, msg["ts"])

        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["id"], "mc-k-success-1")
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["ts"], sent_ts)
        self.assertEqual(row["heard_count"], 0)
        self.assertEqual(row["rx_copies"], [])
        self.assertTrue(pushes, "send must push the live row")
        self.assertEqual(pushes[-1]["id"], "mc-k-success-1")
        self.assertEqual(pushes[-1]["status"], "sent")

        # The row is watched for repeats with our exact on-air plaintext.
        watches = mesh_mc._mc_sent_channel_watches.get(RADIO_ID) or []
        self.assertEqual(len(watches), 1)
        self.assertEqual(watches[0]["wire_text"], f"{SELF_NAME}: hello world")
        self.assertEqual(watches[0]["ts"], sent_ts)
        self.assertEqual(watches[0]["channel_hash"], CHAN_HASH)

    def test_send_chan_server_generated_id_also_persists_sent(self):
        self._connected()
        res, pushes = self._post_send("no client id")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        msg = res.get_json()["message"]
        self.assertTrue(msg["id"].startswith("mc-"))
        self.assertEqual(msg["status"], "sent")
        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(rows[0]["id"], msg["id"])
        self.assertEqual(rows[0]["status"], "sent")
        self.assertEqual(pushes[-1]["status"], "sent")

    # -- 2. failure -> "failed" ---------------------------------------------
    def test_send_chan_device_rejection_stores_and_pushes_failed(self):
        self._connected(_FakeCommands(result=Event(EventType.ERROR, {"error_code": 4})))
        res, pushes = self._post_send("refused", client_msg_id="mc-k-fail-1")
        self.assertEqual(res.status_code, 502)
        self.assertIn("error", res.get_json())
        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "mc-k-fail-1")
        self.assertEqual(rows[0]["status"], "failed")
        self.assertTrue(pushes)
        self.assertEqual(pushes[-1]["id"], "mc-k-fail-1")
        self.assertEqual(pushes[-1]["status"], "failed")
        self.assertFalse(mesh_mc._mc_sent_channel_watches.get(RADIO_ID))

    def test_send_chan_exception_stores_and_pushes_failed(self):
        self._connected(_FakeCommands(error=RuntimeError("radio gone")))
        res, pushes = self._post_send("boom", client_msg_id="mc-k-fail-2")
        self.assertEqual(res.status_code, 503)
        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(rows[0]["id"], "mc-k-fail-2")
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(pushes[-1]["status"], "failed")

    # -- 3. heard repeats ----------------------------------------------------
    def test_repeat_count_dedupes_paths_and_ignores_foreign_and_expired(self):
        self._connected()
        msg, _ = self._send_ok("hello world", "mc-k-repeat-1")
        sent_at = mesh_mc._mc_sent_channel_watches[RADIO_ID][0]["sent_at"]
        self.assertEqual(db.load_mc_messages(RADIO_ID)[0]["status"], "sent")

        pushes = []
        with mock.patch.object(mesh_mc, "push_to_sse", side_effect=pushes.append):
            # First repeater (path aa) -> 1
            rx1 = _make_grp_txt_rx(msg["ts"], "hello world", path="aa",
                                   rssi=-80, snr=5.0, stored_at=sent_at + 1.0)
            upd = mesh_mc._mc_handle_heard_repeat(RADIO_ID, rx1, now=sent_at + 1.0)
            self.assertIsNotNone(upd, "our repeat must be counted")
            row = db.load_mc_messages(RADIO_ID)[0]
            self.assertEqual(row["heard_count"], 1)
            self.assertEqual(row["status"], "sent")
            self.assertEqual(len(row["rx_copies"]), 1)
            copy0 = row["rx_copies"][0]
            for field in ("path", "path_len", "route_type", "rx_rssi", "rx_snr",
                          "payload_type", "first_seen", "confidence"):
                self.assertIn(field, copy0, f"rx copy must have the received-row shape ({field})")
            self.assertEqual(copy0["path"], "aa")
            self.assertEqual(copy0["payload_type"], "GRP_TXT")
            self.assertEqual(pushes[-1]["id"], msg["id"])
            self.assertEqual(pushes[-1]["heard_count"], 1)

            # Second repeater (path bb) -> 2
            rx2 = _make_grp_txt_rx(msg["ts"], "hello world", path="bb",
                                   rssi=-75, snr=7.0, stored_at=sent_at + 1.5)
            upd = mesh_mc._mc_handle_heard_repeat(RADIO_ID, rx2, now=sent_at + 1.5)
            self.assertIsNotNone(upd)
            row = db.load_mc_messages(RADIO_ID)[0]
            self.assertEqual(row["heard_count"], 2)
            self.assertEqual(sorted(c["path"] for c in row["rx_copies"]), ["aa", "bb"])
            self.assertEqual(pushes[-1]["heard_count"], 2)

            # The same repeater again (same path, different signal) -> still 2
            pushes_before = len(pushes)
            rx3 = _make_grp_txt_rx(msg["ts"], "hello world", path="aa",
                                   rssi=-70, snr=9.5, stored_at=sent_at + 2.0)
            upd = mesh_mc._mc_handle_heard_repeat(RADIO_ID, rx3, now=sent_at + 2.0)
            self.assertIsNone(upd, "same path heard twice must not count again")
            row = db.load_mc_messages(RADIO_ID)[0]
            self.assertEqual(row["heard_count"], 2)
            self.assertEqual(len(row["rx_copies"]), 2)
            self.assertEqual(len(pushes), pushes_before, "a duplicate path must not push an update")

            # Different message, same sender/time/channel: foreign -> not counted
            foreign_text = _make_grp_txt_rx(msg["ts"], "something else", path="cc",
                                            stored_at=sent_at + 2.2)
            self.assertIsNone(
                mesh_mc._mc_handle_heard_repeat(RADIO_ID, foreign_text, now=sent_at + 2.2),
                "a different message's repeat must not be counted",
            )

            # Same text/time but another sender name -> not counted
            foreign_sender = _make_grp_txt_rx(msg["ts"], "hello world", sender="OTHER",
                                              path="dd", stored_at=sent_at + 2.3)
            self.assertIsNone(
                mesh_mc._mc_handle_heard_repeat(RADIO_ID, foreign_sender, now=sent_at + 2.3),
                "another sender's packet must not be counted",
            )

            # Same everything but a bad MAC -> not counted
            bad_mac = _make_grp_txt_rx(msg["ts"], "hello world", path="ee",
                                       stored_at=sent_at + 2.4, mac_ok=False)
            self.assertIsNone(
                mesh_mc._mc_handle_heard_repeat(RADIO_ID, bad_mac, now=sent_at + 2.4),
                "a packet whose MAC fails must not be counted",
            )

            # Same text/sender/path but wrong on-air timestamp -> not counted
            bad_ts = _make_grp_txt_rx(msg["ts"], "hello world", path="ff",
                                      stored_at=sent_at + 2.5, bad_ts=True)
            self.assertIsNone(
                mesh_mc._mc_handle_heard_repeat(RADIO_ID, bad_ts, now=sent_at + 2.5),
                "a different timestamp must not be counted",
            )

            # Wrong channel hash -> not counted
            wrong_channel = _make_grp_txt_rx(msg["ts"], "hello world", path="11",
                                             stored_at=sent_at + 2.6,
                                             chan_hash="00" if CHAN_HASH != "00" else "ff")
            self.assertIsNone(
                mesh_mc._mc_handle_heard_repeat(RADIO_ID, wrong_channel, now=sent_at + 2.6),
                "a packet on another channel hash must not be counted",
            )

            row = db.load_mc_messages(RADIO_ID)[0]
            self.assertEqual(row["heard_count"], 2, "no foreign packet may change the count")
            self.assertEqual(len(row["rx_copies"]), 2)

        # After the 60 s window -> a new send's repeat is not counted.
        msg2, _ = self._send_ok("after window", "mc-k-repeat-2")
        watch2 = next(w for w in mesh_mc._mc_sent_channel_watches[RADIO_ID]
                      if w["id"] == "mc-k-repeat-2")
        sent_at2 = watch2["sent_at"]
        rx_late = _make_grp_txt_rx(msg2["ts"], "after window", path="gg",
                                   stored_at=sent_at2 + 61.0)
        upd = mesh_mc._mc_handle_heard_repeat(RADIO_ID, rx_late, now=sent_at2 + 61.0)
        self.assertIsNone(upd, "a repeat after the 60 s window must not be counted")
        rows = {r["id"]: r for r in db.load_mc_messages(RADIO_ID)}
        self.assertEqual(rows["mc-k-repeat-2"]["heard_count"], 0)
        self.assertEqual(rows["mc-k-repeat-2"]["rx_copies"], [])

    def test_old_queued_rows_are_not_rewritten(self):
        self._connected()
        old = {
            "id": "mc-k-old-queued", "type": "mc_message", "radio_id": RADIO_ID,
            "radio_name": "ERA-3", "network": "mc", "subtype": "channel",
            "channel": CHANNEL, "from_id": "me", "from_name": "Me",
            "text": "old message", "ts": 1700000000, "sent": True, "status": "queued",
        }
        db.save_mc_message(old)
        rows = db.load_mc_messages(RADIO_ID)
        self.assertEqual(rows[0]["status"], "queued")
        self.assertEqual(rows[0]["id"], "mc-k-old-queued")

    # -- 4. RX handler wiring ------------------------------------------------
    def test_rx_log_handler_calls_heard_repeat_matcher(self):
        seen = []
        handlers = {}

        class FakeSubMc:
            def subscribe(self, event_type, fn):
                handlers[event_type] = fn

        mesh_mc._subscribe_mc_events(FakeSubMc(), RADIO_ID, "TEST")
        self.assertIn(EventType.RX_LOG_DATA, handlers)
        rx = _make_grp_txt_rx(1700000000, "hi", stored_at=time.time())
        with mock.patch.object(mesh_mc, "_mc_handle_heard_repeat",
                               side_effect=lambda cid, p, **kw: seen.append((cid, p))), \
             mock.patch.object(mesh_mc, "lora_log"), \
             mock.patch.object(mesh_mc, "_note_advert_copy", return_value=None), \
             mock.patch.object(mesh_mc, "_mc_passive_collection_enabled", return_value=False), \
             mock.patch.object(mesh_mc, "_enrich_recent_message_from_rx"):
            handlers[EventType.RX_LOG_DATA](Event(EventType.RX_LOG_DATA, rx))
        self.assertEqual(seen, [(RADIO_ID, rx)])

    # -- ARMED ---------------------------------------------------------------
    def _foreign_count_errors(self, match_fn):
        msg, _ = self._send_ok("hello world", "mc-k-armed-foreign")
        watch = next(w for w in mesh_mc._mc_sent_channel_watches[RADIO_ID]
                     if w["id"] == "mc-k-armed-foreign")
        sent_at = watch["sent_at"]
        foreign = _make_grp_txt_rx(msg["ts"], "a foreign message", sender="OTHER",
                                   path="aa", stored_at=sent_at + 1.0)
        try:
            got = bool(match_fn(watch, foreign, now=sent_at + 1.0))
        except Exception as e:
            return [f"foreign packet counted (matcher raised {e!r})"]
        return ["foreign packet counted"] if got else []

    def test_arm_counting_any_grp_txt_on_the_channel_fails(self):
        self._connected()
        good = self._foreign_count_errors(mesh_mc._mc_rx_matches_sent_channel)
        self.assertEqual(good, [])
        needle = (
            '    if plain.get("timestamp") != int(rec.get("ts") or 0):\n'
            '        return False\n'
            '    return plain.get("text") == rec.get("wire_text")\n'
        )
        ns = _mutated_mesh_mc(needle, "    return True\n")
        bad = self._foreign_count_errors(ns["_mc_rx_matches_sent_channel"])
        self.assertEqual(bad, ["foreign packet counted"],
                         f"ARM: a channel-only matcher must FAIL with 'foreign packet counted', got {bad!r}")

    def _send_status_errors(self, client):
        self._arm_seq = getattr(self, "_arm_seq", 0) + 1
        cid = f"mc-k-armed-status-{self._arm_seq}"
        res = client.post(f"/api/mc/{RADIO_ID}/send_chan",
                          json={"channel": CHANNEL, "text": f"arm status {self._arm_seq}",
                                "client_msg_id": cid})
        if res.status_code != 200:
            return [f"send_chan success: got HTTP {res.status_code}, want 200"]
        rows = db.load_mc_messages(RADIO_ID)
        row = next((r for r in rows if r.get("id") == cid), None)
        if not row:
            return ["send_chan success: got no archived row, want status 'sent'"]
        status = row["status"]
        if status != "sent":
            return [f"send_chan success: got status {status!r}, want 'sent'"]
        return []

    def test_arm_leaving_status_queued_fails(self):
        self._connected()
        with mock.patch.object(mesh_mc, "run_mc",
                               side_effect=lambda coro, timeout=10: asyncio.run(coro)), \
             mock.patch.object(mc_routes, "push_to_sse", side_effect=lambda *a, **k: None):
            good = self._send_status_errors(self.client)
        self.assertEqual(good, [])

        fn_src = _route_source("api_mc_send_chan")
        needle = 'msg = _store_and_push("sent")'
        self.assertIn(needle, fn_src, "ARM setup: success store line not found")
        bad_src = fn_src.replace(needle, 'msg = _store_and_push("queued")', 1)
        ns = dict(mc_routes.__dict__)
        exec(compile(bad_src, "<mutated_api_mc_send_chan>", "exec"), ns)
        app = Flask(__name__)
        app.add_url_rule(f"/api/mc/<radio_id>/send_chan",
                         view_func=ns["api_mc_send_chan"], methods=["POST"])
        with mock.patch.object(mesh_mc, "run_mc",
                               side_effect=lambda coro, timeout=10: asyncio.run(coro)), \
             mock.patch.object(mc_routes, "push_to_sse", side_effect=lambda *a, **k: None):
            try:
                bad = self._send_status_errors(app.test_client())
            except Exception as e:
                bad = [f"send_chan success: got exception {e!r}, want status 'sent'"]
        self.assertEqual(bad, ["send_chan success: got status 'queued', want 'sent'"],
                         f"ARM: leaving the row queued must FAIL with got/want, got {bad!r}")


if __name__ == "__main__":
    unittest.main()
