"""S543 round OM-MT3 - Neighbor Info module settings (write path).

Server side pins:
  * The installed meshtastic 2.7.8 library exposes NeighborInfoConfig at
    localNode.moduleConfig.neighbor_info with enabled, update_interval
    (uint32 seconds, proto comment minimum 14400 = 4 h) and transmit_over_lora;
    Node.writeConfig("neighbor_info") exists and copies it into the admin
    message's set_module_config.neighbor_info (one admin send).
  * POST /api/radio/<id>/config/neighbor_info validates the interval BEFORE
    changing anything: below 14400 s -> 400 with a clear message naming
    14400 s / 4 hours (the firmware itself silently replaces a too-low value
    with its 21600 s default, so OM must refuse instead of lying).
  * A save builds the right module config and calls writeConfig exactly ONCE
    with "neighbor_info".
  * A failed write restores the in-memory config and returns the error, never
    an optimistic success.
  * GET /api/radio/<id>/config exposes the current state (enabled, interval,
    transmit_over_lora) plus the firmware minimum/default.
  * /api/radio/<id>/config/reload accepts the real protobuf field name
    "neighbor_info" (the old "neighborInfo" was not a LocalModuleConfig field).
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-mt3-")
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

try:
    from meshtastic.node import Node
    from meshtastic.protobuf import localonly_pb2
    from meshtastic.protobuf import module_config_pb2
    HAS_MT = True
except Exception:  # pragma: no cover
    HAS_MT = False

RADIO = "mt3test"


@unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
class ProtobufAndLibFactsTests(unittest.TestCase):
    def test_neighbor_info_config_fields_and_minimum(self):
        cfg = localonly_pb2.LocalModuleConfig()
        ni = cfg.neighbor_info
        fields = [(f.name, f.type, f.default_value) for f in ni.DESCRIPTOR.fields]
        got = fields
        want = [
            ("enabled", 8, False),           # TYPE_BOOL
            ("update_interval", 13, 0),      # TYPE_UINT32
            ("transmit_over_lora", 8, False),
        ]
        self.assertEqual(got, want, f"got {got}, want {want} - NeighborInfoConfig contract changed?")
        self.assertIsInstance(ni, module_config_pb2.ModuleConfig.NeighborInfoConfig)

        # The proto's own comment carries the firmware minimum (4 h = 14400 s).
        pyi = Path(module_config_pb2.__file__).with_suffix(".pyi").read_text(encoding="utf-8")
        self.assertIn("minimum is 14400, i.e., 4 hours", pyi,
                      "installed meshtastic proto comment no longer documents the 14400 s minimum")

    def test_writeconfig_handles_neighbor_info(self):
        import inspect
        src = inspect.getsource(Node.writeConfig)
        self.assertIn('config_name == "neighbor_info"', src)
        self.assertIn("p.set_module_config.neighbor_info.CopyFrom", src,
                      "writeConfig no longer writes moduleConfig.neighbor_info")

    def test_om_constants_match_the_firmware(self):
        from routes import radio as radio_routes
        self.assertEqual(radio_routes.NEIGHBOR_INFO_MIN_INTERVAL, 14400)
        self.assertEqual(radio_routes.NEIGHBOR_INFO_DEFAULT_INTERVAL, 21600)


@unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
class NeighborInfoWriteRouteTests(unittest.TestCase):
    def setUp(self):
        from routes import radio as radio_routes
        self.radio_routes = radio_routes
        self.app = Flask(__name__)
        self.app.register_blueprint(radio_routes.bp)
        self.client = self.app.test_client()

        ln = mock.Mock(spec=Node)
        ln.localConfig = localonly_pb2.LocalConfig()
        ln.moduleConfig = localonly_pb2.LocalModuleConfig()
        self.written = []
        ln.writeConfig.side_effect = lambda name: self.written.append(name)
        self.ln = ln
        self.iface = mock.Mock()
        self.iface.localNode = ln
        self.iface.myInfo = None
        self.iface.nodes = {}
        self.iface.nodesByNum = {}
        self.iface.metadata = None
        self.patch = mock.patch.object(radio_routes, "get_iface_by_radio", return_value=self.iface)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def _post(self, payload, path="/config/neighbor_info"):
        return self.client.post(f"/api/radio/{RADIO}{path}", json=payload)

    def test_config_read_exposes_current_state_and_limits(self):
        ni = self.ln.moduleConfig.neighbor_info
        ni.enabled = True
        ni.update_interval = 14400
        ni.transmit_over_lora = True
        r = self.client.get(f"/api/radio/{RADIO}/config")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        body = r.get_json()
        got = (
            body.get("neighbor_info_readable"),
            body.get("neighbor_info_enabled"),
            body.get("neighbor_info_interval"),
            body.get("neighbor_info_transmit_lora"),
            body.get("neighbor_info_min_interval"),
            body.get("neighbor_info_default_interval"),
        )
        want = (True, True, 14400, True, 14400, 21600)
        self.assertEqual(got, want, f"got {got}, want {want}")

    def test_save_builds_the_right_module_config_and_writes_once(self):
        r = self._post({
            "neighbor_info_enabled": True,
            "neighbor_info_transmit_lora": True,
            "neighbor_info_interval": 14400,
        })
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        ni = self.ln.moduleConfig.neighbor_info
        got = (ni.enabled, ni.transmit_over_lora, ni.update_interval, self.written)
        want = (True, True, 14400, ["neighbor_info"])
        self.assertEqual(got, want, f"got {got}, want {want} - wrong config or not one write")
        # Other module sections are untouched.
        self.assertFalse(self.ln.moduleConfig.mqtt.enabled)
        body = r.get_json()
        self.assertTrue(body.get("ok"))
        self.assertEqual(
            (body.get("neighbor_info_enabled"), body.get("neighbor_info_interval"),
             body.get("neighbor_info_transmit_lora")),
            (True, 14400, True),
            f"got {body}, want the read-back state in the response",
        )

    def test_turning_things_off_saves_the_right_values(self):
        ni = self.ln.moduleConfig.neighbor_info
        ni.enabled = True
        ni.transmit_over_lora = True
        ni.update_interval = 21600
        r = self._post({
            "neighbor_info_enabled": False,
            "neighbor_info_transmit_lora": False,
            "neighbor_info_interval": 21600,
        })
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        got = (ni.enabled, ni.transmit_over_lora, ni.update_interval, self.written)
        want = (False, False, 21600, ["neighbor_info"])
        self.assertEqual(got, want, f"got {got}, want {want}")

    def test_interval_below_the_firmware_minimum_is_refused_with_a_clear_message(self):
        ni = self.ln.moduleConfig.neighbor_info
        ni.enabled = False
        ni.transmit_over_lora = False
        ni.update_interval = 0
        for bad in (3600, 14399, 0, -1):
            r = self._post({
                "neighbor_info_enabled": True,
                "neighbor_info_transmit_lora": True,
                "neighbor_info_interval": bad,
            })
            self.assertEqual(r.status_code, 400, f"{bad}: {r.get_data(as_text=True)}")
            err = r.get_json().get("error", "")
            self.assertIn("14400", err, f"got {err!r}, want the minimum named")
            self.assertIn("4 hours", err, f"got {err!r}, want the minimum in hours")
        self.assertEqual(self.written, [], "a refused interval must not write anything")
        self.assertEqual(
            (ni.enabled, ni.transmit_over_lora, ni.update_interval),
            (False, False, 0),
            "a refused interval must not change the module config",
        )

    def test_interval_at_the_minimum_is_accepted(self):
        r = self._post({
            "neighbor_info_enabled": True,
            "neighbor_info_transmit_lora": False,
            "neighbor_info_interval": 14400,
        })
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.ln.moduleConfig.neighbor_info.update_interval, 14400)
        self.assertEqual(self.written, ["neighbor_info"])

    def test_non_numeric_interval_is_refused(self):
        r = self._post({"neighbor_info_interval": "soon"})
        self.assertEqual(r.status_code, 400, r.get_data(as_text=True))
        self.assertIn("number", r.get_json().get("error", ""))
        self.assertEqual(self.written, [])

    def test_string_false_is_not_treated_as_true(self):
        r = self._post({
            "neighbor_info_enabled": "false",
            "neighbor_info_transmit_lora": "false",
            "neighbor_info_interval": 14400,
        })
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        ni = self.ln.moduleConfig.neighbor_info
        self.assertFalse(ni.enabled)
        self.assertFalse(ni.transmit_over_lora)

    def test_unreadable_module_config_is_refused(self):
        self.ln.moduleConfig = None
        r = self._post({
            "neighbor_info_enabled": True,
            "neighbor_info_transmit_lora": False,
            "neighbor_info_interval": 14400,
        })
        self.assertEqual(r.status_code, 400, r.get_data(as_text=True))
        self.assertIn("did not report its Neighbor Info module config", r.get_json().get("error", ""))
        self.assertEqual(self.written, [])

    def test_failed_write_restores_the_in_memory_config_and_errors(self):
        ni = self.ln.moduleConfig.neighbor_info
        ni.enabled = False
        ni.transmit_over_lora = False
        ni.update_interval = 21600
        self.ln.writeConfig.side_effect = RuntimeError("serial link is busy")
        r = self._post({
            "neighbor_info_enabled": True,
            "neighbor_info_transmit_lora": True,
            "neighbor_info_interval": 14400,
        })
        self.assertEqual(r.status_code, 500, r.get_data(as_text=True))
        self.assertIn("serial link is busy", r.get_json().get("error", ""))
        got = (ni.enabled, ni.transmit_over_lora, ni.update_interval)
        self.assertEqual(got, (False, False, 21600),
                         f"got {got}, want the old values restored after a failed write")

    def test_radio_not_connected_returns_503(self):
        with mock.patch.object(self.radio_routes, "get_iface_by_radio", return_value=None):
            r = self.client.post(f"/api/radio/{RADIO}/config/neighbor_info", json={})
        self.assertEqual(r.status_code, 503)

    def test_reload_accepts_the_real_protobuf_section_name(self):
        r = self._post({"section": "neighbor_info"}, path="/config/reload")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.ln.requestConfig.assert_called_once()
        field = self.ln.requestConfig.call_args[0][0]
        self.assertEqual(field.name, "neighbor_info")
        self.assertEqual(field.containing_type.name, "LocalModuleConfig")


if __name__ == "__main__":
    unittest.main()
