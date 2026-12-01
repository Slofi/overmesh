"""S529: "Share with MT/MC now" asks WHAT to send (Filip, 2026-12-01).

The two buttons may share the hand-picked OM Position; AUTO-share stays live-GPS-only.
Every mode x source x Silent Running is pinned here, plus the MT packet hop limit and
the MC advert flood flag.

Contract:
  POST /api/gps/push {network: mt|mc, mode: radio|local|flood}
  radio = today's behaviour (set the position, no advert/post now)
  local = MC advert flood=False / MT position packet hopLimit=0
  flood = MC advert flood=True  / MT position packet with the radio's normal hop limit
  silent_mode = 409 before anything is chosen or sent
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-s529-")
_TEST_ROOT = Path(_TEST_DIR.name)
_CONFIG_PATH = _TEST_ROOT / "config.json"
_DATA_DIR = _TEST_ROOT / "data"
_DATA_DIR.mkdir(parents=True, exist_ok=True)
_CONFIG_PATH.write_text(json.dumps({"nodes": [], "mc_nodes": [], "gps": {}, "silent_mode": False}), encoding="utf-8")

os.environ.setdefault("OVERMESH_CONFIG", str(_CONFIG_PATH))
os.environ.setdefault("OVERMESH_DATA_DIR", str(_DATA_DIR))
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import gps as gps_mod  # noqa: E402
import mesh_mc  # noqa: E402
import routes.gps as gps_routes  # noqa: E402

PICK = (46.05123, 14.50567)
FIX = (46.10001, 14.60002)


class _Base(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(gps_routes.bp)
        self.client = self.app.test_client()
        self.backup = json.loads(json.dumps(gps_routes.CONFIG))
        gps_routes.CONFIG.clear()
        gps_routes.CONFIG.update({
            "nodes": [], "mc_nodes": [],
            "gps": {"source": "manual", "precision": 32},
            "app": {"om_manual_lat": PICK[0], "om_manual_lon": PICK[1]},
            "silent_mode": False,
        })
        with gps_mod.gps_lock:
            gps_mod.gps_state.update({"fix": False, "lat": None, "lon": None, "alt": None})
        self.threads = mock.patch("threading.Thread").start()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        mock.patch.stopall()
        gps_routes.CONFIG.clear()
        gps_routes.CONFIG.update(self.backup)
        with gps_mod.gps_lock:
            gps_mod.gps_state.update({"fix": False, "lat": None, "lon": None, "alt": None})
        gps_mod._gps_last_push_ts = gps_mod._gps_last_push_mc_ts = 0.0

    def live_fix(self):
        gps_routes.CONFIG["gps"] = {"source": "usb", "precision": 32}
        with gps_mod.gps_lock:
            gps_mod.gps_state.update({"fix": True, "lat": FIX[0], "lon": FIX[1], "alt": 300})

    def no_fix(self):
        gps_routes.CONFIG["gps"] = {"source": "usb", "precision": 32}
        with gps_mod.gps_lock:
            gps_mod.gps_state.update({"fix": False, "lat": None, "lon": None, "alt": None})

    def post(self, network, mode=None):
        body = {"network": network}
        if mode is not None:
            body["mode"] = mode
        return self.client.post("/api/gps/push", json=body)

    def call(self):
        c = self.threads.call_args
        self.assertIsNotNone(c, "no push thread was started")
        return c.kwargs["target"], c.kwargs["args"]


class RouteModesTests(_Base):
    def test_manual_source_each_mode_and_network_shares_the_hand_picked_point(self):
        for network, target in (("mt", gps_routes._gps_push_to_nodes), ("mc", gps_routes._gps_push_to_mc)):
            for mode in ("radio", "local", "flood"):
                with self.subTest(network=network, mode=mode):
                    self.threads.reset_mock()
                    resp = self.post(network, mode)
                    self.assertEqual(resp.status_code, 200, resp.get_json())
                    self.assertEqual(resp.get_json()["mode"], mode)
                    got_target, args = self.call()
                    self.assertIs(got_target, target)
                    self.assertEqual(args[:2], PICK)
                    if network == "mt":
                        self.assertEqual(args[2], 0)
                        self.assertEqual(args[4], mode)
                    else:
                        self.assertEqual(args[3], mode)

    def test_live_fix_each_mode_and_network_uses_the_fix_not_the_pick(self):
        self.live_fix()
        for network, target in (("mt", gps_routes._gps_push_to_nodes), ("mc", gps_routes._gps_push_to_mc)):
            for mode in ("radio", "local", "flood"):
                with self.subTest(network=network, mode=mode):
                    self.threads.reset_mock()
                    resp = self.post(network, mode)
                    self.assertEqual(resp.status_code, 200, resp.get_json())
                    got_target, args = self.call()
                    self.assertIs(got_target, target)
                    self.assertEqual(args[:2], FIX, "a GPS source must share its live fix, not the hand-picked point")
                    if network == "mt":
                        self.assertEqual(args[2], 300)
                        self.assertEqual(args[4], mode)
                    else:
                        self.assertEqual(args[3], mode)

    def test_no_fix_each_mode_is_refused(self):
        self.no_fix()
        for network in ("mt", "mc"):
            for mode in ("radio", "local", "flood"):
                with self.subTest(network=network, mode=mode):
                    self.threads.reset_mock()
                    resp = self.post(network, mode)
                    self.assertEqual(resp.status_code, 400)
                    self.assertIn("No GPS fix", resp.get_json()["error"])
                    self.threads.assert_not_called()

    def test_manual_without_a_picked_point_is_refused(self):
        gps_routes.CONFIG["app"] = {}
        for network in ("mt", "mc"):
            for mode in ("radio", "local", "flood"):
                with self.subTest(network=network, mode=mode):
                    self.threads.reset_mock()
                    resp = self.post(network, mode)
                    self.assertEqual(resp.status_code, 400)
                    self.assertIn("hand-picked", resp.get_json()["error"])
                    self.threads.assert_not_called()

    def test_silent_running_blocks_every_mode_and_source(self):
        gps_routes.CONFIG["silent_mode"] = True
        for source in ("manual", "fix", "nofix"):
            if source == "manual":
                pass
            elif source == "fix":
                self.live_fix()
            else:
                self.no_fix()
            for network in ("mt", "mc"):
                for mode in ("radio", "local", "flood"):
                    with self.subTest(source=source, network=network, mode=mode):
                        self.threads.reset_mock()
                        resp = self.post(network, mode)
                        self.assertEqual(resp.status_code, 409)
                        self.assertIn("Silent Running", resp.get_json()["error"])
                        self.threads.assert_not_called()

    def test_unknown_mode_refused(self):
        self.assertEqual(self.post("mt", "broadcast").status_code, 400)
        self.threads.assert_not_called()

    def test_missing_mode_is_todays_radio_only_behaviour(self):
        resp = self.post("mt")
        self.assertEqual(resp.status_code, 200)
        target, args = self.call()
        self.assertIs(target, gps_routes._gps_push_to_nodes)
        self.assertEqual(args[-1], "radio")


class AutoShareStillLiveOnlyTests(_Base):
    def test_auto_share_never_substitutes_the_hand_picked_point(self):
        gps_routes.CONFIG["gps"] = {"source": "manual", "auto_push_mt": True, "auto_push_mc": True,
                                    "push_interval": 10, "precision": 32}
        gps_routes.CONFIG["app"] = {"om_manual_lat": PICK[0], "om_manual_lon": PICK[1]}
        gps_mod._gps_last_push_ts = gps_mod._gps_last_push_mc_ts = 0.0
        with mock.patch("threading.Thread") as threads:
            gps_mod._gps_auto_push(FIX[0], FIX[1], 300)
        for c in threads.call_args_list:
            args = c.kwargs["args"]
            self.assertEqual(args[:2], FIX, "auto-share must push only the live fix it was given")
            self.assertNotEqual(args[:2], PICK)
            # No mode argument: the auto path keeps the old radio-only push signature.
            self.assertEqual(len(args), 4 if c.kwargs["target"] is gps_mod._gps_push_to_nodes else 3)


class MtPacketTests(unittest.TestCase):
    def setUp(self):
        self.backup = json.loads(json.dumps(gps_routes.CONFIG))
        gps_routes.CONFIG.clear()
        gps_routes.CONFIG.update({"silent_mode": False, "gps": {"precision": 32}})
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        mock.patch.stopall()
        gps_routes.CONFIG.clear()
        gps_routes.CONFIG.update(self.backup)

    def iface(self):
        iface = mock.Mock()
        iface.myInfo.my_node_num = 1
        iface.nodesByNum = {1: {"position": {}}}
        return iface

    def test_radio_only_sets_the_fixed_position_and_sends_no_packet(self):
        iface = self.iface()
        with mock.patch.object(gps_mod, "connections", {"r1": {"status": "connected", "iface": iface}}), \
             mock.patch.object(gps_mod, "push_to_sse"):
            gps_mod._gps_push_to_nodes(FIX[0], FIX[1], 300, 24, "radio")
        iface.localNode._sendAdmin.assert_called_once()
        iface.sendData.assert_not_called()

    def test_local_sends_one_position_packet_with_hop_limit_zero(self):
        iface = self.iface()
        with mock.patch.object(gps_mod, "connections", {"r1": {"status": "connected", "iface": iface}}), \
             mock.patch.object(gps_mod, "push_to_sse"):
            gps_mod._gps_push_to_nodes(FIX[0], FIX[1], 300, 24, "local")
        iface.sendData.assert_called_once()
        pos = iface.sendData.call_args.args[0]
        kwargs = iface.sendData.call_args.kwargs
        self.assertEqual(kwargs["hopLimit"], 0)
        self.assertEqual(pos.precision_bits, 24, "the privacy slider must apply to the packet too")
        self.assertEqual(pos.latitude_i, int(FIX[0] * 1e7))

    def test_flood_sends_one_position_packet_with_the_radio_normal_hop_limit(self):
        iface = self.iface()
        with mock.patch.object(gps_mod, "connections", {"r1": {"status": "connected", "iface": iface}}), \
             mock.patch.object(gps_mod, "push_to_sse"):
            gps_mod._gps_push_to_nodes(FIX[0], FIX[1], 300, 32, "flood")
        iface.sendData.assert_called_once()
        self.assertIsNone(iface.sendData.call_args.kwargs["hopLimit"],
                          "None means the library uses the radio's configured normal hop_limit")


class McAdvertTests(unittest.TestCase):
    def setUp(self):
        self.backup = json.loads(json.dumps(gps_routes.CONFIG))
        gps_routes.CONFIG.clear()
        gps_routes.CONFIG.update({"silent_mode": False, "gps": {"precision": 32}})
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        mock.patch.stopall()
        gps_routes.CONFIG.clear()
        gps_routes.CONFIG.update(self.backup)

    def run_push(self, mode):
        with mock.patch.object(gps_mod, "mc_connections", {"mc1": {"status": "connected"}}), \
             mock.patch("mesh_mc.set_device_coords") as setc, \
             mock.patch("mesh_mc.send_advert") as adv:
            done = gps_mod._gps_push_to_mc(46.04, 14.49, 32, mode)
        return done, setc, adv

    def test_radio_only_sets_coords_and_sends_no_advert(self):
        done, setc, adv = self.run_push("radio")
        self.assertEqual(done, ["mc1"])
        setc.assert_called_once()
        adv.assert_not_called()

    def test_local_sets_coords_then_sends_a_non_flood_advert(self):
        done, setc, adv = self.run_push("local")
        self.assertEqual(done, ["mc1"])
        setc.assert_called_once()
        adv.assert_called_once_with("mc1", flood=False)

    def test_flood_sets_coords_then_sends_a_flood_advert(self):
        done, setc, adv = self.run_push("flood")
        self.assertEqual(done, ["mc1"])
        setc.assert_called_once()
        adv.assert_called_once_with("mc1", flood=True)


if __name__ == "__main__":
    unittest.main()
