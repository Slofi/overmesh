"""A trace starts when the packet is heard, not up to ~10 s later (S541 round O).

Filip, 2026-12-13: *"Traces take really long time to be drawn after the MSG is
received, can this be fixed?"* Cause: on_rx_log_data only BUFFERED each heard
packet for passive_obs (flush every RX_OBS_FLUSH_INTERVAL_S = 5 s) and the browser
only POLLED /api/mc/<rid>/passive_obs every MC_RX_REFRESH_MS = 5000 ms — 5 s on
average, ~10 s worst case — while the decoded message was pushed over SSE at once.

What this file pins (backend half):
  * on_rx_log_data pushes 'mc_rx_obs' carrying the VERY SAME dict it queues (one
    row object, not a copy) — and the values are the ones the route will return;
  * nothing is pushed when passive collection is off (the real gate), and nothing
    when the packet carries neither signal nor path (the same condition that
    decides whether it is queued at all);
  * the key the browser builds (`ts|path|payload_type|rssi`) is IDENTICAL for the
    pushed row and for the same row after the real sqlite round trip the poll
    reads — including the ts type and the int -> REAL rssi affinity;
  * the frontend wiring exists: the SSE branch calls _mcRxObsLive, the poll is
    still there as backfill, and the guide lead is 200 ms.
"""
import json
import os
from contextlib import ExitStack
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-rx-obs-live-")
_TEST_ROOT = Path(_TEST_DIR.name)
_CONFIG_PATH = _TEST_ROOT / "config.json"
_DATA_DIR = _TEST_ROOT / "data"
_DATA_DIR.mkdir(parents=True, exist_ok=True)
_CONFIG_PATH.write_text(
    json.dumps({"nodes": [], "mc_nodes": [], "app": {}, "gps": {}, "silent_mode": False}),
    encoding="utf-8",
)
os.environ.setdefault("OVERMESH_CONFIG", str(_CONFIG_PATH))
os.environ.setdefault("OVERMESH_DATA_DIR", str(_DATA_DIR))

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import db  # noqa: E402
import mesh_mc  # noqa: E402
from meshcore import EventType  # noqa: E402


# Keep the fixture inside RX_OBS_MAX_AGE_S (24 h): a fixed epoch from the day
# the test was written made the suite fail a day later, since _rx_obs_timestamp
# replaces anything older than 24 h with now.
_RX_RECV_TS = int(time.time()) - 60


def _rx(**kw):
    """One RX_LOG_DATA payload as the meshcore parser emits it."""
    rx = {
        "payload_typename": "TEXT_MSG",
        "route_typename": "FLOOD",
        "path": "eada7c3f",
        "path_len": 2,
        "path_hash_size": 2,
        "rssi": -97,
        "snr": 6.25,
        "recv_time": _RX_RECV_TS,
    }
    rx.update(kw)
    return rx


class _FakeMc:
    """Just enough of MeshCore for _subscribe_mc_events: it only subscribes."""

    def __init__(self):
        self.handlers = {}

    def subscribe(self, event_type, fn):
        self.handlers[event_type] = fn


class _Event:
    def __init__(self, payload):
        self.payload = payload


class RxObsLivePush(unittest.TestCase):
    def setUp(self):
        mesh_mc._rx_obs_buffer.clear()
        with mesh_mc.mc_connections_lock:
            mesh_mc.mc_connections.pop("r1", None)
        self.mc = _FakeMc()
        mesh_mc._subscribe_mc_events(self.mc, "r1", "TEST")
        self.handler = self.mc.handlers[EventType.RX_LOG_DATA]

    def tearDown(self):
        mesh_mc._rx_obs_buffer.clear()
        with mesh_mc.mc_connections_lock:
            mesh_mc.mc_connections.pop("r1", None)

    def _run(self, payload, collection=True):
        pushed, queued = [], []
        patches = [
            mock.patch.object(mesh_mc, "push_to_sse", side_effect=pushed.append),
            mock.patch.object(mesh_mc, "_queue_rx_obs",
                              side_effect=lambda cid, row: queued.append(row)),
            mock.patch.object(mesh_mc, "_ensure_rx_obs_flusher"),
            mock.patch.object(mesh_mc, "lora_log"),
            mock.patch.object(mesh_mc, "_enrich_recent_message_from_rx"),
        ]
        # None = leave the REAL gate in place (the mc_connections config decides).
        if collection is not None:
            patches.append(mock.patch.object(mesh_mc, "_mc_passive_collection_enabled",
                                             return_value=collection))
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            self.handler(_Event(payload))
        live = [p for p in pushed if isinstance(p, dict) and p.get("type") == "mc_rx_obs"]
        return live, queued

    def test_pushes_the_same_dict_it_queues(self):
        live, queued = self._run(_rx())
        self.assertEqual(len(queued), 1)
        self.assertEqual(len(live), 1)
        msg = live[0]
        self.assertEqual(msg["radio_id"], "r1")
        # IDENTITY, not equality: the browser must receive exactly what the DB gets.
        self.assertIs(msg["row"], queued[0])
        self.assertEqual(msg["row"]["obs_type"], "rx")
        self.assertEqual(msg["row"]["ts"], _RX_RECV_TS)
        self.assertIsInstance(msg["row"]["ts"], int)
        self.assertEqual(msg["row"]["path"], "eada7c3f")
        self.assertEqual(msg["row"]["payload_type"], "TEXT_MSG")
        self.assertEqual(msg["row"]["rssi"], -97)
        # Every field the frontend reads off a row (path/hops, tooltip, direct-sender
        # match) is present with the same name the /passive_obs route returns.
        for field in ("ts", "path", "path_hash_size", "payload_type", "route_type", "rssi", "snr"):
            self.assertIn(field, msg["row"])

    def test_nothing_pushed_when_passive_collection_is_off(self):
        live, queued = self._run(_rx(), collection=False)
        self.assertEqual(live, [])
        self.assertEqual(queued, [])

    def test_the_real_gate_off_pushes_nothing(self):
        with mesh_mc.mc_connections_lock:
            mesh_mc.mc_connections["r1"] = {"config": {"passive_collection": False}}
        live, queued = self._run(_rx(), collection=None)
        self.assertEqual(live, [])
        self.assertEqual(queued, [])

    def test_nothing_pushed_for_a_packet_with_no_signal_and_no_path(self):
        live, queued = self._run(_rx(rssi=None, snr=None, path_len=None))
        self.assertEqual(live, [])
        self.assertEqual(queued, [])

    def test_a_signal_only_packet_is_pushed(self):
        live, queued = self._run(_rx(path=None, path_len=None))
        self.assertEqual(len(live), 1)
        self.assertIs(live[0]["row"], queued[0])

    def test_pushed_payload_is_json_serialisable(self):
        live, _ = self._run(_rx())
        # It already is: push_to_sse json.dumps() it on the caller's thread.
        encoded = json.dumps(live[0])
        self.assertIn("mc_rx_obs", encoded)


def _js(value):
    """How JavaScript's String(value) renders one field of _mcRxKey."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value)


def _key(row):
    """The browser's _mcRxKey, ported field for field."""
    return "|".join(_js(row.get(k)) for k in ("ts", "path", "payload_type", "rssi"))


class KeyEqualityAcrossTheDb(unittest.TestCase):
    """The SSE row and the row the poll returns must build the SAME _mcRxKey.

    The poll reads the same dict back out of sqlite (ts INTEGER, path TEXT,
    payload_type TEXT, rssi REAL), so the test writes the queued row through the
    real save/load path of the /passive_obs route and compares the keys.
    """

    def _roundtrip(self, row, radio):
        db.save_passive_obs_bulk(radio, [dict(row)])
        rows = db.load_passive_obs(radio, limit=10, obs_types=["rx"])
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_int_rssi_keys_the_same_after_the_real_db_roundtrip(self):
        row = {"pubkey_pre": "eada", "obs_type": "rx", "ts": 1797159854,
               "rssi": -97, "snr": 6.25, "path_len": 2, "path": "eada7c3f",
               "path_hash_size": 2, "payload_type": "TEXT_MSG",
               "route_type": "FLOOD", "lat": None, "lon": None}
        got = self._roundtrip(row, "rxintrssi")
        self.assertIsInstance(got["rssi"], float)          # REAL affinity: int in, float out
        self.assertEqual(_key(got), _key(row))
        self.assertEqual(_key(row), "1797159854|eada7c3f|TEXT_MSG|-97")

    def test_float_rssi_and_an_empty_path_key_the_same(self):
        row = {"pubkey_pre": "rx:unknown", "obs_type": "rx", "ts": 1797159855,
               "rssi": -97.5, "snr": None, "path_len": 0, "path": "",
               "path_hash_size": 1, "payload_type": "GRP_TXT",
               "route_type": "DIRECT", "lat": None, "lon": None}
        got = self._roundtrip(row, "rxfloatrssi")
        self.assertEqual(_key(got), _key(row))
        self.assertEqual(_key(row), "1797159855||GRP_TXT|-97.5")

    def test_null_payload_type_and_null_path_key_the_same(self):
        row = {"pubkey_pre": "aa", "obs_type": "rx", "ts": 1797159857,
               "rssi": None, "snr": 3.0, "path_len": 1, "path": None,
               "path_hash_size": 1, "payload_type": None,
               "route_type": "FLOOD", "lat": None, "lon": None}
        got = self._roundtrip(row, "rxnulls")
        self.assertEqual(_key(got), _key(row))
        self.assertEqual(_key(row), "1797159857|null|null|null")


class FrontendWiring(unittest.TestCase):
    def setUp(self):
        self.src = (REPO / "static" / "js" / "app.js").read_text(encoding="utf-8")

    def test_sse_branch_launches_the_live_row(self):
        self.assertRegex(
            self.src,
            r"if \(data\.type === 'mc_rx_obs'\) \{[\s\S]{0,400}?_mcRxObsLive\(data\.radio_id, data\.row\);",
        )

    def test_poll_is_kept_as_backfill(self):
        self.assertIn("setInterval(_mcRxTracesRefresh, MC_RX_REFRESH_MS)", self.src)
        self.assertIn("setInterval(_pipRxRefresh, MC_RX_REFRESH_MS)", self.src)

    def test_guide_lead_is_two_hundred_ms(self):
        self.assertRegex(self.src, r"const MC_RX_GUIDE_LEAD_MS = 200;")


if __name__ == "__main__":
    unittest.main()
