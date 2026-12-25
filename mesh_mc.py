"""
MeshCore interface management — async bridge for the meshcore Python library.

The meshcore library is fully async (asyncio). Flask is sync/threaded.
Bridge pattern: run a dedicated asyncio event loop in a background daemon
thread; submit coroutines to it from Flask routes via run_mc().
"""
import asyncio
import atexit
import copy
import concurrent.futures
import datetime
from decimal import Decimal, ROUND_HALF_UP
import functools
import hashlib
import hmac
import inspect
import json
import logging
import os
import random
import re
import tempfile
from collections import deque
try:
    import termios
except ImportError:
    termios = None  # non-POSIX platform; hupcl fix is a no-op there
import threading
import time

from Crypto.Cipher import AES
from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa
from meshcore import MeshCore, EventType
from meshcore.ble_cx import BLEConnection
from meshcore.packets import AdvType, AnonReqType, BinaryReqType
from meshcore.parsing import lpp_parse, parse_status
from meshcore.serial_cx import SerialConnection
from meshcore.tcp_cx import TCPConnection

from config import CONFIG, CONFIG_LOCK, DATA_DIR
import lora_log
from bridge import publish_inbound_message
from db import log_position, save_mc_message, update_mc_message_rx, update_mc_message_status, save_passive_obs, save_passive_obs_bulk, mc_msgs_db_path, register_mc_msgs_db, init_mc_msgs_db, mc_passive_db_path, register_mc_passive_db
from helpers import push_to_sse
from state import mc_connections, mc_connections_lock

log = logging.getLogger(__name__)

# RC collector: tracks in-flight collection sessions keyed by (config_id, sender_prefix)
_rc_collector_state: dict = {}

# RC collect summaries: config_id → list of recent summary dicts (newest first, max 50)
_rc_collect_summaries: dict = {}

# Remote repeater/collector commands share one small RF command path per target.
# Serializing them avoids overlapping login/read/CLI sessions, which can make RPTR
# nodes stop returning admin replies until reset.
_remote_admin_locks: dict = {}
_remote_login_clock_floor: dict = {}
# (config_id, full_key) -> last timestamp accepted by that repeater. Commands must
# strictly increase against the login's, or the repeater silently drops them as a
# replay (onPeerDataRecv: `if (timestamp > client->last_timestamp)`).
_remote_cmd_clock_floor: dict = {}

# --- MC flood scope (regions) ---
# A companion node has ONE device-global flood scope slot (CMD_SET_FLOOD_SCOPE=54).
# It carries no region list and no per-channel scope — per-channel scopes are
# OM-owned state (config.json mc_nodes[].channel_scopes), applied by setting the
# single slot immediately before each send. Serialized per radio so two concurrent
# sends with different scopes can't interleave and ship under the wrong scope.
# We track the last-asserted scope per radio and only re-send cmd 54 when it
# changes (MeshMonitor's shipped model).
_mc_scope_locks: dict = {}
_mc_scope_cache: dict = {}  # config_id -> asserted scope (str region name) or None (unscoped)
_mc_scope_unsupported: set = set()  # radios that errored on cmd 54 (old fw) — warned once
_MC_SCOPE_UNKNOWN = object()  # sentinel: not yet asserted this connection


def _mc_scope_lock(config_id):
    lock = _mc_scope_locks.get(config_id)
    if lock is None:
        lock = _mc_scope_locks[config_id] = threading.Lock()
    return lock


def _mc_configured_scope(config_id):
    """The node's configured DEFAULT flood scope region (config.json), or None."""
    with CONFIG_LOCK:
        for n in CONFIG.get("mc_nodes", []):
            if n.get("id") == config_id:
                return (n.get("default_scope") or "").strip() or None
    return None


# A channel stored as MC_SCOPE_NONE sends UNSCOPED even when the node has a
# default scope (empty = inherit the default). "!" is outside the region-name
# alphabet, so no real region can collide with it (Filip, S470: Don't Panic
# went out as #si because its empty scope meant "default", not "none").
MC_SCOPE_NONE = "!none"


def _mc_channel_scope(config_id, chan_idx):
    """OM's configured scope for a channel slot (config.json): a region name,
    MC_SCOPE_NONE (explicitly unscoped), or None (inherit the node default)."""
    with CONFIG_LOCK:
        for n in CONFIG.get("mc_nodes", []):
            if n.get("id") == config_id:
                v = (n.get("channel_scopes") or {}).get(str(chan_idx))
                return (v or "").strip() or None
    return None


def _mc_normalize_region_name(name):
    """Normalize a region name: strip a leading '#', lowercase, alnum+hyphen only.
    Returns None if empty. Raises ValueError on invalid characters."""
    raw = (name or "").strip().lstrip("#").strip().lower()
    if not raw:
        return None
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", raw):
        raise ValueError(
            "Region names must be lowercase letters, numbers and hyphens only "
            "(no spaces or other characters)"
        )
    return raw


# --- Auto-add / manual contact approval -----------------------------------
# OM-level preference per MC node (config.json `mc_nodes[].auto_add_contacts`,
# default False). A radio whose config has no key is manual approval; only an
# explicit True opts into the stock auto-store. All heard contacts are still
# saved in OverMesh's contact archive in both modes. The firmware holds two
# linked prefs: `manual_add_contacts` (bit 0) and an `autoadd_config` per-type
# whitelist. Mapping:
#   auto_add_contacts True  -> device manual_add_contacts=0 (opt-in stock: the
#                              radio stores every node it hears - this is what
#                              fills the 350-slot NVS overnight)
#   auto_add_contacts False -> device manual_add_contacts=1 AND autoadd_config=0
#                              (default manual approval: the radio stores
#                              NOTHING it only hears; OM keeps candidates in
#                              its archive and the user approves -> stored via
#                              cmd 0x09 update_contact, the "add to radio"
#                              action)
_mc_auto_add_unsupported: set = set()  # radios that errored on cmd 38/58 (old fw)


def _mc_auto_add_configured(config_id, default=False):
    """The node's configured auto-add preference (config.json), default False."""
    with CONFIG_LOCK:
        for n in CONFIG.get("mc_nodes", []):
            if n.get("id") == config_id:
                return n.get("auto_add_contacts", False) is not False
    return default


def _mc_auto_add_unsupported_event(event):
    """Old companion firmware replies ERR_CODE_UNSUPPORTED_CMD to cmd 38/58."""
    payload = getattr(event, "payload", None) or {}
    text = f"{payload}".lower()
    return (
        "unsupported" in text
        or "err_code_unsupported" in text
        or "not supported" in text
        or "unknown" in text
    )


async def _set_mc_auto_add_on_mc(mc, manual):
    """Push the auto-add preference to the device.

    manual=True  -> set_manual_add_contacts(True)  + autoadd_config=0 (nothing
                   auto-stored — the firmware only stores what the type whitelist
                   allows, and we zero it).
    manual=False -> set_manual_add_contacts(False) (stock auto-store).

    Returns the list of command results. The lib returns Events (not raises) on
    a device rejection, so classification happens here from the events.
    """
    try:
        results = [await mc.commands.set_manual_add_contacts(bool(manual))]
    except AttributeError:
        raise RuntimeError("Installed meshcore lib has no set_manual_add_contacts support")
    if manual:
        try:
            results.append(await mc.commands.set_autoadd_config(0))
        except AttributeError:
            pass  # older lib without cmd 58 — the manual bit alone still blocks most
    return results


async def _assert_mc_auto_add_async(config_id, mc=None, known_manual=None):
    """Enforce the configured auto-add preference on the device. Mirrors the
    flood-scope assert: the device reports its own state in SELF_INFO
    (node_info.manual_add_contacts), so we only write when it differs from the
    OM config. Runs at connect (mc passed in, before the connection object is
    published to mc_connections) and on demand from the settings route.

    Returns the applied manual_add state (True = manual approval active).
    Failure is non-fatal + warned once — OM keeps working; the radio keeps its
    own behaviour when the firmware is too old to change it.
    """
    if config_id in _mc_auto_add_unsupported:
        return None
    if mc is None:
        mc, _ = _get_mc(config_id)
    if known_manual is None:
        with mc_connections_lock:
            info = dict(mc_connections.get(config_id, {}).get("node_info", {}) or {})
        known_manual = bool(info.get("manual_add_contacts", False))
    current_manual = known_manual
    desired_manual = not _mc_auto_add_configured(config_id)
    if current_manual == desired_manual:
        return current_manual  # already in the desired state — no write
    results = await _set_mc_auto_add_on_mc(mc, desired_manual)
    for result in results:
        if result is None:
            continue
        if getattr(result, "type", None) == EventType.ERROR:
            if _mc_auto_add_unsupported_event(result):
                _mc_auto_add_unsupported.add(config_id)
                log.warning(
                    f"[MC:{config_id}] Auto-add commands unsupported by this "
                    f"firmware — manual approval disabled for it: "
                    f"{getattr(result, 'payload', {})}"
                )
                return current_manual
            raise RuntimeError(
                f"Device rejected auto-add command: {getattr(result, 'payload', {})}"
            )
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if state is not None:
            state.setdefault("node_info", {})["manual_add_contacts"] = desired_manual
    mode = "manual approval" if desired_manual else "auto-add"
    log.info(f"[MC:{config_id}] Contact storage: {mode} active on device")
    return desired_manual


def apply_mc_auto_add_contacts(config_id, timeout=10):
    """Public entry for the settings route: apply the current config preference
    immediately (does not wait for a reconnect)."""
    return run_mc(_assert_mc_auto_add_async(config_id), timeout=timeout)


def get_mc_auto_add_state(config_id):
    """(supported, manual_active) for API surfaces. manual_active reflects what
    the device reports (node_info.manual_add_contacts); None when this radio has
    no device info yet."""
    manual = None
    with mc_connections_lock:
        info = mc_connections.get(config_id, {}).get("node_info") or {}
    if info:
        manual = bool(info.get("manual_add_contacts", False))
    return (config_id not in _mc_auto_add_unsupported, manual)


async def _store_mc_contact_async(config_id, contact):
    """Push a full contact record to the device NVS (manual-approval 'add to
    radio', cmd 0x09 update_contact). Returns the lib Event so callers can
    classify rejections into user-facing messages."""
    mc, _ = _get_mc(config_id)
    return await mc.commands.update_contact(contact)


def store_mc_contact(config_id, contact, timeout=15):
    """Public entry: store a contact record onto the radio's contact list."""
    return run_mc(_store_mc_contact_async(config_id, contact), timeout=timeout)


async def _set_mc_flood_scope_on_mc(mc, region):
    """Send CMD_SET_FLOOD_SCOPE (54). region None -> clear (unscoped).

    The transport key MUST be the raw first-16-bytes of sha256('#region') — the
    firmware computes scope keys from the '#'-prefixed name (see firmware
    TransportKey::calcTransportCode and MeshMonitor's shipped set_flood_scope).
    The meshcore python lib's string path hashes the BARE name (no '#'), which
    yields a DIFFERENT key that no repeater/scoped node recognizes — so we never
    pass a bare string: region names are converted to key bytes here and the lib
    sends bytes verbatim. None is sent as-is (lib turns it into a 16-zero clear).

    The lib's set_flood_scope returns an Event (OK or ERROR) — it does NOT raise
    on a device rejection, so classification happens here from the returned
    event, never from a raised exception."""
    try:
        if region is None:
            return await mc.commands.set_flood_scope(None)
        return await mc.commands.set_flood_scope(_mc_scope_key_bytes(region))
    except AttributeError:
        raise RuntimeError("Installed meshcore lib has no set_flood_scope support")


def _mc_scope_key_bytes(region):
    """Raw 16-byte transport key for a region name — sha256('#name')[:16].

    Authoritative derivation (firmware TransportKey::calcTransportCode; also the
    key MeshMonitor's shipped set_flood_scope sends): the name is hashed WITH a
    leading '#'. The meshcore python lib hashes bare names, which is wrong for
    every named scope — so OM derives the key itself and passes bytes."""
    return hashlib.sha256(("#" + region).encode("utf-8")).digest()[:16]


def _mc_scope_error_is_unsupported(event):
    """Old companion firmware replies ERROR (ERR_CODE_UNSUPPORTED_CMD) to cmd 54."""
    payload = getattr(event, "payload", None) or {}
    text = f"{payload}".lower()
    return (
        "unsupported" in text
        or "err_code_unsupported" in text
        or "not supported" in text
        or "unknown" in text
    )


async def _assert_mc_scope_async(config_id, region, mc=None):
    """Assert the device's single scope slot = region (str) or unscoped (None).
    Runs under the per-radio scope lock. No-op when the radio already holds it.

    mc may be passed in (connect-time reapply runs before the connection object
    is published to mc_connections, so _get_mc would fail there); otherwise the
    live connection is looked up.

    If the radio rejects cmd 54 (firmware < the scope feature), it is marked
    unsupported once, warned, and scoping is silently skipped for it thereafter —
    OM keeps working unscoped, never crash-looping the send path."""
    if config_id in _mc_scope_unsupported:
        return
    if _mc_scope_cache.get(config_id, _MC_SCOPE_UNKNOWN) == region:
        return
    if mc is None:
        mc, _ = _get_mc(config_id)
    result = await _set_mc_flood_scope_on_mc(mc, region)
    if result.type == EventType.ERROR:
        if _mc_scope_error_is_unsupported(result):
            _mc_scope_unsupported.add(config_id)
            log.warning(
                f"[MC:{config_id}] Flood scope unsupported by this radio/firmware — "
                f"region scoping disabled for it: {getattr(result, 'payload', {})}"
            )
            return
        raise RuntimeError(
            f"Device rejected flood scope command: {getattr(result, 'payload', {})}"
        )
    _mc_scope_cache[config_id] = region


def _mc_scope_key_for(region):
    """Hex transport key for a region name — sha256('#name') first 16 bytes.

    Used for display/tests only; the wire command always sends the raw bytes
    from _mc_scope_key_bytes (never a bare name through the lib's string path,
    which hashes without the '#' and produces a wrong key)."""
    return _mc_scope_key_bytes(region).hex()


def resolve_mc_send_scope(config_id, chan_idx=None):
    """Resolution order for a send: channel scope -> node default scope -> unscoped.
    Returns MC_SCOPE_NONE when the channel is explicitly unscoped."""
    if chan_idx is not None:
        chan_scope = _mc_channel_scope(config_id, chan_idx)
        if chan_scope is not None:
            return chan_scope
    return _mc_configured_scope(config_id)


def _assert_mc_scope_locked(config_id, chan_idx=None, timeout=10):
    """Resolve + assert the device's single scope slot. Caller MUST hold the
    per-radio scope lock (it must cover the whole send, not just the assert).

    Returns the scope name asserted (or None). Semantics under set-and-leave:
    - resolved region != None → assert it on the device (cmd 54).
    - resolved None AND we previously asserted a region → clear (undo ours), so
      a channel-scoped send cannot leak its scope into a later unscoped send.
    - resolved None AND we never asserted (cache UNKNOWN) → leave the device
      exactly as-is — a default scope the MeshCore phone app set on the node
      keeps applying to OM's sends too. OM scoping stays inert until a region
      is actually configured in OM."""
    region = resolve_mc_send_scope(config_id, chan_idx=chan_idx)
    cached = _mc_scope_cache.get(config_id, _MC_SCOPE_UNKNOWN)
    if region == MC_SCOPE_NONE:
        # Explicitly unscoped: clear the slot even if we never asserted it —
        # a scope left there (phone app, or before a reconnect) must not leak in.
        if cached is not None:
            run_mc(_assert_mc_scope_async(config_id, None), timeout=timeout)
        return None
    if region is None:
        if cached in (_MC_SCOPE_UNKNOWN, None):
            return None  # nothing of ours to undo — leave the device scope alone
        # Undo our own earlier assertion so this send is unscoped (or reverts to
        # whatever default the node itself carries).
        run_mc(_assert_mc_scope_async(config_id, None), timeout=timeout)
        return None
    if cached == region:
        return region
    run_mc(_assert_mc_scope_async(config_id, region), timeout=timeout)
    return region


def assert_mc_scope_before_send(config_id, chan_idx=None, timeout=10):
    """Sync entry for one-shot send paths that are themselves atomic (advert,
    statusreq): resolve + assert under the per-radio lock."""
    with _mc_scope_lock(config_id):
        return _assert_mc_scope_locked(config_id, chan_idx=chan_idx, timeout=timeout)


def reset_mc_scope_cache(config_id):
    """Forget the asserted scope (called on connect) so the first send after a
    reconnect always re-asserts the configured scope."""
    _mc_scope_cache.pop(config_id, None)
    _mc_scope_unsupported.discard(config_id)


def get_mc_scope_state(config_id):
    """Public read of a radio's scope state for API surfaces.

    Returns (supported, active_name): supported is False when the radio/firmware
    rejected cmd 54 (scoping disabled for it); active_name is the last region OM
    asserted on the device, or None when unscoped/cleared or never asserted this
    connection (the UNKNOWN sentinel is folded to None — the API only reports
    asserted scope, which is what a UI can meaningfully show)."""
    active = _mc_scope_cache.get(config_id, _MC_SCOPE_UNKNOWN)
    if active is _MC_SCOPE_UNKNOWN:
        active = None
    return (config_id not in _mc_scope_unsupported, active)


# --- Region discovery (phone-app style) ---
# Mechanism (verified against MeshMonitor PR #3765 + firmware behavior):
#   1. 0-hop DISCOVER sweep (~8s) collects repeaters/rooms in DIRECT range, in
#      arrival order. A repeater only answers a REGIONS anon-request over a
#      DIRECT route, so only 0-hop responders are worth querying.
#   2. Per responder: raw ANON_REQ regions frame is sent, then the
#      BINARY_RESPONSE whose tag equals this request's tag is parsed. The
#      repeater echoes the request timestamp/tag in reply_data[0:4]
#      (examples/simple_repeater/MyMesh.cpp handleAnonRegionsReq), and the
#      companion matches that tag against pending_req before emitting
#      PUSH_CODE_BINARY_RESPONSE with the same 4-byte tag
#      (examples/companion_radio/MyMesh.cpp onContactResponse). The library
#      reader exposes that tag on the BINARY_RESPONSE event and MSG_SENT
#      returns the very same tag as expected_ack (commands/base.py
#      send_anon_req / reader.py BINARY_RESPONSE). We subscribe to the generic
#      event and match by tag (never "first response of any kind"), serialized
#      per radio so a concurrent op cannot steal the reply.
#   3. The reply carries clock(4 LE) + a NUL-terminated, comma-separated ASCII
#      list of region names ('*' = the wildcard/unscoped region).
_mc_region_discover_locks: dict = {}
_mc_region_discover_serial_locks: dict = {}
# What a region name may look like: MeshCore lowercases them and allows letters,
# digits and hyphens; '*' is the wildcard/unscoped pseudo-region.
_MC_REGION_NAME_RE = re.compile(r"(\*|[a-z0-9][a-z0-9-]{0,31})")
# What the last 0-hop regions read actually got, per radio: the Manage panel
# shows it, because an empty list alone cannot say whether the repeater was
# silent, answered nothing, or answered with something unparseable
# (Filip, 2026-10-16: "No regions reported" while the RPTR had regions).
_mc_regions_read_diag: dict = {}


def _mc_region_discover_lock(config_id):
    lock = _mc_region_discover_locks.get(config_id)
    if lock is None:
        lock = _mc_region_discover_locks[config_id] = asyncio.Lock()
    return lock


def _mc_region_discover_serial_lock(config_id):
    """Serializes the raw anon send + reply wait against other anon/radio ops
    on the same radio (the reply channel is tag-less, so concurrent ops could
    cross-match). Distinct from the discover lock so two sequential queries
    within one discover run each hold the serial lock without deadlocking."""
    lock = _mc_region_discover_serial_locks.get(config_id)
    if lock is None:
        lock = _mc_region_discover_serial_locks[config_id] = asyncio.Lock()
    return lock


def _mc_parse_regions_reply(response_data_hex):
    """Parse a REGIONS BinaryResponse payload into region names.

    The repeater adds [sender_timestamp:4][clock:4][names], and the companion
    strips the echoed request tag before BINARY_RESPONSE (MyMesh.cpp
    handleAnonRegionsReq + companion onContactResponse), so the data starts with
    the repeater clock (4 bytes) followed by a NUL-terminated, comma-separated
    ASCII list of region names ('*' = wildcard/unscoped). The library's own
    parser for this response also skips the first 4 bytes (`commands/binary.py`:
    `pbuf.read(4)` then decode).

    Skipping those 4 bytes is not cosmetic. On Filip's repeater (2026-10-16) the
    clock bytes decoded to printable `;j*,` and, because the fourth byte happened
    to be a comma, the panel showed `;j*` as if it were the first region.
    Dropping the header is the library's rule; the per-name filter below is the
    second line of defence, so header bytes that happen to look like text cannot
    pose as a region either.
    """
    if not response_data_hex:
        return []
    try:
        raw = bytes.fromhex(response_data_hex)
    except (TypeError, ValueError):
        return []
    body = raw[4:] if len(raw) > 4 else b""
    end = body.find(b"\0")
    if end >= 0:
        body = body[:end]
    # MeshCore src/helpers/RegionMap.cpp:319-353 exportNamesTo(): the wildcard
    # '*' is written first followed by ',', then each region name followed by
    # ',' (the trailing comma is removed). So the separator is a COMMA, and
    # this parser already split on it before S555. Claude, S556: the S555
    # panel text "*sisi-notsi-goreueurope" was read off the panel, whose chips
    # had no gap between them; the raw reply bytes were NOT captured, so a
    # glued wire reply is unproven. Splitting a leading '*' off a token is kept
    # only as a harmless guard (a region name never starts with '*').
    out = []
    for raw_token in body.decode("ascii", "ignore").split(","):
        token = raw_token.strip().lower()
        if not token:
            continue
        if token == "*":
            candidates = ["*"]
        elif token.startswith("*"):
            candidates = ["*", token[1:].strip()]
        else:
            candidates = [token]
        for cand in candidates:
            if not cand or not _MC_REGION_NAME_RE.fullmatch(cand):
                continue
            if cand not in out:
                out.append(cand)
    return out


def _mc_note_regions_read(config_id, full_key, names=None, raw=None, no_reply=False,
                         send_failed=False, error=None):
    """Remember what a 0-hop regions read got, for the Manage panel to show.

    An empty list on its own cannot distinguish 'the repeater stayed silent'
    from 'it answered something we could not parse' from 'it really has none'.
    """
    try:
        size = len(bytes.fromhex(raw)) if isinstance(raw, str) else (len(raw) if raw else 0)
    except (TypeError, ValueError):
        size = 0
    _mc_regions_read_diag[config_id] = {
        "full_key": full_key,
        "at": int(time.time()),
        "got_reply": not (no_reply or send_failed),
        "no_reply": bool(no_reply),
        "send_failed": bool(send_failed),
        "reply_bytes": size,
        # A short hex preview of the raw reply: the residue bug of 2026-10-16
        # (`;j*`) was only explainable from the actual bytes.
        "reply_hex": (raw[:64] if isinstance(raw, str) else ""),
        "names": list(names or []),
        "error": error,
    }


def _mc_event_tag(event):
    """4-byte tag on an event as lowercase hex, or '' when the event has none.

    BINARY_RESPONSE carries payload["tag"] and attributes["tag"] (meshcore
    reader.py sets both from the 4 bytes after the reserved byte in the
    0x8C frame); MSG_SENT carries payload["expected_ack"] (reader.py) which is
    the same tag the companion put on the request.
    """
    payload = getattr(event, "payload", None)
    attributes = getattr(event, "attributes", None)
    for src in (payload, attributes):
        if not isinstance(src, dict):
            continue
        for key in ("tag", "expected_ack"):
            if src.get(key) is not None:
                code = _mc_normalize_ack_code(src.get(key))
                if code:
                    return code
    return ""


def _mc_event_sender_prefix(event):
    """Sender pubkey prefix carried by an event (login/status pushes), or ''."""
    payload = getattr(event, "payload", None)
    attributes = getattr(event, "attributes", None)
    for src in (payload, attributes):
        if not isinstance(src, dict):
            continue
        for key in ("pubkey_prefix", "pubkey_pre", "sender_pubkey_prefix"):
            value = src.get(key)
            if value:
                text = str(value).strip().lower()
                if text:
                    return text
    return ""


def _mc_binary_event_matches(event, expected_tag="", expected_prefix=""):
    """True only when the event is provably OUR reply.

    Primary proof is the 4-byte tag: the companion echoes the request tag into
    the response and puts that same tag on BINARY_RESPONSE, while send_anon_req
    / send_binary_req return it as MSG_SENT expected_ack. If the event has no
    tag at all, fall back to the sender pubkey prefix when the push carries one
    (LOGIN_SUCCESS/LOGIN_FAILED, STATUS_RESPONSE/telemetry push shapes). When
    neither proof is available, return False — an unrelated response is never
    accepted just because it arrived first.
    """
    expected_tag = _mc_normalize_ack_code(expected_tag) if expected_tag else ""
    tag = _mc_event_tag(event)
    if expected_tag:
        if tag:
            return tag == expected_tag
    prefix = _mc_event_sender_prefix(event)
    if expected_prefix and prefix:
        want = str(expected_prefix).strip().lower()
        return prefix.startswith(want) or want.startswith(prefix)
    return False


async def _mc_query_responder_regions(config_id, mc, full_key, timeout=15,
                                      redact_secret=None):
    """Ask one 0-hop responder for its region list via ANON_REQ REGIONS.

    The python lib's send_anon_req builds the correct frame ([57][pubkey:32]
    [0x01][path]) and zero-hops flood contacts. Its req_regions_sync waits on
    the right tag but we need the generic event anyway for the diagnostics
    cache, so we subscribe to BINARY_RESPONSE and accept only the event whose
    tag equals this request's MSG_SENT expected_ack (falling back to sender
    prefix only if the event has no tag). Runs under the per-radio serial lock
    so a concurrent op can't steal the reply. Returns a list of region names
    (empty = answered with none)."""
    async with _mc_region_discover_serial_lock(config_id):
        # Resolve the contact record so send_anon_req has a return path.
        with mc_connections_lock:
            contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
        contact = contacts.get(full_key)
        if contact is None:
            contact = {"public_key": full_key, "out_path_len": -1, "out_path": ""}

        binary_events = []

        def _on_binary(ev):
            binary_events.append((time.monotonic(), ev))

        sub = mc.subscribe(EventType.BINARY_RESPONSE, _on_binary)

        async def _send_and_wait():
            try:
                # S556-V: hold the library request lock only for the send until
                # MSG_SENT gives us the tag; the reply wait is by tag below.
                async with _mc_request_lock(mc):
                    sent = await mc.commands.send_anon_req(
                        contact, AnonReqType.REGIONS, min_timeout=timeout
                    )
                if sent is None or sent.type == EventType.ERROR:
                    _mc_note_regions_read(config_id, full_key, send_failed=True)
                    return []
            except Exception as e:
                err_text = _mc_redact_secret_text(str(e), redact_secret)
                log.info(f"[MC:{config_id}] regions query to {full_key[:12]} failed to send: {err_text}")
                _mc_note_regions_read(config_id, full_key, send_failed=True, error=err_text)
                return []
            expected_tag = _mc_result_expected_ack(sent)
            # Wait for OUR BINARY_RESPONSE, then give it a short grace window in
            # case it lands just after we check.
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                for _at, ev in binary_events:
                    if not _mc_binary_event_matches(ev, expected_tag, full_key[:12]):
                        continue
                    raw = (ev.payload or {}).get("data")
                    names = _mc_parse_regions_reply(raw)
                    _mc_note_regions_read(config_id, full_key, raw=raw, names=names)
                    return names
                await asyncio.sleep(0.1)
            _mc_note_regions_read(config_id, full_key, no_reply=True)
            return []

        try:
            return await asyncio.wait_for(_send_and_wait(), timeout=timeout + 2)
        except asyncio.TimeoutError:
            _mc_note_regions_read(config_id, full_key, no_reply=True)
            return []
        finally:
            sub.unsubscribe()


# --- S555 (Filip): anonymous owner ping for repeaters / room servers --------
# Stock repeater source (meshcore-dev/MeshCore, examples/simple_repeater/MyMesh.cpp):
#  * handleAnonRegionsReq / handleAnonOwnerReq / handleAnonClockReq answer
#    ANON_REQ REGIONS/OWNER/BASIC without a login, but only when the packet is
#    ROUTE_DIRECT (onAnonDataRecv), and each is gated by anon_limiter(4, 180).
#  * The repeater echoes sender_timestamp as the 4-byte tag and puts the clock in
#    the next 4 bytes, then "%s\n%s" node_name + owner_info.
#  * A LOGIN is accepted on flood too: onAnonDataRecv passes packet->isRouteFlood()
#    to handleLoginReq, and its reply uses createPathReturn() when the request
#    was flooded. BaseChatMesh::onContactPathRecv stores the learned out_path
#    and the companion pushes PUSH_CODE_PATH_UPDATED (0x81 PATH_UPDATE); the
#    library dispatches EventType.PATH_UPDATE and reader.py marks contacts
#    dirty; OM's on_path_update refreshes them with get_contacts().
#  * The repeater reply starts with the echoed sender_timestamp/tag [4B]. The
#    companion matches it against pending_req and emits PUSH_CODE_BINARY_RESPONSE
#    with that same 4-byte tag followed by response_data (reply_data[4:], i.e.
#    the echoed timestamp stripped). reader.py exposes the tag on the
#    BINARY_RESPONSE event, and send_anon_req returns the same tag as MSG_SENT
#    expected_ack. We match replies by that tag — never by "first binary
#    response of any kind".
_MC_ANON_MAX = 4
_MC_ANON_WINDOW_S = 180.0
_mc_anon_req_history: dict = {}


def _mc_anon_rate_check(config_id, full_key, now=None):
    """Reserve one anonymous request slot, or report how long to wait.

    The repeater's own limiter is 4 per 180 s. OM tracks the requests it sends
    so a 5th ping inside the window is refused locally instead of wasting air.
    """
    key = (str(config_id), str(full_key).lower())
    now = time.monotonic() if now is None else float(now)
    hist = [t for t in _mc_anon_req_history.get(key, []) if now - t < _MC_ANON_WINDOW_S]
    if len(hist) >= _MC_ANON_MAX:
        _mc_anon_req_history[key] = hist
        retry = _MC_ANON_WINDOW_S - (now - hist[0])
        return False, max(1, int(retry + 0.999))
    hist.append(now)
    _mc_anon_req_history[key] = hist
    return True, 0


def _mc_anon_rate_release(config_id, full_key):
    """Give the reserved slot back when the request never left the radio."""
    key = (str(config_id), str(full_key).lower())
    hist = _mc_anon_req_history.get(key)
    if hist:
        hist.pop()
        if not hist:
            _mc_anon_req_history.pop(key, None)


def _mc_parse_owner_reply(response_data_hex):
    """Parse a repeater's anonymous OWNER reply (BINARY_RESPONSE data hex).

    Layout after the companion strips the echoed timestamp:
      [repeater clock 4B LE][node_name "\\n" owner_info, NUL padded]
    """
    if not response_data_hex:
        return None
    try:
        raw = bytes.fromhex(str(response_data_hex))
    except (TypeError, ValueError):
        return None
    if len(raw) < 4:
        return None
    clock = int.from_bytes(raw[:4], "little", signed=False)
    body = raw[4:].split(b"\x00", 1)[0].decode("utf-8", "ignore")
    parts = body.split("\n", 1)
    name = parts[0].strip()
    owner = parts[1].strip() if len(parts) > 1 else ""
    return {"name": name, "owner": owner, "clock": clock}


def _mc_is_reply_rx(payload):
    """True for an over-the-air reply packet: RESPONSE or PATH_RETURN.

    A flood reply comes back as PATH_RETURN (PAYLOAD_TYPE_PATH, 0x08) carrying
    the response in its extra field; a direct reply is PAYLOAD_TYPE_RESPONSE
    (0x01). Both use the same outer [dest hash][src hash][MAC][cipher] layout.
    """
    if not isinstance(payload, dict):
        return False
    name = str(payload.get("payload_typename") or "").upper()
    return name in ("RESPONSE", "PATH") or payload.get("payload_type") in (1, 8)


# Backwards-compatible name used by older tests/helpers.
def _mc_is_response_rx(payload):
    return _mc_is_reply_rx(payload)


def _mc_reply_rx_pkt_payload(rx):
    """Raw bytes of the MeshCore packet payload (after header/transport/path)."""
    raw = rx.get("pkt_payload")
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return bytes(raw)
    if isinstance(raw, str) and raw:
        try:
            return bytes.fromhex(raw)
        except ValueError:
            return b""
    # Fallback: reader.py also stores the full raw packet hex in "payload".
    # Skip header, optional transport codes, and path using the row's path hash
    # size (path_len * path_hash_size bytes) so multi-byte path hashes work.
    full = rx.get("payload")
    if isinstance(full, str) and full:
        try:
            full = bytes.fromhex(full)
        except ValueError:
            return b""
    if isinstance(full, (bytes, bytearray, memoryview)):
        full = bytes(full)
        if len(full) < 2:
            return b""
        i = 1
        if (full[0] & 0x03) in (0, 3):
            i += 4
        if i >= len(full):
            return b""
        path_byte = full[i]
        i += 1
        hash_size = ((path_byte >> 6) & 0x03) + 1
        path_len = path_byte & 0x3F
        i += path_len * hash_size
        if i <= len(full):
            return full[i:]
    return b""


def _mc_payload_hash_size(rx):
    """Byte length of the payload's dest/src node hashes.

    Verified against meshcore-dev/MeshCore main:
      * src/Packet.h:34 PAYLOAD_VER_1 = 0x00 -> 1-byte src/dest hashes, 2-byte
        MAC (docs/packet_format.md Payload Versions);
      * src/MeshCore.h:18 PATH_HASH_SIZE = 1; src/Identity.h:19-21
        copyHashTo() copies that prefix of pub_key ("hash is just prefix of
        pub_key");
      * src/Mesh.cpp createDatagram() (503-505) and createPathReturn()
        (462-464) write dest_hash then src_hash using copyHashTo() with the
        default 1-byte length, then encryptThenMAC() (MAC + ciphertext);
        docs/payloads.md: destination/source hash = 1 byte, first byte of the
        node's public key.

    The packet's path hash size (1/2/3 bytes, encoded in path_length bits 6-7)
    sizes entries in packet.path[] only — it is a different field from the
    payload's 1-byte dest/src hashes. For an unknown/future payload version we
    refuse to guess: return None so no RX row is matched.
    """
    ver = rx.get("payload_ver")
    if ver is None:
        return 1  # MeshCore v1 is the only documented/implemented payload version
    try:
        ver = int(ver)
    except (TypeError, ValueError):
        return None
    return 1 if ver == 0 else None


def _mc_reply_rx_matches(rx, own_key, peer_key):
    """True only for a RESPONSE/PATH row that is provably OUR reply.

    MeshCore datagram / PATH_RETURN payload layout:
      [dest_hash:1][src_hash:1][MAC:2][ciphertext...]
    (src/Packet.h:19-31, src/Mesh.cpp:462-464, 503-505; docs/payloads.md).
    dest_hash must be our own node's hash (first byte of OUR public key) and
    src_hash must be the target repeater's (first byte of ITS public key).
    An overheard RESPONSE for another pair fails one of those checks. The row's
    path_hash_size is used when extracting the payload from a full packet hex
    (see _mc_reply_rx_pkt_payload), and remains reported as the path hash
    width; it is not confused with the payload dest/src hash width.
    """
    if not _mc_is_reply_rx(rx):
        return False
    own = str(own_key or "").strip().lower()
    peer = str(peer_key or "").strip().lower()
    if len(own) < 2 or len(peer) < 2:
        return False
    size = _mc_payload_hash_size(rx)
    if not size:
        return False
    payload = _mc_reply_rx_pkt_payload(rx)
    if len(payload) < size * 2 + 2:  # two hashes + 2-byte MAC at minimum
        return False
    return (payload[:size].hex() == own[:size * 2]
            and payload[size:size * 2].hex() == peer[:size * 2])


def _mc_pick_owner_reply_rx(rx_events, sent_wall=0, own_key="", peer_key="", sent_mono=None):
    """Pick the RX log row for the packet that carried OUR reply.

    No match (unrelated sender/dest, missing hashes, unknown payload version,
    stale row) returns None; callers then report SNR/route as not captured
    instead of guessing from an overheard RESPONSE.
    """
    candidates = []
    for item in (rx_events or []):
        try:
            at, payload = item
        except (TypeError, ValueError):
            continue
        if not _mc_reply_rx_matches(payload, own_key, peer_key):
            continue
        if sent_mono is not None and at is not None and at < sent_mono - 0.25:
            continue
        if sent_wall:
            try:
                recv = int(payload.get("recv_time")) if payload.get("recv_time") is not None else None
            except (TypeError, ValueError):
                recv = None
            if recv is not None and recv < sent_wall - 1:
                continue
        candidates.append((at, payload))
    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0] is None, x[0] if x[0] is not None else 0.0))
    return candidates[-1][1]


def _mc_owner_rx_fields(rx):
    if not rx:
        return {
            "reply_path": "", "reply_path_len": None, "reply_path_hash_size": None,
            "reply_rssi": None, "reply_snr": None, "reply_route_type": None,
            "reply_payload_type": None, "reply_recv_time": None,
            "reply_captured": False,
        }
    path = rx.get("path") or ""
    return {
        "reply_path": path,
        "reply_path_len": rx.get("path_len", 0 if path == "" else None),
        "reply_path_hash_size": rx.get("path_hash_size"),
        "reply_rssi": rx.get("rssi"),
        "reply_snr": rx.get("snr"),
        "reply_route_type": rx.get("route_typename"),
        "reply_payload_type": rx.get("payload_typename"),
        "reply_recv_time": rx.get("recv_time"),
        "reply_captured": True,
    }


# S555-Q2: anonymous + status Ping constants.
_MC_PING_ANON_TIMEOUT_S = 6.0
_MC_PING_LINK_TIMEOUT_S = 6.0
_MC_PING_NEIGHBOURS_TIMEOUT_S = 6.0
# S555-T5: the companion returns its own estimated round-trip timeout (ms) in
# RESP_CODE_SENT (examples/companion_radio/MyMesh.cpp:888-895 calcDirectTimeout
# /calcFloodTimeout, 1583-1593, 1634-1645, 1684-1694, 1725-1735); the installed
# meshcore library exposes it as MSG_SENT.payload["suggested_timeout"]
# (reader.py:206-214) and its req_*_sync uses suggested/800 with a min_timeout
# floor (commands/binary.py:33-34). A fixed 6 s floor was shorter than a
# multi-hop round trip via a relay. Use the suggested timeout with a margin,
# never below the measured login RTT x 1.5, capped inside the 95 s Ping budget.
_MC_PING_LINK_TIMEOUT_FLOOR_S = 6.0
_MC_PING_LINK_SUGGESTED_MARGIN = 1.25   # same 1.25x as the library's /800
_MC_PING_LINK_RTT_MARGIN = 1.5
_MC_PING_BUDGET_S = 95.0                # ping_mc_node() default run_mc timeout
_MC_PING_BUDGET_SAFETY_S = 5.0
_MC_PING_CLOCK_WRONG_S = 300        # more than 5 minutes off = "clock wrong"
_MC_PING_BATT_EMPTY_V = 3.30        # rough Li-ion 0 %
_MC_PING_BATT_FULL_V = 4.20         # rough Li-ion 100 %
# S555-R2: MeshCore upstream examples/simple_repeater/MyMesh.cpp:
#  * handleLoginReq (line 103) returns 0 for an invalid password (line 125);
#  * onAnonDataRecv (line 699) then does `if (reply_len == 0) return;` (line
#    722), so a login the repeater will not accept sends NO reply at all.
# A silent login therefore cannot distinguish a wrong/blank password from a
# lost packet ("the repeater did not hear us"): OM must never say "refused"
# or claim a guest password as fact.
_MC_PING_LOGIN_NO_ANSWER_REACHABLE = (
    "No answer to the guest login: this repeater most likely has a guest "
    "password. Status needs a login."
)
_MC_PING_LOGIN_NO_ANSWER_UNREACHABLE = (
    "No answer: the repeater did not hear us, or it has a guest password."
)
_MC_PING_SAVED_LOGIN_NO_ANSWER = (
    "No answer to the saved login (wrong password, or not heard)."
)
# S556-U (Filip): a password typed into the Ping panel is used for that Ping
# only unless the login answered LOGIN_OK and the browser's Remember rule
# allows saving it. A silent/typed login is never stored and must say so.
_MC_PING_TYPED_LOGIN_NO_ANSWER = (
    "Not saved: no answer to this password."
)
_MC_PING_LOGIN_NO_ANSWER_STATES = (
    "login_no_answer_reachable",
    "login_no_answer_unreachable",
    "saved_login_no_answer",
)
_MC_PING_PASSWORD_REDACTED = "[redacted]"
# S556-V (finding 4): a password can only be echoed by a dynamic error/log
# string, never by a key, path, hash, name or OM-built label. Scrub only
# strings under these error/display keys so a short password ("aa", "1234",
# "guest") cannot corrupt full_key, pubkey_pre, out_path or login.label.
_MC_SECRET_TEXT_KEYS = {
    "error", "errors", "reason", "note", "message", "detail",
    "summary", "status_error", "status_message", "telemetry_error",
    "neighbours_error", "login_error", "device_error", "last_error",
}
_MC_SECRET_TEXT_SUFFIXES = ("_error", "_errors", "_reason", "_note", "_message", "_detail")
# S556-V (finding 5): bound the zero-RF pre-send contact lookup.
_MC_RADIO_LOOKUP_TIMEOUT_S = 3.0
# S556-V (nit 1): budget-expired sections are skipped, not transmitted.
_MC_PING_TIME_UP = "Not sent: Ping time used up"


def _mc_redact_secret_text(text, secret):
    """Replace an exact secret in a log/error string before it is emitted.

    S556-U: the Ping password travels only in the POST body. It must never
    reach a server log line or a response JSON field, even when a library
    exception happens to quote the request it failed to send.
    """
    if not secret or not isinstance(text, str) or not text:
        return text
    try:
        return text.replace(str(secret), _MC_PING_PASSWORD_REDACTED)
    except Exception:
        return text


def _mc_redact_secret_obj(obj, secret, _in_error=False):
    """Scrub one exact secret from error/display strings in a result object.

    S556-V (finding 4): the old version replaced the secret in EVERY string,
    so a short or common password rewrote full_key (an all-"aa" key), hex
    paths, names and OM-built labels. Only error/display text can echo the
    password; structural fields are always left untouched.
    """
    if not secret:
        return obj
    if isinstance(obj, str):
        return _mc_redact_secret_text(obj, secret) if _in_error else obj
    if isinstance(obj, list):
        return [_mc_redact_secret_obj(v, secret, _in_error) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_mc_redact_secret_obj(v, secret, _in_error) for v in obj)
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            key = str(k).lower()
            # Claude, S556 review: any *_error / *_reason / ... key is error text
            # too, so a section added later cannot slip past this second layer.
            nested_error = (_in_error or key in _MC_SECRET_TEXT_KEYS
                            or key.endswith(_MC_SECRET_TEXT_SUFFIXES))
            out[k] = _mc_redact_secret_obj(v, secret, nested_error)
        return out
    return obj


class _McNullRequestLock:
    """No-op async context for fakes without a meshcore request lock."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _mc_request_lock(mc):
    """The radio's meshcore per-request lock, or a no-op context.

    Installed meshcore CommandHandlerBase creates ``_mesh_request_lock``
    (venv meshcore/commands/base.py:138-143) and its req_*_sync helpers hold
    it across send + wait (binary.py:22,52,172). ``send()`` itself does not
    take it (base.py:213-322), so OM must hold it from the send until the
    MSG_SENT tag is returned. It is NOT reentrant: no OM caller holds it
    (grep: OM only takes it here, release-before-wait), and every caller below
    uses it only around the send call, never around a library req_*_sync.
    """
    cmds = getattr(mc, "commands", None)
    if cmds is None:
        return _McNullRequestLock()
    try:
        lock = getattr(cmds, "_mesh_request_lock", None)
    except Exception:
        lock = None
    if lock is not None and hasattr(lock, "__aenter__") and hasattr(lock, "__aexit__"):
        return lock
    return _McNullRequestLock()


def _mc_ping_time_up(deadline_mono):
    """True when the Ping budget has actually been spent (never floored)."""
    if deadline_mono is None:
        return False
    try:
        return time.monotonic() >= float(deadline_mono)
    except (TypeError, ValueError):
        return False


_MC_ACL_ROLE_NAMES = {0: "guest", 1: "read-only", 2: "read-write", 3: "admin"}


def _mc_login_role_name(info):
    """ACL role carried by a LOGIN_OK result.

    reader.py exposes the companion's data[6] as permissions/is_admin and
    (frame >= 13 bytes) data[7] as acl_permissions. Firmware
    examples/simple_repeater/MyMesh.cpp:90-140 handleLoginReq looks the sender
    up in the ACL first when the password is blank; the role bits are
    PERM_ACL_ROLE_MASK = 3: 0 guest, 1 read-only, 2 read-write, 3 admin
    (src/helpers/ClientACL.h:7-11, 41). Older firmware without the ACL byte
    only tells admin vs guest via data[6].
    """
    if not isinstance(info, dict):
        return "guest"
    acl = info.get("acl_permissions")
    if acl is not None:
        try:
            bits = int(acl) & 3
        except (TypeError, ValueError):
            bits = None
        if bits is not None:
            return _MC_ACL_ROLE_NAMES.get(bits, "guest")
    return "admin" if info.get("is_admin") else "guest"


def _mc_ping_login_label(info):
    """Honest login label for the Ping panel (and RPTR Manage).

    A blank login that returns admin permissions is an existing ACL identity
    (handleLoginReq checks acl.getClient(sender.pub_key) before the guest
    password), never the guest password granting admin. S556-U: when the
    result carries password_source (blank/saved/typed), name the role as
    before and say which password mode got it — never the password itself.
    """
    if not isinstance(info, dict) or not info.get("ok"):
        return ""
    source = str(info.get("source") or "").lower()
    psource = str(info.get("password_source") or "").lower()
    role = info.get("role") or _mc_login_role_name(info)
    if source == "typed" or psource == "typed":
        return f"typed login · {role} · password: typed"
    if source == "saved" or psource == "saved":
        base = f"saved login · {role}"
        return f"{base} · password: saved" if psource == "saved" else base
    if role == "admin":
        base = "blank login · known to this repeater as admin"
    elif role == "read-only":
        base = "blank login · read-only"
    elif role == "read-write":
        base = "blank login · read-write"
    else:
        base = "blank login · guest"
    return f"{base} · password: blank" if psource == "blank" else base


def _mc_ping_fmt_snr_signed(value):
    """Explicit-sign one-decimal SNR, half-up (8.25 -> +8.3, -10.25 -> -10.3)."""
    try:
        d = Decimal(str(float(value))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        return f"{d:+.1f}"
    except (TypeError, ValueError, ArithmeticError):
        return None


def _mc_ping_link_wait_s(suggested_timeout_ms, login_rtt_ms,
                         deadline_mono=None, reserve_s=0.0, floor_s=None):
    """Wait for one request: companion suggested timeout + RTT floor + budget cap.

    suggested_timeout_ms is MSG_SENT.payload["suggested_timeout"] (milliseconds
    from firmware calcDirectTimeoutMillisFor/calcFloodTimeoutMillisFor). Apply
    a 1.25x margin (the library itself divides by 800), never go below the
    measured login RTT * 1.5 (a multi-hop round trip cannot be faster than the
    login that just crossed the same route), and clamp to the remaining Ping
    budget so the whole operation stays under the 95 s run_mc limit.
    """
    floor = _MC_PING_LINK_TIMEOUT_FLOOR_S if floor_s is None else float(floor_s)
    wait = max(0.0, floor)
    try:
        ms = float(suggested_timeout_ms)
        if ms > 0:
            wait = max(wait, ms / 1000.0 * _MC_PING_LINK_SUGGESTED_MARGIN)
    except (TypeError, ValueError):
        pass
    try:
        rtt_ms = float(login_rtt_ms)
        if rtt_ms > 0:
            wait = max(wait, rtt_ms / 1000.0 * _MC_PING_LINK_RTT_MARGIN)
    except (TypeError, ValueError):
        pass
    if deadline_mono is not None:
        try:
            remaining = float(deadline_mono) - time.monotonic() - float(reserve_s or 0.0)
        except (TypeError, ValueError):
            remaining = None
        if remaining is not None:
            wait = min(wait, max(0.1, remaining))
    return max(0.1, wait)


def _mc_ping_remaining_s(deadline_mono):
    if deadline_mono is None:
        return None
    try:
        return max(0.1, float(deadline_mono) - time.monotonic())
    except (TypeError, ValueError):
        return None


class _McPingLateReplies:
    """Log replies that arrive after their section already gave up.

    Sections register their request tag with watch() once they time out. A
    single BINARY_RESPONSE subscription stays active for the whole Ping (all
    sections use the generic push for their reply data: reader.py dispatches
    BINARY_RESPONSE before the request-specific event), so a late status /
    telemetry / neighbours / anonymous reply is logged with its section and
    wait time instead of being silently dropped.
    """

    def __init__(self, mc, config_id, full_key):
        self.mc = mc
        self.config_id = config_id
        self.full_key = str(full_key or "")
        self.entries = {}
        self.backlog = []
        self._sub = None
        if mc is not None and hasattr(mc, "subscribe"):
            try:
                self._sub = mc.subscribe(EventType.BINARY_RESPONSE, self._on_event)
            except Exception:
                self._sub = None

    def _on_event(self, ev):
        try:
            payload = dict(getattr(ev, "payload", {}) or {})
        except Exception:
            payload = {}
        tag = _mc_event_tag(ev)
        now = time.monotonic()
        entry = self.entries.get(tag) if tag else None
        if entry is not None:
            self._log_late(entry, payload, now)
            return
        self.backlog.append((now, tag, payload))
        if len(self.backlog) > 200:
            self.backlog.pop(0)

    def watch(self, tag, section, wait_s, sent_mono=None):
        tag = _mc_normalize_ack_code(tag) if tag else ""
        if not tag:
            return None
        entry = {
            "tag": tag,
            "section": str(section or "reply"),
            "wait_s": float(wait_s or 0.0),
            "sent_mono": sent_mono,
            "logged": False,
        }
        self.entries[tag] = entry
        for at, btag, payload in list(self.backlog):
            if btag == tag:
                self._log_late(entry, payload, at)
                break
        return entry

    def _log_late(self, entry, payload, at=None):
        if entry.get("logged"):
            return
        entry["logged"] = True
        wait_s = float(entry.get("wait_s") or 0.0)
        data_hex = str((payload or {}).get("data") or "")
        nbytes = len(data_hex) // 2 if data_hex else 0
        elapsed = ""
        if entry.get("sent_mono") is not None and at is not None:
            try:
                elapsed = f", arrived {(float(at) - float(entry['sent_mono'])):.1f} s after send"
            except (TypeError, ValueError):
                elapsed = ""
        preview = f" data={data_hex[:48]}" if data_hex else ""
        log.warning(
            f"[MC:{self.config_id}] ping {self.full_key[:12]} LATE reply for "
            f"{entry['section']} after {wait_s:.1f} s wait "
            f"(tag={entry['tag']}, {nbytes} bytes{elapsed}{preview})"
        )

    def close(self):
        if self._sub is not None:
            try:
                self._sub.unsubscribe()
            except Exception:
                pass
            self._sub = None


def _mc_ping_watch_late(late_replies, res, section):
    if late_replies is None or not isinstance(res, dict):
        return
    if res.get("state") == "ok" or res.get("reachable") is True:
        return
    tag = res.get("tag")
    if not tag:
        return
    late_replies.watch(tag, section, res.get("wait_s") or 0.0,
                       res.get("sent_mono"))


def _mc_parse_basic_reply(response_data_hex):
    """Parse an anonymous BASIC/clock reply (BINARY_RESPONSE data hex).

    MyMesh.cpp:193-206 sends [sender_timestamp][clock 4B LE][features 1B].
    The companion strips the echoed timestamp before BINARY_RESPONSE
    (examples/companion_radio/MyMesh.cpp:750-760), so the data is
    [clock 4B LE][features 1B].
    """
    if not response_data_hex:
        return None
    try:
        raw = bytes.fromhex(str(response_data_hex))
    except (TypeError, ValueError):
        return None
    if len(raw) < 4:
        return None
    return {
        "clock": int.from_bytes(raw[:4], "little", signed=False),
        "features": raw[4] if len(raw) > 4 else 0,
    }


def _mc_battery_approx_pct(bat_mv):
    """Rough Li-ion percentage from millivolts: 4.20 V = 100 %, 3.30 V = 0 %.

    Linear between the two anchors and clamped to 0..100. This is an estimate
    only (no temperature/load compensation), so the UI labels it "approx.".
    """
    if bat_mv is None:
        return None
    try:
        mv = float(bat_mv)
    except (TypeError, ValueError):
        return None
    volts = mv / 1000.0
    pct = ((volts - _MC_PING_BATT_EMPTY_V)
           / (_MC_PING_BATT_FULL_V - _MC_PING_BATT_EMPTY_V)) * 100.0
    return int(round(max(0.0, min(100.0, pct))))


def _mc_ping_fmt_battery(mv):
    if mv is None:
        return None
    try:
        volts = float(mv) / 1000.0
    except (TypeError, ValueError):
        return None
    pct = _mc_battery_approx_pct(mv)
    return f"{volts:.2f} V (~{pct} %)"


def _mc_ping_fmt_uptime_short(seconds):
    try:
        total = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return None
    days = total // 86400
    hours = (total % 86400) // 3600
    minutes = (total % 3600) // 60
    if days:
        return f"{days} d"
    if hours:
        return f"{hours} h"
    if minutes:
        return f"{minutes} m"
    return f"{total} s"


def _mc_ping_clock_info(clock, now=None, source="owner", features=0):
    """Compare a repeater's reported clock with ours and flag >5 min drift."""
    try:
        clk = int(clock)
    except (TypeError, ValueError):
        clk = 0
    now = int(time.time()) if now is None else int(now)
    if clk <= 0:
        return {
            "state": "no_answer",
            "clock": None,
            "delta_s": None,
            "wrong": False,
            "clock_wrong": False,
            "source": source,
            "features": int(features or 0),
            "note": "no answer",
            "error": "No clock reported.",
        }
    delta = clk - now
    wrong = abs(delta) > _MC_PING_CLOCK_WRONG_S
    try:
        dt = datetime.datetime.fromtimestamp(clk, tz=datetime.timezone.utc)
        iso = dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        iso = None
    return {
        "state": "ok",
        "clock": clk,
        "time_utc": iso,
        "delta_s": delta,
        "wrong": bool(wrong),
        "clock_wrong": bool(wrong),
        "source": source,
        "features": int(features or 0),
        "note": "clock wrong" if wrong else None,
        "error": None,
    }


def _mc_ping_fmt_1dp(value):
    """One decimal, half-up like JS Number.toFixed(1) (8.25 -> 8.3)."""
    try:
        d = Decimal(str(float(value))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        return f"{d:.1f}"
    except (TypeError, ValueError, ArithmeticError):
        return None


def _mc_ping_summary_text(result):
    """Short one-line summary for the top of the Ping panel."""
    state = result.get("status_state")
    if state == "not_sent":
        # Nothing left the radio: never report "no answer" / "did not hear us".
        return (result.get("status_message") or result.get("note")
                or "Not sent: nothing was transmitted")
    if state in _MC_PING_LOGIN_NO_ANSWER_STATES:
        fallback = {
            "login_no_answer_reachable": _MC_PING_LOGIN_NO_ANSWER_REACHABLE,
            "login_no_answer_unreachable": _MC_PING_LOGIN_NO_ANSWER_UNREACHABLE,
            "saved_login_no_answer": _MC_PING_SAVED_LOGIN_NO_ANSWER,
        }[state]
        login = result.get("login") if isinstance(result.get("login"), dict) else {}
        if state == "saved_login_no_answer" and str(
            login.get("password_source") or login.get("source") or ""
        ).lower() == "typed":
            fallback = _MC_PING_TYPED_LOGIN_NO_ANSWER
        return result.get("status_message") or fallback
    parts = []
    trace = result.get("trace") or {}
    if trace:
        if trace.get("state") == "ok":
            relays = trace.get("relays") if isinstance(trace.get("relays"), list) else []
            relayed = bool(trace.get("relayed") or (relays and trace.get("direct_neighbour") is not False))
            if relayed:
                via = trace.get("via_text")
                if not via:
                    names = []
                    for r in relays:
                        if isinstance(r, dict):
                            names.append(r.get("name") or r.get("hash") or "?")
                    via = " → ".join(names)
                parts.append(f"Trace via {via}" if via else "Trace via relay")
            else:
                snr = trace.get("it_hears_us_snr")
                snr_text = _mc_ping_fmt_1dp(snr) if snr is not None else None
                if snr_text is not None:
                    parts.append(f"Hears us at {snr_text} dB")
                else:
                    parts.append("Trace ok")
        elif trace.get("state") == "skipped":
            parts.append("no known route")
        elif trace.get("state") == "not_sent":
            parts.append(trace.get("note") or trace.get("error") or "trace not sent")
        else:
            parts.append("trace no answer")
    st = result.get("status") if isinstance(result.get("status"), dict) else {}
    mv = st.get("bat")
    if mv is None:
        tel = result.get("telemetry") if isinstance(result.get("telemetry"), dict) else {}
        volt = tel.get("battery_v")
        if volt is not None:
            try:
                mv = float(volt) * 1000.0
            except (TypeError, ValueError):
                mv = None
    if mv is not None:
        bat = _mc_ping_fmt_battery(mv)
        if bat:
            parts.append(f"battery {bat}")
    if st.get("uptime") is not None:
        up = _mc_ping_fmt_uptime_short(st.get("uptime"))
        if up:
            parts.append(f"up {up}")
    if not parts:
        if result.get("air_packets") == 0:
            return (result.get("note") or result.get("status_message")
                    or "Not sent: nothing was transmitted")
        return "No answer" if result.get("reachable") is False else "Ping result"
    return " · ".join(parts)


async def _mc_anon_request(config_id, mc, full_key, contact, req_type,
                           timeout=_MC_PING_ANON_TIMEOUT_S, capture_rx=False,
                           login_rtt_ms=None, ping_deadline=None):
    """Send one anonymous request and wait for ITS BINARY_RESPONSE.

    Each call reserves one of OM's 4-per-180-s slots (matching the repeater's
    anon_limiter(4, 180), examples/simple_repeater/MyMesh.cpp). Every anonymous
    request is independent: a timeout returns an honest no-answer result and
    keeps the slot consumed (the packet was transmitted).

    Reply matching: send_anon_req returns MSG_SENT with expected_ack = the
    4-byte tag generated by companion sendAnonReq (BaseChatMesh.cpp:655-663).
    The repeater echoes that tag in reply_data[0:4]; companion onContactResponse
    matches tag == pending_req and emits BINARY_RESPONSE with the same tag and
    response_data = reply_data[4:] (companion MyMesh.cpp:737-745). reader.py
    puts the tag on both BINARY_RESPONSE payload["tag"] and attributes["tag"].
    We accept only an event matching that tag (or, when the event carries no
    tag, matching the sender pubkey prefix). Any other in-flight binary reply
    (status, remote read, another ping) is ignored.
    """
    if _mc_ping_time_up(ping_deadline):
        return {
            "ok": False, "sent": False, "rate_limited": False,
            "time_up": True, "error": _MC_PING_TIME_UP,
            "note": _MC_PING_TIME_UP, "data": None, "rtt_ms": None, "reply": {},
        }
    allowed, retry = _mc_anon_rate_check(config_id, full_key)
    label = getattr(req_type, "name", str(req_type)).lower()
    if not allowed:
        msg = f"Anonymous request limit reached (4 per 180 s). Try again in {retry} s."
        log.warning(
            f"[MC:{config_id}] ping anon {label} to {full_key[:12]} rate-limited "
            f"(4/180s), retry in {retry}s"
        )
        return {
            "ok": False, "sent": False, "rate_limited": True, "retry_after_s": retry,
            "error": msg, "data": None, "rtt_ms": None, "reply": {},
        }

    binary_events = []
    rx_events = []

    def _on_binary(ev):
        binary_events.append((time.monotonic(), ev))

    def _on_rx(ev):
        try:
            rx_events.append((time.monotonic(), dict(getattr(ev, "payload", {}) or {})))
        except Exception:
            pass

    def _matching_reply(expected_tag):
        for at, ev in binary_events:
            if _mc_binary_event_matches(ev, expected_tag, full_key[:12]):
                return at, ev
        return None

    sub_bin = None
    sub_rx = None
    sent_wall = int(time.time())
    sent_mono = time.monotonic()
    wait_s = float(timeout)
    expected_tag = ""
    suggested_ms = None
    try:
        try:
            sub_bin = mc.subscribe(EventType.BINARY_RESPONSE, _on_binary)
            if capture_rx:
                sub_rx = mc.subscribe(EventType.RX_LOG_DATA, _on_rx)
        except Exception as e:
            _mc_anon_rate_release(config_id, full_key)
            return {
                "ok": False, "sent": False, "rate_limited": False, "error": str(e),
                "data": None, "rtt_ms": None, "reply": {},
            }
        async with _mc_region_discover_serial_lock(config_id):
            try:
                # S556-V: hold the library's per-radio request lock only
                # until MSG_SENT supplies our tag; the reply is matched by
                # tag below, outside the lock.
                async with _mc_request_lock(mc):
                    sent = await mc.commands.send_anon_req(
                        contact, req_type, min_timeout=timeout
                    )
            except Exception as e:
                _mc_anon_rate_release(config_id, full_key)
                log.warning(
                    f"[MC:{config_id}] ping anon {label} to {full_key[:12]} failed to send: {e}"
                )
                return {
                    "ok": False, "sent": False, "rate_limited": False, "error": str(e),
                    "data": None, "rtt_ms": None, "reply": {},
                }
            if sent is None or getattr(sent, "type", None) == EventType.ERROR:
                _mc_anon_rate_release(config_id, full_key)
                log.warning(
                    f"[MC:{config_id}] ping anon {label} to {full_key[:12]} send failed: "
                    f"{getattr(sent, 'payload', None)}"
                )
                return {
                    "ok": False, "sent": False, "rate_limited": False,
                    "error": f"Anonymous {label} request was not sent.",
                    "data": None, "rtt_ms": None, "reply": {},
                }
            # Start the wait after the request was accepted (MSG_SENT). The
            # old code captured sent_mono before taking the serial lock and
            # before send_anon_req returned, so time spent waiting for the
            # lock/command ack silently ate into the reply window.
            sent_mono = time.monotonic()
            expected_tag = _mc_result_expected_ack(sent)
            sent_payload = getattr(sent, "payload", None)
            if isinstance(sent_payload, dict):
                suggested_ms = sent_payload.get("suggested_timeout")
            if (login_rtt_ms is not None or ping_deadline is not None
                    or suggested_ms is not None):
                floor_s = float(timeout) if timeout is not None else _MC_PING_LINK_TIMEOUT_FLOOR_S
                if timeout is not None and float(timeout) == _MC_PING_ANON_TIMEOUT_S:
                    floor_s = _MC_PING_LINK_TIMEOUT_FLOOR_S
                wait_s = _mc_ping_link_wait_s(
                    suggested_ms, login_rtt_ms,
                    deadline_mono=ping_deadline, floor_s=floor_s,
                )
            else:
                wait_s = float(timeout)
            deadline = sent_mono + wait_s
            match = _matching_reply(expected_tag)
            while time.monotonic() < deadline and match is None:
                await asyncio.sleep(0.05)
                match = _matching_reply(expected_tag)

        if match is None:
            log.warning(
                f"[MC:{config_id}] ping anon {label} to {full_key[:12]} timed out "
                f"after {wait_s:.1f}s (no matching reply tag={expected_tag or '?'})"
            )
            return {
                "ok": False, "sent": True, "rate_limited": False,
                "error": f"No answer to the anonymous {label} request.",
                "data": None, "rtt_ms": None, "reply": {},
                "wait_s": wait_s, "tag": expected_tag, "sent_mono": sent_mono,
                "suggested_timeout_ms": suggested_ms,
            }
        reply_at, ev = match
        rtt_ms = round(max(0.0, reply_at - sent_mono) * 1000.0, 1)
        payload = dict(getattr(ev, "payload", {}) or {})
        data_hex = payload.get("data") or ""
        fields = {}
        if capture_rx:
            own_key = _mc_self_own_key(config_id)
            rx = _mc_pick_owner_reply_rx(
                rx_events, sent_wall, own_key=own_key,
                peer_key=full_key, sent_mono=sent_mono,
            )
            if rx is None:
                # The RX log frame normally arrives around the reply; give it a
                # short grace window, but only a provable own-reply row counts.
                grace = time.monotonic() + 0.5
                while time.monotonic() < grace and rx is None:
                    await asyncio.sleep(0.05)
                    rx = _mc_pick_owner_reply_rx(
                        rx_events, sent_wall, own_key=own_key,
                        peer_key=full_key, sent_mono=sent_mono,
                    )
            fields = _mc_owner_rx_fields(rx)
        return {
            "ok": True, "sent": True, "rate_limited": False, "error": None,
            "data": data_hex, "rtt_ms": rtt_ms, "reply": fields,
            "wait_s": wait_s, "tag": expected_tag, "sent_mono": sent_mono,
            "suggested_timeout_ms": suggested_ms,
        }
    finally:
        for sub in (sub_bin, sub_rx):
            try:
                if sub is not None:
                    sub.unsubscribe()
            except Exception:
                pass


async def _mc_anon_owner_query(config_id, mc, full_key, contact, timeout=8,
                               login_rtt_ms=None, ping_deadline=None):
    """Send ANON_REQ OWNER and wait for the reply + its RX log row."""
    res = await _mc_anon_request(
        config_id, mc, full_key, contact, AnonReqType.OWNER,
        timeout=timeout, capture_rx=True,
        login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
    )
    if not res.get("ok"):
        return {
            "reachable": False,
            "rate_limited": bool(res.get("rate_limited")),
            "retry_after_s": res.get("retry_after_s"),
            "error": res.get("error"),
            "time_up": bool(res.get("time_up")),
            "owner": None,
            "reply": res.get("reply") or {},
            "rtt_ms": None,
            "sent": bool(res.get("sent")),
            "wait_s": res.get("wait_s"),
            "tag": res.get("tag"),
            "sent_mono": res.get("sent_mono"),
        }
    owner = _mc_parse_owner_reply(res.get("data") or "")
    fields = res.get("reply") or {}
    log.info(
        f"[MC:{config_id}] ping anon owner reply from {full_key[:12]}: "
        f"name={owner.get('name') if owner else '?'!r} rtt={res.get('rtt_ms')}ms "
        f"path={fields.get('reply_path')!r} rssi={fields.get('reply_rssi')} "
        f"snr={fields.get('reply_snr')}"
    )
    return {
        "reachable": True, "rate_limited": False, "owner": owner,
        "rtt_ms": res.get("rtt_ms"), "reply": fields, "error": None,
        "sent": True, "wait_s": res.get("wait_s"), "tag": res.get("tag"),
        "sent_mono": res.get("sent_mono"),
    }


async def _mc_anon_regions_query(config_id, mc, full_key, contact,
                                 timeout=_MC_PING_ANON_TIMEOUT_S,
                                 login_rtt_ms=None, ping_deadline=None):
    """Send ANON_REQ REGIONS; regions are independent of owner/clock."""
    res = await _mc_anon_request(
        config_id, mc, full_key, contact, AnonReqType.REGIONS, timeout=timeout,
        login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
    )
    if not res.get("ok"):
        if res.get("time_up"):
            state = "skipped"
        else:
            state = "limited" if res.get("rate_limited") else "no_answer"
        return {
            "ok": False, "state": state, "sent": bool(res.get("sent")),
            "rate_limited": bool(res.get("rate_limited")),
            "retry_after_s": res.get("retry_after_s"),
            "names": [], "error": res.get("error"),
            "note": res.get("error") or "no answer",
            "wait_s": res.get("wait_s"), "tag": res.get("tag"),
            "sent_mono": res.get("sent_mono"),
        }
    names = _mc_parse_regions_reply(res.get("data") or "")
    return {
        "ok": True, "state": "ok", "sent": True, "rate_limited": False,
        "names": names, "error": None, "note": None, "rtt_ms": res.get("rtt_ms"),
        "wait_s": res.get("wait_s"), "tag": res.get("tag"),
        "sent_mono": res.get("sent_mono"),
    }


async def _mc_anon_clock_query(config_id, mc, full_key, contact,
                               timeout=_MC_PING_ANON_TIMEOUT_S,
                               login_rtt_ms=None, ping_deadline=None):
    """Send ANON_REQ BASIC (clock) when the OWNER reply carried no clock."""
    res = await _mc_anon_request(
        config_id, mc, full_key, contact, AnonReqType.BASIC, timeout=timeout,
        login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
    )
    if not res.get("ok"):
        if res.get("time_up"):
            state = "skipped"
        else:
            state = "limited" if res.get("rate_limited") else "no_answer"
        return {
            "ok": False, "state": state, "sent": bool(res.get("sent")),
            "rate_limited": bool(res.get("rate_limited")),
            "retry_after_s": res.get("retry_after_s"),
            "clock": None, "features": 0, "error": res.get("error"),
            "note": res.get("error") or "no answer",
            "wait_s": res.get("wait_s"), "tag": res.get("tag"),
            "sent_mono": res.get("sent_mono"),
        }
    parsed = _mc_parse_basic_reply(res.get("data") or "")
    if not parsed or not parsed.get("clock"):
        return {
            "ok": False, "state": "no_answer", "sent": True, "rate_limited": False,
            "clock": None, "features": 0,
            "error": "No answer (clock not reported).", "note": "no answer",
        }
    return {
        "ok": True, "state": "ok", "sent": True, "rate_limited": False,
        "clock": parsed.get("clock"), "features": parsed.get("features", 0),
        "error": None, "note": None, "rtt_ms": res.get("rtt_ms"),
    }


async def _mc_collect_responders(config_id, mc, sweep_s=8, retry=True):
    """0-hop DISCOVER sweep: fire a DISCOVER_REQ and collect answering
    repeaters/rooms (full pubkey) in arrival order for sweep_s seconds.
    Retries once if nothing answers (a repeater may have been busy). Returns
    ([{full_key, name}], no_zero_hop: bool)."""
    responders = []
    seen = set()

    def _on_discover(event):
        p = event.payload or {}
        pubkey = (p.get("pubkey") or "").strip()
        if pubkey and pubkey not in seen:
            seen.add(pubkey)
            with mc_connections_lock:
                contacts = mc_connections.get(config_id, {}).get("contacts", {})
            contact = contacts.get(pubkey, {})
            name = (contact.get("adv_name") or contact.get("name") or pubkey[:8])
            responders.append({"full_key": pubkey, "name": name})

    sub = mc.subscribe(EventType.DISCOVER_RESPONSE, _on_discover)
    try:
        for attempt in (1, 2) if retry else (1,):
            responders.clear()
            seen.clear()
            try:
                result = await mc.commands.send_node_discover_req(
                    filter=0x04, prefix_only=False, tag=random.randint(1, 0xFFFFFFFF)
                )
                if result is not None and result.type == EventType.ERROR:
                    return [], False
            except Exception as e:
                log.info(f"[MC:{config_id}] discover sweep failed: {e}")
                return [], False
            await asyncio.sleep(sweep_s)
            if responders:
                return responders, False
    finally:
        sub.unsubscribe()
    return [], True  # no responders after both attempts


# ── Scan / Probe results (S453, Filip) ───────────────────────────────────────
# A Scan or Probe window is 60 s. While it is open we note every repeater that
# answers our DISCOVER_REQ (0x8e) — the active "heard you HERE" proof — and, at
# the end, everything else the window heard, so the Manage-free pop-up can list
# who responded. Kept module-level because the reply arrives on the serial
# reader's thread and the answer is sent from the request thread.
_scan_active_radios: set = set()
_scan_discover_seen: dict = {}


def mc_scan_begin(config_id):
    """Open a Scan/Probe window for this radio (clears the previous results)."""
    _scan_active_radios.add(config_id)
    _scan_discover_seen[config_id] = {}


def mc_scan_end(config_id):
    """Close the window: replies after this are no longer scan results."""
    _scan_active_radios.discard(config_id)


def mc_scan_note_discover(config_id, payload):
    """Record one DISCOVER_REQ reply for the running window (no-op outside one)."""
    if config_id not in _scan_active_radios:
        return
    pubkey = ((payload or {}).get("pubkey") or "").strip()
    if not pubkey:
        return
    # Read the contact only if the lock is free: this runs on the serial reader's
    # thread, and blocking there can stall the reader (the lesson recorded in
    # _touch_contact_seen). A miss is harmless — mc_scan_results() resolves names
    # again when it builds the list.
    contact = {}
    if mc_connections_lock.acquire(blocking=False):
        try:
            state = mc_connections.get(config_id) or {}
            contact = dict((state.get("contacts") or {}).get(pubkey) or {})
        finally:
            mc_connections_lock.release()
    _scan_discover_seen.setdefault(config_id, {})[pubkey] = {
        "full_key": pubkey,
        "name": contact.get("adv_name") or contact.get("name") or pubkey[:8],
        "rssi": (payload or {}).get("RSSI"),
        "snr": (payload or {}).get("SNR"),
        "snr_in": (payload or {}).get("SNR_in"),
        "node_type": (payload or {}).get("node_type"),
        "contact_type": contact.get("type"),
        "out_path_len": contact.get("out_path_len"),
        "ts": int(time.time()),
    }


def _mc_scan_kind(node_type, contact_type):
    """RPTR / ROOM / node, from the node type or the stored contact type
    (MeshCore AdvType: 0=none, 1=chat/companion, 2=repeater, 3=room, 4=sensor).
    S469: 1 was read as 'room', so a companion's zero-hop advert listed as ROOM."""
    for value in (node_type, contact_type):
        try:
            value = int(value)
        except (TypeError, ValueError):
            continue
        if value == AdvType.REPEATER.value:
            return "repeater"
        if value == AdvType.ROOM.value:
            return "room"
    return "node"


def mc_scan_results(config_id, started_at, advert=True, discover=False):
    """Everything one Scan/Probe window got an active reply from or heard.

    Returns (results, summary). Active DISCOVER responders come first (they are
    the point of the scan), then nodes merely heard in the same window — an
    advert scan also learns about plain nodes. Each result is ready to render.
    """
    started_at = int(started_at or 0)
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}) or {})
    seen = dict(_scan_discover_seen.get(config_id, {}) or {})

    responders = []
    for key, info in seen.items():
        contact = contacts.get(key) or {}
        responders.append({
            "full_key": key,
            "name": info.get("name") or contact.get("adv_name") or key[:8],
            "kind": _mc_scan_kind(info.get("node_type"), info.get("contact_type", contact.get("type"))),
            "answered": True,
            "rssi": info.get("rssi"),
            "snr": info.get("snr"),
            "snr_in": info.get("snr_in"),
            "hops": info.get("out_path_len", contact.get("out_path_len")),
            "last_heard_ts": info.get("ts") or started_at,
        })
    responders.sort(key=lambda r: (-(r["rssi"] if isinstance(r["rssi"], (int, float)) else -999)))

    heard = []
    for key, contact in contacts.items():
        if key in seen:
            continue
        heard_ts = contact.get("last_heard_ts") or contact.get("last_seen_ts") or 0
        if heard_ts < started_at:
            continue
        heard.append({
            "full_key": key,
            "name": contact.get("adv_name") or contact.get("name") or key[:8],
            "kind": _mc_scan_kind(contact.get("type"), contact.get("type")),
            "answered": False,
            "rssi": contact.get("rssi"),
            "snr": contact.get("snr"),
            "snr_in": None,
            "hops": contact.get("out_path_len"),
            "last_heard_ts": int(heard_ts),
        })
    heard.sort(key=lambda r: -int(r.get("last_heard_ts") or 0))

    results = responders + heard
    summary = {
        "total": len(results),
        "answered": len(responders),
        "repeaters": sum(1 for r in results if r["kind"] == "repeater"),
        "rooms": sum(1 for r in results if r["kind"] == "room"),
        "advert": bool(advert),
        "discover": bool(discover),
        "window": int(time.time()) - started_at,
    }
    return results, summary


async def _mc_discover_regions_async(config_id, sweep_s=8, per_query_timeout=15, max_responders=8):
    """Phone-app-style region discovery: 0-hop sweep of nearby repeaters/rooms,
    then query each for its region list. Returns:
      {regions: [unique names, '*' excluded from 'regions' but reported per
                 repeater], perRepeater: [{full_key,name,regions}],
       noZeroHopRepeaters: bool, warning: str|None}
    """
    mc, _ = _get_mc(config_id)
    async with _mc_region_discover_lock(config_id):
        responders, no_zero_hop = await _mc_collect_responders(config_id, mc, sweep_s=sweep_s)
        if no_zero_hop or not responders:
            return {"regions": [], "perRepeater": [], "noZeroHopRepeaters": no_zero_hop,
                    "warning": None}

        per_repeater = []
        region_set = {}
        for responder in responders[:max_responders]:
            names = await _mc_query_responder_regions(config_id, mc, responder["full_key"],
                                                      timeout=per_query_timeout)
            # '*' is the unscoped wildcard region — report it per repeater but
            # don't offer it as a selectable scope name.
            clean = [n for n in names if n != "*"]
            per_repeater.append({"full_key": responder["full_key"],
                                 "name": responder["name"], "regions": clean})
            for n in clean:
                region_set.setdefault(n, True)

        return {"regions": list(region_set.keys()), "perRepeater": per_repeater,
                "noZeroHopRepeaters": False, "warning": None}


def discover_mc_regions(config_id, sweep_s=8, per_query_timeout=15, timeout=90):
    """Sync entry: run region discovery (transmits a sweep + per-responder
    queries) and return the result dict."""
    _ensure_mc_tx_allowed("MC region discovery")
    return run_mc(
        _mc_discover_regions_async(config_id, sweep_s=sweep_s,
                                   per_query_timeout=per_query_timeout),
        timeout=timeout,
    )


def _remote_admin_lock(config_id, full_key):
    key = (str(config_id), str(full_key).lower()[:12])
    lock = _remote_admin_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _remote_admin_locks[key] = lock
    return lock


def _rc_store_summary(config_id, summary):
    lst = _rc_collect_summaries.setdefault(config_id, [])
    if summary.get("count_only") and lst:
        prev = lst[0]
        if (
            prev.get("count_only")
            and prev.get("collector_id") == summary.get("collector_id")
            and prev.get("obs_count") == summary.get("obs_count")
            and abs(int(summary.get("ts", 0)) - int(prev.get("ts", 0))) <= 3
        ):
            return
    lst.insert(0, summary)
    if len(lst) > 50:
        lst[:] = lst[:50]


def get_rc_collect_events(config_id, since=0.0):
    """Return collect summaries newer than `since` (unix timestamp)."""
    return [s for s in _rc_collect_summaries.get(config_id, []) if s["ts"] > since]


def _get_collector_latlon(config_id, sender_prefix):
    """Return (lat, lon) from the collector's advertised position, or (None, None)."""
    with mc_connections_lock:
        contacts = mc_connections.get(config_id, {}).get("contacts", {})
    prefix = sender_prefix.lower()
    for key, contact in contacts.items():
        if str(key).lower().startswith(prefix):
            return contact.get("adv_lat"), contact.get("adv_lon")
    return None, None


def _rc_observed_ts(ts_s):
    """Use collector timestamps only when they look like Unix time."""
    try:
        ts = int(float(ts_s))
    except (TypeError, ValueError):
        return None
    if 1_600_000_000 <= ts <= int(time.time()) + 86400:
        return ts
    return None


def _rc_compact_marker(text):
    return text.replace("_", "").replace("-", "").upper()


def _rc_is_collect_start(text):
    compact = _rc_compact_marker(text)
    return compact.startswith("OMCOLL") and "START|" in compact


def _rc_is_collect_end(text):
    compact = _rc_compact_marker(text)
    return compact.startswith("OMCOLL") and (compact.endswith("EN") or compact.endswith("END"))


def _rc_parse_count_result(text):
    if text.startswith(("OMCOUNT_RESULT|", "OMCOUNT_RESLT|", "OMUNT_RESULT|")):
        parts = text.split("|")
        collector_id = parts[1] if len(parts) > 1 else "?"
        count_str = parts[2] if len(parts) > 2 else "?"
        return collector_id, count_str

    if text.startswith("OMCOUNT"):
        parts = text.split("|")
        if len(parts) >= 3:
            return parts[-2], parts[-1]
        if len(parts) == 2:
            head, count_str = parts
            for marker in ("RESULT", "RESLT", "ESULT", "RSLT"):
                idx = head.rfind(marker)
                if idx >= 0:
                    collector_id = head[idx + len(marker):].strip("_-|")
                    if collector_id:
                        return collector_id, count_str

    # Observed over the live T114/RP2040 relay when one delimiter is lost:
    # OMC OUNT_RESULT + RC1|1 -> OMCOUNT_RESULTRC1|1
    for marker in ("OMCOUNT_RESULT", "OMCOUNT_RESLT", "OMUNT_RESULT"):
        if text.startswith(marker):
            rest = text[len(marker):]
            if rest.startswith("|"):
                rest = rest[1:]
            parts = rest.split("|")
            if len(parts) >= 2 and parts[0]:
                return parts[0], parts[1]
    return None


def _handle_rc_collector_line(config_id, sender_prefix, text):
    """Parse one RC collector relay line and write to passive_obs."""
    state_key = (config_id, sender_prefix)
    text = text.strip()

    if _rc_is_collect_start(text):
        parts = text.split("|")
        collector_id = parts[1] if len(parts) > 1 else sender_prefix
        count = parts[2] if len(parts) > 2 else "?"
        existing = _rc_collector_state.get(state_key)
        if existing and existing.get("collector_id") == collector_id and existing.get("obs_count", 0) > 0:
            log.debug(f"[RC] Ignoring delayed duplicate collection start from {sender_prefix} ({collector_id})")
            return
        _rc_collector_state[state_key] = {
            "collector_id": collector_id, "seen": set(),
            "obs_count": 0, "new_nodes": [], "best_rssi": None,
            "best_rssi_node": None, "best_rssi_snr": None,
        }
        log.info(f"[RC] Collection started from {sender_prefix} ({collector_id}), {count} obs incoming")
        return

    count_result = _rc_parse_count_result(text)
    if count_result:
        collector_id, count_str = count_result
        try:
            count = int(count_str)
        except (ValueError, TypeError):
            count = count_str
        summary = {
            "ts":           int(time.time()),
            "collector_id": collector_id,
            "obs_count":    count,
            "new_nodes":    [],
            "best_rssi":    None,
            "best_rssi_node": None,
            "best_rssi_snr":  None,
            "count_only":   True,
        }
        _rc_store_summary(config_id, summary)
        log.info(f"[RC] Buffer count from {sender_prefix} ({collector_id}): {count} obs")
        return

    if _rc_is_collect_end(text) or text in ("OCOLLECT_END", "OMOLLECT_END", "MCOLLECT_ED"):
        state = _rc_collector_state.pop(state_key, None)
        if state is None:
            return  # cleanup after OMCOUNT — no active collect session
        collector_id = state.get("collector_id", "?")
        summary = {
            "ts":             int(time.time()),
            "collector_id":   collector_id,
            "obs_count":      state.get("obs_count", 0),
            "new_nodes":      state.get("new_nodes", []),
            "best_rssi":      state.get("best_rssi"),
            "best_rssi_node": state.get("best_rssi_node"),
            "best_rssi_snr":  state.get("best_rssi_snr"),
        }
        _rc_store_summary(config_id, summary)
        log.info(f"[RC] Collection complete from {sender_prefix} ({collector_id}): "
                 f"{summary['obs_count']} obs, {len(summary['new_nodes'])} new nodes, "
                 f"best RSSI {summary['best_rssi']} ({summary['best_rssi_node']})")
        return

    if text.startswith("OBS|"):
        state = _rc_collector_state.get(state_key, {})
        seen = state.get("seen")
        if seen is not None:
            if text in seen:
                log.debug(f"[RC] Duplicate OBS from {sender_prefix}, skipping: {text[:40]}")
                return
            seen.add(text)

        parts = text.split("|")
        if len(parts) < 6:
            log.warning(f"[RC] Malformed OBS line from {sender_prefix}: {text}")
            return
        _, obs_type, node_id, rssi_s, snr_s, ts_s = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5]
        # Extended ADV fields: |name|lat|lon (firmware >= rc-gps build)
        adv_name = parts[6].strip() if len(parts) > 6 else ""
        adv_lat  = None
        adv_lon  = None
        if len(parts) > 8:
            try:
                adv_lat = float(parts[7])
                adv_lon = float(parts[8])
                if adv_lat == 0.0 and adv_lon == 0.0:
                    adv_lat = adv_lon = None
            except ValueError:
                pass
        try:
            rssi = float(rssi_s)
            snr  = float(snr_s)
        except ValueError:
            log.warning(f"[RC] Bad RSSI/SNR in OBS line from {sender_prefix}: {text}")
            return

        obs_type_norm = obs_type.strip().upper()
        identity_types = {"ADV": "rc_adv", "ANON": "rc_anon", "PEER": "rc_peer"}
        om_obs_type = identity_types.get(obs_type_norm)
        if not om_obs_type:
            log.debug(f"[RC] Ignoring non-identity OBS type from {sender_prefix}: {obs_type_norm}")
            return
        if len(node_id.strip()) < 8:
            log.warning(f"[RC] Ignoring OBS with invalid node identity from {sender_prefix}: {text}")
            return

        collector_id = state.get("collector_id", sender_prefix)
        collector_lat, collector_lon = _get_collector_latlon(config_id, sender_prefix)

        save_passive_obs(
            config_id, node_id.strip().lower(), om_obs_type,
            rssi=rssi, snr=snr,
            collector_id=collector_id,
            collector_lat=collector_lat,
            collector_lon=collector_lon,
            observed_ts=_rc_observed_ts(ts_s),
        )
        log.debug(f"[RC] Saved {om_obs_type} obs: {node_id[:12]} rssi={rssi} snr={snr} collector={collector_id}")

        # Track stats in session state
        nid = node_id.strip().lower()
        if state:
            state["obs_count"] = state.get("obs_count", 0) + 1
            if state.get("best_rssi") is None or rssi > state["best_rssi"]:
                state["best_rssi"] = rssi
                state["best_rssi_node"] = nid[:12]
                state["best_rssi_snr"] = snr

        # New node check + contact enrichment (use lock for thread safety)
        with mc_connections_lock:
            mc_conn = mc_connections.get(config_id, {})
            contacts = mc_conn.get("contacts", {})
            matched_key = next((k for k in contacts if k.startswith(nid[:12]) or nid.startswith(k[:12])), None)
            if matched_key:
                contacts[matched_key]["last_rc_heard_ts"]  = int(time.time())
                contacts[matched_key]["last_rc_rssi"]      = rssi
                contacts[matched_key]["last_rc_snr"]       = snr
                contacts[matched_key]["last_rc_collector"] = collector_id
                if adv_lat is not None and not contacts[matched_key].get("adv_lat"):
                    contacts[matched_key]["adv_lat"] = adv_lat
                    contacts[matched_key]["adv_lon"] = adv_lon
            else:
                # Unknown node — create a synthetic RC contact so it appears in OM
                display_name = adv_name or nid[:12]
                new_contact = {
                    "adv_name":          display_name,
                    "adv_lat":           adv_lat,
                    "adv_lon":           adv_lon,
                    "out_path_len":      -1,
                    "out_path":          "",
                    "out_path_hash_mode": None,
                    "out_path_hash_size": None,
                    "type":              0,
                    "rc_sourced":        True,
                    "last_rc_heard_ts":  int(time.time()),
                    "last_rc_rssi":      rssi,
                    "last_rc_snr":       snr,
                    "last_rc_collector": collector_id,
                }
                contacts[nid] = new_contact
                _mc_archive_merge_contacts(config_id, {nid: new_contact})
                if state and nid[:12] not in state.get("new_nodes", []):
                    state.setdefault("new_nodes", []).append(nid[:12])
                mc_conn_name = mc_conn.get("name", config_id)
                push_to_sse({
                    "type":        "mc_node",
                    "radio_id":    config_id,
                    "radio_name":  mc_conn_name,
                    "id":          nid[:12],
                    "full_key":    nid,
                    "long_name":   display_name,
                    "short_name":  display_name[:4].upper(),
                    "latitude":    adv_lat,
                    "longitude":   adv_lon,
                    "last_heard_ts":      int(time.time()),
                    "out_path_len":       -1,
                    "out_path":           "",
                    "out_path_hash_mode": None,
                    "out_path_hash_size": None,
                    "path_manual":        False,
                    "always_flood":       False,
                    "contact_type":       0,
                    "network":            "mc",
                    "rc_sourced":         True,
                })
                log.info(f"[RC] New contact from RC: {display_name} ({nid[:12]}) lat={adv_lat} lon={adv_lon}")


_msgstore_state = {}  # (config_id, sender_prefix) -> {"msgs": [...]}


def _handle_msgstore_line(config_id, sender_prefix, text):
    """Parse one RPTR message store burst line and accumulate / push to SSE."""
    state_key = (config_id, sender_prefix)
    text = text.strip()

    if text.startswith("MSGSTORE_START|"):
        parts = text.split("|")
        count = parts[1] if len(parts) > 1 else "?"
        _msgstore_state[state_key] = {"msgs": []}
        log.info(f"[MSGSTORE] Start from {sender_prefix}: {count} messages incoming")
        push_to_sse({
            "type":       "msgstore_start",
            "radio_id":   config_id,
            "sender":     sender_prefix,
            "count":      count,
        })
        return

    if text == "MSGSTORE_EMPTY":
        log.info(f"[MSGSTORE] Empty store from {sender_prefix}")
        push_to_sse({
            "type":     "msgstore_end",
            "radio_id": config_id,
            "sender":   sender_prefix,
            "msgs":     [],
        })
        _msgstore_state.pop(state_key, None)
        return

    if text == "MSGSTORE_END":
        state = _msgstore_state.pop(state_key, {})
        msgs = state.get("msgs", [])
        log.info(f"[MSGSTORE] End from {sender_prefix}: {len(msgs)} messages received")
        push_to_sse({
            "type":     "msgstore_end",
            "radio_id": config_id,
            "sender":   sender_prefix,
            "msgs":     msgs,
        })
        return

    if text.startswith("MSG|"):
        # MSG|<timestamp>|<channel_name>|<snr_f>|<rssi>|<sender_hex>|<text>
        parts = text.split("|", 6)
        if len(parts) < 7:
            log.warning(f"[MSGSTORE] Malformed MSG line from {sender_prefix}: {text[:80]}")
            return
        _, ts_s, ch_name, snr_s, rssi_s, sender_hex, msg_text = parts
        try:
            ts   = int(ts_s)
            snr  = float(snr_s)
            rssi = int(rssi_s)
        except ValueError:
            log.warning(f"[MSGSTORE] Bad numeric fields from {sender_prefix}: {text[:80]}")
            return

        entry = {
            "ts":          ts,
            "channel":     ch_name,
            "snr":         snr,
            "rssi":        rssi,
            "sender_hex":  sender_hex,
            "text":        msg_text,
        }
        state = _msgstore_state.get(state_key)
        if state is not None:
            state["msgs"].append(entry)
        log.debug(f"[MSGSTORE] MSG from {sender_prefix}: ch={ch_name} ts={ts} snr={snr} rssi={rssi} text={msg_text[:40]}")
        # Push individual message as SSE so UI can stream results
        push_to_sse({
            "type":     "msgstore_msg",
            "radio_id": config_id,
            "sender":   sender_prefix,
            **entry,
        })


def _mc_message_id(msg):
    parts = [
        msg.get("radio_id", ""),
        msg.get("subtype", ""),
        msg.get("channel", 0),
        msg.get("from_id", ""),
        msg.get("to_id", ""),
        msg.get("text", ""),
        msg.get("ts", 0),
        msg.get("path", ""),
        msg.get("path_len", ""),
    ]
    digest = hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:20]
    return f"mc-{digest}"


def _mc_bg_task(coro, label=""):
    """Schedule a background asyncio task and log any unhandled exception."""
    task = asyncio.ensure_future(coro)
    def _cb(t):
        if not t.cancelled():
            try:
                exc = t.exception()
                if exc:
                    log.warning(f"[MC] Background task '{label}' raised: {exc}")
            except Exception:
                pass
    task.add_done_callback(_cb)
    return task


async def _mc_reboot_for_startup_rx_recovery(config_id, name, mc):
    """Reboot one MC radio when startup stats show TX works but RX never starts."""
    now = time.time()
    last = _mc_startup_rx_recovery.get(config_id, 0)
    if now - last < 300:
        log.warning(f"[MC:{name}] Startup RX watchdog already ran recently; not rebooting again")
        return
    _mc_startup_rx_recovery[config_id] = now

    log.warning(f"[MC:{name}] Startup RX watchdog: rebooting MC radio and forcing reconnect")
    try:
        await mc.commands.reboot()
    except Exception as e:
        log.warning(f"[MC:{name}] Startup RX watchdog firmware reboot failed: {e}")
    try:
        await mc.disconnect()
    except Exception as e:
        log.warning(f"[MC:{name}] watchdog disconnect failed: {e}")
        _mc_stop_dispatcher(mc)

    now = time.time()
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if state and state.get("mc") is mc:
            state["status"] = "disconnected"
            state["status_ts"] = now
            state["mc"] = None
    push_to_sse({
        "type": "mc_status",
        "radio_id": config_id,
        "status": "disconnected",
        "status_ts": now,
        "name": name,
    })


def _mc_stop_dispatcher(mc):
    """Cancel a MeshCore dispatcher task that nobody is going to await.

    meshcore's EventDispatcher.stop() cancels `_task` only AFTER `queue.join()`
    returns. When the join does not finish (a slow in-flight RX callback is
    enough), the disconnect coroutine is cancelled by its caller's timeout
    before it ever reaches `_task.cancel()`, and the asyncio loop keeps a live
    `EventDispatcher._process_events` task for an object nothing references any
    more. CPython reports it at collection time as
    "Task was destroyed but it is pending!" — the line seen on gandalf on
    2026-11-09, 11-11 and 11-12. MeshCore.stop() does the cancel synchronously
    and is a no-op once the dispatcher stopped cleanly, so it is the cheap
    safety net after any failed or timed-out disconnect.
    """
    if mc is None:
        return
    try:
        mc.stop()
    except Exception as e:
        log.warning(f"[MC] dispatcher stop after disconnect failed: {e}")


def _mc_disconnect_safely(mc_obj, timeout=5, label=""):
    """Bounded MC disconnect that always leaves no dispatcher task behind."""
    if mc_obj is None:
        return
    who = f"[MC:{label}]" if label else "[MC]"
    try:
        run_mc(mc_obj.disconnect(), timeout=timeout)
    except Exception as e:
        log.warning(f"{who} disconnect failed ({e}); cancelling the dispatcher task")
    finally:
        _mc_stop_dispatcher(mc_obj)


async def _force_close_meshcore(mc):
    """Close a MeshCore transport even if connect failed before normal state was set."""
    if mc is None:
        return
    connection = getattr(getattr(mc, "connection_manager", None), "connection", None)
    transport = getattr(connection, "transport", None)
    try:
        await mc.disconnect()
    except Exception:
        # Nothing else will await this dispatcher: cancel its task now or CPython
        # reports it later as "Task was destroyed but it is pending!".
        _mc_stop_dispatcher(mc)
    try:
        if connection is not None:
            await connection.disconnect()
    except Exception:
        pass
    if transport is not None:
        try:
            transport.close()
        except Exception:
            pass
        serial_obj = getattr(transport, "serial", None)
        if serial_obj is not None:
            try:
                serial_obj.close()
            except Exception:
                pass
        try:
            connection.transport = None
        except Exception:
            pass
    for task in list(getattr(connection, "_background_tasks", set()) or set()):
        try:
            task.cancel()
        except Exception:
            pass


async def _create_meshcore(connection, *, default_timeout=75.0):
    """Create MeshCore and always release the transport when appstart/connect fails.

    meshcore_py returns/raises from connect paths after the serial/TCP/BLE transport
    may already be open. Without this guard, every reconnect attempt can leak an fd.
    """
    mc = MeshCore(
        connection,
        default_timeout=default_timeout,
        auto_reconnect=False,
        max_reconnect_attempts=3,
    )
    # Silent Running is enforced at the radio boundary, from the very first byte
    # (the handshake commands are on the local allowlist, so connect still works
    # while silenced). Every connect path builds its MeshCore here.
    install_silent_tx_guard(mc)
    try:
        res = await mc.connect()
        if res is None:
            await _force_close_meshcore(mc)
            return None
        return mc
    except BaseException:
        cleanup = asyncio.create_task(_force_close_meshcore(mc))
        try:
            # Bounded: a cleanup that hangs must not hang the connect attempt or
            # leave the caller waiting forever on a dying transport.
            await asyncio.wait_for(asyncio.shield(cleanup), timeout=5.0)
        except BaseException:
            _mc_stop_dispatcher(mc)
        raise


class OMSerialConnection(SerialConnection):
    """Serial connection that does not fail the whole connect on RTS ioctl errors."""

    def __init__(self, *args, **kwargs):
        # Remember the port path: line handling is board-dependent (see
        # _mc_port_is_usb_cdc) and connection_made needs the port to decide.
        self._om_port = args[0] if args else kwargs.get("port", "")
        super().__init__(*args, **kwargs)

    class MCSerialClientProtocol(SerialConnection.MCSerialClientProtocol):
        def connection_made(self, transport):
            self.cx.transport = transport
            meshcore_log = logging.getLogger("meshcore")
            meshcore_log.debug("port opened")
            serial_obj = getattr(transport, "serial", None)
            if serial_obj is not None:
                # Line handling is board-dependent — see _mc_port_is_usb_cdc:
                #   * UART bridge (CP2102): release RTS (boot-select) BEFORE DTR
                #     (reset) so any reset lands in RUN mode. The reverse order
                #     boots the ROM bootloader, and leaving DTR asserted holds the
                #     chip in reset — both are silent. (4-way matrix, 2026-09-10.)
                #   * Native USB-CDC: no auto-reset wiring, but the firmware gates
                #     its TX on DTR, so DTR must be ASSERTED or the radio answers
                #     nothing at all.
                cdc = _mc_port_is_usb_cdc(getattr(self.cx, "_om_port", ""))
                want_rts = False
                want_dtr = True if cdc else False
                try:
                    serial_obj.rts = want_rts
                except Exception as e:
                    log.warning(f"[MC] Serial RTS release failed during connect; continuing: {e!r}")
                try:
                    serial_obj.dtr = want_dtr
                except Exception as e:
                    log.warning(f"[MC] Serial DTR set ({want_dtr}) failed during connect; continuing: {e!r}")
                # Clear HUPCL so a future close of this port (process exit/restart)
                # doesn't drop DTR and reset the radio's MCU, wiping in-RAM state
                # (channel keys) even though we never asked for a reset. The radio
                # resets on this same line transition — see _dtr_reset_port(), which
                # deliberately pulses it to force a reset.
                if termios is not None:
                    try:
                        fd = serial_obj.fileno()
                        attrs = termios.tcgetattr(fd)
                        attrs[2] &= ~termios.HUPCL  # cflags
                        termios.tcsetattr(fd, termios.TCSANOW, attrs)
                    except Exception as e:
                        log.warning(f"[MC] Clearing HUPCL failed during connect; continuing: {e!r}")
            self.cx._connected_event.set()


def _mc_disable_debug_logging_locked(meshcore_log):
    global _mc_debug_raw_handler, _mc_debug_atexit_registered
    handler = _mc_debug_raw_handler
    if handler is None:
        return
    try:
        meshcore_log.removeHandler(handler)
    except Exception:
        pass
    if _mc_debug_atexit_registered:
        try:
            atexit.unregister(handler.close)
        except Exception:
            pass
        _mc_debug_atexit_registered = False
    try:
        handler.close()
    except Exception:
        pass
    _mc_debug_raw_handler = None
    meshcore_log.setLevel(logging.INFO)
    meshcore_log.propagate = True


# S556-V (finding 6): the installed meshcore library logs every outgoing
# command as "Sending raw data: <hex>" under the "meshcore" logger
# (commands/base.py:273-276 and 317-320). A login frame is
# [CMD_SEND_LOGIN = 0x1a = 26][32-byte pubkey][password UTF-8]
# (commands/messaging.py:30; firmware examples/companion_radio/MyMesh.cpp:34
# defines CMD_SEND_LOGIN 26 and :1577 handles it). Mask the password bytes on
# the raw debug handler, always stripping everything after the fixed 33-byte
# header of a login frame; leave every other frame byte-for-byte unchanged.
_MC_CMD_SEND_LOGIN = 0x1A
_MC_RAW_LOGIN_HEADER_BYTES = 1 + 32
_MC_RAW_SEND_RE = re.compile(r"(Sending raw data:\s*)([0-9a-fA-F]+)")


def _mc_mask_raw_log_message(message):
    text = str(message or "")

    def _mask(match):
        prefix, hex_text = match.group(1), match.group(2)
        if len(hex_text) % 2:
            return match.group(0)
        try:
            frame = bytes.fromhex(hex_text)
        except ValueError:
            return match.group(0)
        if len(frame) <= _MC_RAW_LOGIN_HEADER_BYTES:
            return match.group(0)
        if frame[0] != _MC_CMD_SEND_LOGIN:
            return match.group(0)
        header = frame[:_MC_RAW_LOGIN_HEADER_BYTES].hex()
        return f"{prefix}{header}<login-password-redacted>"

    return _MC_RAW_SEND_RE.sub(_mask, text)


class _McRawLogPasswordFilter(logging.Filter):
    """Mask login passwords in raw meshcore debug log records."""

    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:
            return True
        masked = _mc_mask_raw_log_message(message)
        if masked != message:
            record.msg = masked
            record.args = ()
        return True


def _mc_ensure_debug_logging_locked(meshcore_log):
    global _mc_debug_raw_handler, _mc_debug_atexit_registered
    meshcore_log.setLevel(logging.DEBUG)
    meshcore_log.propagate = False  # stop propagation so root INFO filter doesn't swallow DEBUG
    if _mc_debug_raw_handler is None:
        handler = logging.FileHandler("/tmp/overmesh-meshcore-raw.log")
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        handler.addFilter(_McRawLogPasswordFilter())
        meshcore_log.addHandler(handler)
        _mc_debug_raw_handler = handler
        atexit.register(handler.close)
        _mc_debug_atexit_registered = True


def _push_mc_node(data):
    """Push an mc_node SSE event and log the GPS position if present."""
    push_to_sse(data)
    lat, lon = data.get("latitude"), data.get("longitude")
    if lat is not None and lon is not None:
        try:
            log_position(data["id"], data.get("radio_id", ""), lat, lon,
                         data.get("last_heard_ts") or int(time.time()))
        except Exception as e:
            log.debug(f"[MC] log_position failed: {e}")


def _mc_contact_seen_ts(contact, now=None):
    if not contact:
        return 0
    now = int(time.time()) if now is None else int(now)
    max_future = now + 300
    keys = ("last_heard_ts", "last_seen_ts", "last_advert", "lastmod")
    for key in keys:
        raw = contact.get(key)
        if not raw:
            continue
        try:
            ts = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 < ts <= max_future:
            return ts
    return 0

# ---------------------------------------------------------------------------
# Asyncio event loop — lives in its own daemon thread
# ---------------------------------------------------------------------------

_mc_loop = None  # Optional[asyncio.AbstractEventLoop]
_mc_loop_ready = threading.Event()

# ---------------------------------------------------------------------------
# Per-radio debug event logging
# ---------------------------------------------------------------------------
_mc_debug_flags: set = set()   # radio config_ids with debug logging enabled
_mc_recent_rx_logs: dict[str, list[dict]] = {}  # radio id -> recent RX_LOG_DATA payloads
# radio id -> {channel_idx: channel hash (2 hex chars)}. The CHANNEL_MSG_RECV
# event only carries channel_idx, so this cache is how a decoded message gets an
# expected channel hash to compare a relayed packet's RX chan_hash against.
_mc_channel_hashes: dict[str, dict[int, str]] = {}
# Same index -> the channel NAME, for the heard-log DETAIL ("#slovenija: text").
# Filled by the same verified channel read that primes the hash cache.
_mc_channel_names: dict[str, dict[int, str]] = {}
# Same index -> the 16-byte channel secret, from the same CHANNEL_INFO read.
# Needed to decrypt a GRP_TXT RX_LOG_DATA packet and prove it is the repeat of
# one of OUR sent channel messages (see _mc_handle_heard_repeat).
_mc_channel_secrets: dict[str, dict[int, bytes]] = {}
# Overall budget for the one-time post-connect channel read that primes the hash
# cache. The connect coroutine is itself awaited under a 120 s timeout
# (connect_mc_node), and a radio that times out on a slot read would otherwise
# stack 5 s per slot; this keeps the prime well inside the connect ceiling.
MC_CHANNEL_HASH_PRIME_BUDGET_S = 20.0
# A channel send's heard-repeat window: only RX_LOG_DATA heard this soon after
# our own send can be counted as its repeat.
MC_HEARD_REPEAT_WINDOW_S = 60.0
# recv_time from the library is int(time.time()); sent_at is float. This tiny
# grace keeps second-rounding from dropping a repeat heard right after the send.
MC_HEARD_REPEAT_GRACE_S = 2.0
# radio id -> list of successfully sent channel rows still inside the window.
_mc_sent_channel_watches: dict[str, list[dict]] = {}
# --- DM acknowledgement waits (S543 OM-Q) --------------------------------
# A MeshCore DM's MSG_SENT reply carries expected_ack (4 bytes) and
# suggested_timeout (ms); the recipient answers with EventType.ACK whose code
# equals expected_ack. The wait is in memory only — a restart forgets it and
# the row keeps the status it already has (no guessing).
MC_DM_ACK_TIMEOUT_MIN_S = 5.0
MC_DM_ACK_TIMEOUT_MAX_S = 60.0
MC_DM_ACK_TIMEOUT_DEFAULT_S = 15.0
# A late ACK still upgrades a "not_confirmed" row to "delivered" for this long
# after its timeout (bounded so the wait list cannot grow forever).
MC_DM_LATE_ACK_WINDOW_S = 300.0
# radio id -> list of DM ACK waits: id, expected_ack, timeout_s, sent_at,
# status ("sent" | "not_confirmed"), msg.
_mc_dm_ack_waits: dict[str, list[dict]] = {}
_mc_dm_ack_lock = threading.Lock()
_mc_dm_ack_reaper = None
_mc_dm_ack_reaper_wake = threading.Event()

# --- TRACE there-and-back (S543 OM-T) ------------------------------------
# Firmware 1.18 facts (Projects/pocket-mesh/firmware):
#  * Mesh.cpp:42-66 handles a direct PAYLOAD_TYPE_TRACE. Each repeater appends
#    its measured SNR to pkt->path and increments pkt->path_len; the trace is
#    delivered only while pkt->path_len < MAX_PATH_SIZE (64, MeshCore.h:28).
#    That caps the returned list at 63 entries. An out-and-back path has
#    2 * len(hops) - 1 entries (the far repeater appears once).
#  * The hop hashes travel in the payload after a 9-byte header (tag 4 +
#    auth 4 + flags 1, Mesh.cpp:604-616). Packet payload capacity is
#    MAX_PACKET_PAYLOAD = 184 bytes (MeshCore.h:27), and sendDirect appends
#    the path straight onto the payload (Mesh.cpp:698-701), so at most
#    175 path bytes fit. The companion's CMD_SEND_TRACE_PATH check
#    (MyMesh.cpp:1813-1817) is looser: path bytes < MAX_PACKET_PAYLOAD - 5
#    (179) and hop count <= MAX_PATH_SIZE (64). We enforce the tighter pair:
#    entries <= 63 and path bytes <= 175.
#  * The companion's serial frames are capped at MAX_FRAME_SIZE = 176 bytes
#    (BaseSerialInterface.h:5; ArduinoSerialInterface.cpp:24-27 refuses
#    writeFrame > 176 and :59-66 truncates an incoming frame > 176).
#    CMD_SEND_TRACE_PATH has a 10-byte header (command 1 + tag 4 + auth 4 +
#    flags 1, MyMesh.cpp:1813), so the command can carry at most 166 path
#    bytes. The TRACE_DATA push adds 12 bytes + the final SNR byte
#    (MyMesh.cpp:858-877): 13 + path_bytes + entries <= 176, so
#    path_bytes + entries <= 163. Those serial limits are what bite first
#    for 2-byte (54 entries) and 4-byte (32 entries) hashes.
#  * flags & 0x03 is log2 of the hash size: hash_size = 1 << s
#    (Mesh.cpp:50-58; reader.py:742-743). Valid TRACE hop sizes are 1, 2, 4
#    and 8 bytes. Firmware 1.18 has no 3-byte TRACE form: flags=2 means
#    4-byte hashes. Sending 3-byte hashes with flags=2 is the known upstream
#    failure (meshcore-dev/MeshCore#3781, ALLFATHER-BV/wadamesh#818). OM's
#    route-editor mode 2 is 3B/hop, so a TRACE in mode 2 uses 4-byte pubkey
#    prefixes; modes 0/1 use 1B/2B.
MC_TRACE_MAX_PATH_ENTRIES = 63          # Mesh.cpp:43 (path_len < MAX_PATH_SIZE=64)
MC_TRACE_MAX_PATH_BYTES = 175           # 184 (MAX_PACKET_PAYLOAD) - 9 (TRACE header)
MC_TRACE_SERIAL_FRAME_MAX = 176         # BaseSerialInterface.h:5 MAX_FRAME_SIZE
MC_TRACE_MAX_CMD_PATH_BYTES = 166       # 176 - 10-byte CMD_SEND_TRACE_PATH header
MC_TRACE_MAX_PUSH_MIXED = 163           # 176 - 13-byte TRACE_DATA push header/SNR
MC_TRACE_MIN_TIMEOUT_S = 10.0
MC_TRACE_PER_HOP_TIMEOUT_S = 2.0
# mode -> (hash_size bytes, flags low 2 bits = log2(hash_size))
MC_TRACE_HASH_SPEC = {
    0: (1, 0),
    1: (2, 1),
    2: (4, 2),
}
# radio id -> {"tag": int, "deadline": float, "timeout_s": float}
_mc_trace_path_inflight: dict[str, dict] = {}
_mc_trace_path_inflight_lock = threading.Lock()

_mc_recent_messages: dict[str, list[dict]] = {}  # radio id -> recent inbound mc_message dicts
_mc_drain_active: set[str] = set()
_mc_drain_pending: set[str] = set()   # fired MESSAGES_WAITING while drain was active — re-drain on finish
_mc_path_refresh_active: set[str] = set()  # rate-limit concurrent get_contacts() from PATH_UPDATE
_mc_startup_rx_recovery: dict[str, float] = {}  # avoid reboot loops from the startup RX watchdog
_mc_debug_lock = threading.Lock()
_mc_debug_until: dict[str, float] = {}
_mc_debug_raw_handler = None
_mc_debug_atexit_registered = False

MC_MAX_DM_MSG_BYTES = 160
MC_CHANNEL_NAME_OVERHEAD_BYTES = 2
MC_CHANNEL_SCOPE_HEADROOM_BYTES = 10
MC_MAX_AUTO_SPLIT_PARTS = 6
MC_SPLIT_SEND_DELAY_SEC = 1.8
MC_CONTACT_ARCHIVE_PATH = os.path.join(DATA_DIR, "mc_contacts_archive.json")
_mc_contact_archive_lock = threading.RLock()
_mc_contact_archive_cache = None


def _mc_copy_contact(contact):
    return copy.deepcopy(contact or {})


def _mc_json_safe(value):
    if isinstance(value, dict):
        return {str(k): _mc_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mc_json_safe(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return str(value)


def _mc_valid_pubkey(value):
    text = str(value or "").lower()
    return len(text) == 64 and all(c in "0123456789abcdef" for c in text)


def _mc_valid_contact_type(value):
    try:
        return int(value) in (0, 1, 2, 3, 4)
    except (TypeError, ValueError):
        return False


def _mc_valid_coord(lat, lon):
    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError):
        return False
    return -90 <= lat <= 90 and -180 <= lon <= 180


def _mc_repair_ff_escaped_contact(pubkey, contact):
    """Repair contact records where an 0xff byte was duplicated in the stream.

    Some ProMicro/v1.15 contact reads can return a record with one duplicated
    ff byte inside the public key. The final key byte is then parsed as the
    contact type, the real type appears in flags, and the rest of the fields
    shift. Repair only that narrow signature.
    """
    contact = _mc_copy_contact(contact)
    key = str(contact.get("public_key") or pubkey or "").lower()
    if not _mc_valid_pubkey(key):
        return pubkey, contact
    try:
        leaked_last_byte = int(contact.get("type"))
    except (TypeError, ValueError):
        return pubkey, contact
    if _mc_valid_contact_type(leaked_last_byte) or not _mc_valid_contact_type(contact.get("flags")):
        return pubkey, contact

    for idx in range(0, len(key) - 3, 2):
        if key[idx:idx + 4] != "ffff":
            continue
        repaired = key[:idx] + key[idx + 2:] + f"{leaked_last_byte:02x}"
        if not _mc_valid_pubkey(repaired):
            continue
        contact["public_key"] = repaired
        contact["type"] = int(contact.get("flags"))
        contact["flags"] = 0
        if str(contact.get("out_path", "")).startswith("ff"):
            contact["out_path"] = ""
            contact["out_path_len"] = -1
            contact["out_path_hash_mode"] = -1
        return repaired, contact
    return pubkey, contact


def _mc_sanitize_contact(pubkey, contact):
    pubkey, contact = _mc_repair_ff_escaped_contact(pubkey, contact)
    key = str(contact.get("public_key") or pubkey or "").lower()
    if _mc_valid_pubkey(key):
        pubkey = key
        contact["public_key"] = key
    lat, lon = contact.get("adv_lat"), contact.get("adv_lon")
    if lat not in (None, "", 0, 0.0) or lon not in (None, "", 0, 0.0):
        if not _mc_valid_coord(lat, lon):
            contact.pop("adv_lat", None)
            contact.pop("adv_lon", None)
    if not _mc_valid_contact_type(contact.get("type")):
        contact.pop("type", None)
    return pubkey, contact


def _mc_archive_load_locked():
    global _mc_contact_archive_cache
    if _mc_contact_archive_cache is not None:
        return _mc_contact_archive_cache
    try:
        with open(MC_CONTACT_ARCHIVE_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raw = {}
    except FileNotFoundError:
        raw = {}
    except Exception as e:
        log.warning(f"[MC] contact archive load failed: {e}")
        raw = {}
    archive = {}
    for radio_id, contacts in raw.items():
        if not isinstance(contacts, dict):
            continue
        normalized = {}
        for pubkey, contact in contacts.items():
            if not isinstance(contact, dict):
                continue
            key, clean = _mc_sanitize_contact(str(pubkey), contact)
            normalized[key] = _merge_mc_contact_records(normalized.get(key), clean)
        archive[str(radio_id)] = normalized
    _mc_contact_archive_cache = archive
    return _mc_contact_archive_cache


def _mc_archive_save_locked():
    archive = _mc_archive_load_locked()
    tmp = None
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=DATA_DIR, delete=False, suffix=".tmp", encoding="utf-8") as tf:
            json.dump(_mc_json_safe(archive), tf, indent=2, sort_keys=True)
            tmp = tf.name
        os.replace(tmp, MC_CONTACT_ARCHIVE_PATH)
    except Exception as e:
        log.warning(f"[MC] contact archive save failed: {e}")
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def get_mc_contact_archive(radio_id):
    with _mc_contact_archive_lock:
        archive = _mc_archive_load_locked()
        return {
            str(pubkey): _mc_copy_contact(contact)
            for pubkey, contact in (archive.get(str(radio_id), {}) or {}).items()
        }


def _merge_mc_contacts_with_archive(radio_id, *contact_sets):
    merged = get_mc_contact_archive(radio_id)
    for contacts in contact_sets:
        merged = _merge_mc_contacts(merged, contacts or {})
    return merged


def _mc_archive_merge_contacts(radio_id, contacts):
    if not contacts:
        return
    with _mc_contact_archive_lock:
        archive = _mc_archive_load_locked()
        radio_key = str(radio_id)
        existing = {
            str(pubkey): _mc_copy_contact(contact)
            for pubkey, contact in (archive.get(radio_key, {}) or {}).items()
        }
        merged = _merge_mc_contacts(existing, contacts or {})
        if merged == existing:
            return
        archive[radio_key] = {str(pubkey): _mc_copy_contact(contact) for pubkey, contact in merged.items()}
        _mc_archive_save_locked()


def _mc_archive_remove_contact(radio_id, pubkey):
    with _mc_contact_archive_lock:
        archive = _mc_archive_load_locked()
        radio_key = str(radio_id)
        contacts = dict(archive.get(radio_key, {}) or {})
        if pubkey not in contacts:
            return
        contacts.pop(pubkey, None)
        if contacts:
            archive[radio_key] = contacts
        else:
            archive.pop(radio_key, None)
        _mc_archive_save_locked()


def _mc_remove_local_contact(config_id, full_key):
    with mc_connections_lock:
        state = mc_connections.get(config_id, {})
        state.get("contacts", {}).pop(full_key, None)
        state.get("live_contacts", {}).pop(full_key, None)
    _mc_archive_remove_contact(config_id, full_key)


def _note_mc_connect_failure(config_id, name="", label=""):
    """Count consecutive connect failures. After a few silent retries, say the
    thing that actually helps: this state needs a power cycle, not a reset."""
    with mc_connections_lock:
        state = mc_connections.setdefault(config_id, {})
        fails = int(state.get("connect_failures", 0)) + 1
        state["connect_failures"] = fails
    if fails == 3:
        log.warning(
            f"[MC:{name}] {fails} consecutive connect failures on {label} — the radio "
            f"does not answer appstart even after hardware resets. A chip reset cannot "
            f"clear this state: power-cycle the radio (unplug/replug its USB)."
        )
    elif fails > 3 and fails % 5 == 0:
        log.warning(f"[MC:{name}] still unresponsive after {fails} attempts — power-cycle the radio.")
    return fails


def _mark_mc_disconnected(config_id):
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if not state:
            return
        state["status"] = "disconnected"
        state["status_ts"] = time.time()
        state["mc"] = None
        state["live_contacts"] = {}
        state["contacts"] = _merge_mc_contacts_with_archive(
            config_id,
            state.get("contacts", {}) or {},
        )


def _valid_path_hash_mode(value):
    if value in ("", None):
        return None
    try:
        mode = int(value)
    except (TypeError, ValueError):
        raise ValueError("path_hash_mode must be an integer")
    if mode < 0 or mode > 2:
        raise ValueError("path_hash_mode must be between 0 and 2")
    return mode


def _path_hash_mode_attempts(preferred):
    """Try the requested mode first, then fall back from highest to lowest."""
    preferred = _valid_path_hash_mode(preferred)
    attempts = []
    if preferred is not None:
        attempts.append(preferred)
    for mode in (2, 1, 0):
        if mode not in attempts:
            attempts.append(mode)
    return attempts


def _configured_path_hash_mode(config_id):
    for node in CONFIG.get("mc_nodes", []):
        if node.get("id") == config_id:
            return _valid_path_hash_mode(node.get("path_hash_mode", 2))
    return None


def _configured_force_flood(config_id):
    return bool(next(
        (node.get("force_flood") for node in CONFIG.get("mc_nodes", []) if node.get("id") == config_id),
        False,
    ))


def _contact_always_flood(contact):
    return bool((contact or {}).get("always_flood"))


async def _force_contact_flood_if_configured(mc, config_id, full_key, contact, reason):
    radio_forced = _configured_force_flood(config_id)
    contact_forced = _contact_always_flood(contact)
    if not radio_forced and not contact_forced:
        return False
    if contact.get("path_manual") and not contact_forced:
        log.info(f"[MC:{config_id}] skipping force flood for {full_key[:12]} — manual path set by user")
        return False
    trigger = "contact Always flood" if contact_forced else "radio flood switch"
    result = await mc.commands.reset_path(full_key)
    if getattr(result, "type", None) == EventType.ERROR:
        payload = getattr(result, "payload", {}) or {}
        if payload.get("error_code") == 2 or payload.get("code_string") == "ERR_CODE_NOT_FOUND":
            log.info(
                f"[MC:{config_id}] reset_path NOT_FOUND for {full_key[:12]} "
                f"({reason}, {trigger}) — no stored path, flooding naturally"
            )
        else:
            _raise_if_mc_error(result, f"force flood path for {reason}")
    contact["out_path_len"] = -1
    contact["out_path"] = ""
    with mc_connections_lock:
        state = mc_connections.get(config_id) or {}
        for bucket in ("contacts", "live_contacts"):
            existing = (state.get(bucket) or {}).get(full_key)
            if existing is not None:
                existing["out_path_len"] = -1
                existing["out_path"] = ""
    log.info(f"[MC:{config_id}] forced flood route for {reason} {full_key[:12]} ({trigger})")
    return True


# --------------------------------------------------------------- Silent Running
# The radio boundary. Until 2026-10-16 (S453) Silent Running was enforced at the
# ~12 API entry points that call a transmit — a convention, not a guarantee, and
# it leaked twice, both reproduced on that date:
#   * the Scan sweep checks once and then transmits again after sleep(8);
#   * the Ping path schedules a detached task that transmits, re-checking nothing
#     (the advert path re-checks itself for exactly this reason).
# The gate now sits where the bytes leave: the per-connection commands object is
# wrapped once at creation, so a transmission is refused AT THE MOMENT OF
# TRANSMISSION, whoever asks for it — including a call site added later, and
# including a method this app has never called.
#
# Policy is default-deny while Silent Running is on: only commands that cannot
# put bytes on the air get through (reads, local device/contact writes, the
# serial handshake). With Silent Running OFF the object is not wrapped at all,
# so a library update cannot change or break normal behaviour — the worst a new
# unknown method can suffer is being refused while the user has silenced the rig,
# which is the side to fail on.
_SILENT_SAFE_PREFIXES = ("get_", "set_", "reset_", "sign", "import_", "export_", "change_contact_")
_SILENT_SAFE_COMMANDS = frozenset({
    "add_contact", "remove_contact", "update_contact", "reboot",
    "request_factory_reset", "confirm_factory_reset",
    "send_appstart", "send_device_query",   # serial handshake — no RF
    "has_connection", "wait_for_events",
})


class SilentRunningBlocked(RuntimeError):
    """Raised at the radio boundary when Silent Running refuses a transmission."""


def _silent_command_is_local(name):
    """True for a commands-namespace call that cannot transmit."""
    return name in _SILENT_SAFE_COMMANDS or name.startswith(_SILENT_SAFE_PREFIXES)


def _refuse_if_silent(name):
    if not CONFIG.get("silent_mode"):
        return
    log.warning(f"[MC] Silent Running: commands.{name}() refused at the radio boundary")
    raise SilentRunningBlocked(f"Silent Running active: commands.{name}() refused")


class _SilentGuardedCommands:
    """Proxy over meshcore's command handler: refusals happen at the radio.

    Attribute reads pass through, so `commands.dispatcher` and
    `commands.default_timeout` keep working, and writes are forwarded (the
    library sets `commands.default_timeout` itself).
    """

    def __init__(self, inner):
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name):
        inner = object.__getattribute__(self, "_inner")
        attr = getattr(inner, name)
        if _silent_command_is_local(name) or not callable(attr):
            return attr
        if getattr(attr, "__self__", None) is not inner:
            # A stored callable (a callback the library keeps as an attribute),
            # not one of its commands: never ours to refuse, and identity matters
            # to whoever stored it. Only real command methods are guarded.
            return attr
        if inspect.iscoroutinefunction(attr):
            @functools.wraps(attr)
            async def _guarded_async(*args, **kwargs):
                _refuse_if_silent(name)
                return await attr(*args, **kwargs)
            return _guarded_async

        @functools.wraps(attr)
        def _guarded_sync(*args, **kwargs):
            _refuse_if_silent(name)
            return attr(*args, **kwargs)
        return _guarded_sync

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_inner"), name, value)

    def __repr__(self):
        return f"<_SilentGuardedCommands over {object.__getattribute__(self, '_inner')!r}>"


def install_silent_tx_guard(mc):
    """Wrap mc.commands so Silent Running is enforced at the radio boundary.

    Idempotent — every connect path goes through _create_meshcore, and this is
    called there, so a reconnect cannot double-wrap.
    """
    cmds = getattr(mc, "commands", None)
    if cmds is None or isinstance(cmds, _SilentGuardedCommands):
        return mc
    mc.commands = _SilentGuardedCommands(cmds)
    return mc


def _ensure_mc_tx_allowed(action="MC transmission"):
    """Entry-point gate: refuse before doing any work, with a user-facing message.

    Kept alongside the radio-boundary guard — this one fails fast at the API for
    a normal request (the routes turn it into a 4xx), while
    install_silent_tx_guard() is what makes the guarantee hold for transmissions
    that happen later than their check.
    """
    if CONFIG.get("silent_mode"):
        raise RuntimeError(f"Silent Running active: {action} blocked")


def _mc_tx_allowed_soft(context):
    """Silent-Running gate for TX that is a side effect, not a user command.

    Returns False (and logs) when Silent Running is on, so the caller simply
    skips the transmission. Two remaining users: the detached advert task (which
    can outlive the check that scheduled it) and the startup RX probe.
    """
    if CONFIG.get("silent_mode"):
        log.info(f"[MC] Silent Running active — {context} suppressed")
        return False
    return True


def _mc_port_is_usb_cdc(port):
    """True for native USB-CDC devices (ttyACM*), False for USB-UART bridges (ttyUSB*).

    The two need OPPOSITE line handling:

      * USB-UART bridge (CP210x/CH34x — Heltec V3 on Gandalf): DTR/RTS are wired
        to EN/GPIO0. Releasing RTS then DTR boots the app; leaving DTR asserted
        holds the chip in reset. (Measured 2026-09-10 with a 4-way order matrix.)
      * Native USB-CDC (ProMicro nRF52840 on CD): there is no auto-reset wiring,
        and TinyUSB-style CDC firmware does not transmit unless the host asserts
        DTR. Deasserting DTR leaves the device enumerated but mute — "No appstart
        response". Regression seen live on CD 2026-09-10 after the CP2102 fix
        reached it (it had been running c5bf270, pre-fix).

    Symlinks (/dev/serial/by-id/...) are resolved first.
    """
    try:
        resolved = os.path.realpath(port or "")
    except Exception:
        resolved = port or ""
    return "ttyacm" in resolved.lower()


def _rx_counters_frozen(before, after):
    """True when a radio's RX counters did not move between two samples.

    Frozen counters alone do NOT mean a stuck receiver — a quiet mesh produces
    the same reading (observed 2026-09-10: healthy radio, recv 44->44, queue=0).
    The startup watchdog therefore treats this as a first-stage signal only and
    escalates to an active probe before rebooting anything.

    Only an exact equality counts: a DECREASE means the radio rebooted between
    the samples (counters reset, monotonic otherwise), which is movement, not a
    frozen receiver.
    """
    return (after["recv"] - before["recv"]) == 0 and (after["rx_air"] - before["rx_air"]) == 0


def _mc_passive_collection_enabled(config_id):
    with mc_connections_lock:
        cfg = (mc_connections.get(config_id, {}) or {}).get("config", {}) or {}
    if cfg:
        return cfg.get("passive_collection", True) is not False
    with CONFIG_LOCK:
        node = next((n for n in CONFIG.get("mc_nodes", []) if n.get("id") == config_id), None)
    return not node or node.get("passive_collection", True) is not False


def _mc_text_bytes(text):
    return len((text or "").encode("utf-8"))


def _mc_channel_msg_limit(config_id):
    with mc_connections_lock:
        state = mc_connections.get(config_id, {}) or {}
        info = state.get("node_info", {}) or {}
        advert_name = info.get("name") or state.get("config", {}).get("name") or ""
    return max(0, MC_MAX_DM_MSG_BYTES - _mc_text_bytes(advert_name) - MC_CHANNEL_NAME_OVERHEAD_BYTES - MC_CHANNEL_SCOPE_HEADROOM_BYTES)


def _mc_take_byte_chunk(text, limit):
    out = ""
    for ch in str(text or ""):
        if _mc_text_bytes(out + ch) > limit:
            break
        out += ch
    return out


def _mc_split_plain_text(text, limit):
    if limit <= 0:
        raise ValueError("MC message limit is too small to send safely")
    chunks = []
    rest = str(text or "").strip()
    while rest:
        if _mc_text_bytes(rest) <= limit:
            chunks.append(rest)
            break
        chunk = _mc_take_byte_chunk(rest, limit)
        split_at = -1
        for idx, ch in enumerate(chunk):
            if ch.isspace():
                split_at = idx
        if split_at > 0 and _mc_text_bytes(chunk[:split_at]) >= int(limit * 0.5):
            chunk = chunk[:split_at].rstrip()
        if not chunk:
            raise ValueError("MC message contains a character that is too large for the available byte limit")
        chunks.append(chunk)
        rest = rest[len(chunk):].lstrip()
        if len(chunks) > MC_MAX_AUTO_SPLIT_PARTS:
            break
    return chunks


def _mc_split_text_by_bytes(text, limit):
    if limit <= 0:
        raise ValueError("MC message limit is too small to send safely")
    if _mc_text_bytes(text) <= limit:
        return [str(text or "").strip()]
    chunks = _mc_split_plain_text(text, limit)
    if len(chunks) <= 1:
        return chunks
    for _ in range(4):
        total = len(chunks)
        if total > MC_MAX_AUTO_SPLIT_PARTS:
            raise ValueError(f"MC message too long to auto-split (max {MC_MAX_AUTO_SPLIT_PARTS} parts)")
        prefix = f"[{total}/{total}] "
        body_limit = limit - _mc_text_bytes(prefix)
        if body_limit < 40:
            raise ValueError("MC message limit is too small to auto-split safely")
        next_chunks = _mc_split_plain_text(text, body_limit)
        if len(next_chunks) == total:
            return [f"[{idx + 1}/{total}] {part}" for idx, part in enumerate(next_chunks)]
        chunks = next_chunks
    raise ValueError("MC message could not be split into safe chunks")


def _remember_rx_log(config_id, payload):
    entries = _mc_recent_rx_logs.setdefault(config_id, [])
    entries.append({
        "stored_at": time.time(),
        **dict(payload or {}),
    })
    if len(entries) > 20:
        del entries[:-20]


# The path an advert actually travelled (S541). An advert is signed, not
# encrypted: the library's RX-log parser reads the sender's full public key
# (adv_key) and the advert's own timestamp (adv_timestamp) out of the clear
# payload, next to the path every heard copy carried. The ADVERTISEMENT event
# itself carries only the key, so the activity log used to show the contact's
# STORED route (out_path: our route TO the node, possibly set by hand) as if it
# were the advert's path. These records hold what this radio really heard.
# Copies of one advert share adv_key + adv_timestamp; the first one is the copy
# the radio processed, later ones are the same advert over other repeaters.
MC_ADVERT_COPY_WINDOW_S = 30.0
_MC_ADVERT_HEARD_MAX_KEYS = 400
_MC_ADVERT_HEARD_MAX_COPIES = 8
_mc_advert_heard: dict[str, dict[str, dict]] = {}  # radio id -> adv_key -> record
# Adverts the UI was told about before any copy was logged (radio id -> key -> time):
# a copy logged just after still belongs to that advert and is pushed on its own.
_mc_advert_waiting: dict[str, dict[str, float]] = {}

# MeshCore ADVERT wire layout inside the packet payload:
#   pub_key(32) || timestamp(4 LE) || signature(64) || app_data(<=32)
# The Ed25519 signature covers pub_key || timestamp || app_data (upstream
# MeshCore src/Mesh.cpp Mesh::createAdvert and Mesh::onRecvPacket; the library
# parser meshcore_parser.py mirrors the same field layout). The radio verifies
# this before pushing 0x80, but RX_LOG_DATA carries EVERY heard packet —
# including forged adverts the radio rejected — so OM verifies it itself.
_MC_ADVERT_MAX_APP_DATA = 32  # MAX_ADVERT_DATA_SIZE in MeshCore src/MeshCore.h
_MC_ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
_MC_ADVERT_REJECT_LOG_INTERVAL_S = 300.0
_mc_advert_reject_logged: dict[str, float] = {}
_mc_advert_reject_log_lock = threading.Lock()
# A verified advert timestamp further than this ahead of OM's clock is stored
# as OM's current time, so a node whose clock jumped into the future cannot
# lock out its own later (correct) adverts by holding a huge version.
_MC_ADVERT_MAX_FUTURE_SKEW_S = 3600


def _mc_advert_reject_log(key, reason):
    """Log one line per rejected advert key (rate-limited), never the packet."""
    key = str(key or "").lower() or "?"
    now = time.time()
    with _mc_advert_reject_log_lock:
        last = _mc_advert_reject_logged.get(key)
        if last is not None and now - last < _MC_ADVERT_REJECT_LOG_INTERVAL_S:
            return
        _mc_advert_reject_logged[key] = now
        if len(_mc_advert_reject_logged) > _MC_ADVERT_HEARD_MAX_KEYS:
            cutoff = now - _MC_ADVERT_REJECT_LOG_INTERVAL_S
            for k, ts in list(_mc_advert_reject_logged.items()):
                if ts < cutoff:
                    _mc_advert_reject_logged.pop(k, None)
            while len(_mc_advert_reject_logged) > _MC_ADVERT_HEARD_MAX_KEYS:
                _mc_advert_reject_logged.pop(next(iter(_mc_advert_reject_logged)))
    log.warning(f"[MC] rejected advert with invalid signature: key={key} reason={reason}")


def _mc_advert_raw_payload(rx):
    """Raw ADVERT payload bytes (pubkey||timestamp||signature||app_data)."""
    raw = rx.get("pkt_payload")
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return bytes(raw)
    if isinstance(raw, str) and raw:
        try:
            return bytes.fromhex(raw)
        except ValueError:
            return b""
    # Fallback when only the full MeshCore packet hex is present (reader.py
    # stores that as "payload"): skip header/transport code/path to the payload.
    full = rx.get("payload")
    if isinstance(full, str) and full:
        try:
            full = bytes.fromhex(full)
        except ValueError:
            return b""
    if isinstance(full, (bytes, bytearray, memoryview)):
        full = bytes(full)
        if len(full) >= 2:
            i = 1
            if (full[0] & 0x03) in (0, 3):
                i += 4
            if i < len(full):
                path_byte = full[i]
                i += 1
                hash_size = ((path_byte >> 6) & 0x03) + 1
                path_len = path_byte & 0x3F
                i += path_len * hash_size
                if i <= len(full):
                    return full[i:]
    return b""


def _mc_advert_name_from_app_data(app_data):
    """Parse the advert name from the verified app_data bytes.

    Same layout as MeshCore AdvertDataHelpers / meshcore_parser.py: flags byte,
    optional lat/lon, feat1, feat2, then the UTF-8 name when ADV_NAME_MASK is set.
    """
    if not isinstance(app_data, (bytes, bytearray)) or not app_data:
        return ""
    flags = app_data[0]
    i = 1
    if flags & 0x10:  # has location
        i += 8
    if flags & 0x20:  # feature 1
        i += 2
    if flags & 0x40:  # feature 2
        i += 2
    if not (flags & 0x80) or i > len(app_data):
        return ""
    return app_data[i:].decode("utf-8", "ignore").strip("\x00")


def _mc_verify_advert_rx(rx):
    """Verify the Ed25519 signature of an RX-log ADVERT record.

    Returns (verified, info, reason). info carries the verified public key,
    signed timestamp and name parsed from the signed app_data. The signature is
    over pub_key || timestamp(4 LE) || app_data(<=32), exactly as MeshCore
    firmware verifies it.
    """
    if not isinstance(rx, dict):
        return False, None, "bad_record"
    raw = _mc_advert_raw_payload(rx)
    if len(raw) < 32 + 4 + 64:
        return False, None, "short_payload"
    pub_raw = raw[:32]
    ts_raw = raw[32:36]
    sig_raw = raw[36:100]
    # MeshCore firmware caps the verified app_data at MAX_ADVERT_DATA_SIZE (32);
    # never let unsigned trailing bytes lend a name to the contact store.
    app_data = raw[100:100 + _MC_ADVERT_MAX_APP_DATA]
    adv_key = str(rx.get("adv_key") or "").lower()
    if adv_key and adv_key != pub_raw.hex():
        return False, None, "key_mismatch"
    adv_ts = rx.get("adv_timestamp")
    if adv_ts is not None:
        try:
            rx_ts = int(adv_ts)
        except (TypeError, ValueError):
            return False, None, "bad_timestamp"
        if rx_ts != int.from_bytes(ts_raw, "little"):
            return False, None, "timestamp_mismatch"
    sig_field = rx.get("signature")
    if isinstance(sig_field, (bytes, bytearray, memoryview)):
        sig_field_hex = bytes(sig_field).hex()
    else:
        sig_field_hex = str(sig_field or "").lower()
    if sig_field_hex and sig_field_hex != sig_raw.hex():
        return False, None, "signature_mismatch"
    message = pub_raw + ts_raw + app_data
    try:
        # PyCryptodome has no raw-Ed25519 curve kwarg on import_key; wrap the
        # 32-byte key in an Ed25519 SubjectPublicKeyInfo DER envelope.
        key = ECC.import_key(encoded=_MC_ED25519_SPKI_PREFIX + pub_raw)
        eddsa.new(key, "rfc8032").verify(message, sig_raw)
    except Exception:
        return False, None, "bad_signature"
    return True, {
        "pubkey": pub_raw.hex(),
        "ts": int.from_bytes(ts_raw, "little"),
        "name": _mc_advert_name_from_app_data(app_data),
    }, ""


def _advert_copy_from_rx(rx, now):
    size = rx.get("path_hash_size") or 1
    path = str(rx.get("path") or "")
    path_len = rx.get("path_len")
    if path_len in (None, -1, 255):
        path_len = len(path) // (2 * size) if size else None
    return {
        "path": path,
        "path_len": path_len,
        "path_hash_size": size,
        "path_hash_mode": size - 1,
        "route_type": rx.get("route_typename"),
        "rx_rssi": rx.get("rssi"),
        "rx_snr": rx.get("snr"),
        "payload_type": "ADVERT",
        "first_seen": now,
    }


def _note_advert_copy(config_id, rx, now=None):
    """Remember one heard copy of an advert. Returns (key, record, added)."""
    if not rx or rx.get("payload_typename") != "ADVERT":
        return None
    key = str(rx.get("adv_key") or "").lower()
    if len(key) != 64:
        return None
    now = time.time() if now is None else now
    adv_ts = rx.get("adv_timestamp")
    # RX_LOG_DATA carries every raw advert, forged ones included (the radio
    # rejects those and never pushes ADVERTISEMENT 0x80 for them). Verify the
    # Ed25519 signature here: only a verified advert may carry a name or signed
    # timestamp onward. An unverified record keeps its path/rssi/snr role only.
    verified, vinfo, reason = _mc_verify_advert_rx(rx)
    if not verified:
        _mc_advert_reject_log(key, reason)
    per = _mc_advert_heard.setdefault(config_id, {})
    rec = per.get(key)
    if rec is None or rec.get("adv_ts") != adv_ts:
        rec = {"adv_ts": adv_ts, "first_seen": now, "copies": [], "pushed": False}
        per.pop(key, None)
        per[key] = rec
        while len(per) > _MC_ADVERT_HEARD_MAX_KEYS:
            per.pop(next(iter(per)))
    if verified:
        rec["adv_verified"] = True
        v_name = _mc_advert_display_name((vinfo or {}).get("name"))
        if v_name and not rec.get("adv_name"):
            rec["adv_name"] = v_name
    copy = _advert_copy_from_rx(rx, now)
    known = {_rx_copy_key(c) for c in rec["copies"]}
    added = False
    if _rx_copy_key(copy) not in known and len(rec["copies"]) < _MC_ADVERT_HEARD_MAX_COPIES:
        rec["copies"].append(copy)
        added = True
    return key, rec, added


def _advert_heard_for(config_id, full_key, now=None):
    """The copies heard of this node's latest advert, if it is recent; else None."""
    rec = _mc_advert_heard.get(config_id, {}).get(str(full_key or "").lower())
    now = time.time() if now is None else now
    if not rec or not rec["copies"] or now - rec["first_seen"] > MC_ADVERT_COPY_WINDOW_S:
        return None
    return rec


def _advert_mark_waiting(config_id, full_key, now=None):
    per = _mc_advert_waiting.setdefault(config_id, {})
    per[str(full_key or "").lower()] = time.time() if now is None else now
    while len(per) > _MC_ADVERT_HEARD_MAX_KEYS:
        per.pop(next(iter(per)))


def _advert_take_waiting(config_id, full_key, now=None):
    """True when the UI shows this node's advert without a copy yet (5 s window)."""
    now = time.time() if now is None else now
    at = _mc_advert_waiting.get(config_id, {}).pop(str(full_key or "").lower(), None)
    return at is not None and now - at <= 5.0


def _advert_rx_payload(rec):
    return {"adv_ts": rec.get("adv_ts"), "copies": [dict(c) for c in rec["copies"]]}


def _mc_advert_display_name(value):
    """A usable advert name, or '' when empty/blank/invalid.

    The MeshCore contact/advert name is a NUL-terminated UTF-8 string. A push
    with no name (or only padding/control bytes) must never blank a good name.
    """
    if not isinstance(value, str):
        return ""
    text = "".join(ch for ch in value if ch.isprintable()).strip()
    return text


def _mc_advert_ts(value):
    """A positive advert timestamp (seconds), or 0 when absent/invalid."""
    try:
        ts = int(value)
    except (TypeError, ValueError):
        return 0
    return ts if ts > 0 else 0


def _mc_adv_name_version(contact):
    """The explicit advert timestamp that produced adv_name, or 0.

    Only OM's advert-name path sets adv_name_ts. Records loaded from the radio
    or archive do not carry it until an advert name is accepted for them.
    """
    return _mc_advert_ts((contact or {}).get("adv_name_ts"))


def _mc_contact_advert_ts(contact):
    """Best known advert timestamp for a contact (name version, then last_advert)."""
    contact = contact or {}
    return _mc_adv_name_version(contact) or _mc_advert_ts(contact.get("last_advert"))


def _mc_apply_advert_name(contact, adv_name, adv_ts):
    """Apply an advert's name only when the advert is newer than the stored one.

    Returns True when the contact record changed. Empty/invalid names and older
    or replayed adverts are ignored. The timestamp is the advert's own signed
    timestamp from the radio/library, never local receipt time. A timestamp more
    than 1 h ahead of OM's clock still applies the name, but the stored version
    is capped at OM's current time so a future clock cannot lock the node's own
    later (correct) adverts out.
    """
    if not isinstance(contact, dict):
        return False
    name = _mc_advert_display_name(adv_name)
    ts = _mc_advert_ts(adv_ts)
    if not name or ts <= 0:
        return False
    old_name = _mc_advert_display_name(contact.get("adv_name"))
    old_ts = _mc_contact_advert_ts(contact) if old_name else _mc_adv_name_version(contact)
    if old_ts and ts <= old_ts:
        return False
    now = int(time.time())
    stored_ts = now if ts > now + _MC_ADVERT_MAX_FUTURE_SKEW_S else ts
    if contact.get("adv_name") == name and _mc_adv_name_version(contact) == stored_ts:
        return False
    contact["adv_name"] = name
    contact["adv_name_ts"] = stored_ts
    return True


def _mc_update_known_contact_advert(config_id, pubkey, adv_name, adv_ts):
    """Apply a newer advert's name to a KNOWN contact in runtime state.

    Returns (snapshot, changed). Never creates a contact and never writes the
    archive (the caller persists and pushes). Used by the RX-log advert path so
    the name is learned from the advert the library already parsed, without an
    extra radio command. An advert carries the FULL 32-byte key, so match only
    the full key — never a short prefix/stub.
    """
    name = _mc_advert_display_name(adv_name)
    ts = _mc_advert_ts(adv_ts)
    key = str(pubkey or "").lower()
    if not name or ts <= 0 or not _mc_valid_pubkey(key):
        return None, False
    # Non-blocking: this runs inline on the asyncio event loop from RX_LOG_DATA.
    # If a Flask route holds the lock, on_advert (which reads the same advert
    # record) will still apply the name when that advert push arrives.
    if not mc_connections_lock.acquire(blocking=False):
        return None, False
    try:
        state = mc_connections.get(config_id)
        if not state:
            return None, False
        contacts = state.setdefault("contacts", {})
        live = state.setdefault("live_contacts", {})
        matched = None
        for bucket in (contacts, live):
            if key in bucket:
                matched = key
                break
            for k in bucket:
                if str(k).lower() == key:
                    matched = k
                    break
            if matched is not None:
                break
        if matched is None:
            return None, False
        existing = contacts.get(matched) or live.get(matched)
        if existing is None:
            return None, False
        changed = _mc_apply_advert_name(existing, name, ts)
        existing.setdefault("public_key", matched)
        if changed:
            contacts[matched] = existing
            if matched in live:
                live[matched] = dict(existing)
        return dict(existing), changed
    finally:
        mc_connections_lock.release()


def _mc_push_contact_update(config_id, radio_name, pubkey, contact):
    """Push an updated known contact as mc_node (no advert/activity-log marker).

    Used when the RX-log advert name corrected a contact after the sparse
    ADVERTISEMENT push had already gone out with the old name.
    """
    contact = contact or {}
    _push_mc_node({
        "type":              "mc_node",
        "radio_id":          config_id,
        "radio_name":        radio_name,
        "id":                pubkey[:12],
        "full_key":          pubkey,
        "long_name":         contact.get("adv_name", pubkey[:8]),
        "short_name":        (contact.get("adv_name") or "?")[:4].upper(),
        "latitude":          contact.get("adv_lat") or None,
        "longitude":         contact.get("adv_lon") or None,
        "last_heard_ts":     int(time.time()),
        "out_path_len":      contact.get("out_path_len", -1),
        "out_path":          contact.get("out_path", ""),
        "out_path_hash_mode": contact.get("out_path_hash_mode"),
        "out_path_hash_size": contact.get("out_path_hash_size"),
        "path_manual":       bool(contact.get("path_manual", False)),
        "always_flood":      bool(contact.get("always_flood", False)),
        "contact_type":      contact.get("type", 0),
        "network":           "mc",
    })


def _rx_sender_prefix(entry):
    for key in ("pubkey_pre", "pubkey_prefix", "sender_pubkey_pre", "source_pubkey_pre", "from_pubkey_pre"):
        value = entry.get(key)
        if value:
            return str(value)
    return ""


# Packet-type vocabulary, taken FROM THE LIBRARY rather than from the protocol
# docs. The two disagree — the docs say TXT_MSG and TRANSPORT_FLOOD, the library
# emits TEXT_MSG and TC_FLOOD — and it is the library's strings that get stored
# in passive_obs.payload_type / route_type. A filter built from the doc names
# matches nothing. Sourcing them here means the UI can never drift from what is
# actually in the rows.
try:
    from meshcore.meshcore_parser import (
        PAYLOAD_TYPENAMES as _MC_PAYLOAD_TYPENAMES,
        ROUTE_TYPENAMES as _MC_ROUTE_TYPENAMES,
    )
except ImportError:  # pragma: no cover - depends on the installed meshcore build
    log.warning("[MC] meshcore typename tables unavailable; using a local copy that may drift")
    _MC_PAYLOAD_TYPENAMES = ["REQ", "RESPONSE", "TEXT_MSG", "ACK", "ADVERT", "GRP_TXT",
                             "GRP_DATA", "ANON_REQ", "PATH", "TRACE", "MULTIPART", "CONTROL"]
    _MC_ROUTE_TYPENAMES = ["TC_FLOOD", "FLOOD", "DIRECT", "TC_DIRECT"]

# "UNK" is what the parser stores for a type outside its table (e.g. 0x0F), so it
# is a real value in the data and must be selectable.
MC_PAYLOAD_TYPE_NAMES = list(_MC_PAYLOAD_TYPENAMES) + ["UNK"]
MC_ROUTE_TYPE_NAMES = list(_MC_ROUTE_TYPENAMES) + ["UNK"]

RX_OBS_SENTINEL = "rx:unknown"   # overheard packet that arrived with an empty path
RX_OBS_MAX_AGE_S = 24 * 3600     # keep one day of overheard traffic for the flow view
RX_OBS_MAX_ROWS = 20000          # hard ceiling so a busy mesh cannot grow the DB unbounded
RX_OBS_FLUSH_INTERVAL_S = 5      # worst-case age of a buffered observation
RX_OBS_FLUSH_THRESHOLD = 100     # wake the flusher early once this many are queued
RX_OBS_BUFFER_MAX = 5000         # drop oldest beyond this rather than grow without bound
RX_OBS_MAX_FLUSH_ATTEMPTS = 3    # retries for a batch before its rows are discarded
RX_OBS_EXIT_FLUSH_TIMEOUT_S = 3  # never let the exit flush block a restart on a DB lock

# Overheard observations are buffered and written by a background thread.
#
# WHY: event handlers are invoked INLINE on the asyncio loop (meshcore
# events.py calls sync subscribers directly inside _process_events), so any
# blocking work in on_rx_log_data stalls the event queue — and a stalled loop
# can overflow the OS serial buffer and drop incoming packets, the same hazard
# _touch_contact_seen documents. A per-message sync write is tolerable; one per
# overheard PACKET is not, because sqlite's busy_timeout can park a writer for
# up to 30 s behind a Flask-initiated write to the same file.
#
# TRADE-OFF: up to RX_OBS_FLUSH_INTERVAL_S of buffered observations are lost if
# the process dies uncleanly. Accepted deliberately — this is passive telemetry
# with 24 h retention, not message data. A clean exit flushes via atexit.
_rx_obs_buffer = {}          # config_id -> deque of pending rows, capped PER RADIO
_rx_obs_buffer_lock = threading.Lock()
_rx_obs_wake = threading.Event()
_rx_obs_flusher = None
_rx_obs_dropped = 0


def _build_prefix_latlon_index(config_id, key_lengths):
    """Prefix -> [coords] for one radio, built ONCE per flush batch.

    get_mc_contact_archive() deep-copies every contact under a lock, so calling
    it per packet costs O(contacts) on the hot path — measured at 1.4 ms/packet
    with a 200-contact archive, i.e. worse than the DB write this buffering was
    introduced to move off the loop thread. Resolution therefore happens here,
    on the flusher thread, once per batch instead of once per row.
    """
    index = {}
    lengths = {int(n) for n in key_lengths if n}
    if not lengths:
        return index
    for pubkey, contact in (get_mc_contact_archive(config_id) or {}).items():
        lat = contact.get("adv_lat") or contact.get("latitude")
        lon = contact.get("adv_lon") or contact.get("longitude")
        if lat is None or lon is None:
            continue
        try:
            point = (float(lat), float(lon))
        except (TypeError, ValueError):
            continue
        pk = str(pubkey).lower()
        for length in lengths:
            index.setdefault(pk[:length], []).append(point)
    return index


def _latlon_from_index(index, key):
    """Unique-match lookup — an ambiguous prefix resolves to nothing, never a guess."""
    hits = index.get(str(key or "").lower())
    if hits and len(hits) == 1:
        return hits[0]
    return None, None


def _rx_obs_pending_locked():
    """Total buffered rows across radios. Caller holds _rx_obs_buffer_lock."""
    return sum(len(q) for q in _rx_obs_buffer.values())


def _queue_rx_obs(config_id, row):
    """Append one observation to the write buffer. Must stay O(1) and lock-brief.

    The cap is PER RADIO: on a shared budget a chatty repeater would evict a
    quiet radio's queued observations before they were ever written, silently
    emptying that radio's timeline. deque(maxlen=) makes the eviction O(1) and
    drops the oldest, which is the right end for a timeline.
    """
    global _rx_obs_dropped
    with _rx_obs_buffer_lock:
        queue = _rx_obs_buffer.get(config_id)
        if queue is None:
            queue = _rx_obs_buffer[config_id] = deque(maxlen=RX_OBS_BUFFER_MAX)
        was_full = len(queue) == queue.maxlen
        queue.append(row)
        if was_full:
            _rx_obs_dropped += 1
        should_wake = _rx_obs_pending_locked() >= RX_OBS_FLUSH_THRESHOLD
    if should_wake:
        _rx_obs_wake.set()


def _requeue_rx_obs(config_id, rows):
    """Put a failed batch back at the FRONT of the buffer, bounded by attempts.

    Without this a single transient sqlite error discards the batch, since the
    swap in flush_rx_obs has already removed it. Bounded so a persistently
    broken DB cannot recycle the same rows forever.
    """
    global _rx_obs_dropped
    keep = []
    for row in rows:
        attempts = int(row.get("_attempts") or 0) + 1
        if attempts <= RX_OBS_MAX_FLUSH_ATTEMPTS:
            row["_attempts"] = attempts
            keep.append(row)
    if not keep:
        return 0
    with _rx_obs_buffer_lock:
        queue = _rx_obs_buffer.get(config_id)
        if queue is None:
            queue = _rx_obs_buffer[config_id] = deque(maxlen=RX_OBS_BUFFER_MAX)
        # Put the retried rows back at the FRONT (they are the oldest), but only
        # while there is room. If the queue has filled with fresh traffic, the
        # rows already failing are the ones to give up on — never the new ones.
        room = queue.maxlen - len(queue)
        placed = keep[-room:] if room > 0 else []
        queue.extendleft(reversed(placed))
        _rx_obs_dropped += len(keep) - len(placed)
    return len(placed)


def flush_rx_obs():
    """Write every buffered observation. Called by the flusher thread and atexit."""
    global _rx_obs_dropped
    with _rx_obs_buffer_lock:
        by_radio = {cid: list(queue) for cid, queue in _rx_obs_buffer.items() if queue}
        if not by_radio:
            return 0
        _rx_obs_buffer.clear()
        dropped, _rx_obs_dropped = _rx_obs_dropped, 0

    if dropped:
        log.warning(f"[MC] rx obs buffer overflow — dropped {dropped} observation(s)")

    written = 0
    for config_id, rows in by_radio.items():
        try:
            # Coordinates are resolved here, not on the loop thread.
            index = _build_prefix_latlon_index(
                config_id, {len(str(r.get("pubkey_pre") or "")) for r in rows}
            )
            for r in rows:
                r["lat"], r["lon"] = _latlon_from_index(index, r.get("pubkey_pre"))
            written += save_passive_obs_bulk(
                config_id, rows,
                max_age_s=RX_OBS_MAX_AGE_S,
                max_rows_for_type=RX_OBS_MAX_ROWS,
            )
        except Exception as e:
            # Never let one radio's DB failure discard another's batch, and give
            # a transient error (a lock held by a Flask-initiated write) a few
            # chances before the rows are thrown away.
            retried = _requeue_rx_obs(config_id, rows)
            log.warning(
                f"[MC:{config_id}] rx obs flush failed for {len(rows)} row(s): {e} "
                f"— {retried} requeued, {len(rows) - retried} dropped"
            )
    return written


def _rx_obs_flush_loop():
    while True:
        _rx_obs_wake.wait(timeout=RX_OBS_FLUSH_INTERVAL_S)
        _rx_obs_wake.clear()
        try:
            flush_rx_obs()
        except Exception as e:
            log.warning(f"[MC] rx obs flusher error: {e}")


def _atexit_flush_rx_obs():
    """Flush on the way out, but never hold the process hostage.

    sqlite is opened with busy_timeout=30000, so an exit flush that collides
    with another writer could stall a restart for 30 s and look like a hang.
    Bound it: try in a daemon thread, give up after RX_OBS_EXIT_FLUSH_TIMEOUT_S
    and let the (already expendable) buffered rows go.
    """
    worker = threading.Thread(target=flush_rx_obs, name="mc-rx-obs-exit", daemon=True)
    worker.start()
    worker.join(timeout=RX_OBS_EXIT_FLUSH_TIMEOUT_S)
    if worker.is_alive():
        log.warning("[MC] rx obs exit flush timed out; dropping buffered observations")


def _ensure_rx_obs_flusher():
    global _rx_obs_flusher
    if _rx_obs_flusher is not None and _rx_obs_flusher.is_alive():
        return
    with _rx_obs_buffer_lock:
        if _rx_obs_flusher is not None and _rx_obs_flusher.is_alive():
            return
        _rx_obs_flusher = threading.Thread(
            target=_rx_obs_flush_loop, name="mc-rx-obs-flush", daemon=True
        )
        _rx_obs_flusher.start()
    atexit.register(_atexit_flush_rx_obs)


def _rx_obs_hops(entry):
    """Split an RX-log path field into per-hop hashes (hex string or list form)."""
    path = entry.get("path")
    if isinstance(path, list):
        hops = []
        for hop in path:
            hop_hash = hop.get("hash") if isinstance(hop, dict) else hop
            if hop_hash:
                hops.append(str(hop_hash).lower())
        return hops
    path_hex = re.sub(r"[^0-9a-fA-F]", "", str(path or "")).lower()
    if not path_hex:
        return []
    try:
        size = int(entry.get("path_hash_size") or 0)
    except (TypeError, ValueError):
        size = 0
    # The hop count is the more trustworthy of the two: the wire format stores
    # exactly path_len * hash_size bytes, so if a declared size disagrees with
    # what the buffer actually holds it is the declared size that is wrong.
    # Slicing on a wrong size mis-splits the path and files the observation
    # under a node that never touched the packet.
    try:
        hop_len = int(entry.get("path_len"))
    except (TypeError, ValueError):
        hop_len = 0
    if hop_len > 0 and len(path_hex) % (hop_len * 2) == 0:
        derived = len(path_hex) // (hop_len * 2)
        if 1 <= derived <= 3:
            size = derived
    size = max(1, min(3, size or 1))
    chars = size * 2
    return [path_hex[i:i + chars] for i in range(0, len(path_hex) - chars + 1, chars)]


def _rx_obs_timestamp(entry, now=None):
    """Observation time, falling back to now when the device's value is unusable.

    The row's ts drives 24 h retention, so a stale or bogus recv_time makes the
    observation vanish on insert with no trace. Anything outside a sane window
    around now is treated as unusable rather than trusted.
    """
    now = int(now if now is not None else time.time())
    try:
        ts = int(entry.get("recv_time"))
    except (TypeError, ValueError):
        return now
    if ts <= 0 or abs(now - ts) > RX_OBS_MAX_AGE_S:
        return now
    return ts


def _rx_obs_identity(entry):
    """Identity to file an overheard RX-log observation under.

    RX_LOG_DATA carries no sender pubkey and structurally cannot: an overheard
    packet's sender sits inside the ENCRYPTED payload, while only the header and
    the path hashes travel in the clear. Requiring a sender prefix here is what
    silently discarded every overheard packet until 2026-09-06.

    Under flood routing each repeater appends its own hash before retransmitting,
    so the LAST hop is the node we actually heard the packet from — which is what
    our rssi/snr measured. File the observation under that. The full path is
    stored alongside regardless, so if that assumption is ever disproved only the
    filing key is wrong, not the data.
    """
    sender = _rx_sender_prefix(entry)
    if sender:
        return sender
    hops = _rx_obs_hops(entry)
    if hops:
        return hops[-1]
    return RX_OBS_SENTINEL


def _payload_matches_subtype(payload_typename, subtype):
    if not payload_typename:
        return False
    name = str(payload_typename).upper()
    if subtype == "dm":
        return any(token in name for token in ("DM", "CONTACT", "DIRECT", "PRIV", "TEXT_MSG"))
    if subtype == "channel":
        return any(token in name for token in ("CHAN", "CHANNEL", "BROADCAST", "GRP_TXT", "GRP_DATA", "TXT", "MSG", "TEXT"))
    return False


def _mc_path_len_from_hex(path, path_hash_size):
    if not path:
        return None
    try:
        size = int(path_hash_size)
    except (TypeError, ValueError):
        return None
    if size <= 0:
        return None
    return max(0, len(str(path)) // (size * 2))


def _mc_path_hash_size_from_msg(msg, rx=None):
    for source in (rx or {}, msg or {}):
        value = source.get("path_hash_size")
        if value is not None:
            try:
                size = int(value)
                if size > 0:
                    return size
            except (TypeError, ValueError):
                pass
    for source in (rx or {}, msg or {}):
        mode = source.get("path_hash_mode")
        if mode is not None:
            try:
                mode = int(mode)
                if mode >= 0:
                    return mode + 1
            except (TypeError, ValueError):
                pass
    return None


def _mc_message_path_fields(msg, rx=None):
    msg = msg or {}
    rx = rx or {}
    if rx.get("path"):
        rx_size = _mc_path_hash_size_from_msg(msg, rx)
        rx_len = rx.get("path_len")
        if rx_len in (None, -1, 255):
            rx_len = _mc_path_len_from_hex(rx.get("path"), rx_size)
        return {
            "path": rx.get("path"),
            "path_len": rx_len,
            "path_hash_mode": (rx_size - 1) if rx_size else msg.get("path_hash_mode"),
            "path_hash_size": rx_size,
        }
    if msg.get("path"):
        msg_size = _mc_path_hash_size_from_msg(msg, None)
        msg_len = msg.get("path_len")
        if msg_len in (None, -1, 255):
            msg_len = _mc_path_len_from_hex(msg.get("path"), msg_size)
        return {
            "path": msg.get("path"),
            "path_len": msg_len,
            "path_hash_mode": msg.get("path_hash_mode"),
            "path_hash_size": msg_size,
        }
    return {
        "path": None,
        "path_len": msg.get("path_len", rx.get("path_len")),
        "path_hash_mode": msg.get("path_hash_mode"),
        "path_hash_size": _mc_path_hash_size_from_msg(msg, rx),
    }


def _rx_packet_identity(rx):
    """Stable identity of a received packet's PAYLOAD (never its path).

    Copies of one packet heard over different paths carry identical payload
    bytes; only the path header differs. The meshcore RX-log parser stores
    pkt_payload (bytes after header/path) and pkt_hash (4-byte hash of it);
    GRP_TXT also exposes chan_hash/cipher_mac/crypted. Any of these proves two
    RX entries are copies of the same packet. None = no payload evidence.
    """
    if not rx:
        return None
    payload = rx.get("pkt_payload")
    if payload:
        if isinstance(payload, (bytes, bytearray, memoryview)):
            raw = bytes(payload)
            if raw:
                return "payload:" + hashlib.sha256(raw).hexdigest()
        else:
            text = str(payload).strip().lower()
            if text and len(text) % 2 == 0 and re.fullmatch(r"[0-9a-f]+", text):
                return "payload:" + hashlib.sha256(bytes.fromhex(text)).hexdigest()
    pkt_hash = rx.get("pkt_hash")
    if pkt_hash not in (None, "", 0, "0"):
        return "pkthash:" + str(pkt_hash)
    crypted = str(rx.get("crypted") or "").strip().lower()
    if crypted:
        mac = str(rx.get("cipher_mac") or "").strip().lower()
        chan = str(rx.get("chan_hash") or "").strip().lower()
        return f"grp:{chan}:{mac}:{crypted}"
    return None


def _rx_copy_from_entry(msg, rx):
    if not rx:
        return None
    fields = _mc_message_path_fields(msg or {}, rx)
    return {
        "path": fields.get("path"),
        "path_len": fields.get("path_len"),
        "path_hash_mode": fields.get("path_hash_mode"),
        "path_hash_size": fields.get("path_hash_size"),
        "route_type": rx.get("route_typename"),
        "rx_rssi": rx.get("rssi"),
        "rx_snr": rx.get("snr"),
        "payload_type": rx.get("payload_typename"),
        "first_seen": rx.get("stored_at", time.time()),
        "pkt_identity": _rx_packet_identity(rx),
    }


def _mc_bot_rx_fields(msg, rx):
    """Scope fields the bot needs, from the decoded message or its RX log.

    CHANNEL_MSG_RECV / CONTACT_MSG_RECV carry no route type or transport code;
    only the correlated RX_LOG_DATA entry does (route_typename/route_type,
    transport_code, payload_type, pkt_payload). Missing evidence stays None so
    the bot shows nothing instead of guessing a scope.
    """
    msg = msg or {}
    rx = rx or {}
    route = msg.get("route_typename")
    if route is None:
        route = msg.get("route_type")
    if route is None:
        route = rx.get("route_typename")
    if route is None:
        route = rx.get("route_type")
    return {
        "route_type": route,
        "transport_code": msg.get("transport_code") or rx.get("transport_code"),
        "payload_type": (msg.get("payload_type") if msg.get("payload_type") is not None
                         else rx.get("payload_type")),
        "pkt_payload": (msg.get("pkt_payload") if msg.get("pkt_payload") is not None
                        else rx.get("pkt_payload")),
    }


# A relayed channel packet's RX log and its decoded message should reach us
# within a beat of each other. 3.0 s is the same "close enough to be the same
# reception" bound _enrich_recent_message_from_rx already refuses to cross when
# it attaches late copies, so we reuse it instead of inventing a second window.
RX_CONFIDENCE_TIGHT_S = 3.0


def _mc_channel_hash_from_secret(secret):
    """channel_hash = SHA256(channel_secret)[:2] — the protocol's derivation.

    meshcore's reader derives CHANNEL_INFO's channel_hash exactly this way, and
    the parser compares that value against the first byte of a GRP_TXT payload.
    """
    if isinstance(secret, str):
        try:
            secret = bytes.fromhex(secret)
        except ValueError:
            return ""
    if not isinstance(secret, (bytes, bytearray)) or not secret:
        return ""
    return hashlib.sha256(bytes(secret)).hexdigest()[0:2].lower()


def _remember_mc_channel_hashes(config_id, channels):
    """Cache channel_idx -> channel hash for a radio, from a device channel read.

    A CHANNEL_MSG_RECV event carries only channel_idx, so without this cache the
    app cannot know which channel hash a decoded message should match.
    """
    if not config_id:
        return
    cache = _mc_channel_hashes.setdefault(config_id, {})
    names = _mc_channel_names.setdefault(config_id, {})
    secrets = _mc_channel_secrets.setdefault(config_id, {})
    for ch in channels or []:
        try:
            idx = int(ch.get("channel_idx"))
        except (TypeError, ValueError, AttributeError):
            continue
        secret = ch.get("channel_secret")
        if isinstance(secret, str):
            try:
                secret = bytes.fromhex(secret)
            except ValueError:
                secret = None
        if isinstance(secret, (bytes, bytearray)) and len(secret) == 16:
            secrets[idx] = bytes(secret)
        value = str(ch.get("channel_hash") or "").lower()
        if len(value) != 2:
            value = _mc_channel_hash_from_secret(secret)
        if value:
            cache[idx] = value
        channel_name = str(ch.get("channel_name") or "").strip()
        if channel_name:
            names[idx] = channel_name


def _forget_mc_channel(config_id, channel_idx):
    """Drop one channel's cached hash/name/secret after it was cleared."""
    try:
        idx = int(channel_idx)
    except (TypeError, ValueError):
        return
    for cache in (_mc_channel_hashes, _mc_channel_names, _mc_channel_secrets):
        per = cache.get(config_id)
        if per is not None:
            per.pop(idx, None)


def _mc_channel_secret_for(config_id, channel_idx):
    """The 16-byte channel secret from the last verified channel read, or None."""
    if config_id is None or channel_idx is None:
        return None
    try:
        idx = int(channel_idx)
    except (TypeError, ValueError):
        return None
    secret = _mc_channel_secrets.get(config_id, {}).get(idx)
    return bytes(secret) if isinstance(secret, (bytes, bytearray)) and len(secret) == 16 else None


def _mc_self_node_name(config_id):
    """The radio's own node name from SELF_INFO — what its firmware puts before
    every channel message on air as \"Name: text\"."""
    if not config_id:
        return ""
    with mc_connections_lock:
        info = (mc_connections.get(config_id, {}) or {}).get("node_info") or {}
        name = info.get("name")
    return str(name or "")


def _mc_channel_wire_text(sender_name, text):
    """The exact plaintext body MeshCore firmware builds for a channel send.

    BaseChatMesh::sendGroupMessage prefixes the node's own name and ': ' before
    the user text (MeshCore companion firmware); incoming channel messages show
    the same \"Name: text\" form. Empty name = not provable, so no wire text.
    """
    name = str(sender_name or "")
    if not name:
        return ""
    return f"{name}: {text or ''}"


def _mc_channel_hash_for(config_id, channel_idx):
    if config_id is None or channel_idx is None:
        return ""
    try:
        idx = int(channel_idx)
    except (TypeError, ValueError):
        return ""
    return _mc_channel_hashes.get(config_id, {}).get(idx, "")


def _mc_channel_name_for(config_id, channel_idx):
    """Channel display name for a decoded MC message, '' when not read yet."""
    if config_id is None or channel_idx is None:
        return ""
    try:
        idx = int(channel_idx)
    except (TypeError, ValueError):
        return ""
    return _mc_channel_names.get(config_id, {}).get(idx, "")


def _rx_channel_hash_matches(msg, rx):
    """Does the RX packet's channel hash match the channel the message decoded on?

    The first byte of a GRP_TXT payload is the channel hash; the parser stores it
    as rx["chan_hash"]. A missing hash on either side is NOT a match.
    """
    rx_hash = str(rx.get("chan_hash") or "").lower()
    msg_hash = str(msg.get("channel_hash") or "").lower()
    return bool(rx_hash) and bool(msg_hash) and rx_hash == msg_hash


def _rx_in_tight_window(rx, now_ts, window_s=RX_CONFIDENCE_TIGHT_S):
    """Was the RX log stored within window_s before the message was decoded?"""
    if now_ts is None:
        return False
    try:
        stored = float(rx.get("stored_at"))
    except (TypeError, ValueError):
        return False
    age = float(now_ts) - stored
    return 0.0 <= age <= float(window_s)


def _rx_correlation_confidence(msg, rx, late=False, now_ts=None):
    msg = msg or {}
    rx = rx or {}
    subtype = msg.get("subtype") or ""
    msg_sender = str(msg.get("pubkey_pre") or msg.get("pubkey_prefix") or msg.get("from_id") or "")
    if subtype == "dm" and msg_sender and msg_sender != "?":
        if late:
            return "medium"
        return "high"
    if subtype == "channel" and _payload_matches_subtype(rx.get("payload_typename"), "channel"):
        # Channel packets arrive encrypted: the RX record carries none of
        # sender/timestamp/text, so the only identity evidence available is the
        # channel hash (first byte of the GRP_TXT payload) plus the timing window.
        # A direct (0-hop) reception is the MOST certain case, so it uses this
        # same evidence instead of a blanket "medium" (EST-86).
        hash_match = _rx_channel_hash_matches(msg, rx)
        tight = _rx_in_tight_window(rx, now_ts)
        if hash_match and tight:
            confidence = "high"
        elif hash_match or tight:
            confidence = "medium"
        else:
            confidence = "low"
        if late and confidence == "high":
            confidence = "medium"  # attached after delivery: never fully "confirmed"
        return confidence
    score = 0
    reasons = []
    rx_sender = _rx_sender_prefix(rx)
    if rx_sender and msg_sender and msg_sender != "?" and rx_sender.startswith(msg_sender[:12]):
        score += 3
        reasons.append("sender")
    msg_ts = msg.get("sender_timestamp") or msg.get("time") or msg.get("ts")
    if msg_ts is not None and rx.get("sender_timestamp") == msg_ts:
        score += 3
        reasons.append("timestamp")
    msg_text = str(msg.get("text") or "")
    if msg_text and rx.get("message") and str(rx.get("message")) == msg_text:
        score += 3
        reasons.append("text")
    if _payload_matches_subtype(rx.get("payload_typename"), msg.get("subtype") or ""):
        score += 1
        reasons.append("payload")
    if late:
        score = min(score, 2)
        reasons.append("late")
    if score >= 5:
        return "high"
    if score >= 2:
        return "medium"
    return "medium" if late else "low"


def _rx_copy_key(copy):
    return (
        str(copy.get("path") or ""),
        str(copy.get("path_len")),
        str(copy.get("path_hash_size")),
        str(copy.get("route_type") or ""),
        str(copy.get("rx_rssi")),
        str(copy.get("rx_snr")),
    )


def _dedup_rx_copies(copies):
    out = []
    seen = set()
    for dup in copies or []:
        if not dup:
            continue
        key = _rx_copy_key(dup)
        if key in seen:
            continue
        seen.add(key)
        out.append(dup)
    return out


def _copy_path_len_rank(copy):
    value = copy.get("path_len")
    try:
        value = int(value)
    except (TypeError, ValueError):
        return 9999
    if value < 0 or value == 255:
        return 9999
    return value


def _copy_rssi_rank(copy):
    value = copy.get("rx_rssi")
    try:
        return float(value)
    except (TypeError, ValueError):
        return -9999.0


def _copy_first_seen_rank(copy):
    """Earliest-seen rank. Missing/unparseable is treated as 0.0 (oldest), the
    same as the old `or 0` — but it must never raise on a malformed timestamp
    out of the live message path (EST-85 sweep)."""
    try:
        return float(copy.get("first_seen") or 0)
    except (TypeError, ValueError):
        return 0.0


def _copy_confidence_rank(copy):
    """Confidence first (OM-P): high < medium < low/none."""
    value = str((copy or {}).get("confidence") or "").strip().lower()
    if value == "high":
        return 0
    if value == "medium":
        return 1
    return 2


def _is_flood_route(route):
    return "FLOOD" in str(route or "").upper()


def _flood_paths_consistent(hops_a, hops_b):
    """Two copies of one flooded packet share the sender-side prefix.

    Copies of one flood packet either start at the same first hop or one path
    is a prefix of the other (an empty path is the direct copy). A 1-hop path
    through a local repeater while a high copy ran through 4 hops is not that.
    """
    a = list(hops_a or [])
    b = list(hops_b or [])
    if not a or not b:
        return True
    if a[0] == b[0]:
        return True
    short, long_path = (a, b) if len(a) <= len(b) else (b, a)
    return long_path[:len(short)] == short


def _rx_copy_attachment_check(candidate, existing_copies):
    """Should `candidate` be attached to the message's existing RX copies?

    Returns (attach_ok, payload_proven).
    * Payload/hash data on both sides: equal -> proven same packet (high);
      unequal -> provably another packet, refused.
    * Without payload data, a FLOOD copy must be path-consistent with a
      high-confidence copy of the same message. Genuine alternate routes (same
      first hop, different later hops) stay attached.
    """
    existing = [c for c in (existing_copies or []) if c]
    if not candidate:
        return False, False
    cand_id = candidate.get("pkt_identity")
    other_ids = [c.get("pkt_identity") for c in existing if c.get("pkt_identity")]
    if cand_id and other_ids:
        if any(other_id != cand_id for other_id in other_ids):
            return False, False
        return True, True
    if _is_flood_route(candidate.get("route_type")):
        high = [c for c in existing
                if str(c.get("confidence") or "").strip().lower() == "high"]
        if high:
            cand_hops = _rx_obs_hops(candidate)
            if not any(_flood_paths_consistent(cand_hops, _rx_obs_hops(h)) for h in high):
                return False, False
    return True, False


def _best_rx_copy(copies):
    copies = list(copies or [])
    if not copies:
        return None
    return sorted(copies, key=lambda c: (
        _copy_confidence_rank(c),
        _copy_path_len_rank(c),
        -_copy_rssi_rank(c),
        _copy_first_seen_rank(c),
    ))[0]


def _apply_rx_copies_to_message(msg, copies):
    copies = _dedup_rx_copies(copies)
    msg["rx_copies"] = sorted(copies, key=lambda c: (_copy_first_seen_rank(c), _copy_path_len_rank(c)))
    primary = _best_rx_copy(copies)
    if not primary:
        return msg
    msg["route_type"] = primary.get("route_type") or msg.get("route_type")
    msg["path"] = primary.get("path")
    msg["path_len"] = primary.get("path_len")
    msg["path_hash_mode"] = primary.get("path_hash_mode")
    msg["path_hash_size"] = primary.get("path_hash_size")
    msg["rx_rssi"] = primary.get("rx_rssi")
    msg["rx_snr"] = primary.get("rx_snr")
    # The badge must describe the copy whose PATH is shown above, not the worst
    # (or best) of every copy. _best_rx_copy() above is exactly that copy.
    primary_confidence = primary.get("confidence")
    if primary_confidence:
        msg["rx_confidence"] = primary_confidence
    return msg


def _remember_recent_message(config_id, msg):
    entries = _mc_recent_messages.setdefault(config_id, [])
    entries.append({"stored_at": time.time(), "message": msg})
    cutoff = time.time() - 45.0
    entries[:] = [e for e in entries if e.get("stored_at", 0) >= cutoff][-30:]


def _enrich_recent_message_from_rx(config_id, rx, name):
    """Attach late duplicate RX logs to one already-delivered message when unambiguous.

    MeshCore channel RX_LOG_DATA often lacks sender/text. To avoid false path
    aggregation on busy channels, only attach anonymous late copies when exactly
    one recent delivered message of the same subtype is close enough in time.
    """
    payload = rx.get("payload_typename")
    if payload in ("ADVERT", "REQ") or not payload:
        return
    subtype = "dm" if _payload_matches_subtype(payload, "dm") else "channel" if _payload_matches_subtype(payload, "channel") else None
    if not subtype:
        return
    now_ts = time.time()
    candidates = []
    for entry in _mc_recent_messages.get(config_id, []):
        msg = entry.get("message") or {}
        age = now_ts - float(entry.get("stored_at", now_ts) or now_ts)
        if age < 0 or age > 3.0:
            continue
        if msg.get("sent") or msg.get("subtype") != subtype:
            continue
        rx_sender = _rx_sender_prefix(rx)
        if rx_sender and msg.get("from_id") not in (None, "?") and not rx_sender.startswith(str(msg.get("from_id"))[:12]):
            continue
        candidates.append(msg)
    if len(candidates) != 1:
        return
    msg = candidates[0]
    copy = _rx_copy_from_entry(msg, rx)
    if not copy:
        return
    existing_copies = list(msg.get("rx_copies") or [])
    attach_ok, payload_proven = _rx_copy_attachment_check(copy, existing_copies)
    if not attach_ok:
        log.info(
            "[MC:%s] Ignored RX copy for message %s: payload/path belongs to another packet (path_len=%s)",
            name, msg.get("id"), copy.get("path_len"),
        )
        return
    chan_idx = msg.get("channel_idx")
    if chan_idx is None:
        chan_idx = msg.get("channel")  # stored sse_msg uses "channel" for the idx
    chan_hash = _mc_channel_hash_for(config_id, chan_idx)
    if payload_proven:
        # Identical payload bytes/hash on both copies: this IS the same packet
        # over another path, so the correlation is proven, not a timing guess.
        copy["confidence"] = "high"
    else:
        copy["confidence"] = _rx_correlation_confidence(
            {**msg, "channel_hash": chan_hash}, rx, late=True, now_ts=now_ts
        )
    old_key = (
        msg.get("path"), msg.get("path_len"), msg.get("path_hash_size"),
        msg.get("rx_rssi"), msg.get("rx_snr"), msg.get("rx_confidence"), len(msg.get("rx_copies") or []),
    )
    _apply_rx_copies_to_message(msg, list(msg.get("rx_copies") or []) + [copy])
    new_key = (
        msg.get("path"), msg.get("path_len"), msg.get("path_hash_size"),
        msg.get("rx_rssi"), msg.get("rx_snr"), msg.get("rx_confidence"), len(msg.get("rx_copies") or []),
    )
    if new_key == old_key:
        return
    update_mc_message_rx(config_id, msg)
    push_to_sse(msg)
    log.info(
        "[MC:%s] Enriched message %s with %d RX copies; primary path_len=%s rssi=%s",
        name, msg.get("id"), len(msg.get("rx_copies") or []), msg.get("path_len"), msg.get("rx_rssi")
    )


def _mc_grp_txt_plaintext(rx, secret):
    """Authenticate + decrypt one RX_LOG_DATA GRP_TXT payload with a channel secret.

    The channel packet layout is the one the library's parser reads for known
    channels: chan_hash(1) + MAC(2) + AES-ECB(secret, timestamp(4 LE) + flags(1)
    + "Name: text" zero-padded to 16 bytes). The MAC is HMAC-SHA256(secret,
    ciphertext)[:2]. It is checked BEFORE decrypting; any missing or malformed
    field returns None (never a guess). Returns timestamp/flags/text or None.
    """
    if not rx or not isinstance(secret, (bytes, bytearray)) or len(secret) != 16:
        return None
    if str(rx.get("payload_typename") or "").upper() != "GRP_TXT":
        return None
    try:
        ciphertext = bytes.fromhex(str(rx.get("crypted") or ""))
    except (TypeError, ValueError):
        return None
    if not ciphertext or len(ciphertext) % 16 != 0:
        return None
    mac_hex = str(rx.get("cipher_mac") or "").lower()
    if len(mac_hex) != 4:
        return None
    expected_mac = hmac.new(bytes(secret), ciphertext, hashlib.sha256).digest()[:2].hex()
    if not hmac.compare_digest(mac_hex, expected_mac):
        return None
    try:
        plain = AES.new(bytes(secret), AES.MODE_ECB).decrypt(ciphertext)
    except Exception:
        return None
    if len(plain) < 5:
        return None
    timestamp = int.from_bytes(plain[0:4], "little", signed=False)
    flags = plain[4]
    try:
        text = plain[5:].rstrip(b"\x00").decode("utf-8")
    except UnicodeDecodeError:
        return None
    return {
        "timestamp": timestamp,
        "txt_type": flags >> 2,
        "attempt": flags & 0x03,
        "text": text,
    }


def _mc_repeat_path_key(copy):
    """Identity of a repeat copy: the path it arrived through (a repeater heard
    twice is one repeat, even if its signal readings differ)."""
    copy = copy or {}
    return (
        str(copy.get("path") or "").lower(),
        str(copy.get("path_len")),
        str(copy.get("path_hash_size")),
    )


def _mc_dedup_repeat_copies(copies):
    out = []
    seen = set()
    for copy in copies or []:
        if not copy:
            continue
        key = _mc_repeat_path_key(copy)
        if key in seen:
            continue
        seen.add(key)
        out.append(copy)
    return out


def _mc_prune_sent_channel_watches(config_id, now=None):
    now = time.time() if now is None else float(now)
    watches = _mc_sent_channel_watches.get(config_id)
    if not watches:
        return
    cutoff = now - MC_HEARD_REPEAT_WINDOW_S
    watches[:] = [w for w in watches if float(w.get("sent_at") or 0) >= cutoff]
    if not watches:
        _mc_sent_channel_watches.pop(config_id, None)


def _mc_register_sent_channel_watch(config_id, msg, sender_name=None, secret=None, now=None):
    """Remember one successfully sent channel row for heard-repeat matching.

    Only a row whose on-air plaintext can be rebuilt exactly is watched: the
    radio's own SELF_INFO name, the channel's 16-byte secret (from a verified
    CHANNEL_INFO read) and the exact timestamp passed to the library send.
    Anything missing returns None — a repeat is never guessed.
    """
    if not config_id or not msg or not msg.get("id"):
        return None
    try:
        chan = int(msg.get("channel"))
        ts = int(msg.get("ts"))
    except (TypeError, ValueError):
        return None
    if secret is None:
        secret = _mc_channel_secret_for(config_id, chan)
    if isinstance(secret, str):
        try:
            secret = bytes.fromhex(secret)
        except ValueError:
            secret = None
    if not isinstance(secret, (bytes, bytearray)) or len(secret) != 16:
        return None
    name = _mc_self_node_name(config_id) if sender_name is None else sender_name
    wire_text = _mc_channel_wire_text(name, msg.get("text") or "")
    if not wire_text:
        return None
    now = time.time() if now is None else float(now)
    _mc_prune_sent_channel_watches(config_id, now)
    rec = {
        "id": msg["id"],
        "channel": chan,
        "channel_hash": _mc_channel_hash_from_secret(bytes(secret)),
        "secret": bytes(secret),
        "sender_name": name,
        "wire_text": wire_text,
        "ts": ts,
        "sent_at": now,
        "msg": dict(msg),
    }
    _mc_sent_channel_watches.setdefault(config_id, []).append(rec)
    return rec


def _mc_rx_matches_sent_channel(rec, rx, now=None):
    """True only when `rx` is provably the repeat of the watched channel send.

    Proof: payload is GRP_TXT, the packet's channel hash equals our channel's,
    it arrived inside the post-send window, its MAC authenticates with OUR
    channel secret, and the decrypted bytes are exactly our on-air timestamp
    plus "<our node name>: <text>". A foreign packet on the same channel fails
    at least the MAC/plaintext comparison.
    """
    if not rec or not rx:
        return False
    if str(rx.get("payload_typename") or "").upper() != "GRP_TXT":
        return False
    rx_hash = str(rx.get("chan_hash") or "").lower()
    if not rx_hash or rx_hash != str(rec.get("channel_hash") or "").lower():
        return False
    rx_time = rx.get("stored_at")
    if rx_time is None:
        rx_time = rx.get("recv_time")
    if rx_time is None:
        rx_time = time.time() if now is None else now
    try:
        rx_time = float(rx_time)
    except (TypeError, ValueError):
        return False
    sent_at = float(rec.get("sent_at") or 0)
    if rx_time < sent_at - MC_HEARD_REPEAT_GRACE_S:
        return False
    if rx_time > sent_at + MC_HEARD_REPEAT_WINDOW_S:
        return False
    plain = _mc_grp_txt_plaintext(rx, rec.get("secret"))
    if not plain:
        return False
    if plain.get("timestamp") != int(rec.get("ts") or 0):
        return False
    return plain.get("text") == rec.get("wire_text")


def _mc_handle_heard_repeat(config_id, rx, now=None, name=None):
    """Attribute one RX_LOG_DATA GRP_TXT to OUR sent channel row, when proven.

    Distinct repeat paths are counted once; the updated row (heard_count +
    rx_copies + primary path fields) is written back under the SAME row id and
    pushed over SSE. Returns the updated row dict when it changed, else None.
    """
    now = time.time() if now is None else float(now)
    _mc_prune_sent_channel_watches(config_id, now)
    watches = list(_mc_sent_channel_watches.get(config_id) or [])
    if not watches or not rx:
        return None
    updated = None
    for rec in watches:
        if not _mc_rx_matches_sent_channel(rec, rx, now=now):
            continue
        msg = rec.get("msg") or {}
        copy = _rx_copy_from_entry(msg, rx)
        if not copy:
            continue
        if not rx.get("path") and rx.get("path_len") is not None:
            # A direct copy has no path bytes; keep the RX's own hop count
            # instead of inheriting a previous copy's path_len from msg.
            copy["path"] = None
            copy["path_len"] = rx.get("path_len")
        copy["confidence"] = "high"
        copies = list(msg.get("rx_copies") or [])
        key = _mc_repeat_path_key(copy)
        if any(_mc_repeat_path_key(c) == key for c in copies):
            continue  # the same repeater/path heard again: still one repeat
        copies.append(copy)
        copies = _mc_dedup_repeat_copies(copies)
        _apply_rx_copies_to_message(msg, copies)
        msg["heard_count"] = len(_mc_dedup_repeat_copies(msg.get("rx_copies") or []))
        rec["msg"] = msg
        update_mc_message_rx(config_id, msg)
        push_to_sse(msg)
        updated = msg
        log.info(
            "[MC:%s] Heard repeat %d of sent channel message %s (path_len=%s rssi=%s)",
            name or config_id, msg["heard_count"], msg.get("id"),
            msg.get("path_len"), msg.get("rx_rssi"),
        )
    return updated


# ---------------------------------------------------------------------------
# DM ACKs and timeouts (S543 OM-Q)
# ---------------------------------------------------------------------------

def _mc_normalize_ack_code(code):
    """Lowercase 8-char hex ACK code from bytes or hex, or '' when invalid."""
    if isinstance(code, (bytes, bytearray)):
        raw = bytes(code)
        return raw.hex() if len(raw) == 4 else ""
    text = str(code or "").strip().lower()
    if text.startswith("0x"):
        text = text[2:]
    if len(text) != 8:
        return ""
    try:
        bytes.fromhex(text)
    except ValueError:
        return ""
    return text


def _mc_result_expected_ack(result):
    """The 4-byte expected_ack from a MSG_SENT Event, as lowercase hex."""
    payload = getattr(result, "payload", None)
    if isinstance(payload, dict) and payload.get("expected_ack") is not None:
        code = _mc_normalize_ack_code(payload.get("expected_ack"))
        if code:
            return code
    attributes = getattr(result, "attributes", None)
    if isinstance(attributes, dict):
        return _mc_normalize_ack_code(attributes.get("expected_ack"))
    return ""


def _mc_dm_ack_timeout_seconds(suggested_timeout_ms=None):
    """Clamp the radio's suggested_timeout (milliseconds) to sane seconds.

    Bounds: 5 s minimum, 60 s maximum; 15 s when the reply carries no usable
    value. The firmware computes it from airtime (MyMesh.cpp:888-895), so a
    real DM usually lands inside the bounds already.
    """
    try:
        ms = float(suggested_timeout_ms)
    except (TypeError, ValueError):
        return MC_DM_ACK_TIMEOUT_DEFAULT_S
    if ms <= 0:
        return MC_DM_ACK_TIMEOUT_DEFAULT_S
    return max(MC_DM_ACK_TIMEOUT_MIN_S, min(MC_DM_ACK_TIMEOUT_MAX_S, ms / 1000.0))


def _mc_result_suggested_timeout_s(result):
    payload = getattr(result, "payload", None)
    raw = payload.get("suggested_timeout") if isinstance(payload, dict) else None
    return _mc_dm_ack_timeout_seconds(raw)


def _mc_set_dm_row_status(config_id, msg, status):
    """Persist one DM row's new status and push it over SSE."""
    msg = dict(msg or {})
    if not config_id or not msg.get("id"):
        return None
    msg["status"] = status
    update_mc_message_status(config_id, msg["id"], status)
    push_to_sse(msg)
    return msg


def _mc_register_dm_ack_wait(config_id, msg, expected_ack, timeout_s=None, now=None):
    """Remember one sent DM row until its ACK or its timeout.

    Returns the wait record, or None when no usable expected_ack exists (the
    row then stays "sent": without a code an ACK can never be proven ours).
    """
    if not config_id or not msg or not msg.get("id"):
        return None
    ack = _mc_normalize_ack_code(expected_ack)
    if not ack or ack == "00000000":
        return None
    try:
        timeout = float(timeout_s) if timeout_s is not None else MC_DM_ACK_TIMEOUT_DEFAULT_S
    except (TypeError, ValueError):
        timeout = MC_DM_ACK_TIMEOUT_DEFAULT_S
    if timeout <= 0:
        timeout = MC_DM_ACK_TIMEOUT_DEFAULT_S
    timeout = max(MC_DM_ACK_TIMEOUT_MIN_S, min(MC_DM_ACK_TIMEOUT_MAX_S, timeout))
    now = time.time() if now is None else float(now)
    wait_msg = dict(msg)
    wait_msg["status"] = "sent"
    wait_msg.setdefault("ack_timeout_s", timeout)
    rec = {
        "id": wait_msg["id"],
        "expected_ack": ack,
        "timeout_s": timeout,
        "sent_at": now,
        "status": "sent",
        "msg": wait_msg,
    }
    with _mc_dm_ack_lock:
        _mc_dm_ack_waits.setdefault(config_id, []).append(rec)
    _ensure_mc_dm_ack_reaper()
    return rec


def _mc_handle_ack(config_id, code, now=None, name=None):
    """Match one EventType.ACK code to a waiting DM row on the SAME radio.

    Only an exact expected_ack match changes anything; a different code leaves
    every row and wait untouched. A match upgrades the row to "delivered"
    (archive + SSE), including a row already marked "not_confirmed" — as long
    as it is still inside the late-ACK window.
    """
    ack = _mc_normalize_ack_code(code)
    if not config_id or not ack:
        return None
    now = time.time() if now is None else float(now)
    matched = []
    with _mc_dm_ack_lock:
        waits = list(_mc_dm_ack_waits.get(config_id) or [])
        if not waits:
            return None
        keep = []
        for rec in waits:
            if rec.get("expected_ack") != ack:
                keep.append(rec)
                continue
            if rec.get("status") == "delivered":
                continue
            deadline = float(rec.get("sent_at") or 0) + float(rec.get("timeout_s") or 0)
            if rec.get("status") == "not_confirmed" and now > deadline + MC_DM_LATE_ACK_WINDOW_S:
                continue  # late-ACK window expired: drop, do not claim delivery
            msg = dict(rec.get("msg") or {})
            msg["status"] = "delivered"
            rec["msg"] = msg
            rec["status"] = "delivered"
            rec["delivered_at"] = now
            matched.append(rec)
        if keep:
            _mc_dm_ack_waits[config_id] = keep
        else:
            _mc_dm_ack_waits.pop(config_id, None)
    updated = None
    for rec in matched:
        updated = _mc_set_dm_row_status(config_id, rec["msg"], "delivered") or updated
        trip = max(0.0, now - float(rec.get("sent_at") or now))
        log.info(
            "[MC:%s] DM %s acknowledged (%s) after %.1fs",
            name or config_id, rec.get("id"), ack, trip,
        )
    return updated


def _mc_check_dm_ack_timeouts(config_id=None, now=None, name=None):
    """Mark overdue "sent" DM rows "not_confirmed"; expire old late waits.

    The row is persisted as not_confirmed and pushed; the wait is kept so a
    late ACK can still upgrade it to delivered (MC_DM_LATE_ACK_WINDOW_S).
    """
    now = time.time() if now is None else float(now)
    changed = []
    with _mc_dm_ack_lock:
        ids = [config_id] if config_id is not None else list(_mc_dm_ack_waits.keys())
        for rid in ids:
            waits = _mc_dm_ack_waits.get(rid)
            if not waits:
                continue
            keep = []
            for rec in waits:
                status = rec.get("status")
                if status == "delivered":
                    continue
                sent_at = float(rec.get("sent_at") or 0)
                timeout_s = float(rec.get("timeout_s") or MC_DM_ACK_TIMEOUT_DEFAULT_S)
                deadline = sent_at + timeout_s
                if status == "sent" and now >= deadline:
                    msg = dict(rec.get("msg") or {})
                    msg["status"] = "not_confirmed"
                    rec["msg"] = msg
                    rec["status"] = "not_confirmed"
                    rec["not_confirmed_at"] = now
                    changed.append((rid, rec))
                if rec.get("status") == "not_confirmed" and now > deadline + MC_DM_LATE_ACK_WINDOW_S:
                    continue
                keep.append(rec)
            if keep:
                _mc_dm_ack_waits[rid] = keep
            else:
                _mc_dm_ack_waits.pop(rid, None)
    updated = []
    for rid, rec in changed:
        msg = _mc_set_dm_row_status(rid, rec["msg"], "not_confirmed")
        if msg:
            updated.append(msg)
        log.info(
            "[MC:%s] DM %s not confirmed after %.1fs (no ACK)",
            name or rid, rec.get("id"), rec.get("timeout_s"),
        )
    return updated


def _mc_dm_ack_reaper_loop():
    while True:
        try:
            _mc_check_dm_ack_timeouts()
        except Exception as e:
            log.warning(f"[MC] DM ACK timeout sweep failed: {e}")
        _mc_dm_ack_reaper_wake.wait(1.0)
        _mc_dm_ack_reaper_wake.clear()


def _ensure_mc_dm_ack_reaper():
    global _mc_dm_ack_reaper
    if _mc_dm_ack_reaper is not None and _mc_dm_ack_reaper.is_alive():
        return
    _mc_dm_ack_reaper = threading.Thread(
        target=_mc_dm_ack_reaper_loop, name="mc-dm-ack-reaper", daemon=True
    )
    _mc_dm_ack_reaper.start()


def _merge_mc_contact_records(old_contact, new_contact):
    old_key, old_clean = _mc_sanitize_contact("", old_contact or {})
    new_key, new_clean = _mc_sanitize_contact("", new_contact or {})
    merged = _mc_copy_contact(old_clean)

    old_name = _mc_advert_display_name(old_clean.get("adv_name"))
    new_name = _mc_advert_display_name(new_clean.get("adv_name"))
    old_ver = _mc_adv_name_version(old_clean)
    new_ver = _mc_adv_name_version(new_clean)
    old_ts = old_ver or _mc_advert_ts(old_clean.get("last_advert"))
    new_ts = new_ver or _mc_advert_ts(new_clean.get("last_advert"))
    keep_old_name = False
    if old_name and new_name:
        if old_ver:
            # OM already accepted an advert name at old_ver. Only an explicitly
            # versioned, strictly newer advert may replace it; a radio contact
            # poll/archive copy without adv_name_ts must not revert it.
            if not new_ver or new_ver <= old_ver:
                keep_old_name = True
        elif old_ts and new_ver and new_ver <= old_ts:
            keep_old_name = True
        elif old_ts and new_ts and new_ts <= old_ts:
            keep_old_name = True

    for key, value in dict(new_clean or {}).items():
        if value not in (None, "", [], {}):
            if key in ("adv_name", "adv_name_ts"):
                continue  # merged below with the newer-advert guard
            if key in ("adv_lat", "adv_lon"):
                other = new_clean.get("adv_lon" if key == "adv_lat" else "adv_lat")
                if not _mc_valid_coord(value, other):
                    continue
            if key == "type" and not _mc_valid_contact_type(value):
                continue
            merged[key] = copy.deepcopy(value)
    if keep_old_name:
        merged["adv_name"] = old_name
        version = old_ver or old_ts
        if version:
            merged["adv_name_ts"] = version
    elif new_name:
        merged["adv_name"] = new_name
        version = new_ver
        if not version and new_ts and new_ts > old_ts:
            # A radio record whose own advert timestamp advanced is accepted
            # as the advert's name, and versioned so an older record cannot
            # roll it back on the next merge.
            version = new_ts
        if not version:
            version = old_ver or old_ts
        if version:
            merged["adv_name_ts"] = version
        else:
            merged.pop("adv_name_ts", None)
    if new_key and _mc_valid_pubkey(new_key):
        merged["public_key"] = new_key
    elif old_key and _mc_valid_pubkey(old_key):
        merged["public_key"] = old_key
    return merged


def _dedup_mc_contacts(contacts):
    """Remove short-key stub entries that are a prefix of a full 64-char pubkey entry.

    _touch_contact_seen may create a stub under a short prefix (e.g. 12 chars) when
    an advert or message arrives before the contact is in the radio's contact list.
    When the full key later arrives via get_contacts or on_new_contact, both the
    short stub and the full entry coexist — causing _resolve_mc_contact to raise
    "ambiguous prefix". Merge stub data into the canonical full-key entry.
    """
    full_keys = {k for k in contacts if len(k) == 64}
    short_keys = [k for k in contacts if len(k) < 64]
    if not short_keys:
        return contacts
    result = dict(contacts)
    for short in short_keys:
        canonical = next((f for f in full_keys if f.startswith(short)), None)
        if canonical:
            result[canonical] = _merge_mc_contact_records(result[short], result[canonical])
            del result[short]
    return result


def _merge_mc_contacts(old_contacts, new_contacts):
    """Merge refreshed MC contacts without dropping previously known nodes.

    Some radios return partial contact sets during startup/path refresh. Those
    sparse reads should not erase already-known repeaters, names, or GPS data.
    Prefer fresh non-empty values from the device, but keep older records when
    they still carry useful identity or routing metadata.
    """
    old_contacts = dict(old_contacts or {})
    new_contacts = dict(new_contacts or {})
    merged = {}
    for pubkey, contact in new_contacts.items():
        clean_key, clean_contact = _mc_sanitize_contact(pubkey, contact)
        merged[clean_key] = _merge_mc_contact_records(old_contacts.get(clean_key), clean_contact)
    for pubkey, contact in old_contacts.items():
        clean_key, clean_contact = _mc_sanitize_contact(pubkey, contact)
        if clean_key in merged:
            continue
        merged[clean_key] = _mc_copy_contact(clean_contact)
    return _dedup_mc_contacts(merged)


def _best_recent_rx_for_message(config_id, subtype, now_ts, sender_prefix=None, msg=None):
    """Best-effort correlation between a message event and a recent RX_LOG_DATA event.

    Prefer entries that match the sender prefix and payload subtype. Fall back
    gradually rather than binding a message to an unrelated recent RX event.
    """
    entries = _mc_recent_rx_logs.get(config_id, [])
    if not entries:
        return None
    cutoff = now_ts - 45.0
    recent = [e for e in entries if e.get("stored_at", 0) >= cutoff]
    if not recent:
        return None

    usable = [
        e for e in recent
        if e.get("payload_typename") not in ("ADVERT", "REQ")
    ]
    if not usable:
        usable = recent

    msg = msg or {}
    sender_key = (sender_prefix or "")[:12]
    msg_text = str(msg.get("text") or "")
    msg_ts = msg.get("sender_timestamp") or msg.get("time")

    def _score(e):
        age = max(0.0, now_ts - float(e.get("stored_at", now_ts) or now_ts))
        score = -age
        if e.get("path"):
            score += 1000
        if _payload_matches_subtype(e.get("payload_typename"), subtype):
            score += 250
        e_sender = _rx_sender_prefix(e)
        if sender_key and e_sender and e_sender.startswith(sender_key):
            score += 500
        if msg_ts is not None and e.get("sender_timestamp") == msg_ts:
            score += 700
        if msg_text and e.get("message") and str(e.get("message")) == msg_text:
            score += 700
        return score

    scored = sorted(usable, key=_score)
    best = scored[-1] if scored else None
    if best and (_payload_matches_subtype(best.get("payload_typename"), subtype) or best.get("path")):
        return best

    return best


def _run_event_loop():
    global _mc_loop
    _mc_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_mc_loop)
    _mc_loop_ready.set()
    _mc_loop.run_forever()


def start_mc_loop():
    """Start the asyncio event loop thread. Call once at startup."""
    t = threading.Thread(target=_run_event_loop, daemon=True, name="mc-asyncio-loop")
    t.start()
    _mc_loop_ready.wait(timeout=5)
    log.info("[MC] Asyncio event loop started")


def run_mc(coro, timeout=10):
    """Submit an async coroutine to the MC event loop from any sync thread.
    Returns the result or raises on timeout / exception.

    asyncio.wait_for wraps the coro inside the loop so a timeout cancels the
    task properly — without this the coroutine keeps running and blocks the
    serial command channel for all subsequent calls.
    """
    if _mc_loop is None or not _mc_loop.is_running():
        raise RuntimeError("MC event loop not running")

    async def _wrapped():
        return await asyncio.wait_for(coro, timeout=timeout)

    future = asyncio.run_coroutine_threadsafe(_wrapped(), _mc_loop)
    try:
        return future.result(timeout=timeout + 5)
    except (concurrent.futures.TimeoutError, asyncio.TimeoutError):
        raise RuntimeError("MC operation timed out")


async def _drain_mc_queue(mc, config_id, name, reason="event", timeout=5, max_messages=25):
    """Drain queued MC messages once.

    Some MC firmware/USB combinations do not consistently emit MESSAGES_WAITING
    for every queued channel message. A guarded periodic drain keeps OM's view in
    sync without stacking concurrent get_msg calls for the same radio.

    If MESSAGES_WAITING fires while a drain is already active, _mc_drain_pending
    records it. After the current drain finishes, one follow-up drain is triggered
    automatically so those messages are not left waiting until the next periodic poll.
    """
    if config_id in _mc_drain_active:
        _mc_drain_pending.add(config_id)   # remember — re-drain after current one finishes
        return 0
    _mc_drain_active.add(config_id)
    _mc_drain_pending.discard(config_id)   # clear any stale pending flag from before this drain
    drained = 0
    try:
        while drained < max_messages:
            result = await asyncio.wait_for(mc.commands.get_msg(), timeout=timeout)
            if result.type in (EventType.NO_MORE_MSGS, EventType.ERROR):
                break
            drained += 1
        if drained:
            log.info(f"[MC:{name}] Queue drained: {drained} message(s) ({reason})")
        return drained
    except Exception as e:
        if drained:
            log.info(f"[MC:{name}] Queue drained: {drained} message(s) ({reason}, partial)")
        else:
            log.debug(f"[MC:{name}] Queue drain skipped/failed ({reason}): {e}")
        return drained
    finally:
        _mc_drain_active.discard(config_id)
        # If MESSAGES_WAITING fired while we were draining, re-drain now rather than
        # waiting up to 8s for the next periodic poll.
        if config_id in _mc_drain_pending:
            _mc_drain_pending.discard(config_id)
            _mc_bg_task(_drain_mc_queue(mc, config_id, name, reason=f"{reason}_requeue"), "drain_requeue")


# ---------------------------------------------------------------------------
# Connect a single MC node
# ---------------------------------------------------------------------------


def _dtr_reset_port(port, name=""):
    """Pulse the auto-reset lines of a USB-UART bridge to reset the attached
    MCU without a manual replug. Returns True when a pulse was sent.

    Not applicable to native USB-CDC devices: they have no EN/GPIO0 wiring, so
    there is nothing to pulse — and toggling CDC line state can only hurt.
    """
    if _mc_port_is_usb_cdc(port):
        log.info(f"[MC:{name}] reset pulse not applicable for USB-CDC {port} — skipping")
        return False
    import serial as _serial
    try:
        s = _serial.Serial(port, 115200, timeout=0.5)
        # Reset pulse with the boot-select line already at its RUN level, so the
        # chip boots the application (not the ROM bootloader). DTR = reset line,
        # RTS = boot-select on this board (see OMSerialConnection.connection_made).
        s.setDTR(True)        # hold in reset
        s.setRTS(False)       # boot-select -> RUN
        time.sleep(0.15)
        s.setDTR(False)       # release reset -> boot app
        time.sleep(0.05)
        s.close()
        log.info(f"[MC:{name}] hardware reset pulse sent on {port}")
        return True
    except Exception as e:
        log.warning(f"[MC:{name}] hardware reset failed on {port}: {e}")
        return False


async def _connect_mc_serial(port, name, *, default_timeout=75.0, first_attempt=30.0):
    """Open an MC serial radio, self-healing the ESP32 boot-mode trap: if the
    first attempt gets no appstart (chip left in the ROM bootloader by a previous
    process exit or an unlucky line toggle), pulse a hardware reset and retry."""
    async def _attempt(timeout):
        return await asyncio.wait_for(
            _create_meshcore(
                OMSerialConnection(port, 115200, cx_dly=3.0),
                default_timeout=default_timeout,
            ),
            timeout=timeout,
        )

    try:
        mc = await _attempt(first_attempt)
    except asyncio.TimeoutError:
        mc = None
    if mc is not None:
        return mc
    if _mc_port_is_usb_cdc(port):
        log.warning(f"[MC:{name}] No appstart response on {port} — USB-CDC device, retrying "
                    f"(no reset pulse; DTR is held asserted)")
    else:
        log.warning(f"[MC:{name}] No appstart response on {port} — pulsing hardware reset and retrying once")
    await asyncio.sleep(0.5)
    _dtr_reset_port(port, name)
    await asyncio.sleep(2.0)
    return await _attempt(105)


def _stable_mc_msgs_db_path(config_id: str, node_cfg: dict) -> str:
    """Derive a stable DB path from hardware identity (USB serial, TCP addr, or BLE addr).
    Falls back to config-id path if no stable identifier is available."""
    import re
    node_type = (node_cfg.get("type") or "serial").lower()
    if node_type in ("bt", "bluetooth"):
        node_type = "ble"

    if node_type == "serial":
        usb_serial = (node_cfg.get("usb_serial") or "").strip()
        if usb_serial:
            safe = re.sub(r'[^a-zA-Z0-9]', '_', usb_serial)
            stable_id = f"usb_{safe}"
        else:
            stable_id = None
    elif node_type == "tcp":
        host = (node_cfg.get("host") or "").strip()
        port = node_cfg.get("tcp_port") or node_cfg.get("port") or ""
        if host and port:
            safe = re.sub(r'[^a-zA-Z0-9]', '_', f"{host}_{port}")
            stable_id = f"tcp_{safe}"
        else:
            stable_id = None
    elif node_type == "ble":
        addr = (node_cfg.get("bt_address") or node_cfg.get("address") or "").strip()
        if addr:
            safe = re.sub(r'[^a-zA-Z0-9]', '_', addr)
            stable_id = f"ble_{safe}"
        else:
            stable_id = None
    else:
        stable_id = None

    if not stable_id:
        return mc_msgs_db_path(config_id)

    return os.path.join(DATA_DIR, f"overmesh_mc_msgs_{stable_id}.db")


async def _connect_mc_node_async(node_cfg):
    config_id = node_cfg["id"]
    name      = node_cfg.get("name", config_id)
    port      = node_cfg.get("port", "")
    node_type = (node_cfg.get("type") or "serial").lower()
    if node_type in ("bt", "bluetooth"):
        node_type = "ble"

    if node_type == "tcp":
        host = (node_cfg.get("host") or "").strip()
        try:
            tcp_port = int(node_cfg.get("tcp_port") or 4403)
        except (TypeError, ValueError):
            log.warning(f"[MC:{name}] Invalid TCP port: {node_cfg.get('tcp_port')!r}")
            port = None
        if not host or port is None:
            log.warning(f"[MC:{name}] Missing TCP host/port, skipping connect")
            return
        connect_label = f"{host}:{tcp_port}"
    elif node_type == "ble":
        bt_address = (node_cfg.get("bt_address") or node_cfg.get("address") or "").strip()
        if not bt_address:
            log.warning(f"[MC:{name}] Missing Bluetooth address, skipping connect")
            return
        connect_label = bt_address
    else:
        node_type = "serial"
        # Resolve port by USB serial when available. When multiple ports share the
        # same serial (e.g. CP2102 clones all reporting "0001"), prefer the
        # configured port so two nodes don't collide on the same device.
        usb_serial = node_cfg.get("usb_serial", "")
        if usb_serial:
            import serial.tools.list_ports
            preferred = node_cfg.get("port", "")
            matches = [p.device for p in serial.tools.list_ports.comports() if p.serial_number == usb_serial]
            if matches:
                port = preferred if preferred in matches else matches[0]
            else:
                log.warning(f"[MC:{name}] USB serial {usb_serial} not found on any port")
                port = None
        if not port:
            log.warning(f"[MC:{name}] No port found, skipping connect")
            return
        connect_label = port

    if node_type not in ("serial", "tcp", "ble"):
        log.warning(f"[MC:{name}] Unsupported connection type {node_type!r}, skipping connect")
        return

    # Register stable hardware-keyed DB paths so archives survive config changes.
    # If stable DB doesn't exist yet but an old config-id DB does, migrate it over.
    stable_db = _stable_mc_msgs_db_path(config_id, node_cfg)
    old_db = mc_msgs_db_path(config_id)
    if stable_db != old_db and not os.path.exists(stable_db) and os.path.exists(old_db):
        import shutil
        shutil.copy2(old_db, stable_db)
        log.info(f"[MC:{name}] Migrated message archive to stable path: {os.path.basename(stable_db)}")
    init_mc_msgs_db(stable_db)
    register_mc_msgs_db(config_id, stable_db)

    stable_passive_db = stable_db.replace("overmesh_mc_msgs_", "overmesh_mc_passive_")
    old_passive_db = mc_passive_db_path(config_id)
    if stable_passive_db != old_passive_db and not os.path.exists(stable_passive_db) and os.path.exists(old_passive_db):
        import shutil
        shutil.copy2(old_passive_db, stable_passive_db)
        log.info(f"[MC:{name}] Migrated passive archive to stable path: {os.path.basename(stable_passive_db)}")
    register_mc_passive_db(config_id, stable_passive_db)

    log.info(f"[MC:{name}] Connecting via {node_type} on {connect_label}")
    with mc_connections_lock:
        if config_id not in mc_connections:
            log.warning(f"[MC:{name}] Node removed before connect started, aborting")
            return
        mc_connections[config_id]["status"] = "connecting"
        mc_connections[config_id]["status_ts"] = time.time()
        mc_connections[config_id]["port"] = connect_label
        status_ts = mc_connections[config_id]["status_ts"]
    push_to_sse({"type": "mc_status", "radio_id": config_id,
                 "status": "connecting", "status_ts": status_ts, "name": name})

    try:
        # default_timeout=75: send_appstart will wait 75s for a response.
        # TTLP (and similar devices) need ~60s to load flash after USB connect.
        # Holding the port open avoids the HUPCL reset that repeated open/close causes.
        if node_type == "tcp":
            mc = await asyncio.wait_for(
                _create_meshcore(TCPConnection(host, tcp_port), default_timeout=75.0),
                timeout=100,
            )
        elif node_type == "ble":
            mc = await asyncio.wait_for(
                _create_meshcore(
                    BLEConnection(
                        address=bt_address,
                        pin=(node_cfg.get("bt_pin") or node_cfg.get("pin") or None),
                    ),
                    default_timeout=75.0,
                ),
                timeout=100,
            )
        else:
            mc = await _connect_mc_serial(port, name)
    except Exception as e:
        log.warning(f"[MC:{name}] Connect failed: {e}")
        _mark_mc_disconnected(config_id)
        _note_mc_connect_failure(config_id, name, connect_label)
        return

    if mc is None:
        log.warning(f"[MC:{name}] No response to send_appstart on {connect_label}")
        _mark_mc_disconnected(config_id)
        _note_mc_connect_failure(config_id, name, connect_label)
        return

    # Sync clock (freshly flashed devices default to epoch 0)
    try:
        await mc.commands.set_time(int(datetime.datetime.now().timestamp()))
    except Exception:
        pass

    # Get self info
    try:
        r = await asyncio.wait_for(mc.commands.send_appstart(), timeout=8)
        node_info = r.payload if r.type == EventType.SELF_INFO else {}
    except Exception as e:
        log.warning(f"[MC:{name}] send_appstart failed: {e}")
        node_info = {}

    # Get device info to capture max_channels (and max_contacts) — non-fatal if it fails
    try:
        dev_r = await asyncio.wait_for(mc.commands.send_device_query(), timeout=10)
        if dev_r.type == EventType.DEVICE_INFO:
            dev = dev_r.payload or {}
            if dev.get("max_channels"):
                node_info["max_channels"] = dev["max_channels"]
            if dev.get("max_contacts"):
                node_info["max_contacts"] = dev["max_contacts"]
    except Exception as e:
        log.warning(f"[MC:{name}] send_device_query failed (max_channels defaulting to 8): {e}")

    # radio_bw: reader.py divides raw Hz by 1000 → returns kHz (e.g. 125)
    # No conversion needed; radio_freq uses same formula but raw is kHz → returns MHz

    # Re-apply saved radio params (firmware doesn't persist across power cycles)
    saved_radio = node_cfg.get("radio_params")
    if saved_radio:
        try:
            await mc.commands.set_radio(
                float(saved_radio["freq"]), float(saved_radio["bw"]),
                int(saved_radio["sf"]),   int(saved_radio["cr"]),
            )
            node_info.update({
                "radio_freq": saved_radio["freq"],
                "radio_bw":   saved_radio["bw"],
                "radio_sf":   saved_radio["sf"],
                "radio_cr":   saved_radio["cr"],
            })
            log.info(f"[MC:{name}] Re-applied saved radio params: {saved_radio}")
        except Exception as e:
            log.warning(f"[MC:{name}] Could not re-apply radio params: {e}")

    saved_hash_mode = node_cfg.get("path_hash_mode", 2)
    if saved_hash_mode not in ("", None):
        try:
            result = await _set_path_hash_mode_on_mc(mc, saved_hash_mode)
            node_info["path_hash_mode"] = result["applied"]
            if result["applied"] != _valid_path_hash_mode(saved_hash_mode):
                log.warning(
                    f"[MC:{name}] Requested path hash mode {saved_hash_mode} unavailable; "
                    f"using {result['applied']} — preference kept in config"
                )
            else:
                log.info(f"[MC:{name}] Applied path hash mode {result['applied']}")
        except Exception as e:
            log.warning(f"[MC:{name}] Could not apply saved path hash mode {saved_hash_mode}: {e}")
            node_info["path_hash_mode"] = 0

            async def _retry_path_hash_mode():
                for attempt in range(3):
                    await asyncio.sleep(10)
                    with mc_connections_lock:
                        still_connected = (
                            mc_connections.get(config_id, {}).get("status") == "connected"
                            and mc_connections.get(config_id, {}).get("mc") is mc
                        )
                    if not still_connected:
                        return
                    try:
                        result = await _set_path_hash_mode_on_mc(mc, saved_hash_mode)
                        with mc_connections_lock:
                            if config_id in mc_connections:
                                mc_connections[config_id].setdefault("node_info", {})["path_hash_mode"] = result["applied"]
                        log.info(f"[MC:{name}] Path hash mode retry {attempt+1} succeeded: {result['applied']}")
                        return
                    except Exception as retry_e:
                        log.warning(f"[MC:{name}] Path hash mode retry {attempt+1} failed: {retry_e}")

            _mc_bg_task(_retry_path_hash_mode(), "path_hash_retry")

    # Re-apply the configured default flood scope (regions) after connect. The
    # companion holds ONE device-global scope slot; asserting it here scopes the
    # node's own origin floods (an explicit advert, a user send) from the start, so
    # the first transmission after a restart is already scoped. (Adverts are
    # manual-only since 2026-10-16, S453 — the old startup advert is gone.)
    # Failure is non-fatal — connect proceeds and the first send re-asserts
    # (or scoping is skipped if the firmware rejects 54).
    # mc is passed directly: this runs before mc is published to mc_connections,
    # so _get_mc would raise "Not connected" here.
    _mc_scope_cache.pop(config_id, None)          # unknown until we assert below
    _mc_scope_unsupported.discard(config_id)
    configured_default = _mc_configured_scope(config_id)
    if configured_default is not None:
        try:
            await _assert_mc_scope_async(config_id, configured_default, mc=mc)
            log.info(f"[MC:{name}] Applied default flood scope '{configured_default}'")
        except Exception as scope_e:
            log.warning(f"[MC:{name}] Could not apply default flood scope "
                        f"'{configured_default}': {scope_e}")

    # Enforce the configured contact auto-add preference (manual approval mode)
    # after connect — same pattern as the scope re-apply above. Non-fatal: when
    # the firmware rejects the commands, the radio keeps its own behaviour and
    # OM warns once per connection. The applied value is re-published below
    # (the SELF_INFO snapshot this connect uses was taken before the assert).
    auto_applied = None
    try:
        auto_applied = await _assert_mc_auto_add_async(
            config_id, mc=mc,
            known_manual=bool((node_info or {}).get("manual_add_contacts", False)),
        )
    except Exception as auto_e:
        log.warning(f"[MC:{name}] Could not apply auto-add preference: {auto_e}")

    # Prime the channel-hash cache once, here, so relayed channel traffic can be
    # matched even when no browser ever fetches /api/mc/<id>/channels (the only
    # other place that filled this cache). Same non-fatal pattern as the scope
    # re-apply above; mc is passed directly because this runs before publish.
    try:
        primed = await _prime_mc_channel_hashes_async(mc, config_id, name, node_info)
        log.info(f"[MC:{name}] Primed {primed} channel hash(es) for RX correlation")
    except Exception as prime_e:
        log.warning(f"[MC:{name}] Could not prime channel hashes (non-fatal): {prime_e}")

    node_id = node_info.get("public_key", "")[:12]  # 6-byte pubkey prefix as ID

    # Get contacts — retry up to 3 times with 2s gaps if empty.
    # Radio may need a moment to load persistent storage after send_appstart().
    contacts = {}
    for _attempt in range(3):
        try:
            r = await asyncio.wait_for(mc.commands.get_contacts(), timeout=8)
            contacts = r.payload if r.type == EventType.CONTACTS else {}
        except Exception:
            contacts = {}
        if contacts:
            break
        if _attempt < 2:
            await asyncio.sleep(2)

    # Don't downgrade contacts — if initial fetch returned fewer than previously stored,
    # keep old contacts until background retry confirms the authoritative count.
    with mc_connections_lock:
        old_contacts = mc_connections[config_id].get("contacts", {})
        old_live_contacts = mc_connections[config_id].get("live_contacts", {})
        live_contacts = dict(contacts or {}) if contacts else dict(old_live_contacts or {})
        stored_contacts = _merge_mc_contacts_with_archive(config_id, old_contacts, live_contacts)
        mc_connections[config_id].update({
            "mc":        mc,
            "name":      name,
            "status":    "connected",
            "status_ts":  time.time(),
            "port":      connect_label,
            "node_id":   node_id,
            "node_info": node_info,
            "live_contacts": live_contacts,
            "contacts":  stored_contacts,
        })
        # The SELF_INFO node_info published above was captured BEFORE the
        # auto-add assert ran — restore the applied manual state so status APIs
        # report the truth.
        if auto_applied is not None and mc_connections[config_id].get("node_info"):
            mc_connections[config_id]["node_info"]["manual_add_contacts"] = auto_applied
    _mc_archive_merge_contacts(config_id, stored_contacts)

    with mc_connections_lock:
        mc_connections.setdefault(config_id, {})["connect_failures"] = 0

    log.info(f"[MC:{name}] Connected — node_id={node_id} freq={node_info.get('radio_freq')} "
             f"contacts={len(contacts)} (stored={len(stored_contacts)})")

    push_to_sse({"type": "mc_status", "radio_id": config_id,
                 "status": "connected", "status_ts": time.time(), "name": name})

    # Subscribe to live events
    _subscribe_mc_events(mc, config_id, name)

    # Drain any messages queued while OM was offline, and keep polling lightly in
    # case the device queues messages without raising MESSAGES_WAITING.
    _mc_bg_task(_drain_mc_queue(mc, config_id, name, reason="startup", timeout=5), "drain_startup")

    async def _periodic_drain():
        await asyncio.sleep(8)
        while True:
            # Non-blocking acquire: if a Flask route holds the lock, don't stall the
            # asyncio reader loop — assume still connected and attempt the drain anyway.
            if mc_connections_lock.acquire(blocking=False):
                try:
                    state = mc_connections.get(config_id) or {}
                    still_connected = state.get("status") == "connected" and state.get("mc") is mc
                finally:
                    mc_connections_lock.release()
            else:
                still_connected = True
            if not still_connected:
                return
            await _drain_mc_queue(mc, config_id, name, reason="poll")
            await asyncio.sleep(8)
    _mc_bg_task(_periodic_drain(), "periodic_drain")

    # Adverts are MANUAL-ONLY since 2026-10-16 (Filip, S453).
    # A startup flood advert used to fire here ~8 s after every connect, to put our pubkey
    # into the repeaters' NVS so their ECDH STATUS_REQUESTs could be answered. Filip removed
    # it deliberately: OM must never transmit an advert unless he asks for one (the Advert
    # button, Scan, or a managed repeater's own Local/Flood advert). Known consequence,
    # accepted: on a remote that has never heard us, a ping/status request can go unanswered
    # until we send one advert from the UI. Do NOT reintroduce this without asking.
    log.info(f"[MC:{name}] startup advert disabled — OM adverts only when asked (Advert button / Scan)")

    async def _startup_rx_watchdog():
        def _still_ours():
            with mc_connections_lock:
                state = mc_connections.get(config_id) or {}
                still_connected = state.get("status") == "connected" and state.get("mc") is mc
                node_type = (state.get("config", {}).get("type") or "serial").lower()
            return still_connected and node_type in ("serial", "usb")

        async def _stats_sample():
            core_r = await asyncio.wait_for(mc.commands.get_stats_core(), timeout=8)
            radio_r = await asyncio.wait_for(mc.commands.get_stats_radio(), timeout=8)
            pkts_r = await asyncio.wait_for(mc.commands.get_stats_packets(), timeout=8)
            core = core_r.payload if core_r.type == EventType.STATS_CORE else {}
            radio = radio_r.payload if radio_r.type == EventType.STATS_RADIO else {}
            pkts = pkts_r.payload if pkts_r.type == EventType.STATS_PACKETS else {}
            return {
                "queue_len": int(core.get("queue_len") or 0),
                "uptime": int(core.get("uptime_secs") or 0),
                "recv": int(pkts.get("recv") or 0),
                "sent": int(pkts.get("sent") or 0),
                "flood_tx": int(pkts.get("flood_tx") or 0),
                "rx_air": int(radio.get("rx_air_secs") or 0),
            }

        await asyncio.sleep(12)
        if not _still_ours():
            return
        try:
            first = await _stats_sample()
        except Exception as e:
            log.debug(f"[MC:{name}] Startup RX watchdog first stats fetch skipped: {e}")
            return

        await asyncio.sleep(43)
        if not _still_ours():
            return
        try:
            last = await _stats_sample()
        except Exception as e:
            log.debug(f"[MC:{name}] Startup RX watchdog final stats fetch skipped: {e}")
            return

        recv_delta = last["recv"] - first["recv"]
        rx_air_delta = last["rx_air"] - first["rx_air"]
        sent_delta = last["sent"] - first["sent"]
        flood_tx_delta = last["flood_tx"] - first["flood_tx"]
        fresh_radio_rx_seen = last["uptime"] < 180 and (last["recv"] > 0 or last["rx_air"] > 0)

        if _rx_counters_frozen(first, last) and not fresh_radio_rx_seen:
            log.warning(
                f"[MC:{name}] Startup RX watchdog: RX counters did not advance after startup "
                f"(recv {first['recv']}->{last['recv']}, rx_air {first['rx_air']}->{last['rx_air']}s, "
                f"sent_delta={sent_delta}, flood_tx_delta={flood_tx_delta}, "
                f"uptime={last['uptime']}s, queue={last['queue_len']})"
            )
            # Second stage before rebooting: actively ask the mesh to answer us
            # (DISCOVER_REQ makes repeaters reply). A quiet mesh looks identical
            # to a stuck receiver on counters alone, so only a probe that changes
            # nothing justifies a reboot.
            probed = False
            if _mc_tx_allowed_soft("startup RX probe (DISCOVER_REQ)"):
                try:
                    await asyncio.wait_for(
                        mc.commands.send_node_discover_req(
                            filter=0x04, prefix_only=False, tag=random.randint(1, 0xFFFFFFFF)),
                        timeout=10,
                    )
                    probed = True
                except Exception as e:
                    log.debug(f"[MC:{name}] startup RX probe failed: {e}")
            if probed:
                await asyncio.sleep(8)
                if not _still_ours():
                    return
                try:
                    probe = await _stats_sample()
                except Exception as e:
                    log.debug(f"[MC:{name}] startup RX watchdog probe stats skipped: {e}")
                    return
                if not _rx_counters_frozen(last, probe):
                    log.info(
                        f"[MC:{name}] Startup RX watchdog: counters moved after active DISCOVER probe "
                        f"(recv {last['recv']}->{probe['recv']}, rx_air {last['rx_air']}->{probe['rx_air']}s) "
                        f"— radio is listening, no reboot needed"
                    )
                    return
                log.warning(
                    f"[MC:{name}] Startup RX watchdog: still frozen after active DISCOVER probe "
                    f"(recv {probe['recv']}, rx_air {probe['rx_air']}s, queue={probe['queue_len']}) — rebooting MC radio"
                )
            await _mc_reboot_for_startup_rx_recovery(config_id, name, mc)
        else:
            log.info(
                f"[MC:{name}] Startup RX watchdog OK: "
                f"recv_delta={recv_delta} rx_air_delta={rx_air_delta}s "
                f"sent_delta={sent_delta} flood_tx_delta={flood_tx_delta} "
                f"uptime={last['uptime']}s queue={last['queue_len']}"
            )
    _mc_bg_task(_startup_rx_watchdog(), "startup_rx_watchdog")

    # Retry if initial fetch looks incomplete (empty or fewer than previously stored).
    # TTLP (and similar devices) can take 15–30s to load flash storage after USB reconnect.
    if len(contacts) < len(old_live_contacts) or not contacts:
        _mc_bg_task(_retry_contacts_async(mc, config_id, name), "retry_contacts")


async def _retry_contacts_async(mc, config_id, name):
    """Background retry for incomplete contacts fetch.
    TTLP and similar devices can take 15-30s to load flash storage after USB reconnect.
    Runs all intervals and keeps the best (highest count) result — no early exit,
    because partial results at +5s may be lower than the final count at +30s."""
    best_contacts = {}
    elapsed = 0
    for delay in [10, 20, 30, 30]:
        await asyncio.sleep(delay)
        elapsed += delay
        with mc_connections_lock:
            if mc_connections.get(config_id, {}).get("status") != "connected":
                return  # disconnected while waiting
        try:
            r = await asyncio.wait_for(mc.commands.get_contacts(), timeout=8)
            contacts = r.payload if r.type == EventType.CONTACTS else {}
        except Exception:
            contacts = {}
        if len(contacts) > len(best_contacts):
            best_contacts = contacts
        log.info(f"[MC:{name}] Contacts retry at +{elapsed}s: {len(contacts)} (best so far: {len(best_contacts)})")

    if best_contacts:
        with mc_connections_lock:
            if config_id in mc_connections:
                old_contacts = mc_connections[config_id].get("contacts", {})
                old_live_contacts = mc_connections[config_id].get("live_contacts", {})
                live_contacts = dict(best_contacts or {}) if best_contacts else dict(old_live_contacts or {})
                mc_connections[config_id]["live_contacts"] = live_contacts
                mc_connections[config_id]["contacts"] = _merge_mc_contacts_with_archive(config_id, old_contacts, live_contacts)
                stored_contacts = dict(mc_connections[config_id]["contacts"])
            else:
                stored_contacts = {}
        _mc_archive_merge_contacts(config_id, stored_contacts)
        log.info(f"[MC:{name}] Contacts retry complete: {len(best_contacts)} contacts stored")
        for pubkey, c in best_contacts.items():
            _push_mc_node({
                "type":        "mc_node",
                "radio_id":    config_id,
                "radio_name":  name,
                "id":          pubkey[:12],
                "full_key":    pubkey,
                "long_name":   c.get("adv_name", pubkey[:8]),
                "short_name":  c.get("adv_name", "?")[:4].upper(),
                "latitude":    c.get("adv_lat") or None,
                "longitude":   c.get("adv_lon") or None,
                "last_heard_ts":      _mc_contact_seen_ts(c),
                "out_path_len":       c.get("out_path_len", -1),
                "out_path":           c.get("out_path", ""),
                "out_path_hash_mode": c.get("out_path_hash_mode"),
                "out_path_hash_size": c.get("out_path_hash_size"),
                "path_manual":        bool(c.get("path_manual", False)),
                "always_flood":       bool(c.get("always_flood", False)),
                "contact_type": c.get("type", 0),
                "network":     "mc",
            })
    else:
        log.warning(f"[MC:{name}] Contacts retry exhausted — still empty after 90s")


def _invoke_mc_bot(msg, config_id, subtype):
    """Lazy-import wrapper so bot.py and mesh_mc.py don't create a circular import."""
    try:
        from bot import handle_mc_bot_command
        handle_mc_bot_command(msg, config_id, subtype)
    except Exception as e:
        log.warning(f"[MCBot] invoke error: {e}")


def _subscribe_mc_events(mc, config_id, name):
    """Wire up event callbacks — called from within the asyncio loop thread."""

    def _touch_contact_seen(pubkey_or_prefix, ts=None):
        ts = int(ts or time.time())
        if not pubkey_or_prefix:
            return None

        # Non-blocking acquire: called from asyncio callbacks in the event loop thread.
        # If a Flask route holds mc_connections_lock, blocking here would stall the
        # asyncio serial reader — potentially causing the OS serial buffer to overflow
        # and dropping subsequent incoming packets. Skipping the last_seen update is
        # acceptable; message delivery (push_to_sse) is unaffected.
        if not mc_connections_lock.acquire(blocking=False):
            return None

        try:
            state = mc_connections.get(config_id)
            if not state:
                return None

            contacts = state.setdefault("contacts", {})
            live_contacts = state.setdefault("live_contacts", {})
            matched_key = None
            for pubkey in contacts.keys():
                if pubkey == pubkey_or_prefix or pubkey.startswith(pubkey_or_prefix) or pubkey_or_prefix.startswith(pubkey):
                    matched_key = pubkey
                    break

            if matched_key is None:
                matched_key = pubkey_or_prefix
                contacts[matched_key] = {"public_key": matched_key}

            existing = contacts.get(matched_key, {"public_key": matched_key})
            was_live = matched_key in live_contacts
            existing["public_key"] = matched_key
            existing["last_seen_ts"] = ts
            contacts[matched_key] = existing
            if was_live:
                live_contacts[matched_key] = dict(existing)
            return existing
        finally:
            mc_connections_lock.release()

    def _advert_rx_for_push(pubkey):
        # The copies this radio heard of the advert being reported (RX log arrives
        # first), or None when none were heard: the UI then says the path is unknown.
        rec = _advert_heard_for(config_id, pubkey)
        if rec is None:
            _advert_mark_waiting(config_id, pubkey)
            return None
        rec["pushed"] = True
        return _advert_rx_payload(rec)

    def on_advert(event):
        try:
            n = event.payload or {}
            pubkey = str(n.get("public_key", "") or "").lower()
            if not pubkey:
                return
            # ADVERTISEMENT (0x80) carries only the public key. The advert's own
            # name and signed timestamp are already in the RX-log record the
            # library parsed from that advert (RX log arrives first), but only a
            # record whose Ed25519 advert signature verified may lend them to
            # the contact store: RX_LOG_DATA also contains forged adverts the
            # radio rejected. Without a verified record there is no name change.
            rec = _advert_heard_for(config_id, pubkey)
            trusted = rec if (rec and rec.get("adv_verified")) else None
            adv_ts = _mc_advert_ts((trusted or {}).get("adv_ts"))
            adv_name = (trusted or {}).get("adv_name") or ""
            # Merge into the existing contact record (preserving coords/type
            # learned via NEW_CONTACT or get_contacts) rather than replacing it
            # with the sparse payload.
            existing = _touch_contact_seen(pubkey)
            if existing is None:
                existing = {"public_key": pubkey}
            archive_merge = None
            with mc_connections_lock:
                state = mc_connections.get(config_id)
                if state is not None:
                    contacts = state.setdefault("contacts", {})
                    live_contacts = state.setdefault("live_contacts", {})
                    stored = contacts.get(pubkey)
                    if stored is not None:
                        existing = stored
                    existing["public_key"] = pubkey
                    # A newer advert is authoritative for the contact's name.
                    _mc_apply_advert_name(existing, adv_name, adv_ts)
                    old_last_advert = _mc_advert_ts(existing.get("last_advert"))
                    if adv_ts > old_last_advert:
                        existing["last_advert"] = adv_ts
                    elif not existing.get("last_advert"):
                        existing["last_advert"] = int(time.time())
                    contacts[pubkey] = existing
                    if pubkey in live_contacts:
                        live_contacts[pubkey] = dict(existing)
                    archive_merge = {pubkey: dict(existing)}
            if archive_merge:
                _mc_archive_merge_contacts(config_id, archive_merge)
            lora_log.log_mc_advert(name, existing, pubkey)
            _push_mc_node({
                "type":              "mc_node",
                "radio_id":          config_id,
                "radio_name":        name,
                "id":                pubkey[:12],
                "full_key":          pubkey,
                "long_name":         existing.get("adv_name", pubkey[:8]),
                "short_name":        existing.get("adv_name", "?")[:4].upper(),
                "latitude":          existing.get("adv_lat") or None,
                "longitude":         existing.get("adv_lon") or None,
                "last_heard_ts":     int(time.time()),
                "out_path_len":      existing.get("out_path_len", -1),
                "out_path":          existing.get("out_path", ""),
                "out_path_hash_mode": existing.get("out_path_hash_mode"),
                "out_path_hash_size": existing.get("out_path_hash_size"),
                "path_manual":       bool(existing.get("path_manual", False)),
                "always_flood":      bool(existing.get("always_flood", False)),
                "contact_type":      existing.get("type", 0),
                "network":           "mc",
                "via":               "advert",
                "advert_rx":         _advert_rx_for_push(pubkey),
            })
        except Exception as e:
            log.warning(f"[MC:{name}] on_advert error: {e}")

    def on_chan_msg(event):
        try:
            msg = event.payload
            now = int(time.time())
            now_ts = time.time()
            touched = _touch_contact_seen(msg.get("pubkey_pre"), now)
            if touched and touched.get("public_key"):
                _mc_archive_merge_contacts(config_id, {touched["public_key"]: dict(touched)})
            rx = _best_recent_rx_for_message(
                config_id, "channel", now_ts, sender_prefix=msg.get("pubkey_pre"), msg=msg
            )
            path_fields = _mc_message_path_fields(msg, rx)
            rx_copies = _dedup_rx_copies([_rx_copy_from_entry(msg, rx)] if rx else [])
            chan_hash = _mc_channel_hash_for(config_id, msg.get("channel_idx"))
            for dup in rx_copies:
                dup["confidence"] = _rx_correlation_confidence(
                    {**msg, "subtype": "channel", "channel_hash": chan_hash}, rx, now_ts=now_ts
                )
            sse_msg = {
                "type":       "mc_message",
                "radio_id":   config_id,
                "radio_name": name,
                "network":    "mc",
                "subtype":    "channel",
                "channel":    msg.get("channel_idx", 0),
                "from_id":    msg.get("pubkey_pre", "?"),
                "text":       msg.get("text", ""),
                "ts":         msg.get("time", now),
                "sent":       False,
                "route_type": msg.get("route_typename") or (rx or {}).get("route_typename"),
                "path":       path_fields["path"],
                "path_len":   path_fields["path_len"],
                "path_hash_mode": path_fields["path_hash_mode"],
                "path_hash_size": path_fields["path_hash_size"],
                "rx_rssi":    msg.get("rssi", (rx or {}).get("rssi")),
                "rx_snr":     msg.get("snr", (rx or {}).get("snr")),
                "rx_copies":   rx_copies,
            }
            if rx_copies:
                _apply_rx_copies_to_message(sse_msg, rx_copies)
            lora_log.log_mc_message(
                name, msg, rx=rx, subtype="channel",
                channel_name=_mc_channel_name_for(config_id, msg.get("channel_idx")),
                path=path_fields["path"], path_len=path_fields["path_len"],
                path_hash_size=path_fields["path_hash_size"],
                sender_name=(touched or {}).get("adv_name"),
            )
            sse_msg["id"] = _mc_message_id(sse_msg)
            save_mc_message(sse_msg)
            _remember_recent_message(config_id, sse_msg)
            push_to_sse(sse_msg)
            publish_inbound_message(sse_msg)
            log.info(f"[MC:{name}] Channel msg from {msg.get('pubkey_pre','?')}: {msg.get('text','')[:60]}")
            # Bot command handling (background thread to avoid blocking asyncio loop)
            bot_msg = dict(msg)
            bot_msg.update({
                "path": path_fields["path"],
                "path_len": path_fields["path_len"],
                "path_hash_mode": path_fields["path_hash_mode"],
                "path_hash_size": path_fields["path_hash_size"],
                "rssi": sse_msg.get("rx_rssi"),
                "snr": sse_msg.get("rx_snr"),
            })
            bot_msg.update(_mc_bot_rx_fields(msg, rx))
            threading.Thread(
                target=_invoke_mc_bot, args=(bot_msg, config_id, "channel"),
                daemon=True,
            ).start()
        except Exception as e:
            log.warning(f"[MC:{name}] on_chan_msg error: {e}")

    def on_dm(event):
        try:
            msg = event.payload
            now = int(time.time())
            touched = _touch_contact_seen(msg.get("pubkey_prefix"), now)
            if touched and touched.get("public_key"):
                _mc_archive_merge_contacts(config_id, {touched["public_key"]: dict(touched)})
            rx = _best_recent_rx_for_message(
                config_id, "dm", time.time(), sender_prefix=msg.get("pubkey_prefix"), msg=msg
            )
            path_fields = _mc_message_path_fields(msg, rx)
            rx_copies = _dedup_rx_copies([_rx_copy_from_entry(msg, rx)] if rx else [])
            for dup in rx_copies:
                dup["confidence"] = _rx_correlation_confidence({**msg, "subtype": "dm"}, rx)
            sse_msg = {
                "type":       "mc_message",
                "radio_id":   config_id,
                "radio_name": name,
                "network":    "mc",
                "subtype":    "dm",
                "from_id":    msg.get("pubkey_prefix", "?"),
                "text":       msg.get("text", ""),
                "ts":         msg.get("time", now),
                "sent":       False,
                "route_type": msg.get("route_typename") or (rx or {}).get("route_typename"),
                "path":       path_fields["path"],
                "path_len":   path_fields["path_len"],
                "path_hash_mode": path_fields["path_hash_mode"],
                "path_hash_size": path_fields["path_hash_size"],
                "rx_rssi":    msg.get("rssi", (rx or {}).get("rssi")),
                "rx_snr":     msg.get("snr", (rx or {}).get("snr")),
                "rx_copies":   rx_copies,
            }
            if rx_copies:
                _apply_rx_copies_to_message(sse_msg, rx_copies)
            lora_log.log_mc_message(
                name, msg, rx=rx, subtype="dm",
                path=path_fields["path"], path_len=path_fields["path_len"],
                path_hash_size=path_fields["path_hash_size"],
                sender_name=(touched or {}).get("adv_name"),
            )
            sse_msg["id"] = _mc_message_id(sse_msg)
            save_mc_message(sse_msg)
            _remember_recent_message(config_id, sse_msg)
            push_to_sse(sse_msg)
            publish_inbound_message(sse_msg)
            log.info(f"[MC:{name}] DM from {msg.get('pubkey_prefix','?')}: {msg.get('text','')[:60]}"
                     f" | path={repr(sse_msg.get('path'))[:40]} path_len={sse_msg.get('path_len')} hash_size={sse_msg.get('path_hash_size')}")
            # RC collector relay: parse OMCOLLECT_START / OBS / OMCOLLECT_END lines
            dm_text = msg.get("text", "")
            if (
                dm_text.startswith("OBS|")
                or _rc_is_collect_start(dm_text)
                or _rc_is_collect_end(dm_text)
                or dm_text in ("OCOLLECT_END", "OMOLLECT_END", "MCOLLECT_ED")
                or _rc_parse_count_result(dm_text)
            ):
                threading.Thread(
                    target=_handle_rc_collector_line,
                    args=(config_id, msg.get("pubkey_prefix", ""), dm_text),
                    daemon=True,
                ).start()
            # RC message store-and-forward: parse MSGSTORE_START / MSG / MSGSTORE_END lines
            if dm_text.startswith("MSGSTORE_START|") or dm_text.startswith("MSG|") or dm_text in ("MSGSTORE_END", "MSGSTORE_EMPTY"):
                threading.Thread(
                    target=_handle_msgstore_line,
                    args=(config_id, msg.get("pubkey_prefix", ""), dm_text),
                    daemon=True,
                ).start()
            # Bot command handling (background thread to avoid blocking asyncio loop)
            bot_msg = dict(msg)
            bot_msg.update({
                "path": path_fields["path"],
                "path_len": path_fields["path_len"],
                "path_hash_mode": path_fields["path_hash_mode"],
                "path_hash_size": path_fields["path_hash_size"],
                "rssi": sse_msg.get("rx_rssi"),
                "snr": sse_msg.get("rx_snr"),
            })
            bot_msg.update(_mc_bot_rx_fields(msg, rx))
            threading.Thread(
                target=_invoke_mc_bot, args=(bot_msg, config_id, "dm"),
                daemon=True,
            ).start()
        except Exception as e:
            log.warning(f"[MC:{name}] on_dm error: {e}")

    def on_new_contact(event):
        try:
            c = dict(event.payload or {})
            pubkey = str(c.get("public_key", "") or "").lower()
            if not pubkey:
                return
            c["public_key"] = pubkey
            c["last_seen_ts"] = int(time.time())
            incoming_name = _mc_advert_display_name(c.get("adv_name"))
            incoming_ts = _mc_advert_ts(c.get("last_advert"))
            with mc_connections_lock:
                if config_id in mc_connections:
                    contacts = mc_connections[config_id].setdefault("contacts", {})
                    live_contacts = mc_connections[config_id].setdefault("live_contacts", {})
                    base = contacts.get(pubkey)
                    # Remove any short-key stub created by _touch_contact_seen before this full key arrived
                    stubs = [k for k in list(contacts.keys()) if len(k) < 64 and pubkey.startswith(k)]
                    for stub in stubs:
                        stub_data = contacts.pop(stub, {})
                        base = _merge_mc_contact_records(stub_data, base) if base else stub_data
                    if base:
                        old_name = _mc_advert_display_name(base.get("adv_name"))
                        old_ver = _mc_contact_advert_ts(base) if old_name else 0
                        # Merge non-name fields first; the advert name gets the
                        # same newer-timestamp guard as the RX-log advert path.
                        name_free = {
                            k: v for k, v in c.items()
                            if k not in ("adv_name", "adv_name_ts")
                        }
                        merged = _merge_mc_contact_records(base, name_free)
                        accept = bool(incoming_name) and (
                            not old_name
                            or (incoming_ts > 0 and (not old_ver or incoming_ts > old_ver))
                        )
                        if accept:
                            merged["adv_name"] = incoming_name
                            if incoming_ts > 0:
                                merged["adv_name_ts"] = incoming_ts
                        else:
                            if old_name:
                                merged["adv_name"] = old_name
                            if old_ver:
                                merged["adv_name_ts"] = old_ver
                        c = merged
                    else:
                        c = _mc_copy_contact(c)
                        c["public_key"] = pubkey
                        if incoming_name:
                            c["adv_name"] = incoming_name
                            if incoming_ts > 0:
                                c["adv_name_ts"] = incoming_ts
                    live_contacts[pubkey] = dict(c)
                    contacts[pubkey] = c
            _mc_archive_merge_contacts(config_id, {pubkey: dict(c)})
            lora_log.log_mc_advert(name, c, pubkey)
            # Emit as mc_node so the frontend renders it the same way as an advertisement
            _push_mc_node({
                "type":              "mc_node",
                "radio_id":          config_id,
                "radio_name":        name,
                "id":                pubkey[:12],
                "full_key":          pubkey,
                "long_name":         c.get("adv_name", pubkey[:8]),
                "short_name":        c.get("adv_name", "?")[:4].upper(),
                "latitude":          c.get("adv_lat") or None,
                "longitude":         c.get("adv_lon") or None,
                "last_heard_ts":     int(time.time()),
                "out_path_len":      c.get("out_path_len", -1),
                "out_path":          c.get("out_path", ""),
                "out_path_hash_mode": c.get("out_path_hash_mode"),
                "out_path_hash_size": c.get("out_path_hash_size"),
                "path_manual":       bool(c.get("path_manual", False)),
                "always_flood":      bool(c.get("always_flood", False)),
                "contact_type":      c.get("type", 0),
                "network":           "mc",
                # NEW_CONTACT is the radio's push for an advert from a node it does not
                # store yet (manual-add mode), so it is an advert as well.
                "via":               "advert",
                "advert_rx":         _advert_rx_for_push(pubkey),
            })
        except Exception as e:
            log.warning(f"[MC:{name}] on_new_contact error: {e}")

    def on_disconnected(event):
        try:
            log.warning(f"[MC:{name}] Disconnected event received")
            _mark_mc_disconnected(config_id)
            release_trace_path_inflight(config_id)
            push_to_sse({"type": "mc_status", "radio_id": config_id,
                         "status": "disconnected", "status_ts": time.time(), "name": name})
        except Exception as e:
            log.warning(f"[MC:{name}] on_disconnected error: {e}")

    def on_status_response(event):
        try:
            p = event.payload
            touched = _touch_contact_seen(p.get("pubkey_pre"), int(time.time()))
            if touched and touched.get("public_key"):
                _mc_archive_merge_contacts(config_id, {touched["public_key"]: dict(touched)})
            log.info(f"[MC:{name}] STATUS_RESPONSE from {p.get('pubkey_pre', '?')}")
            push_to_sse({
                "type":         "mc_status_response",
                "radio_id":     config_id,
                "pubkey_pre":   p.get("pubkey_pre", ""),
                "bat":          p.get("bat"),
                "last_rssi":    p.get("last_rssi"),
                "last_snr":     p.get("last_snr"),
                "noise_floor":  p.get("noise_floor"),
                "uptime":       p.get("uptime"),
                "nb_recv":      p.get("nb_recv"),
                "nb_sent":      p.get("nb_sent"),
                "tx_queue_len": p.get("tx_queue_len"),
                "airtime":      p.get("airtime"),
                "rx_airtime":   p.get("rx_airtime"),
                "sent_flood":   p.get("sent_flood"),
                "sent_direct":  p.get("sent_direct"),
                "recv_flood":   p.get("recv_flood"),
                "recv_direct":  p.get("recv_direct"),
                "flood_dups":   p.get("flood_dups"),
                "direct_dups":  p.get("direct_dups"),
            })
        except Exception as e:
            log.warning(f"[MC:{name}] on_status_response error: {e}")

    def on_path_update(event):
        """PATH_UPDATE signals the contact's routing path changed.
        The library marks contacts dirty but does NOT update our cache in-place.
        Refresh contacts first so we push the new path data, not stale data.

        Rate-limited: if a refresh is already in-flight for this radio, skip the
        new one. A busy mesh can fire PATH_UPDATE rapidly; stacking get_contacts()
        calls occupies the serial command channel and delays message drains."""
        pubkey = event.payload.get("public_key", "")
        if not pubkey:
            return

        if config_id in _mc_path_refresh_active:
            log.debug(f"[MC:{name}] on_path_update: refresh already in-flight, skipping for {pubkey[:12]}")
            return

        async def _refresh_and_push():
            _mc_path_refresh_active.add(config_id)
            try:
                r = await mc.commands.get_contacts()
                if r.type == EventType.CONTACTS:
                    stored_contacts = {}
                    with mc_connections_lock:
                        if config_id in mc_connections:
                            new_contacts = r.payload or {}
                            old_contacts = mc_connections[config_id].get("contacts", {})
                            old_live_contacts = mc_connections[config_id].get("live_contacts", {})
                            if new_contacts or not old_live_contacts:
                                live_contacts = dict(new_contacts or {}) if new_contacts else {}
                                mc_connections[config_id]["live_contacts"] = live_contacts
                                mc_connections[config_id]["contacts"] = _merge_mc_contacts_with_archive(config_id, old_contacts, live_contacts)
                                stored_contacts = dict(mc_connections[config_id]["contacts"])
                    if stored_contacts:
                        _mc_archive_merge_contacts(config_id, stored_contacts)
                with mc_connections_lock:
                    c = mc_connections.get(config_id, {}).get("contacts", {}).get(pubkey, {})
                if not c:
                    return
                _push_mc_node({
                    "type":              "mc_node",
                    "radio_id":          config_id,
                    "radio_name":        name,
                    "id":                pubkey[:12],
                    "full_key":          pubkey,
                    "long_name":         c.get("adv_name", pubkey[:8]),
                    "short_name":        c.get("adv_name", "?")[:4].upper(),
                    "latitude":          c.get("adv_lat") or None,
                    "longitude":         c.get("adv_lon") or None,
                    "last_heard_ts":     int(time.time()),
                    "out_path_len":      c.get("out_path_len", -1),
                    "out_path":          c.get("out_path", ""),
                    "out_path_hash_mode": c.get("out_path_hash_mode"),
                    "out_path_hash_size": c.get("out_path_hash_size"),
                    "path_manual":       bool(c.get("path_manual", False)),
                    "always_flood":      bool(c.get("always_flood", False)),
                    "network":           "mc",
                })
                log.info(f"[MC:{name}] on_path_update: pushed updated path for {pubkey[:12]}")
            except Exception as e:
                log.warning(f"[MC:{name}] on_path_update error: {e}")
            finally:
                _mc_path_refresh_active.discard(config_id)

        _mc_bg_task(_refresh_and_push(), "path_refresh")

    def on_messages_waiting(event):
        """Firmware has queued messages — drain with repeated get_msg calls.
        The library dispatches CONTACT_MSG_RECV / CHANNEL_MSG_RECV for each
        message retrieved, so on_dm / on_chan_msg fire automatically."""
        log.info(f"[MC:{name}] MESSAGES_WAITING — draining queue")
        _mc_bg_task(_drain_mc_queue(mc, config_id, name, reason="event", timeout=5), "drain_event")

    def on_trace_data(event):
        try:
            p = event.payload
            path = p.get("path", [])
            flags = p.get("flags", 0) or 0
            path_hash_size = p.get("path_hash_size")
            if path_hash_size is None:
                # reader.py does not include path_hash_size in res; the low
                # two flag bits are log2 of the hop hash size (Mesh.cpp:50).
                path_hash_size = 1 << (int(flags) & 3)
            # Route-editor "Trace there and back": only the trace's own tag
            # frees the in-flight slot, a foreign TRACE_DATA is ignored.
            _mc_trace_path_data_arrived(config_id, p.get("tag"))
            log.info(f"[MC:{name}] TRACE_DATA tag={p.get('tag')} hops={p.get('path_len',0)} "
                     f"path={[{'hash':n.get('hash','?'),'snr':n.get('snr')} for n in path]}")
            push_to_sse({
                "type":     "mc_trace_data",
                "radio_id": config_id,
                "tag":      p.get("tag"),
                "path_len": p.get("path_len", 0),
                "path_hash_size": path_hash_size,
                "path":     path,   # [{hash, snr}, ...], last entry has only snr (our radio)
                "flags":    flags,
                "auth_hex": p.get("auth", 0).to_bytes(4, 'little').hex(),  # responding node's 4-byte hash (wire byte order)
            })
            if _mc_passive_collection_enabled(config_id):
                # Passive intel: store per-hop observations (quality filter: must have a hash)
                hops = [(str(h.get("hash")), h.get("snr")) for h in path
                        if h.get("hash") and h.get("snr") is not None]
                # One archive snapshot for the whole trace, not one per hop:
                # get_mc_contact_archive() deep-copies every contact per call, so
                # the old per-hop lookup multiplied that by up to 63 hops, inline
                # on the asyncio loop. Same fix as the rx path.
                hop_index = _build_prefix_latlon_index(
                    config_id, {len(h) for h, _ in hops}
                )
                for hop_hash, hop_snr in hops:
                    lat, lon = _latlon_from_index(hop_index, hop_hash)
                    save_passive_obs(
                        config_id, hop_hash, "trace",
                        snr=hop_snr,
                        path_len=p.get("path_len"),
                        path_hash_size=path_hash_size,
                        lat=lat, lon=lon,
                    )
        except Exception as e:
            log.warning(f"[MC:{name}] on_trace_data error: {e}")

    def on_rx_log_data(event):
        try:
            p = event.payload or {}
            _remember_rx_log(config_id, p)
            # Count a heard repeat of one of OUR sent channel messages (proven
            # by channel secret + MAC + exact timestamp/name/text; same row id).
            _mc_handle_heard_repeat(config_id, p, name=name)
            # Heard-log: one row for EVERY raw packet, decoded or not. Formatting
            # + queueing only; no disk I/O on the asyncio thread (see lora_log).
            lora_log.log_mc_rx(name, p)
            noted = _note_advert_copy(config_id, p)
            if noted and noted[2] and (noted[1].get("pushed") or _advert_take_waiting(config_id, noted[0])):
                noted[1]["pushed"] = True
                # A later copy of an advert the UI already shows (another repeater
                # forwarded it): send the full list so the entry can list it too.
                key, rec, _ = noted
                push_to_sse({
                    "type":      "mc_advert_rx",
                    "radio_id":  config_id,
                    "id":        key[:12],
                    "full_key":  key,
                    "advert_rx": _advert_rx_payload(rec),
                })
            if noted and noted[1].get("adv_verified") and noted[1].get("adv_name"):
                key, rec, _ = noted
                # The signature was verified in _note_advert_copy; apply this
                # advert's name to a known contact only when its signed timestamp
                # is newer. No radio re-read is needed. If the ADVERTISEMENT push
                # has not been sent yet, on_advert will include the updated name
                # in its mc_node.
                updated, name_changed = _mc_update_known_contact_advert(
                    config_id, key, rec.get("adv_name"), rec.get("adv_ts")
                )
                if name_changed and updated is not None:
                    _mc_archive_merge_contacts(config_id, {key: dict(updated)})
                    if rec.get("pushed"):
                        # The advert push went out first with the stale name; send
                        # the corrected contact now (no "via": not a second advert
                        # activity-log entry).
                        _mc_push_contact_update(config_id, name, key, updated)
            pubkey_pre = _rx_obs_identity(p)
            rssi = p.get("rssi")
            snr  = p.get("snr")
            # Quality filter: keep anything that carries signal OR path data.
            # Deliberately NOT gated on a sender pubkey — the RX log never carries
            # one (sender identity is inside the encrypted payload), and packets
            # whose sender cannot be named are exactly the overheard traffic a
            # coverage/flow view exists to show.
            has_signal = rssi is not None or snr is not None
            has_path = p.get("path_len") is not None
            if _mc_passive_collection_enabled(config_id) and (has_signal or has_path):
                # Buffer only — this runs inline on the asyncio loop. Both the DB
                # write AND the contact-archive lookup happen on the flusher
                # thread; neither belongs on the hot path. See _queue_rx_obs.
                row = {
                    "pubkey_pre": pubkey_pre,
                    "obs_type": "rx",
                    "ts": _rx_obs_timestamp(p),
                    "rssi": rssi,
                    "snr": snr,
                    "path_len": p.get("path_len"),
                    "path": p.get("path"),
                    "path_hash_size": p.get("path_hash_size"),
                    "payload_type": p.get("payload_typename"),
                    "route_type": p.get("route_typename"),
                }
                # S541 round O (Filip: "Traces take really long time to be drawn
                # after the MSG is received"): the UI used to see a packet only via
                # the 5 s flush + the 5 s poll, while the decoded message arrived on
                # SSE at once. Push the SAME dict that is queued, so a trace starts
                # now and the poll's copy keys identically (ts INTEGER, path TEXT,
                # payload_type TEXT; rssi REAL-or-INT prints the same in JS) and is
                # therefore skipped as already drawn. push_to_sse serialises here,
                # on the caller's thread, and only enqueues a string.
                push_to_sse({"type": "mc_rx_obs", "radio_id": config_id, "row": row})
                _queue_rx_obs(config_id, row)
                _ensure_rx_obs_flusher()
            _enrich_recent_message_from_rx(config_id, p, name)
        except Exception as e:
            log.warning(f"[MC:{name}] on_rx_log_data error: {e}")

    def on_discover_response(event):
        # A repeater's reply to our DISCOVER_REQ (0x8e). Unlike a channel message
        # (MeshCore has no channel-msg ACK), this is a definitive active reply — the
        # repeater heard us HERE and answered. The library decodes it fully, so we
        # read named fields, not raw bytes: RSSI/SNR = how WE heard the reply,
        # SNR_in = how the REPEATER heard US ("heard you"). We reuse the mc_node
        # path so responders land on the map / node list / scan counter exactly like
        # adverts do; via="discover" tags it as an active ping reply for the UI.
        try:
            p = event.payload or {}
            pubkey = p.get("pubkey", "") or ""
            existing = _touch_contact_seen(pubkey) if pubkey else None
            if existing is None:
                existing = {"public_key": pubkey}
            disp_name = existing.get("adv_name") or (pubkey[:8] if pubkey else "?")
            rssi, snr, snr_in = p.get("RSSI"), p.get("SNR"), p.get("SNR_in")
            log.info(f"[MC:{name}] DISCOVER_RESPONSE {disp_name} ({pubkey[:12]}) "
                     f"rssi={rssi} snr={snr} snr_in={snr_in} "
                     f"node_type={p.get('node_type')} tag={p.get('tag')} — heard us")
            # If a Scan/Probe window is open, this reply is one of its results.
            mc_scan_note_discover(config_id, p)
            _push_mc_node({
                "type":          "mc_node",
                "radio_id":      config_id,
                "radio_name":    name,
                "id":            pubkey[:12],
                "full_key":      pubkey,
                "long_name":     existing.get("adv_name", disp_name),
                "short_name":    (existing.get("adv_name") or disp_name or "?")[:4].upper(),
                "latitude":      existing.get("adv_lat") or None,
                "longitude":     existing.get("adv_lon") or None,
                "last_heard_ts": int(time.time()),
                "contact_type":  existing.get("type", 0),
                "network":       "mc",
                "via":           "discover",
                "rssi":          rssi,
                "snr":           snr,
                "snr_in":        snr_in,
                "node_type":     p.get("node_type"),
            })
        except Exception as e:
            log.warning(f"[MC:{name}] on_discover_response error: {e}")

    mc.subscribe(EventType.ADVERTISEMENT,     on_advert)
    mc.subscribe(EventType.CHANNEL_MSG_RECV,  on_chan_msg)
    mc.subscribe(EventType.CONTACT_MSG_RECV,  on_dm)
    mc.subscribe(EventType.NEW_CONTACT,       on_new_contact)
    mc.subscribe(EventType.DISCONNECTED,      on_disconnected)
    mc.subscribe(EventType.STATUS_RESPONSE,   on_status_response)
    mc.subscribe(EventType.PATH_UPDATE,       on_path_update)
    mc.subscribe(EventType.MESSAGES_WAITING,  on_messages_waiting)
    mc.subscribe(EventType.TRACE_DATA,        on_trace_data)
    mc.subscribe(EventType.RX_LOG_DATA,       on_rx_log_data)
    mc.subscribe(EventType.DISCOVER_RESPONSE, on_discover_response)

    def on_ack(event):
        try:
            attrs = getattr(event, "attributes", None) or {}
            payload = getattr(event, "payload", None) or {}
            code = attrs.get("code")
            if not code and isinstance(payload, dict):
                code = payload.get("code")
            _mc_handle_ack(config_id, code, name=name)
        except Exception as e:
            log.warning(f"[MC:{name}] on_ack error: {e}")
    mc.subscribe(EventType.ACK, on_ack)

    def on_binary_response(event):
        try:
            tag = event.attributes.get("tag", "?")
            log.info(f"[MC:{name}] BINARY_RESPONSE: tag={tag} data_len={len(event.payload.get('data',''))//2}B")
        except Exception as e:
            log.warning(f"[MC:{name}] on_binary_response error: {e}")
    mc.subscribe(EventType.BINARY_RESPONSE, on_binary_response)

    def on_debug_event(event):
        if config_id in _mc_debug_flags:
            log.info(f"[MC:{name}] DBG_EVENT: {event.type.name} | {event.payload}")
    mc.subscribe(None, on_debug_event)   # None = catch ALL event types


def connect_mc_node(node_cfg):
    """Sync wrapper — submit connect coroutine to the MC loop."""
    config_id = node_cfg["id"]
    archived_contacts = get_mc_contact_archive(config_id)
    with mc_connections_lock:
        mc_connections.setdefault(config_id, {
            "mc": None, "status": "disconnected",
            "status_ts": time.time(),
            "config": node_cfg, "node_id": "",
            "node_info": {}, "contacts": dict(archived_contacts), "live_contacts": {},
        })
        mc_connections[config_id]["config"] = node_cfg
        if not mc_connections[config_id].get("contacts"):
            mc_connections[config_id]["contacts"] = dict(archived_contacts)
    try:
        run_mc(_connect_mc_node_async(node_cfg), timeout=120)
    except Exception as e:
        log.warning(f"[MC:{node_cfg.get('name', config_id)}] connect_mc_node failed: {e}")
        _mark_mc_disconnected(config_id)


# ---------------------------------------------------------------------------
# Reconnect loop
# ---------------------------------------------------------------------------

def _mc_reconnect_items(now=None, stale_connect_secs=120):
    """Return enabled MC nodes that should reconnect, clearing stale connecting states."""
    now = time.time() if now is None else now
    with mc_connections_lock:
        items = []
        for cid, v in mc_connections.items():
            if not v.get("config", {}).get("enabled", True):
                continue
            status = v.get("status")
            if status == "connected":
                continue
            if status == "connecting":
                age = now - float(v.get("status_ts") or now)
                if age < stale_connect_secs:
                    continue
                log.warning(f"[MC:{v.get('config', {}).get('name', cid)}] Connect stuck for {int(age)}s; retrying")
                v["status"] = "disconnected"
                v["mc"] = None
            items.append((cid, v["config"]))
        return items


def reconnect_mc_loop():
    """Background thread — retries disconnected MC nodes every 15 seconds."""
    while True:
        time.sleep(15)
        items = _mc_reconnect_items()
        for config_id, node_cfg in items:
            log.info(f"[MC:{node_cfg.get('name', config_id)}] Reconnecting...")
            threading.Thread(target=connect_mc_node, args=(node_cfg,), daemon=True).start()


def mc_watchdog_loop():
    """Background thread — detects USB unplug for connected MC nodes within ~3 s.

    The meshcore library relies on asyncio I/O events to detect serial
    disconnection; if no data is flowing at unplug time the event can be
    delayed by tens of seconds.  This watchdog checks the physical USB port
    every 3 s and forces an immediate disconnect + SSE push when it's gone,
    mirroring the fast indicator behaviour of the MT side.
    """
    import serial.tools.list_ports as list_ports
    import os

    while True:
        time.sleep(3)
        with mc_connections_lock:
            items = [
                (cid, v.get("port"), v.get("config", {}), v.get("config", {}).get("name", cid))
                for cid, v in mc_connections.items()
                if v.get("status") == "connected"
                and (v.get("config", {}).get("type") or "serial") == "serial"
            ]

        for config_id, port, config, name in items:
            usb_serial = config.get("usb_serial", "")
            gone = False

            if usb_serial:
                # Prefer USB serial number check — survives port renaming
                gone = not any(p.serial_number == usb_serial for p in list_ports.comports())
            elif port:
                gone = not os.path.exists(port)

            if gone:
                log.warning(f"[MC:{name}] USB device gone — marking disconnected")
                _mark_mc_disconnected(config_id)
                push_to_sse({"type": "mc_status", "radio_id": config_id,
                             "status": "disconnected", "status_ts": time.time(), "name": name})


# ---------------------------------------------------------------------------
# Send helpers (called from Flask routes via run_mc())
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Internal async helpers
# ---------------------------------------------------------------------------

def _get_mc(config_id):
    """Return (mc, state) under lock, or raise RuntimeError if not connected."""
    with mc_connections_lock:
        state = mc_connections.get(config_id, {})
        mc = state.get("mc")
    if mc is None:
        raise RuntimeError("Not connected")
    return mc, state


async def _set_path_hash_mode_on_mc(mc, preferred_mode):
    last_error = None
    for mode in _path_hash_mode_attempts(preferred_mode):
        try:
            await mc.commands.set_path_hash_mode(mode)
            return {
                "requested": _valid_path_hash_mode(preferred_mode),
                "applied": mode,
                "fallback": mode != _valid_path_hash_mode(preferred_mode),
            }
        except Exception as e:
            last_error = e
    raise last_error or RuntimeError("Could not set MC path hash mode")


async def _set_path_hash_mode_async(config_id, preferred_mode):
    mc, _ = _get_mc(config_id)
    result = await _set_path_hash_mode_on_mc(mc, preferred_mode)
    with mc_connections_lock:
        if config_id in mc_connections:
            info = mc_connections[config_id].setdefault("node_info", {})
            info["path_hash_mode"] = result["applied"]
            cfg = mc_connections[config_id].setdefault("config", {})
            cfg["path_hash_mode"] = result["applied"]
    return result


async def _send_chan_msg_async(config_id, chan_idx, text, timestamp=None):
    mc, _ = _get_mc(config_id)
    if timestamp is None:
        return await mc.commands.send_chan_msg(chan_idx, text)
    # Pin the on-air timestamp to the row's own ts so a heard repeat can be
    # matched exactly (the library otherwise picks int(time.time()) itself).
    return await mc.commands.send_chan_msg(chan_idx, text, timestamp=timestamp)


async def _send_dm_async(config_id, pubkey_prefix, text):
    mc, _ = _get_mc(config_id)
    _mc_refuse_self_key(config_id, pubkey_prefix, "send a direct message to")
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    full_key, contact = _resolve_mc_contact(contacts, pubkey_prefix)
    await _force_contact_flood_if_configured(mc, config_id, full_key, contact, "DM")
    return await mc.commands.send_msg(contact, text)


def _resolve_mc_contact(contacts, pubkey_prefix):
    if not pubkey_prefix:
        raise ValueError("Contact id is required")
    prefix = str(pubkey_prefix).strip().lower()
    matches = [k for k in contacts.keys() if str(k).lower().startswith(prefix)]
    if not matches:
        raise ValueError(f"Contact {pubkey_prefix} not found")
    if len(matches) > 1:
        raise ValueError(f"Contact prefix {pubkey_prefix} is ambiguous")
    full_key = matches[0]
    contact = dict(contacts[full_key] or {})
    contact["public_key"] = full_key
    return full_key, contact


def _mc_self_own_key(config_id):
    """The radio's own full public key from SELF_INFO, or '' when unknown."""
    with mc_connections_lock:
        info = (mc_connections.get(config_id, {}) or {}).get("node_info") or {}
    raw = info.get("public_key") or info.get("pubkey") or ""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.hex()
    key = str(raw or "").strip().lower()
    return key if _mc_valid_pubkey(key) else ""


def _mc_key_is_self(candidate, own_key):
    """True when a contact id/key names the radio's own node (full key or prefix)."""
    cand = str(candidate or "").strip().lower()
    own = str(own_key or "").strip().lower()
    if not cand or not own:
        return False
    return cand == own or (len(cand) >= 6 and own.startswith(cand)) or (len(own) >= 6 and cand.startswith(own))


def _mc_refuse_self_key(config_id, candidate, action="use"):
    if _mc_key_is_self(candidate, _mc_self_own_key(config_id)):
        raise ValueError(f"Cannot {action} the radio's own node.")


def _remote_dst_type(contact):
    """Destination type for meshcore's send_cmd().

    send_cmd() reads `dst["type"]` whenever `dst_type` is not given; on a bare
    hex string that raised `TypeError: string indices must be integers, not
    'str'` BEFORE anything was sent. That was every remote command on the live
    app: 2026-10-16, `POST /api/mc/<radio>/remote/<node>/command` -> 500, while
    the read path (binary requests, no send_cmd) kept working. So the whole
    Manage panel — Set buttons, region presets, Home?/Default? — was dead.

    The destination is therefore built as a contact dict in
    _remote_command_async (which is also what stops the library from taking its
    `dst_type=` else-branch: that branch warns and forces REPEATER, ignoring the
    value given). This helper supplies the `type` for that dict: prefer the type
    the radio reported (a repeater vs a room server decides whether the firmware
    parses the text as CLI data or a CLI command) and fall back to REPEATER,
    which is the library's own default.
    """
    try:
        value = int((contact or {}).get("type"))
    except (TypeError, ValueError):
        return AdvType.REPEATER.value
    return value


async def _set_contact_path_async(config_id, pubkey_prefix, hop_prefixes=None, clear=False, path_hash_mode=None):
    mc, _ = _get_mc(config_id)
    _mc_refuse_self_key(config_id, pubkey_prefix, "set a route to")
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))

    full_key, contact = _resolve_mc_contact(contacts, pubkey_prefix)
    if not clear and _contact_always_flood(contact):
        raise ValueError("Always flood is on for this contact. Turn it off before setting a path.")

    if clear:
        result = await mc.commands.reset_path(full_key)
    else:
        hop_prefixes = list(hop_prefixes or [])
        if path_hash_mode is None:
            path_hash_mode = _configured_path_hash_mode(config_id)
            if path_hash_mode is None:
                path_hash_mode = await mc.commands.get_path_hash_mode()

        result = None
        last_error = None
        for mode in _path_hash_mode_attempts(path_hash_mode):
            try:
                hash_chars = (mode + 1) * 2
                path_hex_parts = []
                for hop_prefix in hop_prefixes:
                    hop_full_key, _ = _resolve_mc_contact(contacts, hop_prefix)
                    path_hex_parts.append(hop_full_key[:hash_chars])
                result = await mc.commands.change_contact_path(
                    dict(contact),
                    "".join(path_hex_parts),
                    path_hash_mode=mode,
                )
                path_hash_mode = mode
                break
            except Exception as e:
                last_error = e
        if result is None:
            raise last_error or RuntimeError("Could not update contact path")

    # Stamp path_manual BEFORE the contact refresh so the merge preserves the flag.
    # clear=True → user is explicitly removing the manual path → revert to flood behaviour.
    # clear=False → user explicitly chose a path → protect it from force-flood clearing.
    is_manual = not clear
    with mc_connections_lock:
        if config_id in mc_connections:
            for bucket in ("contacts", "live_contacts"):
                existing = mc_connections[config_id].get(bucket, {}).get(full_key)
                if existing is not None:
                    existing["path_manual"] = is_manual

    refreshed = await _get_contacts_async(config_id)
    if refreshed is None:
        raise RuntimeError("Contact path updated but refresh timed out")

    with mc_connections_lock:
        updated_contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    _, updated_contact = _resolve_mc_contact(updated_contacts, full_key)
    # Re-stamp in case contact was newly created and wasn't in cache before the refresh
    updated_contact["path_manual"] = is_manual
    return updated_contact, result


def _mc_contact_always_flood_update(config_id, full_key, contact, always_flood, clear_path=False):
    """Persist OM's per-contact Always flood state in runtime state + archive.

    OM-owned only: this is never written into the radio contact record. Turning
    the flag on also clears path_manual and the local out_path copy, matching
    the one reset_path the caller sends to the radio.
    """
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if state is not None:
            for bucket in ("contacts", "live_contacts"):
                existing = (state.get(bucket) or {}).get(full_key)
                if existing is None:
                    continue
                existing["always_flood"] = bool(always_flood)
                if clear_path:
                    existing["path_manual"] = False
                    existing["out_path_len"] = -1
                    existing["out_path"] = ""
    with _mc_contact_archive_lock:
        archive = _mc_archive_load_locked()
        radio_key = str(config_id)
        radio_archive = archive.setdefault(radio_key, {})
        existing = radio_archive.get(full_key)
        if existing is None:
            existing = _mc_copy_contact(contact or {})
            existing.setdefault("public_key", full_key)
        existing["always_flood"] = bool(always_flood)
        if clear_path:
            existing["path_manual"] = False
            existing["out_path_len"] = -1
            existing["out_path"] = ""
        radio_archive[full_key] = existing
        archive[radio_key] = radio_archive
        _mc_archive_save_locked()


async def _set_contact_always_flood_async(config_id, pubkey_prefix, enabled):
    """Turn the per-contact Always flood flag on or off.

    ON resets the radio's stored path once (a local radio command, not a TX)
    and clears path_manual. OFF restores nothing: the radio learns a path again
    or the user sets one.
    """
    mc, _ = _get_mc(config_id)
    _mc_refuse_self_key(config_id, pubkey_prefix, "set Always flood on")
    with mc_connections_lock:
        state = mc_connections.get(config_id, {}) or {}
        contacts = dict(state.get("contacts", {}) or {})
        live_contacts = dict(state.get("live_contacts", {}) or {})
    archive_contacts = get_mc_contact_archive(config_id)
    lookup = _merge_mc_contacts(archive_contacts, live_contacts)
    lookup = _merge_mc_contacts(lookup, contacts)
    full_key, contact = _resolve_mc_contact(lookup, pubkey_prefix)

    enabled = bool(enabled)
    previously = _contact_always_flood(contact)
    reset_path = False
    if enabled and not previously:
        result = await mc.commands.reset_path(full_key)
        reset_path = True
        if getattr(result, "type", None) == EventType.ERROR:
            payload = getattr(result, "payload", {}) or {}
            if payload.get("error_code") == 2 or payload.get("code_string") == "ERR_CODE_NOT_FOUND":
                log.info(
                    f"[MC:{config_id}] reset_path NOT_FOUND for {full_key[:12]} "
                    f"while turning Always flood ON — no stored path on the radio"
                )
            else:
                _raise_if_mc_error(result, "Always flood path reset")

    _mc_contact_always_flood_update(
        config_id, full_key, contact, enabled, clear_path=enabled,
    )
    updated_contact = dict(contact)
    updated_contact["public_key"] = full_key
    updated_contact["always_flood"] = enabled
    if enabled:
        updated_contact["path_manual"] = False
        updated_contact["out_path_len"] = -1
        updated_contact["out_path"] = ""

    log.info(
        f"[MC:{config_id}] Always flood {'ON' if enabled else 'OFF'} for {full_key[:12]} "
        f"(reset_path={'yes' if reset_path else 'no'})"
    )
    with mc_connections_lock:
        state = mc_connections.get(config_id, {}) or {}
        radio_name = state.get("name", config_id)
    _push_mc_node({
        "type":             "mc_node",
        "radio_id":         config_id,
        "radio_name":       radio_name,
        "id":               full_key[:12],
        "full_key":         full_key,
        "long_name":        updated_contact.get("adv_name") or updated_contact.get("long_name") or full_key[:8],
        "short_name":       (updated_contact.get("adv_name") or updated_contact.get("long_name") or "?")[:4].upper(),
        "latitude":         updated_contact.get("adv_lat") or updated_contact.get("latitude") or None,
        "longitude":        updated_contact.get("adv_lon") or updated_contact.get("longitude") or None,
        "last_heard_ts":    _mc_contact_seen_ts(updated_contact),
        "out_path_len":     updated_contact.get("out_path_len", -1),
        "out_path":         updated_contact.get("out_path", ""),
        "out_path_hash_mode": updated_contact.get("out_path_hash_mode"),
        "out_path_hash_size": updated_contact.get("out_path_hash_size"),
        "path_manual":      bool(updated_contact.get("path_manual", False)),
        "always_flood":     enabled,
        "contact_type":     updated_contact.get("type", 0),
        "network":          "mc",
    })
    return updated_contact, {"reset_path": reset_path}


# Tracks in-flight background advert tasks per radio — prevents stacking.
_advert_tasks: dict = {}
_statusreq_tasks: dict = {}
# Firmware that answered the legacy status request with ERR_CODE_NOT_FOUND does
# not implement CMD 27 (MeshCore 1.18 companions). Remember that per radio so the
# next ping skips the doomed attempt (see _mc_try_legacy_statusreq).
_mc_legacy_statusreq_unsupported = set()


async def _send_advert_async(config_id, flood=False):
    """Schedule advert as a background fire-and-forget task.

    On a dense mesh (60+ contacts, narrow BW, high CR), the ESP32 must wait
    for an airtime window before TX completes and returns OK.  That can easily
    exceed 10 s, causing our run_mc timeout to fire.  Each timeout leaves the
    command queued in the ESP32; subsequent commands pile up behind it and also
    time out — a cascading failure.

    Fix: submit the advert to the asyncio loop as a detached background task.
    We return immediately, while the task waits up to the library's 75 s
    default_timeout for the OK response.  If an advert is already in-flight
    for this radio we skip the new one (no stacking).
    """
    # Skip if an advert is already in-flight for this radio
    existing = _advert_tasks.get(config_id)
    if existing is not None and not existing.done():
        log.info(f"[MC:{config_id}] advert already in-flight, skipping duplicate")
        return {"status": "in_progress", "flood": bool(flood)}

    mc, _ = _get_mc(config_id)

    async def _do_advert():
        try:
            # Silent Running must gate the TX itself, not only the caller: this
            # task is detached, so the flag can flip between schedule and send.
            if not _mc_tx_allowed_soft(f"advert TX (flood={flood})"):
                return
            # Re-assert the default scope right before TX. The advert task runs
            # detached (fire-and-forget), so a channel send on another thread may
            # have swapped the device's single scope slot after the sync wrapper
            # released its lock. On this one event loop, nothing can run between
            # the assert's completion and the TX below (no await in between), so
            # assert+TX is atomic here — the advert goes out under the default.
            configured_default = _mc_configured_scope(config_id)
            if configured_default is not None and _mc_scope_cache.get(config_id) != configured_default:
                await _assert_mc_scope_async(config_id, configured_default)
            result = await mc.commands.send_advert(flood=flood)
            if result.type.name == "OK":
                log.info(f"[MC:{config_id}] advert TX confirmed (flood={flood})")
            else:
                log.warning(f"[MC:{config_id}] advert returned non-OK: {result.type} {result.payload}")
        except Exception as e:
            log.warning(f"[MC:{config_id}] background advert failed: {e}")
        finally:
            _advert_tasks.pop(config_id, None)

    task = _mc_bg_task(_do_advert(), f"advert:{config_id}")
    _advert_tasks[config_id] = task
    return {"status": "queued", "flood": bool(flood)}


async def _remove_contact_async(config_id, pubkey_prefix):
    mc, _ = _get_mc(config_id)
    _mc_refuse_self_key(config_id, pubkey_prefix, "remove")
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
        live_contacts = dict(mc_connections.get(config_id, {}).get("live_contacts", {}))
    full_key, _contact = _resolve_mc_contact(contacts, pubkey_prefix)
    if full_key not in live_contacts:
        _mc_remove_local_contact(config_id, full_key)
        return None
    result = await mc.commands.remove_contact(full_key)
    if result and result.type.name == "OK":
        _mc_remove_local_contact(config_id, full_key)
    return result


def remove_mc_contact(config_id, pubkey_prefix, timeout=10):
    _mc_refuse_self_key(config_id, pubkey_prefix, "remove")
    with mc_connections_lock:
        state = mc_connections.get(config_id, {})
        contacts = dict(state.get("contacts", {}) or {})
        live_contacts = dict(state.get("live_contacts", {}) or {})
        mc = state.get("mc")
    archive_contacts = get_mc_contact_archive(config_id)
    lookup_contacts = _merge_mc_contacts(archive_contacts, contacts)
    full_key, _contact = _resolve_mc_contact(lookup_contacts, pubkey_prefix)
    if mc is None or full_key not in live_contacts:
        _mc_remove_local_contact(config_id, full_key)
        return None
    return run_mc(_remove_contact_async(config_id, pubkey_prefix), timeout=timeout)


async def _remove_mc_radio_only_async(config_id, full_key):
    """Remove a contact from the DEVICE only (radio scope). OM's archive and
    merged state keep the contact, so it stays visible as 'app only'.

    ERR_CODE_NOT_FOUND from the device (error code 2) means the radio holds no
    contact under that key. That is not a failure to report: it is the answer,
    and it also proves OverMesh's live set was stale, because the contact was
    listed as "radio". So the state is reconciled and the caller is told, rather
    than showing Filip a device error he cannot act on (S504).
    """
    mc, _ = _get_mc(config_id)
    _mc_refuse_self_key(config_id, full_key, "remove")
    result = await mc.commands.remove_contact(full_key)
    rtype = getattr(getattr(result, "type", None), "name", None)
    payload = getattr(result, "payload", {}) or {}
    not_found = rtype == "ERROR" and (
        payload.get("error_code") == 2 or payload.get("code_string") == "ERR_CODE_NOT_FOUND"
    )
    if rtype == "ERROR" and not not_found:
        raise RuntimeError(f"Device rejected contact removal: {payload}")
    with mc_connections_lock:
        state = mc_connections.get(config_id, {})
        state.get("live_contacts", {}).pop(full_key, None)
        # 'contacts' (merged with archive) keeps the entry on purpose — the
        # contact still exists in OM and should list as app-only afterwards.
    if not_found:
        log.info(
            f"[MC:{config_id}] radio has no contact {full_key[:12]} any more "
            f"(ERR_CODE_NOT_FOUND); OM state reconciled, contact is app-only now"
        )
        return {"ok": True, "reconciled": True, "reason": "not_on_radio"}
    return {"ok": True, "reconciled": False}


def remove_mc_contact_scoped(config_id, pubkey_prefix, scope="all", timeout=10):
    """Scoped MC contact removal for the Nodes-tab delete popup.

    scope='all'   -> device + OM archive/local (previous behaviour).
    scope='app'   -> OM only (archive + local state); the device keeps it and
                     the next poll will show it again as a radio contact.
    scope='radio' -> device only; OM keeps it and lists it as 'app only'.
    """
    scope = (scope or "all").lower()
    if scope not in ("all", "app", "radio"):
        raise ValueError(f"invalid scope: {scope}")
    _mc_refuse_self_key(config_id, pubkey_prefix, "remove")
    with mc_connections_lock:
        state = mc_connections.get(config_id, {})
        contacts = dict(state.get("contacts", {}) or {})
        live_contacts = dict(state.get("live_contacts", {}) or {})
        mc = state.get("mc")
    archive_contacts = get_mc_contact_archive(config_id)
    lookup_contacts = _merge_mc_contacts(archive_contacts, contacts)
    full_key, _contact = _resolve_mc_contact(lookup_contacts, pubkey_prefix)
    if scope == "all":
        return remove_mc_contact(config_id, pubkey_prefix, timeout=timeout)
    if scope == "app":
        _mc_remove_local_contact(config_id, full_key)
        return None
    # scope == "radio"
    if mc is None:
        raise RuntimeError("MC radio not connected")
    if full_key not in live_contacts:
        return None  # not on the device — nothing to remove there
    return run_mc(_remove_mc_radio_only_async(config_id, full_key), timeout=timeout)


async def _clear_mc_all_contacts_async(config_id):
    mc, _ = _get_mc(config_id)
    own_key = _mc_self_own_key(config_id)
    with mc_connections_lock:
        live_contacts = dict(mc_connections.get(config_id, {}).get("live_contacts", {}) or {})
    removed = 0
    errors = 0
    for full_key in list(live_contacts.keys()):
        if _mc_key_is_self(full_key, own_key):
            continue  # never remove the radio's own node
        try:
            result = await mc.commands.remove_contact(full_key)
            if result and result.type.name == "OK":
                _mc_remove_local_contact(config_id, full_key)
                removed += 1
            else:
                errors += 1
        except Exception:
            errors += 1
    # Clear remaining local state and archive even if some removes failed,
    # but never drop the radio's own node (mirrors MT reset keeping is_local=0).
    keep_self = lambda k: bool(own_key) and _mc_key_is_self(k, own_key)
    with mc_connections_lock:
        state = mc_connections.get(config_id, {})
        state["contacts"] = {k: v for k, v in (state.get("contacts") or {}).items() if keep_self(k)}
        state["live_contacts"] = {k: v for k, v in (state.get("live_contacts") or {}).items() if keep_self(k)}
    with _mc_contact_archive_lock:
        archive = _mc_archive_load_locked()
        old = archive.get(str(config_id)) or {}
        kept = {k: v for k, v in old.items() if keep_self(k)}
        if kept:
            archive[str(config_id)] = kept
        else:
            archive.pop(str(config_id), None)
        _mc_archive_save_locked()
    log.info(f"[MC:{config_id}] clear_all_contacts: removed={removed} errors={errors}")
    return {"removed": removed, "errors": errors}


def clear_mc_all_contacts(config_id, timeout=120):
    return run_mc(_clear_mc_all_contacts_async(config_id), timeout=timeout)


def enable_mc_debug(config_id, duration=60):
    """Enable verbose event logging for one MC radio for `duration` seconds.
    Logs EVERY event dispatched from the serial reader at INFO level so it appears
    in the regular app log — use to diagnose missing STATUS_RESPONSE / ping issues.
    Also writes raw library-level debug bytes (serial framing, packet parsing) to
    /tmp/overmesh-meshcore-raw.log so we can see if packets arrive at all."""
    meshcore_log = logging.getLogger("meshcore")
    deadline = time.time() + max(1, int(duration))
    with _mc_debug_lock:
        _mc_debug_flags.add(config_id)
        _mc_debug_until[config_id] = max(deadline, _mc_debug_until.get(config_id, 0))
        _mc_ensure_debug_logging_locked(meshcore_log)
    log.info(f"[MC:{config_id}] Debug event logging ON for {duration}s — raw bytes → /tmp/overmesh-meshcore-raw.log")

    def _stop():
        time.sleep(duration)
        still_enabled = False
        with _mc_debug_lock:
            expires_at = _mc_debug_until.get(config_id, 0)
            if expires_at and time.time() < expires_at:
                still_enabled = True
            else:
                _mc_debug_until.pop(config_id, None)
                _mc_debug_flags.discard(config_id)
                if not _mc_debug_until:
                    _mc_disable_debug_logging_locked(meshcore_log)
        if still_enabled:
            remaining = max(1, int(round(expires_at - time.time())))
            log.info(f"[MC:{config_id}] Debug event logging extended — {remaining}s remaining.")
        else:
            log.info(f"[MC:{config_id}] Debug event logging OFF.")

    threading.Thread(target=_stop, daemon=True).start()


async def _import_contact_async(config_id, card_data=None, contact_dict=None):
    """Import a contact — either from raw card bytes or a parsed contact dict.

    card_data path: uses import_contact (0x12), requires newer firmware.
    contact_dict path: uses add_contact (0x09), works on all firmware versions.
    """
    mc, _ = _get_mc(config_id)
    if contact_dict is not None:
        result = await mc.commands.add_contact(contact_dict)
    else:
        result = await mc.commands.import_contact(card_data)
    if result is None or result.type.name not in ("OK",):
        raise RuntimeError(f"import_contact returned: {result.type if result else 'None'} {getattr(result, 'payload', '')}")
    # An explicit import name is an operator choice: version it above any older
    # advert so the refresh merge cannot keep a stale contact name instead.
    if contact_dict:
        imported_key = str(contact_dict.get("public_key") or "").lower()
        imported_name = _mc_advert_display_name(contact_dict.get("adv_name"))
        if imported_key and imported_name:
            with mc_connections_lock:
                state = mc_connections.get(config_id) or {}
                existing = (state.get("contacts") or {}).get(imported_key)
                if existing is not None:
                    prev_ver = _mc_adv_name_version(existing)
                    existing["adv_name"] = imported_name
                    existing["adv_name_ts"] = max(int(time.time()), prev_ver + 1)
    # Refresh contacts so the new entry shows up in our in-memory list
    await _get_contacts_async(config_id)
    # No advert here: manual-only since 2026-10-16 (Filip, S453). This call used to flood
    # an advert so the freshly imported node learned our pubkey (MeshCore STATUS_RESPONSE
    # needs it for ECDH). If a ping to a newly imported contact goes unanswered, press
    # Advert once first — that is the accepted trade for never transmitting unprompted.
    log.info(f"[MC:{config_id}] import_contact: contact added, no advert sent (manual-only policy) — press Advert if the remote must learn our pubkey")
    return result


async def _export_contact_uri_async(config_id, pubkey_prefix):
    mc, _ = _get_mc(config_id)
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}) or {})
    full_key, _contact = _resolve_mc_contact(contacts, pubkey_prefix)
    result = await mc.commands.export_contact(full_key)
    if result is None or result.type != EventType.CONTACT_URI:
        raise RuntimeError(f"export_contact returned: {result.type if result else 'None'} {getattr(result, 'payload', '')}")
    uri = (result.payload or {}).get("uri")
    if not uri:
        raise RuntimeError("Device did not return a contact URI")
    return uri


# MeshCore firmware contact name field: ContactInfo.name is char[32] and the
# companion contact wire format carries a fixed 32-byte (NUL-padded) adv_name
# (meshcore-python pads .encode().hex() to 64 hex chars). Cap imports at 32
# UTF-8 bytes, cutting on a code-point boundary.
MC_CONTACT_NAME_MAX_BYTES = 32
MC_CONTACT_KEY_ERROR = "The key must be 64 hex characters."
MC_CONTACT_TYPE_ERROR = "Unknown contact type."
MC_CONTACT_FORMAT_ERROR = "Paste a meshcore:// link or <key:type:name>."
_MC_CONTACT_KEY_RE = re.compile(r"[0-9a-fA-F]{64}")
_MC_CONTACT_BRACKET_RE = re.compile(r"<([^<>]+)>")


def _mc_cap_contact_name(name):
    """Trim a contact name and cap it at the firmware's 32-byte name field."""
    name = (name or "").strip()
    if len(name.encode("utf-8")) <= MC_CONTACT_NAME_MAX_BYTES:
        return name
    kept = []
    used = 0
    for ch in name:
        size = len(ch.encode("utf-8"))
        if used + size > MC_CONTACT_NAME_MAX_BYTES:
            break
        kept.append(ch)
        used += size
    return "".join(kept).strip()


def parse_mc_contact_link(link):
    """Parse meshcore://contact/add?name=X&public_key=Y&type=Z -> (name, key, type)."""
    from urllib.parse import urlparse, parse_qs
    parsed = urlparse(link.replace("meshcore://", "https://meshcore/", 1))
    params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    pubkey_hex = params.get("public_key", "").strip().lower()
    name       = params.get("name", "").strip()
    type_val   = params.get("type", "0").strip()
    if not pubkey_hex:
        raise ValueError("Share link missing public_key parameter")
    if len(pubkey_hex) != 64 or not all(c in "0123456789abcdef" for c in pubkey_hex):
        raise ValueError("public_key must be exactly 64 hex characters (32 bytes)")
    if not name:
        raise ValueError("Share link missing name parameter")
    try:
        type_byte = int(type_val) & 0xFF
    except ValueError:
        type_byte = 0
    return name, pubkey_hex, type_byte


def _mc_parse_bracket_token(body):
    """Validate one '<PUBKEY:TYPE:NAME>' body -> (name, public_key, type)."""
    key_part, sep1, rest = body.partition(":")
    if not sep1:
        return None
    type_part, sep2, name_part = rest.partition(":")
    if not sep2:
        return None
    if not _MC_CONTACT_KEY_RE.fullmatch(key_part):
        raise ValueError(MC_CONTACT_KEY_ERROR)
    if type_part not in ("1", "2", "3", "4"):
        raise ValueError(MC_CONTACT_TYPE_ERROR)
    name = _mc_cap_contact_name(name_part)
    if not name:
        raise ValueError(MC_CONTACT_FORMAT_ERROR)
    return name, key_part.lower(), int(type_part)


def parse_mc_contact_text(text):
    """Parse '<PUBKEY:TYPE:NAME>' (optional < >) into (name, public_key, type).

    PUBKEY = exactly 64 hex chars (case-insensitive, stored lowercase),
    TYPE = 1-4 (MeshCore advert types), NAME = everything after the second
    colon (may contain ':' and spaces), trimmed and capped at the firmware's
    32-byte contact name field. Surrounding whitespace is allowed, and the
    token may sit inside a longer line: the first <...> whose body has the
    key:type:name shape is used.
    """
    raw = (text or "").strip()
    if not raw:
        raise ValueError(MC_CONTACT_FORMAT_ERROR)

    first_error = None
    for m in _MC_CONTACT_BRACKET_RE.finditer(raw):
        body = m.group(1)
        if body.count(":") < 2:
            continue  # not a <key:type:name> token; keep looking in the line
        try:
            return _mc_parse_bracket_token(body)
        except ValueError as e:
            if first_error is None:
                first_error = e
    if first_error is not None:
        raise first_error

    # Bare form: the whole trimmed text without < >.
    if raw.count(":") >= 2:
        return _mc_parse_bracket_token(raw)
    raise ValueError(MC_CONTACT_FORMAT_ERROR)


def _mc_contact_import_dict(name, pubkey_hex, type_byte):
    """Contact dict for the shared add_contact (0x09) import path."""
    return {
        "public_key":          pubkey_hex,
        "type":                type_byte,
        "flags":               0,
        "out_path":            "",
        "out_path_len":        -1,
        "out_path_hash_mode":  0,
        "adv_name":            name,
        "last_advert":         0,
        "adv_lat":             0.0,
        "adv_lon":             0.0,
    }


def import_mc_contact(config_id, share_link_or_hex, timeout=15):
    """Import a contact from a meshcore:// link, hex blob or <key:type:name> text."""
    _ensure_mc_tx_allowed("MC contact import")
    raw = share_link_or_hex.strip()
    # New URI format: meshcore://contact/add?name=X&public_key=Y&type=Z
    if raw.lower().startswith("meshcore://contact/add"):
        name, pubkey_hex, type_byte = parse_mc_contact_link(raw)
    elif raw.lower().startswith("meshcore://") or (raw and all(c in "0123456789abcdefABCDEF" for c in raw)):
        # Legacy format: meshcore:// + raw hex blob (or bare hex) → import_contact (0x12)
        if raw.lower().startswith("meshcore://"):
            raw = raw[len("meshcore://"):]
        try:
            card_data = bytes.fromhex(raw)
        except ValueError:
            raise ValueError("Invalid share link: could not hex-decode the payload")
        if len(card_data) < 33:
            raise ValueError("Share link payload too short to be a valid contact card")
        return run_mc(_import_contact_async(config_id, card_data=card_data), timeout=timeout)
    else:
        # Text form: <PUBKEY:TYPE:NAME> (optional surrounding < >)
        name, pubkey_hex, type_byte = parse_mc_contact_text(raw)
    # Both meshcore://contact/add and <key:type:name> meet here: one own-key
    # check, one contact dict, one radio command (add_contact 0x09), one result
    # handler and contact refresh inside _import_contact_async.
    if _mc_key_is_self(pubkey_hex, _mc_self_own_key(config_id)):
        raise ValueError("That's this radio's own key: nothing to import.")
    contact_dict = _mc_contact_import_dict(name, pubkey_hex, type_byte)
    return run_mc(_import_contact_async(config_id, contact_dict=contact_dict), timeout=timeout)


def export_mc_contact_uri(config_id, pubkey_prefix, timeout=15):
    """Export a contact from a connected MC radio as an official meshcore:// URI."""
    return run_mc(_export_contact_uri_async(config_id, pubkey_prefix), timeout=timeout)


async def _send_statusreq_async(config_id, pubkey_prefix):
    """Schedule status request as a background fire-and-forget task.

    Same issue as advert: on a dense mesh (60+ contacts, narrow BW, high CR)
    the ESP32 must wait for airtime before MSG_SENT, easily exceeding run_mc's
    10s timeout.  That causes the route to return 400, the frontend clears
    _mcStatusReqPending, and any later STATUS_RESPONSE via SSE is ignored.

    Fix: validate the contact exists immediately (raises ValueError if not found),
    then submit the actual send as a background asyncio task and return right away.
    Before sending the STATUS request, flood-advertise our identity once more so
    the remote can refresh our pubkey in NVS. In the field this is the common
    failure mode: the request is transmitted successfully, but the far end does
    not return STATUS_RESPONSE because it cannot decrypt / route the reply.

    The STATUS_RESPONSE still arrives via the normal SSE subscription.
    """
    mc, _ = _get_mc(config_id)
    _mc_refuse_self_key(config_id, pubkey_prefix, "ping")
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    full_key, contact = _resolve_mc_contact(contacts, pubkey_prefix)

    task_key = f"{config_id}:{pubkey_prefix[:12]}"
    existing = _statusreq_tasks.get(task_key)
    if existing is not None and not existing.done():
        log.info(f"[MC:{config_id}] statusreq to {pubkey_prefix} already in-flight, skipping")
        return

    log.info(f"[MC:{config_id}] statusreq scheduling background task for {pubkey_prefix[:12]}")

    async def _do_statusreq():
        try:
            log.info(f"[MC:{config_id}] statusreq background task started for {pubkey_prefix[:12]}")
            # No pre-advert: manual-only since 2026-10-16 (Filip, S453). This used to flood
            # an advert before every ping so a repeater that had rebooted would still have
            # our pubkey (STATUS_RESPONSE is ECDH: the remote must know us to answer).
            # Consequence, accepted by Filip: if a ping comes back empty, press Advert once
            # and ping again. The 1.2 s propagation sleep that served the advert is gone too.
            # Binary send_binary_req (opcode 0x32) — fire-and-forget send.
            # Response arrives asynchronously as BINARY_RESPONSE (0x8C) → reader dispatches
            # STATUS_RESPONSE event with tag → caught by on_status_response.
            # 0x1b legacy tested: same result (MSG_SENT but no response from ERA-2), confirming
            # the issue is ERA-2's NVS not containing EDC-3's pubkey, not the protocol.
            result = await mc.commands.send_binary_req(contact, BinaryReqType.STATUS)
            if result.type == EventType.MSG_SENT:
                log.info(f"[MC:{config_id}] statusreq to {pubkey_prefix[:12]}: MSG_SENT, awaiting async response")
            else:
                log.warning(f"[MC:{config_id}] statusreq to {pubkey_prefix[:12]}: send failed ({result.type.name})")
        except Exception as e:
            log.warning(f"[MC:{config_id}] background statusreq failed: {e}")
        finally:
            _statusreq_tasks.pop(task_key, None)

    task = _mc_bg_task(_do_statusreq(), f"statusreq:{task_key}")
    _statusreq_tasks[task_key] = task


async def _get_contacts_async(config_id, authoritative=False):
    mc, _ = _get_mc(config_id)
    r = await mc.commands.get_contacts()
    if r.type == EventType.CONTACTS:
        stored_contacts = {}
        with mc_connections_lock:
            if config_id in mc_connections:
                new_contacts = r.payload or {}
                old_contacts = mc_connections[config_id].get("contacts", {})
                old_live_contacts = mc_connections[config_id].get("live_contacts", {})
                # A background poll keeps the previous live set when the answer
                # is empty: firmware occasionally returns 0 contacts on a stale
                # or in-progress read. An explicit refresh is different — the
                # user asked the radio what it holds and an empty answer means
                # it holds nothing, which is exactly how a contact the radio
                # already purged stops being listed as "radio" (S504).
                if authoritative or new_contacts or not old_live_contacts:
                    live_contacts = dict(new_contacts or {}) if new_contacts else {}
                    mc_connections[config_id]["live_contacts"] = live_contacts
                    mc_connections[config_id]["contacts"] = _merge_mc_contacts_with_archive(config_id, old_contacts, live_contacts)
                    stored_contacts = dict(mc_connections[config_id]["contacts"])
                else:
                    stored_contacts = {}
        if stored_contacts:
            _mc_archive_merge_contacts(config_id, stored_contacts)
    return r


# ---------------------------------------------------------------------------
# Public sync API (called from Flask routes via run_mc)
# ---------------------------------------------------------------------------

def send_chan_msg(config_id, chan_idx, text, timeout=10):
    _ensure_mc_tx_allowed("MC channel message")
    chunks = _mc_split_text_by_bytes(text, _mc_channel_msg_limit(config_id))
    result = None
    sent_timestamp = None
    # Scope lock spans assert + all chunks: the device has ONE scope slot, so a
    # concurrent send on another channel must not swap it mid-message.
    with _mc_scope_lock(config_id):
        _assert_mc_scope_locked(config_id, chan_idx=chan_idx, timeout=timeout)
        for idx, chunk in enumerate(chunks):
            chunk_ts = int(time.time())
            result = run_mc(
                _send_chan_msg_async(config_id, chan_idx, chunk, timestamp=chunk_ts),
                timeout=timeout,
            )
            if sent_timestamp is None:
                sent_timestamp = chunk_ts
            if len(chunks) > 1 and idx < len(chunks) - 1:
                time.sleep(MC_SPLIT_SEND_DELAY_SEC)
    if result is not None and sent_timestamp is not None:
        # Expose the exact timestamp that went into the command on the returned
        # Event, so routes.mc stores the same second the packet carries.
        try:
            result.sent_timestamp = sent_timestamp
        except Exception:
            pass
    return result


def send_dm(config_id, pubkey_prefix, text, timeout=10):
    _ensure_mc_tx_allowed("MC direct message")
    chunks = _mc_split_text_by_bytes(text, MC_MAX_DM_MSG_BYTES)
    result = None
    with _mc_scope_lock(config_id):
        _assert_mc_scope_locked(config_id, chan_idx=None, timeout=timeout)
        for idx, chunk in enumerate(chunks):
            result = run_mc(_send_dm_async(config_id, pubkey_prefix, chunk), timeout=timeout)
            if len(chunks) > 1 and idx < len(chunks) - 1:
                time.sleep(MC_SPLIT_SEND_DELAY_SEC)
    return result


def set_path_hash_mode(config_id, preferred_mode, timeout=10):
    return run_mc(_set_path_hash_mode_async(config_id, preferred_mode), timeout=timeout)


def send_statusreq(config_id, pubkey_prefix, timeout=10):
    _ensure_mc_tx_allowed("MC status request")
    return run_mc(_send_statusreq_async(config_id, pubkey_prefix), timeout=timeout)


def send_advert(config_id, flood=False, timeout=5):
    """Fire-and-forget advert — schedules background TX and returns immediately."""
    if CONFIG.get("silent_mode"):
        log.info(f"[MC:{config_id}] Silent Running active — advert suppressed")
        return {"status": "blocked", "flood": bool(flood)}
    with _mc_scope_lock(config_id):
        _assert_mc_scope_locked(config_id, chan_idx=None, timeout=timeout)
        return run_mc(_send_advert_async(config_id, flood=flood), timeout=timeout)


async def _send_trace_async(config_id, tag=None):
    """Broadcast trace packet — no specific target or path.
    TRACE_DATA response (0x89) is a push notification (same mechanism as ADVERTISEMENT),
    so it should work even on older firmware that doesn't support binary STATUS_RESPONSE.
    Returns the tag used so the caller can correlate with mc_trace_data SSE events."""
    import random as _random
    mc, _ = _get_mc(config_id)
    sent_tag = tag if tag is not None else _random.randint(1, 0xFFFFFFFF)
    result = await mc.commands.send_trace(tag=sent_tag)
    if result.type == EventType.MSG_SENT:
        log.info(f"[MC:{config_id}] trace sent (tag={sent_tag}), awaiting TRACE_DATA push")
        return sent_tag
    raise RuntimeError(f"trace send failed: {result.type.name}")


def send_trace_broadcast(config_id, tag=None, timeout=10):
    _ensure_mc_tx_allowed("MC trace")
    return run_mc(_send_trace_async(config_id, tag=tag), timeout=timeout)


def mc_trace_hash_spec(path_hash_mode):
    """Resolve the route editor's path_hash_mode to (hash_size_bytes, flags).

    Modes 0/1/2 are the editor's 1B/2B/3B modes. TRACE flags encode the hop
    size as 1 << (flags & 3) (Mesh.cpp:50-58), so mode 2 (3B in a stored
    path) has no 3-byte TRACE form and uses 4-byte pubkey prefixes.
    """
    mode = _valid_path_hash_mode(path_hash_mode)
    if mode is None:
        raise ValueError("path_hash_mode is required")
    return MC_TRACE_HASH_SPEC[mode]


def build_mc_trace_path(contacts, hop_prefixes, path_hash_mode):
    """Resolve the hop list and build the OUT-AND-BACK trace path.

    [A, B, C] -> A B C B A (the far repeater appears once). Unknown or
    ambiguous hops raise ValueError; the route API turns that into a 400.
    """
    if not isinstance(hop_prefixes, list) or not hop_prefixes:
        raise ValueError("hops must be a non-empty list")
    hash_size, flags = mc_trace_hash_spec(path_hash_mode)
    resolved = []
    for hop in hop_prefixes:
        if not isinstance(hop, str) or not hop.strip():
            raise ValueError("Each hop must be a contact key or prefix")
        full_key, contact = _resolve_mc_contact(contacts or {}, hop)
        resolved.append({
            "full_key": full_key,
            "hash": full_key[:hash_size * 2].lower(),
            "name": (contact or {}).get("adv_name") or (contact or {}).get("long_name") or full_key[:8],
        })
    out_hashes = [h["hash"] for h in resolved]
    path_hashes = out_hashes + list(reversed(out_hashes[:-1]))
    entries = len(path_hashes)
    if entries > MC_TRACE_MAX_PATH_ENTRIES:
        raise ValueError(
            f"Trace path is too long: {entries} entries (out and back), "
            f"firmware limit is {MC_TRACE_MAX_PATH_ENTRIES} "
            f"(Mesh.cpp:43 path_len < MAX_PATH_SIZE=64)"
        )
    path_bytes = entries * hash_size
    if path_bytes > MC_TRACE_MAX_PATH_BYTES:
        raise ValueError(
            f"Trace path is too long for {hash_size}-byte hashes: {path_bytes} bytes, "
            f"firmware limit is {MC_TRACE_MAX_PATH_BYTES} "
            f"(MAX_PACKET_PAYLOAD 184 - 9-byte TRACE header)"
        )
    if path_bytes > MC_TRACE_MAX_CMD_PATH_BYTES:
        raise ValueError(
            f"Trace path is too long for the companion command frame: {path_bytes} path bytes, "
            f"limit is {MC_TRACE_MAX_CMD_PATH_BYTES} "
            f"(MAX_FRAME_SIZE {MC_TRACE_SERIAL_FRAME_MAX} - 10-byte CMD_SEND_TRACE_PATH header)"
        )
    if path_bytes + entries > MC_TRACE_MAX_PUSH_MIXED:
        raise ValueError(
            f"Trace path is too long for the TRACE_DATA return frame: {path_bytes} hash bytes "
            f"+ {entries} SNR bytes, limit is {MC_TRACE_MAX_PUSH_MIXED} "
            f"(MAX_FRAME_SIZE {MC_TRACE_SERIAL_FRAME_MAX} - 13-byte push header, MyMesh.cpp:858-877)"
        )
    timeout_s = MC_TRACE_MIN_TIMEOUT_S + MC_TRACE_PER_HOP_TIMEOUT_S * entries
    return {
        "route_hops": resolved,
        "path_hashes": path_hashes,
        "path": "".join(path_hashes),
        "path_bytes": path_bytes,
        "path_len": entries,
        "hash_size": hash_size,
        "flags": flags,
        "timeout_s": timeout_s,
    }


def claim_trace_path_inflight(config_id, tag, timeout_s):
    """Reserve the one trace slot for this radio. False when one is waiting."""
    now = time.time()
    with _mc_trace_path_inflight_lock:
        cur = _mc_trace_path_inflight.get(config_id)
        if cur and cur.get("deadline", 0) > now:
            return False
        _mc_trace_path_inflight[config_id] = {
            "tag": tag,
            "timeout_s": float(timeout_s),
            "deadline": now + float(timeout_s),
        }

    def _expire():
        time.sleep(float(timeout_s))
        with _mc_trace_path_inflight_lock:
            cur = _mc_trace_path_inflight.get(config_id)
            if cur and cur.get("tag") == tag:
                _mc_trace_path_inflight.pop(config_id, None)

    threading.Thread(
        target=_expire, daemon=True, name=f"mc-trace-path-{config_id}",
    ).start()
    return True


def release_trace_path_inflight(config_id, tag=None):
    """Clear the slot (when tag is given, only if it still holds that tag)."""
    with _mc_trace_path_inflight_lock:
        cur = _mc_trace_path_inflight.get(config_id)
        if not cur:
            return False
        if tag is not None and cur.get("tag") != tag:
            return False
        _mc_trace_path_inflight.pop(config_id, None)
        return True


def _mc_trace_path_data_arrived(config_id, tag):
    """TRACE_DATA hook: clear the slot only for the trace's own tag."""
    if tag is None:
        return False
    return release_trace_path_inflight(config_id, tag=tag)


async def _send_trace_path_async(config_id, tag, flags, path_bytes):
    """Direct TRACE along a given path (CMD_SEND_TRACE_PATH).

    flags carries the hop hash-size exponent in its low two bits; the path
    bytes are the expanded out-and-back hashes (see build_mc_trace_path).
    """
    mc, _ = _get_mc(config_id)
    result = await mc.commands.send_trace(
        auth_code=0, tag=tag, flags=flags, path=bytes(path_bytes),
    )
    rtype = getattr(result, "type", None)
    if rtype == EventType.MSG_SENT:
        log.info(
            f"[MC:{config_id}] trace path sent (tag={tag}, flags={flags}, "
            f"path_bytes={len(path_bytes)}), awaiting TRACE_DATA push"
        )
        return tag
    payload = getattr(result, "payload", None)
    detail = f" {payload}" if payload else ""
    raise RuntimeError(
        f"trace path send failed: {getattr(rtype, 'name', rtype)}{detail}"
    )


def send_trace_path(config_id, built, tag=None, timeout=15):
    """Send the out-and-back trace built by build_mc_trace_path.

    Silent Running blocks at the same entry gate as every other MC TX.
    """
    _ensure_mc_tx_allowed("MC trace path")
    sent_tag = tag if tag is not None else random.randint(1, 0xFFFFFFFF)
    path_bytes = bytes.fromhex(built["path"])
    return run_mc(
        _send_trace_path_async(config_id, sent_tag, built["flags"], path_bytes),
        timeout=timeout,
    )


async def _send_discover_async(config_id, tag=None):
    """Broadcast a MeshCore DISCOVER_REQ — the ACTIVE coverage probe.

    Frame (built by the lib): CMD_SEND_CONTROL_DATA 0x37 / NODE_DISCOVER_REQ 0x80,
    filter=REPEATER 0x04, 4-byte LE tag. prefix_only MUST be False (True sends 0x81).
    Repeaters answer asynchronously with a DISCOVER_RESPONSE push (0x8e) → handled by
    on_discover_response → mc_node(via=discover) SSE. This is the mapme.sh mechanism:
    MeshCore channel messages have no ACK, so a passive scan hears nothing unless
    traffic happens to flow; DISCOVER makes repeaters reply on demand. The send waits
    only for the local firmware OK; the replies arrive later via the subscription
    (same fire-and-forget shape as send_trace/TRACE_DATA). Returns the tag used."""
    mc, _ = _get_mc(config_id)
    result = await mc.commands.send_node_discover_req(filter=0x04, prefix_only=False, tag=tag)
    if result is None:
        raise RuntimeError("discover send failed: no response")
    if result.type == EventType.OK:
        sent_tag = result.payload.get("tag", tag) if isinstance(result.payload, dict) else tag
        log.info(f"[MC:{config_id}] DISCOVER_REQ sent (filter=REPEATER, tag={sent_tag}), "
                 f"awaiting DISCOVER_RESPONSE pushes")
        return sent_tag
    raise RuntimeError(f"discover send failed: {getattr(result.type, 'name', result.type)}")


def send_discover_req(config_id, tag=None, timeout=10):
    _ensure_mc_tx_allowed("MC discover")
    return run_mc(_send_discover_async(config_id, tag=tag), timeout=timeout)


def refresh_contacts(config_id, timeout=10):
    return run_mc(_get_contacts_async(config_id), timeout=timeout)


def refresh_contacts_authoritative(config_id, timeout=30):
    """Re-read the radio's own contact list and treat that answer as the truth.

    The background poll deliberately keeps the previous live set when firmware
    answers with nothing, which is right for a poll and wrong for an explicit
    refresh. That guard is why a contact the radio had already dropped (NVS
    purge) kept being listed as "radio" in OverMesh, and why "Delete from this
    radio" ended in ERR_CODE_NOT_FOUND from the device (S504).
    """
    with mc_connections_lock:
        state = mc_connections.get(config_id) or {}
        before_live = set((state.get("live_contacts") or {}).keys())
    result = run_mc(_get_contacts_async(config_id, authoritative=True), timeout=timeout)
    rtype = getattr(getattr(result, "type", None), "name", None)
    if rtype != "CONTACTS":
        raise RuntimeError(f"radio did not return a contact list ({rtype or 'no answer'})")
    with mc_connections_lock:
        state = mc_connections.get(config_id) or {}
        live = set((state.get("live_contacts") or {}).keys())
        merged = state.get("contacts") or {}
    gone = sorted(before_live - live)
    new = sorted(live - before_live)
    return {
        "on_radio": len(live),
        "app_only": len([k for k in merged if k not in live]),
        "gone_count": len(gone),
        "new_count": len(new),
        "gone": [k[:12] for k in gone[:20]],
        "new": [k[:12] for k in new[:20]],
    }


def set_contact_path(config_id, pubkey_prefix, hop_prefixes=None, clear=False, path_hash_mode=None, timeout=15):
    return run_mc(
        _set_contact_path_async(
            config_id,
            pubkey_prefix,
            hop_prefixes=hop_prefixes,
            clear=clear,
            path_hash_mode=path_hash_mode,
        ),
        timeout=timeout,
    )


def set_contact_always_flood(config_id, pubkey_prefix, enabled=False, timeout=15):
    return run_mc(
        _set_contact_always_flood_async(config_id, pubkey_prefix, enabled),
        timeout=timeout,
    )


async def _reset_all_paths_async(config_id):
    """Reset stored routes for every contact on the radio, including manually-set ones."""
    mc, _ = _get_mc(config_id)
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    errors = []
    cleared = 0
    cleared_keys = []
    for pubkey in contacts.keys():
        try:
            await mc.commands.reset_path(pubkey)
            cleared += 1
            cleared_keys.append(pubkey)
            with mc_connections_lock:
                if config_id in mc_connections:
                    for bucket in ("contacts", "live_contacts"):
                        c = mc_connections[config_id].get(bucket, {}).get(pubkey)
                        if c is not None:
                            c["out_path_len"] = -1
                            c["out_path"] = ""
                            c.pop("path_manual", None)
        except Exception as e:
            errors.append(str(e))

    # Clear stale path data from the archive so _get_contacts_async doesn't re-merge it back
    if cleared_keys:
        with _mc_contact_archive_lock:
            archive = _mc_archive_load_locked()
            radio_key = str(config_id)
            radio_archive = archive.get(radio_key, {})
            changed = False
            for pubkey in cleared_keys:
                if pubkey in radio_archive:
                    c = radio_archive[pubkey]
                    if c.get("out_path") or c.get("path_manual") or c.get("out_path_len") not in (-1, None, 0):
                        c["out_path"] = ""
                        c["out_path_len"] = -1
                        c.pop("path_manual", None)
                        changed = True
            if changed:
                archive[radio_key] = radio_archive
                _mc_archive_save_locked()

    if errors:
        log.warning(f"[MC:{config_id}] reset_all_paths: {len(errors)} errors: {errors[:3]}")
    log.info(f"[MC:{config_id}] reset_all_paths: cleared {cleared}/{len(contacts)} contacts")
    await _get_contacts_async(config_id)

    # Push SSE updates so the Nodes tab reflects the cleared paths immediately
    with mc_connections_lock:
        state = mc_connections.get(config_id, {})
        updated = dict(state.get("contacts", {}))
        radio_name = state.get("name", config_id)
    for pubkey, c in updated.items():
        _push_mc_node({
            "type":           "mc_node",
            "radio_id":       config_id,
            "radio_name":     radio_name,
            "id":             pubkey[:12],
            "full_key":       pubkey,
            "long_name":      c.get("adv_name") or c.get("long_name") or pubkey[:8],
            "short_name":     (c.get("adv_name") or c.get("short_name") or "?")[:4].upper(),
            "latitude":       c.get("adv_lat") or c.get("latitude") or None,
            "longitude":      c.get("adv_lon") or c.get("longitude") or None,
            "last_heard_ts":  _mc_contact_seen_ts(c),
            "out_path_len":   c.get("out_path_len", -1),
            "out_path":       c.get("out_path", ""),
            "out_path_hash_mode": c.get("out_path_hash_mode"),
            "out_path_hash_size": c.get("out_path_hash_size"),
            "path_manual":    bool(c.get("path_manual", False)),
            "always_flood":   bool(c.get("always_flood", False)),
            "contact_type":   c.get("type", 0),
            "network":        "mc",
        })

    return {"cleared": cleared, "errors": len(errors)}


def reset_all_paths(config_id, timeout=60):
    return run_mc(_reset_all_paths_async(config_id), timeout=timeout)


# ---------------------------------------------------------------------------
# Device info, radio params, device actions, channel management
# ---------------------------------------------------------------------------

async def _get_device_info_async(config_id):
    mc, _ = _get_mc(config_id)
    # 10s each = 20s max combined, within the 25s run_mc timeout.
    # TTLP can be slow to respond right after connect — 10s gives it breathing room.
    dev_r = await asyncio.wait_for(mc.commands.send_device_query(), timeout=10)
    bat_r = await asyncio.wait_for(mc.commands.get_bat(), timeout=10)
    dev = dev_r.payload if dev_r.type == EventType.DEVICE_INFO else {}
    bat = bat_r.payload if bat_r.type == EventType.BATTERY else {}
    return {"device": dev, "battery": bat}


async def _set_radio_async(config_id, freq, bw, sf, cr):
    mc, _ = _get_mc(config_id)
    r = await mc.commands.set_radio(float(freq), float(bw), int(sf), int(cr))
    if r.type == EventType.ERROR:
        raise RuntimeError(f"Device rejected radio params: {getattr(r, 'payload', r)}")
    return r


async def _set_tx_power_async(config_id, val):
    mc, _ = _get_mc(config_id)
    r = await mc.commands.set_tx_power(int(val))
    if r.type == EventType.ERROR:
        raise RuntimeError(f"Device rejected TX power: {getattr(r, 'payload', r)}")
    return r


async def _set_name_async(config_id, name):
    mc, _ = _get_mc(config_id)
    r = await mc.commands.set_name(name)
    if r.type == EventType.ERROR:
        raise RuntimeError(f"Device rejected name change: {getattr(r, 'payload', r)}")
    with mc_connections_lock:
        if config_id in mc_connections and mc_connections[config_id].get("node_info") is not None:
            mc_connections[config_id]["node_info"]["name"] = name
    return r


async def _set_coords_async(config_id, lat, lon):
    mc, _ = _get_mc(config_id)
    r = await mc.commands.set_coords(float(lat), float(lon))
    if r.type == EventType.ERROR:
        raise RuntimeError(f"Device rejected coords: {getattr(r, 'payload', r)}")
    # Persist to in-memory node_info so /api/mc/status returns the new coords immediately
    with mc_connections_lock:
        if config_id in mc_connections and mc_connections[config_id].get("node_info") is not None:
            mc_connections[config_id]["node_info"]["adv_lat"] = float(lat)
            mc_connections[config_id]["node_info"]["adv_lon"] = float(lon)
    push_to_sse({"type": "mc_coords_updated", "radio_id": config_id,
                 "lat": float(lat), "lon": float(lon)})
    # No advert here: adverts are manual-only since 2026-10-16 (Filip, S453). This call
    # used to re-advertise so the new position reached the mesh immediately. The device
    # write above is local (no RF) and still happens; Filip presses Advert when he wants
    # the mesh to see the new position.
    return r


async def _set_advert_loc_policy_async(config_id, policy):
    mc, _ = _get_mc(config_id)
    r = await mc.commands.set_advert_loc_policy(int(policy))
    if r.type == EventType.ERROR:
        raise RuntimeError(f"Device rejected loc policy: {getattr(r, 'payload', r)}")
    with mc_connections_lock:
        if config_id in mc_connections and mc_connections[config_id].get("node_info") is not None:
            mc_connections[config_id]["node_info"]["adv_loc_policy"] = int(policy)
    push_to_sse({"type": "mc_loc_policy_updated", "radio_id": config_id, "adv_loc_policy": int(policy)})
    # No advert here: manual-only since 2026-10-16 (Filip, S453). The policy write is a
    # local device write (no RF) and still happens; the mesh learns the new policy on the
    # next advert he sends.
    return r


async def _reboot_async(config_id):
    mc, _ = _get_mc(config_id)
    return await mc.commands.reboot()


async def _get_channels_async(config_id, count, mc=None, budget_s=None):
    if mc is None:
        mc, _ = _get_mc(config_id)
    # budget_s bounds the whole read when the caller cannot afford a timeout on
    # every slot (the post-connect hash prime runs inside connect's own 120 s
    # ceiling). None keeps the original per-slot behaviour for the UI path.
    loop = asyncio.get_running_loop()
    deadline = (loop.time() + float(budget_s)) if budget_s else None
    channels = []
    for i in range(count):
        slot_timeout = 5
        if deadline is not None:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            slot_timeout = min(slot_timeout, remaining)
        try:
            r = await asyncio.wait_for(mc.commands.get_channel(i), timeout=slot_timeout)
            if r.type == EventType.CHANNEL_INFO:
                channels.append(r.payload)
            else:
                break  # ERROR = no more channels at this index
        except asyncio.TimeoutError:
            continue  # transient timeout — skip this slot, try next
        except Exception:
            break  # connection error — abort
    # Remember idx -> channel hash so a decoded channel message can be matched
    # against a relayed RX packet's channel hash (see _rx_channel_hash_matches).
    _remember_mc_channel_hashes(config_id, channels)
    return channels


async def _prime_mc_channel_hashes_async(mc, config_id, name, node_info=None):
    """Read the device channel list once after connect and cache idx -> hash.

    The hash cache is what lets a decoded channel message be matched to a relayed
    RX packet (see _rx_channel_hash_matches). It was only ever filled when a
    browser fetched /api/mc/<id>/channels, so a headless instance (no browser
    open, restarted on every update) scored relayed channel traffic on timing
    alone. Non-fatal by contract: failures are swallowed here, the connect
    proceeds, and the cache keeps whatever was read before a failure.

    mc is passed directly: this runs before the connection is published to
    mc_connections, so _get_mc would raise "Not connected" here.
    """
    try:
        reported = int((node_info or {}).get("max_channels") or 0)
    except (TypeError, ValueError):
        reported = 0
    # Floor at 8: the pre-GH#20 hardcoded MC ceiling, matching _mc_max_channels.
    count = max(8, reported)
    try:
        await _get_channels_async(
            config_id, count, mc=mc, budget_s=MC_CHANNEL_HASH_PRIME_BUDGET_S,
        )
    except Exception as e:
        log.warning(f"[MC:{name}] Channel hash prime failed (non-fatal): {e}")
    return len(_mc_channel_hashes.get(config_id) or {})


async def _set_channel_async(config_id, idx, name, key_hex=None):
    mc, _ = _get_mc(config_id)
    secret = None
    if key_hex:
        try:
            secret = bytes.fromhex(key_hex)
        except ValueError:
            raise ValueError("Invalid key hex: must be valid hex string")
        if len(secret) != 16:
            raise ValueError(f"Key must be 16 bytes (32 hex chars), got {len(secret)}")
    r = await mc.commands.set_channel(int(idx), name, secret)
    if r.type == EventType.ERROR:
        raise RuntimeError(f"Device rejected channel set: {getattr(r, 'payload', r)}")
    # Keep the hash/secret cache in step with the device. Mirror the library's
    # own key rule: a '#' name or no explicit key derives SHA256(name)[:16].
    if name:
        if name.startswith("#") or secret is None:
            effective_secret = hashlib.sha256(name.encode("utf-8")).digest()[:16]
        else:
            effective_secret = secret
        _remember_mc_channel_hashes(config_id, [{
            "channel_idx": int(idx),
            "channel_name": name,
            "channel_secret": effective_secret,
        }])
    else:
        _forget_mc_channel(config_id, idx)
    return r


def _raise_if_mc_error(result, label):
    if getattr(result, "type", None) == EventType.ERROR:
        raise RuntimeError(f"Device rejected {label}: {getattr(result, 'payload', result)}")


def _build_reachability_fallback(config_id, pubkey_prefix, full_key, phase, rx_event):
    """Convert a nearby RX_LOG_DATA event into a pragmatic ping fallback."""
    if rx_event is None:
        return None
    payload = dict(getattr(rx_event, "payload", {}) or {})
    # Only attribute path/hop data to the target if the rx_event sender matches.
    # An unrelated node's rx_event may arrive first and produce a misleading hop count.
    sender = _rx_sender_prefix(payload)
    sender_matches = sender and (full_key.startswith(sender) or sender.startswith(full_key[:len(sender)]))
    path_len = payload.get("path_len")
    path_str = payload.get("path", "") if sender_matches else ""
    path_hash_size = payload.get("path_hash_size") if sender_matches else None
    return {
        "mode": "reachability",
        "reachable": True,
        "pubkey_pre": full_key[:12],
        "target_pubkey_pre": full_key[:12],
        "target_hint": pubkey_prefix[:12],
        "phase": phase,
        "note": (
            "Observed RF activity after ping, but firmware returned no "
            "STATUS_RESPONSE. Showing local RX observations only."
        ),
        "observed_path": path_str,
        "observed_path_len": path_len,
        "observed_path_hash_size": path_hash_size,
        "observed_rssi": payload.get("rssi"),
        "observed_snr": payload.get("snr"),
        "observed_payload_type": payload.get("payload_typename"),
        "observed_route_type": payload.get("route_typename"),
        "observed_recv_time": payload.get("recv_time"),
        "source": f"{phase}_rx_log",
        "radio_id": config_id,
    }


def _mc_status_observed_path_fields(full_key, contact, rx_event=None):
    """Best path metadata to attach to a STATUS_RESPONSE/ping result.

    STATUS_RESPONSE itself does not consistently carry a drawable hop list on all
    companion firmware. Prefer the matching RX_LOG_DATA path when present, then
    fall back to the contact's learned outbound path so the UI can draw and list
    the route used for repeaters and other contacts too.
    """
    payload = dict(getattr(rx_event, "payload", {}) or {}) if rx_event is not None else {}
    sender = _rx_sender_prefix(payload)
    sender_matches = sender and (full_key.startswith(sender) or sender.startswith(full_key[:len(sender)]))
    if payload.get("path") and (sender_matches or not sender):
        return {
            "observed_path": payload.get("path", ""),
            "observed_path_len": payload.get("path_len"),
            "observed_path_hash_size": payload.get("path_hash_size") or contact.get("out_path_hash_size"),
            "observed_rssi": payload.get("rssi"),
            "observed_snr": payload.get("snr"),
            "observed_payload_type": payload.get("payload_typename"),
            "observed_route_type": payload.get("route_typename"),
            "observed_recv_time": payload.get("recv_time") or payload.get("timestamp"),
        }
    return {
        "observed_path": contact.get("out_path", ""),
        "observed_path_len": contact.get("out_path_len"),
        "observed_path_hash_size": contact.get("out_path_hash_size"),
        "observed_rssi": payload.get("rssi") if sender_matches else None,
        "observed_snr": payload.get("snr") if sender_matches else None,
        "observed_payload_type": payload.get("payload_typename") if sender_matches else None,
        "observed_route_type": payload.get("route_typename") if sender_matches else None,
        "observed_recv_time": (payload.get("recv_time") or payload.get("timestamp")) if sender_matches else None,
    }


def _mc_event_type_name(event):
    typ = getattr(event, "type", None)
    return getattr(typ, "name", str(typ))


def _mc_event_payload(event):
    return dict(getattr(event, "payload", {}) or {})


def _remote_cli_reply_text(reply):
    if isinstance(reply, dict):
        return str(reply.get("text") or reply.get("message") or "").strip()
    if reply is None:
        return ""
    return str(reply).strip()


def _remote_cli_reply_value(reply):
    text = _remote_cli_reply_text(reply)
    if not text:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    value = lines[0] if lines else text
    return value.removeprefix(">").strip()


def _remote_cli_reply_is_error(reply):
    text = _remote_cli_reply_text(reply).lower()
    return text.startswith((
        "error",
        "err:",
        "invalid",
        "usage",
        "can't",
        "cannot",
        "bad ",
        "unknown command",
    ))


def _remote_cli_reply_is_benign_for_command(cmd, reply):
    text = _remote_cli_reply_text(reply).lower()
    if cmd == "clock sync" and "clock cannot go backwards" in text:
        return True
    return False


def _remote_float_value(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _remote_contact_updates_for_command(cmd, reply):
    lower = str(cmd or "").lower()
    value = _remote_cli_reply_value(reply)
    updates = {}
    if lower == "get name" and value:
        updates["adv_name"] = value
    elif lower.startswith("set name "):
        name = cmd[len("set name "):].strip()
        if name:
            updates["adv_name"] = name
    elif lower == "get lat":
        lat = _remote_float_value(value)
        if lat is not None:
            updates["adv_lat"] = lat
    elif lower == "get lon":
        lon = _remote_float_value(value)
        if lon is not None:
            updates["adv_lon"] = lon
    elif lower.startswith("set lat "):
        lat = _remote_float_value(cmd[len("set lat "):])
        if lat is not None:
            updates["adv_lat"] = lat
    elif lower.startswith("set lon "):
        lon = _remote_float_value(cmd[len("set lon "):])
        if lon is not None:
            updates["adv_lon"] = lon
    return updates


def _remote_update_contact_from_command(config_id, full_key, cmd, reply):
    updates = _remote_contact_updates_for_command(cmd, reply)
    if not updates:
        return
    now = int(time.time())
    archive_merge = None
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if not state:
            return
        contact = dict((state.get("contacts") or {}).get(full_key) or {})
        contact.setdefault("public_key", full_key)
        prev_name_ver = _mc_adv_name_version(contact)
        contact.update(updates)
        if "adv_name" in updates:
            explicit_name = _mc_advert_display_name(contact.get("adv_name"))
            if explicit_name:
                contact["adv_name"] = explicit_name
                # Operator-driven remote rename must beat older advert data.
                contact["adv_name_ts"] = max(now, prev_name_ver + 1)
        contact["last_seen_ts"] = now
        state.setdefault("contacts", {})[full_key] = contact
        archive_merge = {full_key: dict(contact)}
        radio_name = state.get("name", config_id)
    _mc_archive_merge_contacts(config_id, archive_merge)
    lat = contact.get("adv_lat") if contact.get("adv_lat") is not None else contact.get("latitude")
    lon = contact.get("adv_lon") if contact.get("adv_lon") is not None else contact.get("longitude")
    name = contact.get("adv_name") or contact.get("long_name") or full_key[:8]
    _push_mc_node({
        "type": "mc_node",
        "radio_id": config_id,
        "radio_name": radio_name,
        "id": full_key[:12],
        "full_key": full_key,
        "long_name": name,
        "short_name": (name or "?")[:4].upper(),
        "latitude": lat,
        "longitude": lon,
        "last_heard_ts": _mc_contact_seen_ts(contact, now),
        "out_path_len": contact.get("out_path_len", -1),
        "out_path": contact.get("out_path", ""),
        "out_path_hash_mode": contact.get("out_path_hash_mode"),
        "out_path_hash_size": contact.get("out_path_hash_size"),
        "path_manual": bool(contact.get("path_manual", False)),
        "always_flood": bool(contact.get("always_flood", False)),
        "contact_type": contact.get("type", 0),
        "network": "mc",
    })


_MC_NOT_SENT_PREFIX = "Not sent: "
_MC_NOT_ON_RADIO_REASON = (
    "this repeater is not on the radio's contact list. "
    "Add it to the radio first, then Ping."
)
_MC_NOT_ON_RADIO_MESSAGE = _MC_NOT_SENT_PREFIX + _MC_NOT_ON_RADIO_REASON


class MCContactSendError(RuntimeError):
    """Nothing was sent for this target.

    Ping turns this into the panel's "Not sent: ..." wording (tx_packets == 0
    must never claim the repeater did not hear us); RPTR Manage's route returns
    it as the 503 error text with the real device reason. When the target is
    not on the radio, `not_on_radio` is True and the reason is the fixed
    notice: OM never adds contacts to the radio on its own.
    """

    def __init__(self, message, not_on_radio=False, device_error=None):
        self.reason = _mc_not_sent_message(message)
        self.not_on_radio = bool(not_on_radio)
        self.device_error = device_error
        super().__init__(self.reason)


def _mc_not_sent_message(reason):
    text = str(reason or "nothing was transmitted").strip()
    if text.lower().startswith(_MC_NOT_SENT_PREFIX.strip().lower()):
        return text
    return f"{_MC_NOT_SENT_PREFIX}{text}"


def _mc_payload_is_not_found(payload):
    """True for companion ERR_CODE_NOT_FOUND (2) in any payload/string form."""
    if isinstance(payload, dict):
        if payload.get("error_code") == 2 or payload.get("code_string") == "ERR_CODE_NOT_FOUND":
            return True
    text = f"{payload}".lower()
    return (
        "err_code_not_found" in text
        or "error_code': 2" in text
        or 'error_code": 2' in text
        or "error_code=2" in text
        or "error_code: 2" in text
    )


def _mc_exception_is_not_found(err):
    if err is None:
        return False
    return _mc_payload_is_not_found(f"{err}")


def _mc_device_error_text(payload):
    if isinstance(payload, dict):
        code_string = payload.get("code_string")
        code = payload.get("error_code")
        if code_string and code is not None:
            return f"{code_string} (error_code {code})"
        if code_string:
            return str(code_string)
        if code is not None:
            return f"error_code {code}"
        if payload.get("reason") is not None:
            return str(payload.get("reason"))
    return str(payload)


def _mc_find_contact_key(mapping, full_key):
    if not isinstance(mapping, dict):
        return None
    want = str(full_key or "").strip().lower()
    if not want:
        return None
    for key in mapping:
        if str(key).strip().lower() == want:
            return key
    return None


def _mc_live_membership(config_id, full_key):
    """True/False when OM's live set can answer 'is it on the radio?', else None.

    A missing live_contacts dict is Unknown (legacy/partial state); an existing
    live_contacts dict without the key is False, but that answer can be stale
    (the contact may have been added on the radio from the phone app or another
    client), so the pre-send check asks the radio's local contact table before
    refusing.
    """
    if not config_id:
        return None
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if not isinstance(state, dict) or "live_contacts" not in state:
            return None
        live = state.get("live_contacts")
    if not isinstance(live, dict):
        return None
    return _mc_find_contact_key(live, full_key) is not None


def _mc_stored_contact_for_radio(config_id, full_key, contact=None):
    """Read-only lookup of OM's stored contact record (path/name metadata).

    Never writes to the radio: OM must not change the radio's contact list on
    its own. Used to resolve contact details for routing/diagnostics.
    """
    full_key = str(full_key or (contact or {}).get("public_key") or "").strip().lower()
    merged = {}
    if config_id:
        merged = _merge_mc_contacts(merged, get_mc_contact_archive(config_id))
        with mc_connections_lock:
            state = mc_connections.get(config_id) or {}
            contacts = dict(state.get("contacts") or {})
            live = dict(state.get("live_contacts") or {})
        merged = _merge_mc_contacts(merged, contacts)
        merged = _merge_mc_contacts(merged, live)
    if contact:
        merged = _merge_mc_contacts(merged, {full_key: dict(contact)})
    key = _mc_find_contact_key(merged, full_key)
    rec = dict(merged.get(key) or {}) if key else {}
    if not rec and contact:
        rec = dict(contact)
    rec["public_key"] = full_key
    return rec


async def _mc_radio_lookup_contact_async(mc, full_key, timeout_s=None,
                                         deadline_mono=None):
    """Local (zero RF) lookup of full_key in the radio's contact table.

    CMD_GET_CONTACT_BY_KEY (0x1e) and CMD_GET_CONTACTS (0x04) are local serial
    commands (companion MyMesh.cpp:1373-1382 / contact read); no RF packet is
    transmitted. They let the helper tell a stale OM live set (the contact was
    added on the radio from the phone app or another client) from a real
    absence, and let the send pre-check refuse only when the radio itself
    confirms it does not hold the key.

    S556-V (finding 5): bounded by about 3 s or the remaining Ping deadline,
    whichever is less. A timeout means "cannot ask" (None, None) and never
    blocks the send. Both getters run under the library's per-radio request
    lock, so their send() cannot interleave with another MSG_SENT request.

    Returns (present, record): (True, dict) when the radio holds the key,
    (False, None) when the radio's table confirms absence, or (None, None)
    when the radio cannot be asked (error/timeout/unavailable).
    """
    commands = getattr(mc, "commands", None)
    full_key = str(full_key or "").strip().lower()
    if commands is None or not _mc_valid_pubkey(full_key):
        return None, None
    try:
        wait_s = float(_MC_RADIO_LOOKUP_TIMEOUT_S if timeout_s is None else timeout_s)
    except (TypeError, ValueError):
        wait_s = float(_MC_RADIO_LOOKUP_TIMEOUT_S)
    if deadline_mono is not None:
        try:
            remaining = float(deadline_mono) - time.monotonic()
        except (TypeError, ValueError):
            remaining = None
        if remaining is not None:
            if remaining <= 0:
                return None, None
            wait_s = min(wait_s, remaining)
    if wait_s <= 0:
        return None, None

    getter = getattr(commands, "get_contact_by_key", None)
    list_getter = getattr(commands, "get_contacts", None)

    async def _lookup():
        if callable(getter):
            ev = None
            try:
                async with _mc_request_lock(mc):
                    ev = await getter(bytes.fromhex(full_key))
            except Exception:
                ev = None
            if ev is not None:
                payload = getattr(ev, "payload", None) or {}
                etype = getattr(getattr(ev, "type", None), "name", None)
                if etype == "ERROR":
                    if _mc_payload_is_not_found(payload):
                        return False, None
                    return None, None
                if etype in ("NEXT_CONTACT", "CONTACT"):
                    record = dict(payload) if isinstance(payload, dict) else {}
                    return True, record
        if callable(list_getter):
            try:
                async with _mc_request_lock(mc):
                    r = await list_getter()
            except Exception:
                return None, None
            etype = getattr(getattr(r, "type", None), "name", None)
            if etype == "CONTACTS":
                payload = getattr(r, "payload", None) or {}
                if isinstance(payload, dict):
                    key = _mc_find_contact_key(payload, full_key)
                    if key is not None:
                        rec = payload.get(key)
                        return True, dict(rec) if isinstance(rec, dict) else {}
                    return False, None
        return None, None

    try:
        return await asyncio.wait_for(_lookup(), timeout=max(0.01, wait_s))
    except asyncio.TimeoutError:
        log.info(
            f"[MC] local contact lookup for {full_key[:12]} timed out after "
            f"{wait_s:.2f}s; cannot ask the radio"
        )
        return None, None
    except Exception:
        return None, None


async def _mc_radio_has_contact_async(mc, full_key, timeout_s=None,
                                      deadline_mono=None):
    """Presence-only view of _mc_radio_lookup_contact_async (True/False/None)."""
    present, _record = await _mc_radio_lookup_contact_async(
        mc, full_key, timeout_s=timeout_s, deadline_mono=deadline_mono)
    return present


def _mc_mark_contact_not_on_radio(config_id, full_key):
    """Reconcile OM's OWN live set when the radio says the contact is absent.

    Local state only: the radio's contact list is never modified. Clearing the
    stale live entry records the absence locally; a later pre-send check still
    confirms with the radio's local contact table before refusing.
    """
    if not config_id:
        return
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if not isinstance(state, dict):
            return
        live = state.get("live_contacts")
        if not isinstance(live, dict):
            return
        key = _mc_find_contact_key(live, full_key)
        if key is not None:
            live.pop(key, None)


def _mc_mark_contact_on_radio(config_id, full_key, contact=None, radio_record=None):
    """Refresh OM's OWN live entry when the radio's contact table holds the key.

    Local state only: the radio's contact list is never modified or added to.
    Used when OM's cached live_contacts lacks the key (stale because the
    contact was added on the radio from the phone app or another client) and
    the local CMD_GET_CONTACT_BY_KEY (0x1e) / CMD_GET_CONTACTS (0x04) check
    confirmed presence. The radio's returned record wins for path/metadata
    fields; OM's stored contact fills anything the radio did not return.
    """
    if not config_id:
        return
    full_key = str(full_key or "").strip().lower()
    if not full_key:
        return
    base = _mc_copy_contact(contact) if isinstance(contact, dict) else {}
    if isinstance(radio_record, dict) and radio_record:
        base = _merge_mc_contact_records(base, radio_record)
    base["public_key"] = full_key
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if not isinstance(state, dict):
            return
        live = state.get("live_contacts")
        if not isinstance(live, dict):
            live = {}
            state["live_contacts"] = live
        old_key = _mc_find_contact_key(live, full_key)
        if old_key is not None and old_key != full_key:
            live.pop(old_key, None)
        live[full_key] = _mc_copy_contact(base)
        contacts = state.get("contacts")
        if isinstance(contacts, dict):
            old_key = _mc_find_contact_key(contacts, full_key)
            existing = contacts.get(old_key) if old_key is not None else None
            merged = (_merge_mc_contact_records(existing, base)
                      if isinstance(existing, dict) else _mc_copy_contact(base))
            merged["public_key"] = full_key
            if old_key is not None and old_key != full_key:
                contacts.pop(old_key, None)
            contacts[full_key] = merged


def _mc_outcome_is_not_found(result, err=None):
    if err is not None:
        return _mc_exception_is_not_found(err)
    if isinstance(result, MCContactSendError):
        return True
    if isinstance(result, dict):
        if result.get("not_found"):
            return True
        if result.get("device_error") is not None and _mc_payload_is_not_found(result.get("device_error")):
            return True
        return False
    etype = getattr(getattr(result, "type", None), "name", None)
    if getattr(result, "type", None) == EventType.ERROR or etype == "ERROR":
        return _mc_payload_is_not_found(getattr(result, "payload", None) or {})
    return False


def _mc_outcome_maybe_missing(result):
    """True when a failed send may really be the companion's NOT_FOUND."""
    if result is None:
        return True
    if isinstance(result, dict):
        if result.get("not_sent"):
            return True
        if result.get("sent") is False and not result.get("rate_limited"):
            return True
        if result.get("ok") is False and "sent" not in result and not result.get("rate_limited"):
            return True
        # The library's req_*_sync swallows ERROR (including NOT_FOUND) to
        # None, and the Ping query wrappers report that as state no_answer;
        # only the local contact check can tell a stale live set from silence.
        if result.get("state") == "no_answer" and not result.get("skipped"):
            return True
        return False
    etype = getattr(getattr(result, "type", None), "name", None)
    return getattr(result, "type", None) == EventType.ERROR or etype == "ERROR"


async def _mc_run_with_radio_contact_async(config_id, mc, full_key, contact, op,
                                           label="send", deadline_mono=None,
                                           lookup_cache=None):
    """Run one radio send only when the target is on the radio's contact list.

    OM must never change the radio's contact list on its own, so this helper
    only checks and, when absent, sends NOTHING:

      1. OM's live set answers first. When it lacks the key (or is unknown),
         ask the radio's own contact table locally (CMD_GET_CONTACT_BY_KEY
         0x1e / CMD_GET_CONTACTS 0x04, companion MyMesh.cpp:1373-1382; zero
         RF) before refusing, because OM's live set can be stale (a contact
         added on the radio from the phone app or another client):
           * radio holds the key -> refresh OM's live entry and run `op`;
           * radio confirms absence -> the "Not sent: ..." notice, nothing
             attempted;
           * radio cannot be asked (error/timeout) -> run `op` and let the
             device's ERR_CODE_NOT_FOUND fallback decide (never block on a
             failed local query).
      2. Companion ERR_CODE_NOT_FOUND (event, dict or exception) is the
         fallback: reconcile OM's own live set and return the same notice,
         with NO retry and NO contact add.
      3. When the library swallows the ERROR into None/failed, ask the radio's
         own contact table locally (zero RF); absence returns the notice.

    Returns {"ok": True, "result": ..., "contact": ...} or
    {"ok": False, "not_sent": True, "not_on_radio": True, "reason": notice}.
    """
    full_key = str(full_key or (contact or {}).get("public_key") or "").strip().lower()
    contact = dict(contact or {})
    if not contact and config_id:
        contact = _mc_stored_contact_for_radio(config_id, full_key)
    membership = _mc_live_membership(config_id, full_key) if config_id else None

    def _not_on_radio(device_error=None):
        return {
            "ok": False, "not_sent": True, "not_on_radio": True,
            "reason": _MC_NOT_ON_RADIO_MESSAGE,
            "contact": contact, "device_error": device_error,
        }

    # 1) Check BEFORE sending. OM's live set can be stale, so when it does
    # not confirm the key, ask the radio's own contact table locally (zero
    # RF; CMD_GET_CONTACT_BY_KEY 0x1e / CMD_GET_CONTACTS 0x04, companion
    # MyMesh.cpp:1373-1382). Refresh and proceed when the radio holds it;
    # refuse only when the radio confirms absence; never let a failed local
    # query block the send (the device's NOT_FOUND fallback decides).
    # S556-V: bounded and cached per Ping so a timed-out lookup is not
    # repeated for every section.
    cache_key = full_key
    if membership is not True:
        cached = (lookup_cache.get(cache_key)
                  if isinstance(lookup_cache, dict) else None)
        if isinstance(cached, tuple) and len(cached) == 2:
            present, radio_record = cached
        else:
            present, radio_record = await _mc_radio_lookup_contact_async(
                mc, full_key, deadline_mono=deadline_mono)
            if isinstance(lookup_cache, dict):
                lookup_cache[cache_key] = (present, radio_record)
        if present is True:
            _mc_mark_contact_on_radio(config_id, full_key, contact, radio_record)
            membership = True
            log.info(
                f"[MC:{config_id}] {label} to {full_key[:12]}: radio holds the "
                f"contact (local check, RF packets: 0); refreshed OM live entry"
            )
        elif present is False:
            _mc_mark_contact_not_on_radio(config_id, full_key)
            log.info(
                f"[MC:{config_id}] {label} to {full_key[:12]} NOT SENT: not on "
                f"the radio's contact list (local check, RF packets: 0); "
                f"nothing attempted"
            )
            return _not_on_radio()
        else:
            log.info(
                f"[MC:{config_id}] {label} to {full_key[:12]}: local contact "
                f"check unavailable (RF packets: 0); attempting the send, "
                f"device NOT_FOUND decides"
            )

    try:
        result = await op(contact)
    except Exception as e:
        if _mc_exception_is_not_found(e):
            _mc_mark_contact_not_on_radio(config_id, full_key)
            log.info(
                f"[MC:{config_id}] {label} to {full_key[:12]} NOT SENT: "
                f"ERR_CODE_NOT_FOUND from the radio"
            )
            return _not_on_radio({"reason": str(e)})
        raise

    # 2) NOT_FOUND from the device is the fallback: no add, no retry.
    if _mc_outcome_is_not_found(result):
        _mc_mark_contact_not_on_radio(config_id, full_key)
        log.info(
            f"[MC:{config_id}] {label} to {full_key[:12]} NOT SENT: "
            f"ERR_CODE_NOT_FOUND from the radio"
        )
        return _not_on_radio(
            result.get("device_error") if isinstance(result, dict) else None
        )

    # 3) Library swallowed an ERROR into None/failed: check locally (zero RF).
    if membership is not False and _mc_outcome_maybe_missing(result):
        cached = (lookup_cache.get(cache_key)
                  if isinstance(lookup_cache, dict) else None)
        if isinstance(cached, tuple) and len(cached) == 2:
            present = cached[0]
        else:
            present = await _mc_radio_has_contact_async(
                mc, full_key, deadline_mono=deadline_mono)
            if isinstance(lookup_cache, dict):
                lookup_cache[cache_key] = (present, None)
        if present is False:
            _mc_mark_contact_not_on_radio(config_id, full_key)
            log.info(
                f"[MC:{config_id}] {label} to {full_key[:12]} NOT SENT: "
                f"radio's contact table does not hold it"
            )
            return _not_on_radio()

    return {"ok": True, "result": result, "contact": contact}


async def _mc_reset_contact_path_for_flood_async(config_id, mc, full_key, reason="login"):
    """Reset one contact's stored route to UNKNOWN locally (CMD_RESET_PATH).

    Companion firmware handles CMD_RESET_PATH entirely locally (MyMesh.cpp:
    1317-1327 sets out_path_len = OUT_PATH_UNKNOWN and answers OK — no RF).
    Used when a DIRECT login timed out on a dead stored path so the single
    retry goes out by flood.
    """
    full_key = str(full_key or "").strip().lower()
    commands = getattr(mc, "commands", None)
    reset = getattr(commands, "reset_path", None)
    if not callable(reset):
        return {"ok": False, "error": "the companion library has no reset_path"}
    try:
        async with _mc_request_lock(mc):
            result = await reset(full_key)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    reset_not_found = False
    if result is not None:
        etype = getattr(getattr(result, "type", None), "name", None)
        if getattr(result, "type", None) == EventType.ERROR or etype == "ERROR":
            err_payload = getattr(result, "payload", None)
            if not isinstance(err_payload, dict):
                err_payload = {"reason": err_payload} if err_payload is not None else {}
            if _mc_payload_is_not_found(err_payload):
                reset_not_found = True
                log.info(
                    f"[MC:{config_id}] reset_path NOT_FOUND for {full_key[:12]} "
                    f"({reason}) — no stored path on the radio"
                )
            else:
                return {"ok": False,
                        "error": f"reset_path failed: {_mc_device_error_text(err_payload)}",
                        "device_error": err_payload}
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if isinstance(state, dict):
            for bucket in ("contacts", "live_contacts"):
                mapping = state.get(bucket)
                k = _mc_find_contact_key(mapping, full_key)
                if k is not None and isinstance(mapping.get(k), dict):
                    mapping[k]["out_path_len"] = -1
                    mapping[k]["out_path"] = ""
    with _mc_contact_archive_lock:
        archive = _mc_archive_load_locked()
        radio_archive = archive.get(str(config_id))
        k = _mc_find_contact_key(radio_archive, full_key)
        if k is not None and isinstance(radio_archive.get(k), dict):
            c = radio_archive[k]
            if c.get("out_path") or c.get("out_path_len") != -1:
                c["out_path_len"] = -1
                c["out_path"] = ""
                _mc_archive_save_locked()
    log.info(
        f"[MC:{config_id}] reset stale direct path for {full_key[:12]} ({reason}) — "
        f"retrying login once by flood (local CMD_RESET_PATH, RF packets: 0)"
    )
    return {"ok": True, "not_found": reset_not_found}


async def _mc_restore_contact_route_async(config_id, mc, full_key, snapshot,
                                          reason="login", update_radio=True):
    """Put a snapshotted stored route back after a silent flood retry.

    S556-V (finding 1): a wrong password is as silent as a lost packet, so
    silence alone must not leave a good stored route destroyed. The radio is
    restored with the library's existing local update_contact() call
    (CMD_ADD_UPDATE_CONTACT = 9, commands/contact.py:112-175; firmware
    examples/companion_radio/MyMesh.cpp:1328-1348 updates the existing contact
    and schedules dirty_contacts_expiry, i.e. persists it — zero RF). OM's
    contacts/live_contacts and the archive are restored too.
    """
    full_key = str(full_key or "").strip().lower()
    snap = _mc_copy_contact(snapshot or {})
    snap["public_key"] = full_key
    if snap.get("out_path_len") is None:
        snap["out_path_len"] = -1
    if not isinstance(snap.get("out_path"), str):
        snap["out_path"] = str(snap.get("out_path") or "")
    try:
        mode = int(snap.get("out_path_hash_mode"))
    except (TypeError, ValueError):
        mode = -1
    if mode not in (0, 1, 2):
        try:
            size = int(snap.get("out_path_hash_size"))
            mode = size - 1 if size in (1, 2, 3) else 0
        except (TypeError, ValueError):
            mode = 0
    snap["out_path_hash_mode"] = mode
    path_len = snap.get("out_path_len")
    out_path = snap.get("out_path") or ""
    hash_size = snap.get("out_path_hash_size")
    hash_mode = snap.get("out_path_hash_mode")

    # update_contact() writes the WHOLE record (name, type, flags, path,
    # last_advert, position: commands/contact.py:112-175), and the firmware
    # stores every field. Claude, S556 review: build it from the radio's OWN
    # current record (local CMD_GET_CONTACT_BY_KEY, zero RF, bounded) and
    # change only the route fields, so a stale or partial OM copy can never
    # rename or move the contact on the radio. No fresh record -> no write.
    radio_ok = False
    radio_error = None
    radio_contact = None
    commands = getattr(mc, "commands", None)
    update = getattr(commands, "update_contact", None)
    if update_radio and callable(update):
        present, record = await _mc_radio_lookup_contact_async(
            mc, full_key, timeout_s=_MC_RADIO_LOOKUP_TIMEOUT_S)
        needed = ("type", "flags", "adv_name", "last_advert", "adv_lat", "adv_lon")
        if present is True and isinstance(record, dict) and all(
                record.get(k) is not None for k in needed):
            radio_contact = dict(record)
            radio_contact["public_key"] = full_key
            radio_contact["out_path_len"] = snap["out_path_len"]
            radio_contact["out_path"] = snap["out_path"]
            radio_contact["out_path_hash_mode"] = snap["out_path_hash_mode"]
        else:
            radio_error = ("the radio's own record could not be read, so the "
                           "route was not written back (left reset to flood)")
    if not update_radio:
        radio_error = "radio confirmed it has no such contact; not adding one"
    elif radio_contact is None:
        if radio_error is None:
            radio_error = "the companion library has no update_contact"
    elif callable(update):
        try:
            async with _mc_request_lock(mc):
                result = await update(radio_contact)
            etype = getattr(getattr(result, "type", None), "name", None)
            if (result is not None
                    and getattr(result, "type", None) != EventType.ERROR
                    and etype != "ERROR"):
                radio_ok = True
            else:
                payload = getattr(result, "payload", None)
                radio_error = _mc_device_error_text(payload) if payload else "no response"
        except Exception as e:
            radio_error = str(e)
    else:
        radio_error = "the companion library has no update_contact"

    # OM's own view follows the radio: restore it only when the radio was
    # restored, or when the radio holds no such contact at all (nothing there
    # to disagree with). A failed radio write leaves OM showing the reset.
    route_restored = bool(radio_ok or not update_radio)
    if not route_restored:
        reset_view = dict(snap)
        reset_view["out_path_len"] = -1
        reset_view["out_path"] = ""
        return {
            "ok": False, "route_restored": False, "radio_error": radio_error,
            "contact": reset_view, "restored": None,
        }
    with mc_connections_lock:
        state = mc_connections.get(config_id)
        if isinstance(state, dict):
            for bucket in ("contacts", "live_contacts"):
                mapping = state.get(bucket)
                k = _mc_find_contact_key(mapping, full_key)
                if k is not None and isinstance(mapping.get(k), dict):
                    mapping[k]["out_path_len"] = path_len
                    mapping[k]["out_path"] = out_path
                    if hash_size is not None:
                        mapping[k]["out_path_hash_size"] = hash_size
                    if hash_mode is not None:
                        mapping[k]["out_path_hash_mode"] = hash_mode
    with _mc_contact_archive_lock:
        archive = _mc_archive_load_locked()
        radio_archive = archive.get(str(config_id))
        k = _mc_find_contact_key(radio_archive, full_key)
        if k is not None and isinstance(radio_archive.get(k), dict):
            c = radio_archive[k]
            c["out_path_len"] = path_len
            c["out_path"] = out_path
            if hash_size is not None:
                c["out_path_hash_size"] = hash_size
            if hash_mode is not None:
                c["out_path_hash_mode"] = hash_mode
            _mc_archive_save_locked()
    return {
        "ok": radio_ok, "route_restored": True, "radio_error": radio_error,
        "contact": snap, "restored": {
            "out_path_len": path_len, "out_path": out_path,
            "out_path_hash_size": hash_size, "out_path_hash_mode": hash_mode,
        },
    }


async def _remote_login_async(mc, full_key, password, timeout=12,
                              capture_reply=False, own_key="", config_id=None,
                              contact=None, ping_deadline=None,
                              deadline_mono=None, radio_lookup_cache=None):
    dispatcher = getattr(mc.commands, "dispatcher", None)
    if dispatcher is None:
        raise RuntimeError("MeshCore dispatcher not available")

    full_key = str(full_key or "").strip().lower()
    pubkey_prefix = full_key[:12]
    if config_id is None:
        with mc_connections_lock:
            for cid, state in list(mc_connections.items()):
                if (state or {}).get("mc") is mc:
                    config_id = cid
                    break
    if contact is None and config_id is not None:
        contact = _mc_stored_contact_for_radio(config_id, full_key)
    contact = dict(contact or {})
    contact.setdefault("public_key", full_key)

    rx_events = []
    sub_rx = None
    packets_sent = 0

    def _redact(text):
        return _mc_redact_secret_text(text, password)

    # S556-V (finding 8): the login wait is not fixed at 12 s. The library's
    # rule is suggested_timeout / 800 (commands/binary.py:33); keep the fixed
    # timeout as a floor and cap by the Ping deadline / RPTR Manage budget.
    # The event tasks get a generous hard timeout because suggested_timeout
    # is only known after MSG_SENT; they are always cancelled in finally.
    hard_task_timeout = max(float(timeout or 0.0) + 1.0, _MC_PING_BUDGET_S + 10.0)

    def _on_rx(ev):
        try:
            rx_events.append((time.monotonic(), dict(getattr(ev, "payload", {}) or {})))
        except Exception:
            pass

    if capture_reply and hasattr(mc, "subscribe"):
        try:
            sub_rx = mc.subscribe(EventType.RX_LOG_DATA, _on_rx)
        except Exception:
            sub_rx = None

    def _login_wait_s(sent_payload):
        wait_s = max(0.0, float(timeout or 0.0))
        suggested_ms = None
        if isinstance(sent_payload, dict):
            suggested_ms = sent_payload.get("suggested_timeout")
        if suggested_ms is not None:
            try:
                ms = float(suggested_ms)
                if ms > 0:
                    wait_s = max(wait_s, ms / 800.0)
            except (TypeError, ValueError):
                pass
        for dl in (ping_deadline, deadline_mono):
            if dl is None:
                continue
            try:
                remaining = float(dl) - time.monotonic()
            except (TypeError, ValueError):
                continue
            wait_s = min(wait_s, max(0.05, remaining))
        return max(0.0, wait_s)

    async def _attempt(ct):
        nonlocal packets_sent
        success_task = asyncio.create_task(
            dispatcher.wait_for_event(
                EventType.LOGIN_SUCCESS,
                attribute_filters={"pubkey_prefix": pubkey_prefix},
                timeout=hard_task_timeout,
            )
        )
        failed_task = asyncio.create_task(
            dispatcher.wait_for_event(
                EventType.LOGIN_FAILED,
                attribute_filters={"pubkey_prefix": pubkey_prefix},
                timeout=hard_task_timeout,
            )
        )
        sent_wall = int(time.time())
        sent_mono = time.monotonic()
        rx_events.clear()
        try:
            try:
                # S556-V: serialise the send until MSG_SENT is in hand, then
                # release the lock and wait for LOGIN_SUCCESS/FAILED outside.
                async with _mc_request_lock(mc):
                    sent = await mc.commands.send_login(full_key, password or "")
            except Exception as e:
                err_text = _redact(str(e))
                if _mc_exception_is_not_found(e):
                    return {
                        "ok": False, "sent": False, "error": err_text,
                        "not_found": True,
                        "device_error": None, "pubkey_prefix": pubkey_prefix,
                    }
                raise RuntimeError(err_text)
            if sent is None:
                return {
                    "ok": False, "sent": False,
                    "error": "Device rejected remote login: no response",
                    "not_found": False, "device_error": None,
                    "pubkey_prefix": pubkey_prefix,
                }
            stype = getattr(sent, "type", None)
            sname = getattr(stype, "name", None)
            if stype == EventType.ERROR or sname == "ERROR":
                payload = getattr(sent, "payload", None)
                if not isinstance(payload, dict):
                    payload = {"reason": payload} if payload is not None else {}
                err_text = _redact(
                    f"Device rejected remote login: "
                    f"{_mc_device_error_text(payload)}"
                )
                if _mc_payload_is_not_found(payload):
                    return {
                        "ok": False, "sent": False,
                        "error": err_text,
                        "not_found": True,
                        "device_error": _mc_redact_secret_obj(payload, password),
                        "pubkey_prefix": pubkey_prefix,
                    }
                # Keep the real device error text for RPTR Manage (503) and
                # for Ping's "Not sent: ..." wording (tx_packets == 0).
                raise RuntimeError(err_text)
            # A real MSG_SENT (or an older fake's dict) means the packet left.
            if sname is None or sname == "MSG_SENT":
                packets_sent += 1
            sent_payload = getattr(sent, "payload", None)
            sent_flood = None
            if isinstance(sent_payload, dict) and "type" in sent_payload:
                try:
                    sent_flood = (int(sent_payload.get("type")) == 1)
                except (TypeError, ValueError):
                    sent_flood = None
            login_wait_s = _login_wait_s(sent_payload)
            done, pending = await asyncio.wait(
                [success_task, failed_task],
                timeout=login_wait_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                event = task.result()
                if event is None:
                    continue
                # LOGIN_SUCCESS/FAILED attribute_filters already restrict to our
                # target's pubkey_prefix (reader.py sets it from the push frame);
                # re-check it here so a dispatcher/fake cannot leak another node's
                # login into a false Reachable.
                guard_payload = _mc_event_payload(event)
                ev_prefix = str(guard_payload.get("pubkey_prefix") or "").lower()
                if ev_prefix and not (
                    ev_prefix == pubkey_prefix
                    or pubkey_prefix.startswith(ev_prefix)
                    or ev_prefix.startswith(pubkey_prefix)
                ):
                    continue
                if event.type == EventType.LOGIN_SUCCESS:
                    reply_at = time.monotonic()
                    payload = _mc_event_payload(event)
                    result = {
                        "ok": True,
                        "permissions": payload.get("permissions", 0),
                        "is_admin": bool(payload.get("is_admin")),
                        # Actual ACL role bits (data[7], reader.py's
                        # acl_permissions) when the firmware sends them; a
                        # blank login returning admin is an ACL identity.
                        "acl_permissions": payload.get("acl_permissions"),
                        "pubkey_prefix": payload.get("pubkey_prefix", pubkey_prefix),
                        # The login reply is the ONLY place a repeater reports its own
                        # clock reliably: handleLoginReq starts reply_data with
                        # `now = getRTCClock()->getCurrentTime()` (simple_repeater
                        # MyMesh.cpp ~150); companion onContactResponse copies those 4
                        # bytes into LOGIN_SUCCESS.server_timestamp (companion
                        # MyMesh.cpp ~678-703); reader.py exposes it as
                        # server_timestamp. The anonymous clock can read 0 on a
                        # repeater whose RTC is correct (SI-LJ-Trnovo II, 2026-11-02).
                        "server_timestamp": payload.get("server_timestamp"),
                        "sent": True,
                        "sent_flood": sent_flood,
                    }
                    if capture_reply:
                        result["rtt_ms"] = round(max(0.0, reply_at - sent_mono) * 1000.0, 1)
                        # Match the RX-log row of the LOGIN_OK reply: a RESPONSE or
                        # PATH_RETURN whose outer dest_hash is our pubkey hash and
                        # whose src_hash is this repeater's. Never take just any row.
                        rx = _mc_pick_owner_reply_rx(
                            rx_events, sent_wall, own_key=own_key,
                            peer_key=full_key, sent_mono=sent_mono,
                        )
                        if rx is None:
                            grace = time.monotonic() + 0.5
                            while time.monotonic() < grace and rx is None:
                                await asyncio.sleep(0.05)
                                rx = _mc_pick_owner_reply_rx(
                                    rx_events, sent_wall, own_key=own_key,
                                    peer_key=full_key, sent_mono=sent_mono,
                                )
                        result["reply"] = _mc_owner_rx_fields(rx)
                    return result
                if event.type == EventType.LOGIN_FAILED:
                    result = {
                        "ok": False,
                        "error": "Login failed",
                        "pubkey_prefix": pubkey_prefix,
                        "sent": True,
                        "sent_flood": sent_flood,
                    }
                    if capture_reply:
                        result["rtt_ms"] = round(
                            max(0.0, time.monotonic() - sent_mono) * 1000.0, 1
                        )
                    return result
            # A WRONG password makes the repeater return nothing at all (handleLoginReq
            # returns 0 with no reply), which is indistinguishable from a lost packet,
            # so say what to try instead of just "timed out".
            error = "Login timed out (no reply)"
            if password:
                error += ": a wrong password gets no reply at all, so leave the password empty when this radio is already trusted"
            return {
                "ok": False, "error": error, "pubkey_prefix": pubkey_prefix,
                "sent": True, "timed_out": True, "sent_flood": sent_flood,
            }
        finally:
            for task in (success_task, failed_task):
                if not task.done():
                    task.cancel()

    async def _login_op(ct):
        return await _attempt(ct)

    lookup_deadline = deadline_mono if deadline_mono is not None else ping_deadline
    try:
        outcome = await _mc_run_with_radio_contact_async(
            config_id, mc, full_key, contact, _login_op, label="remote login",
            deadline_mono=lookup_deadline, lookup_cache=radio_lookup_cache,
        )
        if not outcome.get("ok"):
            detail = _redact(outcome.get("reason") or _mc_not_sent_message(
                "the login was not transmitted"))
            raise MCContactSendError(
                detail,
                not_on_radio=outcome.get("not_on_radio"),
                device_error=outcome.get("device_error"),
            )
        contact = outcome.get("contact") or contact
        login = dict(outcome.get("result") or {})

        # A DIRECT login that gets no reply may be on a stale stored path
        # (a repeater in the next room cannot be reached on an old route).
        # Reset the path locally and retry ONCE by flood before reporting the
        # honest no-answer wording.
        # S556-V (finding 1): a wrong password is silent like a lost packet,
        # so SNAPSHOT the stored route before reset_path and restore it on the
        # radio and in OM when the flood retry also gets no reply. If the
        # retry answers, keep the new state.
        if login.get("timed_out") and config_id is not None:
            sent_flood = login.get("sent_flood")
            if sent_flood is True:
                was_direct = False
            elif sent_flood is False:
                was_direct = True
            else:
                try:
                    was_direct = int(contact.get("out_path_len")) >= 0
                except (TypeError, ValueError):
                    was_direct = False
            if was_direct:
                if _mc_ping_time_up(lookup_deadline):
                    login["flood_retry_skipped"] = _MC_PING_TIME_UP
                    log.info(
                        f"[MC:{config_id}] login to {full_key[:12]}: "
                        f"{_MC_PING_TIME_UP.lower()}; stored route kept "
                        f"(out_path_len={contact.get('out_path_len')})"
                    )
                else:
                    route_snapshot = _mc_copy_contact(contact)
                    reset_res = await _mc_reset_contact_path_for_flood_async(
                        config_id, mc, full_key,
                        reason="direct login timed out (no reply)",
                    )
                    if reset_res.get("ok"):
                        contact = dict(contact or {})
                        contact["out_path_len"] = -1
                        contact["out_path"] = ""
                        retry_outcome = await _mc_run_with_radio_contact_async(
                            config_id, mc, full_key, contact, _login_op,
                            label="remote login flood retry",
                            deadline_mono=lookup_deadline,
                            lookup_cache=radio_lookup_cache,
                        )
                        if not retry_outcome.get("ok"):
                            restored = await _mc_restore_contact_route_async(
                                config_id, mc, full_key, route_snapshot,
                                reason="flood login retry was not transmitted",
                                update_radio=not reset_res.get("not_found"),
                            )
                            if restored.get("route_restored"):
                                log.info(
                                    f"[MC:{config_id}] login to {full_key[:12]}: flood retry "
                                    f"was not transmitted; restored stored route "
                                    f"out_path_len={route_snapshot.get('out_path_len')} "
                                    f"out_path={route_snapshot.get('out_path', '')!r} "
                                    f"(RF packets: 0)"
                                )
                            else:
                                log.info(
                                    f"[MC:{config_id}] login to {full_key[:12]}: flood retry "
                                    f"was not transmitted; route left reset to flood ("
                                    f"{restored.get('radio_error') or 'radio not restored'}, "
                                    f"RF packets: 0)"
                                )
                            detail = _redact(
                                retry_outcome.get("reason")
                                or _mc_not_sent_message(
                                    "the flood login retry was not transmitted"))
                            raise MCContactSendError(
                                detail,
                                not_on_radio=retry_outcome.get("not_on_radio"),
                                device_error=retry_outcome.get("device_error"),
                            )
                        contact = retry_outcome.get("contact") or contact
                        login = dict(retry_outcome.get("result") or {})
                        login["flood_retry"] = True
                        login["direct_timed_out"] = True
                        if login.get("timed_out"):
                            restored = await _mc_restore_contact_route_async(
                                config_id, mc, full_key, route_snapshot,
                                reason="flood login retry also got no reply",
                                update_radio=not reset_res.get("not_found"),
                            )
                            contact = dict(restored.get("contact") or route_snapshot)
                            login["route_restored"] = bool(restored.get("route_restored"))
                            if restored.get("route_restored"):
                                radio_note = (
                                    "radio restored via CMD_ADD_UPDATE_CONTACT/update_contact"
                                    if restored.get("ok") else
                                    "radio holds no such contact; OM view restored")
                                log.info(
                                    f"[MC:{config_id}] login to {full_key[:12]}: flood retry "
                                    f"got no reply; restored stored route "
                                    f"out_path_len={route_snapshot.get('out_path_len')} "
                                    f"out_path={route_snapshot.get('out_path', '')!r} "
                                    f"({radio_note}, RF packets: 0)"
                                )
                            else:
                                log.info(
                                    f"[MC:{config_id}] login to {full_key[:12]}: flood retry "
                                    f"got no reply; route left reset to flood ("
                                    f"{restored.get('radio_error') or 'radio not restored'}, "
                                    f"RF packets: 0)"
                                )
                        else:
                            log.info(
                                f"[MC:{config_id}] login to {full_key[:12]}: flood retry "
                                f"answered; keeping new route state "
                                f"out_path_len={contact.get('out_path_len')} "
                                f"out_path={contact.get('out_path', '')!r}"
                            )

        login["packets_sent"] = packets_sent
        login["pubkey_prefix"] = login.get("pubkey_prefix") or pubkey_prefix
        login["contact"] = dict(contact)
        return login
    finally:
        if sub_rx is not None:
            try:
                sub_rx.unsubscribe()
            except Exception:
                pass


def _next_remote_cmd_timestamp(config_id, full_key, now=None):
    """Timestamp for a CLI command: strictly newer than anything this target accepted.

    The repeater ignores a request whose timestamp is not greater than the one it
    last stored from us (`onPeerDataRecv`), and that value comes from the LOGIN,
    which is stamped by the radio clock while commands are stamped here. Two
    different clocks, so "now" alone can be older than the login's +5 s lead and the
    command is dropped without any reply. A per-target floor makes the sequence
    monotonic no matter how the clocks are skewed.
    """
    key = (config_id, full_key)
    now = int(time.time()) if now is None else int(now)
    ts = max(now, int(_remote_cmd_clock_floor.get(key, 0)) + 1)
    _remote_cmd_clock_floor[key] = ts
    return ts


async def _sync_remote_login_clock(mc, config_id, redact_secret=None):
    # The MC radio builds remote-login packets and stamps them with its own RTC.
    # CLI commands are stamped by OM/Python. Keep the radio clock just ahead so a
    # command cannot make the next login look like a replay to older RPTR builds.
    now = int(time.time()) + 5
    prev = _remote_login_clock_floor.get(config_id, 0)
    # A command stamped earlier for one of this radio's targets can be ahead of `now`
    # (the host clock moved backwards, or that target's floor was seeded high). The
    # login must still be newer than anything the repeater has seen from us, or it is
    # dropped as a replay and every setting read fails with a bare timeout.
    futures = [ts for (cid, _key), ts in _remote_cmd_clock_floor.items() if cid == config_id]
    floor = max(futures) if futures else 0
    ts = max(now, prev + 1, floor + 1)
    _remote_login_clock_floor[config_id] = ts
    try:
        async with _mc_request_lock(mc):
            await mc.commands.set_time(ts)
    except Exception as e:
        err_text = _mc_redact_secret_text(str(e), redact_secret)
        log.info(f"[MC:{config_id}] pre-login clock sync skipped: {err_text}")
    return ts


async def _remote_best_effort(label, func, redact_secret=None):
    try:
        data = await func()
        if data is None:
            return {"ok": False, "error": "No response"}
        return {"ok": True, "data": data}
    except Exception as e:
        err_text = _mc_redact_secret_text(str(e), redact_secret)
        log.info(f"[MC] remote {label} failed: {err_text}")
        return {"ok": False, "error": err_text}


async def _remote_best_effort_on_radio(config_id, mc, full_key, contact, label, func,
                                       redact_secret=None, deadline_mono=None,
                                       lookup_cache=None):
    """Run one remote read section through the shared contact-on-radio helper.

    Returns (section_result, updated_contact). A target that is not on the
    radio comes back with not_sent=True, not_on_radio=True and the fixed
    notice, so RPTR Manage can return a 503 that says what happened instead of
    a generic send failure. No contact is ever added to the radio.
    """
    try:
        outcome = await _mc_run_with_radio_contact_async(
            config_id, mc, full_key, contact, func, label=label,
            deadline_mono=deadline_mono, lookup_cache=lookup_cache,
        )
    except Exception as e:
        err_text = _mc_redact_secret_text(str(e), redact_secret)
        log.info(f"[MC] remote {label} failed: {err_text}")
        return {"ok": False, "error": err_text}, contact
    updated = outcome.get("contact") or contact
    if not outcome.get("ok"):
        reason = outcome.get("reason") or _mc_not_sent_message(f"{label} was not sent")
        reason = _mc_redact_secret_text(reason, redact_secret)
        return {"ok": False, "error": reason, "not_sent": True,
                "not_on_radio": bool(outcome.get("not_on_radio"))}, updated
    data = outcome.get("result")
    if data is None:
        return {"ok": False, "error": "No response"}, updated
    return {"ok": True, "data": data}, updated


async def _remote_read_async(config_id, pubkey_prefix, password=None, do_login=False,
                             login_only=False, capture_reply=False,
                             ping_deadline=None, deadline_mono=None,
                             radio_lookup_cache=None):
    mc, _ = _get_mc(config_id)
    if radio_lookup_cache is None:
        radio_lookup_cache = {}
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    full_key, contact = _resolve_mc_contact(contacts, pubkey_prefix)
    lookup_deadline = deadline_mono if deadline_mono is not None else ping_deadline
    async with _remote_admin_lock(config_id, full_key):
        result = {
            "target": full_key[:12],
            "full_key": full_key,
            "name": contact.get("adv_name", full_key[:8]),
            "type": contact.get("type", 0),
        }
        if do_login:
            login_ts = await _sync_remote_login_clock(
                mc, config_id, redact_secret=password)
            login = await _remote_login_async(
                mc, full_key, password or "",
                capture_reply=capture_reply,
                own_key=_mc_self_own_key(config_id),
                config_id=config_id,
                contact=contact,
                ping_deadline=ping_deadline,
                deadline_mono=deadline_mono,
                radio_lookup_cache=radio_lookup_cache,
            )
            result["login"] = login
            if isinstance(login.get("contact"), dict):
                contact = dict(login.get("contact") or contact)
                contact["public_key"] = full_key
            # The login packet carried `login_ts`; every command after it must be
            # newer or the repeater treats it as a replay.
            _remote_cmd_clock_floor[(config_id, full_key)] = max(
                login_ts, int(_remote_cmd_clock_floor.get((config_id, full_key), 0))
            )
            if login_only or not login.get("ok"):
                return _mc_redact_secret_obj(result, password)

        async def _read(label, func):
            nonlocal contact
            section, updated = await _remote_best_effort_on_radio(
                config_id, mc, full_key, contact, label, func,
                redact_secret=password,
                deadline_mono=lookup_deadline,
                lookup_cache=radio_lookup_cache,
            )
            contact = updated or contact
            if section.get("not_sent"):
                raise MCContactSendError(
                    _mc_redact_secret_text(
                        section.get("error") or _mc_not_sent_message(f"{label} was not sent"),
                        password,
                    ),
                    not_on_radio=section.get("not_on_radio"),
                )
            return section

        result["basic"] = await _read(
            "basic",
            lambda c: mc.commands.req_basic_sync(c, min_timeout=6),
        )
        result["owner"] = await _read(
            "owner",
            lambda c: mc.commands.req_owner_sync(c, min_timeout=8),
        )
        # Regions: NOT the library's req_regions_sync — it waits on a tag the
        # firmware never matches, so the read always came back empty/failed and
        # the Manage panel's Regions section had nothing to show (Filip,
        # 2026-10-16). The 0-hop ANON_REQ path below is the one the phone app
        # uses and the one this module already trusts for region discovery.
        result["regions"] = await _read(
            "regions",
            lambda c: _mc_query_responder_regions(
                config_id, mc, full_key, timeout=8, redact_secret=password),
        )
        result["status"] = await _read(
            "status",
            lambda c: mc.commands.req_status_sync(c, min_timeout=8),
        )
        result["telemetry"] = await _read(
            "telemetry",
            lambda c: mc.commands.req_telemetry_sync(c, min_timeout=8),
        )
        result["neighbours"] = await _read(
            "neighbours",
            lambda c: mc.commands.fetch_all_neighbours(c, min_timeout=10),
        )
        result["acl"] = await _read(
            "acl",
            lambda c: mc.commands.req_acl_sync(c, min_timeout=8),
        )
        return _mc_redact_secret_obj(result, password)


def _validate_remote_admin_command(command):
    cmd = " ".join(str(command or "").strip().split())
    if not cmd:
        raise ValueError("Command is required")
    lower = cmd.lower()
    exact = {
        "clock",
        "clock sync",
        # Sets the RTC to 2024-05-15 and reboots. The only way to correct a clock that
        # is AHEAD, because every clock-setting command refuses to go backwards.
        "clkreboot",
        "advert",
        "advert.zerohop",
        "neighbors",
        "omcollect",
        "omcount",
        "reboot",
        "discover.neighbors",
        "get name",
        "get radio",
        "get tx",
        "get radio.rxgain",
        "get repeat",
        # `powersaving` is the query form the firmware implements; `get powersaving`
        # is not in CommonCLI's get list and only ever returned an error.
        "powersaving",
        "ver",
        "board",
        "power",
        "get path.hash.mode",
        "get loop.detect",
        "get txdelay",
        "get direct.txdelay",
        "get rxdelay",
        "get dutycycle",
        "get af",
        "get int.thresh",
        "get agc.reset.interval",
        "get multi.acks",
        "get flood.advert.interval",
        "get advert.interval",
        "get flood.max",
        "get flood.max.advert",
        "get flood.max.unscoped",
        "get public.key",
        "get allow.read.only",
        "get adc.multiplier",
        "get pwrmgt.support",
        "get pwrmgt.source",
        "get pwrmgt.bootreason",
        "get pwrmgt.bootmv",
        "get owner.info",
        "get lat",
        "get lon",
        "get role",
        "get public.key",
        "gps advert",
        "powersaving",
        "get channels",
        "get messages",
        "region",
        "region save",
        "region home",
        "region default",
    }
    prefixes = (
        "set name ",
        "set lat ",
        "set lon ",
        "password ",
        "set tx ",
        "set radio ",
        "set radio.rxgain ",
        "set repeat ",
        "set path.hash.mode ",
        "set loop.detect ",
        "set txdelay ",
        "set direct.txdelay ",
        "set rxdelay ",
        "set dutycycle ",
        "set af ",
        "set int.thresh ",
        "set agc.reset.interval ",
        "set multi.acks ",
        "set flood.advert.interval ",
        "set advert.interval ",
        "set flood.max ",
        "set owner.info ",
        "powersaving ",
        "gps advert ",
        "set channel ",
        "region get ",
        "region put ",
        "region remove ",
        "region allowf ",
        "region denyf ",
        "region home ",
        "region default ",
    )
    # `clock sync` cannot fix a repeater whose clock is unset: the firmware only
    # accepts a timestamp newer than the one carried by the incoming packet, and a
    # local console carries none (0), so it always answers
    # "ERR: clock cannot go backwards" (CommonCLI.cpp). `time <epoch>` compares
    # against the REPEATER's own clock instead, so it is the command that actually
    # sets a repeaters whose clock reads 0. Only a plausible epoch is accepted.
    if lower.startswith("time "):
        arg = lower[5:].strip()
        if not arg.isdigit():
            raise ValueError("time takes a UTC epoch in seconds")
        epoch = int(arg)
        # Ceiling of one day on purpose: a repeater REFUSES to move its clock
        # backwards, so a value pushed years ahead can only be undone with
        # `clkreboot`. One day is enough for any real correction.
        if not (1700000000 <= epoch <= int(time.time()) + 86400):
            raise ValueError("time epoch is out of the plausible range (one day ahead at most)")
        return cmd
    if lower in exact or any(lower.startswith(prefix) for prefix in prefixes):
        return cmd
    raise ValueError("Command is not in the safe remote-admin allowlist")


async def _remote_command_async(config_id, pubkey_prefix, command):
    mc, _ = _get_mc(config_id)
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    full_key, _contact = _resolve_mc_contact(contacts, pubkey_prefix)
    cmd = _validate_remote_admin_command(command)
    async with _remote_admin_lock(config_id, full_key):
        dispatcher = getattr(mc.commands, "dispatcher", None)
        reply_task = None
        if dispatcher is not None:
            reply_task = asyncio.create_task(
                dispatcher.wait_for_event(
                    EventType.CONTACT_MSG_RECV,
                    attribute_filters={"pubkey_prefix": full_key[:12]},
                    timeout=15,
                )
            )
        try:
            # The destination must be the CONTACT DICT, not a bare hex string:
            # send_cmd reads dst["type"] whenever dst_type is not given, which on
            # a string raised before anything was sent (every remote command
            # 500'd until 2026-10-16). Passing dst_type= instead is the wrong
            # route — the library's else-branch warns and forces REPEATER,
            # ignoring the value (seen live in gandalf's journal), so a room
            # server would be addressed as a repeater. Supplying the dict honours
            # the contact's own type and keeps the log clean.
            dst = dict(_contact or {})
            dst["public_key"] = full_key
            dst.setdefault("type", _remote_dst_type(_contact))
            log.info(f"[MC:{config_id}] remote command {cmd!r} to {full_key[:12]} "
                     f"(dst_type={dst['type']})")
            cmd_ts = _next_remote_cmd_timestamp(config_id, full_key)
            # S556-V: serialise the send until MSG_SENT is in hand; the reply
            # is matched by the CONTACT_MSG_RECV task outside the lock.
            async with _mc_request_lock(mc):
                sent = await mc.commands.send_cmd(dst, cmd, timestamp=cmd_ts)
            _raise_if_mc_error(sent, f"remote command {cmd}")
            reply = None
            if reply_task is not None:
                try:
                    reply_event = await reply_task
                    if reply_event is not None:
                        reply = _mc_event_payload(reply_event)
                except Exception:
                    reply = None
            reply_error = _remote_cli_reply_is_error(reply)
            if reply_error and _remote_cli_reply_is_benign_for_command(cmd, reply):
                reply_error = False
            if reply is not None and not reply_error:
                _remote_update_contact_from_command(config_id, full_key, cmd, reply)
            return {
                "ok": not reply_error,
                "command": cmd,
                "sent": _mc_event_type_name(sent),
                "reply": reply,
                "reply_error": reply_error,
                "note": None if reply else "Command sent. No immediate text reply was received.",
            }
        finally:
            if reply_task is not None and not reply_task.done():
                reply_task.cancel()


async def _mc_try_legacy_statusreq(mc, config_id, full_key, contact, pubkey_prefix):
    """One attempt at the legacy companion-protocol status request (CMD 27).

    Returns the payload dict when the node answered, else None. Firmware that
    does not implement CMD 27 answers ERR_CODE_NOT_FOUND; that answer is cached
    per radio, so the following pings go straight to the binary request. That
    saves a serial round trip per ping and keeps a misleading "ERROR" line out
    of the journal: it never meant the node was unreachable.
    """
    if config_id in _mc_legacy_statusreq_unsupported:
        return None
    try:
        legacy_req = b"\x1b" + bytes.fromhex(full_key)
        sent = await mc.commands.send(legacy_req, [EventType.MSG_SENT, EventType.ERROR])
        log.info(
            f"[MC:{config_id}] legacy statusreq send result for {pubkey_prefix[:12]}: "
            f"{sent.type.name}"
        )
        if sent.type == EventType.MSG_SENT and mc.commands.dispatcher is not None:
            legacy_timeout = max(sent.payload.get("suggested_timeout", 4000) / 800.0, 5.0)
            legacy_rx_task = asyncio.create_task(
                mc.commands.dispatcher.wait_for_event(
                    EventType.RX_LOG_DATA,
                    timeout=legacy_timeout,
                )
            )
            legacy_event = await mc.commands.dispatcher.wait_for_event(
                EventType.STATUS_RESPONSE,
                attribute_filters={"pubkey_prefix": full_key[:12]},
                timeout=legacy_timeout,
            )
            legacy_rx = None
            try:
                legacy_rx = await legacy_rx_task
            except Exception:
                legacy_rx = None
            if legacy_event is not None:
                log.info(
                    f"[MC:{config_id}] legacy statusreq returned payload for {pubkey_prefix[:12]} "
                    f"(pubkey_pre={legacy_event.payload.get('pubkey_pre', '?')}, "
                    f"last_rssi={legacy_event.payload.get('last_rssi')}, "
                    f"last_snr={legacy_event.payload.get('last_snr')})"
                )
                result_payload = dict(legacy_event.payload or {})
                result_payload.update(_mc_status_observed_path_fields(full_key, contact, legacy_rx))
                return result_payload
            log.warning(f"[MC:{config_id}] legacy statusreq timed out for {pubkey_prefix[:12]}")
            if legacy_rx is not None:
                log.info(
                    f"[MC:{config_id}] legacy statusreq observed RX_LOG_DATA for {pubkey_prefix[:12]} "
                    f"(path={legacy_rx.payload.get('path', '')!r}, "
                    f"rssi={legacy_rx.payload.get('rssi')}, snr={legacy_rx.payload.get('snr')})"
                )
        elif sent.type == EventType.ERROR:
            payload = getattr(sent, "payload", {}) or {}
            if payload.get("error_code") == 2 or payload.get("code_string") == "ERR_CODE_NOT_FOUND":
                _mc_legacy_statusreq_unsupported.add(config_id)
                log.info(
                    f"[MC:{config_id}] legacy statusreq is not implemented by this firmware "
                    f"({payload.get('code_string', 'ERR_CODE_NOT_FOUND')}) - using the binary request from now on"
                )
            else:
                log.warning(f"[MC:{config_id}] legacy statusreq error for {pubkey_prefix[:12]}: {payload}")
    except Exception as e:
        log.warning(f"[MC:{config_id}] legacy statusreq failed for {pubkey_prefix[:12]}: {e}")
    return None


async def _req_status_async(config_id, pubkey_prefix, prime_trace=False):
    mc, _ = _get_mc(config_id)
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    full_key, contact = _resolve_mc_contact(contacts, pubkey_prefix)
    force_flood = await _force_contact_flood_if_configured(mc, config_id, full_key, contact, "status request")
    log.info(
        f"[MC:{config_id}] req_status_sync starting for {pubkey_prefix[:12]} "
        f"(full_key={full_key[:16]}..., out_path_len={contact.get('out_path_len')}, "
        f"out_path={contact.get('out_path', '')!r}, type={contact.get('type')}, force_flood={force_flood})"
    )
    # No pre-advert: manual-only since 2026-10-16 (Filip, S453). This used to flood an advert
    # and wait 2 s for it to propagate before every status request, so a remote that had
    # rebooted would still have our pubkey (STATUS_RESPONSE is ECDH). Accepted consequence:
    # if a multi-hop ping comes back empty, press Advert once, then ping again. Removing it
    # also takes 2 s off every status request.
    legacy_payload = await _mc_try_legacy_statusreq(mc, config_id, full_key, contact, pubkey_prefix)
    if legacy_payload is not None:
        return legacy_payload

    log.info(f"[MC:{config_id}] falling back to binary req_status_sync for {pubkey_prefix[:12]}")
    if prime_trace and not force_flood:
        # Prime routing first for repeaters/contacts that only have a known RF path
        # after a recent trace. Skip this when the user explicitly forces flood.
        try:
            trace_tag = int(time.time() * 1000) & 0xFFFFFFFF
            trace_res = await mc.commands.send_trace(tag=trace_tag)
            log.info(
                f"[MC:{config_id}] req_status_sync priming trace for {pubkey_prefix[:12]} "
                f"(tag={trace_tag}, result={trace_res.type.name})"
            )
        except Exception as e:
            log.warning(f"[MC:{config_id}] req_status_sync trace prime failed for {pubkey_prefix[:12]}: {e}")

        await asyncio.sleep(1.5)

        try:
            refreshed = await mc.commands.get_contacts()
            if refreshed.type == EventType.CONTACTS:
                refreshed_contacts = refreshed.payload or {}
                with mc_connections_lock:
                    if config_id in mc_connections:
                        old_contacts = mc_connections[config_id].get("contacts", {})
                        old_live_contacts = mc_connections[config_id].get("live_contacts", {})
                        if refreshed_contacts or not old_live_contacts:
                            live_contacts = dict(refreshed_contacts or {}) if refreshed_contacts else {}
                            mc_connections[config_id]["live_contacts"] = live_contacts
                            refreshed_contacts = _merge_mc_contacts_with_archive(config_id, old_contacts, live_contacts)
                            mc_connections[config_id]["contacts"] = refreshed_contacts
                        else:
                            refreshed_contacts = old_contacts
                if refreshed_contacts:
                    _mc_archive_merge_contacts(config_id, refreshed_contacts)
                new_contact = dict(refreshed_contacts.get(full_key, contact))
                new_contact["public_key"] = full_key
                contact = new_contact
                log.info(
                    f"[MC:{config_id}] req_status_sync after trace refresh for {pubkey_prefix[:12]} "
                    f"(out_path_len={contact.get('out_path_len')}, out_path={contact.get('out_path', '')!r})"
                )
        except Exception as e:
            log.warning(f"[MC:{config_id}] req_status_sync contact refresh failed for {pubkey_prefix[:12]}: {e}")
    elif force_flood:
        await _force_contact_flood_if_configured(mc, config_id, full_key, contact, "status request after legacy")

    rx_task = None
    if mc.commands.dispatcher is not None:
        rx_task = asyncio.create_task(
            mc.commands.dispatcher.wait_for_event(
                EventType.RX_LOG_DATA,
                timeout=8.0,
            )
        )
    result = await mc.commands.req_status_sync(contact)
    rx_event = None
    if rx_task is not None:
        try:
            rx_event = await rx_task
        except Exception:
            rx_event = None
    if result is None:
        log.warning(f"[MC:{config_id}] req_status_sync returned None for {pubkey_prefix[:12]}")
        fallback = _build_reachability_fallback(
            config_id, pubkey_prefix, full_key, "binary", rx_event
        )
        if fallback is not None:
            log.info(
                f"[MC:{config_id}] reachability fallback for {pubkey_prefix[:12]} "
                f"(path={fallback.get('observed_path')!r}, "
                f"rssi={fallback.get('observed_rssi')}, snr={fallback.get('observed_snr')})"
            )
            return fallback
    else:
        log.info(
            f"[MC:{config_id}] req_status_sync returned payload for {pubkey_prefix[:12]} "
            f"(pubkey_pre={result.get('pubkey_pre', '?')}, "
            f"last_rssi={result.get('last_rssi')}, last_snr={result.get('last_snr')})"
        )
        result = dict(result)
        result.update(_mc_status_observed_path_fields(full_key, contact, rx_event))
    return result


def _mc_contact_name_for_prefix(contacts, prefix):
    p = str(prefix or "").lower()
    if not p:
        return None
    for key, c in (contacts or {}).items():
        k = str(key or (c or {}).get("public_key") or "").lower()
        if k.startswith(p):
            return (c or {}).get("adv_name") or (c or {}).get("name")
    return None


def _mc_path_relay_hashes(contact):
    """Relay hashes in a contact's stored out_path, or None when flood/unknown.

    [] means a known zero-hop route (out_path_len == 0). out_path_len is the
    companion's path_len byte; with the usual 1-byte hash mode it equals the
    number of relays, so out_path_len=1 is ONE relay, not zero.
    """
    if not isinstance(contact, dict):
        return None
    try:
        out_len = int(contact.get("out_path_len"))
    except (TypeError, ValueError):
        return None
    if out_len < 0:
        return None
    if out_len == 0:
        return []
    size = contact.get("out_path_hash_size")
    try:
        size = int(size)
    except (TypeError, ValueError):
        size = None
    if size not in (1, 2, 3):
        mode = contact.get("out_path_hash_mode")
        try:
            mode = int(mode)
        except (TypeError, ValueError):
            mode = -1
        size = mode + 1 if 0 <= mode <= 2 else 1
    path_hex = re.sub(r"[^0-9a-f]", "", str(contact.get("out_path") or "").lower())
    avail = len(path_hex) // (size * 2)
    if avail < out_len:
        return None
    return [path_hex[i * size * 2:(i + 1) * size * 2] for i in range(out_len)]


def _mc_ping_hash_name(contacts, hash_, full_key="", target_name=""):
    h = str(hash_ or "").strip().lower()
    if not h:
        return "us"
    fk = str(full_key or "").strip().lower()
    if fk and fk.startswith(h):
        return target_name or _mc_contact_name_for_prefix(contacts, h) or h
    return _mc_contact_name_for_prefix(contacts, h) or h


def _mc_ping_trace_hops(nodes, contacts, full_key, target_name):
    """Per-hop list: each SNR is what THAT hop heard from the previous one.

    src/Mesh.cpp:42-67: a relay matching the next payload path hash appends its
    own getSNR() byte to pkt->path and retransmits; the companion appends one
    final SNR byte (what WE heard from the last hop) in MyMesh.cpp:855-886.
    So the first hop's SNR is "us -> first", not "target heard us" whenever
    there are relays in between.
    """
    hops = []
    prev_name = "us"
    prev_hash = ""
    for node in (nodes or []):
        if not isinstance(node, dict):
            continue
        h = str(node.get("hash") or "").strip().lower()
        to_name = _mc_ping_hash_name(contacts, h, full_key, target_name) if h else "us"
        snr = node.get("snr")
        label = f"{prev_name} → {to_name}"
        if snr is not None:
            txt = _mc_ping_fmt_snr_signed(snr)
            if txt is not None:
                label += f" {txt} dB"
        hops.append({
            "from": prev_name, "from_hash": prev_hash,
            "to": to_name, "to_hash": h,
            "snr": snr, "label": label,
        })
        prev_name, prev_hash = to_name, h
    return hops


def _mc_ping_route_back_info(result, contact=None, contacts=None):
    """Route-back wording for the Ping panel from MeshCore packet semantics.

    A DIRECT packet's path field lists hops still to go; every forwarder calls
    removeSelfFromPath() before retransmitting (src/Mesh.cpp:78-110, 334-342),
    so it arrives with path '' however many relays it crossed. Only a FLOOD
    packet's path records the hops it took (Mesh.cpp:344-352 routeRecvPacket).
    Therefore a direct-routed reply's empty path never means zero hops: show
    the stored out_path / trace relay count (or 'unknown'), and name the relay
    when one is known.
    """
    result = result if isinstance(result, dict) else {}
    contact = contact if isinstance(contact, dict) else {}
    contacts = contacts if isinstance(contacts, dict) else {}
    reply = result.get("reply") if isinstance(result.get("reply"), dict) else {}
    trace = result.get("trace") if isinstance(result.get("trace"), dict) else {}
    full_key = str(result.get("full_key") or contact.get("public_key") or "").lower()
    target_name = (
        result.get("target_name") or contact.get("adv_name") or contact.get("name")
        or _mc_contact_name_for_prefix(contacts, full_key)
        or (full_key[:8] if full_key else "target")
    )
    route_type_raw = str(reply.get("reply_route_type") or "").strip()
    route_type_up = route_type_raw.upper()
    direct_routed = "DIRECT" in route_type_up
    flood_routed = "FLOOD" in route_type_up

    trace_relays = []
    if trace.get("state") == "ok" and isinstance(trace.get("relays"), list):
        for r in trace["relays"]:
            if not isinstance(r, dict):
                continue
            h = str(r.get("hash") or "").lower()
            nm = r.get("name") or _mc_ping_hash_name(contacts, h, full_key, target_name)
            if h or nm:
                trace_relays.append((h, nm))

    stored_relays = []
    stored_known = False
    stored_via = ""
    for bucket in (result.get("route_after_login"), result.get("request"), contact):
        if not isinstance(bucket, dict) or bucket.get("out_path_len") is None:
            continue
        # S556-V (finding 3): carry/prefer the path hash mode. Mode m means
        # m+1 bytes (1, 2, 3), exactly as _mc_path_relay_hashes does. An older
        # bucket without a mode falls back to the contact's mode/size.
        effective = dict(bucket)
        size_ok = False
        try:
            size_ok = int(effective.get("out_path_hash_size")) in (1, 2, 3)
        except (TypeError, ValueError):
            size_ok = False
        mode_ok = False
        try:
            mode_ok = 0 <= int(effective.get("out_path_hash_mode")) <= 2
        except (TypeError, ValueError):
            mode_ok = False
        if not size_ok and not mode_ok:
            for src in (contact,):
                try:
                    if int(src.get("out_path_hash_size")) in (1, 2, 3):
                        effective["out_path_hash_size"] = src.get("out_path_hash_size")
                except (TypeError, ValueError):
                    pass
                try:
                    if 0 <= int(src.get("out_path_hash_mode")) <= 2:
                        effective["out_path_hash_mode"] = src.get("out_path_hash_mode")
                except (TypeError, ValueError):
                    pass
        hashes = _mc_path_relay_hashes(effective)
        pre_relays = bucket.get("relays")
        pre_names = bucket.get("relay_names")
        pre_via = bucket.get("via_text")
        pairs = []
        if isinstance(pre_relays, list) and pre_relays:
            for r in pre_relays:
                if not isinstance(r, dict):
                    continue
                h = str(r.get("hash") or "").strip().lower()
                nm = (r.get("name")
                      or _mc_ping_hash_name(contacts, h, full_key, target_name))
                if h or nm:
                    pairs.append((h, nm))
        if not pairs and hashes:
            if isinstance(pre_names, list) and len(pre_names) == len(hashes):
                pairs = [
                    (h, pre_names[i] or _mc_ping_hash_name(
                        contacts, h, full_key, target_name))
                    for i, h in enumerate(hashes)
                ]
            else:
                pairs = [
                    (h, _mc_ping_hash_name(contacts, h, full_key, target_name))
                    for h in hashes
                ]
        stored_known = hashes is not None or bool(pairs)
        stored_relays = pairs
        if pairs and isinstance(pre_via, str) and pre_via.strip():
            stored_via = pre_via.strip()
        break

    if trace_relays:
        relay_pairs = trace_relays
        hops = len(trace_relays)
    elif stored_relays:
        relay_pairs = stored_relays
        hops = len(stored_relays)
    elif trace.get("state") == "ok" or stored_known:
        relay_pairs = []
        hops = 0
    else:
        relay_pairs = []
        hops = None

    if not direct_routed and flood_routed and reply.get("reply_path_len") is not None:
        # A FLOOD packet's path records every forwarder (Mesh.cpp:344-352).
        try:
            hops = int(reply.get("reply_path_len"))
        except (TypeError, ValueError):
            pass

    relay_hashes = [h for h, _ in relay_pairs]
    relay_names = [nm for _, nm in relay_pairs]
    via = " → ".join(relay_names) if relay_names else ""
    if not trace_relays and stored_relays and stored_via:
        via = stored_via
    if hops is None:
        hops_text = "unknown"
    elif hops == 0:
        hops_text = "0 hops"
    else:
        hop_word = "hop" if hops == 1 else "hops"
        hops_text = f"{hops} {hop_word}" + (
            f" via {via}" if (via and direct_routed) else ""
        )
    if direct_routed:
        # S556-V (finding 7): wording comes from facts and never contradicts
        # the Hops row.
        if stored_known:
            if hops == 0:
                route_back_text = "0 hops (direct reply)"
                route_type_text = "direct route (0 hops)"
            else:
                route_back_text = (
                    "stored route (hops not visible in a direct reply)"
                    + (f" via {via}" if via else "")
                )
                route_type_text = "direct route (hops not visible)"
        elif hops == 0:
            route_back_text = "0 hops (direct reply)"
            route_type_text = "direct route (0 hops)"
        else:
            route_back_text = "direct reply (hops not visible; no stored route)"
            route_type_text = "direct route (hops not visible; no stored route)"
    else:
        route_back_text = ""
        route_type_text = route_type_raw or "unknown"
    return {
        "direct_routed": bool(direct_routed),
        "flood_routed": bool(flood_routed),
        "route_type": route_type_raw,
        "route_type_text": route_type_text,
        "hops": hops,
        "stored_known": bool(stored_known),
        "relay_hashes": relay_hashes,
        "relay_names": relay_names,
        "via": via,
        "route_back_text": route_back_text,
        "hops_text": hops_text,
    }


def _mc_ping_trace_plan(full_key, contact, contacts, node_info):
    """Build the out-and-back TRACE path for a known route.

    Known route = direct neighbour (out_path_len == 0) or stored out_path
    (out_path_len > 0). A flood/unknown contact (out_path_len < 0) returns None
    so the caller skips the trace and says "no known route, trace skipped".

    MeshCore TRACE path semantics (src/Mesh.cpp:42-67, 693-715):
      * payload path = out hops + [target] + reversed(out hops);
      * every repeater appends the SNR it heard to pkt->path and retransmits;
      * the companion adds one final SNR byte (what we heard last).
    So for a direct neighbour the path is just [target] (1 entry), for one
    relay [R, target, R] (3 entries), etc.
    """
    try:
        out_len = int(contact.get("out_path_len"))
    except (TypeError, ValueError):
        out_len = -1
    if out_len < 0:
        return None
    full_key = str(full_key or contact.get("public_key") or "").lower()
    if len(full_key) < 2:
        return None

    relays = []
    stored_size = None
    if out_len > 0:
        size = contact.get("out_path_hash_size")
        try:
            size = int(size)
        except (TypeError, ValueError):
            size = None
        if size not in (1, 2, 3):
            mode = contact.get("out_path_hash_mode")
            try:
                mode = int(mode)
            except (TypeError, ValueError):
                mode = -1
            size = mode + 1 if 0 <= mode <= 2 else None
        if size not in (1, 2, 3):
            size = 1
        path_hex = re.sub(r"[^0-9a-f]", "", str(contact.get("out_path") or "").lower())
        if len(path_hex) < out_len * size * 2:
            return None
        relays = [path_hex[i * size * 2:(i + 1) * size * 2] for i in range(out_len)]
        stored_size = size

    if out_len > 0 and stored_size in (1, 2):
        trace_size = stored_size
        trace_relays = list(relays)
    elif out_len > 0:
        # Stored 3-byte hashes have no 3-byte TRACE flag (flags & 3 encodes
        # log2 of 1/2/4/8 bytes, Mesh.cpp:50). Resolve each relay's full key
        # and use 4-byte prefixes, exactly like the route editor in mode 2.
        trace_size = 4
        trace_relays = []
        for h in relays:
            found = None
            for key, c in (contacts or {}).items():
                k = str(key or (c or {}).get("public_key") or "").lower()
                if k.startswith(h.lower()):
                    found = k[:8]
                    break
            if not found:
                return None
            trace_relays.append(found)
    else:
        # Direct neighbour: use the radio's configured path hash mode
        # (0/1/2 -> 1/2/4 bytes for TRACE).
        mode = node_info.get("path_hash_mode") if isinstance(node_info, dict) else None
        try:
            mode = int(mode)
        except (TypeError, ValueError):
            mode = None
        if mode == 0:
            trace_size = 1
        elif mode == 1:
            trace_size = 2
        else:
            trace_size = 4
        trace_relays = []

    target_hash = full_key[:trace_size * 2]
    if len(target_hash) < trace_size * 2:
        return None
    path_hashes = trace_relays + [target_hash] + list(reversed(trace_relays))
    entries = len(path_hashes)
    path_bytes = entries * trace_size
    flags = {1: 0, 2: 1, 4: 2}.get(trace_size, 0)
    if (entries > MC_TRACE_MAX_PATH_ENTRIES
            or path_bytes > MC_TRACE_MAX_PATH_BYTES
            or path_bytes > MC_TRACE_MAX_CMD_PATH_BYTES
            or path_bytes + entries > MC_TRACE_MAX_PUSH_MIXED):
        return None
    timeout_s = max(8.0, min(30.0, MC_TRACE_MIN_TIMEOUT_S + MC_TRACE_PER_HOP_TIMEOUT_S * entries))
    return {
        "path_hashes": path_hashes,
        "path": "".join(path_hashes),
        "path_bytes": path_bytes,
        "entries": entries,
        "hash_size": trace_size,
        "flags": flags,
        "relay_hashes": trace_relays,
        "target_index": len(trace_relays),
        "timeout_s": timeout_s,
    }


async def _mc_ping_trace_query(config_id, mc, full_key, contact, contacts, node_info,
                               ping_deadline=None):
    """Step 1: TRACE to the repeater when a route is known."""
    if _mc_ping_time_up(ping_deadline):
        return {
            "state": "skipped", "sent": False, "skipped": True,
            "reason": _MC_PING_TIME_UP, "note": _MC_PING_TIME_UP,
            "error": None, "path": [], "relays": [], "entries": 0,
            "it_hears_us_snr": None, "we_hear_it_snr": None,
            "target_index": None, "relayed": False, "direct_neighbour": None,
            "hops": [], "hop_text": "", "via_text": "",
            "first_hop_snr": None, "final_snr": None,
        }
    plan = _mc_ping_trace_plan(full_key, contact, contacts, node_info)
    target_name = (
        contact.get("adv_name") or contact.get("name")
        or _mc_contact_name_for_prefix(contacts, full_key)
        or full_key[:8]
    )
    if plan is None:
        return {
            "state": "skipped", "sent": False, "skipped": True,
            "reason": "no known route, trace skipped",
            "note": "no known route, trace skipped",
            "error": None, "path": [], "relays": [], "entries": 0,
            "it_hears_us_snr": None, "we_hear_it_snr": None,
            "target_index": None, "relayed": False, "direct_neighbour": None,
            "hops": [], "hop_text": "", "via_text": "",
            "first_hop_snr": None, "final_snr": None,
        }
    trace_wait_s = float(plan["timeout_s"])
    _remaining = _mc_ping_remaining_s(ping_deadline)
    if _remaining is not None:
        # Keep the whole Ping inside the 95 s route limit.
        trace_wait_s = max(0.5, min(trace_wait_s, _remaining))
    relays = []
    for h in plan["relay_hashes"]:
        relays.append({
            "hash": h,
            "name": _mc_ping_hash_name(contacts, h, full_key, target_name),
        })
    via_text = " → ".join(r["name"] for r in relays if r.get("name"))
    tag = random.randint(1, 0xFFFFFFFF)
    holder = {}

    def _on_trace(ev):
        try:
            p = dict(getattr(ev, "payload", {}) or {})
        except Exception:
            return
        t = p.get("tag")
        if t is not None:
            try:
                if int(t) != tag:
                    return
            except (TypeError, ValueError):
                pass
        if "p" not in holder:
            holder["p"] = p
            holder["at"] = time.monotonic()

    sub = None
    try:
        sub = mc.subscribe(EventType.TRACE_DATA, _on_trace)
        # S556-V: hold the radio request lock only until MSG_SENT is in hand;
        # TRACE_DATA is matched by tag outside the lock.
        async with _mc_request_lock(mc):
            sent = await mc.commands.send_trace(
                auth_code=0, tag=tag, flags=plan["flags"],
                path=bytes.fromhex(plan["path"]),
            )
        if sent is None or getattr(sent, "type", None) == EventType.ERROR:
            return {
                "state": "no_answer", "sent": False,
                "error": str(getattr(sent, "payload", None) or "trace send failed"),
                "note": "no answer (trace was not sent)",
                "path": [], "relays": relays, "entries": plan["entries"],
                "it_hears_us_snr": None, "we_hear_it_snr": None,
                "target_index": plan["target_index"],
                "relayed": bool(relays), "direct_neighbour": not relays,
                "hops": [], "hop_text": "", "via_text": via_text,
                "first_hop_snr": None, "final_snr": None,
                "timeout_s": plan["timeout_s"],
            }
        # send_trace only waits for the local Sent ack; the TRACE_DATA push
        # arrives later. Keep the subscription active while waiting.
        deadline = time.monotonic() + trace_wait_s
        while time.monotonic() < deadline and "p" not in holder:
            await asyncio.sleep(0.05)
    except Exception as e:
        return {
            "state": "no_answer", "sent": False, "error": str(e),
            "note": f"no answer (trace not sent: {e})",
            "path": [], "relays": relays, "entries": plan["entries"],
            "it_hears_us_snr": None, "we_hear_it_snr": None,
            "target_index": plan["target_index"],
            "relayed": bool(relays), "direct_neighbour": not relays,
            "hops": [], "hop_text": "", "via_text": via_text,
            "first_hop_snr": None, "final_snr": None,
            "timeout_s": plan["timeout_s"],
        }
    finally:
        try:
            if sub is not None:
                sub.unsubscribe()
        except Exception:
            pass
    p = holder.get("p")
    if p is None:
        return {
            "state": "no_answer", "sent": True, "tag": tag,
            "error": "No trace came back.",
            "note": "no answer (no trace came back)",
            "path": [], "relays": relays, "entries": plan["entries"],
            "hash_size": plan["hash_size"], "flags": plan["flags"],
            "timeout_s": trace_wait_s, "wait_s": trace_wait_s,
            "it_hears_us_snr": None, "we_hear_it_snr": None,
            "target_index": plan["target_index"],
            "relayed": bool(relays), "direct_neighbour": not relays,
            "hops": [], "hop_text": "", "via_text": via_text,
            "first_hop_snr": None, "final_snr": None,
        }
    nodes = p.get("path") if isinstance(p.get("path"), list) else []
    target_index = plan["target_index"]
    hops = _mc_ping_trace_hops(nodes, contacts, full_key, target_name)
    hop_text = " · ".join(h["label"] for h in hops)
    path_nodes = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        enriched = dict(node)
        if enriched.get("hash"):
            enriched["name"] = _mc_ping_hash_name(
                contacts, enriched.get("hash"), full_key, target_name
            )
        path_nodes.append(enriched)
    relayed = bool(relays)
    direct_neighbour = not relayed
    first_hop_snr = nodes[0].get("snr") if nodes and isinstance(nodes[0], dict) else None
    final_snr = None
    if nodes and isinstance(nodes[-1], dict) and not nodes[-1].get("hash"):
        final_snr = nodes[-1].get("snr")
    elif len(nodes) > plan["entries"] and isinstance(nodes[plan["entries"]], dict):
        final_snr = nodes[plan["entries"]].get("snr")
    # Only a direct neighbour's first/last hop is really "it hears us / we
    # hear it". With relays those SNRs belong to the relay<->relay and
    # relay<->us links (src/Mesh.cpp:42-67 + companion MyMesh.cpp:855-886).
    it_snr = first_hop_snr if direct_neighbour else None
    we_snr = final_snr if direct_neighbour else None
    log.info(
        f"[MC:{config_id}] ping trace reply from {full_key[:12]}: "
        f"{hop_text or 'no hops'} (entries={plan['entries']})"
    )
    return {
        "state": "ok", "sent": True, "tag": tag,
        "error": None, "note": None,
        "path": path_nodes,
        "path_len": p.get("path_len"),
        "path_hash_size": plan["hash_size"],
        "flags": p.get("flags", plan["flags"]),
        "entries": plan["entries"],
        "relays": relays,
        "target_index": target_index,
        "relayed": relayed,
        "direct_neighbour": direct_neighbour,
        "hops": hops,
        "hop_text": hop_text,
        "via_text": via_text,
        "first_hop_snr": first_hop_snr,
        "final_snr": final_snr,
        "it_hears_us_snr": it_snr,
        "we_hear_it_snr": we_snr,
        "timeout_s": plan["timeout_s"],
    }


def _mc_status_is_real(st):
    if not isinstance(st, dict) or st.get("mode") == "reachability":
        return False
    return any(st.get(k) is not None for k in (
        "bat", "uptime", "noise_floor", "last_rssi", "nb_recv",
        "nb_sent", "airtime", "sent_flood", "recv_flood",
    ))


def _mc_ping_query_floor(timeout):
    """Floor for one link-query wait.

    The module constant is used for Ping's default timeout so tests can tune
    it; an explicit non-default timeout (e.g. 0.2 s in unit tests) is kept.
    """
    try:
        t = float(timeout)
    except (TypeError, ValueError):
        return _MC_PING_LINK_TIMEOUT_FLOOR_S
    if t > 0 and t != _MC_PING_LINK_TIMEOUT_S:
        return t
    return _MC_PING_LINK_TIMEOUT_FLOOR_S


def _mc_ping_has_real_library(mc):
    """True when the installed meshcore library exposes MSG_SENT + dispatcher.

    Fakes in unit tests implement req_*_sync directly without a reader; they
    keep using that path. A real MeshCore has commands._reader and
    commands.dispatcher, so send_binary_req returns the MSG_SENT Event whose
    payload carries the companion's suggested_timeout (reader.py:206-214).
    """
    cmds = getattr(mc, "commands", None)
    return (
        cmds is not None
        and getattr(cmds, "_reader", None) is not None
        and getattr(cmds, "dispatcher", None) is not None
        and callable(getattr(cmds, "send_binary_req", None))
        and hasattr(mc, "subscribe")
    )


def _mc_parse_status_raw(raw, pubkey_prefix=""):
    if not raw or len(raw) < 52:
        return None
    try:
        return parse_status(raw, pubkey_prefix=pubkey_prefix)
    except Exception:
        return None


def _mc_parse_telemetry_raw(raw):
    if not raw:
        return None
    try:
        return lpp_parse(raw)
    except Exception:
        return None


def _mc_parse_neighbours_raw(raw, pubkey_prefix_length=4, pubkey_prefix=""):
    if not raw or len(raw) < 4:
        return None
    count = int.from_bytes(raw[0:2], "little", signed=True)
    results = int.from_bytes(raw[2:4], "little", signed=True)
    pk_len = max(1, int(pubkey_prefix_length or 4))
    off = 4
    lst = []
    for _ in range(max(0, results)):
        if off + pk_len + 5 > len(raw):
            break
        pub = raw[off:off + pk_len].hex()
        off += pk_len
        secs = int.from_bytes(raw[off:off + 4], "little", signed=True)
        off += 4
        snr = int.from_bytes(raw[off:off + 1], "little", signed=True) / 4.0
        off += 1
        lst.append({"pubkey": pub, "secs_ago": secs, "snr": snr})
    return {
        "pubkey_prefix": pubkey_prefix,
        "neighbours_count": count,
        "results_count": results,
        "neighbours": lst,
    }


async def _mc_ping_binary_sync(mc, contact, req_type, event_type, *,
                               timeout_s, full_key, login_rtt_ms=None,
                               ping_deadline=None, data=None, context=None,
                               floor_s=None, generic_parser=None):
    """Send one binary request and wait using the companion suggested timeout.

    Returns a dict with ok/sent/error/wait_s/tag/sent_mono/payload/suggested_ms.
    The reply is matched by the MSG_SENT expected_ack tag (reader.py exposes
    the same raw 4-byte tag on the response). Both the request-specific event
    and the generic BINARY_RESPONSE push are captured BEFORE the send, so a
    reply that arrives before MSG_SENT returns is not lost to the tag race;
    generic replies are decoded with generic_parser.
    """
    if _mc_ping_time_up(ping_deadline):
        return {
            "ok": False, "sent": False, "error": _MC_PING_TIME_UP,
            "not_found": False, "wait_s": 0.0, "tag": "",
            "sent_mono": time.monotonic(), "payload": None,
            "suggested_ms": None, "state": "not_sent",
        }
    events = []
    subs = []

    def _on_specific(ev):
        events.append((time.monotonic(), ev, "specific"))

    def _on_generic(ev):
        events.append((time.monotonic(), ev, "generic"))

    sent_mono = time.monotonic()
    try:
        try:
            subs.append(mc.subscribe(event_type, _on_specific))
            if generic_parser is not None:
                subs.append(mc.subscribe(EventType.BINARY_RESPONSE, _on_generic))
        except Exception as e:
            return {
                "ok": False, "sent": False, "error": str(e),
                "not_found": False, "wait_s": float(timeout_s or 0), "tag": "",
                "sent_mono": sent_mono, "payload": None, "suggested_ms": None,
            }
        reg_timeout = _mc_ping_remaining_s(ping_deadline) or max(float(timeout_s or 0), 30.0)
        try:
            # S556-V (finding 2): hold the library's per-radio request lock
            # from the send until MSG_SENT returns our tag, then release it
            # and wait for the matching reply by tag outside the lock.
            async with _mc_request_lock(mc):
                sent = await mc.commands.send_binary_req(
                    contact, req_type, data=data, context=context or {},
                    min_timeout=reg_timeout,
                )
        except Exception as e:
            return {
                "ok": False, "sent": False, "error": str(e),
                "not_found": _mc_exception_is_not_found(e),
                "wait_s": float(timeout_s or 0), "tag": "",
                "sent_mono": sent_mono, "payload": None, "suggested_ms": None,
            }
        if sent is None or getattr(sent, "type", None) == EventType.ERROR:
            err_payload = getattr(sent, "payload", None) if sent is not None else None
            if not isinstance(err_payload, dict):
                err_payload = {"reason": err_payload} if err_payload is not None else {}
            return {
                "ok": False, "sent": False,
                "error": _mc_device_error_text(err_payload) if err_payload else "no response",
                "not_found": _mc_payload_is_not_found(err_payload),
                "wait_s": float(timeout_s or 0), "tag": "",
                "sent_mono": sent_mono, "payload": None, "suggested_ms": None,
                "device_error": err_payload,
            }
        sent_mono = time.monotonic()
        expected_tag = _mc_result_expected_ack(sent)
        suggested_ms = None
        sent_payload = getattr(sent, "payload", None)
        if isinstance(sent_payload, dict):
            suggested_ms = sent_payload.get("suggested_timeout")
        wait_s = _mc_ping_link_wait_s(
            suggested_ms, login_rtt_ms, deadline_mono=ping_deadline,
            floor_s=(floor_s if floor_s is not None else _MC_PING_LINK_TIMEOUT_FLOOR_S),
        )
        deadline = sent_mono + wait_s
        match_payload = None
        while True:
            for at, ev, kind in events:
                if not _mc_binary_event_matches(ev, expected_tag, full_key[:12]):
                    continue
                if kind == "specific":
                    try:
                        match_payload = dict(getattr(ev, "payload", {}) or {})
                    except Exception:
                        match_payload = {}
                    break
                evp = dict(getattr(ev, "payload", {}) or {})
                try:
                    raw = bytes.fromhex(str(evp.get("data") or ""))
                except (TypeError, ValueError):
                    raw = b""
                parsed = generic_parser(raw) if callable(generic_parser) else None
                if parsed is not None:
                    match_payload = parsed
                    break
            if match_payload is not None or time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.05)
        base = {
            "wait_s": wait_s, "tag": expected_tag, "sent_mono": sent_mono,
            "suggested_ms": suggested_ms, "payload": None, "not_found": False,
        }
        if match_payload is None:
            return {**base, "ok": False, "sent": True, "error": "timeout"}
        return {**base, "ok": True, "sent": True, "payload": match_payload, "error": None}
    except Exception as e:
        return {
            "ok": False, "sent": False, "error": str(e),
            "not_found": _mc_exception_is_not_found(e),
            "wait_s": float(timeout_s or 0), "tag": "",
            "sent_mono": sent_mono, "payload": None, "suggested_ms": None,
        }
    finally:
        for sub in subs:
            try:
                if sub is not None:
                    sub.unsubscribe()
            except Exception:
                pass


async def _mc_ping_status_query(config_id, mc, full_key, contact,
                                timeout=_MC_PING_LINK_TIMEOUT_S,
                                login_rtt_ms=None, ping_deadline=None):
    """Step 3a: binary STATUS after login (guests may read it, MyMesh.cpp:216)."""
    if _mc_ping_time_up(ping_deadline):
        return {"state": "not_sent", "sent": False, "status": None,
                "error": _MC_PING_TIME_UP, "note": _MC_PING_TIME_UP}
    if _mc_ping_has_real_library(mc):
        r = await _mc_ping_binary_sync(
            mc, contact, BinaryReqType.STATUS, EventType.STATUS_RESPONSE,
            timeout_s=timeout, full_key=full_key,
            login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
            floor_s=_mc_ping_query_floor(timeout),
            generic_parser=lambda raw: _mc_parse_status_raw(raw, full_key[:12]),
        )
        base = {
            "wait_s": r.get("wait_s"), "tag": r.get("tag"),
            "sent_mono": r.get("sent_mono"),
            "suggested_timeout_ms": r.get("suggested_ms"),
        }
        if not r.get("sent"):
            return {
                "state": "no_answer", "sent": False, "status": None,
                "error": r.get("error") or "status send failed",
                "note": "no answer", "not_found": bool(r.get("not_found")),
                **base,
            }
        try:
            res = dict(r.get("payload") or {}) if r.get("payload") is not None else None
        except Exception:
            res = None
        if not _mc_status_is_real(res):
            return {
                "state": "no_answer", "sent": True, "status": None,
                "error": "No answer to the status request.", "note": "no answer",
                **base,
            }
        return {"state": "ok", "sent": True, "status": res, "error": None, "note": None, **base}
    try:
        res = await mc.commands.req_status_sync(contact, min_timeout=timeout)
    except Exception as e:
        not_found = _mc_exception_is_not_found(e)
        return {
            "state": "no_answer", "sent": not not_found, "status": None,
            "error": str(e), "note": "no answer", "not_found": not_found,
            "wait_s": float(timeout or 0),
        }
    if not _mc_status_is_real(res):
        return {
            "state": "no_answer", "sent": True, "status": None,
            "error": "No answer to the status request.", "note": "no answer",
            "wait_s": float(timeout or 0),
        }
    return {
        "state": "ok", "sent": True, "status": dict(res), "error": None, "note": None,
        "wait_s": float(timeout or 0),
    }


def _mc_pick_telemetry_sensor(readings, kind):
    """Prefer the repeater's own channel (TELEM_CHANNEL_SELF = 1)."""
    hits = [r for r in readings
            if isinstance(r, dict) and str(r.get("type") or "").lower() == kind
            and r.get("value") is not None]
    for r in hits:
        if int(r.get("channel") or 0) == 1:
            return r.get("value")
    return hits[0].get("value") if hits else None


def _mc_parse_telemetry_payload(lpp):
    readings = []
    for entry in (lpp if isinstance(lpp, list) else []):
        if not isinstance(entry, dict):
            continue
        readings.append({
            "channel": entry.get("channel"),
            "type": str(entry.get("type") or "").lower(),
            "value": entry.get("value"),
        })
    battery_v = _mc_pick_telemetry_sensor(readings, "voltage")
    mcu_temp_c = _mc_pick_telemetry_sensor(readings, "temperature")
    try:
        battery_v = float(battery_v) if battery_v is not None else None
    except (TypeError, ValueError):
        battery_v = None
    try:
        mcu_temp_c = float(mcu_temp_c) if mcu_temp_c is not None else None
    except (TypeError, ValueError):
        mcu_temp_c = None
    return {
        "state": "ok",
        "readings": readings,
        "battery_v": battery_v,
        "mcu_temp_c": mcu_temp_c,
        "error": None,
        "note": None,
    }


async def _mc_ping_telemetry_query(config_id, mc, full_key, contact,
                                   timeout=_MC_PING_LINK_TIMEOUT_S,
                                   login_rtt_ms=None, ping_deadline=None):
    """Step 3b: binary TELEMETRY (guest gets battery V + MCU temp)."""
    if _mc_ping_time_up(ping_deadline):
        return {"state": "not_sent", "sent": False, "readings": [],
                "battery_v": None, "mcu_temp_c": None,
                "error": _MC_PING_TIME_UP, "note": _MC_PING_TIME_UP}
    if _mc_ping_has_real_library(mc):
        r = await _mc_ping_binary_sync(
            mc, contact, BinaryReqType.TELEMETRY, EventType.TELEMETRY_RESPONSE,
            timeout_s=timeout, full_key=full_key,
            login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
            floor_s=_mc_ping_query_floor(timeout),
            generic_parser=_mc_parse_telemetry_raw,
        )
        base = {
            "wait_s": r.get("wait_s"), "tag": r.get("tag"),
            "sent_mono": r.get("sent_mono"),
            "suggested_timeout_ms": r.get("suggested_ms"),
        }
        if not r.get("sent"):
            return {"state": "no_answer", "sent": False, "readings": [],
                    "battery_v": None, "mcu_temp_c": None,
                    "error": r.get("error") or "telemetry send failed",
                    "note": "no answer", "not_found": bool(r.get("not_found")),
                    **base}
        lpp = r.get("payload")
        if not isinstance(lpp, list) or not lpp:
            return {"state": "no_answer", "sent": True, "readings": [],
                    "battery_v": None, "mcu_temp_c": None,
                    "error": "No answer to the telemetry request.",
                    "note": "no answer", **base}
        out = _mc_parse_telemetry_payload(lpp)
        out["sent"] = True
        out.update(base)
        return out
    try:
        lpp = await mc.commands.req_telemetry_sync(contact, min_timeout=timeout)
    except Exception as e:
        not_found = _mc_exception_is_not_found(e)
        return {"state": "no_answer", "sent": not not_found, "readings": [],
                "battery_v": None, "mcu_temp_c": None,
                "error": str(e), "note": "no answer", "not_found": not_found,
                "wait_s": float(timeout or 0)}
    if not isinstance(lpp, list) or not lpp:
        return {"state": "no_answer", "sent": True, "readings": [],
                "battery_v": None, "mcu_temp_c": None,
                "error": "No answer to the telemetry request.", "note": "no answer",
                "wait_s": float(timeout or 0)}
    out = _mc_parse_telemetry_payload(lpp)
    out["sent"] = True
    out["wait_s"] = float(timeout or 0)
    return out


def _mc_neighbours_req_data(count=8, offset=0, order_by=2, pubkey_prefix_length=4):
    """Same payload meshcore commands/binary.py req_neighbours_async builds."""
    return (
        b"\x00"
        + int(count).to_bytes(1, "little", signed=False)
        + int(offset).to_bytes(2, "little", signed=False)
        + int(order_by).to_bytes(1, "little", signed=False)
        + int(pubkey_prefix_length).to_bytes(1, "little", signed=False)
        + random.randint(1, 0xFFFFFFFF).to_bytes(4, "little", signed=False)
    )


async def _mc_ping_neighbours_query(config_id, mc, full_key, contact, contacts,
                                    target_type, timeout=_MC_PING_NEIGHBOURS_TIMEOUT_S,
                                    login_rtt_ms=None, ping_deadline=None):
    """Step 3c: binary NEIGHBOURS (guests may read them on repeaters).

    Repeater MyMesh.cpp:276-371 has no role check on REQ_TYPE_GET_NEIGHBOURS,
    so a guest can ask. Stock room-server MyMesh.cpp:151-217 implements only
    STATUS/TELEMETRY/ACL and never answers it, so skip the packet there.
    """
    if _mc_ping_time_up(ping_deadline):
        return {"state": "not_sent", "sent": False, "count": 0,
                "results_count": 0, "list": [],
                "error": _MC_PING_TIME_UP, "note": _MC_PING_TIME_UP}
    if int(target_type or 0) == 3:
        return {
            "state": "no_answer", "sent": False, "count": 0,
            "results_count": 0, "list": [],
            "error": "Room server firmware does not answer neighbours requests.",
            "note": "no answer",
        }
    if _mc_ping_has_real_library(mc):
        r = await _mc_ping_binary_sync(
            mc, contact, BinaryReqType.NEIGHBOURS, EventType.NEIGHBOURS_RESPONSE,
            timeout_s=timeout, full_key=full_key,
            login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
            data=_mc_neighbours_req_data(count=8, offset=0, order_by=2,
                                         pubkey_prefix_length=4),
            context={"pubkey_prefix_length": 4},
            floor_s=_mc_ping_query_floor(timeout),
            generic_parser=lambda raw: _mc_parse_neighbours_raw(
                raw, 4, full_key[:12]
            ),
        )
        base = {
            "wait_s": r.get("wait_s"), "tag": r.get("tag"),
            "sent_mono": r.get("sent_mono"),
            "suggested_timeout_ms": r.get("suggested_ms"),
        }
        if not r.get("sent"):
            return {"state": "no_answer", "sent": False, "count": 0,
                    "results_count": 0, "list": [],
                    "error": r.get("error") or "neighbours send failed",
                    "note": "no answer", "not_found": bool(r.get("not_found")),
                    **base}
        try:
            res = dict(r.get("payload") or {}) if r.get("payload") is not None else None
        except Exception:
            res = None
        if not isinstance(res, dict):
            return {"state": "no_answer", "sent": True, "count": 0,
                    "results_count": 0, "list": [],
                    "error": "No answer to the neighbours request.",
                    "note": "no answer", **base}
        res = {**res, **base}
    else:
        try:
            res = await mc.commands.req_neighbours_sync(
                contact, count=8, offset=0, order_by=2,
                pubkey_prefix_length=4, min_timeout=timeout,
            )
        except Exception as e:
            not_found = _mc_exception_is_not_found(e)
            return {"state": "no_answer", "sent": not not_found, "count": 0,
                    "results_count": 0, "list": [], "error": str(e),
                    "note": "no answer", "not_found": not_found,
                    "wait_s": float(timeout or 0)}
        if not isinstance(res, dict):
            return {"state": "no_answer", "sent": True, "count": 0,
                    "results_count": 0, "list": [],
                    "error": "No answer to the neighbours request.",
                    "note": "no answer", "wait_s": float(timeout or 0)}
        res = {**res, "wait_s": float(timeout or 0)}
    entries = []
    for n in (res.get("neighbours") or []):
        if not isinstance(n, dict):
            continue
        pub = str(n.get("pubkey") or "").lower()
        entries.append({
            "pubkey": pub,
            "name": _mc_contact_name_for_prefix(contacts, pub),
            "snr": n.get("snr"),
            "secs_ago": n.get("secs_ago"),
        })
    entries.sort(
        key=lambda x: (x.get("snr") is not None,
                       float(x["snr"]) if x.get("snr") is not None else -999.0),
        reverse=True,
    )
    count = res.get("neighbours_count")
    if count is None:
        count = len(entries)
    return {
        "state": "ok", "sent": True,
        "count": int(count), "results_count": res.get("results_count"),
        "list": entries[:5], "reported_total": len(entries),
        "error": None, "note": None,
        "wait_s": res.get("wait_s"), "tag": res.get("tag"),
        "sent_mono": res.get("sent_mono"),
        "suggested_timeout_ms": res.get("suggested_timeout_ms"),
    }


class _McOwnerInfoReqType:
    """REQ_TYPE_GET_OWNER_INFO (0x07) for library send_binary_req.

    Installed meshcore.packets.BinaryReqType stops at NEIGHBOURS (0x06);
    simple_repeater/MyMesh.cpp defines REQ_TYPE_GET_OWNER_INFO 0x07 for
    FIRMWARE_VER_LEVEL >= 2. send_binary_req only reads request_type.value.
    """
    value = 0x07


async def _mc_ping_owner_info_query(config_id, mc, full_key, contact,
                                    timeout=_MC_PING_ANON_TIMEOUT_S,
                                    login_rtt_ms=None, ping_deadline=None):
    """Ask REQ_TYPE_GET_OWNER_INFO (0x07) as a logged-in client.

    Repeater handleRequest answers [sender_timestamp:4]["<firmware>\\n<name>\\
    n<owner_info>"] (examples/simple_repeater/MyMesh.cpp:453-456); companion
    onContactResponse strips the echoed timestamp and emits BINARY_RESPONSE
    with the request tag + that text (examples/companion_radio/MyMesh.cpp:
    737-745). Library send_binary_req returns MSG_SENT expected_ack = tag
    (commands/base.py send_binary_req) and reader.py exposes the same tag on
    BINARY_RESPONSE. Only a tag match is accepted.
    """
    if _mc_ping_time_up(ping_deadline):
        return {"state": "not_sent", "sent": False, "name": "", "owner": "",
                "firmware": "", "error": _MC_PING_TIME_UP,
                "note": _MC_PING_TIME_UP, "rtt_ms": None}
    if not hasattr(mc, "commands") or not hasattr(mc.commands, "send_binary_req"):
        return {"state": "no_answer", "sent": False, "name": "", "owner": "",
                "firmware": "", "error": "Library has no send_binary_req",
                "note": "no answer", "rtt_ms": None}
    binary_events = []

    def _on_binary(ev):
        binary_events.append((time.monotonic(), ev))

    sub = None
    sent_mono = time.monotonic()
    try:
        if hasattr(mc, "subscribe"):
            sub = mc.subscribe(EventType.BINARY_RESPONSE, _on_binary)
        try:
            # S556-V: serialise the send until MSG_SENT gives us our tag.
            async with _mc_request_lock(mc):
                sent = await mc.commands.send_binary_req(
                    contact, _McOwnerInfoReqType, min_timeout=timeout
                )
        except Exception as e:
            return {"state": "no_answer", "sent": False, "name": "", "owner": "",
                    "firmware": "", "error": str(e), "note": "no answer", "rtt_ms": None,
                    "not_found": _mc_exception_is_not_found(e),
                    "wait_s": float(timeout or 0)}
        if sent is None or getattr(sent, "type", None) == EventType.ERROR:
            err_payload = getattr(sent, "payload", None) if sent is not None else None
            if not isinstance(err_payload, dict):
                err_payload = {"reason": err_payload} if err_payload is not None else {}
            return {"state": "no_answer", "sent": False, "name": "", "owner": "",
                    "firmware": "", "error": "Owner info request was not sent.",
                    "note": "no answer", "rtt_ms": None,
                    "device_error": err_payload,
                    "not_found": _mc_payload_is_not_found(err_payload),
                    "wait_s": float(timeout or 0)}
        sent_mono = time.monotonic()
        expected_tag = _mc_result_expected_ack(sent)
        suggested_ms = None
        sent_payload = getattr(sent, "payload", None)
        if isinstance(sent_payload, dict):
            suggested_ms = sent_payload.get("suggested_timeout")
        if login_rtt_ms is not None or ping_deadline is not None or suggested_ms is not None:
            wait_s = _mc_ping_link_wait_s(
                suggested_ms, login_rtt_ms, deadline_mono=ping_deadline,
                floor_s=_mc_ping_query_floor(timeout),
            )
        else:
            wait_s = float(timeout)
        deadline = sent_mono + wait_s
        match = None
        while time.monotonic() < deadline:
            for at, ev in binary_events:
                if _mc_binary_event_matches(ev, expected_tag, full_key[:12]):
                    match = (at, ev)
                    break
            if match is not None:
                break
            await asyncio.sleep(0.05)
        if match is None:
            return {"state": "no_answer", "sent": True, "name": "", "owner": "",
                    "firmware": "", "error": "No answer to the owner info request.",
                    "note": "no answer", "rtt_ms": None,
                    "wait_s": wait_s, "tag": expected_tag,
                    "sent_mono": sent_mono, "suggested_timeout_ms": suggested_ms}
        at, ev = match
        data_hex = (dict(getattr(ev, "payload", {}) or {})).get("data") or ""
        try:
            text = bytes.fromhex(str(data_hex)).split(b"\x00", 1)[0].decode(
                "utf-8", "ignore"
            )
        except (TypeError, ValueError):
            text = ""
        lines = text.replace("\r", "").split("\n")
        if len(lines) >= 3:
            firmware, name, owner = lines[0].strip(), lines[1].strip(), "\n".join(lines[2:]).strip()
        elif len(lines) == 2:
            firmware, name, owner = "", lines[0].strip(), lines[1].strip()
        else:
            firmware, name, owner = "", "", ""
        if not name and not owner:
            return {"state": "no_answer", "sent": True, "name": "", "owner": "",
                    "firmware": "", "error": "Owner info reply could not be parsed.",
                    "note": "no answer", "rtt_ms": None}
        return {
            "state": "ok", "sent": True, "name": name, "owner": owner,
            "firmware": firmware,
            "rtt_ms": round(max(0.0, at - sent_mono) * 1000.0, 1),
            "error": None, "note": None,
        }
    finally:
        if sub is not None:
            try:
                sub.unsubscribe()
            except Exception:
                pass


async def _mc_ping_refresh_contact(config_id, mc, full_key, contact, wait_s=2.0):
    """Pick up the out_path learned by a PATH_RETURN (login flood reply).

    Verified path: repeater createPathReturn() answers a flood login;
    BaseChatMesh::onContactPathRecv stores the learned out_path and
    onContactPathUpdated pushes PUSH_CODE_PATH_UPDATED 0x81
    (examples/companion_radio/MyMesh.cpp:396-401,
    src/helpers/BaseChatMesh.cpp:364-370); meshcore reader.py dispatches
    EventType.PATH_UPDATE on 0x81 and MeshCore marks contacts dirty; OM's
    on_path_update refreshes contacts with get_contacts() (mesh_mc.py
    on_path_update). We wait for that state, and if PATH_UPDATE never arrives
    ask the companion for contacts once (a local serial command, no RF) so a
    PATH_RETURN that updated the radio store still reaches this Ping.
    """
    deadline = time.monotonic() + max(0.0, float(wait_s))
    cur = dict(contact or {})
    contacts = {}
    while True:
        with mc_connections_lock:
            state = mc_connections.get(config_id, {}) or {}
            contacts = dict(state.get("contacts", {}) or {})
            stored = contacts.get(full_key)
            if isinstance(stored, dict):
                cur = dict(stored)
                cur["public_key"] = full_key
        try:
            out_len = int(cur.get("out_path_len"))
        except (TypeError, ValueError):
            out_len = -1
        if out_len >= 0:
            contacts[full_key] = cur
            return cur, contacts
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.05)

    # If OM's PATH_UPDATE handler is still fetching contacts, let it finish and
    # re-read the refreshed contact before making our own get_contacts call.
    if config_id in _mc_path_refresh_active:
        active_deadline = time.monotonic() + 1.5
        while time.monotonic() < active_deadline and config_id in _mc_path_refresh_active:
            await asyncio.sleep(0.05)
        with mc_connections_lock:
            state = mc_connections.get(config_id, {}) or {}
            contacts = dict(state.get("contacts", {}) or {})
            stored = contacts.get(full_key)
            if isinstance(stored, dict):
                cur = dict(stored)
                cur["public_key"] = full_key
        try:
            out_len = int(cur.get("out_path_len"))
        except (TypeError, ValueError):
            out_len = -1
        if out_len >= 0:
            contacts[full_key] = cur
            return cur, contacts

    if (config_id not in _mc_path_refresh_active
            and hasattr(mc, "commands")
            and hasattr(mc.commands, "get_contacts")):
        try:
            async with _mc_request_lock(mc):
                r = await mc.commands.get_contacts()
            if r is not None and getattr(r, "type", None) == EventType.CONTACTS:
                fresh = dict(getattr(r, "payload", {}) or {})
                new_contact = fresh.get(full_key)
                if isinstance(new_contact, dict):
                    with mc_connections_lock:
                        state = mc_connections.get(config_id)
                        if state:
                            live = dict(state.get("live_contacts", {}) or {})
                            live.update(fresh)
                            state["live_contacts"] = live
                            old = dict((state.get("contacts") or {}).get(full_key) or {})
                            old.update(new_contact)
                            old["public_key"] = full_key
                            state.setdefault("contacts", {})[full_key] = old
                            cur = dict(old)
                            contacts = dict(state.get("contacts") or {})
        except Exception as e:
            log.info(f"[MC:{config_id}] ping contact refresh skipped: {e}")
    return cur, contacts


def _mc_ping_clock_from_replies(login, status):
    """Clock carried by the LOGIN_OK reply (or status, if ever present).

    Verified: handleLoginReq starts reply_data with
    `uint32_t now = getRTCClock()->getCurrentTimeUnique(); memcpy(reply_data,
    &now, 4)` (simple_repeater/MyMesh.cpp ~149-150); companion
    onContactResponse copies those 4 bytes to LOGIN_SUCCESS.server_timestamp
    (companion MyMesh.cpp ~678-703); reader.py exposes server_timestamp on
    LOGIN_SUCCESS. STATUS's handleRequest starts reply_data with the echoed
    sender_timestamp, which companion strips before BINARY_RESPONSE, and
    RepeaterStats itself has no clock — so the login reply is the clock source
    in practice; a status_timestamp/clock field is accepted if a variant has it.
    """
    for src, name in ((login or {}, "login"), (status or {}, "status")):
        if not isinstance(src, dict):
            continue
        for key in ("server_timestamp", "clock", "timestamp"):
            val = src.get(key)
            if val is None:
                continue
            try:
                num = int(val)
            except (TypeError, ValueError):
                continue
            if num > 0:
                return num, name
    return None, None


# S555-S: one Ping per (radio config_id, target full key) at a time.
# Flask threads submit coroutines to the MC loop concurrently, so the guard uses
# a plain threading.Lock. The token is released in the coroutine's finally —
# even if run_mc() timed out and returned early, the slot stays held until the
# coroutine really ends. A 120 s expiry is the safety net for a task that never
# ends (a later request clears the stale entry).
_PING_INFLIGHT_EXPIRY_S = 120.0
_ping_inflight_guard: dict = {}  # (config_id, full_key) -> (expires_at, token)
_ping_inflight_lock = threading.Lock()


class MCPingInFlightError(RuntimeError):
    """A Ping to the same radio + target full key is already running."""


def _ping_inflight_now():
    return time.monotonic()


def _ping_inflight_acquire(config_id, full_key):
    """Claim the Ping slot for (radio, target full key), or return None."""
    key = (str(config_id or ""), str(full_key or "").strip().lower())
    now = _ping_inflight_now()
    with _ping_inflight_lock:
        entry = _ping_inflight_guard.get(key)
        if entry is not None:
            expires_at, _token = entry
            if now < expires_at:
                return None
            log.warning(
                f"[MC:{config_id}] ping in-flight guard for {key[1][:12]} expired "
                f"after {_PING_INFLIGHT_EXPIRY_S:.0f}s; clearing"
            )
            _ping_inflight_guard.pop(key, None)
        token = object()
        _ping_inflight_guard[key] = (now + _PING_INFLIGHT_EXPIRY_S, token)
        return token


def _ping_inflight_release(config_id, full_key, token):
    """Release only our own claim; a later claim after expiry is left alone."""
    key = (str(config_id or ""), str(full_key or "").strip().lower())
    with _ping_inflight_lock:
        entry = _ping_inflight_guard.get(key)
        if entry is not None and entry[1] is token:
            _ping_inflight_guard.pop(key, None)


async def _ping_mc_node_async(config_id, pubkey_prefix, password=None,
                              password_source=None):
    """S555-S: resolve the target, then allow one Ping per (radio, full key).

    S556-U: password_source is an optional browser hint ("typed" vs "saved"/
    "blank"); the password itself stays in memory only and is scrubbed from
    both logs and the returned result.
    """
    mc, _state = _get_mc(config_id)
    _mc_refuse_self_key(config_id, pubkey_prefix, "ping")
    with mc_connections_lock:
        state = dict(mc_connections.get(config_id, {}) or {})
        contacts = dict(state.get("contacts", {}) or {})
        node_info = dict(state.get("node_info", {}) or {})
    full_key, contact = _resolve_mc_contact(contacts, pubkey_prefix)
    token = _ping_inflight_acquire(config_id, full_key)
    if token is None:
        log.info(
            f"[MC:{config_id}] ping {full_key[:12]} already in-flight; "
            f"refusing second request"
        )
        raise MCPingInFlightError("A Ping to this node is already running.")
    late_replies = None
    try:
        late_replies = _McPingLateReplies(mc, config_id, full_key)
        res = await _ping_mc_node_impl_async(
            config_id, pubkey_prefix, password, mc, full_key, contact,
            contacts, node_info, late_replies=late_replies,
            password_source=password_source,
        )
        # S556-U: defense in depth — the password must never appear in the
        # JSON returned to the browser, even if a library error quoted it.
        return _mc_redact_secret_obj(res, password)
    finally:
        if late_replies is not None:
            late_replies.close()
        _ping_inflight_release(config_id, full_key, token)


def _mc_ping_not_sent_result(config_id, full_key, result, tx, reason, login=None,
                             not_on_radio=False):
    """Final Ping result when nothing was transmitted (tx_packets == 0).

    Every wording must say "Not sent: <reason>" — never "did not hear us" or
    "no answer", which would claim an air attempt that never happened.
    """
    reason = _mc_not_sent_message(reason)
    result = dict(result or {})
    not_on_radio = bool(not_on_radio or result.get("not_on_radio"))
    if login is not None:
        result["login"] = login
    not_sent_trace = {
        "state": "not_sent", "sent": False, "error": reason, "note": reason,
        "path": [], "relays": [], "entries": 0,
        "it_hears_us_snr": None, "we_hear_it_snr": None,
        "target_index": None,
    }
    result.update({
        "reachable": False,
        "rate_limited": False,
        "retry_after_s": None,
        "owner": None,
        "owner_source": None,
        "reply": {},
        "rtt_ms": None,
        "trace": not_sent_trace,
        "anonymous": {
            "state": "not_sent", "rate_limited": False, "retry_after_s": None,
            "owner": {"state": "not_sent", "note": reason, "error": reason},
            "clock": {
                "state": "not_sent", "clock": None, "delta_s": None,
                "wrong": False, "clock_wrong": False, "source": "none",
                "error": reason, "note": reason,
            },
            "regions": {"state": "not_sent", "names": [], "error": reason,
                        "note": reason},
        },
        "status_state": "not_sent",
        "not_on_radio": not_on_radio,
        "status": None,
        "status_error": reason,
        "status_message": reason,
        "telemetry_state": "not_sent",
        "telemetry": None,
        "telemetry_error": reason,
        "neighbours_state": "not_sent",
        "neighbours": None,
        "neighbours_error": reason,
        "note": reason,
    })
    if login is not None:
        login["packets_sent"] = 0
        if not_on_radio:
            login["not_on_radio"] = True
    result["tx_breakdown"] = tx
    result["air_packets"] = sum(tx.values())
    result["summary"] = _mc_ping_summary_text(result)
    log.info(
        f"[MC:{config_id}] ping {full_key[:12]} done: reachable=False "
        f"login=False trace=not_sent anon=not_sent status=not_sent "
        f"tx_packets={result['air_packets']} summary={result['summary']!r}"
    )
    return result


async def _ping_mc_node_impl_async(config_id, pubkey_prefix, password,
                                   mc, full_key, contact, contacts, node_info,
                                   late_replies=None, password_source=None):
    """S555-R Ping for a repeater / room server, one panel of independent steps.

    1. LOGIN first: saved RPTR Manage password when the browser has one, else
       blank guest. Works by flood (handleLoginReq(..., packet->isRouteFlood()))
       and its LOGIN_OK reply is the reachability proof with the reply's
       SNR/RSSI, route and RTT. A flood reply is a PATH_RETURN that updates the
       contact's out_path (PATH_UPDATE -> get_contacts refresh) and makes later
       steps direct.
    2. As guest/saved login: STATUS + TELEMETRY + NEIGHBOURS (independent).
       When the route is still flood, log in can still ask
       REQ_TYPE_GET_OWNER_INFO (0x07) for owner info.
    3. Anonymous OWNER/clock/REGIONS ONLY when the route is direct: a repeater
       drops a flood anonymous request and it would waste the 4/180 s budget.
       When still not direct they report "skipped: needs a direct route" and
       no slot is reserved. Clock falls back to the login reply clock when the
       anonymous BASIC clock cannot be sent/answered.
    4. TRACE when a route is known (more often after step 1).
    5. A login that gets no answer is reported honestly: a repeater sends NO
       reply to a password it does not accept (MeshCore MyMesh.cpp
       handleLoginReq returns 0, onAnonDataRecv returns on reply_len == 0), so
       silence cannot distinguish a wrong/blank password from "not heard".
       status_state is login_no_answer_reachable (another step proved it hears
       us), login_no_answer_unreachable (nothing answered) or
       saved_login_no_answer (a saved password got no answer). Anonymous steps
       still run when the route is direct. A guest session is logged out at
       the end and never saved.
    """
    try:
        ctype = int(contact.get("type", contact.get("contact_type", 0)) or 0)
    except (TypeError, ValueError):
        ctype = 0
    base = {
        "ok": True,
        "pubkey_pre": full_key[:12],
        "full_key": full_key,
        "radio_id": config_id,
        "target_type": ctype,
        "target_name": contact.get("adv_name") or contact.get("name") or full_key[:8],
    }
    if ctype not in (2, 3):
        log.info(
            f"[MC:{config_id}] ping {full_key[:12]}: contact type {ctype} is not a "
            f"repeater/room server; no anonymous or status request sent"
        )
        return {
            **base,
            "reachable": None,
            "companion": True,
            "status_state": "unsupported",
            "note": (
                "MeshCore companion/chat nodes do not answer status or anonymous "
                "owner/clock/region requests. A Ping cannot test reachability "
                "without sending traffic; use DM (an ACK proves delivery) or "
                "Trace Probe."
            ),
        }

    _ensure_mc_tx_allowed("MC ping")
    ping_started = time.monotonic()
    ping_deadline = ping_started + _MC_PING_BUDGET_S - _MC_PING_BUDGET_SAFETY_S
    radio_lookup_cache = {}
    out_len = contact.get("out_path_len")
    try:
        out_len_num = int(out_len) if out_len is not None else -1
    except (TypeError, ValueError):
        out_len_num = -1
    request_meta = {
        "out_path": contact.get("out_path", "") or "",
        "out_path_len": out_len_num,
        "out_path_hash_size": contact.get("out_path_hash_size"),
        "out_path_hash_mode": contact.get("out_path_hash_mode"),
        "direct": out_len_num >= 0,
        "flood": out_len_num < 0,
    }
    result = {
        **base,
        "reachable": False,
        "rate_limited": False,
        "retry_after_s": None,
        "owner": None,
        "owner_source": None,
        "reply": {},
        "rtt_ms": None,
        "request": request_meta,
        "route_after_login": None,
        "route_back": None,
        "trace": None,
        "anonymous": None,
        "login": None,
        "status_state": "not_attempted",
        "status": None,
        "status_error": None,
        "status_message": None,
        "status_wait_s": None,
        "telemetry_state": "not_attempted",
        "telemetry": None,
        "telemetry_error": None,
        "telemetry_wait_s": None,
        "neighbours_state": "not_attempted",
        "neighbours": None,
        "neighbours_error": None,
        "neighbours_wait_s": None,
    }
    tx = {
        "trace": 0, "anon_owner": 0, "anon_clock": 0, "anon_regions": 0,
        "login": 0, "status": 0, "telemetry": 0, "neighbours": 0,
        "owner_info": 0,
    }
    any_answered = False
    has_saved_password = isinstance(password, str) and password != ""
    login_password = password if has_saved_password else ""
    # S556-U: "typed" is only a browser hint carried in the POST body; a
    # non-empty password without it keeps the existing "saved" wording so old
    # callers/tests stay compatible, and an empty password is the blank guest.
    if has_saved_password:
        hint = str(password_source or "").strip().lower()
        if hint == "typed":
            login_source = "typed"
            password_source_norm = "typed"
        else:
            login_source = "saved"
            password_source_norm = "saved"
    else:
        login_source = "guest"
        password_source_norm = "blank"

    def _redact(value):
        return _mc_redact_secret_text(value, password)

    # ---- 1) LOGIN FIRST (a; works by flood) --------------------------------
    login = {}
    not_sent_reason = None
    not_on_radio = False
    try:
        if _mc_ping_time_up(ping_deadline):
            raise MCContactSendError(_MC_PING_TIME_UP)
        login_res = None
        last_type_error = None
        for extra in (
            {"capture_reply": True, "ping_deadline": ping_deadline,
             "radio_lookup_cache": radio_lookup_cache},
            {"capture_reply": True},
            {},
        ):
            try:
                login_res = await _remote_read_async(
                    config_id, pubkey_prefix, password=login_password,
                    do_login=True, login_only=True, **extra,
                )
                last_type_error = None
                break
            except TypeError as te:
                msg = str(te)
                if not any(k in msg for k in (
                        "capture_reply", "ping_deadline",
                        "radio_lookup_cache", "unexpected keyword")):
                    raise
                last_type_error = te
        if login_res is None and last_type_error is not None:
            raise last_type_error
        login = dict(_mc_redact_secret_obj(
            (login_res or {}).get("login") or {}, password
        ) or {})
        # A real send counts as transmitted unless the helper explicitly says
        # nothing left the radio (target not on the radio / rejected before TX).
        packets = login.get("packets_sent")
        if packets is None:
            sent_flag = login.get("sent")
            packets = 0 if (login.get("not_sent") or sent_flag is False) else 1
        tx["login"] = max(0, int(packets or 0))
        if isinstance(login.get("contact"), dict):
            contact = dict(login.get("contact") or contact)
            contact["public_key"] = full_key
    except MCContactSendError as e:
        not_sent_reason = _mc_not_sent_message(_redact(str(e)))
        not_on_radio = bool(getattr(e, "not_on_radio", False))
        log.warning(
            f"[MC:{config_id}] ping {full_key[:12]} login NOT SENT ({login_source}): "
            f"{not_sent_reason}"
        )
        login = {"ok": False, "error": not_sent_reason, "not_sent": True,
                 "reason": not_sent_reason, "not_on_radio": not_on_radio}
    except Exception as e:
        err_text = _redact(str(e))
        if _mc_exception_is_not_found(e):
            not_sent_reason = _MC_NOT_ON_RADIO_MESSAGE
            not_on_radio = True
            log.warning(
                f"[MC:{config_id}] ping {full_key[:12]} login NOT SENT ({login_source}): "
                f"{not_sent_reason}"
            )
            login = {"ok": False, "error": not_sent_reason, "not_sent": True,
                     "reason": not_sent_reason, "not_on_radio": True}
        else:
            log.warning(
                f"[MC:{config_id}] ping {full_key[:12]} login failed ({login_source}): "
                f"{err_text}"
            )
            login = {"ok": False, "error": err_text}
    login["source"] = login_source
    login["password_source"] = password_source_norm
    login["blank_guest_login"] = (login_source == "guest")
    login["role"] = _mc_login_role_name(login)
    login["label"] = _mc_ping_login_label(login)
    if not isinstance(login.get("reply"), dict):
        login["reply"] = _mc_owner_rx_fields(None)
    if not_sent_reason is None and not login.get("ok") and not tx["login"]:
        not_sent_reason = _mc_not_sent_message(
            _redact(login.get("error") or login.get("reason")
                    or "the login was not transmitted")
        )
        if "not on the radio's contact list" in not_sent_reason.lower():
            not_on_radio = True
    if not_sent_reason is not None:
        not_sent_reason = _mc_not_sent_message(_redact(not_sent_reason))
        login["ok"] = False
        login["not_sent"] = True
        login["error"] = not_sent_reason
        login["reason"] = not_sent_reason
        login["source"] = login_source
        login["password_source"] = password_source_norm
        login["blank_guest_login"] = (login_source == "guest")
        login["role"] = _mc_login_role_name(login)
        login["label"] = _mc_ping_login_label(login)
        if not_on_radio:
            login["not_on_radio"] = True
        if not isinstance(login.get("reply"), dict):
            login["reply"] = _mc_owner_rx_fields(None)
        result["login"] = login
        return _mc_ping_not_sent_result(
            config_id, full_key, result, tx, not_sent_reason, login=login,
            not_on_radio=not_on_radio,
        )
    login_ok = bool(login.get("ok"))
    result["login"] = login
    guest_logged_in = login_ok and login_source == "guest"
    try:
        login_rtt_ms = (float(login.get("rtt_ms"))
                        if login.get("rtt_ms") is not None else None)
    except (TypeError, ValueError):
        login_rtt_ms = None
    if login_ok:
        any_answered = True
        login_reply = login.get("reply") or {}
        if login.get("rtt_ms") is not None or login_reply.get("reply_captured"):
            result["reply"] = login_reply
            result["rtt_ms"] = login.get("rtt_ms")
        log.info(
            f"[MC:{config_id}] ping {full_key[:12]} LOGIN_OK ({login_source}) — it hears us "
            f"rtt={login.get('rtt_ms')}ms snr={login_reply.get('reply_snr')} "
            f"rssi={login_reply.get('reply_rssi')} path={login_reply.get('reply_path')!r}"
        )

    # PATH_RETURN on a flood login teaches the direct out_path; wait for the
    # normal PATH_UPDATE -> get_contacts refresh so later steps use it. A
    # login that got no answer sends nothing back, so there is no PATH_RETURN
    # to wait for.
    if login_ok:
        contact, contacts = await _mc_ping_refresh_contact(
            config_id, mc, full_key, contact
        )
    try:
        out_len_after = int(contact.get("out_path_len"))
    except (TypeError, ValueError):
        out_len_after = -1
    route_direct = out_len_after >= 0
    route_relay_hashes = _mc_path_relay_hashes({
        "out_path_len": out_len_after,
        "out_path": contact.get("out_path", "") or "",
        "out_path_hash_size": contact.get("out_path_hash_size"),
        "out_path_hash_mode": contact.get("out_path_hash_mode"),
    }) or []
    target_display = (
        contact.get("adv_name") or contact.get("name")
        or result.get("target_name") or full_key[:8]
    )
    route_relays = [
        {"hash": h, "name": _mc_ping_hash_name(contacts, h, full_key, target_display)}
        for h in route_relay_hashes
    ]
    route_relay_names = [r["name"] for r in route_relays if r.get("name")]
    route_via = " → ".join(route_relay_names)
    result["route_after_login"] = {
        "out_path": contact.get("out_path", "") or "",
        "out_path_len": out_len_after,
        "out_path_hash_size": contact.get("out_path_hash_size"),
        "out_path_hash_mode": contact.get("out_path_hash_mode"),
        "direct": route_direct,
        "direct_routed": route_direct,
        "zero_hop": route_direct and out_len_after == 0 and not route_relays,
        "hops": out_len_after if route_direct else None,
        "relays": route_relays,
        "relay_names": route_relay_names,
        "via_text": route_via,
    }
    if route_direct != (out_len_num >= 0):
        if route_direct:
            route_label = (
                f"direct via {route_via} (out_path_len={out_len_after})"
                if route_via else
                (f"direct this node (out_path_len=0, zero-hop)"
                 if out_len_after == 0 else
                 f"direct, {out_len_after} hop(s) (out_path_len={out_len_after})")
            )
        else:
            route_label = f"flood (out_path_len={out_len_after})"
        log.info(
            f"[MC:{config_id}] ping {full_key[:12]}: route after login is {route_label}"
        )

    # ---- 2) LOGGED-IN REQUESTS (b; independent) ----------------------------
    async def _step_with_contact(label, fn):
        nonlocal contact
        outcome = await _mc_run_with_radio_contact_async(
            config_id, mc, full_key, contact, fn, label=label,
            deadline_mono=ping_deadline, lookup_cache=radio_lookup_cache,
        )
        if not outcome.get("ok"):
            reason = outcome.get("reason") or _mc_not_sent_message(f"{label} was not sent")
            if outcome.get("not_on_radio"):
                result["not_on_radio"] = True
            return None, reason
        contact = outcome.get("contact") or contact
        return outcome.get("result"), None

    login_owner = None
    if not login_ok:
        result["telemetry_state"] = "needs_login"
        result["neighbours_state"] = "needs_login"
        log.info(
            f"[MC:{config_id}] ping {full_key[:12]} {login_source} login got no "
            f"answer; status needs a login ({_redact(login.get('error') or 'no reply')})"
        )
    else:
        if _mc_ping_time_up(ping_deadline):
            status_res, status_not_sent = ({
                "state": "not_sent", "sent": False, "status": None,
                "error": _MC_PING_TIME_UP, "note": _MC_PING_TIME_UP,
            }, None)
        else:
            try:
                status_res, status_not_sent = await _step_with_contact(
                    "status",
                    lambda c: _mc_ping_status_query(
                        config_id, mc, full_key, c, login_rtt_ms=login_rtt_ms,
                        ping_deadline=ping_deadline,
                    ),
                )
            except Exception as e:
                status_res, status_not_sent = ({"state": "no_answer", "sent": True,
                                                "status": None, "error": str(e),
                                                "note": "no answer"}, None)
        if status_not_sent:
            status_res = {"state": "not_sent", "sent": False, "status": None,
                          "error": status_not_sent, "note": status_not_sent}
        if status_res.get("sent"):
            tx["status"] = 1
        if status_res.get("state") == "ok":
            result["status_state"] = "ok"
            result["status"] = status_res.get("status")
            any_answered = True
        elif status_res.get("state") == "not_sent":
            result["status_state"] = "not_sent"
            result["status_error"] = status_res.get("error") or _mc_not_sent_message("status was not sent")
            result["status_message"] = result["status_error"]
        else:
            result["status_state"] = "no_answer"
            result["status_error"] = status_res.get("error") or "No answer to the status request."
            result["status_wait_s"] = status_res.get("wait_s")
            _mc_ping_watch_late(late_replies, status_res, "status")

        if _mc_ping_time_up(ping_deadline):
            telem_res, telem_not_sent = ({
                "state": "not_sent", "sent": False, "readings": [],
                "battery_v": None, "mcu_temp_c": None,
                "error": _MC_PING_TIME_UP, "note": _MC_PING_TIME_UP,
            }, None)
        else:
            try:
                telem_res, telem_not_sent = await _step_with_contact(
                    "telemetry",
                    lambda c: _mc_ping_telemetry_query(
                        config_id, mc, full_key, c, login_rtt_ms=login_rtt_ms,
                        ping_deadline=ping_deadline,
                    ),
                )
            except Exception as e:
                telem_res, telem_not_sent = ({"state": "no_answer", "sent": True,
                                              "readings": [], "battery_v": None,
                                              "mcu_temp_c": None, "error": str(e),
                                              "note": "no answer"}, None)
        if telem_not_sent:
            telem_res = {"state": "not_sent", "sent": False, "readings": [],
                         "battery_v": None, "mcu_temp_c": None,
                         "error": telem_not_sent, "note": telem_not_sent}
        if telem_res.get("sent"):
            tx["telemetry"] = 1
        if telem_res.get("state") == "ok":
            result["telemetry_state"] = "ok"
            result["telemetry"] = telem_res
            any_answered = True
        elif telem_res.get("state") == "not_sent":
            result["telemetry_state"] = "not_sent"
            result["telemetry_error"] = telem_res.get("error") or _mc_not_sent_message("telemetry was not sent")
        else:
            result["telemetry_state"] = "no_answer"
            result["telemetry_error"] = telem_res.get("error") or "No answer to the telemetry request."
            result["telemetry_wait_s"] = telem_res.get("wait_s")
            _mc_ping_watch_late(late_replies, telem_res, "telemetry")

        if _mc_ping_time_up(ping_deadline):
            nb_res, nb_not_sent = ({
                "state": "not_sent", "sent": False, "count": 0,
                "results_count": 0, "list": [],
                "error": _MC_PING_TIME_UP, "note": _MC_PING_TIME_UP,
            }, None)
        else:
            try:
                nb_res, nb_not_sent = await _step_with_contact(
                    "neighbours",
                    lambda c: _mc_ping_neighbours_query(
                        config_id, mc, full_key, c, contacts, ctype,
                        login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
                    ),
                )
            except Exception as e:
                nb_res, nb_not_sent = ({"state": "no_answer", "sent": False, "count": 0,
                                        "results_count": 0, "list": [], "error": str(e),
                                        "note": "no answer"}, None)
        if nb_not_sent:
            nb_res = {"state": "not_sent", "sent": False, "count": 0,
                      "results_count": 0, "list": [],
                      "error": nb_not_sent, "note": nb_not_sent}
        if nb_res.get("sent"):
            tx["neighbours"] = 1
        if nb_res.get("state") == "ok":
            result["neighbours_state"] = "ok"
            result["neighbours"] = nb_res
            any_answered = True
        elif nb_res.get("state") == "not_sent":
            result["neighbours_state"] = "not_sent"
            result["neighbours_error"] = nb_res.get("error") or _mc_not_sent_message("neighbours was not sent")
        else:
            result["neighbours_state"] = "no_answer"
            result["neighbours_error"] = nb_res.get("error") or "No answer to the neighbours request."
            result["neighbours_wait_s"] = nb_res.get("wait_s")
            _mc_ping_watch_late(late_replies, nb_res, "neighbours")

        # Anonymous OWNER cannot go direct when the route is still flood, so
        # use the logged-in REQ_TYPE_GET_OWNER_INFO (0x07) instead.
        if not route_direct:
            if _mc_ping_time_up(ping_deadline):
                oi_step, oi_not_sent = ({
                    "state": "not_sent", "sent": False, "name": "", "owner": "",
                    "firmware": "", "error": _MC_PING_TIME_UP,
                    "note": _MC_PING_TIME_UP, "rtt_ms": None,
                }, None)
            else:
                try:
                    oi_step, oi_not_sent = await _step_with_contact(
                        "owner info",
                        lambda c: _mc_ping_owner_info_query(
                            config_id, mc, full_key, c, timeout=_MC_PING_ANON_TIMEOUT_S,
                            login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
                        ),
                    )
                except Exception as e:
                    oi_step, oi_not_sent = ({"state": "no_answer", "sent": False,
                                             "name": "", "owner": "", "firmware": "",
                                             "error": str(e), "note": "no answer",
                                             "rtt_ms": None}, None)
            if oi_not_sent:
                oi_res = {"state": "not_sent", "sent": False, "name": "", "owner": "",
                          "firmware": "", "error": oi_not_sent, "note": oi_not_sent,
                          "rtt_ms": None}
            else:
                oi_res = oi_step if isinstance(oi_step, dict) else {
                    "state": "no_answer", "sent": False, "name": "", "owner": "",
                    "firmware": "", "error": None, "note": "no answer", "rtt_ms": None,
                }
            if oi_res.get("sent"):
                tx["owner_info"] = 1
            if oi_res.get("state") == "ok":
                any_answered = True
                login_owner = {
                    "name": oi_res.get("name", ""), "owner": oi_res.get("owner", ""),
                    "clock": None, "source": "login_req",
                    "firmware": oi_res.get("firmware", ""),
                }
                result["owner"] = login_owner
                result["owner_source"] = "login_req"
                log.info(
                    f"[MC:{config_id}] ping {full_key[:12]} owner via logged-in REQ: "
                    f"name={_redact(str(login_owner['name']))!r} "
                    f"owner={_redact(str(login_owner['owner']))!r}"
                )
            elif oi_res.get("state") == "not_sent":
                log.info(
                    f"[MC:{config_id}] ping {full_key[:12]} owner REQ NOT SENT: "
                    f"{_redact(str(oi_res.get('error') or ''))}"
                )
            else:
                log.info(
                    f"[MC:{config_id}] ping {full_key[:12]} owner REQ no answer: "
                    f"{_redact(str(oi_res.get('error') or ''))}"
                )
                _mc_ping_watch_late(late_replies, oi_res, "owner info")

    # ---- 3) ANONYMOUS (c; ONLY when direct; no budget if skipped) ----------
    anon = {
        "state": "no_answer", "rate_limited": False, "retry_after_s": None,
        "owner": {"state": "no_answer", "note": "no answer"},
        "clock": {"state": "no_answer", "note": "no answer"},
        "regions": {"state": "no_answer", "names": [], "note": "no answer"},
    }
    # Stock room-server firmware has no ANON_REQ dispatch at all: its
    # onAnonDataRecv treats every ANON_REQ as a login attempt using data[8]
    # (examples/simple_room_server/MyMesh.cpp:324-410). Sending OWNER/REGIONS/
    # BASIC there would waste air and could be misread as a login reply, so
    # OM skips those packets and shows an honest no-answer per section.
    is_room = (ctype == 3)
    room_anon_note = "no answer (room server firmware does not implement anonymous requests)"
    skip_direct_note = "skipped: needs a direct route"
    fallback_clock, fallback_clock_src = _mc_ping_clock_from_replies(
        login, result.get("status")
    )

    if _mc_ping_time_up(ping_deadline):
        # S556-V (nit 1): no anonymous request may be sent once the Ping
        # budget is spent (it would spend the repeater's 4/180 s slot for a
        # reply that cannot be waited for).
        owner_section = {
            "state": "skipped", "note": _MC_PING_TIME_UP,
            "error": _MC_PING_TIME_UP,
        }
        clock_section = {
            "state": "skipped", "clock": None, "delta_s": None,
            "wrong": False, "clock_wrong": False, "source": "none",
            "error": None, "note": _MC_PING_TIME_UP,
        }
        regions_section = {
            "state": "skipped", "names": [], "error": None,
            "note": _MC_PING_TIME_UP,
        }
    elif not route_direct:
        # A repeater silently drops anonymous OWNER/clock/REGIONS on flood
        # (onAnonDataRecv packet->isRouteDirect()), so do not spend the 4/180 s
        # budget on a request that cannot be answered.
        owner_section = {
            "state": "skipped", "note": skip_direct_note, "error": None,
        }
        clock_section = {
            "state": "skipped", "clock": None, "delta_s": None,
            "wrong": False, "clock_wrong": False, "source": "none",
            "error": None, "note": skip_direct_note,
        }
        regions_section = {
            "state": "skipped", "names": [], "error": None,
            "note": skip_direct_note,
        }
        if fallback_clock:
            clock_section = _mc_ping_clock_info(
                fallback_clock, source=fallback_clock_src
            )
    elif is_room:
        owner_section = {
            "state": "no_answer", "note": room_anon_note,
            "error": room_anon_note,
        }
        clock_section = {
            "state": "no_answer", "clock": None, "delta_s": None,
            "wrong": False, "clock_wrong": False, "source": "none",
            "error": room_anon_note, "note": room_anon_note,
        }
        if fallback_clock:
            clock_section = _mc_ping_clock_info(
                fallback_clock, source=fallback_clock_src
            )
        regions_section = {
            "state": "no_answer", "names": [], "error": room_anon_note,
            "note": room_anon_note,
        }
    else:
        # Direct repeater: OWNER, BASIC (only if OWNER gave no clock) and
        # REGIONS are independent anonymous sections (4/180 s budget).
        try:
            owner_res = await _mc_anon_owner_query(
                config_id, mc, full_key, contact, timeout=_MC_PING_ANON_TIMEOUT_S,
                login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
            )
        except Exception as e:
            owner_res = {
                "reachable": False, "rate_limited": False, "error": str(e),
                "owner": None, "reply": {}, "rtt_ms": None, "sent": False,
            }
        if owner_res.get("sent"):
            tx["anon_owner"] = 1
        if not owner_res.get("reachable"):
            _mc_ping_watch_late(late_replies, owner_res, "anonymous owner")
        owner_reply = owner_res.get("reply") or {}
        if (owner_res.get("reachable") and isinstance(owner_reply, dict)
                and (owner_reply.get("reply_captured")
                     or not (result.get("reply") or {}))):
            result["reply"] = owner_reply
            result["rtt_ms"] = owner_res.get("rtt_ms")
        owner_data = None
        if owner_res.get("time_up"):
            owner_section = {
                "state": "skipped", "note": _MC_PING_TIME_UP,
                "error": _MC_PING_TIME_UP,
            }
        elif owner_res.get("rate_limited"):
            owner_section = {
                "state": "limited", "retry_after_s": owner_res.get("retry_after_s"),
                "error": owner_res.get("error"),
                "note": owner_res.get("error") or "Anonymous request limit reached (4 per 180 s).",
            }
        elif owner_res.get("reachable") and isinstance(owner_res.get("owner"), dict):
            any_answered = True
            cand = owner_res.get("owner") or {}
            if cand.get("name") or cand.get("owner"):
                owner_data = cand
                owner_section = {
                    "state": "ok", "name": cand.get("name", ""),
                    "owner": cand.get("owner", ""), "clock": cand.get("clock"),
                    "note": None, "error": None,
                }
                result["owner"] = cand
                result["owner_source"] = "anonymous"
            else:
                owner_section = {
                    "state": "no_answer",
                    "note": "no answer (owner reply could not be parsed)",
                    "error": "Owner reply could not be parsed.",
                }
        elif owner_res.get("reachable"):
            any_answered = True
            owner_section = {
                "state": "no_answer",
                "note": "no answer (owner reply could not be parsed)",
                "error": "Owner reply could not be parsed.",
            }
        else:
            owner_section = {
                "state": "no_answer", "note": "no answer",
                "error": owner_res.get("error"),
            }
        if owner_section.get("state") == "no_answer":
            owner_section["wait_s"] = owner_res.get("wait_s")

        owner_clock = owner_data.get("clock") if isinstance(owner_data, dict) else None
        try:
            owner_clock_num = int(owner_clock) if owner_clock is not None else 0
        except (TypeError, ValueError):
            owner_clock_num = 0
        if owner_clock_num > 0:
            clock_section = _mc_ping_clock_info(owner_clock_num, source="owner")
        else:
            try:
                clock_res = await _mc_anon_clock_query(
                    config_id, mc, full_key, contact, timeout=_MC_PING_ANON_TIMEOUT_S,
                    login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
                )
            except Exception as e:
                clock_res = {
                    "ok": False, "state": "no_answer", "sent": False,
                    "clock": None, "features": 0, "error": str(e),
                }
            if clock_res.get("sent"):
                tx["anon_clock"] = 1
            if not clock_res.get("ok"):
                _mc_ping_watch_late(late_replies, clock_res, "anonymous clock")
            if clock_res.get("state") == "skipped":
                clock_section = {
                    "state": "skipped", "clock": None, "delta_s": None,
                    "wrong": False, "clock_wrong": False, "source": "none",
                    "error": None, "note": _MC_PING_TIME_UP,
                }
            elif clock_res.get("ok"):
                any_answered = True
                clock_section = _mc_ping_clock_info(
                    clock_res.get("clock"), source="basic",
                    features=clock_res.get("features", 0),
                )
            elif fallback_clock:
                # BASIC could not go / did not answer: use LOGIN_OK clock.
                clock_section = _mc_ping_clock_info(
                    fallback_clock, source=fallback_clock_src
                )
            elif clock_res.get("rate_limited") or clock_res.get("state") == "limited":
                clock_section = {
                    "state": "limited", "clock": None, "delta_s": None,
                    "wrong": False, "clock_wrong": False,
                    "retry_after_s": clock_res.get("retry_after_s"),
                    "error": clock_res.get("error"),
                    "note": clock_res.get("error") or "Anonymous request limit reached (4 per 180 s).",
                }
            else:
                clock_section = {
                    "state": "no_answer", "clock": None, "delta_s": None,
                    "wrong": False, "clock_wrong": False, "source": "basic",
                    "error": clock_res.get("error"), "note": "no answer",
                    "wait_s": clock_res.get("wait_s"),
                }

        try:
            regions_res = await _mc_anon_regions_query(
                config_id, mc, full_key, contact, timeout=_MC_PING_ANON_TIMEOUT_S,
                login_rtt_ms=login_rtt_ms, ping_deadline=ping_deadline,
            )
        except Exception as e:
            regions_res = {
                "ok": False, "state": "no_answer", "sent": False,
                "names": [], "error": str(e),
            }
        if regions_res.get("sent"):
            tx["anon_regions"] = 1
        if regions_res.get("state") != "ok":
            _mc_ping_watch_late(late_replies, regions_res, "anonymous regions")
        if regions_res.get("state") == "skipped":
            regions_section = {
                "state": "skipped", "names": [], "error": None,
                "note": _MC_PING_TIME_UP,
            }
        elif regions_res.get("state") == "ok":
            any_answered = True
            regions_section = {
                "state": "ok", "names": regions_res.get("names") or [],
                "note": None, "error": None,
            }
        elif regions_res.get("state") == "limited":
            regions_section = {
                "state": "limited", "names": [],
                "retry_after_s": regions_res.get("retry_after_s"),
                "error": regions_res.get("error"),
                "note": regions_res.get("error") or "Anonymous request limit reached (4 per 180 s).",
            }
        else:
            regions_section = {
                "state": "no_answer", "names": [],
                "error": regions_res.get("error"), "note": "no answer",
                "wait_s": regions_res.get("wait_s"),
            }

    anon["owner"] = owner_section
    anon["clock"] = clock_section
    anon["regions"] = regions_section
    anon_sections = (owner_section, clock_section, regions_section)
    limited_sections = [s for s in anon_sections if s.get("state") == "limited"]
    ok_sections = [s for s in anon_sections if s.get("state") == "ok"]
    skipped_sections = [s for s in anon_sections if s.get("state") == "skipped"]
    anon["rate_limited"] = bool(limited_sections)
    retries = [s.get("retry_after_s") for s in limited_sections if s.get("retry_after_s")]
    anon["retry_after_s"] = max(retries) if retries else None
    if limited_sections and not ok_sections:
        anon["state"] = "limited"
    elif ok_sections and len(ok_sections) < len(anon_sections):
        anon["state"] = "partial"
    elif ok_sections:
        anon["state"] = "ok"
    elif len(skipped_sections) == len(anon_sections):
        anon["state"] = "skipped"
    else:
        anon["state"] = "no_answer"
    result["anonymous"] = anon
    result["rate_limited"] = anon["rate_limited"]
    result["retry_after_s"] = anon["retry_after_s"]

    # ---- 4) TRACE (d; when a route is known — often learned by step 1) -----
    if _mc_ping_time_up(ping_deadline):
        trace_step, trace_not_sent = ({
            "state": "skipped", "sent": False, "skipped": True,
            "reason": _MC_PING_TIME_UP, "note": _MC_PING_TIME_UP,
            "error": None, "path": [], "relays": [], "entries": 0,
            "it_hears_us_snr": None, "we_hear_it_snr": None,
            "target_index": None, "relayed": False, "direct_neighbour": None,
            "hops": [], "hop_text": "", "via_text": "",
            "first_hop_snr": None, "final_snr": None,
        }, None)
    else:
        try:
            async def _trace_budget(c):
                try:
                    return await _mc_ping_trace_query(
                        config_id, mc, full_key, c, contacts, node_info,
                        ping_deadline=ping_deadline,
                    )
                except TypeError as te:
                    # Monkeypatched older fake without the budget kwarg.
                    if "ping_deadline" not in str(te):
                        raise
                    return await _mc_ping_trace_query(
                        config_id, mc, full_key, c, contacts, node_info
                    )

            trace_step, trace_not_sent = await _step_with_contact(
                "trace",
                _trace_budget,
            )
        except Exception as e:
            log.warning(f"[MC:{config_id}] ping trace to {full_key[:12]} failed: {_redact(str(e))}")
            trace_step, trace_not_sent = ({
                "state": "no_answer", "sent": False, "error": _redact(str(e)),
                "note": f"no answer ({_redact(str(e))})", "path": [], "relays": [],
                "it_hears_us_snr": None, "we_hear_it_snr": None,
                "target_index": None,
            }, None)
    if trace_not_sent:
        trace_res = {
            "state": "not_sent", "sent": False, "error": trace_not_sent,
            "note": trace_not_sent, "path": [], "relays": [],
            "it_hears_us_snr": None, "we_hear_it_snr": None,
            "target_index": None, "relayed": False, "direct_neighbour": None,
            "hops": [], "hop_text": "", "via_text": "",
        }
    else:
        trace_res = trace_step if isinstance(trace_step, dict) else {
            "state": "no_answer", "sent": False, "error": None,
            "note": "no answer", "path": [], "relays": [],
            "it_hears_us_snr": None, "we_hear_it_snr": None,
            "target_index": None, "relayed": False, "direct_neighbour": None,
            "hops": [], "hop_text": "", "via_text": "",
        }
    result["trace"] = trace_res
    if trace_res.get("state") != "ok":
        result["trace_wait_s"] = trace_res.get("wait_s") or trace_res.get("timeout_s")
    if trace_res.get("sent"):
        tx["trace"] = 1
    if trace_res.get("state") == "ok":
        any_answered = True

    result["tx_breakdown"] = tx
    result["air_packets"] = sum(tx.values())
    if result["air_packets"] == 0:
        reason = (not_sent_reason or result.get("status_message")
                  or result.get("note") or "nothing was transmitted")
        return _mc_ping_not_sent_result(
            config_id, full_key, result, tx, reason, login=login,
            not_on_radio=bool(result.get("not_on_radio")),
        )

    # S555-R2: a login with no answer is indistinguishable from a login the
    # repeater did not hear (MyMesh.cpp: invalid password -> handleLoginReq
    # returns 0 -> onAnonDataRecv returns with no reply). Decide the honest
    # state only now, after every other step had its chance to prove the
    # repeater hears us.
    if not login_ok:
        if login_source == "typed":
            # S556-U: a typed password that got no answer was used for this
            # Ping only and is NOT saved; keep the saved_login_no_answer state
            # (one of the three no-answer states) with its own honest wording.
            state = "saved_login_no_answer"
            msg = _MC_PING_TYPED_LOGIN_NO_ANSWER
        elif login_source == "saved":
            state = "saved_login_no_answer"
            msg = _MC_PING_SAVED_LOGIN_NO_ANSWER
        elif any_answered:
            state = "login_no_answer_reachable"
            msg = _MC_PING_LOGIN_NO_ANSWER_REACHABLE
        else:
            state = "login_no_answer_unreachable"
            msg = _MC_PING_LOGIN_NO_ANSWER_UNREACHABLE
        result["status_state"] = state
        result["status_error"] = msg
        result["status_message"] = msg
        result["note"] = msg
        result["telemetry_error"] = msg
        result["neighbours_error"] = msg

    reply = result["reply"] or {}
    result.update({
        "observed_path": reply.get("reply_path", ""),
        "observed_path_len": reply.get("reply_path_len"),
        "observed_path_hash_size": reply.get("reply_path_hash_size"),
        "observed_rssi": reply.get("reply_rssi"),
        "observed_snr": reply.get("reply_snr"),
        "observed_payload_type": reply.get("reply_payload_type"),
        "observed_route_type": reply.get("reply_route_type"),
        "observed_recv_time": reply.get("reply_recv_time"),
    })
    result["route_back"] = _mc_ping_route_back_info(result, contact, contacts)

    # Library logout: do not leave the radio in a guest session (CMD_LOGOUT is
    # a local companion command — stopConnection() — so it costs no RF packet).
    if guest_logged_in:
        try:
            if hasattr(mc, "commands") and hasattr(mc.commands, "send_logout"):
                await mc.commands.send_logout(full_key)
                result["logout"] = {"ok": True, "source": "guest", "rf_packets": 0}
            else:
                result["logout"] = {"ok": False, "source": "guest",
                                    "note": "library has no send_logout"}
        except Exception as e:
            log.info(f"[MC:{config_id}] ping guest logout failed: {_redact(str(e))}")
            result["logout"] = {"ok": False, "source": "guest",
                                "error": _redact(str(e))}

    result = _mc_redact_secret_obj(result, password)
    result["reachable"] = bool(any_answered)
    if not any_answered:
        result["note"] = result.get("status_message") or "No answer from the repeater."
    result["summary"] = _mc_ping_summary_text(result)
    log.info(
        f"[MC:{config_id}] ping {full_key[:12]} done: reachable={result['reachable']} "
        f"login={login_ok} trace={ (result.get('trace') or {}).get('state') } "
        f"anon={ (result.get('anonymous') or {}).get('state') } "
        f"status={result.get('status_state')} tx_packets={result['air_packets']} "
        f"summary={_redact(result['summary'])!r}"
    )
    return result


def ping_mc_node(config_id, pubkey_prefix, password=None, timeout=95,
                 password_source=None):
    """S555-Q2 sync entry for the repeater/room/companion Ping.

    S556-U: password_source is the optional browser hint ("typed"/"saved"),
    never the password; the request route keeps the password in the POST body.
    """
    return run_mc(
        _ping_mc_node_async(config_id, pubkey_prefix, password=password,
                            password_source=password_source),
        timeout=timeout,
    )


async def _get_stats_async(config_id):
    mc, _ = _get_mc(config_id)
    # 8s each = 24s max combined — fits within the 30s run_mc timeout
    core_r   = await asyncio.wait_for(mc.commands.get_stats_core(),    timeout=8)
    radio_r  = await asyncio.wait_for(mc.commands.get_stats_radio(),   timeout=8)
    pkts_r   = await asyncio.wait_for(mc.commands.get_stats_packets(), timeout=8)
    core  = core_r.payload  if core_r.type  == EventType.STATS_CORE    else {}
    radio = radio_r.payload if radio_r.type == EventType.STATS_RADIO   else {}
    pkts  = pkts_r.payload  if pkts_r.type  == EventType.STATS_PACKETS else {}
    return {"core": core, "radio": radio, "packets": pkts}


# Public sync API
def get_device_info(config_id, timeout=25):
    return run_mc(_get_device_info_async(config_id), timeout=timeout)


def set_radio_params(config_id, freq, bw, sf, cr, timeout=10):
    return run_mc(_set_radio_async(config_id, freq, bw, sf, cr), timeout=timeout)


def set_tx_power(config_id, val, timeout=10):
    return run_mc(_set_tx_power_async(config_id, val), timeout=timeout)


def set_device_name(config_id, name, timeout=10):
    return run_mc(_set_name_async(config_id, name), timeout=timeout)


def set_device_coords(config_id, lat, lon, timeout=10):
    return run_mc(_set_coords_async(config_id, lat, lon), timeout=timeout)


def set_advert_loc_policy(config_id, policy, timeout=10):
    return run_mc(_set_advert_loc_policy_async(config_id, int(policy)), timeout=timeout)


def reboot_device(config_id, timeout=10):
    return run_mc(_reboot_async(config_id), timeout=timeout)


def req_node_status(config_id, pubkey_prefix, timeout=30, prime_trace=False):
    _ensure_mc_tx_allowed("MC status request")
    return run_mc(_req_status_async(config_id, pubkey_prefix, prime_trace=prime_trace), timeout=timeout)


def remote_repeater_read(config_id, pubkey_prefix, password=None, login=False, login_only=False, timeout=75):
    _ensure_mc_tx_allowed("MC remote repeater read")
    # S556-V (finding 8): RPTR Manage's own run_mc budget caps the login wait
    # (suggested_timeout / 800) so a long suggested timeout cannot outlive it.
    try:
        read_deadline = time.monotonic() + max(0.5, float(timeout) - 2.0)
    except (TypeError, ValueError):
        read_deadline = time.monotonic() + 73.0
    return run_mc(
        _remote_read_async(
            config_id,
            pubkey_prefix,
            password=password,
            do_login=login,
            login_only=login_only,
            deadline_mono=read_deadline,
        ),
        timeout=timeout,
    )


async def _remote_regions_async(config_id, pubkey_prefix, timeout=15):
    """Read one remote repeater's region list (0-hop ANON_REQ REGIONS)."""
    mc, _ = _get_mc(config_id)
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    full_key, _contact = _resolve_mc_contact(contacts, pubkey_prefix)
    regions = await _mc_query_responder_regions(config_id, mc, full_key, timeout=timeout)
    # diag travels with the answer so the panel can say WHY a list is empty
    # (silent repeater vs unparseable reply vs genuinely none).
    return {"full_key": full_key, "regions": regions,
            "diag": dict(_mc_regions_read_diag.get(config_id) or {})}


def remote_repeater_regions(config_id, pubkey_prefix, timeout=20):
    """Read a managed repeater's regions. No admin login: this is an anonymous
    0-hop request (the same one Scan/discovery uses), so it works while logged
    out — which is what makes it usable as the Manage panel's Regions read."""
    _ensure_mc_tx_allowed("MC remote regions read")
    return run_mc(_remote_regions_async(config_id, pubkey_prefix), timeout=timeout)


def remote_repeater_command(config_id, pubkey_prefix, command, timeout=25):
    _ensure_mc_tx_allowed("MC remote repeater command")
    return run_mc(_remote_command_async(config_id, pubkey_prefix, command), timeout=timeout)


def get_stats(config_id, timeout=30):
    return run_mc(_get_stats_async(config_id), timeout=timeout)


def get_local_neighbors(config_id, mode="neighbors"):
    """Return contacts from the local radio's contact list, filtered by mode.

    Modes:
      neighbors  — out_path_len == 0 only (direct RF neighbors), no age filter
      nearby     — out_path_len 0 or 1 (direct + one hop), no age filter
      recent     — all contacts heard in the last 24h, sorted by recency
      all        — entire contact list, sorted by recency

    The firmware does not respond to self-addressed binary NEIGHBOURS requests
    so we can't query its live RF neighbor table. This uses the contact list
    which accumulates over time and reflects the last known path to each node.
    """
    with mc_connections_lock:
        state = mc_connections.get(config_id, {})
    contacts = state.get("live_contacts") or state.get("contacts") or {}
    now = int(time.time())

    result = []
    for pubkey, c in contacts.items():
        path_len = c.get("out_path_len", -1)
        last_advert = c.get("last_advert", 0) or 0
        seen_ts = _mc_contact_seen_ts(c, now)

        if mode == "neighbors":
            if path_len != 0:
                continue
        elif mode == "nearby":
            if path_len not in (0, 1):
                continue
        elif mode == "recent":
            cutoff = now - 86400
            if not seen_ts or seen_ts < cutoff:
                continue
        # mode == "all": no filter

        result.append({
            "pubkey":       pubkey[:12],
            "full_key":     pubkey,
            "name":         c.get("adv_name") or pubkey[:8],
            "out_path_len": path_len,
            "out_path":     c.get("out_path", ""),
            "last_advert":  last_advert,
            "last_seen_ts":  seen_ts,
            "secs_ago":     (now - seen_ts) if seen_ts else None,
            "contact_type": c.get("type", 0),
        })

    # neighbors/nearby: sort direct first then by recency; recent/all: recency only
    if mode in ("neighbors", "nearby"):
        result.sort(key=lambda x: (x["out_path_len"] if x["out_path_len"] >= 0 else 999, -(x["last_seen_ts"] or 0)))
    else:
        result.sort(key=lambda x: -(x["last_seen_ts"] or 0))

    total = len(contacts)
    return {"contacts": result, "total": total, "mode": mode}


def reboot_device_dtr(config_id):
    """Hardware reset via RTS toggle (ESP32 EN pin). Disconnects MC first, reconnect loop picks it back up."""
    with mc_connections_lock:
        state   = mc_connections.get(config_id, {})
        port    = state.get("port") or state.get("config", {}).get("port")
        mc_obj  = state.get("mc")
        node_type = (state.get("config", {}).get("type") or "serial").lower()
    if node_type in ("bt", "bluetooth"):
        node_type = "ble"
    if node_type != "serial":
        raise RuntimeError("DTR reset is only available for USB serial MC radios")
    if not port:
        raise RuntimeError("No port configured for this MC node")
    import serial as _serial
    # Disconnect MC gracefully to free the serial port
    if mc_obj:
        _mc_disconnect_safely(mc_obj, timeout=5, label=config_id)
    # Mark disconnected explicitly — on_disconnected may not fire on graceful disconnect,
    # so the reconnect loop would never re-trigger without this.
    with mc_connections_lock:
        if config_id in mc_connections:
            mc_connections[config_id]["status"] = "disconnected"
            mc_connections[config_id]["status_ts"] = time.time()
            mc_connections[config_id]["mc"]     = None
    time.sleep(0.3)
    # Toggle RTS — pulls ESP32 EN low → reset
    try:
        s = _serial.Serial(port, timeout=1)
        s.setRTS(True)
        time.sleep(0.2)
        s.setRTS(False)
        s.close()
    except Exception as e:
        raise RuntimeError(f"RTS reset failed on {port}: {e}")


def disconnect_all_mc():
    """Gracefully disconnect all connected MC nodes. Call before process exit."""
    with mc_connections_lock:
        items = [(cid, v.get("mc")) for cid, v in mc_connections.items() if v.get("mc")]
    for config_id, mc_obj in items:
        _mc_disconnect_safely(mc_obj, timeout=5, label=config_id)
        log.info(f"[MC:{config_id}] disconnected on shutdown")


def get_channels(config_id, count=8, timeout=30):
    return run_mc(_get_channels_async(config_id, count), timeout=timeout)


def set_channel(config_id, idx, name, key_hex=None, timeout=10):
    return run_mc(_set_channel_async(config_id, idx, name, key_hex), timeout=timeout)
