"""S543 round OM-N — the server never writes a received packet's path into a
contact's stored outgoing route (out_path*). (The client bug was in app.js; this
file proves the server side and pins it against regressions.)

Evidence from gandalf's contact archive for SI-STA-PRO: no stored route
(out_path_len -1 = flood). The reversed path the editor showed came from a
received DM's path written into out_path* by the browser. Server handlers run
here with a real subscribe + event dispatch:
  * on_rx_log_data with a 5-hop RX path leaves contact + archive out_path* alone;
  * on_dm (CONTACT_MSG_RECV) with that RX copy leaves out_path* at -1 / '' while
    the mc_message SSE event still carries the 5-hop path (sender -> us);
  * on_chan_msg (CHANNEL_MSG_RECV) does the same;
  * the source of _touch_contact_seen / on_dm / on_chan_msg / on_rx_log_data
    never mentions out_path*.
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

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-om-n-")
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
from routes import mc as mc_routes  # noqa: E402
from state import mc_connections, mc_connections_lock  # noqa: E402

RADIO = "mc_node_om_n"
KEY = "aa" * 32
PATH5 = "fb29bc2968c7e04ac2aa"   # 5 hops x 2B, sender -> us


class _FakeMc:
    """Just enough of MeshCore for _subscribe_mc_events (it only subscribes)."""

    def __init__(self):
        self.handlers = {}

    def subscribe(self, event_type, fn):
        self.handlers[event_type] = fn


class _Event:
    def __init__(self, payload):
        self.payload = payload


class ServerReceivePathTests(unittest.TestCase):
    def setUp(self):
        mesh_mc.DATA_DIR = str(_DATA_DIR)
        mesh_mc.MC_CONTACT_ARCHIVE_PATH = str(_DATA_DIR / "mc_contacts_archive.json")
        mesh_mc._mc_contact_archive_cache = None
        archive_path = Path(mesh_mc.MC_CONTACT_ARCHIVE_PATH)
        if archive_path.exists():
            archive_path.unlink()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_recent_messages.clear()
        mesh_mc._mc_advert_heard.clear()
        mesh_mc._rx_obs_buffer.clear()

        self.pushed = []
        self.contact = {
            "public_key": KEY,
            "adv_name": "SI-STA-PRO",
            "type": 1,
            "out_path_len": -1,
            "out_path": "",
            "out_path_hash_mode": -1,
            "out_path_hash_size": None,
        }
        with mc_connections_lock:
            mc_connections.clear()
            mc_connections[RADIO] = {
                "name": "Test radio",
                "status": "connected",
                "contacts": {KEY: dict(self.contact)},
                "live_contacts": {KEY: dict(self.contact)},
            }
        # Seed the archive with the radio's truth: no stored route.
        mesh_mc._mc_archive_merge_contacts(RADIO, {KEY: dict(self.contact)})
        mesh_mc._mc_contact_archive_cache = None
        self.fake = _FakeMc()
        mesh_mc._subscribe_mc_events(self.fake, RADIO, "TEST")

    def tearDown(self):
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_recent_messages.clear()
        mesh_mc._mc_advert_heard.clear()
        mesh_mc._rx_obs_buffer.clear()

    def _rx_payload(self):
        return {
            "payload_typename": "TEXT_MSG",
            "route_typename": "FLOOD",
            "pubkey_pre": KEY[:12],
            "path": PATH5,
            "path_len": 5,
            "path_hash_size": 2,
            "rssi": -90,
            "snr": 5.0,
            "recv_time": time.time(),
        }

    def _dispatch_rx(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(mesh_mc, "push_to_sse", side_effect=self.pushed.append))
            stack.enter_context(mock.patch.object(mesh_mc, "lora_log"))
            stack.enter_context(mock.patch.object(mesh_mc, "_queue_rx_obs"))
            stack.enter_context(mock.patch.object(mesh_mc, "_ensure_rx_obs_flusher"))
            stack.enter_context(mock.patch.object(mesh_mc, "_invoke_mc_bot"))
            self.fake.handlers[mesh_mc.EventType.RX_LOG_DATA](_Event(self._rx_payload()))

    def _dispatch_dm(self):
        payload = {
            "pubkey_prefix": KEY[:12],
            "path_len": 5,
            "path_hash_mode": 1,
            "txt_type": 0,
            "sender_timestamp": int(time.time()),
            "text": "hello",
            "time": int(time.time()),
            "snr": 5.0,
            "rssi": -90,
        }
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(mesh_mc, "push_to_sse", side_effect=self.pushed.append))
            stack.enter_context(mock.patch.object(mesh_mc, "save_mc_message"))
            stack.enter_context(mock.patch.object(mesh_mc, "publish_inbound_message"))
            stack.enter_context(mock.patch.object(mesh_mc, "lora_log"))
            stack.enter_context(mock.patch.object(mesh_mc, "_invoke_mc_bot"))
            self.fake.handlers[mesh_mc.EventType.CONTACT_MSG_RECV](_Event(payload))

    def _dispatch_chan(self):
        payload = {
            "pubkey_pre": KEY[:12],
            "channel_idx": 0,
            "path_len": 5,
            "path_hash_mode": 1,
            "text": "SI-STA-PRO: hello",
            "time": int(time.time()),
            "snr": 5.0,
            "rssi": -90,
        }
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(mesh_mc, "push_to_sse", side_effect=self.pushed.append))
            stack.enter_context(mock.patch.object(mesh_mc, "save_mc_message"))
            stack.enter_context(mock.patch.object(mesh_mc, "publish_inbound_message"))
            stack.enter_context(mock.patch.object(mesh_mc, "lora_log"))
            stack.enter_context(mock.patch.object(mesh_mc, "_invoke_mc_bot"))
            self.fake.handlers[mesh_mc.EventType.CHANNEL_MSG_RECV](_Event(payload))

    def _assert_route_untouched(self, where):
        with mc_connections_lock:
            state_contact = dict(mc_connections[RADIO]["contacts"][KEY])
            live_contact = dict(mc_connections[RADIO]["live_contacts"][KEY])
        archived = mesh_mc.get_mc_contact_archive(RADIO)[KEY]
        for label, contact in (("state", state_contact), ("live", live_contact), ("archive", archived)):
            self.assertEqual(contact.get("out_path_len"), -1,
                             f"{where}: {label} out_path_len became {contact.get('out_path_len')!r}")
            self.assertIn(contact.get("out_path"), ("", None),
                          f"{where}: {label} out_path became {contact.get('out_path')!r}")
            self.assertEqual(contact.get("out_path_hash_mode"), -1,
                             f"{where}: {label} out_path_hash_mode changed")

    def test_rx_log_path_does_not_touch_the_contact_route(self):
        self._dispatch_rx()
        self._assert_route_untouched("after RX_LOG_DATA")

    def test_received_dm_path_does_not_touch_the_contact_route(self):
        self._dispatch_rx()
        self._dispatch_dm()
        self._assert_route_untouched("after CONTACT_MSG_RECV")
        msgs = [p for p in self.pushed if isinstance(p, dict) and p.get("type") == "mc_message"]
        self.assertEqual(len(msgs), 1, "expected one mc_message SSE event")
        self.assertEqual(msgs[0].get("path"), PATH5,
                         "the received DM's own path must still be carried on the message event")
        self.assertEqual(msgs[0].get("path_len"), 5)
        self.assertEqual(msgs[0].get("path_hash_size"), 2)

    def test_received_channel_path_does_not_touch_the_contact_route(self):
        self._dispatch_rx()
        self._dispatch_chan()
        self._assert_route_untouched("after CHANNEL_MSG_RECV")
        msgs = [p for p in self.pushed if isinstance(p, dict) and p.get("type") == "mc_message"]
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0].get("path"), PATH5)

    def test_contacts_api_still_reports_the_flood_route(self):
        self._dispatch_rx()
        self._dispatch_dm()
        app = Flask(__name__)
        app.register_blueprint(mc_routes.bp)
        res = app.test_client().get(f"/api/mc/{RADIO}/contacts")
        self.assertEqual(res.status_code, 200)
        rows = {row["full_key"]: row for row in res.get_json()["contacts"]}
        self.assertIn(KEY, rows)
        row = rows[KEY]
        self.assertEqual(row["out_path_len"], -1)
        self.assertEqual(row["out_path"], "")
        self.assertFalse(row["path_manual"])

    def test_handlers_never_assign_out_path(self):
        src = Path(REPO, "mesh_mc.py").read_text(encoding="utf-8")
        touch = src[src.index("def _touch_contact_seen("):src.index("def _advert_rx_for_push(")]
        self.assertNotIn("out_path", touch,
                         "_touch_contact_seen must never write out_path*")
        for handler in ("def on_chan_msg(event):", "def on_dm(event):", "def on_rx_log_data(event):"):
            start = src.index(handler)
            end = src.index("except Exception as e:", start)
            body = src[start:end]
            self.assertNotIn("out_path", body,
                             f"{handler} must never read/write the stored outgoing route")


if __name__ == "__main__":
    unittest.main()
