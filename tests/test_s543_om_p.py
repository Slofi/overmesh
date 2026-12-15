"""S543 round OM-P — OverMesh: a message's main path is chosen by match
confidence first, and a copy that cannot be this packet is not attached.

Live case (Filip, 2026-12-15; gandalf data, Claude): a DM from SI-STA-PRO
(route TC_FLOOD) had 3 rx_copies: (path_len 4, confidence HIGH), (path_len 1,
path "86a8" = balcony RPTR, confidence MEDIUM, rssi -50, snr 13.25) and a
second 1-hop MEDIUM. _best_rx_copy sorted by path_len first, so the 1-hop
medium copy became primary and the UI showed "1 hop ?".

What this file pins:
  * _best_rx_copy ranks confidence first (high > medium > low/none), then the
    old path_len, RSSI, first_seen order within the same confidence;
  * the exact 3-copy live case makes the 4-hop high copy primary, with
    rx_confidence "high" (which hides the uncertainty badge in app.js);
  * all-medium copies still keep the old shortest-path rule among themselves;
  * enrichment does not attach a copy that is provably another packet:
      - payload/hash identity available and unequal (pkt_payload / pkt_hash /
        GRP_TXT crypted bytes): refused;
      - no payload identity: a FLOOD copy inconsistent with a high copy's
        sender-side prefix (1-hop "86a8" vs 4-hop path) is refused;
  * a genuine alternate route (same first hop, different later hops) stays
    attached — at high confidence when its payload identity matches, otherwise
    at the usual late medium confidence;
  * existing stored rows are not rewritten in the DB; the read API re-picks the
    primary from rx_copies so old rows show the high copy.

Armed:
  * restore path-length-first ranking -> FAIL "1-hop medium copy beat the
    4-hop high copy";
  * drop the consistency/payload rule -> FAIL (foreign copy attached).
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-om-p-")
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
from routes import mc as mc_routes  # noqa: E402

RADIO = "mc_node_om_p"
PATH4 = "a1b2c3d4"       # 4 hops x 1B
PATH2_ALT = "a1ffff"     # genuine alternate: same first hop a1, different later
PATH2_SHORT = "a1b2"     # shorter genuine alternate on the same packet
PATH1_BALCONY = "86a8"   # balcony RPTR, 1 hop x 2B


def _copy(path, path_len, confidence, path_hash_size=1, route_type="TC_FLOOD",
          rssi=-70, snr=5.0, first_seen=1000.0, pkt_identity=None):
    copy = {
        "path": path,
        "path_len": path_len,
        "path_hash_mode": path_hash_size - 1,
        "path_hash_size": path_hash_size,
        "route_type": route_type,
        "rx_rssi": rssi,
        "rx_snr": snr,
        "payload_type": "TEXT_MSG",
        "first_seen": first_seen,
        "confidence": confidence,
    }
    if pkt_identity is not None:
        copy["pkt_identity"] = pkt_identity
    return copy


def _live_three_copies():
    return [
        _copy(PATH4, 4, "high", path_hash_size=1, rssi=-95, snr=4.0, first_seen=1000.0),
        _copy(PATH1_BALCONY, 1, "medium", path_hash_size=2, rssi=-50, snr=13.25, first_seen=1001.0),
        _copy("beef", 1, "medium", path_hash_size=2, rssi=-62, snr=8.0, first_seen=1002.0),
    ]


def _rx(path, path_len, path_hash_size=1, route="TC_FLOOD", rssi=-70, snr=5.0,
        stored_at=None, payload_typename="TEXT_MSG", **kw):
    rx = {
        "payload_typename": payload_typename,
        "route_typename": route,
        "path": path,
        "path_len": path_len,
        "path_hash_size": path_hash_size,
        "rssi": rssi,
        "snr": snr,
        "stored_at": time.time() if stored_at is None else stored_at,
    }
    rx.update(kw)
    return rx


def _mutated_mesh_mc(old, new):
    src = Path(mesh_mc.__file__).read_text(encoding="utf-8")
    if old not in src:
        raise AssertionError(f"ARM setup: source needle not found: {old!r}")
    mutated = src.replace(old, new, 1)
    ns = dict(mesh_mc.__dict__)
    exec(compile(mutated, "<mutated_mesh_mc>", "exec"), ns)
    return ns


class PrimaryRankingTests(unittest.TestCase):
    """(a) confidence first, then the existing path_len/RSSI/first_seen order."""

    def test_three_copy_live_case_primary_is_4hop_high(self):
        msg = {"subtype": "dm"}
        mesh_mc._apply_rx_copies_to_message(msg, _live_three_copies())
        self.assertEqual(msg["path"], PATH4)
        self.assertEqual(msg["path_len"], 4)
        # "high" renders no uncertainty badge ("?" / "path likely") in app.js.
        self.assertEqual(msg["rx_confidence"], "high")

    def test_all_medium_copies_keep_shortest_path_rule(self):
        msg = {"subtype": "dm"}
        copies = [
            _copy(PATH4, 4, "medium", rssi=-90, first_seen=1000.0),
            _copy(PATH1_BALCONY, 1, "medium", path_hash_size=2, rssi=-70, first_seen=1001.0),
            _copy("beef", 1, "medium", path_hash_size=2, rssi=-50, first_seen=1002.0),
        ]
        mesh_mc._apply_rx_copies_to_message(msg, copies)
        # Shortest path still wins; among equal path_len the stronger RSSI wins.
        self.assertEqual(msg["path"], "beef")
        self.assertEqual(msg["path_len"], 1)
        self.assertEqual(msg["rx_confidence"], "medium")

    def test_all_medium_equal_hop_and_rssi_uses_first_seen(self):
        msg = {"subtype": "dm"}
        copies = [
            _copy("beef", 1, "medium", path_hash_size=2, rssi=-60, first_seen=1005.0),
            _copy(PATH1_BALCONY, 1, "medium", path_hash_size=2, rssi=-60, first_seen=1001.0),
        ]
        mesh_mc._apply_rx_copies_to_message(msg, copies)
        self.assertEqual(msg["path"], PATH1_BALCONY)
        self.assertEqual(msg["rx_confidence"], "medium")


class CopyAttachmentTests(unittest.TestCase):
    """(b) a copy that provably belongs to another packet is not attached."""

    def setUp(self):
        mesh_mc._mc_recent_messages.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_channel_hashes.clear()

    def tearDown(self):
        mesh_mc._mc_recent_messages.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_channel_hashes.clear()

    def _deliver_primary(self, msg, rx_primary, confidence="high"):
        copy = mesh_mc._rx_copy_from_entry(msg, rx_primary)
        self.assertIsNotNone(copy)
        copy["confidence"] = confidence
        mesh_mc._apply_rx_copies_to_message(msg, [copy])
        mesh_mc._remember_recent_message(RADIO, msg)
        return copy

    def _enrich(self, rx_candidate):
        updates = []
        with mock.patch.object(mesh_mc, "update_mc_message_rx",
                               side_effect=lambda cid, m: updates.append(dict(m))), \
             mock.patch.object(mesh_mc, "push_to_sse", side_effect=lambda m: None):
            mesh_mc._enrich_recent_message_from_rx(RADIO, rx_candidate, "TEST")
        return updates

    def test_payload_identity_mismatch_is_not_attached(self):
        now = time.time()
        msg = {"id": "m-payload", "subtype": "dm", "sent": False,
               "from_id": "ab" * 8, "rx_copies": []}
        primary_rx = _rx(PATH4, 4, stored_at=now,
                         pkt_payload=b"real-si-sta-pro-dm-payload")
        self._deliver_primary(msg, primary_rx)
        foreign_rx = _rx(PATH1_BALCONY, 1, path_hash_size=2, rssi=-50, snr=13.25,
                         stored_at=now + 0.2, pkt_payload=b"another-packet-entirely")
        self._enrich(foreign_rx)
        copies = msg["rx_copies"]
        self.assertEqual(len(copies), 1,
                         f"foreign 1-hop was attached: got {len(copies)} copies, want 1")
        self.assertEqual(msg["path"], PATH4)
        self.assertEqual(msg["rx_confidence"], "high")

    def test_pkt_hash_mismatch_is_not_attached(self):
        now = time.time()
        msg = {"id": "m-pkthash", "subtype": "dm", "sent": False,
               "from_id": "ab" * 8, "rx_copies": []}
        self._deliver_primary(msg, _rx(PATH4, 4, stored_at=now, pkt_hash=111111))
        self._enrich(_rx(PATH1_BALCONY, 1, path_hash_size=2, stored_at=now + 0.2,
                         pkt_hash=222222))
        self.assertEqual(len(msg["rx_copies"]), 1)
        self.assertEqual(msg["path"], PATH4)
        self.assertEqual(msg["rx_confidence"], "high")

    def test_grp_txt_ciphertext_mismatch_is_not_attached(self):
        # Channel packets: the parser exposes chan_hash/cipher_mac/crypted.
        now = time.time()
        mesh_mc._remember_mc_channel_hashes(RADIO, [
            {"channel_idx": 1, "channel_name": "Ops", "channel_hash": "ab"},
        ])
        msg = {"id": "m-chan", "subtype": "channel", "channel": 1, "sent": False,
               "rx_copies": []}
        primary_rx = _rx(PATH4, 4, stored_at=now, payload_typename="GRP_TXT",
                         route="FLOOD", chan_hash="ab", cipher_mac="1111",
                         crypted="aa" * 16)
        self._deliver_primary(msg, primary_rx)
        foreign_rx = _rx(PATH1_BALCONY, 1, path_hash_size=2, stored_at=now + 0.2,
                         payload_typename="GRP_TXT", route="FLOOD",
                         chan_hash="ab", cipher_mac="2222", crypted="bb" * 16)
        self._enrich(foreign_rx)
        self.assertEqual(len(msg["rx_copies"]), 1)
        self.assertEqual(msg["path"], PATH4)

    def test_flood_path_inconsistent_with_high_copy_is_not_attached(self):
        # No payload identity on the RX entries: fall back to path consistency.
        now = time.time()
        msg = {"id": "m-path", "subtype": "dm", "sent": False,
               "from_id": "ab" * 8, "rx_copies": []}
        self._deliver_primary(msg, _rx(PATH4, 4, stored_at=now))
        self._enrich(_rx(PATH1_BALCONY, 1, path_hash_size=2, rssi=-50, snr=13.25,
                         stored_at=now + 0.2))
        self.assertEqual(len(msg["rx_copies"]), 1)
        self.assertEqual(msg["path"], PATH4)
        self.assertEqual(msg["rx_confidence"], "high")

    def test_genuine_alternate_route_without_payload_stays_attached(self):
        # Same first hop, different later hops: a real alternate route. With no
        # payload identity and a late attachment it stays medium, so the high
        # 4-hop copy remains primary.
        now = time.time()
        mesh_mc._remember_mc_channel_hashes(RADIO, [
            {"channel_idx": 1, "channel_name": "Ops", "channel_hash": "ab"},
        ])
        msg = {"id": "m-alt", "subtype": "channel", "channel": 1, "sent": False,
               "rx_copies": []}
        self._deliver_primary(msg, _rx(PATH4, 4, stored_at=now,
                                       payload_typename="GRP_TXT", route="FLOOD",
                                       chan_hash="ab"))
        self._enrich(_rx(PATH2_ALT, 2, path_hash_size=1, stored_at=now + 0.2,
                         payload_typename="GRP_TXT", route="FLOOD", chan_hash="ab"))
        copies = msg["rx_copies"]
        self.assertEqual(len(copies), 2, "genuine alternate route must stay attached")
        alt = next(c for c in copies if c.get("path") == PATH2_ALT)
        self.assertEqual(alt["confidence"], "medium")
        self.assertEqual(msg["path"], PATH4)
        self.assertEqual(msg["rx_confidence"], "high")

    def test_genuine_alternate_with_matching_payload_is_high(self):
        # Identical payload bytes/hash proves it is the SAME packet over another
        # path -> attached, and confidence is high (not a timing guess).
        now = time.time()
        msg = {"id": "m-alt-payload", "subtype": "dm", "sent": False,
               "from_id": "ab" * 8, "rx_copies": []}
        self._deliver_primary(msg, _rx(PATH4, 4, stored_at=now,
                                       pkt_payload=b"same-dm-packet"))
        self._enrich(_rx(PATH2_SHORT, 2, stored_at=now + 0.2,
                         pkt_payload=b"same-dm-packet"))
        copies = msg["rx_copies"]
        self.assertEqual(len(copies), 2)
        alt = next(c for c in copies if c.get("path") == PATH2_SHORT)
        self.assertEqual(alt["confidence"], "high")
        # Both high now, so the shorter genuine path wins the tie by rule (a).
        self.assertEqual(msg["path"], PATH2_SHORT)
        self.assertEqual(msg["rx_confidence"], "high")

    def test_matching_payload_allows_different_first_hop(self):
        # Payload equality is proof; it must not drop a genuine copy just
        # because the flood paths start at different repeaters.
        now = time.time()
        msg = {"id": "m-diff-first", "subtype": "dm", "sent": False,
               "from_id": "ab" * 8, "rx_copies": []}
        self._deliver_primary(msg, _rx(PATH4, 4, stored_at=now,
                                       pkt_payload=b"same-dm-packet"))
        self._enrich(_rx("86a8", 1, path_hash_size=2, stored_at=now + 0.2,
                         pkt_payload=b"same-dm-packet"))
        self.assertEqual(len(msg["rx_copies"]), 2)
        self.assertEqual(msg["path"], "86a8")  # both high, shorter wins
        self.assertEqual(msg["rx_confidence"], "high")


class ReadRepickTests(unittest.TestCase):
    """(c) old stored rows are not rewritten; the read API re-picks primary."""

    def setUp(self):
        self.radio = "om_p_read_repick"
        db.delete_mc_all_messages(self.radio)

    def tearDown(self):
        db.delete_mc_all_messages(self.radio)
        mesh_mc._mc_recent_messages.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_channel_hashes.clear()

    def test_old_row_repicks_high_copy_on_read_without_db_write(self):
        stale_primary = _copy(PATH1_BALCONY, 1, "medium", path_hash_size=2,
                              rssi=-50, snr=13.25, first_seen=1001.0)
        high_copy = _copy(PATH4, 4, "high", path_hash_size=1,
                          rssi=-95, snr=4.0, first_seen=1000.0)
        row = {
            "id": "mc-om-p-old-row", "radio_id": self.radio, "radio_name": "TEST",
            "subtype": "dm", "channel": 0, "from_id": "ab" * 8, "text": "old row",
            "ts": 1700000000, "sent": False,
            # What the old path-length-first code stored as the primary:
            "path": PATH1_BALCONY, "path_len": 1, "path_hash_mode": 1,
            "path_hash_size": 2, "rx_rssi": -50, "rx_snr": 13.25,
            "rx_confidence": "medium",
            "rx_copies": [stale_primary, high_copy],
        }
        self.assertEqual(db.save_mc_message(row), "mc-om-p-old-row")

        app = Flask(__name__)
        app.register_blueprint(mc_routes.bp)
        res = app.test_client().get(f"/api/mc/{self.radio}/messages")
        self.assertEqual(res.status_code, 200)
        api_row = next(r for r in res.get_json()["messages"]
                       if r["id"] == "mc-om-p-old-row")
        self.assertEqual(api_row["path"], PATH4)
        self.assertEqual(api_row["path_len"], 4)
        self.assertEqual(api_row["rx_confidence"], "high")

        # The DB row itself still carries the old primary fields.
        stored = next(r for r in db.load_mc_messages(self.radio)
                      if r["id"] == "mc-om-p-old-row")
        self.assertEqual(stored["path"], PATH1_BALCONY)
        self.assertEqual(stored["rx_confidence"], "medium")


class LiveThreeCopyFlowTests(unittest.TestCase):
    """End-to-end live shape: 4-hop high RX + DM, then two 1-hop RX in window."""

    class _FakeMc:
        def __init__(self):
            self.handlers = {}

        def subscribe(self, event_type, fn):
            self.handlers[event_type] = fn

    class _Event:
        def __init__(self, payload):
            self.payload = payload

    def setUp(self):
        mesh_mc._mc_recent_messages.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_channel_hashes.clear()
        with mesh_mc.mc_connections_lock:
            mesh_mc.mc_connections.pop(RADIO, None)
        self.pushed = []
        self.fake = self._FakeMc()
        mesh_mc._subscribe_mc_events(self.fake, RADIO, "TEST")

    def tearDown(self):
        mesh_mc._mc_recent_messages.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_channel_hashes.clear()

    def _dispatch_rx(self, rx):
        with mock.patch.object(mesh_mc, "push_to_sse",
                               side_effect=lambda m: self.pushed.append(m)), \
             mock.patch.object(mesh_mc, "lora_log"), \
             mock.patch.object(mesh_mc, "_mc_passive_collection_enabled", return_value=False), \
             mock.patch.object(mesh_mc, "_mc_handle_heard_repeat", return_value=None):
            self.fake.handlers[mesh_mc.EventType.RX_LOG_DATA](self._Event(rx))

    def _dispatch_dm(self):
        payload = {
            "pubkey_prefix": "ab" * 6,
            "path_len": 4,
            "path_hash_mode": 0,
            "txt_type": 0,
            "sender_timestamp": int(time.time()),
            "text": "hello",
            "time": int(time.time()),
            "snr": 4.0,
            "rssi": -95,
        }
        with mock.patch.object(mesh_mc, "push_to_sse",
                               side_effect=lambda m: self.pushed.append(m)), \
             mock.patch.object(mesh_mc, "save_mc_message"), \
             mock.patch.object(mesh_mc, "publish_inbound_message"), \
             mock.patch.object(mesh_mc, "lora_log"), \
             mock.patch.object(mesh_mc, "_invoke_mc_bot"):
            self.fake.handlers[mesh_mc.EventType.CONTACT_MSG_RECV](self._Event(payload))

    def test_live_flow_keeps_4hop_high_and_drops_both_1hop_copies(self):
        now = time.time()
        real_rx = _rx(PATH4, 4, rssi=-95, snr=4.0, stored_at=now,
                      pkt_payload=b"real-si-sta-pro-dm", pkt_hash=12345)
        self._dispatch_rx(real_rx)
        self._dispatch_dm()
        for path, payload, h in ((PATH1_BALCONY, b"foreign-one", 111),
                                 ("beef", b"foreign-two", 222)):
            self._dispatch_rx(
                _rx(path, 1, path_hash_size=2, rssi=-50, snr=13.25,
                    stored_at=time.time(), pkt_payload=payload, pkt_hash=h)
            )
        msgs = [p for p in self.pushed
                if isinstance(p, dict) and p.get("type") == "mc_message"]
        self.assertEqual(len(msgs), 1, "rejected copies must not push an update")
        msg = msgs[0]
        self.assertEqual(msg["path"], PATH4)
        self.assertEqual(msg["path_len"], 4)
        self.assertEqual(msg["rx_confidence"], "high")
        self.assertEqual(len(msg.get("rx_copies") or []), 1)


class ArmedTests(unittest.TestCase):
    """Armed: the tests fail if the two OM-P rules are reverted."""

    def setUp(self):
        mesh_mc._mc_recent_messages.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_channel_hashes.clear()

    def tearDown(self):
        mesh_mc._mc_recent_messages.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_channel_hashes.clear()

    @staticmethod
    def _ranking_errors(best_fn, copies):
        primary = best_fn(copies)
        if not primary:
            return ["got no primary, want the 4-hop high copy"]
        if primary.get("path_len") == 1 and primary.get("confidence") == "medium":
            return ["1-hop medium copy beat the 4-hop high copy"]
        if primary.get("path_len") != 4 or primary.get("confidence") != "high":
            return [f"got path_len={primary.get('path_len')} confidence={primary.get('confidence')!r}, "
                    "want 4-hop high"]
        return []

    def test_arm_path_length_first_ranking_fails(self):
        copies = _live_three_copies()
        good = self._ranking_errors(mesh_mc._best_rx_copy, copies)
        self.assertEqual(good, [])

        needle = (
            "    return sorted(copies, key=lambda c: (\n"
            "        _copy_confidence_rank(c),\n"
            "        _copy_path_len_rank(c),\n"
            "        -_copy_rssi_rank(c),\n"
            "        _copy_first_seen_rank(c),\n"
            "    ))[0]\n"
        )
        replacement = (
            "    return sorted(copies, key=lambda c: (\n"
            "        _copy_path_len_rank(c),\n"
            "        -_copy_rssi_rank(c),\n"
            "        _copy_first_seen_rank(c),\n"
            "    ))[0]\n"
        )
        ns = _mutated_mesh_mc(needle, replacement)
        bad = self._ranking_errors(ns["_best_rx_copy"], copies)
        self.assertEqual(
            bad, ["1-hop medium copy beat the 4-hop high copy"],
            f"ARM: path-length-first ranking must FAIL with got/want, got {bad!r}",
        )

    def _foreign_case(self, payload_data):
        now = time.time()
        msg = {"id": "m-arm", "subtype": "dm", "sent": False,
               "from_id": "ab" * 8, "rx_copies": []}
        primary_kw = {"pkt_payload": b"real-packet"} if payload_data else {}
        foreign_kw = {"pkt_payload": b"foreign-packet"} if payload_data else {}
        primary = mesh_mc._rx_copy_from_entry(
            msg, _rx(PATH4, 4, stored_at=now, **primary_kw)
        )
        primary["confidence"] = "high"
        mesh_mc._apply_rx_copies_to_message(msg, [primary])
        foreign_rx = _rx(PATH1_BALCONY, 1, path_hash_size=2, rssi=-50, snr=13.25,
                         stored_at=now + 0.2, **foreign_kw)
        return msg, foreign_rx

    @staticmethod
    def _foreign_errors(msg):
        copies = msg.get("rx_copies") or []
        if len(copies) != 1 or any(str(c.get("path")) == PATH1_BALCONY for c in copies):
            return [f"foreign copy attached: got {len(copies)} copies, want 1"]
        return []

    def _enrich_in_ns(self, ns, msg, rx_foreign):
        ns["_mc_recent_messages"] = {
            RADIO: [{"stored_at": time.time(), "message": msg}],
        }
        ns["update_mc_message_rx"] = lambda *a, **k: 1
        ns["push_to_sse"] = lambda *a, **k: None
        ns["_enrich_recent_message_from_rx"](RADIO, rx_foreign, "ARM")
        return self._foreign_errors(msg)

    def test_arm_dropping_payload_consistency_rule_fails(self):
        for payload_data in (True, False):
            with self.subTest(payload_data=payload_data):
                msg, foreign_rx = self._foreign_case(payload_data)
                with mock.patch.object(mesh_mc, "update_mc_message_rx") as upd, \
                     mock.patch.object(mesh_mc, "push_to_sse"):
                    mesh_mc._enrich_recent_message_from_rx(RADIO, foreign_rx, "ARM")
                good = self._foreign_errors(msg)
                self.assertEqual(good, [])
                self.assertFalse(upd.called)

                needle = (
                    "    existing = [c for c in (existing_copies or []) if c]\n"
                    "    if not candidate:\n"
                    "        return False, False\n"
                )
                ns = _mutated_mesh_mc(
                    needle,
                    "    return True, False  # ARM: consistency/payload rule dropped\n",
                )
                bad = self._enrich_in_ns(ns, msg, foreign_rx)
                self.assertEqual(
                    bad, ["foreign copy attached: got 2 copies, want 1"],
                    f"ARM: dropping the rule must FAIL with got/want, got {bad!r}",
                )


if __name__ == "__main__":
    unittest.main()
