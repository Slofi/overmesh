"""S543 round OM-MT2 — OverMesh MT side: Neighbour Info (who each node hears).

Server side pins:
  * NeighborInfo protobuf fields verified against the installed meshtastic
    library: NeighborInfo = node_id, last_sent_by_id, node_broadcast_interval_secs,
    neighbors; Neighbor = node_id, snr, last_rx_time, node_broadcast_interval_secs;
    portnum NEIGHBORINFO_APP = 71; the library delivers MessageToDict under
    decoded["neighborinfo"] with camelCase keys (nodeId, lastSentById,
    nodeBroadcastIntervalSecs, lastRxTime).
  * A received NEIGHBORINFO_APP packet stores the full neighbour list per
    reporting node per radio in overmesh_prefs.db (table neighbor_reports,
    guarded migration).
  * A newer report from the same node REPLACES the previous one.
    ARMED: appending instead of replacing leaves stale neighbours -> FAIL
    "stale neighbours kept".
  * GET /api/mt/neighbors returns fresh (<= 24 h) reports with NodeDB names
    and the reverse lookup `heard_by`; older reports are hidden.
  * The own radio's Neighbor Info module config is exposed read-only in
    /api/radio/<id>/config and /api/settings/nodes.
  * Nothing is transmitted: no sendData / sendText / requestConfig call on any
    Neighbor Info path.
"""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from flask import Flask
from google.protobuf.json_format import MessageToDict

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-mt2-")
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
import mesh  # noqa: E402
from helpers import get_node_name  # noqa: E402
from state import connections, connections_lock  # noqa: E402

try:
    from meshtastic.protobuf import localonly_pb2, mesh_pb2, portnums_pb2
    HAS_MT = True
except Exception:  # pragma: no cover
    HAS_MT = False

RADIO = "mt2test"
REPORTER = "!11223344"
NEIGHBOUR_A = "!a1b2c36a"
NEIGHBOUR_B = "!c0ffee6a"
UNKNOWN_NODE = "!deadbeef"


class FakeIface:
    def __init__(self, nodes=None, module_config=None, local_num=0x11223344):
        self.nodes = nodes if nodes is not None else {}
        self.nodesByNum = {}
        self.myInfo = SimpleNamespace(my_node_num=local_num)
        self.metadata = None
        self.localNode = SimpleNamespace(channels=[], moduleConfig=module_config)
        self.sent = []
        self.requests = []
        self.sendData = mock.Mock(side_effect=lambda *a, **k: self.sent.append(("sendData", a)))
        self.sendText = mock.Mock(side_effect=lambda *a, **k: self.sent.append(("sendText", a)))
        self.sendPacket = mock.Mock(side_effect=lambda *a, **k: self.sent.append(("sendPacket", a)))
        self.localNode.requestConfig = mock.Mock(
            side_effect=lambda *a, **k: self.requests.append(("requestConfig", a))
        )


def _node(num, long_name, role="CLIENT", hops=1, last_heard=1000, lat=None, lon=None):
    node = {
        "num": num,
        "user": {
            "id": f"!{num:08x}",
            "longName": long_name,
            "shortName": long_name[:4].upper(),
            "role": role,
        },
        "hopsAway": hops,
        "lastHeard": last_heard,
    }
    if lat is not None:
        node["position"] = {"latitude": lat, "longitude": lon}
    return node


def _fake_nodes():
    return {
        REPORTER: _node(0x11223344, "Reporter"),
        NEIGHBOUR_A: _node(0xA1B2C36A, "Alpha"),
        NEIGHBOUR_B: _node(0xC0FFEE6A, "Bravo"),
    }


def _neighbor_info_dict(reporter_num, neighbor_specs, interval=900):
    """Build the decoded dict exactly the way meshtastic's library does."""
    ni = mesh_pb2.NeighborInfo()
    ni.node_id = reporter_num
    ni.last_sent_by_id = reporter_num
    ni.node_broadcast_interval_secs = interval
    for num, snr, last_rx in neighbor_specs:
        nb = ni.neighbors.add()
        nb.node_id = num
        nb.snr = snr
        if last_rx is not None:
            nb.last_rx_time = last_rx
        nb.node_broadcast_interval_secs = interval
    return MessageToDict(ni)


def _neighbor_packet(reporter_id, neighbor_specs, pkt_id=501, rx_time=None):
    reporter_num = int(reporter_id[1:], 16)
    return {
        "fromId": reporter_id,
        "toId": "^all",
        "channel": 0,
        "id": pkt_id,
        "rxTime": int(rx_time if rx_time is not None else time.time()),
        "rxSnr": 6.5,
        "hopStart": 3,
        "hopLimit": 3,
        "decoded": {
            "portnum": "NEIGHBORINFO_APP",
            "neighborinfo": _neighbor_info_dict(reporter_num, neighbor_specs),
        },
    }


class ProtobufFactsTests(unittest.TestCase):
    @unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
    def test_protobuf_fields_match_the_documented_contract(self):
        ni_fields = [f.name for f in mesh_pb2.NeighborInfo.DESCRIPTOR.fields]
        nb_fields = [f.name for f in mesh_pb2.Neighbor.DESCRIPTOR.fields]
        got = (ni_fields, nb_fields, int(portnums_pb2.PortNum.NEIGHBORINFO_APP))
        want = (
            ["node_id", "last_sent_by_id", "node_broadcast_interval_secs", "neighbors"],
            ["node_id", "snr", "last_rx_time", "node_broadcast_interval_secs"],
            71,
        )
        self.assertEqual(got, want, f"got {got}, want {want} — protobuf contract changed?")

    @unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
    def test_parse_real_library_dict_normalises_ids_and_snr(self):
        decoded = {
            "portnum": "NEIGHBORINFO_APP",
            "neighborinfo": _neighbor_info_dict(0x11223344, [
                (0xA1B2C36A, 7.5, 1700000000),
                (0xC0FFEE6A, -12.25, None),
            ]),
        }
        rep = mesh.parse_neighbor_info(
            decoded, {"fromId": REPORTER}, now=1700000500,
        )
        got = (
            rep["reporter_id"],
            rep["received_ts"],
            [(n["node_id"], n["snr"]) for n in rep["neighbors"]],
        )
        want = (
            REPORTER,
            1700000500,
            [(NEIGHBOUR_A, 7.5), (NEIGHBOUR_B, -12.25)],
        )
        self.assertEqual(got, want, f"got {got}, want {want}")

    @unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
    def test_parse_accepts_snake_case_and_rejects_missing_payload(self):
        decoded = {"neighborinfo": {
            "node_id": 0x11223344,
            "last_sent_by_id": 0x11223344,
            "node_broadcast_interval_secs": 14400,
            "neighbors": [{"node_id": 0xA1B2C36A, "snr": 4.0, "last_rx_time": 123}],
        }}
        rep = mesh.parse_neighbor_info(decoded, {}, now=50)
        self.assertEqual(
            (rep["reporter_id"], rep["broadcast_interval_secs"],
             [n["node_id"] for n in rep["neighbors"]]),
            (REPORTER, 14400, [NEIGHBOUR_A]),
            f"got {rep}, want reporter {REPORTER} with {NEIGHBOUR_A}",
        )
        for missing in ({}, {"neighborinfo": None}, {"neighborinfo": {}}, None):
            self.assertIsNone(mesh.parse_neighbor_info(missing, {}), missing)


class StorageApiTests(unittest.TestCase):
    @unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
    def setUp(self):
        db.init_prefs_db()
        with db.get_prefs_db() as conn:
            conn.execute("DELETE FROM neighbor_reports")
        self.iface = FakeIface(nodes=_fake_nodes())
        with connections_lock:
            connections[RADIO] = {
                "iface": self.iface, "status": "connected",
                "config": {"name": "Test MT2"},
            }

    def tearDown(self):
        with connections_lock:
            connections.pop(RADIO, None)
        with db.get_prefs_db() as conn:
            conn.execute("DELETE FROM neighbor_reports")

    def _receive(self, packet):
        events = []
        with mock.patch.object(mesh.lora_log, "enabled", return_value=False), \
             mock.patch.object(mesh, "push_to_sse", side_effect=lambda p: events.append(json.loads(p))), \
             mock.patch.object(mesh, "publish_inbound_message"), \
             mock.patch.object(mesh, "handle_bot_command"):
            mesh.on_text_receive(packet, self.iface)
        return events

    def _api(self):
        from routes import nodes as nodes_routes
        app = Flask(__name__)
        app.register_blueprint(nodes_routes.bp)
        client = app.test_client()
        resp = client.get("/api/mt/neighbors")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return resp.get_json()

    def test_neighborinfo_packet_stores_the_list_per_radio(self):
        events = self._receive(_neighbor_packet(REPORTER, [
            (0xA1B2C36A, 7.5, 1700000000),
            (0xC0FFEE6A, -12.25, None),
        ], pkt_id=601))
        stored = db.load_neighbor_reports(radio_id=RADIO)
        got = (
            len(stored),
            stored[0]["reporter_id"] if stored else None,
            [(n["node_id"], n["snr"]) for n in stored[0]["neighbors"]] if stored else [],
        )
        want = (1, REPORTER, [(NEIGHBOUR_A, 7.5), (NEIGHBOUR_B, -12.25)])
        self.assertEqual(got, want, f"got {got}, want {want} — packet did not store the list")
        self.assertGreater(stored[0]["received_ts"], 0, stored[0])
        # SSE tells the page a report arrived (for the popup/map refresh).
        self.assertTrue(any(e.get("type") == "neighbor_report" for e in events), events)

        body = self._api()
        rep = next((r for r in body["reports"] if r["reporter_id"] == REPORTER), None)
        self.assertIsNotNone(rep, body)
        self.assertEqual(body["max_age_secs"], 24 * 3600, body)
        got_names = [(n["node_id"], n["name"]) for n in rep["neighbors"]]
        want_names = [(NEIGHBOUR_A, "Alpha"), (NEIGHBOUR_B, "Bravo")]
        self.assertEqual(got_names, want_names,
                         f"got {got_names}, want {want_names} — NodeDB names not resolved")
        # Reverse lookup: who lists each neighbour.
        heard_by_a = body["heard_by"].get(NEIGHBOUR_A) or []
        self.assertEqual([h["reporter_id"] for h in heard_by_a], [REPORTER],
                         f"got {heard_by_a}, want reporter {REPORTER} in heard_by")

    def test_newer_report_replaces_previous_and_keeps_no_stale_neighbours(self):
        self._receive(_neighbor_packet(REPORTER, [(0xA1B2C36A, 7.5, None)], pkt_id=701))
        self._receive(_neighbor_packet(REPORTER, [(0xC0FFEE6A, -3.0, None)], pkt_id=702))
        stored = db.load_neighbor_reports(radio_id=RADIO)
        rep_ids = [r["reporter_id"] for r in stored]
        got_neighbors = [n["node_id"] for r in stored for n in r["neighbors"]]
        want_neighbors = [NEIGHBOUR_B]
        got = (rep_ids, got_neighbors)
        want = ([REPORTER], want_neighbors)
        self.assertEqual(
            got, want,
            f"got {got}, want {want} — stale neighbours kept",
        )
        body = self._api()
        api_reps = [r for r in body["reports"] if r["reporter_id"] == REPORTER]
        api_neighbors = [n["node_id"] for r in api_reps for n in r["neighbors"]]
        self.assertEqual(
            (len(api_reps), api_neighbors), (1, want_neighbors),
            f"got {(len(api_reps), api_neighbors)}, want {(1, want_neighbors)} — stale neighbours kept",
        )
        # The replaced neighbour is no longer in the reverse lookup.
        self.assertFalse(body["heard_by"].get(NEIGHBOUR_A),
                         f"got {body['heard_by'].get(NEIGHBOUR_A)}, want none — stale neighbours kept")

    def test_names_fall_back_to_the_node_id_and_reverse_lookup_is_complete(self):
        # Reporter lists one known node and one not in NodeDB; a second reporter
        # lists the first reporter (reverse lookup in the other direction).
        other_reporter = "!55667788"
        self.iface.nodes[other_reporter] = _node(0x55667788, "Other")
        self._receive(_neighbor_packet(REPORTER, [
            (0xA1B2C36A, 6.0, None), (0xDEADBEEF, 2.5, None),
        ], pkt_id=711))
        self._receive(_neighbor_packet(other_reporter, [
            (0x11223344, 8.0, None),
        ], pkt_id=712))
        body = self._api()
        rep = next(r for r in body["reports"] if r["reporter_id"] == REPORTER)
        by_id = {n["node_id"]: n for n in rep["neighbors"]}
        got = (by_id[NEIGHBOUR_A]["name"], by_id[UNKNOWN_NODE]["name"])
        want = ("Alpha", UNKNOWN_NODE)
        self.assertEqual(got, want, f"got {got}, want {want} — id fallback broken")
        reporters_for_reporter = [h["reporter_name"] for h in body["heard_by"].get(REPORTER, [])]
        self.assertEqual(reporters_for_reporter, ["Other"],
                         f"got {reporters_for_reporter}, want ['Other'] in reverse lookup")

    def test_reports_older_than_24h_are_hidden(self):
        now = int(time.time())
        db.save_neighbor_report(RADIO, {
            "reporter_id": REPORTER, "reporter_num": 0x11223344,
            "neighbors": [{"node_id": NEIGHBOUR_A, "snr": 5.0}],
            "received_ts": now - 25 * 3600,
        })
        fresh_reporter = "!55667788"
        db.save_neighbor_report(RADIO, {
            "reporter_id": fresh_reporter, "reporter_num": 0x55667788,
            "neighbors": [{"node_id": NEIGHBOUR_B, "snr": 5.0}],
            "received_ts": now - 3600,
        })
        body = self._api()
        got = sorted(r["reporter_id"] for r in body["reports"] if r["radio_id"] == RADIO)
        want = [fresh_reporter]
        self.assertEqual(got, want, f"got {got}, want {want} — old report shown past 24 h")
        # The DB helper enforces the same 24 h rule when asked.
        fresh = db.load_neighbor_reports(radio_id=RADIO, max_age_secs=24 * 3600, now=now)
        self.assertEqual([r["reporter_id"] for r in fresh], [fresh_reporter],
                         f"got {fresh}, want only {fresh_reporter}")
        # The old row is retained (not deleted), just hidden.
        all_rows = db.load_neighbor_reports(radio_id=RADIO)
        self.assertEqual(len(all_rows), 2, f"got {all_rows}, want 2 stored rows")

    def test_guarded_migration_creates_and_upgrades_the_table(self):
        with db.get_prefs_db() as conn:
            conn.execute("DROP TABLE neighbor_reports")
            # Simulate an older partial table: init_prefs_db must add the
            # guarded columns without losing the existing rows.
            conn.execute(
                "CREATE TABLE neighbor_reports ("
                "radio_id TEXT NOT NULL, reporter_id TEXT NOT NULL, "
                "neighbors_json TEXT NOT NULL DEFAULT '[]', "
                "PRIMARY KEY (radio_id, reporter_id))"
            )
            conn.execute(
                "INSERT INTO neighbor_reports (radio_id, reporter_id, neighbors_json) "
                "VALUES (?,?,?)",
                (RADIO, REPORTER, json.dumps([{"node_id": NEIGHBOUR_A, "snr": 1.0}])),
            )
        db.init_prefs_db()
        with db.get_prefs_db() as conn:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(neighbor_reports)")]
        for col in ("reporter_num", "last_sent_by_id", "broadcast_interval_secs",
                    "neighbors_json", "received_ts"):
            self.assertIn(col, cols, f"got {cols}, want guarded migration to add {col}")
        rows = db.load_neighbor_reports(radio_id=RADIO)
        self.assertEqual(rows[0]["neighbors"][0]["node_id"], NEIGHBOUR_A,
                         f"got {rows}, want the existing row kept through migration")
        # Put the full schema + clean state back for any later tests.
        with db.get_prefs_db() as conn:
            conn.execute("DELETE FROM neighbor_reports")

    def test_nothing_is_transmitted_on_any_neighborinfo_path(self):
        self._receive(_neighbor_packet(REPORTER, [(0xA1B2C36A, 7.5, None)], pkt_id=801))
        self._api()
        from routes import radio as radio_routes
        from routes import settings as settings_routes
        app = Flask(__name__)
        app.register_blueprint(radio_routes.bp)
        app.register_blueprint(settings_routes.bp)
        client = app.test_client()
        # moduleConfig readable, so the config endpoint actually reads it
        self.iface.localNode.moduleConfig = localonly_pb2.LocalModuleConfig()
        self.iface.localNode.moduleConfig.neighbor_info.enabled = True
        self.iface.localNode.moduleConfig.neighbor_info.update_interval = 14400
        resp = client.get(f"/api/radio/{RADIO}/config")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        old_nodes = list(settings_routes.CONFIG.get("nodes") or [])
        try:
            settings_routes.CONFIG["nodes"] = [
                {"id": RADIO, "name": "Test MT2", "port": "/dev/ttyUSB0", "enabled": True},
            ]
            resp = client.get("/api/settings/nodes")
            self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        finally:
            settings_routes.CONFIG["nodes"] = old_nodes
        got = (list(self.iface.sent), list(self.iface.requests))
        want = ([], [])
        self.assertEqual(got, want, f"got {got}, want {want} — neighbour info sent something over the air")

    def test_own_radio_neighbor_info_config_is_read_only(self):
        self.iface.localNode.moduleConfig = localonly_pb2.LocalModuleConfig()
        ni = self.iface.localNode.moduleConfig.neighbor_info
        ni.enabled = True
        ni.update_interval = 14400
        ni.transmit_over_lora = True

        from routes import radio as radio_routes
        from routes import settings as settings_routes
        app = Flask(__name__)
        app.register_blueprint(radio_routes.bp)
        app.register_blueprint(settings_routes.bp)
        client = app.test_client()

        resp = client.get(f"/api/radio/{RADIO}/config")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        got = (body.get("neighbor_info_readable"), body.get("neighbor_info_enabled"),
               body.get("neighbor_info_interval"), body.get("neighbor_info_transmit_lora"))
        want = (True, True, 14400, True)
        self.assertEqual(got, want, f"got {got}, want {want} in /api/radio/config")

        old_nodes = list(settings_routes.CONFIG.get("nodes") or [])
        try:
            settings_routes.CONFIG["nodes"] = [
                {"id": RADIO, "name": "Test MT2", "port": "/dev/ttyUSB0", "enabled": True},
            ]
            resp = client.get("/api/settings/nodes")
            self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
            row = resp.get_json()["nodes"][0]
            got = (row.get("neighbor_info_readable"), row.get("neighbor_info_enabled"),
                   row.get("neighbor_info_interval"))
            want = (True, True, 14400)
            self.assertEqual(got, want, f"got {got}, want {want} in /api/settings/nodes")
        finally:
            settings_routes.CONFIG["nodes"] = old_nodes
        self.assertEqual(self.iface.requests, [],
                         f"got {self.iface.requests}, want [] — config read requested something")

        # Unreadable module config -> readable False / None (not a made-up "off").
        self.iface.localNode.moduleConfig = None
        resp = client.get(f"/api/radio/{RADIO}/config")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        got = (body.get("neighbor_info_readable"), body.get("neighbor_info_enabled"),
               body.get("neighbor_info_interval"))
        want = (False, None, None)
        self.assertEqual(got, want, f"got {got}, want {want} when moduleConfig is unreadable")

    def test_sse_payload_and_store_never_touch_the_radio(self):
        # Direct sanity check of the store helper: it persists and returns the
        # report, and the raw interface mock saw zero writes.
        decoded = {"neighborinfo": _neighbor_info_dict(0x11223344, [(0xA1B2C36A, 3.5, None)])}
        rep = mesh.store_neighbor_info(decoded, {"fromId": REPORTER}, RADIO, now=1234)
        self.assertEqual(rep["received_ts"], 1234, rep)
        stored = db.load_neighbor_reports(radio_id=RADIO)
        self.assertEqual(stored[0]["received_ts"], 1234, stored)
        self.assertEqual((self.iface.sent, self.iface.requests), ([], []),
                         "store_neighbor_info must not transmit")


if __name__ == "__main__":
    unittest.main()
