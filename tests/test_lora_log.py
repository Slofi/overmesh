"""LoRa heard-log (S541 round L): every packet the radios hear, one text file per day.

Filip, 2026-12-13: *"I want a logging of all OM activities, well not all, but all
LoRa transmitions heard ... stored in a legible, plain text, prefferably in a table,
organized by date/time."*

What this file pins:
  * the fixed-width row (all KINDS, alignment, the "…" cut, newlines, unknowns);
  * the local-day filename at midnight edges;
  * the bounded queue: drops and counts when full, never waits; off means nothing;
  * the single writer: right day file, header exactly once, errors counted;
  * prune: only old files matching ^YYYY-MM-DD.txt$, nothing else, nothing outside;
  * the two routes: list order/size/mtime, text/plain, 404 for every bad name and
    for a symlink escaping the folder;
  * the session gate covers both routes;
  * the in-app updater ignores lora-logs/ (and .gitignore contains it);
  * the radio handlers only enqueue (source check).
"""

import builtins
import json
import os
import queue
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

_TEST_DIR = tempfile.TemporaryDirectory(prefix="overmesh-lora-log-")
_ROOT = Path(_TEST_DIR.name)
_CONFIG_PATH = _ROOT / "config.json"
_DATA_DIR = _ROOT / "data"
_DATA_DIR.mkdir(parents=True, exist_ok=True)
_CONFIG_PATH.write_text(
    json.dumps({"nodes": [], "mc_nodes": [], "app": {}, "gps": {}, "silent_mode": False}),
    encoding="utf-8",
)
os.environ.setdefault("OVERMESH_CONFIG", str(_CONFIG_PATH))
os.environ.setdefault("OVERMESH_DATA_DIR", str(_DATA_DIR))

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import lora_log  # noqa: E402
import routes.lora_log as lora_log_routes  # noqa: E402
import routes.settings as settings_routes  # noqa: E402
from flask import Flask  # noqa: E402

TS = datetime(2026, 12, 13, 14, 5, 9).timestamp()


def _render(fields, ts=TS):
    return lora_log.format_row(
        ts, fields["net"], fields["radio"], fields["kind"], fields["type"],
        fields["route"], fields["sender"], fields["hops"], fields["path"],
        fields["rssi"], fields["snr"], fields["detail"],
    )


def _cells(line):
    return line.split(" | ")


def _sep_positions(line):
    positions, start = [], 0
    while True:
        index = line.find(" | ", start)
        if index < 0:
            return positions
        positions.append(index)
        start = index + 1


class RowFormattingTests(unittest.TestCase):
    def test_header_carries_every_column_in_the_agreed_order(self):
        got = [name for name, _w, _a in lora_log.COLUMNS]
        want = ["TIME", "NET", "RADIO", "KIND", "TYPE", "ROUTE", "FROM", "HOPS",
                "PATH", "RSSI", "SNR", "DETAIL"]
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — column order is the contract")

    def test_rows_line_up_with_the_header(self):
        fields = {
            "net": "MC", "radio": "ERA-3", "kind": "RX", "type": "GRP_TXT",
            "route": "FLOOD", "sender": "EDA1 564f7689", "hops": "2",
            "path": "aa>bb", "rssi": "-95", "snr": "5.25", "detail": "-",
        }
        row = _render(fields)
        self.assertEqual(
            _sep_positions(row), _sep_positions(lora_log.HEADER_LINE),
            f"got separator positions {_sep_positions(row)!r}, want "
            f"{_sep_positions(lora_log.HEADER_LINE)!r} — every fixed column must line up",
        )

    def test_each_kind_formats_through_its_builder(self):
        rx = lora_log.mc_rx_fields({"payload_typename": "TRACE", "path_len": 0}, "ERA-3")
        msg = lora_log.mc_message_fields({"pubkey_pre": "564f7689", "channel_idx": 0,
                                          "text": "hi"}, "ERA-3", channel_name="slovenija")
        adv = lora_log.mc_advert_fields({"adv_name": "RPTR", "type": 2}, "ERA-3", "abcd" * 16)
        mt = lora_log.mt_packet_fields(
            {"fromId": "!a1b2c3d4", "toId": "^all", "decoded": {
                "portnum": "TEXT_MESSAGE_APP", "text": "hi"}}, "EDC-1")
        got = [rx["kind"], msg["kind"], adv["kind"], mt["kind"]]
        want = ["RX", "MSG", "ADV", "MSG"]
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — KIND names each event shape")
        for fields in (rx, msg, adv, mt):
            line = _render(fields)
            self.assertEqual(_cells(line)[3].strip(), fields["kind"],
                             f"got {line!r}, want KIND column {fields['kind']!r}")

    def test_mc_message_dm_keeps_its_sender_prefix_and_detail(self):
        dm = lora_log.mc_message_fields(
            {"pubkey_prefix": "aabbccdd", "text": "hi", "path_len": 255},
            "ERA-3", subtype="dm")
        channel = lora_log.mc_message_fields(
            {"pubkey_pre": "564f7689", "channel_idx": 1, "text": "zdravo\nsvet"},
            "ERA-3", channel_name="slovenija")
        got = {"dm_sender": dm["sender"], "dm_detail": dm["detail"], "dm_hops": dm["hops"],
               "chan_sender": channel["sender"], "chan_detail": channel["detail"]}
        want = {"dm_sender": "aabbccdd", "dm_detail": "DM: hi", "dm_hops": "0",
                "chan_sender": "564f7689", "chan_detail": "#slovenija: zdravo svet"}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — DM uses pubkey_prefix, 255 = direct")

    def test_a_too_long_cell_is_cut_with_an_ellipsis_and_never_wraps(self):
        fields = {
            "net": "MC", "radio": "R" * 40, "kind": "RX", "type": "T" * 40,
            "route": "F" * 40, "sender": "S" * 40, "hops": "1",
            "path": "P" * 60, "rssi": "-1", "snr": "1", "detail": "-",
        }
        row = _render(fields)
        self.assertNotIn("\n", row, f"got {row!r}, want one line — a cell must never wrap")
        cells = _cells(row)
        radio = cells[2]
        self.assertEqual(len(radio), 12, f"got length {len(radio)} ({radio!r}), want 12")
        self.assertTrue(radio.endswith("…"), f"got {radio!r}, want a trailing '…'")
        path = cells[8]
        self.assertEqual(len(path), 22, f"got length {len(path)} ({path!r}), want 22")
        self.assertTrue(path.endswith("…"), f"got {path!r}, want a trailing '…'")

    def test_newlines_and_tabs_in_a_text_become_spaces(self):
        fields = {
            "net": "MC", "radio": "ERA-3", "kind": "MSG", "type": "GRP_TXT",
            "route": "FLOOD", "sender": "EDA1 564f7689", "hops": "0",
            "path": "-", "rssi": "-90", "snr": "6", "detail": "hello\nworld\tagain\r!",
        }
        line = _render(fields)
        self.assertNotIn("\n", line, f"got {line!r}, want no embedded newline")
        self.assertNotIn("\t", line, f"got {line!r}, want no embedded tab")
        self.assertIn("hello world again !", line,
                      f"got {line!r}, want the text flattened with spaces")

    def test_unknown_values_are_dash_and_hops_is_question_mark(self):
        fields = lora_log.mc_rx_fields({}, "ERA-3")
        line = _render(fields)
        cells = _cells(line)
        got = {"type": cells[4].strip(), "route": cells[5].strip(), "sender": cells[6].strip(),
               "hops": cells[7].strip(), "rssi": cells[9].strip(), "snr": cells[10].strip()}
        want = {"type": "-", "route": "-", "sender": "?", "hops": "?", "rssi": "-", "snr": "-"}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — unknown values are explicit")

    def test_detail_is_free_length(self):
        long_detail = "x" * 300
        fields = {
            "net": "MT", "radio": "EDC-1", "kind": "RX", "type": "POSITION_APP",
            "route": "direct", "sender": "a1b2c3d4", "hops": "0", "path": "-",
            "rssi": "-80", "snr": "9", "detail": long_detail,
        }
        line = _render(fields)
        self.assertIn(long_detail, line,
                      f"got a {len(line)}-char row, want the last column free at {len(long_detail)} chars")


class DayFileTests(unittest.TestCase):
    def test_local_midnight_belongs_to_the_new_day(self):
        midnight = datetime(2026, 3, 29, 0, 0, 0).timestamp()
        got = [lora_log.day_filename(midnight), lora_log.day_filename(midnight - 1)]
        want = ["2026-03-29.txt", "2026-03-28.txt"]
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — local midnight edges")

    def test_year_boundary(self):
        last = datetime(2026, 12, 31, 23, 59, 59).timestamp()
        first = datetime(2027, 1, 1, 0, 0, 0).timestamp()
        got = [lora_log.day_filename(last), lora_log.day_filename(first)]
        want = ["2026-12-31.txt", "2027-01-01.txt"]
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — new year is a new file")


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.q = queue.Queue(maxsize=3)
        self._old_queue, self._old_writer = lora_log._queue, lora_log._writer
        lora_log._queue, lora_log._writer = self.q, None
        lora_log._dropped = 0
        self.addCleanup(self._restore)

    def _restore(self):
        lora_log._queue, lora_log._writer = self._old_queue, self._old_writer
        lora_log._dropped = 0

    def test_a_full_queue_drops_the_newest_rows_and_counts_them(self):
        fields = lora_log.mc_rx_fields({"payload_typename": "PATH"}, "ERA-3")
        with mock.patch.object(lora_log, "_ensure_writer"):
            accepted = [lora_log.record(fields) for _ in range(8)]
        got = {"accepted": accepted.count(True), "dropped": lora_log.dropped_count(),
               "queued": self.q.qsize()}
        want = {"accepted": 3, "dropped": 5, "queued": 3}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — full queue drops, never waits")

    def test_a_disabled_logger_does_nothing_at_all(self):
        with mock.patch.dict(lora_log.CONFIG, {"app": {"lora_log": False}}), \
             mock.patch.object(lora_log, "_ensure_writer") as ensure, \
             mock.patch.object(lora_log, "mc_rx_fields") as builder:
            accepted = lora_log.log_mc_rx("ERA-3", {"payload_typename": "PATH"})
        got = {"accepted": accepted, "queued": self.q.qsize(),
               "writer_started": ensure.called, "formatted": builder.called}
        want = {"accepted": False, "queued": 0, "writer_started": False, "formatted": False}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — OFF must not even format")


class MtPacketTests(unittest.TestCase):
    def setUp(self):
        self.q = queue.Queue(maxsize=10)
        self._old_queue, self._old_writer = lora_log._queue, lora_log._writer
        lora_log._queue, lora_log._writer = self.q, None
        lora_log._mt_seen.clear()
        lora_log._build_errors.clear()
        lora_log._warned_build_kinds.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        lora_log._queue, lora_log._writer = self._old_queue, self._old_writer
        lora_log._mt_seen.clear()

    def test_text_packet_details(self):
        direct = {"fromId": "!a1b2c3d4", "toId": "^all", "rxRssi": -101, "rxSnr": 5.25,
                  "hopStart": 3, "hopLimit": 2,
                  "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "hi there"}}
        dm = dict(direct, toId="!12345678", decoded={"portnum": "TEXT_MESSAGE_APP", "text": "hi"})
        pos = {"fromId": "!a1b2c3d4", "toId": "^all",
               "decoded": {"portnum": "POSITION_APP",
                           "position": {"latitude": 46.1, "longitude": 14.5}}}
        node = {"fromId": "!a1b2c3d4", "toId": "^all",
                "decoded": {"portnum": "NODEINFO_APP", "user": {"longName": "EDA-1"}}}
        tele = {"fromId": "!a1b2c3d4", "toId": "^all",
                "decoded": {"portnum": "TELEMETRY_APP", "telemetry": {
                    "deviceMetrics": {"batteryLevel": 88, "voltage": 4.12}}}}
        other = {"fromId": "!a1b2c3d4", "toId": "^all", "decoded": {"portnum": "PRIVATE_APP"}}
        got = {
            "direct": lora_log.mt_packet_fields(direct, "EDC-1")["detail"],
            "dm": lora_log.mt_packet_fields(dm, "EDC-1")["detail"],
            "position": lora_log.mt_packet_fields(pos, "EDC-1")["detail"],
            "nodeinfo": lora_log.mt_packet_fields(node, "EDC-1")["detail"],
            "telemetry": lora_log.mt_packet_fields(tele, "EDC-1")["detail"],
            "other": lora_log.mt_packet_fields(other, "EDC-1")["detail"],
            "other_kind": lora_log.mt_packet_fields(other, "EDC-1")["kind"],
            "hops": lora_log.mt_packet_fields(direct, "EDC-1")["hops"],
            "sender": lora_log.mt_packet_fields(direct, "EDC-1")["sender"],
        }
        want = {
            "direct": "hi there",
            "dm": "to=!12345678: hi",
            "position": "46.1,14.5",
            "nodeinfo": "EDA-1",
            "telemetry": "battery=88%, voltage=4.12V",
            "other": "-",
            "other_kind": "RX",
            "hops": "1",
            "sender": "a1b2c3d4",
        }
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — MT DETAIL per portnum")

    def test_the_same_packet_object_is_logged_once(self):
        packet = {"id": 7, "rxTime": 100, "fromId": "!a1b2c3d4", "toId": "^all",
                  "decoded": {"portnum": "POSITION_APP"}}
        with mock.patch.object(lora_log, "_ensure_writer"):
            first = lora_log.log_mt_packet("EDC-1", packet)
            second = lora_log.log_mt_packet("EDC-1", packet)
        got = {"first": first, "second": second, "queued": self.q.qsize()}
        want = {"first": True, "second": False, "queued": 1}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — dual-topic delivery must not double-log")

    def test_two_receptions_of_the_same_wire_packet_are_two_rows(self):
        packet = {"id": 7, "rxTime": 100, "fromId": "!a1b2c3d4", "toId": "^all",
                  "decoded": {"portnum": "POSITION_APP"}}
        with mock.patch.object(lora_log, "_ensure_writer"):
            first = lora_log.log_mt_packet("EDC-1", packet)
            second = lora_log.log_mt_packet("EDC-1", dict(packet))
        got = {"first": first, "second": second, "queued": self.q.qsize()}
        want = {"first": True, "second": True, "queued": 2}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — a retransmission heard twice is two rows")

    def test_a_malformed_packet_never_raises(self):
        with mock.patch.object(lora_log, "_ensure_writer"):
            accepted = lora_log.log_mt_packet("EDC-1", {"decoded": "not-a-dict"})
        got = {"accepted": accepted, "errors": lora_log.build_error_counts().get("AttributeError")}
        want = {"accepted": False, "errors": 1}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — the logger must never break the handler")


class WriterTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="lora-log-write-")
        self.addCleanup(self.dir.cleanup)
        self._dir_patch = mock.patch.object(lora_log, "LORA_LOG_DIR", self.dir.name)
        self._dir_patch.start()
        self.addCleanup(self._dir_patch.stop)
        self.q = queue.Queue(maxsize=100)
        self._old_queue, self._old_writer = lora_log._queue, lora_log._writer
        lora_log._queue, lora_log._writer = self.q, None
        lora_log._dropped = 0
        lora_log._write_errors.clear()
        lora_log._warned_error_kinds.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        lora_log._queue, lora_log._writer = self._old_queue, self._old_writer
        lora_log._dropped = 0

    def _record(self, ts, detail="-" , kind="RX"):
        fields = {
            "net": "MC", "radio": "ERA-3", "kind": kind, "type": "GRP_TXT",
            "route": "FLOOD", "sender": "EDA1 564f7689", "hops": "1",
            "path": "aa>bb", "rssi": "-95", "snr": "5.25", "detail": detail,
        }
        self.assertTrue(lora_log.record(fields, ts=ts), f"record({ts!r}) was refused while enabled")
        self.assertTrue(lora_log.flush(5), "flush timed out: writer did not drain the queue")

    def _read(self, ts):
        path = os.path.join(self.dir.name, lora_log.day_filename(ts))
        self.assertTrue(os.path.exists(path), f"got no file {path!r}, want the day file")
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_appends_to_the_right_day_file_with_one_header(self):
        day1 = datetime(2026, 12, 12, 22, 0, 0).timestamp()
        day2 = datetime(2026, 12, 13, 9, 0, 0).timestamp()
        self._record(day1, "first")
        self._record(day2, "second")
        self._record(day2, "third")
        text1, text2 = self._read(day1), self._read(day2)
        got = {
            "day1_headers": text1.count(lora_log.HEADER_LINE),
            "day1_rulers": text1.count(lora_log.RULER_LINE),
            "day1_first": "first" in text1,
            "day2_headers": text2.count(lora_log.HEADER_LINE),
            "day2_rulers": text2.count(lora_log.RULER_LINE),
            "day2_rows": sum(1 for line in text2.splitlines() if "second" in line or "third" in line),
        }
        want = {"day1_headers": 1, "day1_rulers": 1, "day1_first": True,
                "day2_headers": 1, "day2_rulers": 1, "day2_rows": 2}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — one header per file, rows to their day")

    def test_a_write_error_is_counted_and_warned_once_per_kind(self):
        fields = {
            "net": "MC", "radio": "ERA-3", "kind": "RX", "type": "GRP_TXT",
            "route": "FLOOD", "sender": "? ", "hops": "1",
            "path": "-", "rssi": "-95", "snr": "5", "detail": "-",
        }
        with mock.patch.object(lora_log, "_ensure_writer"):
            # Queue both rows before the writer starts, so they form ONE batch:
            # one failed write, one warning — not one per row.
            lora_log.record(fields, ts=TS)
            lora_log.record(fields, ts=TS)
        with mock.patch.object(builtins, "open", side_effect=OSError("disk full")), \
             self.assertLogs("lora_log", level="WARNING") as logs:
            self.assertTrue(lora_log.flush(5), "flush timed out: writer did not drain the queue")
        got = {"errors": lora_log.write_error_counts().get("OSError"), "warnings": len(logs.records)}
        want = {"errors": 1, "warnings": 1}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — one warning per kind, not per row")


class PruneTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="lora-log-prune-")
        self.addCleanup(self.dir.cleanup)
        self._dir_patch = mock.patch.object(lora_log, "LORA_LOG_DIR", self.dir.name)
        self._dir_patch.start()
        self.addCleanup(self._dir_patch.stop)

    def _file(self, name):
        path = os.path.join(self.dir.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write("x")
        return path

    def test_deletes_only_old_matching_files(self):
        old = self._file("2026-09-13.txt")        # 91 days before 2026-12-13
        edge = self._file("2026-09-14.txt")       # exactly 90 days
        new = self._file("2026-12-13.txt")
        other = self._file("notes.txt")
        directory = os.path.join(self.dir.name, "2020-01-01.txt")
        os.mkdir(directory)
        outside = self._file("outside.txt")
        escape = os.path.join(self.dir.name, "2019-01-01.txt")
        os.symlink(outside, escape)

        removed = lora_log.prune(90, today=date(2026, 12, 13))

        got = {"removed": removed, "old": os.path.exists(old), "edge": os.path.exists(edge),
               "new": os.path.exists(new), "other": os.path.exists(other),
               "directory": os.path.isdir(directory), "outside": os.path.exists(outside),
               "symlink_target": os.path.exists(outside)}
        want = {"removed": 1, "old": False, "edge": True, "new": True, "other": True,
                "directory": True, "outside": True, "symlink_target": True}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — only old matching files go")

    def test_zero_days_keeps_everything(self):
        old = self._file("2020-01-01.txt")
        got = {"removed": lora_log.prune(0, today=date(2026, 12, 13)), "exists": os.path.exists(old)}
        want = {"removed": 0, "exists": True}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — 0 means keep for ever")

    def test_default_days_comes_from_the_live_config(self):
        old = self._file("2020-01-01.txt")
        with mock.patch.dict(lora_log.CONFIG, {"app": {"lora_log_days": 90}}):
            removed = lora_log.prune(today=date(2026, 12, 13))
        got = {"removed": removed, "exists": os.path.exists(old)}
        want = {"removed": 1, "exists": False}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — app.lora_log_days drives the prune")


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="lora-log-routes-")
        self.addCleanup(self.dir.cleanup)
        self._dir_patch = mock.patch.object(lora_log, "LORA_LOG_DIR", self.dir.name)
        self._dir_patch.start()
        self.addCleanup(self._dir_patch.stop)
        self.app = Flask(__name__)
        self.app.register_blueprint(lora_log_routes.bp)
        self.client = self.app.test_client()

    def _write(self, name, text):
        with open(os.path.join(self.dir.name, name), "w", encoding="utf-8") as f:
            f.write(text)

    def test_list_is_newest_first_with_size_and_change_time(self):
        self._write("2026-12-11.txt", "x")
        self._write("2026-12-13.txt", "y" * 2048)
        self._write("notes.txt", "not a day file")
        resp = self.client.get("/lora-logs")
        body = resp.get_data(as_text=True)
        got = {
            "status": resp.status_code,
            "newest_before_older": body.index("2026-12-13.txt") < body.index("2026-12-11.txt"),
            "size_kb": "2.0 KB" in body,
            "non_matching_hidden": "notes.txt" not in body,
            "content_type": resp.content_type,
        }
        want = {
            "status": 200,
            "newest_before_older": True,
            "size_kb": True,
            "non_matching_hidden": True,
            "content_type": "text/html; charset=utf-8",
        }
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — newest first, day files only")

    def test_links_carry_the_ingress_prefix(self):
        self._write("2026-12-13.txt", "x")
        resp = self.client.get("/lora-logs", headers={"X-Ingress-Path": "/om"})
        body = resp.get_data(as_text=True)
        got = "/om/lora-logs/2026-12-13.txt" in body
        want = True
        self.assertEqual(got, want,
                         f"got {got!r}, want {want!r} — links must work behind the ingress prefix")

    def test_empty_folder_is_a_page_not_an_error(self):
        resp = self.client.get("/lora-logs")
        got = {"status": resp.status_code, "says_empty": "No log files yet" in resp.get_data(as_text=True)}
        want = {"status": 200, "says_empty": True}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — no folder yet is not an error")

    def test_a_day_file_is_served_as_utf8_plain_text(self):
        self._write("2026-12-13.txt", lora_log.HEADER_LINE + "\n" + lora_log.RULER_LINE + "\n")
        resp = self.client.get("/lora-logs/2026-12-13.txt")
        body = resp.get_data(as_text=True)
        resp.close()
        got = {"status": resp.status_code, "content_type": resp.content_type,
               "has_header": lora_log.HEADER_LINE in body}
        want = {"status": 200, "content_type": "text/plain; charset=utf-8", "has_header": True}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — opens as plain text")

    def test_bad_names_are_404(self):
        self._write("2026-12-13.txt", "ok")
        with open(os.path.join(str(_ROOT), "outside-config.json"), "w", encoding="utf-8") as f:
            f.write('{"secret": true}')
        for name in ("..%2Fconfig.json", "..%2f..%2fconfig.json", "notes.txt",
                     "2026-12-13.txt.bak", "2026-13-01.txt"):
            with self.subTest(name=name):
                resp = self.client.get("/lora-logs/" + name)
                self.assertEqual(resp.status_code, 404,
                                 f"got {resp.status_code} for {name!r}, want 404 — strict day names only")

    def test_a_symlink_escaping_the_folder_is_404(self):
        outside = os.path.join(str(_ROOT), "outside-secret.txt")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("TOPSECRET")
        os.symlink(outside, os.path.join(self.dir.name, "2019-01-01.txt"))
        resp = self.client.get("/lora-logs/2019-01-01.txt")
        self.assertEqual(resp.status_code, 404,
                         f"got {resp.status_code}, want 404 — no symlink may escape lora-logs")


class SettingsRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(settings_routes.bp)
        self.client = self.app.test_client()
        self._backup = json.loads(json.dumps(settings_routes.CONFIG))
        settings_routes.CONFIG.clear()
        settings_routes.CONFIG.update({"nodes": [], "mc_nodes": [], "app": {}, "gps": {}})
        self._save = mock.patch.object(settings_routes, "save_config").start()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        mock.patch.stopall()
        settings_routes.CONFIG.clear()
        settings_routes.CONFIG.update(self._backup)

    def test_payload_defaults_are_on_and_90_days(self):
        payload = self.client.get("/api/settings/app").get_json()
        got = {"lora_log": payload.get("lora_log"), "lora_log_days": payload.get("lora_log_days")}
        want = {"lora_log": True, "lora_log_days": 90}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — safe defaults")

    def test_saves_switch_and_days(self):
        resp = self.client.post("/api/settings/app", json={"lora_log": False, "lora_log_days": 0})
        got = {"status": resp.status_code, "lora_log": settings_routes.CONFIG["app"].get("lora_log"),
               "days": settings_routes.CONFIG["app"].get("lora_log_days")}
        want = {"status": 200, "lora_log": False, "days": 0}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — 0 days = keep for ever")
        self._save.assert_called()

    def test_rejects_a_negative_window(self):
        resp = self.client.post("/api/settings/app", json={"lora_log_days": -1})
        got = {"status": resp.status_code, "days": settings_routes.CONFIG["app"].get("lora_log_days")}
        want = {"status": 400, "days": None}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — a negative window is refused")


class SessionGateTests(unittest.TestCase):
    def setUp(self):
        import app as app_module
        from db import get_auth_setting, init_prefs_db, set_auth_setting
        self.app_module = app_module
        self._get_auth_setting = get_auth_setting
        self._set_auth_setting = set_auth_setting
        init_prefs_db()
        self._previous = get_auth_setting("auth_enabled", "0")
        self.addCleanup(lambda: set_auth_setting("auth_enabled", self._previous))
        self.client = app_module.app.test_client()

    def test_both_pages_redirect_to_login_without_a_session(self):
        self._set_auth_setting("auth_enabled", "1")
        for path in ("/lora-logs", "/lora-logs/2026-12-13.txt"):
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertEqual(
                    resp.status_code, 302,
                    f"got {resp.status_code} for {path!r}, want 302 to /login — gate must cover it",
                )
                self.assertTrue(
                    resp.headers.get("Location", "").endswith("/login"),
                    f"got Location {resp.headers.get('Location')!r}, want it to end with /login",
                )

    def test_the_routes_are_not_exempt(self):
        got = {"list": self.app_module._auth_exempt("/lora-logs"),
               "file": self.app_module._auth_exempt("/lora-logs/2026-12-13.txt")}
        want = {"list": False, "file": False}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — no auth exemption for logs")


class UpdaterTests(unittest.TestCase):
    def test_gitignore_contains_the_log_folder(self):
        lines = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("lora-logs/", lines,
                      f"got {'.gitignore'!r} without lora-logs/, want it ignored — it lives in the checkout")

    def test_update_status_filter_hides_day_files(self):
        status = "?? lora-logs/2026-12-13.txt\n M app.py\n?? lora-logs/\n"
        got = settings_routes._filter_update_status_lines(status)
        want = [" M app.py"]
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — the updater must not see the log as a change")

    def test_quoted_status_paths_are_also_hidden(self):
        status = '?? "lora-logs/2026-12-13.txt"\n M app.py\n'
        got = settings_routes._filter_update_status_lines(status)
        want = [" M app.py"]
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — quoted paths resolve to the same ignore rule")


class WiringTests(unittest.TestCase):
    def _body(self, source, start_marker, next_marker):
        start = source.index(start_marker)
        end = source.index(next_marker, start + len(start_marker))
        return source[start:end]

    def test_mc_handlers_only_enqueue(self):
        source = (REPO / "mesh_mc.py").read_text(encoding="utf-8")
        body = self._body(source, "    def on_rx_log_data(event):", "    def on_discover_response(event):")
        self.assertIn("lora_log.log_mc_rx(", body,
                      "got no lora_log.log_mc_rx call, want the RX handler to enqueue every raw packet")
        for forbidden in ("open(", "LORA_LOG_DIR", ".write("):
            self.assertNotIn(forbidden, body,
                             f"got {forbidden!r} inside on_rx_log_data, want queue-only (no disk I/O)")

    def test_mc_decoded_handlers_enqueue_message_and_advert_rows(self):
        source = (REPO / "mesh_mc.py").read_text(encoding="utf-8")
        checks = {
            "on_advert": "lora_log.log_mc_advert(",
            "on_new_contact": "lora_log.log_mc_advert(",
            "on_chan_msg": "lora_log.log_mc_message(",
            "on_dm": "lora_log.log_mc_message(",
        }
        for name, needle in checks.items():
            start = source.index(f"    def {name}(event):")
            end = source.index("\n    def ", start + 10)
            body = source[start:end]
            self.assertIn(needle, body,
                          f"got no {needle!r} in {name}, want one heard-log row per decoded event")

    def test_mt_handler_only_enqueues(self):
        source = (REPO / "mesh.py").read_text(encoding="utf-8")
        body = self._body(source, "def on_text_receive(packet, interface):",
                          "\ndef on_connection_lost(")
        self.assertIn("lora_log.log_mt_packet(", body,
                      "got no lora_log.log_mt_packet call, want one row per decoded MT packet")
        for forbidden in ("open(", "LORA_LOG_DIR", ".write("):
            self.assertNotIn(forbidden, body,
                             f"got {forbidden!r} inside on_text_receive, want queue-only (no disk I/O)")
        # Review (Claude): the hook sits BEFORE the ACK and text handling, so it is wrapped in its
        # own try: a logger fault must never cost a message or an ACK.
        hook = body.index("lora_log.log_mt_packet(")
        guard = body.rfind("try:", 0, hook)
        self.assertGreater(guard, body.rfind("\n        if portnum", 0, hook),
                           "got the MT log hook outside its own try, want it guarded")
        self.assertIn("except Exception", body[hook:hook + 400],
                      "got no except right after the MT log hook, want a guard")

    def test_queue_is_bounded_and_uses_put_nowait(self):
        source = (REPO / "lora_log.py").read_text(encoding="utf-8")
        got = {"bounded": "queue.Queue(maxsize=QUEUE_MAX)" in source,
               "non_blocking": "put_nowait" in source,
               "one_writer": 'name="lora-log-writer"' in source}
        want = {"bounded": True, "non_blocking": True, "one_writer": True}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — a radio thread must never wait or write")

    def test_app_registers_the_pages_and_starts_prune(self):
        source = (REPO / "app.py").read_text(encoding="utf-8")
        got = {"blueprint": "app.register_blueprint(lora_log_bp)" in source,
               "prune": "threading.Thread(target=lora_log_prune_loop, daemon=True).start()" in source}
        want = {"blueprint": True, "prune": True}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — routes and retention must be live")

    def test_send_paths_never_log_their_own_messages(self):
        """This is a log of what was HEARD. A send route must not call the log."""
        offenders = []
        for rel in ("routes/chat.py", "routes/mc.py", "routes/radio.py", "bridge.py"):
            source = (REPO / rel).read_text(encoding="utf-8")
            if "lora_log.log_" in source:
                offenders.append(rel)
        got, want = offenders, []
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — sent messages would pollute a HEARD log")

    def test_settings_panel_has_the_row_and_button(self):
        html = (REPO / "templates" / "index.html").read_text(encoding="utf-8")
        js = (REPO / "static" / "js" / "app.js").read_text(encoding="utf-8")
        got = {
            "switch": 'id="lora-log-enabled"' in html,
            "days": 'id="lora-log-days"' in html,
            "button": 'onclick="openLoraLogs()"' in html,
            "opens_page": "'/lora-logs'" in js,
        }
        want = {"switch": True, "days": True, "button": True, "opens_page": True}
        self.assertEqual(got, want, f"got {got!r}, want {want!r} — Settings -> LoRa log row")


if __name__ == "__main__":
    unittest.main()
