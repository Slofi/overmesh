"""S543 round OM-INFO — own-radio Info for Meshtastic (server side).

What this pins:
  * The installed meshtastic protobuf contract: LocalStats has all 15 fields
    (incl. noise_floor); TELEMETRY_APP = 67; a Telemetry with the local_stats
    oneof set is what firmware DeviceTelemetryModule::allocReply() answers.
  * A TELEMETRY_APP LocalStats / deviceMetrics packet from the OWN node
    (from == iface.myInfo.my_node_num) is captured per radio and served by
    /api/radio/<id>/config and /api/radio/<id>/stats, with the LocalStats age.
  * A LocalStats packet from ANY OTHER node is ignored, never shown as ours.
    ARMED: if the sender check accepts any node -> FAIL
    "foreign node's stats shown as ours".
  * Latest values are memory-only (survive a page reload via the API; a process
    restart clears them until the radio sends again).
  * A "fetch now" exists and is LOCAL-ONLY: it sends ONE TELEMETRY_APP
    local_stats request addressed to the radio's own node number
    (destinationId == myInfo.my_node_num) with wantResponse. Firmware
    Router::sendLocal() handles a packet whose to == own node number locally
    (src/mesh/Router.cpp:178-187) and never calls iface->send(), so no LoRa
    transmission happens. No sendTelemetry/sendText/sendPacket is used.
    The firmware rate-limits TELEMETRY_APP from the phone to one per 10 s
    (src/mesh/PhoneAPI.cpp:693-703), mirrored by the 10 s cooldown.
"""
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
from google.protobuf.json_format import MessageToDict

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-info-")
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

import mesh  # noqa: E402
import state  # noqa: E402
from state import connections, connections_lock  # noqa: E402

try:
    from meshtastic.protobuf import localonly_pb2, mesh_pb2, portnums_pb2, telemetry_pb2
    HAS_MT = True
except Exception:  # pragma: no cover
    HAS_MT = False

RADIO = "mtinfotest"
OWN = 0x11223344
OTHER = 0xDEADBEEF
LOCAL_STATS_FIELDS = [
    "uptime_seconds", "channel_utilization", "air_util_tx",
    "num_packets_tx", "num_packets_rx", "num_packets_rx_bad",
    "num_online_nodes", "num_total_nodes", "num_rx_dupe",
    "num_tx_relay", "num_tx_relay_canceled", "heap_total_bytes",
    "heap_free_bytes", "num_tx_dropped", "noise_floor",
]


def _local_stats(**overrides):
    values = dict(
        uptime_seconds=7200,
        channel_utilization=4.5,
        air_util_tx=0.8,
        num_packets_tx=123,
        num_packets_rx=456,
        num_packets_rx_bad=7,
        num_online_nodes=5,
        num_total_nodes=42,
        num_rx_dupe=3,
        num_tx_relay=9,
        num_tx_relay_canceled=1,
        heap_total_bytes=1000,
        heap_free_bytes=500,
        num_tx_dropped=2,
        noise_floor=-105,
    )
    values.update(overrides)
    return telemetry_pb2.LocalStats(**values)


def _device_metrics(**overrides):
    values = dict(
        battery_level=87,
        voltage=4.11,
        channel_utilization=5.0,
        air_util_tx=1.2,
        uptime_seconds=7000,
    )
    values.update(overrides)
    return telemetry_pb2.DeviceMetrics(**values)


def _telemetry_packet(telemetry_msg, from_num=OWN, pkt_id=1):
    return {
        "from": from_num,
        "fromId": f"!{from_num:08x}",
        "to": 0xFFFFFFFF,
        "channel": 0,
        "id": pkt_id,
        "rxTime": int(time.time()),
        "decoded": {
            "portnum": "TELEMETRY_APP",
            "telemetry": MessageToDict(telemetry_msg),
        },
    }


class FakeIface:
    def __init__(self, local_num=OWN, metadata=None):
        self.nodes = {
            f"!{local_num:08x}": {
                "num": local_num,
                "user": {"id": f"!{local_num:08x}", "longName": "Own", "shortName": "OWN"},
            }
        }
        self.nodesByNum = {local_num: self.nodes[f"!{local_num:08x}"]}
        self.myInfo = SimpleNamespace(my_node_num=local_num)
        self.metadata = metadata
        self.localNode = SimpleNamespace(
            channels=[],
            localConfig=localonly_pb2.LocalConfig() if HAS_MT else None,
            moduleConfig=localonly_pb2.LocalModuleConfig() if HAS_MT else None,
        )
        self.sent = []
        self.on_send = None
        self.sendData = mock.Mock(side_effect=self._send_data)
        self.sendTelemetry = mock.Mock(side_effect=lambda *a, **k: self.sent.append(("sendTelemetry", a)))
        self.sendText = mock.Mock(side_effect=lambda *a, **k: self.sent.append(("sendText", a)))
        self.sendPacket = mock.Mock(side_effect=lambda *a, **k: self.sent.append(("sendPacket", a)))

    def _send_data(self, data, **kwargs):
        self.sent.append(("sendData", data, kwargs))
        if self.on_send:
            self.on_send(data, kwargs)


class ProtobufFactsTests(unittest.TestCase):
    @unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
    def test_local_stats_proto_contract_and_request_shape(self):
        fields = [f.name for f in telemetry_pb2.LocalStats.DESCRIPTOR.fields]
        self.assertEqual(fields, LOCAL_STATS_FIELDS,
                         f"got {fields}, want {LOCAL_STATS_FIELDS} — LocalStats contract changed?")
        self.assertEqual(int(portnums_pb2.PortNum.TELEMETRY_APP), 67)

        req = telemetry_pb2.Telemetry()
        req.local_stats.CopyFrom(telemetry_pb2.LocalStats())
        got = (req.WhichOneof("variant"), MessageToDict(req))
        want = ("local_stats", {"localStats": {}})
        self.assertEqual(got, want, f"got {got}, want {want} — request variant changed?")


@unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
class OwnStatsCaptureTests(unittest.TestCase):
    def setUp(self):
        with state.mt_own_stats_cond:
            state.mt_own_stats.clear()
        self.iface = FakeIface()
        with connections_lock:
            connections[RADIO] = {
                "iface": self.iface,
                "status": "connected",
                "config": {"name": "Test MT Info"},
            }

    def tearDown(self):
        with state.mt_own_stats_cond:
            state.mt_own_stats.clear()
        with connections_lock:
            connections.pop(RADIO, None)

    def _receive(self, packet):
        events = []
        with mock.patch.object(mesh.lora_log, "enabled", return_value=False), \
             mock.patch.object(mesh, "push_to_sse", side_effect=lambda p: events.append(json.loads(p))), \
             mock.patch.object(mesh, "publish_inbound_message"), \
             mock.patch.object(mesh, "handle_bot_command"):
            mesh.on_text_receive(packet, self.iface)
        return events

    def _client(self):
        from routes import radio as radio_routes
        app = Flask(__name__)
        app.register_blueprint(radio_routes.bp)
        patch = mock.patch.object(radio_routes, "get_iface_by_radio", return_value=self.iface)
        patch.start()
        self.addCleanup(patch.stop)
        return app.test_client()

    def _check_foreign_not_ours(self):
        body = self._client().get(f"/api/radio/{RADIO}/stats").get_json()
        stats = body.get("stats") or {}
        if stats.get("has_local_stats") or stats.get("device_metrics"):
            self.fail("foreign node's stats shown as ours")

    def test_own_local_stats_is_stored_and_served_with_age(self):
        pkt = _telemetry_packet(telemetry_pb2.Telemetry(local_stats=_local_stats()), OWN)
        self._receive(pkt)

        client = self._client()
        resp = client.get(f"/api/radio/{RADIO}/config")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        stats = resp.get_json().get("stats") or {}
        self.assertTrue(stats.get("has_local_stats"), stats)
        ls = stats.get("local_stats") or {}
        got = (
            ls.get("noise_floor"), ls.get("channel_utilization"), ls.get("air_util_tx"),
            ls.get("num_packets_rx"), ls.get("num_packets_tx"), ls.get("num_packets_rx_bad"),
            ls.get("num_rx_dupe"), ls.get("num_tx_relay"),
            ls.get("num_online_nodes"), ls.get("num_total_nodes"), ls.get("uptime_seconds"),
        )
        want = (-105, 4.5, 0.8, 456, 123, 7, 3, 9, 5, 42, 7200)
        self.assertEqual(got, want, f"got {got}, want {want}")
        self.assertIsNotNone(stats.get("local_stats_ts"), stats)
        self.assertIsNotNone(stats.get("local_stats_age_secs"), stats)
        self.assertLessEqual(stats.get("local_stats_age_secs"), 5, stats)

        resp = client.get(f"/api/radio/{RADIO}/stats")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()["stats"]["local_stats"]["noise_floor"], -105)

    def test_age_comes_from_the_capture_time(self):
        mesh.capture_own_telemetry(
            RADIO,
            {"portnum": "TELEMETRY_APP",
             "telemetry": MessageToDict(telemetry_pb2.Telemetry(local_stats=_local_stats()))},
            {"from": OWN, "fromId": f"!{OWN:08x}"},
            OWN,
            now=1000,
        )
        snap = mesh.get_mt_stats_snapshot(RADIO, now=1180)
        got = (snap.get("local_stats_ts"), snap.get("local_stats_age_secs"))
        want = (1000, 180)
        self.assertEqual(got, want, f"got {got}, want {want} — age text source changed?")

    def test_own_device_metrics_captured_for_battery_and_voltage(self):
        pkt = _telemetry_packet(telemetry_pb2.Telemetry(device_metrics=_device_metrics()), OWN)
        self._receive(pkt)
        stats = self._client().get(f"/api/radio/{RADIO}/stats").get_json()["stats"]
        dm = stats.get("device_metrics") or {}
        got = (dm.get("battery_level"), dm.get("voltage"), dm.get("channel_utilization"),
               dm.get("air_util_tx"), dm.get("uptime_seconds"))
        want = (87, 4.11, 5.0, 1.2, 7000)
        self.assertEqual(got, want, f"got {got}, want {want}")
        self.assertTrue(stats["has_local_stats"] is False,
                        "device metrics must not be mistaken for LocalStats")

    def test_local_stats_survive_a_page_reload_via_the_api(self):
        self._receive(_telemetry_packet(telemetry_pb2.Telemetry(local_stats=_local_stats()), OWN))
        # Two separate API reads (a page reload does exactly this) both see it.
        client = self._client()
        a = client.get(f"/api/radio/{RADIO}/stats").get_json()["stats"]
        b = client.get(f"/api/radio/{RADIO}/config").get_json()["stats"]
        got = (a["local_stats"]["noise_floor"], b["local_stats"]["noise_floor"])
        self.assertEqual(got, (-105, -105), f"got {got}, want values from memory on both reads")

    def test_foreign_node_local_stats_is_never_taken_as_ours(self):
        pkt = _telemetry_packet(telemetry_pb2.Telemetry(local_stats=_local_stats()), OTHER)
        self._receive(pkt)
        self._check_foreign_not_ours()

    def test_foreign_node_device_metrics_is_never_taken_as_ours(self):
        pkt = _telemetry_packet(telemetry_pb2.Telemetry(device_metrics=_device_metrics()), OTHER)
        self._receive(pkt)
        self._check_foreign_not_ours()

    def test_armed_accept_any_node_fails_the_foreign_check(self):
        # Simulate the defect "accept LocalStats from any node": the sender
        # parser reports our own number for every packet. The same check the
        # real test uses must now FAIL with the required message.
        pkt = _telemetry_packet(telemetry_pb2.Telemetry(local_stats=_local_stats()), OTHER)
        with mock.patch.object(mesh, "_mt_packet_from_num", return_value=OWN):
            self._receive(pkt)
            with self.assertRaises(AssertionError) as ctx:
                self._check_foreign_not_ours()
        self.assertIn("foreign node's stats shown as ours", str(ctx.exception))

    def test_no_transmission_on_capture_or_read_paths(self):
        self._receive(_telemetry_packet(telemetry_pb2.Telemetry(local_stats=_local_stats()), OWN))
        client = self._client()
        client.get(f"/api/radio/{RADIO}/config")
        client.get(f"/api/radio/{RADIO}/stats")
        got = (
            self.iface.sendData.call_count,
            self.iface.sendTelemetry.call_count,
            self.iface.sendText.call_count,
            self.iface.sendPacket.call_count,
        )
        self.assertEqual(got, (0, 0, 0, 0),
                         f"got {got}, want all zero — capture/read paths must not send anything")


@unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
class LocalFetchTests(unittest.TestCase):
    def setUp(self):
        with state.mt_own_stats_cond:
            state.mt_own_stats.clear()
        self.iface = FakeIface()
        with connections_lock:
            connections[RADIO] = {
                "iface": self.iface,
                "status": "connected",
                "config": {"name": "Test MT Info"},
            }
        self.client = self._client()

    def tearDown(self):
        with state.mt_own_stats_cond:
            state.mt_own_stats.clear()
        with connections_lock:
            connections.pop(RADIO, None)

    def _client(self):
        from routes import radio as radio_routes
        app = Flask(__name__)
        app.register_blueprint(radio_routes.bp)
        patch = mock.patch.object(radio_routes, "get_iface_by_radio", return_value=self.iface)
        patch.start()
        self.addCleanup(patch.stop)
        return app.test_client()

    def _receive(self, packet):
        with mock.patch.object(mesh.lora_log, "enabled", return_value=False), \
             mock.patch.object(mesh, "push_to_sse"), \
             mock.patch.object(mesh, "publish_inbound_message"), \
             mock.patch.object(mesh, "handle_bot_command"):
            mesh.on_text_receive(packet, self.iface)

    def test_refresh_is_one_local_request_to_the_own_node(self):
        reply = _telemetry_packet(
            telemetry_pb2.Telemetry(local_stats=_local_stats(noise_floor=-101)),
            OWN, pkt_id=99,
        )

        def on_send(data, kwargs):
            self._receive(reply)

        self.iface.on_send = on_send
        resp = self.client.post(f"/api/radio/{RADIO}/stats/refresh")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body.get("fetched"), body)
        self.assertEqual(body["stats"]["local_stats"]["noise_floor"], -101, body)

        self.assertEqual(self.iface.sendData.call_count, 1,
                         "refresh must send exactly one local request")
        _, data, kwargs = self.iface.sent[0]
        self.assertIsInstance(data, telemetry_pb2.Telemetry)
        self.assertEqual(data.WhichOneof("variant"), "local_stats",
                         "the request must carry the local_stats variant firmware answers")
        got = (
            kwargs.get("destinationId"),
            int(kwargs.get("portNum")),
            kwargs.get("wantResponse"),
            kwargs.get("wantAck"),
        )
        want = (OWN, 67, True, False)
        if got[0] != OWN:
            self.fail("MT stats fetch is not addressed to our own node (would transmit over LoRa)")
        self.assertEqual(got, want, f"got {got}, want {want}")
        # It must not use any method that would address the mesh / another node.
        self.assertEqual(
            (self.iface.sendTelemetry.call_count, self.iface.sendText.call_count,
             self.iface.sendPacket.call_count),
            (0, 0, 0),
            "local stats fetch must not use sendTelemetry/sendText/sendPacket",
        )

    def test_refresh_pins_the_firmware_10s_rate_limit(self):
        reply = _telemetry_packet(telemetry_pb2.Telemetry(local_stats=_local_stats()), OWN, pkt_id=98)
        self.iface.on_send = lambda data, kwargs: self._receive(reply)
        first = self.client.post(f"/api/radio/{RADIO}/stats/refresh").get_json()
        self.assertTrue(first.get("fetched"), first)
        second = self.client.post(f"/api/radio/{RADIO}/stats/refresh").get_json()
        self.assertFalse(second.get("fetched"), second)
        self.assertIn("10 s", second.get("error") or "")
        self.assertEqual(self.iface.sendData.call_count, 1,
                         "a second request inside the firmware's 10 s window must not be sent")
        self.assertEqual(mesh._MT_STATS_MIN_REQUEST_INTERVAL, 10.0)

    def test_refresh_refuses_without_an_own_node_number(self):
        self.iface.myInfo = SimpleNamespace(my_node_num=None)
        resp = self.client.post(f"/api/radio/{RADIO}/stats/refresh")
        self.assertEqual(resp.status_code, 503, resp.get_data(as_text=True))
        self.assertIn("node number", resp.get_json().get("error", ""))
        self.assertEqual(self.iface.sendData.call_count, 0)

    def test_refresh_without_reply_returns_the_old_values_and_an_error(self):
        first_reply = _telemetry_packet(telemetry_pb2.Telemetry(local_stats=_local_stats(noise_floor=-99)), OWN, pkt_id=97)
        self.iface.on_send = lambda data, kwargs: self._receive(first_reply)
        self.client.post(f"/api/radio/{RADIO}/stats/refresh")
        self.iface.on_send = None
        # Move past the 10 s cooldown without waiting in real time.
        with state.mt_own_stats_cond:
            state.mt_own_stats[RADIO]["last_fetch_attempt_ts"] = time.time() - 60
        with mock.patch.object(mesh, "_MT_STATS_FETCH_TIMEOUT", 0.01):
            resp = self.client.post(f"/api/radio/{RADIO}/stats/refresh")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertFalse(body.get("fetched"), body)
        self.assertIn("No answer", body.get("error") or "", body)
        self.assertEqual(body["stats"]["local_stats"]["noise_floor"], -99,
                         "a failed refresh must still return the last stored values")


if __name__ == "__main__":
    unittest.main()
