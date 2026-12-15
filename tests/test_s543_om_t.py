"""S543 round OM-T — Trace there and back along the MC route editor's hops.

Server side:
  * build_mc_trace_path turns editor hops into an OUT-AND-BACK path:
    [A, B, C] -> A B C B A, [A] -> A (far repeater appears once);
  * hash size per editor mode (0=1B, 1=2B; mode 2's 3B route has no TRACE
    form in firmware 1.18, so TRACE uses 4B prefixes = flags 2);
  * firmware path limits: <= 63 entries (Mesh.cpp:43 path_len <
    MAX_PATH_SIZE=64) and <= 175 path bytes (Packet payload 184 - 9-byte
    TRACE header);
  * POST /api/mc/<radio_id>/trace_path returns {tag, path}, refuses unknown
    or ambiguous hops (400), Silent Running (409), a trace already in flight
    (409), and only the matching tag frees the slot.
"""
import ast
import asyncio
import inspect
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-omt-test-")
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

RADIO_ID = "era3"


def _key(prefix, fill):
    return (prefix + fill * 32)[:64]


A = _key("aa00", "01")
B = _key("bb00", "02")
C = _key("cc00", "03")
AMB1 = _key("d1d1", "04")
AMB2 = _key("d1d1", "05")

CONTACTS = {
    A: {"adv_name": "Alpha", "type": 2},
    B: {"adv_name": "Bravo", "type": 2},
    C: {"adv_name": "Charlie", "type": 2},
    AMB1: {"adv_name": "Ambig One", "type": 2},
    AMB2: {"adv_name": "Ambig Two", "type": 2},
}


def _many_contacts(count):
    """count distinct contacts whose 1B/2B/4B prefixes are all unique."""
    contacts = {}
    for i in range(count):
        key = (f"{i:04x}" + "cd" * 32)[:64]
        contacts[key] = {"adv_name": f"R{i:02d}", "type": 2}
    return contacts


def _out_and_back_errors(built, expected_hashes):
    """The exact out-and-back contract; empty list = pass."""
    got = built.get("path_hashes")
    if got == expected_hashes:
        return []
    out_only = expected_hashes[: (len(expected_hashes) + 1) // 2]
    if got == out_only:
        return [f"trace path has no way back: got {got}, want {expected_hashes}"]
    return [f"trace path wrong: got {got}, want {expected_hashes}"]


class TracePathBuildTests(unittest.TestCase):
    def test_out_and_back_three_hops(self):
        built = mesh_mc.build_mc_trace_path(CONTACTS, [A, B, C], 1)
        expected = ["aa00", "bb00", "cc00", "bb00", "aa00"]
        self.assertEqual(built["path_hashes"], expected)
        self.assertEqual(built["path"], "aa00bb00cc00bb00aa00")
        self.assertEqual(_out_and_back_errors(built, expected), [])
        self.assertEqual(built["path_len"], 5)
        self.assertEqual(built["timeout_s"], 10.0 + 2.0 * 5)

    def test_single_hop_is_once_not_twice(self):
        built = mesh_mc.build_mc_trace_path(CONTACTS, [A], 1)
        expected = ["aa00"]
        self.assertEqual(built["path_hashes"], expected)
        self.assertEqual(built["path_len"], 1)
        self.assertEqual(_out_and_back_errors(built, expected), [])

    def test_hash_size_and_flags_per_mode(self):
        # Firmware Mesh.cpp:50-58: hop hash size = 1 << (flags & 3).
        # Mode 0 -> 1B (flags 0), mode 1 -> 2B (flags 1). Mode 2 is 3B in
        # the route editor, but firmware 1.18 has no 3-byte TRACE form, so
        # TRACE uses 4-byte pubkey prefixes (flags 2).
        specs = {0: (1, 0), 1: (2, 1), 2: (4, 2)}
        for mode, (size, flags) in specs.items():
            built = mesh_mc.build_mc_trace_path(CONTACTS, [A, B, C], mode)
            self.assertEqual(built["hash_size"], size, f"mode {mode} hash size")
            self.assertEqual(built["flags"], flags, f"mode {mode} flags")
            for hop in built["path_hashes"]:
                self.assertEqual(len(hop), size * 2,
                                 f"mode {mode} hash {hop!r} must be {size} bytes")
            self.assertEqual(len(built["path_hashes"]), 5)

    def test_unknown_hop_raises_value_error(self):
        with self.assertRaises(ValueError) as cm:
            mesh_mc.build_mc_trace_path(CONTACTS, [A, "deadbeef"], 1)
        self.assertIn("not found", str(cm.exception).lower())

    def test_ambiguous_hop_raises_value_error(self):
        with self.assertRaises(ValueError) as cm:
            mesh_mc.build_mc_trace_path(CONTACTS, ["d1d1"], 1)
        self.assertIn("ambiguous", str(cm.exception).lower())

    def test_empty_hops_rejected(self):
        with self.assertRaises(ValueError):
            mesh_mc.build_mc_trace_path(CONTACTS, [], 1)

    def test_max_entries_for_1b_and_2b(self):
        contacts = _many_contacts(34)
        # Mode 0 (1B): 32 route hops -> 63 entries, still deliverable
        # (Mesh.cpp:43 path_len < MAX_PATH_SIZE=64).
        hops32 = list(contacts)[:32]
        built = mesh_mc.build_mc_trace_path(contacts, hops32, 0)
        self.assertEqual(built["path_len"], 63)
        self.assertEqual(built["path_bytes"], 63)
        self.assertEqual(_out_and_back_errors(
            built, [k[:2] for k in hops32] + list(reversed([k[:2] for k in hops32[:-1]]))
        ), [])
        # 33 route hops -> 65 entries -> over 63.
        with self.assertRaises(ValueError) as cm:
            mesh_mc.build_mc_trace_path(contacts, list(contacts)[:33], 0)
        self.assertIn("63", str(cm.exception))

        # Mode 1 (2B): serial TRACE_DATA return frame caps entries at 54
        # (176 - 13 = 163 bytes total; each entry is 2 hash bytes + 1 SNR).
        # 27 route hops -> 53 entries, 106 + 53 = 159 <= 163.
        hops27 = list(contacts)[:27]
        built2 = mesh_mc.build_mc_trace_path(contacts, hops27, 1)
        self.assertEqual(built2["path_len"], 53)
        self.assertEqual(built2["path_bytes"], 106)
        # 28 route hops -> 55 entries, 110 + 55 = 165 > 163.
        with self.assertRaises(ValueError) as cm:
            mesh_mc.build_mc_trace_path(contacts, list(contacts)[:28], 1)
        self.assertIn("163", str(cm.exception))

    def test_limits_for_mode2_4b_hashes(self):
        contacts = _many_contacts(25)
        # 16 route hops -> 31 entries x 4B = 124 hash bytes; 124 + 31 = 155 <= 163.
        hops16 = list(contacts)[:16]
        built = mesh_mc.build_mc_trace_path(contacts, hops16, 2)
        self.assertEqual(built["path_len"], 31)
        self.assertEqual(built["path_bytes"], 124)
        # 17 route hops -> 33 entries; 132 + 33 = 165 > 163 (push frame).
        with self.assertRaises(ValueError) as cm:
            mesh_mc.build_mc_trace_path(contacts, list(contacts)[:17], 2)
        self.assertIn("163", str(cm.exception))
        # 22 route hops -> 43 entries x 4B = 172 bytes <= 175 (radio payload)
        # but > 166 (companion command frame 176 - 10 header).
        with self.assertRaises(ValueError) as cm:
            mesh_mc.build_mc_trace_path(contacts, list(contacts)[:22], 2)
        self.assertIn("166", str(cm.exception))
        # 23 route hops -> 45 entries x 4B = 180 bytes > 175 (radio payload).
        with self.assertRaises(ValueError) as cm:
            mesh_mc.build_mc_trace_path(contacts, list(contacts)[:23], 2)
        self.assertIn("175", str(cm.exception))

    def test_limits_constants_match_firmware(self):
        self.assertEqual(mesh_mc.MC_TRACE_MAX_PATH_ENTRIES, 63)   # < 64
        self.assertEqual(mesh_mc.MC_TRACE_MAX_PATH_BYTES, 175)    # 184 - 9
        self.assertEqual(mesh_mc.MC_TRACE_SERIAL_FRAME_MAX, 176)  # MAX_FRAME_SIZE
        self.assertEqual(mesh_mc.MC_TRACE_MAX_CMD_PATH_BYTES, 166)  # 176 - 10
        self.assertEqual(mesh_mc.MC_TRACE_MAX_PUSH_MIXED, 163)      # 176 - 13

    def test_mode_required_and_validated(self):
        for bad in (None, "", "x", 3, -1):
            with self.assertRaises(ValueError):
                mesh_mc.build_mc_trace_path(CONTACTS, [A], bad)


class TracePathRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(mc_routes.bp)
        self.client = self.app.test_client()
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc.release_trace_path_inflight(RADIO_ID)
        mc_routes.CONFIG["silent_mode"] = False
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        with mc_connections_lock:
            mc_connections.clear()
        mesh_mc.release_trace_path_inflight(RADIO_ID)
        mc_routes.CONFIG["silent_mode"] = False

    def _connected(self, status="connected"):
        with mc_connections_lock:
            mc_connections[RADIO_ID] = {
                "status": status,
                "contacts": dict(CONTACTS),
                "node_info": {"name": "ERA-3", "path_hash_mode": 1},
            }

    def _post(self, body, radio_id=RADIO_ID):
        return self.client.post(f"/api/mc/{radio_id}/trace_path", json=body)

    def test_route_builds_out_and_back_and_sends_trace(self):
        self._connected()
        calls = []

        def fake_send(radio_id, built, tag=None, timeout=15):
            calls.append((radio_id, built, tag, timeout))
            return tag

        with patch.object(mc_routes, "send_trace_path", side_effect=fake_send):
            res = self._post({"hops": ["aa00", "bb00", "cc00"], "path_hash_mode": 1})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        data = res.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["path"], "aa00bb00cc00bb00aa00")
        self.assertEqual(data["path_hashes"], ["aa00", "bb00", "cc00", "bb00", "aa00"])
        self.assertEqual(data["hash_size"], 2)
        self.assertEqual(data["flags"], 1)
        self.assertEqual(data["timeout_s"], 20.0)
        self.assertIsInstance(data["tag"], int)
        self.assertGreater(data["tag"], 0)
        self.assertEqual(len(calls), 1)
        radio_id, built, tag, _timeout = calls[0]
        self.assertEqual(radio_id, RADIO_ID)
        self.assertEqual(tag, data["tag"])
        self.assertEqual(built["path"], "aa00bb00cc00bb00aa00")
        self.assertEqual(_out_and_back_errors(
            built, ["aa00", "bb00", "cc00", "bb00", "aa00"]), [])

    def test_unknown_hop_returns_400(self):
        self._connected()
        res = self._post({"hops": ["aa00", "deadbeef"], "path_hash_mode": 1})
        self.assertEqual(res.status_code, 400)
        self.assertIn("not found", res.get_json()["error"].lower())

    def test_ambiguous_hop_returns_400(self):
        self._connected()
        res = self._post({"hops": ["d1d1"], "path_hash_mode": 1})
        self.assertEqual(res.status_code, 400)
        self.assertIn("ambiguous", res.get_json()["error"].lower())

    def test_missing_hops_returns_400(self):
        self._connected()
        for body in ({}, {"hops": []}, {"hops": "aa00"}):
            res = self._post({**body, "path_hash_mode": 1})
            self.assertEqual(res.status_code, 400, f"{body}: {res.get_data(as_text=True)}")

    def test_silent_running_blocks_with_409(self):
        self._connected()
        mc_routes.CONFIG["silent_mode"] = True
        with patch.object(mc_routes, "send_trace_path") as send:
            res = self._post({"hops": ["aa00"], "path_hash_mode": 1})
        self.assertEqual(res.status_code, 409)
        self.assertIn("Silent Running", res.get_json()["error"])
        send.assert_not_called()
        self.assertNotIn(RADIO_ID, mesh_mc._mc_trace_path_inflight)

    def test_disconnected_radio_returns_503(self):
        self._connected(status="disconnected")
        res = self._post({"hops": ["aa00"], "path_hash_mode": 1})
        self.assertEqual(res.status_code, 503)

    def test_one_trace_in_flight_and_only_matching_tag_frees_it(self):
        self._connected()

        def fake_send(radio_id, built, tag=None, timeout=15):
            return tag

        with patch.object(mc_routes, "send_trace_path", side_effect=fake_send):
            first = self._post({"hops": ["aa00", "bb00"], "path_hash_mode": 1})
            self.assertEqual(first.status_code, 200, first.get_data(as_text=True))
            first_tag = first.get_json()["tag"]

            second = self._post({"hops": ["aa00", "bb00"], "path_hash_mode": 1})
            self.assertEqual(second.status_code, 409)
            self.assertIn("already in flight", second.get_json()["error"].lower())

            # A foreign TRACE_DATA tag must NOT free the slot.
            self.assertFalse(mesh_mc._mc_trace_path_data_arrived(RADIO_ID, first_tag + 1))
            third = self._post({"hops": ["aa00"], "path_hash_mode": 1})
            self.assertEqual(third.status_code, 409)

            # The trace's own tag frees it.
            self.assertTrue(mesh_mc._mc_trace_path_data_arrived(RADIO_ID, first_tag))
            fourth = self._post({"hops": ["aa00"], "path_hash_mode": 1})
            self.assertEqual(fourth.status_code, 200, fourth.get_data(as_text=True))

    def test_send_failure_releases_slot(self):
        self._connected()

        def fail_send(radio_id, built, tag=None, timeout=15):
            raise RuntimeError("radio refused")

        with patch.object(mc_routes, "send_trace_path", side_effect=fail_send):
            res = self._post({"hops": ["aa00"], "path_hash_mode": 1})
        self.assertEqual(res.status_code, 503)
        with patch.object(mc_routes, "send_trace_path", side_effect=lambda rid, b, tag=None, timeout=15: tag):
            res2 = self._post({"hops": ["aa00"], "path_hash_mode": 1})
        self.assertEqual(res2.status_code, 200, res2.get_data(as_text=True))

    def test_library_send_trace_gets_path_bytes_flags_and_zero_auth(self):
        self._connected()
        built = mesh_mc.build_mc_trace_path(CONTACTS, [A, B], 1)
        captured = {}

        class FakeCommands:
            async def send_trace(self, **kwargs):
                captured.update(kwargs)
                return type("Ev", (), {"type": mesh_mc.EventType.MSG_SENT})()

        fake_mc = type("FakeMC", (), {"commands": FakeCommands()})()
        with patch.object(mesh_mc, "_get_mc", return_value=(fake_mc, None)):
            tag = asyncio.run(mesh_mc._send_trace_path_async(
                RADIO_ID, 777, built["flags"], bytes.fromhex(built["path"])))
        self.assertEqual(tag, 777)
        self.assertEqual(captured["tag"], 777)
        self.assertEqual(captured["auth_code"], 0)
        self.assertEqual(captured["flags"], 1)
        self.assertEqual(captured["path"], b"\xaa\x00\xbb\x00\xaa\x00")


class TracePathArmTests(unittest.TestCase):
    def test_arm_build_without_way_back_fails(self):
        src = textwrap.dedent(inspect.getsource(mesh_mc.build_mc_trace_path))
        needle = "path_hashes = out_hashes + list(reversed(out_hashes[:-1]))"
        self.assertIn(needle, src, "ARM setup: out-and-back line not found")
        mutated = src.replace(needle, "path_hashes = list(out_hashes)")
        ns = {
            "MC_TRACE_MAX_PATH_ENTRIES": mesh_mc.MC_TRACE_MAX_PATH_ENTRIES,
            "MC_TRACE_MAX_PATH_BYTES": mesh_mc.MC_TRACE_MAX_PATH_BYTES,
            "MC_TRACE_SERIAL_FRAME_MAX": mesh_mc.MC_TRACE_SERIAL_FRAME_MAX,
            "MC_TRACE_MAX_CMD_PATH_BYTES": mesh_mc.MC_TRACE_MAX_CMD_PATH_BYTES,
            "MC_TRACE_MAX_PUSH_MIXED": mesh_mc.MC_TRACE_MAX_PUSH_MIXED,
            "MC_TRACE_MIN_TIMEOUT_S": mesh_mc.MC_TRACE_MIN_TIMEOUT_S,
            "MC_TRACE_PER_HOP_TIMEOUT_S": mesh_mc.MC_TRACE_PER_HOP_TIMEOUT_S,
            "_valid_path_hash_mode": mesh_mc._valid_path_hash_mode,
            "_resolve_mc_contact": mesh_mc._resolve_mc_contact,
            "mc_trace_hash_spec": mesh_mc.mc_trace_hash_spec,
        }
        exec(compile(mutated, "<mutated_build_mc_trace_path>", "exec"), ns)
        built = ns["build_mc_trace_path"](CONTACTS, [A, B, C], 1)
        errs = _out_and_back_errors(
            built, ["aa00", "bb00", "cc00", "bb00", "aa00"])
        self.assertTrue(errs, "ARM: building only the way out must fail the check")
        self.assertIn("trace path has no way back", errs[0])

    def test_route_function_uses_shared_builder_and_sender(self):
        src = Path(mc_routes.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn = next(n for n in tree.body
                  if isinstance(n, ast.FunctionDef) and n.name == "api_mc_trace_path")
        body = ast.get_source_segment(src, fn)
        self.assertIn("build_mc_trace_path(", body)
        self.assertIn("send_trace_path(", body)
        self.assertIn("claim_trace_path_inflight(", body)


class TraceDataEventTests(unittest.TestCase):
    def _load_on_trace_data(self):
        """Load the REAL nested on_trace_data handler from mesh_mc.py."""
        src = Path(mesh_mc.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        subscribe = next(
            n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_subscribe_mc_events"
        )
        handler = next(
            n for n in subscribe.body
            if isinstance(n, ast.FunctionDef) and n.name == "on_trace_data"
        )
        pushed = []
        ns = {
            "config_id": RADIO_ID,
            "name": "ERA-3",
            "log": type("L", (), {
                "info": staticmethod(lambda *a, **k: None),
                "warning": staticmethod(lambda *a, **k: None),
            })(),
            "push_to_sse": lambda payload: pushed.append(payload),
            "_mc_passive_collection_enabled": lambda _rid: False,
            "_mc_trace_path_data_arrived": mesh_mc._mc_trace_path_data_arrived,
        }
        mod = ast.Module(body=[handler], type_ignores=[])
        ast.fix_missing_locations(mod)
        exec(compile(mod, "<on_trace_data>", "exec"), ns)
        return ns["on_trace_data"], pushed

    def test_on_trace_data_sse_fields_and_tag_clearing(self):
        self.addCleanup(lambda: mesh_mc.release_trace_path_inflight(RADIO_ID))
        on_trace_data, pushed = self._load_on_trace_data()
        tag = 5151
        self.assertTrue(mesh_mc.claim_trace_path_inflight(RADIO_ID, tag, 20.0))

        foreign = type("Ev", (), {"payload": {
            "tag": tag + 1, "path_len": 1, "flags": 1, "auth": 0x01020304,
            "path": [{"hash": "aa00", "snr": 5.5}, {"snr": 4.0}],
        }})()
        on_trace_data(foreign)
        self.assertEqual(len(pushed), 1, "TRACE_DATA must push mc_trace_data SSE")
        evt = pushed[0]
        self.assertEqual(evt["type"], "mc_trace_data")
        self.assertEqual(evt["radio_id"], RADIO_ID)
        self.assertEqual(evt["tag"], tag + 1)
        self.assertEqual(evt["path_hash_size"], 2, "1 << (flags & 3)")
        self.assertEqual(evt["flags"], 1)
        self.assertEqual(evt["auth_hex"], "04030201")
        self.assertEqual(evt["path"][1], {"snr": 4.0})
        self.assertEqual(mesh_mc._mc_trace_path_inflight[RADIO_ID]["tag"], tag,
                         "a foreign TRACE_DATA tag must not free the slot")

        matching = type("Ev", (), {"payload": {
            "tag": tag, "path_len": 1, "flags": 1, "auth": 0,
            "path": [{"hash": "aa00", "snr": 5.5}, {"snr": 4.0}],
        }})()
        on_trace_data(matching)
        self.assertNotIn(RADIO_ID, mesh_mc._mc_trace_path_inflight,
                         "the trace's own tag frees the in-flight slot")
        self.assertEqual(len(pushed), 2)

    def test_on_trace_data_helper_rejects_foreign_tag(self):
        tag = 4242
        self.addCleanup(lambda: mesh_mc.release_trace_path_inflight(RADIO_ID))
        self.assertTrue(mesh_mc.claim_trace_path_inflight(RADIO_ID, tag, 20.0))
        self.assertFalse(mesh_mc._mc_trace_path_data_arrived(RADIO_ID, 9999))
        self.assertEqual(mesh_mc._mc_trace_path_inflight[RADIO_ID]["tag"], tag)
        self.assertTrue(mesh_mc._mc_trace_path_data_arrived(RADIO_ID, tag))
        self.assertNotIn(RADIO_ID, mesh_mc._mc_trace_path_inflight)


if __name__ == "__main__":
    unittest.main()
