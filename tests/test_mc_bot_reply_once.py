"""S529: a bot reply is stored once and pushed as that one stored message.

Armed against main 1c789f4: save_mc_message() returned None and
send_and_record_mc_bot_response() pushed only 'mc_bot_reply', so the live
browser had no id to dedupe a later archive fetch against and made its own
second chat row.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-botdup-test-")
_TEST_ROOT = Path(_TEST_DIR.name)
_CONFIG_PATH = _TEST_ROOT / "config.json"
_DATA_DIR = _TEST_ROOT / "data"
_DATA_DIR.mkdir(parents=True, exist_ok=True)
_CONFIG_PATH.write_text(json.dumps({"nodes": [], "mc_nodes": [], "gps": {}, "silent_mode": False}), encoding="utf-8")

os.environ.setdefault("OVERMESH_CONFIG", str(_CONFIG_PATH))
os.environ.setdefault("OVERMESH_DATA_DIR", str(_DATA_DIR))
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import bot  # noqa: E402
import db  # noqa: E402
from config import CONFIG  # noqa: E402

RADIO = "mc_botdup_test"


class McBotReplyOneRowTests(unittest.TestCase):
    def setUp(self):
        self._orig_silent = CONFIG.get("silent_mode")
        CONFIG["silent_mode"] = False

    def tearDown(self):
        CONFIG["silent_mode"] = self._orig_silent

    def test_save_returns_the_archive_id_and_stamps_the_message(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(db, "DATA_DIR", tmp):
            msg = {
                "type": "mc_message",
                "radio_id": RADIO,
                "radio_name": "MC Test",
                "network": "mc",
                "subtype": "channel",
                "channel": 2,
                "from_id": "bot",
                "from_name": "Bot",
                "text": "pong",
                "ts": 100,
                "sent": True,
                "status": "delivered",
            }
            got = db.save_mc_message(msg)
            want = db.load_mc_messages(RADIO)[0]["id"]
            self.assertEqual(got, want, f"save_mc_message returned {got!r}, want stored id {want!r}")
            self.assertEqual(msg.get("id"), want, "the caller must receive the id the archive assigned")

    def test_live_sse_mc_message_carries_the_stored_id(self):
        pushes = []
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(db, "DATA_DIR", tmp), \
                mock.patch.object(bot, "send_mc_bot_response", return_value=True), \
                mock.patch.object(bot, "push_to_sse", side_effect=pushes.append):
            bot.send_and_record_mc_bot_response(RADIO, "[OM Bot] PONG", 2, None, "EDC-3", "ping")
            rows = db.load_mc_messages(RADIO)

        chat = [p for p in pushes if isinstance(p, dict) and p.get("type") == "mc_message"]
        got_types = [p.get("type") if isinstance(p, dict) else type(p).__name__ for p in pushes]
        self.assertEqual(len(rows), 1, f"stored rows got {len(rows)}, want 1")
        self.assertEqual(len(chat), 1, f"live SSE types got {got_types}, want one mc_message")
        self.assertEqual(chat[0].get("id"), rows[0]["id"],
                         f"SSE id got {chat[0].get('id')!r}, want stored id {rows[0]['id']!r}")
        self.assertEqual(chat[0].get("subtype"), "channel")
        self.assertTrue(chat[0].get("sent"))
        self.assertEqual(chat[0].get("from_id"), "bot")
        # The activity-log event stays, but it must not be the chat row.
        self.assertTrue(any(isinstance(p, dict) and p.get("type") == "mc_bot_reply" for p in pushes),
                        f"activity event missing from {got_types}")


if __name__ == "__main__":
    unittest.main()
