"""Plain-text LoRa heard-log: every packet the radios hear, one file per local day.

Filip, 2026-12-13: *"I want a logging of all OM activities, well not all, but all
LoRa transmitions heard. So a log of all msgs, ADVrts, etc.. with a button in
setings to open up a folder where they are stored. And they should be stored in a
legible, plain text, prefferably in a table, organized by date/time."*

Design (agreed, do not change quietly):
  * <DATA_DIR>/lora-logs/YYYY-MM-DD.txt, LOCAL day, fixed-width UTF-8 table;
  * the radio handlers only FORMAT a row and put it on a bounded queue — the
    writer thread does every disk operation, so an asyncio radio loop never
    blocks on a slow/full disk (the passive-observation queue pattern);
  * a full queue drops the newest row and counts it; it never waits;
  * a disabled logger does nothing at all (no formatting, no thread, no file);
  * sent messages are not logged: this is a log of what was HEARD.

The routes that serve the files live in routes/lora_log.py; the Settings row in
templates/index.html + static/js/app.js.
"""

import atexit
import logging
import os
import queue
import re
import threading
import time
from datetime import date, timedelta

from config import CONFIG, DATA_DIR

log = logging.getLogger(__name__)

# Directory is read through the module attribute (not imported by value) so the
# routes and tests can point a single instance at another directory.
LORA_LOG_DIR = os.path.join(DATA_DIR, "lora-logs")

DAY_FILE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.txt$")

# Bounded so a stalled writer can never grow memory without limit. 2000 rows is
# a few hundred KB and covers a burst; beyond that the newest rows are dropped.
QUEUE_MAX = 2000
WRITE_BATCH_MAX = 500
WRITER_WAIT_S = 1.0
EXIT_FLUSH_TIMEOUT_S = 3.0

SEP = " | "
# (name, width, align) — last column has width 0 = free length.
COLUMNS = (
    ("TIME",   8, "left"),
    ("NET",    3, "left"),
    ("RADIO", 12, "left"),
    ("KIND",   4, "left"),
    ("TYPE",  18, "left"),
    ("ROUTE",  9, "left"),
    ("FROM",  24, "left"),
    ("HOPS",   4, "right"),
    ("PATH",  22, "left"),
    ("RSSI",   5, "right"),
    ("SNR",    6, "right"),
    ("DETAIL", 0, "left"),
)

CONTACT_TYPENAMES = {0: "NONE", 1: "CLI", 2: "REP", 3: "ROOM", 4: "SENS"}

_queue = queue.Queue(maxsize=QUEUE_MAX)
_queue_lock = threading.Lock()
_write_lock = threading.Lock()
_writer = None
_writer_once = threading.Event()
_dropped = 0
_write_errors = {}          # error kind -> count
_warned_error_kinds = set()
_build_errors = {}          # malformed-event error kind -> count
_warned_build_kinds = set()

# MT position packets are delivered twice (the generic receive parent topic and
# the explicit receive.position child topic), so the same packet object reaches
# on_text_receive twice. id() is the duplicate signal; a short window bounds the
# bookkeeping and makes id reuse harmless.
_MT_SEEN_WINDOW_S = 1.5
_mt_seen = []
_mt_seen_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Value formatting
# ---------------------------------------------------------------------------

def enabled():
    """Is the heard-log switched on? Default ON (app.lora_log)."""
    try:
        return bool((CONFIG.get("app") or {}).get("lora_log", True))
    except Exception:
        return True


def radio_name(network, config_id):
    """The operator's name for a radio (config name), else the config id, else '-'.

    MC handlers already have the name in their closure; MT gets the config radio
    id from _radio_id_for_iface and needs this lookup. Called only per event, on
    the handler thread — a scan of a handful of config entries.
    """
    if not config_id:
        return "-"
    key = "mc_nodes" if str(network or "").upper() == "MC" else "nodes"
    try:
        for node in tuple(CONFIG.get(key) or []):
            if str(node.get("id")) == str(config_id):
                return str(node.get("name") or config_id)
    except Exception:
        pass
    return str(config_id)


def _clean(value):
    """One table cell: unknown -> '-', newlines/tabs -> a space, never wrap."""
    if value is None:
        return "-"
    text = str(value)
    text = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return text if text != "" else "-"


def _cell(value, width, align="left"):
    text = _clean(value)
    if width and len(text) > width:
        text = text[:max(0, width - 1)] + "…"
    return text.rjust(width) if align == "right" else text.ljust(width)


def _num(value):
    """Compact number: -120, 5.25, -12.75 (two decimals, trailing zeros gone)."""
    if value is None or value == "":
        return "-"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _clean(value)
    if number != number:        # NaN
        return "-"
    text = f"{number:.2f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _sender(name, short_id):
    """'NAME 564f7689' when a name is known, else the short id, else '?'."""
    name = "" if name is None else str(name).strip()
    if name.lower() in ("", "null", "none", "?"):
        name = ""
    short_id = "" if short_id is None else str(short_id).strip()
    if short_id.lower() in ("", "null", "none", "?"):
        short_id = ""
    if name and short_id and name != short_id:
        return f"{name} {short_id}"
    return name or short_id or "?"


def _hops(value, route=None):
    """Hop count; '?' unknown. A DIRECT route with no path is 0 hops."""
    try:
        hops = int(value)
    except (TypeError, ValueError):
        hops = None
    if hops == 255:             # MC wire marker for a direct DM
        return "0"
    if hops is None or hops == -1:
        return "0" if str(route or "").upper().endswith("DIRECT") else "?"
    return str(hops) if hops >= 0 else "?"


def _mc_path_hops(path, path_len=None, hash_size=None):
    """Split an MC path into per-hop hashes, sender side first.

    The wire field is path_len hashes of path_hash_size bytes. If the declared
    byte size disagrees with the buffer, the hop count is trusted (the buffer
    length proves it), exactly as the existing passive-observation splitter does.
    """
    if isinstance(path, list):
        hops = []
        for hop in path:
            value = hop.get("hash") if isinstance(hop, dict) else hop
            if value:
                hops.append(str(value).lower())
        return hops
    hex_path = re.sub(r"[^0-9a-fA-F]", "", str(path or "")).lower()
    if not hex_path:
        return []
    try:
        size = int(hash_size or 1)
    except (TypeError, ValueError):
        size = 1
    try:
        length = int(path_len)
    except (TypeError, ValueError):
        length = 0
    if length > 0 and len(hex_path) % (length * 2) == 0:
        derived = len(hex_path) // (length * 2)
        if 1 <= derived <= 3:
            size = derived
    size = max(1, min(3, size))
    chars = size * 2
    return [hex_path[i:i + chars] for i in range(0, len(hex_path) - chars + 1, chars)]


def _path_text(hops):
    return ">".join(hops) if hops else "-"


def _local_day(ts=None):
    ts = time.time() if ts is None else ts
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def day_filename(ts=None):
    """YYYY-MM-DD.txt for the LOCAL day of `ts` (midnight belongs to the new day)."""
    return _local_day(ts) + ".txt"


def day_path(ts=None):
    return os.path.join(LORA_LOG_DIR, day_filename(ts))


# ---------------------------------------------------------------------------
# Table formatting
# ---------------------------------------------------------------------------

def _header_line():
    return SEP.join(_cell(name, width, align) for name, width, align in COLUMNS)


def _ruler_line():
    parts = []
    for name, width, align in COLUMNS:
        parts.append("-" * (width if width else 6))
    return "-+-".join(parts)


HEADER_LINE = _header_line()
RULER_LINE = _ruler_line()


def format_row(ts, net, radio, kind, type_, route, sender, hops, path, rssi, snr, detail):
    """One fixed-width row (no trailing newline). Pure — no I/O, no config."""
    cells = [
        time.strftime("%H:%M:%S", time.localtime(ts)),
        net, radio, kind, type_, route, sender, hops, path, rssi, snr, detail,
    ]
    return SEP.join(
        _cell(value, width, align)
        for value, (name, width, align) in zip(cells, COLUMNS)
    )


# ---------------------------------------------------------------------------
# Pure field builders (one per event shape) — unit-testable, no I/O
# ---------------------------------------------------------------------------

def mc_rx_fields(payload, radio_name):
    p = payload or {}
    hops = _mc_path_hops(p.get("path"), p.get("path_len"), p.get("path_hash_size"))
    adv_key = str(p.get("adv_key") or "")
    return {
        "net": "MC",
        "radio": radio_name,
        "kind": "RX",
        "type": p.get("payload_typename") or "-",
        "route": p.get("route_typename") or "-",
        "sender": _sender(p.get("adv_name"), adv_key[:8]),
        "hops": _hops(p.get("path_len"), p.get("route_typename")),
        "path": _path_text(hops),
        "rssi": _num(p.get("rssi")),
        "snr": _num(p.get("snr")),
        "detail": "-",
    }


def _adv_detail(contact):
    c = contact or {}
    parts = []
    name = c.get("adv_name")
    if name:
        parts.append("name=" + str(name))
    parts.append("type=" + CONTACT_TYPENAMES.get(c.get("type"), _clean(c.get("type"))))
    # A valid 0.0 coordinate is falsy, so test for None explicitly.
    lat = c.get("adv_lat")
    lon = c.get("adv_lon")
    if lat is None:
        lat = c.get("latitude")
    if lon is None:
        lon = c.get("longitude")
    if lat is not None and lon is not None:
        try:
            parts.append(f"pos=yes {float(lat):.6f},{float(lon):.6f}")
        except (TypeError, ValueError):
            parts.append("pos=no")
    else:
        parts.append("pos=no")
    return " ".join(parts)


def mc_advert_fields(contact, radio_name, public_key=""):
    c = contact or {}
    key = str(public_key or c.get("public_key") or "")
    return {
        "net": "MC",
        "radio": radio_name,
        "kind": "ADV",
        "type": "ADVERT",
        "route": "-",
        "sender": _sender(c.get("adv_name"), key[:8]),
        "hops": "?",
        "path": "-",
        "rssi": "-",
        "snr": "-",
        "detail": _adv_detail(c),
    }


def mc_message_fields(msg, radio_name, rx=None, channel_name=None, subtype="channel",
                      path=None, path_len=None, path_hash_size=None, sender_name=None):
    m = msg or {}
    r = rx or {}
    direct = "dm" if subtype == "dm" else "channel"
    type_ = m.get("payload_typename") or r.get("payload_typename") or (
        "TEXT_MSG" if direct == "dm" else "GRP_TXT"
    )
    route = m.get("route_typename") or r.get("route_typename") or "-"
    path = path if path is not None else m.get("path")
    if path_len is None:
        path_len = m.get("path_len")
    if path_hash_size is None:
        path_hash_size = m.get("path_hash_size")
    hops = _mc_path_hops(path, path_len, path_hash_size)
    text = _clean(m.get("text"))
    if direct == "dm":
        detail = "DM: " + text
    else:
        idx = m.get("channel_idx")
        label = channel_name or (idx if idx is not None else "?")
        detail = f"#{label}: " + text
    # CHANNEL_MSG_RECV names it pubkey_pre; CONTACT_MSG_RECV (DM) pubkey_prefix.
    prefix = _first(m.get("pubkey_pre"), m.get("pubkey_prefix"), m.get("pubkey")) or ""
    return {
        "net": "MC",
        "radio": radio_name,
        "kind": "MSG",
        "type": type_,
        "route": route,
        "sender": _sender(sender_name or (m.get("adv_name")), str(prefix)[:8]),
        "hops": _hops(path_len, route),
        "path": _path_text(hops),
        "rssi": _num(_first(m.get("rssi"), m.get("RSSI"), r.get("rssi"))),
        "snr": _num(_first(m.get("snr"), m.get("SNR"), r.get("snr"))),
        "detail": detail,
    }


def _first(*values):
    for value in values:
        if value is not None and value != "":
            return value
    return None


def _mt_hops(packet):
    start, limit = packet.get("hopStart"), packet.get("hopLimit")
    if start is None or limit is None:
        return "?"
    try:
        hops = int(start) - int(limit)
    except (TypeError, ValueError):
        return "?"
    return str(hops) if hops >= 0 else "?"


def _mt_position_detail(decoded):
    pos = decoded.get("position") or {}
    lat = pos.get("latitude")
    lon = pos.get("longitude")
    if lat is None and pos.get("latitudeI") is not None:
        lat = pos["latitudeI"] * 1e-7
    if lon is None and pos.get("longitudeI") is not None:
        lon = pos["longitudeI"] * 1e-7
    if lat is None and lon is None:
        return "-"
    if lat is None:
        return _clean(lon)
    if lon is None:
        return _clean(lat)
    return f"{lat},{lon}"


def _mt_detail(portnum, decoded, to_id):
    if portnum == "TEXT_MESSAGE_APP":
        text = _clean(decoded.get("text"))
        return f"to={to_id}: {text}" if to_id not in (None, "", "^all") else text
    if portnum == "POSITION_APP":
        return _mt_position_detail(decoded)
    if portnum == "NODEINFO_APP":
        user = decoded.get("user") or {}
        return _clean(user.get("longName") or user.get("shortName"))
    if portnum == "TELEMETRY_APP":
        tel = decoded.get("telemetry") or {}
        dev = tel.get("deviceMetrics") or decoded.get("deviceMetrics") or {}
        parts = []
        if dev.get("batteryLevel") is not None:
            parts.append(f"battery={dev['batteryLevel']}%")
        if dev.get("voltage") is not None:
            parts.append(f"voltage={dev['voltage']}V")
        return ", ".join(parts) if parts else "-"
    return "-"


def mt_packet_fields(packet, radio_name, sender_name=None):
    p = packet or {}
    decoded = p.get("decoded") or {}
    portnum = decoded.get("portnum") or "-"
    from_id = str(p.get("fromId") or "")
    to_id = p.get("toId")
    user = decoded.get("user") or {}
    name = user.get("longName") or sender_name
    short_id = from_id[1:] if from_id.startswith("!") else from_id
    kind = "MSG" if portnum == "TEXT_MESSAGE_APP" else "RX"
    hops = _mt_hops(p)
    route = "direct" if hops == "0" else ("relayed" if hops not in ("?", "-") else "-")
    return {
        "net": "MT",
        "radio": radio_name,
        "kind": kind,
        "type": portnum,
        "route": route,
        "sender": _sender(name, short_id[:8]),
        "hops": hops,
        "path": "-",
        "rssi": _num(p.get("rxRssi")),
        "snr": _num(p.get("rxSnr")),
        "detail": _mt_detail(portnum, decoded, to_id),
    }


# ---------------------------------------------------------------------------
# Queue + writer thread
# ---------------------------------------------------------------------------

def dropped_count():
    with _queue_lock:
        return _dropped


def write_error_counts():
    with _queue_lock:
        return dict(_write_errors)


def build_error_counts():
    with _queue_lock:
        return dict(_build_errors)


def _mt_already_logged(packet):
    """True when this exact packet object was just logged (dual-topic delivery).

    id() alone is not enough: CPython can reuse a freed dict's address within the
    window, which would silently swallow a new packet. The content fields make a
    false match require an address reuse AND an identical packet in the same beat.
    """
    p = packet if isinstance(packet, dict) else {}
    decoded = p.get("decoded") if isinstance(p.get("decoded"), dict) else {}
    key = (id(packet), p.get("id"), p.get("rxTime"), p.get("fromId"), decoded.get("portnum"))
    now = time.monotonic()
    with _mt_seen_lock:
        while _mt_seen and now - _mt_seen[0][1] > _MT_SEEN_WINDOW_S:
            _mt_seen.pop(0)
        if any(seen == key for seen, _ts in _mt_seen):
            return True
        _mt_seen.append((key, now))
        if len(_mt_seen) > 256:
            del _mt_seen[:128]
    return False


def record(fields, ts=None):
    """Format one row and enqueue it. Never blocks; does nothing when disabled."""
    global _dropped
    if not fields or not enabled():
        return False
    ts = time.time() if ts is None else ts
    try:
        line = format_row(
            ts,
            fields.get("net"), fields.get("radio"), fields.get("kind"),
            fields.get("type"), fields.get("route"), fields.get("sender"),
            fields.get("hops"), fields.get("path"), fields.get("rssi"),
            fields.get("snr"), fields.get("detail"),
        )
    except Exception as e:      # a malformed packet must never disturb the radio handler
        _note_build_error(e)
        return False
    dropped_now = 0
    with _queue_lock:
        try:
            _queue.put_nowait((int(ts), line))
        except queue.Full:
            # Full queue = the writer cannot keep up. Drop the NEWEST row (the
            # oldest queued rows are the ones worth keeping) and say so.
            _dropped += 1
            dropped_now = _dropped
    if dropped_now and (dropped_now == 1 or dropped_now % 1000 == 0):
        log.warning(f"[lora-log] queue full — dropped {dropped_now} row(s) so far")
    if dropped_now:
        return False
    try:
        _ensure_writer()
    except Exception as e:      # resource exhaustion: still never disturb the handler
        _note_write_error(e, 1)
        return False
    return True


def _note_build_error(error):
    """A malformed event could not be formatted: count it, warn once per kind."""
    kind = type(error).__name__
    with _queue_lock:
        _build_errors[kind] = _build_errors.get(kind, 0) + 1
        first = kind not in _warned_build_kinds
        if first:
            _warned_build_kinds.add(kind)
    if first:
        log.warning(f"[lora-log] could not format an event ({kind}): {error}")


def _safe_record(builder, *args, ts=None, **kwargs):
    """Build one row, swallowing (and once-logging) a malformed event."""
    if not enabled():
        return False
    try:
        fields = builder(*args, **kwargs)
    except Exception as e:      # a malformed packet must never disturb the radio handler
        _note_build_error(e)
        return False
    return record(fields, ts=ts)


def log_mc_rx(radio_name, payload, ts=None):
    return _safe_record(mc_rx_fields, payload, radio_name, ts=ts)


def log_mc_advert(radio_name, contact, public_key="", ts=None):
    return _safe_record(mc_advert_fields, contact, radio_name, public_key, ts=ts)


def log_mc_message(radio_name, msg, rx=None, channel_name=None, subtype="channel",
                   path=None, path_len=None, path_hash_size=None, sender_name=None, ts=None):
    return _safe_record(
        mc_message_fields, msg, radio_name, rx=rx, channel_name=channel_name,
        subtype=subtype, path=path, path_len=path_len,
        path_hash_size=path_hash_size, sender_name=sender_name, ts=ts,
    )


def log_mt_packet(radio_name, packet, sender_name=None, ts=None):
    if not enabled():
        return False
    if _mt_already_logged(packet):
        return False
    return _safe_record(mt_packet_fields, packet, radio_name, sender_name, ts=ts)


def _note_write_error(error, rows):
    """Count a batch failure and warn ONCE per error kind, never per row."""
    global _dropped
    kind = type(error).__name__
    with _queue_lock:
        _write_errors[kind] = _write_errors.get(kind, 0) + 1
        first = kind not in _warned_error_kinds
        if first:
            _warned_error_kinds.add(kind)
    if first:
        log.warning(f"[lora-log] write failed ({kind}) for {rows} row(s): {error}")


def _write_batch(batch):
    """Append rows to their day files. Caller holds no lock; single writer here."""
    with _write_lock:
        handle = None
        current_day = None
        try:
            for ts, line in batch:
                day = day_filename(ts)
                if day != current_day:
                    if handle is not None:
                        handle.flush()
                        handle.close()
                    os.makedirs(LORA_LOG_DIR, exist_ok=True)
                    path = os.path.join(LORA_LOG_DIR, day)
                    needs_header = (not os.path.exists(path)) or os.path.getsize(path) == 0
                    handle = open(path, "a", encoding="utf-8", newline="\n")
                    if needs_header:
                        handle.write(HEADER_LINE + "\n" + RULER_LINE + "\n")
                    current_day = day
                handle.write(line + "\n")
            if handle is not None:
                handle.flush()
        finally:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass


def _writer_loop():
    q = _queue                      # capture: tests may swap the queue object
    while True:
        try:
            first = q.get(timeout=WRITER_WAIT_S)
        except queue.Empty:
            continue
        batch = [first]
        try:
            while len(batch) < WRITE_BATCH_MAX:
                batch.append(q.get_nowait())
        except queue.Empty:
            pass
        try:
            _write_batch(batch)
        except Exception as e:      # noqa: BLE001 — a log must never kill OM
            _note_write_error(e, len(batch))
        finally:
            for _ in batch:
                q.task_done()


def _ensure_writer():
    global _writer
    if _writer is not None and _writer.is_alive():
        return
    if _writer_once.is_set() and _writer is not None and not _writer.is_alive():
        # A dead writer cannot happen through normal code (the loop catches
        # everything), but never leave the log silently inert.
        log.warning("[lora-log] writer thread is not alive; restarting it")
    with _queue_lock:
        if _writer is not None and _writer.is_alive():
            return
        _writer = threading.Thread(target=_writer_loop, name="lora-log-writer", daemon=True)
        _writer.start()
        if not _writer_once.is_set():
            _writer_once.set()
            atexit.register(_atexit_flush)


def flush(timeout=10.0):
    """Wait until every queued row is written (tests, shutdown). True on success."""
    _ensure_writer()
    done = threading.Event()

    def _wait():
        _queue.join()
        done.set()

    threading.Thread(target=_wait, name="lora-log-flush", daemon=True).start()
    return done.wait(timeout)


def _atexit_flush():
    try:
        flush(EXIT_FLUSH_TIMEOUT_S)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Retention + listing
# ---------------------------------------------------------------------------

def prune(days=None, today=None):
    """Delete day files older than `days`; 0 = keep for ever.

    Only regular files whose name matches ^YYYY-MM-DD\\.txt$ directly inside
    LORA_LOG_DIR are considered — nothing else in the folder, nothing outside it.
    """
    if days is None:
        try:
            days = int((CONFIG.get("app") or {}).get("lora_log_days", 90) or 0)
        except (TypeError, ValueError):
            days = 90
    if days <= 0:
        return 0
    today = today or date.today()
    cutoff = today - timedelta(days=days)
    removed = 0
    try:
        entries = list(os.scandir(LORA_LOG_DIR))
    except FileNotFoundError:
        return 0
    except OSError as e:
        log.warning(f"[lora-log] prune cannot read {LORA_LOG_DIR}: {e}")
        return 0
    for entry in entries:
        if not DAY_FILE_RE.match(entry.name):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            file_day = date.fromisoformat(entry.name[:10])
        except (OSError, ValueError):
            continue
        if file_day < cutoff:
            try:
                os.unlink(entry.path)
                removed += 1
            except OSError as e:
                log.warning(f"[lora-log] could not remove {entry.name}: {e}")
    return removed


def prune_loop():
    """Once a day: drop day files past app.lora_log_days (default 90, 0 = ever)."""
    while True:
        time.sleep(90)
        try:
            days = int((CONFIG.get("app") or {}).get("lora_log_days", 90) or 0)
            removed = prune(days)
            if removed:
                log.info(f"[lora-log] pruned {removed} day file(s) older than {days} days")
        except Exception as e:
            log.warning(f"[lora-log] prune loop error: {e}")
        time.sleep(24 * 3600)


def list_files():
    """Existing day files, newest first: [{name,size,mtime}]."""
    result = []
    try:
        entries = list(os.scandir(LORA_LOG_DIR))
    except FileNotFoundError:
        return result
    except OSError as e:
        log.warning(f"[lora-log] cannot list {LORA_LOG_DIR}: {e}")
        return result
    for entry in entries:
        if not DAY_FILE_RE.match(entry.name):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            stat = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        result.append({"name": entry.name, "size": stat.st_size, "mtime": stat.st_mtime})
    result.sort(key=lambda item: item["name"], reverse=True)
    return result
