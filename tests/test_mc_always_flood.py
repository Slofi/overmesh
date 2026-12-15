"""Per-contact Always flood in the MC path editor (S543 OM-M).

The flag is OM-owned (mc_contacts_archive.json), keyed by radio + full public
key, and is never written into the radio contact. It reuses the existing
force-flood reset_path mechanism, so a flagged contact floods on every DM and
status ping even when the radio-wide switch is off.
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-always-flood-")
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

RADIO = "mc_node_always_flood"
KEY = "aa" * 32
HOP_KEY = "bb" * 32


def _event(type_name, payload=None):
    return SimpleNamespace(type=getattr(mesh_mc.EventType, type_name), payload=payload or {})


class FakeCommands:
    def __init__(self, reset_result=None):
        self.calls = []
        self.reset_keys = []
        self.sent_contacts = []
        self.changed_paths = []
        self._reset_result = reset_result or _event("OK")
        self.dispatcher = None

    async def reset_path(self, key):
        self.reset_keys.append(key)
        self.calls.append(("reset_path", key))
        return self._reset_result

    async def send_msg(self, contact, text):
        self.calls.append(("send_msg", dict(contact)))
        self.sent_contacts.append(dict(contact))
        return SimpleNamespace(type=SimpleNamespace(name="MSG_SENT"))

    async def send(self, data, expect):
        self.calls.append(("send", data))
        # Firmware that does not implement legacy CMD 27; the ping falls back
        # to the binary request, exactly like the live radio path.
        return _event("ERROR", {"error_code": 2, "code_string": "ERR_CODE_NOT_FOUND"})

    async def req_status_sync(self, contact):
        self.calls.append(("req_status_sync", dict(contact)))
        return {"pubkey_pre": KEY[:12], "last_rssi": -80, "last_snr": 5.0}

    async def get_path_hash_mode(self):
        return 2

    async def change_contact_path(self, contact, path, path_hash_mode=None):
        self.changed_paths.append(path)
        self.calls.append(("change_contact_path", path))
        return _event("OK")

    async def get_contacts(self):
        self.calls.append(("get_contacts", None))
        return _event("CONTACTS", {
            KEY: {
                "public_key": KEY,
                "adv_name": "Krvavec",
                "type": 1,
                "out_path_len": 2,
                "out_path": "aabb",
                "path_manual": False,
                "always_flood": False,
            },
            HOP_KEY: {
                "public_key": HOP_KEY,
                "adv_name": "Repeater",
                "type": 2,
                "out_path_len": -1,
                "out_path": "",
            },
        })


class AlwaysFloodTests(unittest.TestCase):
    def setUp(self):
        mesh_mc.DATA_DIR = str(_DATA_DIR)
        mesh_mc.MC_CONTACT_ARCHIVE_PATH = str(_DATA_DIR / "mc_contacts_archive.json")
        mesh_mc._mc_contact_archive_cache = None
        mesh_mc._mc_legacy_statusreq_unsupported.clear()
        archive_path = _DATA_DIR / "mc_contacts_archive.json"
        if archive_path.exists():
            archive_path.unlink()
        with mc_connections_lock:
            mc_connections.clear()
        self._orig_mc_nodes = list(CONFIG.get("mc_nodes", []))
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "Test radio", "force_flood": False}]
        self.app = Flask(__name__)
        self.app.register_blueprint(mc_routes.bp)
        self.client = self.app.test_client()

    def tearDown(self):
        CONFIG["mc_nodes"] = list(self._orig_mc_nodes)
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_legacy_statusreq_unsupported.clear()

    def _contact(self, *, always_flood=False, path_manual=False,
                 out_path_len=2, out_path="aabb"):
        return {
            "public_key": KEY,
            "adv_name": "Krvavec",
            "type": 1,
            "out_path_len": out_path_len,
            "out_path": out_path,
            "path_manual": path_manual,
            "always_flood": always_flood,
        }

    def _seed(self, fake=None, **contact_kw):
        fake = fake or FakeCommands()
        contact = self._contact(**contact_kw)
        hop = {"public_key": HOP_KEY, "adv_name": "Repeater", "type": 2,
               "out_path_len": -1, "out_path": ""}
        mesh_mc._mc_archive_merge_contacts(RADIO, {
            KEY: dict(contact),
            HOP_KEY: dict(hop),
        })
        with mc_connections_lock:
            mc_connections[RADIO] = {
                "name": "Test radio",
                "status": "connected",
                "mc": SimpleNamespace(commands=fake),
                "contacts": {KEY: dict(contact), HOP_KEY: dict(hop)},
                "live_contacts": {KEY: dict(contact), HOP_KEY: dict(hop)},
            }
        return fake

    def _post_always_flood(self, enabled, contact_id=KEY[:12]):
        with mock.patch.object(mesh_mc, "run_mc",
                               side_effect=lambda coro, timeout=10: asyncio.run(coro)):
            return self.client.post(
                f"/api/mc/{RADIO}/contacts/{contact_id}/always_flood",
                json={"always_flood": enabled},
            )

    def _post_route(self, hops, clear=False):
        with mock.patch.object(mesh_mc, "run_mc",
                               side_effect=lambda coro, timeout=10: asyncio.run(coro)):
            return self.client.post(
                f"/api/mc/{RADIO}/contacts/{KEY[:12]}/route",
                json={"clear": clear, "hops": hops, "path_hash_mode": 2},
            )

    # -- persistence -----------------------------------------------------

    def test_flag_persists_across_reload_and_is_not_sent_to_radio(self):
        fake = self._seed()
        res = self._post_always_flood(True)
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body["contact"]["always_flood"])
        self.assertFalse(fake.changed_paths, "the flag must not be written to the radio contact")

        # Reload OM state from disk: drop the cache and runtime state, then read
        # the contacts API from the archive alone.
        mesh_mc._mc_contact_archive_cache = None
        with mc_connections_lock:
            mc_connections.clear()
        res2 = self.client.get(f"/api/mc/{RADIO}/contacts")
        self.assertEqual(res2.status_code, 200)
        rows = {row["full_key"]: row for row in res2.get_json()["contacts"]}
        self.assertIn(KEY, rows)
        self.assertTrue(rows[KEY]["always_flood"], "always_flood must survive an OM state reload")

    # -- force-flood integration ----------------------------------------

    def test_flagged_contact_floods_dm_with_radio_switch_off(self):
        fake = self._seed(always_flood=True)
        asyncio.run(mesh_mc._send_dm_async(RADIO, KEY[:12], "hello"))
        self.assertIn(KEY, fake.reset_keys, "flagged contact not flooded")
        self.assertEqual(fake.calls[0][0], "reset_path", "reset_path must run before send_msg")
        self.assertEqual(fake.calls[1][0], "send_msg")
        self.assertEqual(fake.sent_contacts[0]["out_path_len"], -1)
        self.assertEqual(fake.sent_contacts[0]["out_path"], "")

    def test_flagged_contact_floods_ping_with_radio_switch_off(self):
        fake = self._seed(always_flood=True)
        asyncio.run(mesh_mc._req_status_async(RADIO, KEY[:12]))
        self.assertIn(KEY, fake.reset_keys, "flagged contact not flooded")
        call_names = [c[0] for c in fake.calls]
        self.assertEqual(call_names[0], "reset_path", "reset_path must run before the ping")
        self.assertIn("req_status_sync", call_names)
        status_idx = call_names.index("req_status_sync")
        reset_indexes = [i for i, name in enumerate(call_names) if name == "reset_path"]
        self.assertTrue(all(i < status_idx for i in reset_indexes),
                        "reset_path must complete before req_status_sync")

    def test_unflagged_contact_and_radio_switch_off_does_not_reset(self):
        fake = self._seed(always_flood=False)
        asyncio.run(mesh_mc._send_dm_async(RADIO, KEY[:12], "hello"))
        self.assertEqual(fake.reset_keys, [], "unflagged contact must not be reset on DM")

        fake = self._seed(fake, always_flood=False)
        asyncio.run(mesh_mc._req_status_async(RADIO, KEY[:12]))
        self.assertEqual(fake.reset_keys, [], "unflagged contact must not be reset on ping")

    def test_radio_wide_switch_still_works_as_before(self):
        self._seed(always_flood=False, path_manual=False)
        CONFIG["mc_nodes"] = [{"id": RADIO, "name": "Test radio", "force_flood": True}]
        fake = mc_connections[RADIO]["mc"].commands
        asyncio.run(mesh_mc._send_dm_async(RADIO, KEY[:12], "hello"))
        self.assertIn(KEY, fake.reset_keys, "radio-wide force_flood still floods unflagged contacts")

        # The existing protection for a manually-set path is unchanged when the
        # per-contact flag is off.
        fake2 = self._seed(always_flood=False, path_manual=True)
        asyncio.run(mesh_mc._send_dm_async(RADIO, KEY[:12], "hello"))
        self.assertEqual(fake2.reset_keys, [], "radio-wide force_flood still skips a manual path")

    # -- flag vs manual path --------------------------------------------

    def test_turning_flag_on_clears_manual_path_and_resets_once(self):
        fake = self._seed(always_flood=False, path_manual=True)
        res = self._post_always_flood(True)
        self.assertEqual(res.status_code, 200)
        contact = res.get_json()["contact"]
        self.assertTrue(contact["always_flood"])
        self.assertFalse(contact["path_manual"], "turning Always flood on must clear path_manual")
        self.assertEqual(contact["out_path_len"], -1)
        self.assertEqual(contact["out_path"], "")
        self.assertEqual(fake.reset_keys, [KEY], "the radio's stored path is reset once at toggle-on")

        with mc_connections_lock:
            for bucket in ("contacts", "live_contacts"):
                stored = mc_connections[RADIO][bucket][KEY]
                self.assertTrue(stored["always_flood"])
                self.assertFalse(stored["path_manual"])
        mesh_mc._mc_contact_archive_cache = None
        archived = mesh_mc.get_mc_contact_archive(RADIO)[KEY]
        self.assertTrue(archived["always_flood"])
        self.assertFalse(archived["path_manual"])

    def test_server_refuses_manual_path_while_flagged(self):
        fake = self._seed(always_flood=True, path_manual=False, out_path_len=-1, out_path="")
        res = self._post_route([HOP_KEY[:12]], clear=False)
        self.assertEqual(res.status_code, 400,
                         "manual path while flagged must be refused (400), "
                         f"got {res.status_code} {res.get_json()}")
        payload = res.get_json()
        self.assertIn("Always flood is on", payload.get("error", ""))
        self.assertEqual(fake.changed_paths, [], "must not write a path while flagged")

    def test_turning_flag_off_restores_no_path_but_allows_setting_one(self):
        fake = self._seed(always_flood=True, path_manual=False, out_path_len=-1, out_path="")
        fake.reset_keys.clear()
        res = self._post_always_flood(False)
        self.assertEqual(res.status_code, 200)
        contact = res.get_json()["contact"]
        self.assertFalse(contact["always_flood"])
        self.assertEqual(contact["out_path_len"], -1, "turning off restores no path")
        self.assertEqual(fake.reset_keys, [], "turning off must not reset the radio path")

        # With the flag off, a manual path is accepted again.
        res2 = self._post_route([], clear=False)
        self.assertEqual(res2.status_code, 200, res2.get_json())
        self.assertTrue(fake.changed_paths, "manual path should be written once Always flood is off")


if __name__ == "__main__":
    unittest.main()
