"""S555: a known MeshCore contact takes the name from a newer advert (ON+MC).

Filip (S555, proven on the air): a Tanmatsu renamed itself, saved the new name,
restarted and adverted. Full OM (MC radio ERA-3, a TCP companion) kept showing
the OLD contact name. Removing the contact and waiting for the next advert made
OM show the NEW name.

Root cause pinned here: the companion's ADVERTISEMENT push (0x80) carries only
the 32-byte public key, so `on_advert` merged the sparse push into the cached
contact and kept its old `adv_name`. The advert's signed name and timestamp are
already parsed by the meshcore library from the RX-log ADVERT payload
(`adv_key`, `adv_timestamp`, `adv_name`), but OM only kept the path copies and
never applied the name. The full-contact push 0x8A (`NEW_CONTACT`) does carry
`adv_name` + `last_advert`; that path must use the same newer-timestamp guard
so an older/replayed advert cannot roll a newer name back.

Rules pinned by this file:
  * only an advert whose Ed25519 signature verifies (pub_key || timestamp ||
    app_data, per MeshCore firmware) may carry a name or timestamp into the
    contact store; RX_LOG_DATA includes forged adverts the radio rejected;
  * a newer verified advert (RX-log ADVERT + ADVERTISEMENT push) changes the
    known contact's name in runtime state, live copy and OM's archive, and the
    mc_node SSE carries the new long_name;
  * an older-timestamp/replayed advert does NOT overwrite it;
  * an empty/blank/invalid advert name does NOT overwrite a good name;
  * the RX-log advert path matches a contact by the full 32-byte key only;
  * a verified advert timestamp >1 h in the future applies the name but stores
    adv_name_ts capped at OM's current time, so a future clock cannot lock the
    node's own later (correct) advert out;
  * the user's own Note alias (`mc_notes`, operator data) is never touched;
  * the 0x8A NEW_CONTACT push applies the same timestamp/empty rules;
  * on_advert without an RX-log record still works and changes no name;
  * a later radio contact refresh with the stale radio table name cannot undo
    the newer advert name.

No real-air MeshCore advert fixture exists in this repo or the installed
library, so the adverts here are constructed and signed with freshly generated
Ed25519 keys in the test. The wire layout and signed byte range match upstream
MeshCore src/Mesh.cpp (Mesh::createAdvert / Mesh::onRecvPacket).
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa
from meshcore import EventType

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s555-")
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
from state import mc_connections, mc_connections_lock  # noqa: E402

RADIO = "s555_mc_radio"
# Freshly generated Ed25519 identities (no real-air advert capture available).
_KEY_OBJ = ECC.generate(curve="Ed25519")
OTHER_KEY_OBJ = ECC.generate(curve="Ed25519")
KEY = _KEY_OBJ.public_key().export_key(format="raw").hex()
OTHER_KEY = OTHER_KEY_OBJ.public_key().export_key(format="raw").hex()


class _FakeMc:
    """Just enough of MeshCore for _subscribe_mc_events: it only subscribes."""

    def __init__(self):
        self.handlers = {}

    def subscribe(self, event_type, fn):
        self.handlers[event_type] = fn


class _Event:
    def __init__(self, payload):
        self.payload = payload


class McAdvertNameTests(unittest.TestCase):
    def setUp(self):
        mesh_mc.DATA_DIR = str(_DATA_DIR)
        mesh_mc.MC_CONTACT_ARCHIVE_PATH = str(_DATA_DIR / "mc_contacts_archive.json")
        mesh_mc._mc_contact_archive_cache = None
        mesh_mc._mc_advert_heard.clear()
        mesh_mc._mc_advert_waiting.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_advert_reject_logged.clear()
        archive = Path(mesh_mc.MC_CONTACT_ARCHIVE_PATH)
        if archive.exists():
            archive.unlink()
        with mc_connections_lock:
            mc_connections.clear()
        self.mc = _FakeMc()
        mesh_mc._subscribe_mc_events(self.mc, RADIO, "ERA-3")

    def tearDown(self):
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_advert_heard.clear()
        mesh_mc._mc_advert_waiting.clear()
        mesh_mc._mc_recent_rx_logs.clear()
        mesh_mc._mc_advert_reject_logged.clear()

    @contextmanager
    def _quiet_events(self, pushed):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(mesh_mc, "push_to_sse", side_effect=pushed.append))
            stack.enter_context(mock.patch.object(mesh_mc, "lora_log"))
            stack.enter_context(mock.patch.object(mesh_mc, "_mc_passive_collection_enabled", return_value=False))
            stack.enter_context(mock.patch.object(mesh_mc, "_ensure_rx_obs_flusher"))
            stack.enter_context(mock.patch.object(mesh_mc, "_enrich_recent_message_from_rx"))
            yield

    def _seed_contact(self, name="OldName", last_advert=1000):
        contact = {
            "public_key": KEY,
            "adv_name": name,
            "type": 1,
            "last_advert": last_advert,
            "out_path_len": -1,
            "out_path": "",
            "path_manual": False,
            "always_flood": False,
        }
        mesh_mc._mc_archive_merge_contacts(RADIO, {KEY: dict(contact)})
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "status": "connected",
                "name": "ERA-3",
                "contacts": {KEY: dict(contact)},
                "live_contacts": {KEY: dict(contact)},
            }

    @staticmethod
    def _advert_payload(key_obj, adv_ts, adv_name, pub_override=None):
        """Build one MeshCore ADVERT packet payload and its Ed25519 signature.

        Wire layout (upstream MeshCore src/Mesh.cpp + meshcore_parser.py):
          pub_key(32) || timestamp(4 LE) || signature(64) || app_data
        Signature covers pub_key || timestamp || app_data
        (MeshCore src/Mesh.cpp Mesh::createAdvert / Mesh::onRecvPacket).
        """
        pub = (pub_override if pub_override is not None
               else key_obj.public_key().export_key(format="raw"))
        app = bytearray([1])  # ADV_TYPE_CHAT
        if adv_name:
            app[0] |= 0x80  # ADV_NAME_MASK
            app += adv_name.encode("utf-8")
        app = bytes(app[:32])  # MAX_ADVERT_DATA_SIZE
        ts_raw = int(adv_ts).to_bytes(4, "little", signed=False)
        sig = eddsa.new(key_obj, "rfc8032").sign(pub + ts_raw + app)
        return pub + ts_raw + sig + app, sig

    @classmethod
    def _adv_rx(cls, adv_ts, adv_name, key_obj=None, payload=None, adv_key=None):
        # As meshcore_parser.py emits RX_LOG_DATA for payload_type 0x04 ADVERT.
        if payload is None:
            payload, _sig = cls._advert_payload(key_obj or _KEY_OBJ, adv_ts, adv_name)
        return {
            "payload_typename": "ADVERT",
            "route_typename": "FLOOD",
            "path": "",
            "path_len": 0,
            "path_hash_size": 2,
            "rssi": -100,
            "snr": 7.5,
            "adv_key": adv_key if adv_key is not None else payload[:32].hex(),
            "adv_timestamp": adv_ts,
            "adv_name": adv_name,
            "signature": payload[36:100].hex(),
            "pkt_payload": payload,
        }

    def _drive_advert(self, adv_ts, adv_name, push=True, **kwargs):
        """Real library order: RX-log advert copy first, then ADVERTISEMENT push."""
        rx = self._adv_rx(adv_ts, adv_name, **kwargs)
        self.mc.handlers[EventType.RX_LOG_DATA](_Event(rx))
        if push:
            self.mc.handlers[EventType.ADVERTISEMENT](_Event({"public_key": rx["adv_key"]}))

    def _names(self):
        with mc_connections_lock:
            state = mc_connections[RADIO]
            contacts = dict(state["contacts"])
            live = dict(state["live_contacts"])
        archive = mesh_mc.get_mc_contact_archive(RADIO)
        return {
            "contacts": contacts[KEY].get("adv_name"),
            "live": live[KEY].get("adv_name"),
            "archive": archive[KEY].get("adv_name"),
        }

    @staticmethod
    def _last_mc_node(pushed):
        nodes = [p for p in pushed if isinstance(p, dict) and p.get("type") == "mc_node"]
        return nodes[-1] if nodes else None

    def test_newer_advert_updates_known_contact_name(self):
        self._seed_contact("OldName", last_advert=1000)
        pushed = []
        with self._quiet_events(pushed):
            self._drive_advert(2000, "NewName")

        self.assertEqual(self._names(), {
            "contacts": "NewName", "live": "NewName", "archive": "NewName",
        })
        node = self._last_mc_node(pushed)
        self.assertIsNotNone(node, "an advert must push the updated contact over SSE")
        self.assertEqual(node.get("long_name"), "NewName")

    def test_older_replayed_advert_does_not_overwrite_newer_name(self):
        self._seed_contact("OldName", last_advert=1000)
        pushed = []
        with self._quiet_events(pushed):
            self._drive_advert(2000, "NewName")
            self._drive_advert(1500, "Older")

        self.assertEqual(self._names(), {
            "contacts": "NewName", "live": "NewName", "archive": "NewName",
        })
        node = self._last_mc_node(pushed)
        self.assertEqual(node.get("long_name"), "NewName")

    def test_empty_or_invalid_advert_name_is_ignored(self):
        self._seed_contact("OldName", last_advert=1000)
        pushed = []
        with self._quiet_events(pushed):
            self._drive_advert(2000, "NewName")
            self._drive_advert(2500, "")
            self._drive_advert(2600, "   \x00\x01  ")

        self.assertEqual(self._names(), {
            "contacts": "NewName", "live": "NewName", "archive": "NewName",
        })

    def test_user_alias_note_is_never_overwritten_by_an_advert(self):
        self._seed_contact("OldName", last_advert=1000)
        prefs_path = _DATA_DIR / "prefs_s555_alias.db"
        pushed = []
        with mock.patch.object(db, "PREFS_DB_PATH", str(prefs_path)):
            db.init_prefs_db()
            db.set_mc_note(KEY, json.dumps({"alias": "Filip's alias", "note": "keep me"}))
            with self._quiet_events(pushed):
                self._drive_advert(2000, "NewName")
            note = json.loads(db.get_mc_note(KEY))

        self.assertEqual(note.get("alias"), "Filip's alias",
                         "an advert must never replace the operator's alias note")
        self.assertEqual(note.get("note"), "keep me")
        self.assertEqual(self._names()["contacts"], "NewName")

    def test_new_contact_push_uses_the_same_newer_timestamp_guard(self):
        self._seed_contact("OldName", last_advert=1000)
        pushed = []
        base = {
            "public_key": KEY, "type": 2, "out_path_len": -1, "out_path": "",
            "adv_lat": 46.0, "adv_lon": 14.0, "lastmod": 1,
        }
        with self._quiet_events(pushed):
            self.mc.handlers[EventType.NEW_CONTACT](_Event({
                **base, "adv_name": "PushName", "last_advert": 2000,
            }))
        self.assertEqual(self._names(), {
            "contacts": "PushName", "live": "PushName", "archive": "PushName",
        })

        with self._quiet_events(pushed):
            self.mc.handlers[EventType.NEW_CONTACT](_Event({
                **base, "adv_name": "OlderPush", "last_advert": 1500,
            }))
            self.mc.handlers[EventType.NEW_CONTACT](_Event({
                **base, "adv_name": "", "last_advert": 3000,
            }))
        self.assertEqual(self._names(), {
            "contacts": "PushName", "live": "PushName", "archive": "PushName",
        })

    def test_radio_contact_refresh_cannot_revert_the_newer_advert_name(self):
        self._seed_contact("OldName", last_advert=1000)
        pushed = []
        with self._quiet_events(pushed):
            self._drive_advert(2000, "NewName")

        class FakeCommands:
            async def get_contacts(self):
                return SimpleNamespace(type=EventType.CONTACTS, payload={
                    KEY: {
                        "public_key": KEY,
                        "adv_name": "OldName",
                        "type": 1,
                        "last_advert": 1000,
                        "out_path_len": -1,
                    },
                })

        fake = SimpleNamespace(commands=FakeCommands())
        with mock.patch.object(mesh_mc, "_get_mc", return_value=(fake, {})):
            asyncio.run(mesh_mc._get_contacts_async(RADIO))

        with mc_connections_lock:
            merged = dict(mc_connections[RADIO]["contacts"])[KEY]
        archive = mesh_mc.get_mc_contact_archive(RADIO)
        self.assertEqual(merged.get("adv_name"), "NewName",
                         "a stale radio contact read must not undo a newer advert name")
        self.assertEqual(archive[KEY].get("adv_name"), "NewName")

    def test_valid_signature_advert_applies_name(self):
        self._seed_contact("OldName", last_advert=1000)
        payload, sig = self._advert_payload(_KEY_OBJ, 2000, "SignedName")
        # The test key is freshly generated; this is not a real-air capture.
        self.assertEqual(len(payload), 32 + 4 + 64 + 1 + len("SignedName"))
        self.assertEqual(len(sig), 64)
        pushed = []
        with self._quiet_events(pushed):
            self._drive_advert(2000, "SignedName", payload=payload)
        self.assertEqual(self._names(), {
            "contacts": "SignedName", "live": "SignedName", "archive": "SignedName",
        })

    def test_same_packet_with_one_name_byte_changed_is_rejected(self):
        self._seed_contact("OldName", last_advert=1000)
        payload, _sig = self._advert_payload(_KEY_OBJ, 2000, "TrustedName")
        tampered = bytearray(payload)
        tampered[-1] ^= 0x01  # one byte of the signed app_data/name
        tampered = bytes(tampered)
        tampered_name = mesh_mc._mc_advert_name_from_app_data(tampered[100:])
        self.assertNotEqual(tampered_name, "TrustedName")
        pushed = []
        with self._quiet_events(pushed):
            self._drive_advert(2000, tampered_name, payload=tampered)
        self.assertEqual(self._names(), {
            "contacts": "OldName", "live": "OldName", "archive": "OldName",
        })
        with mc_connections_lock:
            contact = dict(mc_connections[RADIO]["contacts"][KEY])
        self.assertNotIn("adv_name_ts", contact)
        self.assertEqual(contact.get("last_advert"), 1000)
        rec = mesh_mc._advert_heard_for(RADIO, KEY)
        self.assertFalse(rec.get("adv_verified"))
        self.assertNotIn("adv_name", rec)

    def test_valid_packet_with_another_keys_pubkey_is_rejected(self):
        self._seed_contact("OldName", last_advert=1000)
        # A validly signed advert for OTHER_KEY, with its embedded pub_key
        # swapped to the victim's KEY (without re-signing). The signature is
        # over OTHER_KEY, so verification against the packet's KEY must fail.
        other_payload, _sig = self._advert_payload(OTHER_KEY_OBJ, 2000, "Spoofed")
        forged = bytes.fromhex(KEY) + other_payload[32:]
        pushed = []
        with self._quiet_events(pushed):
            self._drive_advert(2000, "Spoofed", payload=forged, adv_key=KEY)
        self.assertEqual(self._names(), {
            "contacts": "OldName", "live": "OldName", "archive": "OldName",
        })
        with mc_connections_lock:
            contact = dict(mc_connections[RADIO]["contacts"][KEY])
        self.assertNotIn("adv_name_ts", contact)

    def test_rx_log_advert_matches_full_key_only_not_prefix_stub(self):
        stub = KEY[:12]
        old = {
            "public_key": stub, "adv_name": "StubName", "type": 1,
            "last_advert": 1000, "out_path_len": -1, "out_path": "",
        }
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "status": "connected", "name": "ERA-3",
                "contacts": {stub: dict(old)},
                "live_contacts": {stub: dict(old)},
            }
        pushed = []
        with self._quiet_events(pushed):
            self._drive_advert(2000, "NewName", push=False)
        with mc_connections_lock:
            contacts = dict(mc_connections[RADIO]["contacts"])
        self.assertIn(stub, contacts)
        self.assertNotIn(KEY, contacts)
        self.assertEqual(contacts[stub].get("adv_name"), "StubName",
                         "a full-key advert must not match a short prefix stub")
        snap, changed = mesh_mc._mc_update_known_contact_advert(
            RADIO, KEY, "NewName", 2000)
        self.assertIsNone(snap)
        self.assertFalse(changed)
        # A short key passed to the advert path must not match a full key either.
        snap, changed = mesh_mc._mc_update_known_contact_advert(
            RADIO, stub, "NewName", 2000)
        self.assertIsNone(snap)
        self.assertFalse(changed)

    def test_future_timestamp_caps_version_and_does_not_lock_out_correct_advert(self):
        now = 1_800_000_000
        far_future = now + 10 * 86400
        self._seed_contact("OldName", last_advert=1000)
        pushed = []
        with mock.patch.object(mesh_mc.time, "time", return_value=float(now)):
            with self._quiet_events(pushed):
                self._drive_advert(far_future, "FutureName")
            with mc_connections_lock:
                contact = dict(mc_connections[RADIO]["contacts"][KEY])
        self.assertEqual(self._names()["contacts"], "FutureName",
                         "a verified far-future advert still updates the name")
        self.assertEqual(contact.get("adv_name_ts"), now,
                         "stored adv_name_ts is capped at OM's current time")

        # The node's clock is fixed later; its correct advert must not be locked out.
        with mock.patch.object(mesh_mc.time, "time", return_value=float(now)):
            with self._quiet_events(pushed):
                self._drive_advert(now + 60, "CorrectName")
            with mc_connections_lock:
                fixed = dict(mc_connections[RADIO]["contacts"][KEY])
        self.assertEqual(self._names()["contacts"], "CorrectName")
        self.assertEqual(fixed.get("adv_name_ts"), now + 60)

    def test_future_timestamp_within_one_hour_keeps_exact_version(self):
        now = 1_800_000_000
        self._seed_contact("OldName", last_advert=1000)
        with mock.patch.object(mesh_mc.time, "time", return_value=float(now)):
            with self._quiet_events([]):
                self._drive_advert(now + 1800, "SoonName")
            with mc_connections_lock:
                contact = dict(mc_connections[RADIO]["contacts"][KEY])
        self.assertEqual(contact.get("adv_name"), "SoonName")
        self.assertEqual(contact.get("adv_name_ts"), now + 1800)

    def test_on_advert_without_rx_record_keeps_name_and_does_not_crash(self):
        self._seed_contact("KeepName", last_advert=1000)
        pushed = []
        with self._quiet_events(pushed):
            self.mc.handlers[EventType.ADVERTISEMENT](_Event({"public_key": KEY}))
        self.assertEqual(self._names(), {
            "contacts": "KeepName", "live": "KeepName", "archive": "KeepName",
        })
        node = self._last_mc_node(pushed)
        self.assertIsNotNone(node)
        self.assertEqual(node.get("long_name"), "KeepName")

    def test_rejected_advert_is_logged_once_per_key_rate_limited(self):
        self._seed_contact("OldName", last_advert=1000)
        payload, _sig = self._advert_payload(_KEY_OBJ, 2000, "TrustedName")
        tampered = bytearray(payload)
        tampered[-1] ^= 0x01
        tampered = bytes(tampered)
        rx = self._adv_rx(2000, "TrustedNamf", payload=tampered)
        with mock.patch.object(mesh_mc.log, "warning") as warn:
            with self._quiet_events([]):
                for _ in range(3):
                    self.mc.handlers[EventType.RX_LOG_DATA](_Event(dict(rx)))
        lines = [
            c.args[0] for c in warn.call_args_list
            if c.args and "rejected advert" in str(c.args[0])
        ]
        self.assertEqual(len(lines), 1,
                         "repeated rejected adverts for one key must be rate-limited")
        self.assertIn(KEY, str(lines[0]))
        self.assertNotIn(tampered.hex(), str(lines[0]),
                         "the rejected-advert log must never include the whole packet")


if __name__ == "__main__":
    unittest.main()
