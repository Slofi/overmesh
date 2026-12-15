"""S543 round OM-E — the MeshCore radio's OWN node appears like the MT own node.

A MeshCore companion does not list itself among its contacts, so the own node
is built from the SELF_INFO captured at connect (name, full public key, own
lat/lon) and returned as a view row marked is_local. It is never written into
the radio, the contact archive or mc_connections state; the radio-truth
contacts=N count excludes it; cleanup/delete/route/DM/ping refuse or skip it;
a contact with the same full key is shown once; disconnected -> absent.

Armed:
  * drop the own-node injection -> FAIL "MC own node missing from Nodes"
  * count the own node as a radio contact -> FAIL
"""
import ast
import asyncio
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

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-ome-test-")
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

RADIO_ID = "era3"
FULL_KEY = "0123456789abcdef" * 4
OTHER_KEY = "fedcba9876543210" * 4
SELF_NAME = "ERA-3 Škocjan"
EXPECTED_SELF_URI = (
    "meshcore://contact/add?name=ERA-3+%C5%A0kocjan"
    f"&public_key={FULL_KEY}&type=1"
)


def _route_source(name):
    path = Path(mc_routes.__file__)
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(src, node), src
    raise AssertionError(f"{name} not found in routes/mc.py")


class McOwnNodeTests(unittest.TestCase):
    def setUp(self):
        mesh_mc.DATA_DIR = str(_DATA_DIR)
        mesh_mc.MC_CONTACT_ARCHIVE_PATH = str(_DATA_DIR / "mc_contacts_archive.json")
        mesh_mc._mc_contact_archive_cache = None
        try:
            os.unlink(mesh_mc.MC_CONTACT_ARCHIVE_PATH)
        except FileNotFoundError:
            pass
        with mc_connections_lock:
            mc_connections.clear()
        self._old_config = dict(CONFIG)
        CONFIG["mc_nodes"] = [{"id": RADIO_ID, "name": "ERA-3", "enabled": True}]
        self.app = Flask(__name__)
        self.app.register_blueprint(mc_routes.bp)
        self.client = self.app.test_client()
        self.addCleanup(self._clear)

    def _clear(self):
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc._mc_contact_archive_cache = None
        CONFIG.clear()
        CONFIG.update(self._old_config)

    def _connected(self, *, status="connected", name=SELF_NAME, public_key=FULL_KEY,
                   adv_lat=46.05, adv_lon=14.5, contacts=None, live_contacts=None):
        info = {"name": name}
        if public_key is not None:
            info["public_key"] = public_key
        if adv_lat is not None:
            info["adv_lat"] = adv_lat
        if adv_lon is not None:
            info["adv_lon"] = adv_lon
        other = {OTHER_KEY: {"adv_name": "Krvavec RPTR", "type": 2, "out_path_len": -1,
                             "last_advert": int(time.time())}}
        with mc_connections_lock:
            mc_connections[RADIO_ID] = {
                "status": status,
                "node_id": (public_key or "")[:12] if public_key else "",
                "node_info": info,
                "config": {"name": "ERA-3", "id": RADIO_ID},
                "contacts": dict(contacts if contacts is not None else other),
                "live_contacts": dict(live_contacts if live_contacts is not None else other),
            }

    def _contacts_own_row(self, payload, key=FULL_KEY):
        return [c for c in payload.get("contacts", [])
                if str(c.get("full_key", "")).lower() == key.lower()]

    def _own_node_errors(self, payload):
        rows = self._contacts_own_row(payload)
        if not rows:
            return ["MC own node missing from Nodes"]
        if len(rows) != 1:
            return [f"MC own node duplicated in Nodes: got {len(rows)}, want 1"]
        if not rows[0].get("is_local"):
            return ["MC own node not marked local: got is_local=False, want True"]
        return []

    def _contact_count_errors(self, status_res, want=1):
        if status_res.status_code != 200:
            return [f"status {status_res.status_code}, want 200"]
        payload = status_res.get_json() or {}
        radio = next((n for n in payload.get("mc_nodes", []) if n.get("id") == RADIO_ID), None)
        if radio is None:
            return ["radio missing from /api/mc/status"]
        errs = []
        if radio.get("contacts") != want:
            errs.append(
                f"MC own node counted as a contact: got contacts={radio.get('contacts')}, want {want}"
            )
        if radio.get("live_contacts") != want:
            errs.append(
                f"MC own node counted as a live contact: got {radio.get('live_contacts')}, want {want}"
            )
        return errs

    # -- own node row --------------------------------------------------------
    def test_contacts_include_own_node_marked_local_with_self_info(self):
        self._connected()
        before = int(time.time())
        res = self.client.get(f"/api/mc/{RADIO_ID}/contacts")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        payload = res.get_json()
        errors = self._own_node_errors(payload)
        self.assertEqual(errors, [], "; ".join(errors))
        own = self._contacts_own_row(payload)[0]
        self.assertEqual(own["id"], FULL_KEY[:12])
        self.assertEqual(own["full_key"], FULL_KEY)
        self.assertEqual(own["long_name"], SELF_NAME)
        self.assertEqual(own["type"], 1)
        self.assertEqual(own["network"], "mc")
        self.assertTrue(own["is_local"])
        self.assertEqual(own["latitude"], 46.05)
        self.assertEqual(own["longitude"], 14.5)
        self.assertGreaterEqual(own["last_seen_ts"], before)
        # other contacts stay ordinary remote rows
        other = next(c for c in payload["contacts"] if c["full_key"] == OTHER_KEY)
        self.assertFalse(other.get("is_local"))
        # never written into the radio state or the contact archive
        with mc_connections_lock:
            state = mc_connections[RADIO_ID]
            self.assertNotIn(FULL_KEY, state["contacts"])
            self.assertNotIn(FULL_KEY, state["live_contacts"])
        self.assertNotIn(FULL_KEY, mesh_mc.get_mc_contact_archive(RADIO_ID))

    def test_contact_count_excludes_own_node(self):
        self._connected()
        res = self.client.get("/api/mc/status")
        errors = self._contact_count_errors(res, want=1)
        self.assertEqual(errors, [], "; ".join(errors))
        radio = next(n for n in res.get_json()["mc_nodes"] if n["id"] == RADIO_ID)
        self.assertEqual(radio["public_key"], FULL_KEY)
        self.assertEqual(radio["node_name"], SELF_NAME)
        # the contact list view still includes the own row
        contacts_res = self.client.get(f"/api/mc/{RADIO_ID}/contacts")
        self.assertEqual(self._own_node_errors(contacts_res.get_json()), [])

    def test_coords_only_when_set_and_nonzero(self):
        self._connected(adv_lat=None, adv_lon=None)
        own = self._contacts_own_row(
            self.client.get(f"/api/mc/{RADIO_ID}/contacts").get_json()
        )[0]
        self.assertIsNone(own["latitude"])
        self.assertIsNone(own["longitude"])

        self._connected(adv_lat=0.0, adv_lon=14.5)
        own = self._contacts_own_row(
            self.client.get(f"/api/mc/{RADIO_ID}/contacts").get_json()
        )[0]
        self.assertIsNone(own["latitude"])
        self.assertIsNone(own["longitude"])

        self._connected(adv_lat=45.1, adv_lon=0.0)
        own = self._contacts_own_row(
            self.client.get(f"/api/mc/{RADIO_ID}/contacts").get_json()
        )[0]
        self.assertIsNone(own["latitude"])
        self.assertIsNone(own["longitude"])

    def test_disconnected_or_missing_self_key_shows_no_own_node(self):
        self._connected(status="disconnected")
        payload = self.client.get(f"/api/mc/{RADIO_ID}/contacts").get_json()
        self.assertEqual(self._contacts_own_row(payload), [],
                         "disconnected radio must show nothing new")

        self._connected(public_key=None)
        payload = self.client.get(f"/api/mc/{RADIO_ID}/contacts").get_json()
        self.assertEqual(self._contacts_own_row(payload), [],
                         "no self-info key -> no own node")

        self._connected(public_key=FULL_KEY[:12])
        payload = self.client.get(f"/api/mc/{RADIO_ID}/contacts").get_json()
        self.assertEqual(self._contacts_own_row(payload), [],
                         "a 12-hex prefix is not the full self key -> no own node")

    def test_contact_with_same_full_key_is_shown_once_as_own(self):
        with mc_connections_lock:
            mc_connections[RADIO_ID] = {
                "status": "connected",
                "node_id": FULL_KEY[:12],
                "node_info": {"name": SELF_NAME, "public_key": FULL_KEY,
                              "adv_lat": 46.05, "adv_lon": 14.5},
                "config": {"name": "ERA-3", "id": RADIO_ID},
                "contacts": {
                    FULL_KEY: {"adv_name": "Old self name", "type": 2,
                               "last_advert": int(time.time()) - 86400},
                    OTHER_KEY: {"adv_name": "Krvavec RPTR", "type": 2,
                                "last_advert": int(time.time())},
                },
                "live_contacts": {
                    FULL_KEY: {"adv_name": "Old self name", "type": 2,
                               "last_advert": int(time.time()) - 86400},
                    OTHER_KEY: {"adv_name": "Krvavec RPTR", "type": 2,
                                "last_advert": int(time.time())},
                },
            }
        payload = self.client.get(f"/api/mc/{RADIO_ID}/contacts").get_json()
        rows = self._contacts_own_row(payload)
        self.assertEqual(len(rows), 1, f"same full key must be shown once, got {len(rows)} rows")
        self.assertEqual(len(payload["contacts"]), 2)
        self.assertTrue(rows[0]["is_local"])
        self.assertEqual(rows[0]["long_name"], SELF_NAME)
        self.assertEqual(rows[0]["type"], 1)
        self.assertGreaterEqual(rows[0]["last_seen_ts"], int(time.time()) - 5)

    # -- protection: cleanup / delete / clear --------------------------------
    def test_single_delete_refuses_own_node(self):
        self._connected()
        for scope in ("all", "app", "radio"):
            res = self.client.delete(
                f"/api/mc/{RADIO_ID}/contacts/{FULL_KEY[:12]}?scope={scope}"
            )
            self.assertEqual(res.status_code, 400, f"{scope}: {res.get_data(as_text=True)}")
            self.assertIn("own node", res.get_json()["error"])
        with mc_connections_lock:
            state = mc_connections[RADIO_ID]
            self.assertIn(OTHER_KEY, state["contacts"])
            self.assertIn(OTHER_KEY, state["live_contacts"])

    def test_cleanup_preview_and_commit_skip_own_node(self):
        old = int(time.time()) - 10 * 86400
        self._connected(
            contacts={
                FULL_KEY: {"adv_name": "Self", "type": 1, "last_seen_ts": old},
                OTHER_KEY: {"adv_name": "Old Node", "type": 1, "last_seen_ts": old},
            },
            live_contacts={
                FULL_KEY: {"adv_name": "Self", "type": 1, "last_seen_ts": old},
                OTHER_KEY: {"adv_name": "Old Node", "type": 1, "last_seen_ts": old},
            },
        )
        res = self.client.post("/api/mc/contacts/cleanup/preview", json={"days": 1})
        self.assertEqual(res.status_code, 200)
        ids = [n["id"] for n in res.get_json()["nodes"]]
        self.assertNotIn(FULL_KEY[:12], ids, "cleanup preview must never list the own node")
        self.assertIn(OTHER_KEY[:12], ids)

        with mock.patch.object(mc_routes, "get_mc_ignored", return_value=set()), \
                mock.patch.object(mc_routes, "remove_mc_contact") as rm, \
                mock.patch.object(mc_routes, "remove_mc_contact_scoped") as rms:
            res = self.client.post("/api/mc/contacts/cleanup", json={"contacts": [
                {"id": FULL_KEY[:12], "radio_id": RADIO_ID},
            ]})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_json()["removed"], 0)
            rm.assert_not_called()
            rms.assert_not_called()

    def test_clear_all_contacts_keeps_own_node(self):
        self._connected(
            contacts={
                FULL_KEY: {"adv_name": "Self", "type": 1},
                OTHER_KEY: {"adv_name": "Other", "type": 1},
            },
            live_contacts={
                FULL_KEY: {"adv_name": "Self", "type": 1},
                OTHER_KEY: {"adv_name": "Other", "type": 1},
            },
        )
        removed_keys = []

        class _Cmds:
            async def remove_contact(self, key):
                removed_keys.append(key)
                return SimpleNamespace(type=SimpleNamespace(name="OK"))

        fake_mc = SimpleNamespace(commands=_Cmds())
        with mock.patch.object(mesh_mc, "_get_mc", return_value=(fake_mc, {})):
            asyncio.run(mesh_mc._clear_mc_all_contacts_async(RADIO_ID))
        self.assertEqual(removed_keys, [OTHER_KEY],
                         "clear-all must not ask the radio to remove its own node")
        with mc_connections_lock:
            state = mc_connections[RADIO_ID]
            self.assertIn(FULL_KEY, state["contacts"])
            self.assertIn(FULL_KEY, state["live_contacts"])
            self.assertNotIn(OTHER_KEY, state["contacts"])
            self.assertNotIn(OTHER_KEY, state["live_contacts"])

    # -- actions that make no sense on yourself ------------------------------
    def test_dm_ping_route_refuse_own_node(self):
        self._connected()
        res = self.client.post(
            f"/api/mc/{RADIO_ID}/send_dm",
            json={"target": FULL_KEY[:12], "text": "hello me"},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("own node", res.get_json()["error"])

        res = self.client.post(f"/api/mc/{RADIO_ID}/statusreq/{FULL_KEY[:12]}", json={})
        self.assertEqual(res.status_code, 400)
        self.assertIn("own node", res.get_json()["error"])

        res = self.client.post(
            f"/api/mc/{RADIO_ID}/contacts/{FULL_KEY[:12]}/route",
            json={"hops": []},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("own node", res.get_json()["error"])

    def test_share_on_own_node_uses_self_share(self):
        self._connected()
        res = self.client.get(f"/api/mc/{RADIO_ID}/contacts/{FULL_KEY[:12]}/share")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        data = res.get_json()
        self.assertEqual(data["uri"], EXPECTED_SELF_URI)
        self.assertTrue(data["details"]["is_local"])
        self.assertEqual(data["details"]["full_key"], FULL_KEY)
        self.assertIn("<svg", data["qr_svg"])
        # identical to OM-D's self share route
        self_share = self.client.get(f"/api/mc/{RADIO_ID}/self/share").get_json()
        self.assertEqual(data["uri"], self_share["uri"])

    def test_import_own_share_link_refused(self):
        self._connected()
        res = self.client.post(
            f"/api/mc/{RADIO_ID}/import_contact",
            json={"link": EXPECTED_SELF_URI},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("own key", res.get_json()["error"])

    # -- ARMED ---------------------------------------------------------------
    def test_arm_drop_own_node_injection_fails_missing_from_nodes(self):
        self._connected()
        # positive: the real route passes the strict checker
        good = self.client.get(f"/api/mc/{RADIO_ID}/contacts")
        self.assertEqual(self._own_node_errors(good.get_json()), [])

        fn_src, _ = _route_source("api_mc_contacts")
        needle = "    if own_contact and not own_present:\n        contacts.append(dict(own_contact))\n"
        self.assertIn(needle, fn_src, "ARM setup: own-node injection block not found")
        mutated = fn_src.replace(
            needle,
            "    if False and own_contact and not own_present:\n        contacts.append(dict(own_contact))\n",
            1,
        )
        ns = dict(mc_routes.__dict__)
        exec(compile(mutated, "<mutated_api_mc_contacts>", "exec"), ns)
        app = Flask(__name__)
        app.add_url_rule(
            "/api/mc/<radio_id>/contacts",
            view_func=ns["api_mc_contacts"],
            methods=["GET"],
        )
        bad = app.test_client().get(f"/api/mc/{RADIO_ID}/contacts")
        errors = self._own_node_errors(bad.get_json())
        self.assertTrue(errors, "dropping the injection must FAIL the own-node check")
        self.assertEqual(errors[0], "MC own node missing from Nodes",
                         f"got {errors!r}, want ['MC own node missing from Nodes']")

    def test_arm_counting_own_node_as_contact_fails(self):
        self._connected()
        # positive: the real route passes the count checker
        good = self.client.get("/api/mc/status")
        self.assertEqual(self._contact_count_errors(good, want=1), [])

        fn_src, _ = _route_source("api_mc_status")
        needle = '"contacts":   len(live_contacts),'
        self.assertIn(needle, fn_src, "ARM setup: contacts count line not found")
        mutated = fn_src.replace(needle, '"contacts":   len(live_contacts) + 1,', 1)
        ns = dict(mc_routes.__dict__)
        exec(compile(mutated, "<mutated_api_mc_status>", "exec"), ns)
        app = Flask(__name__)
        app.add_url_rule("/api/mc/status", view_func=ns["api_mc_status"], methods=["GET"])
        bad = app.test_client().get("/api/mc/status")
        errors = self._contact_count_errors(bad, want=1)
        self.assertTrue(errors, "counting the own node as a contact must FAIL")
        self.assertIn("MC own node counted as a contact", errors[0],
                      f"got {errors!r}, want a counted-as-contact failure")


if __name__ == "__main__":
    unittest.main()
