"""S543 round OM-F — import an MC contact from a "<public_key:type:name>" text.

Filip (2026-12-15) asked for contact import from a text like
"<64-hex-key:1:XX-TEST-NODE>" (all keys in this file are invented).

The bracket form is parsed into the same (name, public_key, type) as the
meshcore://contact/add link and goes through ONE import path: one own-key
check, one contact dict, one radio command (add_contact 0x09), one result
handler and one contact refresh.

Armed:
  * accept a 62-hex key -> FAIL (parser table must demand "The key must be
    64 hex characters.")
  * route the bracket form around the shared import -> FAIL (the route must
    reach the same radio-call function through the shared contact builder)
"""
import asyncio
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlencode

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-omf-test-")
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
KEY_A = "0a1b2c3d4e5f6071" * 4          # invented, 64 hex
KEY_B = "1234abcd5678ef90" * 4          # invented, 64 hex
SELF_KEY = "f0e1d2c3b4a59687" * 4       # invented, 64 hex
NAME_MAX = mesh_mc.MC_CONTACT_NAME_MAX_BYTES  # 32 bytes, firmware ContactInfo.name[32]

KEY_ERROR = "The key must be 64 hex characters."
TYPE_ERROR = "Unknown contact type."
FORMAT_ERROR = "Paste a meshcore:// link or <key:type:name>."


def _parse_errors(parse_fn, text, want_value=None, want_error=None):
    """Table checker: returns [] on pass, [got/want text] on failure."""
    try:
        got = parse_fn(text)
    except ValueError as e:
        if want_error is not None and str(e) == want_error:
            return []
        return [f"parse({text!r}): got ValueError({str(e)!r}), want {want_error or want_value!r}"]
    if want_error is not None:
        return [f"parse({text!r}): got {got!r}, want ValueError({want_error!r})"]
    if got != want_value:
        return [f"parse({text!r}): got {got!r}, want {want_value!r}"]
    return []


def _mutated_mesh_mc(old, new):
    """Compile mesh_mc.py with one source replacement, in its own namespace."""
    src = Path(mesh_mc.__file__).read_text(encoding="utf-8")
    if old not in src:
        raise AssertionError(f"ARM setup: source needle not found: {old!r}")
    mutated = src.replace(old, new, 1)
    ns = dict(mesh_mc.__dict__)
    exec(compile(mutated, "<mutated_mesh_mc>", "exec"), ns)
    return ns


class BracketParserTests(unittest.TestCase):
    def test_valid_table(self):
        long_name = "N" * 40
        cases = [
            # with < >
            (f"<{KEY_A}:1:XX-TEST-NODE>", ("XX-TEST-NODE", KEY_A, 1)),
            # without < >
            (f"{KEY_A}:1:XX-TEST-NODE", ("XX-TEST-NODE", KEY_A, 1)),
            # surrounding whitespace
            (f"   \t<{KEY_A}:2:Repeater>  \n", ("Repeater", KEY_A, 2)),
            # name with ':' and spaces (only the first two colons split)
            (f"<{KEY_A}:3:Room: north ridge>", ("Room: north ridge", KEY_A, 3)),
            # name trimmed
            (f"<{KEY_A}:4:  Sensor 42  >", ("Sensor 42", KEY_A, 4)),
            # uppercase hex stored lowercase
            (f"<{KEY_A.upper()}:1:UpperKey>", ("UpperKey", KEY_A, 1)),
            # embedded in a longer line; <b> is not a contact token
            (f"Please add <b>this</b> node <{KEY_A}:1:XX-TEST-NODE> to the radio.",
             ("XX-TEST-NODE", KEY_A, 1)),
            # embedded bare-looking text only counts inside < >
            (f"<{KEY_B}:2:Mid Name: x> trailing words", ("Mid Name: x", KEY_B, 2)),
            # cap at the firmware's 32-byte contact name field
            (f"<{KEY_A}:1:{long_name}>", ("N" * NAME_MAX, KEY_A, 1)),
            # UTF-8 cap lands on a code-point boundary (2-byte Č: 16 chars = 32 bytes)
            (f"<{KEY_A}:1:{'Č' * 20}>", ("Č" * 16, KEY_A, 1)),
        ]
        failures = []
        for text, want in cases:
            failures += _parse_errors(mesh_mc.parse_mc_contact_text, text, want_value=want)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_first_matching_bracket_in_a_line_is_used(self):
        # An invalid-looking non-contact <...> before the real token is skipped.
        line = f"<note> then <{KEY_A}:2:Real> then <{KEY_B}:1:Second>"
        got = mesh_mc.parse_mc_contact_text(line)
        self.assertEqual(got, ("Real", KEY_A, 2))

    def test_invalid_table_exact_messages(self):
        cases = [
            # wrong key length
            (f"<{KEY_A[:62]}:1:Name>", KEY_ERROR),
            (f"<{KEY_A[:63]}:1:Name>", KEY_ERROR),
            (f"<{KEY_A}aa:1:Name>", KEY_ERROR),
            # non-hex
            (f"<{'g' * 64}:1:Name>", KEY_ERROR),
            (f"<{KEY_A[:63]}z:1:Name>", KEY_ERROR),
            # type outside 1-4
            (f"<{KEY_A}:0:Name>", TYPE_ERROR),
            (f"<{KEY_A}:5:Name>", TYPE_ERROR),
            (f"<{KEY_A}:x:Name>", TYPE_ERROR),
            (f"<{KEY_A}:-1:Name>", TYPE_ERROR),
            # empty name (no contact name after the second colon)
            (f"<{KEY_A}:1:>", FORMAT_ERROR),
            (f"<{KEY_A}:1:   >", FORMAT_ERROR),
            (f"{KEY_A}:2:", FORMAT_ERROR),
            # nothing recognisable
            ("hello world", FORMAT_ERROR),
            ("", FORMAT_ERROR),
            ("   ", FORMAT_ERROR),
            ("<not-a-contact>", FORMAT_ERROR),
        ]
        failures = []
        for text, want_error in cases:
            failures += _parse_errors(mesh_mc.parse_mc_contact_text, text, want_error=want_error)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_meshcore_link_parser_unchanged(self):
        uri = (
            "meshcore://contact/add?"
            + urlencode({"name": "ERA-3 Škocjan", "public_key": KEY_A.upper(), "type": "2"})
        )
        self.assertEqual(
            mesh_mc.parse_mc_contact_link(uri),
            ("ERA-3 Škocjan", KEY_A, 2),
        )
        # Missing/invalid fields keep the exact old link messages.
        with self.assertRaises(ValueError) as cm:
            mesh_mc.parse_mc_contact_link(
                "meshcore://contact/add?name=X&public_key=" + KEY_A[:62] + "&type=1"
            )
        self.assertEqual(str(cm.exception), "public_key must be exactly 64 hex characters (32 bytes)")
        with self.assertRaises(ValueError) as cm:
            mesh_mc.parse_mc_contact_link("meshcore://contact/add?name=X&type=1")
        self.assertEqual(str(cm.exception), "Share link missing public_key parameter")
        with self.assertRaises(ValueError) as cm:
            mesh_mc.parse_mc_contact_link(f"meshcore://contact/add?public_key={KEY_A}&type=1")
        self.assertEqual(str(cm.exception), "Share link missing name parameter")


class ImportRouteTests(unittest.TestCase):
    def setUp(self):
        mesh_mc.DATA_DIR = str(_DATA_DIR)
        mesh_mc.MC_CONTACT_ARCHIVE_PATH = str(_DATA_DIR / "mc_contacts_archive.json")
        mesh_mc._mc_contact_archive_cache = None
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

    def _connected(self):
        with mc_connections_lock:
            mc_connections[RADIO_ID] = {
                "status": "connected",
                "node_id": SELF_KEY[:12],
                "node_info": {"name": "ERA-3", "public_key": SELF_KEY},
                "config": {"id": RADIO_ID, "name": "ERA-3"},
                "contacts": {},
                "live_contacts": {},
            }

    def _run_import(self, link, import_fn=None, import_globals=None):
        """POST /api/mc/<rid>/import_contact against a fake radio; record every layer."""
        self._connected()
        ok_event = SimpleNamespace(type=SimpleNamespace(name="OK"), payload=None)
        radio_calls = []
        refresh_calls = []
        shared_dict_calls = []
        import_calls = []

        class FakeCommands:
            async def add_contact(self, contact):
                radio_calls.append(("add_contact", copy.deepcopy(dict(contact))))
                return ok_event

            async def import_contact(self, card_data):
                radio_calls.append(("import_contact", bytes(card_data)))
                return ok_event

        fake_mc = SimpleNamespace(commands=FakeCommands())

        async def fake_get_contacts_async(config_id, *a, **k):
            refresh_calls.append(config_id)

        orig_dict = mesh_mc._mc_contact_import_dict
        orig_import = mesh_mc._import_contact_async

        def spy_dict(name, pubkey_hex, type_byte):
            shared_dict_calls.append((name, pubkey_hex, type_byte))
            return orig_dict(name, pubkey_hex, type_byte)

        async def spy_import(config_id, card_data=None, contact_dict=None):
            import_calls.append({
                "config_id": config_id,
                "card_data": bytes(card_data) if card_data is not None else None,
                "contact_dict": copy.deepcopy(contact_dict) if contact_dict is not None else None,
            })
            return await orig_import(config_id, card_data=card_data, contact_dict=contact_dict)

        fn = import_fn or mesh_mc.import_mc_contact
        run_mc_fake = lambda coro, timeout=15: asyncio.run(coro)  # noqa: E731
        get_mc_fake = lambda config_id: (fake_mc, {})  # noqa: E731
        if import_globals is not None:
            # A recompiled function (arm mutation) looks up its own namespace,
            # so give it the exact same radio-call fakes as the module.
            import_globals["_get_mc"] = get_mc_fake
            import_globals["run_mc"] = run_mc_fake
            import_globals["_get_contacts_async"] = fake_get_contacts_async
            import_globals["_import_contact_async"] = spy_import
            import_globals["_mc_contact_import_dict"] = spy_dict
        with mock.patch.object(mesh_mc, "_get_mc", side_effect=get_mc_fake):
            with mock.patch.object(mesh_mc, "run_mc", side_effect=run_mc_fake):
                with mock.patch.object(mesh_mc, "_get_contacts_async",
                                       side_effect=fake_get_contacts_async):
                    with mock.patch.object(mesh_mc, "_mc_contact_import_dict", side_effect=spy_dict):
                        with mock.patch.object(mesh_mc, "_import_contact_async", side_effect=spy_import):
                            if import_fn is not None:
                                with mock.patch.object(mc_routes, "import_mc_contact", fn):
                                    res = self.client.post(
                                        f"/api/mc/{RADIO_ID}/import_contact",
                                        json={"link": link},
                                    )
                            else:
                                res = self.client.post(
                                    f"/api/mc/{RADIO_ID}/import_contact",
                                    json={"link": link},
                                )
        return {
            "status": res.status_code,
            "json": res.get_json() or {},
            "radio_calls": radio_calls,
            "refresh_calls": refresh_calls,
            "shared_dict_calls": shared_dict_calls,
            "import_calls": import_calls,
            "link": link,
        }

    def _same_import_errors(self, bracket_rec, link_rec):
        """The shared-import contract: empty list = pass, got/want strings = fail."""
        errs = []
        for label, rec in (("bracket", bracket_rec), ("link", link_rec)):
            if rec["status"] != 200 or not rec["json"].get("ok"):
                errs.append(f"{label} import status: got {rec['status']} {rec['json']!r}, want 200 ok")
            if len(rec["radio_calls"]) != 1:
                errs.append(f"{label} radio calls: got {rec['radio_calls']!r}, want 1 call")
            if len(rec["shared_dict_calls"]) != 1:
                errs.append(
                    f"{label} form bypassed the shared import: shared builder calls "
                    f"got {len(rec['shared_dict_calls'])}, want 1"
                )
            if len(rec["import_calls"]) != 1:
                errs.append(f"{label} shared import calls: got {len(rec['import_calls'])}, want 1")
            if rec["refresh_calls"] != [RADIO_ID]:
                errs.append(f"{label} contact refresh: got {rec['refresh_calls']!r}, want {[RADIO_ID]!r}")
        if errs:
            return errs
        b_fn, b_contact = bracket_rec["radio_calls"][0]
        l_fn, l_contact = link_rec["radio_calls"][0]
        if b_fn != l_fn:
            errs.append(f"radio-call function: bracket got {b_fn}, want {l_fn} (same as link)")
        if b_fn != "add_contact":
            errs.append(f"radio-call function: got {b_fn}, want add_contact (0x09)")
        if b_contact != l_contact:
            errs.append(f"contact dict differs: bracket got {b_contact!r}, want {l_contact!r}")
        if bracket_rec["import_calls"] != link_rec["import_calls"]:
            errs.append(
                f"shared import call differs: bracket got {bracket_rec['import_calls']!r}, "
                f"want {link_rec['import_calls']!r}"
            )
        return errs

    def test_bracket_and_equivalent_link_reach_same_shared_import(self):
        pairs = [
            (
                f"<{KEY_A}:1:XX-TEST-NODE>",
                f"meshcore://contact/add?name=XX-TEST-NODE&public_key={KEY_A}&type=1",
                "XX-TEST-NODE",
                KEY_A,
                1,
            ),
            (
                f"  add <{KEY_B.upper()}:2:Repeater: north ridge> please  ",
                "meshcore://contact/add?"
                + urlencode({"name": "Repeater: north ridge", "public_key": KEY_B, "type": "2"}),
                "Repeater: north ridge",
                KEY_B,
                2,
            ),
        ]
        for bracket_text, link_text, want_name, want_key, want_type in pairs:
            bracket_rec = self._run_import(bracket_text)
            link_rec = self._run_import(link_text)
            errors = self._same_import_errors(bracket_rec, link_rec)
            self.assertEqual(errors, [], f"{bracket_text!r} vs {link_text!r}: " + "; ".join(errors))
            b_contact = bracket_rec["radio_calls"][0][1]
            self.assertEqual(b_contact["adv_name"], want_name)
            self.assertEqual(b_contact["public_key"], want_key)
            self.assertEqual(b_contact["type"], want_type)
            self.assertEqual(b_contact["out_path_len"], -1)
            self.assertEqual(b_contact["out_path"], "")

    def test_bracket_errors_are_plain_400_and_send_no_radio_command(self):
        cases = [
            (f"<{KEY_A[:62]}:1:Name>", KEY_ERROR),
            (f"<{'g' * 64}:1:Name>", KEY_ERROR),
            (f"<{KEY_A}:0:Name>", TYPE_ERROR),
            (f"<{KEY_A}:5:Name>", TYPE_ERROR),
            (f"<{KEY_A}:x:Name>", TYPE_ERROR),
            (f"<{KEY_A}:1:>", FORMAT_ERROR),
            ("no contact here", FORMAT_ERROR),
        ]
        for text, want_error in cases:
            rec = self._run_import(text)
            self.assertEqual(rec["status"], 400, f"{text!r}: got status {rec['status']}")
            self.assertEqual(rec["json"].get("error"), want_error,
                             f"{text!r}: got {rec['json'].get('error')!r}, want {want_error!r}")
            self.assertEqual(rec["radio_calls"], [], f"{text!r}: must not reach the radio")

    def test_bracket_own_key_refused_like_link(self):
        rec = self._run_import(f"<{SELF_KEY}:1:Me>")
        self.assertEqual(rec["status"], 400)
        self.assertIn("own key", rec["json"].get("error", ""))
        self.assertEqual(rec["radio_calls"], [])

    def test_meshcore_contact_add_form_unchanged(self):
        uri = "meshcore://contact/add?"
        uri += urlencode({"name": "ERA-3 Škocjan", "public_key": KEY_A.upper(), "type": "2"})
        rec = self._run_import(uri)
        self.assertEqual(rec["status"], 200, rec["json"])
        self.assertEqual(len(rec["radio_calls"]), 1)
        fn, contact = rec["radio_calls"][0]
        self.assertEqual(fn, "add_contact")
        self.assertEqual(contact, {
            "public_key": KEY_A,
            "type": 2,
            "flags": 0,
            "out_path": "",
            "out_path_len": -1,
            "out_path_hash_mode": 0,
            "adv_name": "ERA-3 Škocjan",
            "last_advert": 0,
            "adv_lat": 0.0,
            "adv_lon": 0.0,
        })
        self.assertEqual(rec["refresh_calls"], [RADIO_ID])

    def test_legacy_hex_blob_form_unchanged(self):
        card = bytes.fromhex("ab" * 40)  # 40 bytes >= 33
        for text in (f"meshcore://{card.hex()}", card.hex()):
            rec = self._run_import(text)
            self.assertEqual(rec["status"], 200, rec["json"])
            self.assertEqual(rec["radio_calls"], [("import_contact", card)])
            self.assertEqual(rec["refresh_calls"], [RADIO_ID])

        short = self._run_import("meshcore://abcd")
        self.assertEqual(short["status"], 400)
        self.assertEqual(short["json"].get("error"),
                         "Share link payload too short to be a valid contact card")
        self.assertEqual(short["radio_calls"], [])

    def test_meshcore_link_errors_unchanged(self):
        cases = [
            ("meshcore://contact/add?name=X&type=1", "Share link missing public_key parameter"),
            ("meshcore://contact/add?name=X&public_key=abcd&type=1",
             "public_key must be exactly 64 hex characters (32 bytes)"),
            (f"meshcore://contact/add?public_key={KEY_A}&type=1",
             "Share link missing name parameter"),
        ]
        for uri, want in cases:
            rec = self._run_import(uri)
            self.assertEqual(rec["status"], 400, uri)
            self.assertEqual(rec["json"].get("error"), want, uri)
            self.assertEqual(rec["radio_calls"], [])

    def test_route_disconnected_still_503(self):
        rec = self._run_import(f"<{KEY_A}:1:Name>")
        self.assertEqual(rec["status"], 200)
        # now disconnect and retry with the same form
        with mc_connections_lock:
            mc_connections[RADIO_ID]["status"] = "disconnected"
        res = self.client.post(
            f"/api/mc/{RADIO_ID}/import_contact",
            json={"link": f"<{KEY_A}:1:Name>"},
        )
        self.assertEqual(res.status_code, 503)

    # ── ARMED ────────────────────────────────────────────────────────────────
    def test_arm_accepting_a_62_hex_key_must_fail(self):
        def key_len_errors(parse_fn):
            try:
                got = parse_fn(f"<{KEY_A[:62]}:1:Name>")
            except ValueError as e:
                if str(e) == KEY_ERROR:
                    return []
                return [f"62-hex key message: got {str(e)!r}, want {KEY_ERROR!r}"]
            return [f"62-hex key accepted: got {got!r}, want ValueError({KEY_ERROR!r})"]

        # positive control: the real parser rejects the 62-hex key
        self.assertEqual(key_len_errors(mesh_mc.parse_mc_contact_text), [])

        # mutation: relax the key regex to accept 62-64 hex chars
        old = '_MC_CONTACT_KEY_RE = re.compile(r"[0-9a-fA-F]{64}")'
        new = '_MC_CONTACT_KEY_RE = re.compile(r"[0-9a-fA-F]{62,64}")'
        ns = _mutated_mesh_mc(old, new)
        errors = key_len_errors(ns["parse_mc_contact_text"])
        self.assertTrue(errors, "accepting a 62-hex key must FAIL the parser table")
        self.assertTrue(errors[0].startswith("62-hex key accepted"),
                        f"got {errors!r}, want a 62-hex-key acceptance failure")

    def test_arm_routing_bracket_around_shared_import_must_fail(self):
        bracket_text = f"<{KEY_A}:1:XX-TEST-NODE>"
        link_text = f"meshcore://contact/add?name=XX-TEST-NODE&public_key={KEY_A}&type=1"

        # positive control: the real route passes the shared-import checker
        good_bracket = self._run_import(bracket_text)
        good_link = self._run_import(link_text)
        self.assertEqual(self._same_import_errors(good_bracket, good_link), [])

        # mutation: the bracket branch builds its own dict and returns before
        # the shared block (a second import implementation)
        old = (
            "    else:\n"
            "        # Text form: <PUBKEY:TYPE:NAME> (optional surrounding < >)\n"
            "        name, pubkey_hex, type_byte = parse_mc_contact_text(raw)\n"
        )
        new = (
            "    else:\n"
            "        name, pubkey_hex, type_byte = parse_mc_contact_text(raw)\n"
            "        own_dict = {\n"
            "            \"public_key\": pubkey_hex, \"type\": type_byte, \"flags\": 0,\n"
            "            \"out_path\": \"\", \"out_path_len\": -1, \"out_path_hash_mode\": 0,\n"
            "            \"adv_name\": name, \"last_advert\": 0, \"adv_lat\": 0.0, \"adv_lon\": 0.0,\n"
            "        }\n"
            "        return run_mc(_import_contact_async(config_id, contact_dict=own_dict), timeout=timeout)\n"
        )
        ns = _mutated_mesh_mc(old, new)
        mutated_import = ns["import_mc_contact"]
        bad_bracket = self._run_import(bracket_text, import_fn=mutated_import,
                                       import_globals=ns)
        # the mutated bracket branch reaches the radio through its own dict,
        # never the shared contact builder
        self.assertEqual(bad_bracket["radio_calls"][0][0], "add_contact")
        errors = self._same_import_errors(bad_bracket, good_link)
        self.assertTrue(errors, "routing the bracket form around the shared import must FAIL")
        self.assertTrue(any("bypassed the shared import" in e for e in errors),
                        f"got {errors!r}, want a bypassed-shared-import failure")


if __name__ == "__main__":
    unittest.main()
