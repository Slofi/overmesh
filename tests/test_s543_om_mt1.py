"""S543 round OM-MT1 — OverMesh MT side: "heard via" and own-radio firmware/role.

Server side pins:
  * MeshPacket.relay_node reaches OM as dict key "relayNode" (camelCase from
    MessageToDict) and is the LAST BYTE of the relaying node's number; 0 or
    missing = direct / old firmware -> no extra output.
  * One relay byte can match several NodeDB nodes: resolve_mt_relay reports
    "via ? (N candidates)" with every candidate (ordered: heard directly,
    ROUTER/REPEATER, recently heard) and never a certain name.
    ARMED: treating the byte as a full node number finds no match -> FAIL
    "relay byte treated as a full node number"; dropping the ambiguity check
    shows one candidate as certain -> FAIL "1-byte relay shown as certain".
  * A single match shows "via <name>".
  * on_text_receive stores relay_node on chat messages + DB history, on Sense
    entries, and on the node's last-heard state/SSE.
  * Radio firmware/hardware/role come from iface.metadata (DeviceMetadata the
    library fills during connect); missing -> "unknown". Exposed read-only in
    /api/radio/<id>/config and /api/settings/nodes.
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

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-mt1-")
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
from state import (  # noqa: E402
    chat_lock, chat_messages,
    connections, connections_lock,
    mt_last_heard, mt_last_heard_lock, mt_via_mqtt, mt_last_relay,
)
from sense import _sense_lock, _sense_state  # noqa: E402

try:
    from meshtastic.protobuf import config_pb2, localonly_pb2, mesh_pb2
    from meshtastic.node import Node
    HAS_MT = True
except Exception:  # pragma: no cover
    HAS_MT = False

RADIO = "mt1test"


class FakeIface:
    def __init__(self, nodes=None, metadata=None, local_num=0x11223344):
        self.nodes = nodes if nodes is not None else {}
        self.nodesByNum = {}
        self.myInfo = SimpleNamespace(my_node_num=local_num)
        self.metadata = metadata
        self.localNode = SimpleNamespace(channels=[])


def _node(num, long_name, role="CLIENT", hops=1, last_heard=1000):
    return {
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


class RelayParseAndResolveTests(unittest.TestCase):
    def test_packet_relay_node_reads_camelcase_and_snakecase(self):
        self.assertEqual(mesh.packet_relay_node({"relayNode": 0x6a}), 0x6a)
        self.assertEqual(mesh.packet_relay_node({"relay_node": 0x6a}), 0x6a)

    def test_zero_or_missing_relay_shows_nothing(self):
        nodes = {"!a1b2c36a": _node(0xA1B2C36A, "Alpha")}
        for pkt in ({"relayNode": 0}, {"relay_node": 0}, {}, {"relayNode": None}):
            self.assertIsNone(mesh.packet_relay_node(pkt), pkt)
        for relay in (None, 0):
            res = mesh.resolve_mt_relay(relay, nodes)
            self.assertEqual(res["status"], "none", res)
            self.assertEqual(res["label"], "", res)
            self.assertEqual(res["candidates"], [], res)

    def test_two_nodes_ending_in_6a_are_ambiguous_with_both_candidates(self):
        nodes = {
            "!a1b2c36a": _node(0xA1B2C36A, "Alpha", role="CLIENT", hops=1, last_heard=1000),
            "!c0ffee6a": _node(0xC0FFEE6A, "Bravo", role="ROUTER", hops=2, last_heard=900),
        }
        res = mesh.resolve_mt_relay(0x6A, nodes, local_num=0x11223344)
        got = (res["status"], res["label"], [c["name"] for c in res["candidates"]])
        want = ("ambiguous", "via ? (2 candidates)", ["Bravo", "Alpha"])
        self.assertEqual(
            got, want,
            f"got {got}, want {want} — 1-byte relay shown as certain or "
            "relay byte treated as a full node number?",
        )
        self.assertNotIn("Alpha", res["label"])
        self.assertNotIn("Bravo", res["label"])

    def test_one_match_is_named(self):
        nodes = {"!a1b2c36a": _node(0xA1B2C36A, "Alpha")}
        res = mesh.resolve_mt_relay(0x6A, nodes)
        got = (res["status"], res["label"], [c["name"] for c in res["candidates"]])
        self.assertEqual(
            got, ("exact", "via Alpha", ["Alpha"]),
            f"got {got}, want ('exact', 'via Alpha', ['Alpha']) — "
            "relay byte treated as a full node number?",
        )

    def test_candidates_prefer_direct_then_relay_role_then_recent(self):
        nodes = {
            "!0000006a": _node(0x0000006A, "RecentClient", role="CLIENT", hops=2, last_heard=3000),
            "!1111116a": _node(0x1111116A, "DirectClient", role="CLIENT", hops=0, last_heard=1000),
            "!2222226a": _node(0x2222226A, "OldRouter", role="ROUTER", hops=1, last_heard=500),
            "!3333336a": _node(0x3333336A, "NewRepeater", role="REPEATER", hops=2, last_heard=2000),
        }
        res = mesh.resolve_mt_relay(0x6A, nodes)
        names = [c["name"] for c in res["candidates"]]
        self.assertEqual(names[0], "DirectClient", names)
        # Among the rest: relay roles (REPEATER 2000 > ROUTER 500) before plain clients.
        self.assertEqual(names[1:3], ["NewRepeater", "OldRouter"], names)
        self.assertEqual(names[3], "RecentClient", names)

    def test_local_node_is_never_a_relay_candidate(self):
        nodes = {"!a1b2c36a": _node(0xA1B2C36A, "Alpha")}
        res = mesh.resolve_mt_relay(0x6A, nodes, local_num=0xA1B2C36A)
        self.assertEqual(res["status"], "unknown", res)


class StoreAndShowTests(unittest.TestCase):
    def setUp(self):
        self.db_path = str(_TEST_ROOT / f"overmesh_msgs_{RADIO}_{time.time_ns()}.db")
        db.init_msgs_db(self.db_path)
        self.iface = FakeIface(
            nodes={
                "!11223344": _node(0x11223344, "Sender", hops=2),
                "!a1b2c36a": _node(0xA1B2C36A, "Alpha", role="CLIENT", hops=1),
                "!c0ffee6a": _node(0xC0FFEE6A, "Bravo", role="ROUTER", hops=2),
            },
            local_num=0x11223344,
        )
        with connections_lock:
            connections[RADIO] = {"iface": self.iface, "status": "connected",
                                  "msgs_db": self.db_path, "config": {"name": "Test MT"}}
        self.old_sense = dict(_sense_state)
        _sense_state["passive"] = True
        with mt_last_heard_lock:
            for cache in (mt_last_heard, mt_via_mqtt, mt_last_relay):
                for key in [k for k in cache if k[0] == RADIO]:
                    cache.pop(key, None)
        with chat_lock:
            chat_messages[:] = [m for m in chat_messages if m.get("radio_id") != RADIO]

    def tearDown(self):
        _sense_state.clear()
        _sense_state.update(self.old_sense)
        with connections_lock:
            connections.pop(RADIO, None)
        with mt_last_heard_lock:
            for cache in (mt_last_heard, mt_via_mqtt, mt_last_relay):
                for key in [k for k in cache if k[0] == RADIO]:
                    cache.pop(key, None)
        with chat_lock:
            chat_messages[:] = [m for m in chat_messages if m.get("radio_id") != RADIO]

    def _receive(self, packet):
        events = []
        with mock.patch.object(mesh.lora_log, "enabled", return_value=False), \
             mock.patch.object(mesh, "push_to_sse", side_effect=lambda p: events.append(json.loads(p))), \
             mock.patch.object(mesh, "publish_inbound_message"), \
             mock.patch.object(mesh, "handle_bot_command"):
            mesh.on_text_receive(packet, self.iface)
        return events

    def _text_packet(self, text, relay=0x6A, pkt_id=101):
        pkt = {
            "fromId": "!11223344",
            "toId": "^all",
            "channel": 0,
            "id": pkt_id,
            "rxTime": int(time.time()),
            "rxSnr": 7.5,
            "hopStart": 3,
            "hopLimit": 1,
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": text},
        }
        if relay is not None:
            pkt["relayNode"] = relay
        return pkt

    def test_packet_stores_relay_on_message_history_sense_and_last_heard(self):
        events = self._receive(self._text_packet("hello", relay=0x6A))
        with chat_lock:
            msg = [m for m in chat_messages if m.get("radio_id") == RADIO][-1]
        self.assertEqual(msg["relay_node"], 0x6A, msg)
        self.assertEqual(msg["text"], "hello")

        # Stored history row carries relay_node.
        rows = db.load_messages(RADIO)
        self.assertTrue(rows)
        self.assertEqual(rows[-1]["relay_node"], 0x6A, rows[-1])

        # Sense list entry carries the relay byte.
        sense_ev = [e for e in events if e.get("type") == "sense_response"]
        self.assertTrue(sense_ev, events)
        self.assertEqual(sense_ev[-1]["node"]["relay_node"], 0x6A, sense_ev[-1])

        # Node last-heard state + SSE carry the relay byte.
        with mt_last_heard_lock:
            self.assertEqual(mt_last_relay.get((RADIO, "!11223344")), 0x6A)
        nlh = [e for e in events if e.get("type") == "node_last_heard"]
        self.assertTrue(nlh, events)
        self.assertEqual(nlh[-1]["relay_node"], 0x6A, nlh[-1])

    def test_direct_packet_clears_relay_and_stores_null(self):
        self._receive(self._text_packet("first", relay=0x6A, pkt_id=201))
        events = self._receive(self._text_packet("second", relay=0, pkt_id=202))
        with chat_lock:
            msg = [m for m in chat_messages if m.get("radio_id") == RADIO][-1]
        self.assertIsNone(msg["relay_node"], msg)
        rows = db.load_messages(RADIO)
        self.assertIsNone(rows[-1]["relay_node"], rows[-1])
        sense_ev = [e for e in events if e.get("type") == "sense_response"]
        self.assertIsNone(sense_ev[-1]["node"]["relay_node"], sense_ev[-1])
        with mt_last_heard_lock:
            self.assertIsNone(mt_last_relay.get((RADIO, "!11223344")))

    def test_old_db_migrates_relay_node_column(self):
        old_path = str(_TEST_ROOT / f"old_msgs_{time.time_ns()}.db")
        conn = sqlite3.connect(old_path)
        conn.execute("""CREATE TABLE messages (
            id TEXT PRIMARY KEY, from_id TEXT, from_name TEXT, to_id TEXT,
            to_name TEXT, channel INTEGER DEFAULT 0, text TEXT, ts INTEGER,
            sent INTEGER DEFAULT 0, is_dm INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending', radio_id TEXT)""")
        conn.commit()
        conn.close()
        db.init_msgs_db(old_path)
        conn = sqlite3.connect(old_path)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(messages)")]
        conn.close()
        self.assertIn("relay_node", cols, cols)

        with connections_lock:
            connections[RADIO]["msgs_db"] = old_path
        db.save_message({
            "id": "hist-1", "from_id": "!11223344", "from_name": "Sender",
            "to_id": "^all", "to_name": "All", "channel": 0, "text": "stored",
            "ts": 1234, "sent": False, "is_dm": False, "radio_id": RADIO,
            "relay_node": 0x6A,
        })
        rows = db.load_messages(RADIO)
        self.assertEqual(rows[-1]["relay_node"], 0x6A, rows[-1])


@unittest.skipUnless(HAS_MT, "meshtastic package not installed here")
class RadioInfoTests(unittest.TestCase):
    def _meta(self):
        m = mesh_pb2.DeviceMetadata()
        m.firmware_version = "2.7.10.abcdef"
        m.hw_model = mesh_pb2.HardwareModel.HELTEC_WSL_V3
        m.role = config_pb2.Config.DeviceConfig.Role.CLIENT
        return m

    def test_firmware_hardware_role_from_iface_metadata(self):
        info = mesh.get_mt_radio_info(FakeIface(metadata=self._meta()))
        got = (info["firmware_version"], info["hardware_model"], info["role"])
        want = ("2.7.10.abcdef", "Heltec WSL V3", "CLIENT")
        self.assertEqual(got, want, f"got {got}, want {want}")

    def test_router_role_from_metadata(self):
        meta = self._meta()
        meta.role = config_pb2.Config.DeviceConfig.Role.ROUTER
        info = mesh.get_mt_radio_info(FakeIface(metadata=meta))
        self.assertEqual(info["role"], "ROUTER", info)

    def test_without_metadata_is_unknown(self):
        for iface in (FakeIface(metadata=None), SimpleNamespace(), mock.Mock()):
            info = mesh.get_mt_radio_info(iface)
            got = (info["firmware_version"], info["hardware_model"], info["role"])
            want = ("unknown", "unknown", "unknown")
            self.assertEqual(got, want, f"got {got}, want {want}")

    def test_config_api_exposes_read_only_radio_identity(self):
        from routes import radio as radio_routes
        app = Flask(__name__)
        app.register_blueprint(radio_routes.bp)
        client = app.test_client()

        ln = mock.Mock(spec=Node)
        ln.localConfig = localonly_pb2.LocalConfig()
        ln.moduleConfig = localonly_pb2.LocalModuleConfig()
        fake_iface = mock.Mock()
        fake_iface.localNode = ln
        fake_iface.myInfo = SimpleNamespace(my_node_num=0x11223344)
        fake_iface.nodes = {
            "!11223344": {"num": 0x11223344, "user": {"id": "!11223344",
                                                       "longName": "ERA-1", "shortName": "ERA1"}},
        }
        fake_iface.nodesByNum = {}
        fake_iface.metadata = self._meta()
        with mock.patch.object(radio_routes, "get_iface_by_radio", return_value=fake_iface):
            resp = client.get(f"/api/radio/{RADIO}/config")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertEqual(body.get("firmware_version"), "2.7.10.abcdef", body)
        self.assertEqual(body.get("hardware_model"), "Heltec WSL V3", body)
        self.assertEqual(body.get("radio_role"), "CLIENT", body)
        self.assertEqual(body.get("radio_info"), {
            "firmware_version": "2.7.10.abcdef",
            "hardware_model": "Heltec WSL V3",
            "role": "CLIENT",
        })

        fake_iface.metadata = None
        with mock.patch.object(radio_routes, "get_iface_by_radio", return_value=fake_iface):
            resp = client.get(f"/api/radio/{RADIO}/config")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        for key in ("firmware_version", "hardware_model", "radio_role"):
            self.assertEqual(body.get(key), "unknown", f"{key}: {body}")

    def test_settings_nodes_api_exposes_radio_identity_or_unknown(self):
        from routes import settings as settings_routes
        app = Flask(__name__)
        app.register_blueprint(settings_routes.bp)
        client = app.test_client()
        old_nodes = list(settings_routes.CONFIG.get("nodes") or [])
        had_conn = RADIO in connections
        old_conn = connections.get(RADIO)
        try:
            settings_routes.CONFIG["nodes"] = [
                {"id": RADIO, "name": "ERA-1", "port": "/dev/ttyUSB0", "enabled": True},
                {"id": "mt_missing", "name": "NoMeta", "port": "/dev/ttyUSB1", "enabled": True},
            ]
            with connections_lock:
                connections[RADIO] = {
                    "status": "connected", "iface": None,
                    "radio_info": mesh.get_mt_radio_info(FakeIface(metadata=self._meta())),
                }
                connections["mt_missing"] = {"status": "connected", "iface": FakeIface(metadata=None)}
            resp = client.get("/api/settings/nodes")
            self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
            by_id = {n["id"]: n for n in resp.get_json()["nodes"]}
            self.assertEqual(by_id[RADIO]["firmware_version"], "2.7.10.abcdef", by_id[RADIO])
            self.assertEqual(by_id[RADIO]["hardware_model"], "Heltec WSL V3", by_id[RADIO])
            self.assertEqual(by_id[RADIO]["radio_role"], "CLIENT", by_id[RADIO])
            for key in ("firmware_version", "hardware_model", "radio_role"):
                self.assertEqual(by_id["mt_missing"][key], "unknown",
                                 f"{key}: {by_id['mt_missing']}")
        finally:
            settings_routes.CONFIG["nodes"] = old_nodes
            with connections_lock:
                connections.pop("mt_missing", None)
                if had_conn:
                    connections[RADIO] = old_conn
                else:
                    connections.pop(RADIO, None)


if __name__ == "__main__":
    unittest.main()
