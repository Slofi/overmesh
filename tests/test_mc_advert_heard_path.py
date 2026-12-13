"""An advert's path in the activity log is the path its copies REALLY carried (S541).

Filip, 2026-12-13, looking at ERA-3's Sense MC activity log: an advert from EDA1 showed
"Path 2 hops, Hop 1 SI-LJ Askerceva, Hop 2 Argus". That was EDA1's STORED route (our route
TO EDA1, set by hand), not the advert's path; ERA-3's raw radio log had heard that advert
direct. After he cleared the stored route, new adverts showed no hops at all. His ask:
"If we can get an accurate path for ADVs would be great, if not, keep it true."

An advert is signed, not encrypted: the library's RX-log parser gives the sender's full key
(adv_key) and the advert's own timestamp (adv_timestamp) next to each copy's path. These tests
pin the backend side: copies are kept per sender + advert, the advert event carries them, and
a later copy is pushed on its own.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-test-")
_TEST_ROOT = Path(_TEST_DIR.name)
_CONFIG_PATH = _TEST_ROOT / "config.json"
_DATA_DIR = _TEST_ROOT / "data"
_DATA_DIR.mkdir(parents=True, exist_ok=True)
_CONFIG_PATH.write_text(json.dumps({"nodes": [], "mc_nodes": [], "gps": {}, "silent_mode": False}), encoding="utf-8")

os.environ.setdefault("OVERMESH_CONFIG", str(_CONFIG_PATH))
os.environ.setdefault("OVERMESH_DATA_DIR", str(_DATA_DIR))
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import mesh_mc  # noqa: E402

KEY = "564f7689" + "ab" * 28
OTHER = "ce2192c9" + "cd" * 28


def _adv_rx(path="", path_len=0, size=2, adv_ts=1797159854, rssi=-123.0, snr=-9.0, key=KEY, route="FLOOD"):
    return {
        "payload_typename": "ADVERT", "route_typename": route,
        "path": path, "path_len": path_len, "path_hash_size": size,
        "rssi": rssi, "snr": snr, "adv_key": key, "adv_timestamp": adv_ts,
    }


class AdvertHeardPath(unittest.TestCase):
    def setUp(self):
        mesh_mc._mc_advert_heard.clear()

    def test_copies_kept_per_sender_and_advert(self):
        now = 1000.0
        mesh_mc._note_advert_copy("r", _adv_rx(), now)
        mesh_mc._note_advert_copy("r", _adv_rx(path="ead8", path_len=1, rssi=-103.0, snr=8.75), now + 3)
        rec = mesh_mc._advert_heard_for("r", KEY.upper(), now + 4)
        self.assertIsNotNone(rec)
        self.assertEqual([c["path"] for c in rec["copies"]], ["", "ead8"])
        self.assertEqual(rec["copies"][0]["path_len"], 0)       # the first copy: heard direct
        self.assertEqual(rec["copies"][1]["path_hash_size"], 2)
        self.assertEqual(rec["copies"][1]["path_hash_mode"], 1)
        self.assertIsNone(mesh_mc._advert_heard_for("r", OTHER, now + 4))   # another sender: nothing

    def test_same_copy_twice_is_one_copy(self):
        mesh_mc._note_advert_copy("r", _adv_rx(path="ead8", path_len=1), 1.0)
        _, _, added = mesh_mc._note_advert_copy("r", _adv_rx(path="ead8", path_len=1), 2.0)
        self.assertFalse(added)
        self.assertEqual(len(mesh_mc._advert_heard_for("r", KEY, 2.0)["copies"]), 1)

    def test_a_newer_advert_replaces_the_old_copies(self):
        mesh_mc._note_advert_copy("r", _adv_rx(path="ead8", path_len=1, adv_ts=1), 1.0)
        mesh_mc._note_advert_copy("r", _adv_rx(path="", path_len=0, adv_ts=2), 50.0)
        rec = mesh_mc._advert_heard_for("r", KEY, 51.0)
        self.assertEqual(rec["adv_ts"], 2)
        self.assertEqual([c["path"] for c in rec["copies"]], [""])

    def test_old_record_is_not_reused_for_a_later_event(self):
        mesh_mc._note_advert_copy("r", _adv_rx(), 1.0)
        self.assertIsNone(mesh_mc._advert_heard_for("r", KEY, 1.0 + mesh_mc.MC_ADVERT_COPY_WINDOW_S + 1))

    def test_non_adverts_and_keyless_rows_are_ignored(self):
        self.assertIsNone(mesh_mc._note_advert_copy("r", {**_adv_rx(), "payload_typename": "GRP_TXT"}, 1.0))
        self.assertIsNone(mesh_mc._note_advert_copy("r", {**_adv_rx(), "adv_key": "564f"}, 1.0))
        self.assertEqual(mesh_mc._mc_advert_heard.get("r", {}), {})

    def test_caps(self):
        for i in range(mesh_mc._MC_ADVERT_HEARD_MAX_COPIES + 3):
            mesh_mc._note_advert_copy("r", _adv_rx(path=f"{i:04x}", path_len=1), 1.0)
        self.assertEqual(len(mesh_mc._advert_heard_for("r", KEY, 1.0)["copies"]), mesh_mc._MC_ADVERT_HEARD_MAX_COPIES)
        for i in range(mesh_mc._MC_ADVERT_HEARD_MAX_KEYS + 5):
            mesh_mc._note_advert_copy("r", _adv_rx(key=f"{i:064x}"), 1.0)
        self.assertEqual(len(mesh_mc._mc_advert_heard["r"]), mesh_mc._MC_ADVERT_HEARD_MAX_KEYS)

    def test_advert_shown_before_its_first_copy_still_gets_it(self):
        # If the radio ever reports the advert before its RX-log line, the UI shows
        # "path ?" first; the copy that follows within 5 s must still be pushed.
        mesh_mc._mc_advert_waiting.clear()
        mesh_mc._advert_mark_waiting("r", KEY, 100.0)
        self.assertTrue(mesh_mc._advert_take_waiting("r", KEY, 103.0))
        self.assertFalse(mesh_mc._advert_take_waiting("r", KEY, 103.0))      # taken once
        mesh_mc._advert_mark_waiting("r", KEY, 100.0)
        self.assertFalse(mesh_mc._advert_take_waiting("r", KEY, 106.0))      # too late: another advert
        rx = Path(REPO, "mesh_mc.py").read_text(encoding="utf-8")
        self.assertIn('(noted[1].get("pushed") or _advert_take_waiting(config_id, noted[0]))', rx)

    def test_handlers_send_the_heard_copies_not_the_stored_route(self):
        src = Path(REPO, "mesh_mc.py").read_text(encoding="utf-8")
        for handler in ("def on_advert(event):", "def on_new_contact(event):"):
            start = src.index(handler)
            body = src[start:src.index("error: {e}", start)]
            self.assertIn('"via":               "advert"', body, handler)
            self.assertIn('"advert_rx":         _advert_rx_for_push(pubkey)', body, handler)
        rx = src[src.index("def on_rx_log_data(event):"):src.index("def on_discover_response(event):")]
        self.assertIn("_note_advert_copy(config_id, p)", rx)
        self.assertIn('"type":      "mc_advert_rx"', rx)


if __name__ == "__main__":
    unittest.main()
