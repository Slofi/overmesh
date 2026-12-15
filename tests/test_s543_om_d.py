"""S543 round OM-D — share the radio's OWN MeshCore node.

GET /api/mc/<radio_id>/self/share returns the official meshcore://contact/add
link plus a QR SVG for the radio itself, built from the SELF_INFO captured at
connect (name, full 32-byte public key, advert type). Read-only: uses the
cached self-info, sends no radio command and no advert.

Armed:
  * a URI built from the 12-hex node prefix instead of the full key -> FAIL
  * dropping the not-connected guard -> FAIL
"""
import ast
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-omd-test-")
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

from routes import mc as mc_routes  # noqa: E402
from state import mc_connections, mc_connections_lock  # noqa: E402

FULL_KEY = "0123456789abcdef" * 4
RADIO_ID = "era3"
SELF_NAME = "ERA-3 Škocjan"
EXPECTED_URI = (
    "meshcore://contact/add?name=ERA-3+%C5%A0kocjan"
    f"&public_key={FULL_KEY}&type=1"
)


def _self_share_source():
    path = Path(mc_routes.__file__)
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "api_mc_self_share":
            return ast.get_source_segment(src, node), src
    raise AssertionError("api_mc_self_share not found in routes/mc.py")


class SelfShareRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(mc_routes.bp)
        self.client = self.app.test_client()
        with mc_connections_lock:
            mc_connections.clear()
        self.addCleanup(self._clear)

    def _clear(self):
        with mc_connections_lock:
            mc_connections.clear()

    def _connected(self, *, name=SELF_NAME, public_key=FULL_KEY, adv_type=1, status="connected"):
        info = {"name": name, "public_key": public_key}
        if adv_type is not None:
            info["adv_type"] = adv_type
        with mc_connections_lock:
            mc_connections[RADIO_ID] = {
                "status": status,
                "node_id": (public_key or "")[:12],
                "node_info": info,
                "config": {"name": "ERA-3"},
            }

    def _exact_uri_errors(self, res):
        """The exact-URI contract the real route test enforces (empty list = pass)."""
        errs = []
        if res.status_code != 200:
            errs.append(f"status {res.status_code}, want 200")
            return errs
        data = res.get_json() or {}
        if data.get("uri") != EXPECTED_URI:
            errs.append(f"got {data.get('uri')!r}, want {EXPECTED_URI!r}")
        return errs

    def _disconnected_guard_errors(self, res):
        """The disconnected guard the route test enforces (empty list = pass)."""
        if res.status_code != 503:
            return [f"got status {res.status_code}, want 503"]
        return []

    def test_share_returns_exact_uri_and_qr_for_connected_radio(self):
        self._connected()
        res = self.client.get(f"/api/mc/{RADIO_ID}/self/share")
        self.assertEqual(self._exact_uri_errors(res), [], "; ".join(self._exact_uri_errors(res)))
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        data = res.get_json()
        self.assertEqual(data["uri"], EXPECTED_URI,
                         f"got {data.get('uri')!r}, want {EXPECTED_URI!r}")
        self.assertEqual(data["name"], SELF_NAME)
        self.assertEqual(data["public_key"], FULL_KEY)
        self.assertEqual(data["type"], 1)
        self.assertTrue(data["ok"])
        self.assertIn("<svg", data["qr_svg"])
        # character-for-character the output of the shared builder
        self.assertEqual(
            data["uri"],
            mc_routes._mc_contact_share_uri(FULL_KEY, {"adv_name": SELF_NAME, "type": 1}),
        )

    def test_type_uses_self_info_adv_type_else_companion(self):
        self._connected(adv_type=2)
        data = self.client.get(f"/api/mc/{RADIO_ID}/self/share").get_json()
        self.assertEqual(data["type"], 2)
        self.assertTrue(data["uri"].endswith("&type=2"))

        self._connected(adv_type=None)
        data = self.client.get(f"/api/mc/{RADIO_ID}/self/share").get_json()
        self.assertEqual(data["type"], 1)
        self.assertTrue(data["uri"].endswith("&type=1"))

    def test_503_when_radio_not_connected(self):
        self._connected(status="disconnected")
        res = self.client.get(f"/api/mc/{RADIO_ID}/self/share")
        self.assertEqual(self._disconnected_guard_errors(res), [],
                         "; ".join(self._disconnected_guard_errors(res)))
        self.assertEqual(res.status_code, 503, res.get_data(as_text=True))
        err = res.get_json()["error"]
        self.assertTrue(err.strip(), "must carry a plain error message")

    def test_503_when_key_unknown_or_only_prefix(self):
        self._connected(public_key="")
        res = self.client.get(f"/api/mc/{RADIO_ID}/self/share")
        self.assertEqual(res.status_code, 503)
        self.assertIn("key", res.get_json()["error"].lower())

        # a 12-hex node_id prefix is NOT a shareable key
        self._connected(public_key=FULL_KEY[:12])
        res = self.client.get(f"/api/mc/{RADIO_ID}/self/share")
        self.assertEqual(res.status_code, 503)

        with mc_connections_lock:
            mc_connections[RADIO_ID]["node_info"] = {"name": SELF_NAME}
        res = self.client.get(f"/api/mc/{RADIO_ID}/self/share")
        self.assertEqual(res.status_code, 503)

    def test_404_unknown_radio(self):
        res = self.client.get("/api/mc/nope/self/share")
        self.assertEqual(res.status_code, 404)
        self.assertIn("not found", res.get_json()["error"].lower())

    def test_uses_shared_uri_builder_and_never_transmits(self):
        fn_src, _ = _self_share_source()
        self.assertIn("_mc_contact_share_uri(", fn_src,
                      "self share must call the shared _mc_contact_share_uri builder")
        self.assertNotIn("meshcore://contact/add?", fn_src,
                         "self share must not build the URI format itself")
        self.assertNotIn("urlencode", fn_src)
        for forbidden in ("send_advert", "send_appstart", "commands.", "send_chan_msg",
                          "send_dm", "send_trace"):
            self.assertNotIn(forbidden, fn_src,
                             f"self share must stay read-only (found {forbidden})")

    # ── ARMED: mutate the real handler source and prove the checks fail ──────
    def _state(self, status="connected"):
        return {
            "status": status,
            "node_id": FULL_KEY[:12],
            "node_info": {"name": SELF_NAME, "public_key": FULL_KEY, "adv_type": 1},
            "config": {"name": "ERA-3"},
        }

    def _run_mutated(self, mutated_fn_src, radio_state):
        with mc_connections_lock:
            mc_connections.clear()
            mc_connections[RADIO_ID] = radio_state
        namespace = {
            "jsonify": mc_routes.jsonify,
            "mc_connections": mc_connections,
            "mc_connections_lock": mc_connections_lock,
            "re": mc_routes.re,
            "_mc_contact_share_uri": mc_routes._mc_contact_share_uri,
            "_qr_svg": mc_routes._qr_svg,
            "log": mc_routes.log,
        }
        exec(compile(mutated_fn_src, "<mutated_api_mc_self_share>", "exec"), namespace)
        app = Flask(__name__)
        app.add_url_rule("/api/mc/<radio_id>/self/share",
                         view_func=namespace["api_mc_self_share"])
        return app.test_client().get(f"/api/mc/{RADIO_ID}/self/share")

    def test_arm_12_hex_prefix_fails_exact_uri(self):
        fn_src, _ = _self_share_source()
        mutated = fn_src.replace(
            "_mc_contact_share_uri(public_key, contact)",
            "_mc_contact_share_uri(public_key[:12], contact)",
        )
        self.assertNotEqual(mutated, fn_src, "ARM setup: builder call not found")
        res = self._run_mutated(mutated, self._state())
        errs = self._exact_uri_errors(res)
        self.assertTrue(
            errs,
            "ARM: a URI built from the 12-hex prefix must FAIL the exact-URI check "
            f"(got {res.get_json().get('uri')!r}, want {EXPECTED_URI!r})",
        )
        self.assertIn("public_key=0123456789ab&type=1", errs[0],
                      "ARM: the failure must be the 12-hex prefix, not something else")

    def test_arm_dropping_not_connected_guard_fails(self):
        fn_src, _ = _self_share_source()
        lines = fn_src.splitlines()
        idx = next(i for i, line in enumerate(lines) if 'if status != "connected":' in line)
        self.assertIn("503", lines[idx + 1], "ARM setup: not-connected guard return missing")
        mutated = "\n".join(lines[:idx] + lines[idx + 2:])
        res = self._run_mutated(mutated, self._state(status="disconnected"))
        errs = self._disconnected_guard_errors(res)
        self.assertTrue(
            errs,
            "ARM: dropping the not-connected guard must FAIL the 503 check "
            f"(got status {res.status_code}, want 503)",
        )


if __name__ == "__main__":
    unittest.main()
