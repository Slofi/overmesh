import json
import ipaddress
import os
import re
import subprocess
import sys
import threading
import time
import uuid

from flask import Blueprint, jsonify, request

from config import BASE_DIR, CONFIG, CONFIG_LOCK, DATA_DIR, save_config
from db import get_auth_setting, set_auth_setting
from helpers import _as_bool, push_to_sse
from mesh import connect_node, get_mt_neighbor_info_config, get_mt_radio_info
from state import chat_lock, chat_messages, connections, connections_lock, mc_connections, mc_connections_lock
import logging
log = logging.getLogger(__name__)

bp = Blueprint('settings', __name__)

_UPDATE_LOCK = threading.Lock()
_UPDATE_STATE = {
    "running": False,
    "ok": None,
    "message": "",
    "log": [],
    "updated_at": None,
}
_UPDATE_STATUS_IGNORED_PATHS = {"secret.key"}
# Machine-local runtime folders. The heard-log lives inside the checkout when
# DATA_DIR = BASE_DIR; it is gitignored, and this keeps the update panel clean
# even if git is ever asked for untracked files again.
_UPDATE_STATUS_IGNORED_PREFIXES = ("lora-logs/",)

# ── "Is there a newer OverMesh upstream?" ───────────────────────────────────────
# Checked shortly after boot and then periodically, so an always-on instance
# (Gandalf) actually notices a release instead of only when someone opens
# Settings. The result is cached here and served from /api/settings/update/available
# so the browser can show a notice without triggering a fetch itself.
_UPDATE_CHECK_INITIAL_DELAY = 25      # let radios/serial settle after a restart
_UPDATE_CHECK_INTERVAL = 6 * 3600     # re-check; a long-running app would otherwise never notice
_UPDATE_CHECK_STALE_AFTER = 10 * 60   # asking the endpoint this long after the last check refreshes it
_update_check_thread = None           # only one on-demand refresh at a time
_update_check_lock = threading.Lock()  # one check at a time: one git fetch, atomic state+transition
_UPDATE_CHECK_STATE = {
    "checked_at": None,
    "available": False,
    "remote_commit": None,
    "local_commit": None,
    "behind": 0,
    "version": None,
    "remote_version": None,
    "local_version": None,
    "error": None,
}


def _app_settings_payload():
    app_cfg = dict(CONFIG.get("app") or {})
    bridge_cfg = CONFIG.get("bridge") or {}
    webhook_cfg = bridge_cfg.get("webhooks") or {}
    ingest_cfg = bridge_cfg.get("ingest") or {}
    urls = webhook_cfg.get("urls") or []
    if isinstance(urls, str):
        urls_text = urls
    else:
        urls_text = "\n".join(str(u) for u in urls if u)
    app_cfg.setdefault("font_size", "medium")
    app_cfg.setdefault("accent_color", "#4ade80")
    app_cfg.setdefault("om_manual_lat", None)
    app_cfg.setdefault("om_manual_lon", None)
    app_cfg.setdefault("sound_notify_messages", True)
    app_cfg.setdefault("sound_notify_radio_connected", True)
    app_cfg.setdefault("sound_notify_nodes", True)
    app_cfg.setdefault("inapp_notify_messages", True)
    app_cfg.setdefault("inapp_notify_nodes", True)
    app_cfg.setdefault("inapp_notify_returned", False)
    app_cfg.setdefault("alert_log_messages", True)
    app_cfg.setdefault("alert_log_geofence", True)
    app_cfg.setdefault("alert_log_node_new", True)
    app_cfg.setdefault("alert_log_node_return", False)
    app_cfg.setdefault("alert_log_radio", True)
    app_cfg.setdefault("distance_unit", "km")
    app_cfg.setdefault("time_format", "24h")
    app_cfg.setdefault("date_format", "eu")
    app_cfg.setdefault("shared_tile_server_enabled", False)
    app_cfg.setdefault("shared_tile_server_url", "")
    app_cfg.setdefault("bridge_webhooks_enabled", bool(webhook_cfg.get("enabled")))
    app_cfg.setdefault("bridge_webhook_urls", urls_text)
    app_cfg.setdefault("bridge_webhook_secret", webhook_cfg.get("secret") or "")
    app_cfg.setdefault("bridge_ingest_enabled", bool(ingest_cfg.get("enabled")))
    app_cfg.setdefault("bridge_ingest_token", ingest_cfg.get("token") or "")
    # LoRa heard-log (Settings -> System -> LoRa log)
    app_cfg.setdefault("lora_log", True)
    app_cfg.setdefault("lora_log_days", 90)
    return app_cfg


def _node_enabled(node):
    return node.get("enabled", True) is not False


def _active_nodes(nodes):
    return [n for n in nodes if _node_enabled(n)]


def _parse_mc_path_hash_mode(value):
    try:
        mode = int(value)
    except (TypeError, ValueError):
        raise ValueError("path_hash_mode must be an integer")
    if mode < 0 or mode > 2:
        raise ValueError("path_hash_mode must be between 0 and 2")
    return mode


def _mc_scope_supported(node_id):
    """Whether the radio/firmware accepted the flood-scope command (mesh_mc
    tracks radios that rejected cmd 54; unknown radios default to supported)."""
    try:
        from mesh_mc import get_mc_scope_state

        return get_mc_scope_state(str(node_id))[0]
    except Exception:
        return True


def _settings_local_request():
    addr = request.remote_addr or ""
    if addr == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    if ip.version == 4:
        trusted_v4 = (
            ipaddress.ip_network("10.0.0.0/8"),
            ipaddress.ip_network("172.16.0.0/12"),
            ipaddress.ip_network("192.168.0.0/16"),
            ipaddress.ip_network("100.64.0.0/10"),  # Tailscale/CGNAT admin networks
        )
        return any(ip in net for net in trusted_v4)
    if ip.version == 6:
        return ip.is_private or ip.is_link_local
    return False


def _git_cmd(args, timeout=30, check=False):
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # Was an uncaught exception: a stalled `git fetch` aborted the whole update
        # with a raw TimeoutExpired string (CD, 2026-09-10). Report it like any
        # other git failure so callers can retry / show it.
        msg = f"git {' '.join(args)} timed out after {timeout}s"
        if check:
            raise RuntimeError(msg)
        return 124, "", msg
    out = (result.stdout or "").strip()
    err = (result.stderr or "").strip()
    if check and result.returncode != 0:
        msg = err or out or f"git {' '.join(args)} failed"
        raise RuntimeError(msg)
    return result.returncode, out, err


def _git_status_path(line):
    if not line or len(line) < 4:
        return ""
    path = line[3:].strip()
    if " -> " in path:
        path = path.rsplit(" -> ", 1)[-1]
    if len(path) >= 2 and path[0] == path[-1] == '"':
        path = path[1:-1]
    return path


def _clear_skip_worktree_flags():
    """Clear skip-worktree index flags so `git reset --hard` can't be blocked.

    `git ls-files -v` prints a per-file flag letter: uppercase = index matches
    working tree, LOWERCASE 's' = skip-worktree is set. A stale skip-worktree
    entry makes reset fail with "Entry '<file>' not uptodate. Cannot merge."
    (hit on CD 2026-09-07 on templates/index.html). Cleared flags are logged so
    the update log explains the recovery. Returns the list of cleared paths."""
    rc, listing, _ = _git_cmd(["ls-files", "-v"], timeout=15)
    if rc != 0 or not listing:
        return []
    flagged = []
    for line in listing.splitlines():
        # Format: "<flag> <path>"; the flag is a single letter (or two for
        # submodules) followed by a space.
        if len(line) < 3 or line[0] != "s":
            continue
        path = line[2:].strip()
        if path:
            flagged.append(path)
    if not flagged:
        return []
    _git_cmd(["update-index", "--no-skip-worktree", "--"] + flagged, timeout=15)
    _update_append(
        "Cleared stale skip-worktree flag(s): " + ", ".join(flagged)
    )
    return flagged


def _filter_update_status_lines(status):
    lines = status.splitlines() if status else []
    kept = []
    for line in lines:
        path = _git_status_path(line)
        if path in _UPDATE_STATUS_IGNORED_PATHS:
            continue
        if any(path == prefix.rstrip("/") or path.startswith(prefix)
               for prefix in _UPDATE_STATUS_IGNORED_PREFIXES):
            continue
        kept.append(line)
    return kept


def _app_version():
    try:
        with open(os.path.join(BASE_DIR, "VERSION"), encoding="utf-8") as f:
            return f.read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


def _version_at(ref):
    """Read VERSION as it exists on a git ref (e.g. origin/main). None on failure.

    The banner wants the human version of the upstream release, not just the
    commit hash; the file lives in the repo so a post-fetch `git show` answers it
    without any extra network call (EST-83 Q3).
    """
    rc, out, _ = _git_cmd(["show", f"{ref}:VERSION"], timeout=10)
    return out.strip() if rc == 0 and out.strip() else None


def _update_append(line):
    with _UPDATE_LOCK:
        _UPDATE_STATE["log"].append(line)
        _UPDATE_STATE["log"] = _UPDATE_STATE["log"][-80:]
        _UPDATE_STATE["updated_at"] = int(time.time())


def _git_info(fetch=False):
    # A linked worktree has a .git FILE (gitdir: ...), not a directory. The gate
    # runs in one, and refusing it made every update-status test report
    # "not a Git checkout".
    if not os.path.exists(os.path.join(BASE_DIR, ".git")):
        return {"managed": False, "error": "This install is not a Git checkout."}

    info = {"managed": True}
    _, branch, _ = _git_cmd(["rev-parse", "--abbrev-ref", "HEAD"], timeout=10)
    _, commit, _ = _git_cmd(["rev-parse", "--short", "HEAD"], timeout=10)
    _, full_commit, _ = _git_cmd(["rev-parse", "HEAD"], timeout=10)
    _, remote, _ = _git_cmd(["config", "--get", "remote.origin.url"], timeout=10)
    info.update({
        "version": _app_version(),
        "local_version": _app_version(),
        "branch": branch or "unknown",
        "commit": commit or "unknown",
        "full_commit": full_commit or "",
        "remote": remote or "",
    })

    # Tracked modifications only. Untracked files are the user's own (config
    # backups, scratch scripts) and do not block an update — `git reset --hard`
    # leaves them alone. Counting them made the panel cry "local changes present"
    # over e.g. config.json.bak-prehost (2026-09-10).
    rc, status, _ = _git_cmd(["status", "--porcelain", "--untracked-files=no"], timeout=10)
    status_lines = _filter_update_status_lines(status) if rc == 0 else []
    info["dirty"] = bool(status_lines) if rc == 0 else True
    info["dirty_summary"] = status_lines[:12]

    if fetch:
        # A cold or briefly stalled link made a single 45s attempt fail and took the
        # whole update with it. Give it a longer timeout and one retry.
        fetch_attempts = 2
        last_err = ""
        for attempt in range(1, fetch_attempts + 1):
            frc, fout, ferr = _git_cmd(["fetch", "--prune", "origin"], timeout=90)
            if frc == 0:
                info["fetch_ok"] = True
                break
            last_err = ferr or fout or "Fetch failed."
            log.warning(f"git fetch attempt {attempt}/{fetch_attempts} failed: {last_err}")
            if attempt < fetch_attempts:
                time.sleep(3)
        else:
            info["fetch_ok"] = False
            info["fetch_error"] = last_err

    upstream = "origin/main"
    rc, remote_commit, _ = _git_cmd(["rev-parse", "--short", upstream], timeout=10)
    # The upstream release's VERSION, read from the fetched ref (EST-83 Q3).
    # None when there is no ref / no VERSION file — the banner falls back to the
    # commit then.
    info["remote_version"] = _version_at(upstream) if rc == 0 and remote_commit else None
    if rc == 0 and remote_commit:
        info["remote_commit"] = remote_commit
        rc, counts, _ = _git_cmd(["rev-list", "--left-right", "--count", f"HEAD...{upstream}"], timeout=10)
        if rc == 0 and counts:
            parts = counts.split()
            if len(parts) == 2:
                info["ahead"] = int(parts[0])
                info["behind"] = int(parts[1])
                info["update_available"] = info["behind"] > 0
    else:
        info["remote_commit"] = None
        info["update_available"] = False
    return info


def check_for_update():
    """One upstream check (git fetch). Returns the cached state dict.

    Never fetches while an update job is running (that job does its own fetch and
    reset), and never raises — a network/GitHub problem is recorded, not fatal.
    """
    if _UPDATE_STATE.get("running"):
        return _UPDATE_CHECK_STATE
    # Serialised: the periodic loop and an on-demand refresh could otherwise run two
    # git fetches at once (contending on refs) and interleave the state, which also
    # made the "did it just become available?" test race and could double-push the
    # SSE notice. The lock is held across the fetch on purpose — a second check
    # waiting is exactly what we want.
    with _update_check_lock:
        try:
            info = _git_info(fetch=True)
        except Exception as e:
            log.warning(f"update check failed: {e}")
            _UPDATE_CHECK_STATE.update({"error": str(e), "checked_at": int(time.time())})
            return _UPDATE_CHECK_STATE

        was_available = bool(_UPDATE_CHECK_STATE.get("available"))
        _UPDATE_CHECK_STATE.update({
            "checked_at": int(time.time()),
            "available": bool(info.get("update_available")),
            "remote_commit": info.get("remote_commit"),
            "local_commit": info.get("commit"),
            "behind": int(info.get("behind") or 0),
            "version": info.get("version"),
            "remote_version": info.get("remote_version"),
            "local_version": info.get("local_version"),
            "error": None if info.get("fetch_ok", True) else info.get("fetch_error"),
        })
        state = dict(_UPDATE_CHECK_STATE)
        should_push = bool(state["available"]) and not was_available
    # One line per check: the loop is otherwise invisible in the log, and 'did it
    # even check?' is the first question when someone reports a missed release.
    if state["error"]:
        log.info(f"update check: fetch failed ({state['error']})")
    elif state["available"]:
        log.info(f"update check: {state['behind']} commit(s) behind — {state['remote_commit']} available")
    else:
        log.info(f"update check: up to date ({state['local_commit']})")
    if state["available"]:
        log.info(f"update available: {state['remote_commit']} ({state['behind']} commit(s) behind)")
    # Only announce the transition (not every periodic re-check).
    if should_push:
        try:
            push_to_sse(json.dumps({
                "type": "update_available",
                "remote_commit": state["remote_commit"],
                "remote_version": state.get("remote_version"),
                "local_version": state.get("local_version"),
                "behind": state["behind"],
            }))
        except Exception as e:
            log.warning(f"update check: SSE push failed: {e}")
    return state


def update_check_loop():
    """Background: check once shortly after start, then every _UPDATE_CHECK_INTERVAL."""
    time.sleep(_UPDATE_CHECK_INITIAL_DELAY)
    while True:
        try:
            check_for_update()
        except Exception as e:      # belt and braces — the loop must never die
            log.warning(f"update check loop error: {e}")
        time.sleep(_UPDATE_CHECK_INTERVAL)


def _refresh_update_check_if_stale():
    """Kick a background check when the cached answer is old.

    The page load must stay instant (no git fetch in the request path), but the
    answer must also not be up to _UPDATE_CHECK_INTERVAL stale — otherwise a
    release published minutes ago would go unnoticed until the next 6h sweep. The
    refresh happens in a thread and announces itself over SSE if it finds
    something, so an open page shows the notice without polling.
    """
    global _update_check_thread
    # check-and-start under the lock: two concurrent page loads would otherwise both
    # see "no thread running" and start two refreshes.
    with _update_check_lock:
        if _update_check_thread is not None and _update_check_thread.is_alive():
            return
        checked_at = _UPDATE_CHECK_STATE.get("checked_at") or 0
        if (time.time() - checked_at) < _UPDATE_CHECK_STALE_AFTER:
            return
        _update_check_thread = threading.Thread(target=check_for_update, daemon=True)
        _update_check_thread.start()


@bp.route("/api/settings/update/available")
def api_settings_update_available():
    """Cached result of the last update check (instant — never fetches inline).

    Same policy as the sibling updater endpoints: loopback/LAN/tailnet only. A
    remote (public-internet) caller gets 403 — they could not run the updater
    anyway, and this endpoint can trigger a fetch.
    """
    if not _settings_local_request():
        return jsonify({"error": "Updater is only available from the local machine."}), 403
    _refresh_update_check_if_stale()
    with _update_check_lock:
        return jsonify(dict(_UPDATE_CHECK_STATE))


def _run_update_job():
    with _UPDATE_LOCK:
        _UPDATE_STATE.update({
            "running": True,
            "ok": None,
            "message": "Updating...",
            "log": [],
            "updated_at": int(time.time()),
        })
    try:
        _update_append("Checking repository state...")
        info = _git_info(fetch=True)
        if not info.get("managed"):
            raise RuntimeError(info.get("error") or "Not a Git checkout.")
        if info.get("ahead", 0) > 0:
            raise RuntimeError("Local commits are ahead of origin. Push or reconcile before updating.")
        if not info.get("update_available"):
            with _UPDATE_LOCK:
                _UPDATE_STATE.update({"running": False, "ok": True, "message": "Already up to date."})
            _update_append("Already up to date.")
            return

        rc, changed, _ = _git_cmd(["diff", "--name-only", "HEAD", "origin/main"], timeout=15)
        changed_files = set(changed.splitlines()) if rc == 0 and changed else set()

        if info.get("dirty"):
            _update_append("Local changes detected: stashing before update...")
            _git_cmd(["stash", "--include-untracked"], timeout=15)

        # A stale skip-worktree/assume-unchanged index flag makes `git reset
        # --hard` refuse with "Entry '<file>' not uptodate. Cannot merge." (seen
        # on CD 2026-09-07: templates/index.html had a skip-worktree flag left
        # over from a local-edit workaround, bricking the in-app updater). Clear
        # such flags before resetting — the reset itself brings the file back to
        # the target revision, so nothing is lost.
        _clear_skip_worktree_flags()

        _update_append("Resetting to origin/main...")
        _git_cmd(["reset", "--hard", "origin/main"], timeout=60, check=True)

        if "requirements.txt" in changed_files:
            _update_append("requirements.txt changed; installing Python dependencies...")
            pip_cmd = [sys.executable or "python3", "-m", "pip", "install", "-r", "requirements.txt"]
            if sys.prefix == getattr(sys, "base_prefix", sys.prefix):
                pip_cmd.append("--user")
            pip = subprocess.run(pip_cmd, cwd=BASE_DIR, capture_output=True, text=True, timeout=180, check=False)
            if pip.returncode != 0 and "externally-managed-environment" in (pip.stderr or ""):
                _update_append("System Python blocks user installs; retrying with --break-system-packages...")
                pip = subprocess.run(
                    pip_cmd + ["--break-system-packages"],
                    cwd=BASE_DIR,
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                )
            if pip.returncode != 0:
                raise RuntimeError((pip.stderr or pip.stdout or "pip install failed").strip())
            _update_append("Dependencies updated.")

        final = _git_info(fetch=False)
        with _UPDATE_LOCK:
            _UPDATE_STATE.update({
                "running": False,
                "ok": True,
                "message": f"Updated to {final.get('commit', 'latest')}. Restart required.",
            })
        # We are now on the latest code: drop the "update available" notice so the
        # browser stops offering an update that has already been applied.
        _UPDATE_CHECK_STATE.update({
            "checked_at": int(time.time()),
            "available": False,
            "behind": 0,
            "remote_commit": final.get("remote_commit"),
            "local_commit": final.get("commit"),
            "remote_version": final.get("remote_version"),
            "local_version": final.get("local_version"),
            "error": None,
        })
        _update_append("Update complete. Restart required.")
    except Exception as e:
        log.warning(f"Update failed: {e}")
        with _UPDATE_LOCK:
            _UPDATE_STATE.update({
                "running": False,
                "ok": False,
                "message": str(e),
                "updated_at": int(time.time()),
            })
        _update_append(f"Error: {e}")


def _uart_placeholder(device):
    """True for a ttyS slot the 8250 driver registered with no hardware behind it (sysfs type 0). On CD only
    ttyS2/3/6 are real UARTs; the GPS picker hides the other five (S471)."""
    name = os.path.basename(str(device or ""))
    if not name.startswith("ttyS"):
        return False
    try:
        with open(f"/sys/class/tty/{name}/type") as f:
            return f.read().strip() == "0"
    except OSError:
        return False


@bp.route("/api/settings/ports")
def api_settings_ports():
    import glob
    import serial.tools.list_ports
    all_ports = serial.tools.list_ports.comports()
    port_by_serial = {}
    for p in all_ports:
        if p.serial_number and p.serial_number not in port_by_serial:
            port_by_serial[p.serial_number] = p.device

    # Resolve each active node to its actual physical device path. When multiple
    # ports share the same usb_serial (e.g. CP2102 clones all reporting "0001"),
    # prefer the node's configured port so each node claims a distinct device.
    def _resolve_node_device(n):
        serial = (n.get("usb_serial") or "").strip()
        configured = (n.get("port") or "").strip()
        if not serial:
            return configured or None
        matches = [p.device for p in all_ports if p.serial_number == serial]
        if not matches:
            # Its board is not plugged in, so it holds no port. The saved /dev/ttyACMx name may belong to another
            # board now (S471: T114 off, the FakeTec took ttyACM0 and was hidden as "in use" by CD-MC). This
            # matches the connect code, which also refuses a radio whose serial is not present.
            return None
        return configured if configured in matches else matches[0]

    used_devices = set()
    for n in _active_nodes(CONFIG.get("nodes", [])):
        if (n.get("type") or "serial") == "serial":
            d = _resolve_node_device(n)
            if d:
                used_devices.add(d)
    for n in _active_nodes(CONFIG.get("mc_nodes", [])):
        if (n.get("type") or "serial") == "serial":
            d = _resolve_node_device(n)
            if d:
                used_devices.add(d)

    ports = []
    for p in all_ports:
        ports.append({
            "device":      p.device,
            "description": p.description or p.device,
            "usb_serial":  p.serial_number or "",
            "vid":         p.vid,
            "pid":         p.pid,
            "in_use":      p.device in used_devices,
            "placeholder": _uart_placeholder(p.device),
        })
    for dev in sorted(glob.glob("/dev/ttyAS*")):
        ports.append({
            "device":      dev,
            "description": "GPIO UART GPS (A7A header)",
            "usb_serial":  "",
            "vid":         None,
            "pid":         None,
            "in_use":      dev in used_devices,
        })
    ports.sort(key=lambda x: x["device"])
    return jsonify({"ports": ports})


@bp.route("/api/settings/update/status")
def api_settings_update_status():
    if not _settings_local_request():
        return jsonify({"error": "Updater is only available from the local machine."}), 403
    fetch = request.args.get("fetch") in ("1", "true", "yes")
    try:
        info = _git_info(fetch=fetch)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    with _UPDATE_LOCK:
        state = dict(_UPDATE_STATE)
    return jsonify({"info": info, "state": state})


@bp.route("/api/settings/update/run", methods=["POST"])
def api_settings_update_run():
    if not _settings_local_request():
        return jsonify({"error": "Updater is only available from the local machine."}), 403
    with _UPDATE_LOCK:
        if _UPDATE_STATE.get("running"):
            return jsonify({"error": "Update already running.", "state": dict(_UPDATE_STATE)}), 409
        _UPDATE_STATE.update({
            "running": True,
            "ok": None,
            "message": "Starting update...",
            "log": ["Starting update..."],
            "updated_at": int(time.time()),
        })
    threading.Thread(target=_run_update_job, daemon=True).start()
    return jsonify({"ok": True, "state": dict(_UPDATE_STATE)})


@bp.route("/api/settings/nodes")
def api_settings_nodes():
    with connections_lock:
        statuses = {k: v.get("status", "disconnected") for k, v in connections.items()}
        radio_infos = {}
        neighbor_infos = {}
        for k, v in connections.items():
            info = dict(v.get("radio_info") or {})
            # Refresh from the live iface while connected: DeviceMetadata can
            # arrive just after the config wait unblocks, or fill in later.
            if v.get("iface") is not None and (
                not info
                or info.get("firmware_version") in (None, "", "unknown")
                or info.get("hardware_model") in (None, "", "unknown")
                or info.get("role") in (None, "", "unknown")
            ):
                fresh = get_mt_radio_info(v.get("iface"))
                if fresh:
                    info = fresh
                    v["radio_info"] = info
            radio_infos[k] = info
            # Own radio's Neighbor Info module config (read-only): live read
            # while connected, else the snapshot cached at connect.
            ni = get_mt_neighbor_info_config(v.get("iface")) if v.get("iface") is not None else {}
            if not ni.get("readable"):
                cached = v.get("neighbor_info") or {}
                ni = cached if cached.get("readable") else ni
            if ni.get("readable"):
                v["neighbor_info"] = ni
            neighbor_infos[k] = ni
    nodes = []
    for n in CONFIG["nodes"]:
        info = radio_infos.get(n["id"]) or {}
        ni = neighbor_infos.get(n["id"]) or {}
        nodes.append({
            "id":               n["id"],
            "name":             n["name"],
            "port":             n.get("port", ""),
            "usb_serial":       n.get("usb_serial", ""),
            "enabled":          n.get("enabled", True),
            "status":           statuses.get(n["id"], "disconnected"),
            # Radio-reported identity at connect; "unknown" when not reported.
            "firmware_version": info.get("firmware_version") or "unknown",
            "hardware_model":   info.get("hardware_model") or "unknown",
            "radio_role":       info.get("role") or "unknown",
            # Own Neighbor Info module config (read-only; None when unreadable).
            "neighbor_info_readable": bool(ni.get("readable")),
            "neighbor_info_enabled":  ni.get("enabled"),
            "neighbor_info_interval": ni.get("update_interval"),
        })
    return jsonify({"nodes": nodes})


@bp.route("/api/settings/nodes/add", methods=["POST"])
def api_settings_nodes_add():
    data      = request.get_json(silent=True) or {}
    name      = (data.get("name") or "").strip()
    node_type = (data.get("type") or "serial").strip()
    if node_type not in ("serial", "tcp"):
        return jsonify({"error": "type must be 'serial' or 'tcp'"}), 400
    if not name:
        return jsonify({"error": "Name is required"}), 400
    node_id  = f"node_{uuid.uuid4().hex[:12]}"
    new_node = {"id": node_id, "name": name, "enabled": True, "type": node_type}
    if node_type == "tcp":
        host = (data.get("host") or "").strip()
        try:
            tcp_port = int(data.get("tcp_port") or 4403)
        except (TypeError, ValueError):
            return jsonify({"error": "tcp_port must be a number"}), 400
        if not host:
            return jsonify({"error": "Enter an IP address or hostname"}), 400
        if any(n.get("host") == host and n.get("type") == "tcp" for n in CONFIG["nodes"]):
            return jsonify({"error": f"{host} is already configured"}), 400
        new_node["host"]     = host
        new_node["tcp_port"] = tcp_port
        new_node["port"]     = f"{host}:{tcp_port}"  # display only
    else:
        usb_serial = (data.get("usb_serial") or "").strip()
        port       = (data.get("port") or "").strip()
        if usb_serial and usb_serial == port:
            usb_serial = ""
        if not usb_serial and not port:
            return jsonify({"error": "Select a device"}), 400
        active_mt = _active_nodes(CONFIG.get("nodes", []))
        active_mc = _active_nodes(CONFIG.get("mc_nodes", []))
        if usb_serial and any(n.get("usb_serial") == usb_serial for n in active_mt):
            return jsonify({"error": "This device is already configured"}), 400
        if usb_serial and any(n.get("usb_serial") == usb_serial for n in active_mc):
            return jsonify({"error": "This device is already configured as an MC node"}), 400
        if not usb_serial and any(n.get("port") == port and not n.get("usb_serial") for n in active_mt):
            return jsonify({"error": f"Port {port} is already in use"}), 400
        if not usb_serial and any(n.get("port") == port and not n.get("usb_serial") for n in active_mc):
            return jsonify({"error": f"Port {port} is already configured as an MC node"}), 400
        if usb_serial:
            new_node["usb_serial"] = usb_serial
            new_node["port"]       = port  # display only
        else:
            new_node["port"] = port
    with CONFIG_LOCK:
        CONFIG["nodes"].append(new_node)
        save_config()
    threading.Thread(target=connect_node, args=(new_node,), daemon=True).start()
    return jsonify({"ok": True, "id": node_id})


@bp.route("/api/settings/nodes/<node_id>/remove", methods=["POST"])
def api_settings_nodes_remove(node_id):
    node = next((n for n in CONFIG["nodes"] if n["id"] == node_id), None)
    if not node:
        return jsonify({"error": "Node not found"}), 404
    with connections_lock:
        state = connections.pop(node_id, None)
    if state and state.get("iface"):
        try:
            state["iface"].close()
        except Exception:
            pass
    with CONFIG_LOCK:
        CONFIG["nodes"] = [n for n in CONFIG["nodes"] if n["id"] != node_id]
        save_config()
    with chat_lock:
        chat_messages[:] = [m for m in chat_messages if m.get("radio_id") != node_id]
    push_to_sse(json.dumps({"type": "radio_removed", "radio_id": node_id}))
    return jsonify({"ok": True})


@bp.route("/api/settings/nodes/<node_id>/delete", methods=["POST"])
def api_settings_nodes_delete(node_id):
    node = next((n for n in CONFIG["nodes"] if n["id"] == node_id), None)
    if not node:
        return jsonify({"error": "Node not found"}), 404
    # Find db path from connections dict first, then fall back to config
    with connections_lock:
        state = connections.pop(node_id, None)
    msgs_db = None
    if state:
        msgs_db = state.get("msgs_db")
        if state.get("iface"):
            try:
                state["iface"].close()
            except Exception:
                pass
    if not msgs_db:
        msgs_db = node.get("msgs_db")
    # Validate msgs_db before using in a path — extract basename first (stored as full path)
    if msgs_db:
        msgs_db = os.path.basename(msgs_db)
    if msgs_db and not re.match(r'^overmesh_msgs_[a-f0-9]{1,16}\.db$', msgs_db):
        log.warning(f"[{node_id}] Refusing to delete unexpected msgs_db path: {msgs_db}")
        msgs_db = None
    with CONFIG_LOCK:
        CONFIG["nodes"] = [n for n in CONFIG["nodes"] if n["id"] != node_id]
        save_config()
    with chat_lock:
        chat_messages[:] = [m for m in chat_messages if m.get("radio_id") != node_id]
    deleted_db = False
    if msgs_db:
        db_path = os.path.join(DATA_DIR, msgs_db)
        if os.path.exists(db_path):
            try:
                os.remove(db_path)
                deleted_db = True
                log.info(f"[{node_id}] Deleted DB: {msgs_db}")
            except Exception as e:
                log.warning(f"[{node_id}] Could not delete DB {msgs_db}: {e}")
    push_to_sse(json.dumps({"type": "radio_removed", "radio_id": node_id}))
    return jsonify({"ok": True, "deleted_db": deleted_db, "msgs_db": msgs_db})


@bp.route("/api/settings/nodes/<node_id>/set_enabled", methods=["POST"])
def api_settings_nodes_set_enabled(node_id):
    data = request.get_json(silent=True) or {}
    enabled = _as_bool(data.get("enabled", True))
    node = next((n for n in CONFIG["nodes"] if n["id"] == node_id), None)
    if not node:
        return jsonify({"error": "Node not found"}), 404
    if enabled:
        usb_serial = (node.get("usb_serial") or "").strip()
        port = (node.get("port") or "").strip()
        active_mt = [n for n in _active_nodes(CONFIG.get("nodes", [])) if n.get("id") != node_id]
        active_mc = _active_nodes(CONFIG.get("mc_nodes", []))
        if usb_serial:
            if any(n.get("usb_serial") == usb_serial for n in active_mt):
                return jsonify({"error": "This device is already configured"}), 400
            if any(n.get("usb_serial") == usb_serial for n in active_mc):
                return jsonify({"error": "This device is already configured as an MC node"}), 400
        elif port:
            if any(n.get("port") == port and not n.get("usb_serial") for n in active_mt):
                return jsonify({"error": f"Port {port} is already in use"}), 400
            if any(n.get("port") == port and not n.get("usb_serial") for n in active_mc):
                return jsonify({"error": f"Port {port} is already configured as an MC node"}), 400
    with CONFIG_LOCK:
        node["enabled"] = enabled
        save_config()
    if not enabled:
        with connections_lock:
            iface_to_close = (connections[node_id].get("iface") if node_id in connections else None)
            if node_id in connections:
                connections[node_id]["status"] = "disconnected"
                connections[node_id]["iface"] = None
        if iface_to_close:
            try:
                iface_to_close.close()
            except Exception:
                pass
    else:
        with connections_lock:
            state = connections.get(node_id)
            already_connected = bool(state and state.get("status") == "connected" and state.get("iface"))
        if not already_connected:
            threading.Thread(target=connect_node, args=(node,), daemon=True).start()
    return jsonify({"ok": True})


@bp.route("/api/settings/nodes/<node_id>/rename", methods=["POST"])
def api_settings_nodes_rename(node_id):
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Name required"}), 400
    for n in CONFIG["nodes"]:
        if n["id"] == node_id:
            n["name"] = name
            with connections_lock:
                if node_id in connections:
                    connections[node_id]["config"]["name"] = name
            with CONFIG_LOCK:
                save_config()
            return jsonify({"ok": True})
    return jsonify({"error": "Node not found"}), 404


@bp.route("/api/settings/app", methods=["GET"])
def api_settings_app_get():
    return jsonify(_app_settings_payload())


@bp.route("/api/settings/app", methods=["POST"])
def api_settings_app_set():
    data = request.get_json(silent=True) or {}
    with CONFIG_LOCK:
        if "app" not in CONFIG:
            CONFIG["app"] = {}
        try:
            if "zoom" in data:
                CONFIG["app"]["zoom"] = max(50, min(200, int(data["zoom"])))
            if "sense_cooldown" in data:
                CONFIG["app"]["sense_cooldown"] = max(1, min(3600, int(data["sense_cooldown"])))
            if "inapp_notify_returned_gap_value" in data:
                CONFIG["app"]["inapp_notify_returned_gap_value"] = max(1, min(9999, int(data["inapp_notify_returned_gap_value"])))
            if "lora_log_days" in data:
                days = int(data["lora_log_days"])
                if days < 0 or days > 36500:
                    return jsonify({"error": "lora_log_days must be between 0 and 36500"}), 400
                CONFIG["app"]["lora_log_days"] = days
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid numeric value"}), 400
        if "accent_color" in data:
            val = str(data["accent_color"])
            if re.match(r'^#[0-9a-fA-F]{6}$', val):
                CONFIG["app"]["accent_color"] = val
        if "inapp_notify_returned_gap_unit" in data:
            unit = str(data["inapp_notify_returned_gap_unit"]).lower()
            if unit in ("hours", "days"):
                CONFIG["app"]["inapp_notify_returned_gap_unit"] = unit
        if "distance_unit" in data:
            unit = str(data["distance_unit"]).lower()
            if unit not in ("km", "mi"):
                return jsonify({"error": "distance_unit must be 'km' or 'mi'"}), 400
            CONFIG["app"]["distance_unit"] = unit
        if "time_format" in data:
            fmt = str(data["time_format"]).lower()
            if fmt not in ("24h", "12h"):
                return jsonify({"error": "time_format must be '24h' or '12h'"}), 400
            CONFIG["app"]["time_format"] = fmt
        if "date_format" in data:
            fmt = str(data["date_format"]).lower()
            if fmt not in ("eu", "us", "iso"):
                return jsonify({"error": "date_format must be 'eu', 'us', or 'iso'"}), 400
            CONFIG["app"]["date_format"] = fmt
        if "shared_tile_server_url" in data:
            url = str(data.get("shared_tile_server_url") or "").strip().rstrip("/")
            if url and not url.startswith(("http://", "https://")):
                return jsonify({"error": "Shared tile server URL must start with http:// or https://"}), 400
            CONFIG["app"]["shared_tile_server_url"] = url or "http://localhost:8092"
        for key in (
            "inapp_notify_messages",
            "inapp_notify_nodes",
            "inapp_notify_returned",
            "sound_notify_messages",
            "sound_notify_radio_connected",
            "sound_notify_nodes",
            "alert_log_messages",
            "alert_log_geofence",
            "alert_log_node_new",
            "alert_log_node_return",
            "alert_log_radio",
            "shared_tile_server_enabled",
            "lora_log",
        ):
            if key in data:
                CONFIG["app"][key] = _as_bool(data[key])
        bridge_keys = {
            "bridge_webhooks_enabled",
            "bridge_webhook_urls",
            "bridge_webhook_secret",
            "bridge_ingest_enabled",
            "bridge_ingest_token",
        }
        if any(k in data for k in bridge_keys):
            bridge_cfg = CONFIG.setdefault("bridge", {})
            webhook_cfg = bridge_cfg.setdefault("webhooks", {})
            ingest_cfg = bridge_cfg.setdefault("ingest", {})
            if "bridge_webhooks_enabled" in data:
                webhook_cfg["enabled"] = _as_bool(data["bridge_webhooks_enabled"])
            if "bridge_webhook_urls" in data:
                raw_urls = data.get("bridge_webhook_urls") or ""
                if isinstance(raw_urls, list):
                    urls = [str(u).strip() for u in raw_urls]
                else:
                    urls = [u.strip() for u in re.split(r'[\n,]+', str(raw_urls))]
                urls = [u for u in urls if u]
                bad = [u for u in urls if not u.startswith(("http://", "https://"))]
                if bad:
                    return jsonify({"error": "Webhook URLs must start with http:// or https://"}), 400
                webhook_cfg["urls"] = urls
            if "bridge_webhook_secret" in data:
                webhook_cfg["secret"] = str(data.get("bridge_webhook_secret") or "").strip()
            if "bridge_ingest_enabled" in data:
                ingest_cfg["enabled"] = _as_bool(data["bridge_ingest_enabled"])
            if "bridge_ingest_token" in data:
                ingest_cfg["token"] = str(data.get("bridge_ingest_token") or "").strip()
            if ingest_cfg.get("enabled") and not ingest_cfg.get("token"):
                return jsonify({"error": "Bridge ingest requires a bearer token"}), 400
        if "om_manual_lat" in data or "om_manual_lon" in data:
            raw_lat = data.get("om_manual_lat", CONFIG["app"].get("om_manual_lat"))
            raw_lon = data.get("om_manual_lon", CONFIG["app"].get("om_manual_lon"))
            lat_blank = raw_lat in (None, "")
            lon_blank = raw_lon in (None, "")
            if lat_blank and lon_blank:
                CONFIG["app"].pop("om_manual_lat", None)
                CONFIG["app"].pop("om_manual_lon", None)
            elif lat_blank or lon_blank:
                return jsonify({"error": "Both OM latitude and longitude are required."}), 400
            else:
                try:
                    lat = float(raw_lat)
                    lon = float(raw_lon)
                except (TypeError, ValueError):
                    return jsonify({"error": "Invalid OM coordinates."}), 400
                if lat < -90 or lat > 90 or lon < -180 or lon > 180:
                    return jsonify({"error": "OM coordinates are out of range."}), 400
                CONFIG["app"]["om_manual_lat"] = round(lat, 6)
                CONFIG["app"]["om_manual_lon"] = round(lon, 6)
        save_config()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# MeshCore node management
# ---------------------------------------------------------------------------

@bp.route("/api/settings/mc_nodes")
def api_settings_mc_nodes():
    with mc_connections_lock:
        statuses = {k: v.get("status", "disconnected") for k, v in mc_connections.items()}
    nodes = [
        {
            "id":         n["id"],
            "name":       n["name"],
            "type":       n.get("type", "serial"),
            "port":       n.get("port", ""),
            "host":       n.get("host", ""),
            "tcp_port":   n.get("tcp_port", 4403),
            "bt_address": n.get("bt_address", ""),
            "bt_pin":     n.get("bt_pin", ""),
            "usb_serial": n.get("usb_serial", ""),
            "enabled":    n.get("enabled", True),
            "status":     statuses.get(n["id"], "disconnected"),
            "path_hash_mode": n.get("path_hash_mode", 2),
            "force_flood": bool(n.get("force_flood", False)),
            "passive_collection": n.get("passive_collection", True) is not False,
            "regions": n.get("regions", []),
            "default_scope": n.get("default_scope") or "",
            "channel_scopes": n.get("channel_scopes") or {},
            "flood_scope_supported": _mc_scope_supported(n.get("id")),
        }
        for n in CONFIG.get("mc_nodes", [])
    ]
    return jsonify({"mc_nodes": nodes})


@bp.route("/api/settings/mc_nodes/add", methods=["POST"])
def api_settings_mc_nodes_add():
    from mesh_mc import connect_mc_node
    data       = request.get_json(silent=True) or {}
    name       = (data.get("name") or "").strip()
    node_type  = (data.get("type") or "serial").strip().lower()
    if node_type in ("bt", "bluetooth"):
        node_type = "ble"
    if node_type not in ("serial", "tcp", "ble"):
        return jsonify({"error": "type must be 'serial', 'tcp', or 'ble'"}), 400
    if not name:
        return jsonify({"error": "Name is required"}), 400
    mc_nodes = CONFIG.setdefault("mc_nodes", [])
    node_id  = f"mc_node_{uuid.uuid4().hex[:12]}"
    new_node = {"id": node_id, "name": name, "enabled": True, "path_hash_mode": 2, "force_flood": False, "passive_collection": True, "type": node_type, "regions": [], "default_scope": "", "channel_scopes": {}}
    if node_type == "tcp":
        host = (data.get("host") or "").strip()
        try:
            tcp_port = int(data.get("tcp_port") or 4403)
        except (TypeError, ValueError):
            return jsonify({"error": "tcp_port must be a number"}), 400
        if not host:
            return jsonify({"error": "Enter an IP address or hostname"}), 400
        if any(n.get("host") == host and n.get("type") == "tcp" and int(n.get("tcp_port") or 4403) == tcp_port for n in mc_nodes):
            return jsonify({"error": f"{host}:{tcp_port} is already configured as an MC node"}), 400
        if any(n.get("host") == host and n.get("type") == "tcp" and int(n.get("tcp_port") or 4403) == tcp_port for n in CONFIG.get("nodes", [])):
            return jsonify({"error": f"{host}:{tcp_port} is already configured as an MT node"}), 400
        new_node["host"] = host
        new_node["tcp_port"] = tcp_port
        new_node["port"] = f"{host}:{tcp_port}"
    elif node_type == "ble":
        bt_address = (data.get("bt_address") or data.get("address") or "").strip()
        bt_pin = (data.get("bt_pin") or data.get("pin") or "").strip()
        if not bt_address:
            return jsonify({"error": "Enter a Bluetooth address"}), 400
        if any(n.get("bt_address") == bt_address and n.get("type") == "ble" for n in mc_nodes):
            return jsonify({"error": f"{bt_address} is already configured as an MC node"}), 400
        new_node["bt_address"] = bt_address
        if bt_pin:
            new_node["bt_pin"] = bt_pin
        new_node["port"] = bt_address
    else:
        usb_serial = (data.get("usb_serial") or "").strip()
        port       = (data.get("port") or "").strip()
        if usb_serial and usb_serial == port:
            usb_serial = ""
        if not usb_serial and not port:
            return jsonify({"error": "Select a device"}), 400
        active_mc = _active_nodes(mc_nodes)
        active_mt = _active_nodes(CONFIG.get("nodes", []))
        if usb_serial and any(n.get("usb_serial") == usb_serial for n in active_mc):
            return jsonify({"error": "This device is already configured as an MC node"}), 400
        # Also check MT nodes
        if usb_serial and any(n.get("usb_serial") == usb_serial for n in active_mt):
            return jsonify({"error": "This device is already configured as an MT node"}), 400
        if not usb_serial and any(n.get("port") == port and not n.get("usb_serial") for n in active_mc):
            return jsonify({"error": f"Port {port} is already configured as an MC node"}), 400
        if not usb_serial and any(n.get("port") == port and not n.get("usb_serial") for n in active_mt):
            return jsonify({"error": f"Port {port} is already configured as an MT node"}), 400
        if usb_serial:
            new_node["usb_serial"] = usb_serial
            new_node["port"]       = port
        else:
            new_node["port"] = port
    with CONFIG_LOCK:
        mc_nodes.append(new_node)
        save_config()
    threading.Thread(target=connect_mc_node, args=(new_node,), daemon=True).start()
    return jsonify({"ok": True, "id": node_id})


@bp.route("/api/settings/mc_nodes/<node_id>/remove", methods=["POST"])
def api_settings_mc_nodes_remove(node_id):
    mc_nodes = CONFIG.get("mc_nodes", [])
    node = next((n for n in mc_nodes if n["id"] == node_id), None)
    if not node:
        return jsonify({"error": "MC node not found"}), 404
    with mc_connections_lock:
        entry = mc_connections.pop(node_id, None)
    mc_obj = (entry or {}).get("mc")
    if mc_obj is not None:
        try:
            from mesh_mc import run_mc
            run_mc(mc_obj.disconnect(), timeout=5)
        except Exception:
            pass
    with CONFIG_LOCK:
        CONFIG["mc_nodes"] = [n for n in mc_nodes if n["id"] != node_id]
        save_config()
    push_to_sse({"type": "mc_radio_removed", "radio_id": node_id})
    return jsonify({"ok": True})


@bp.route("/api/settings/mc_nodes/<node_id>/set_enabled", methods=["POST"])
def api_settings_mc_nodes_set_enabled(node_id):
    data    = request.get_json(silent=True) or {}
    enabled = _as_bool(data.get("enabled", True))
    mc_nodes = CONFIG.get("mc_nodes", [])
    node = next((n for n in mc_nodes if n["id"] == node_id), None)
    if not node:
        return jsonify({"error": "MC node not found"}), 404
    if enabled and (node.get("type") or "serial") == "serial":
        usb_serial = (node.get("usb_serial") or "").strip()
        port = (node.get("port") or "").strip()
        active_mc = [n for n in _active_nodes(mc_nodes) if n.get("id") != node_id]
        active_mt = _active_nodes(CONFIG.get("nodes", []))
        if usb_serial:
            if any(n.get("usb_serial") == usb_serial for n in active_mc):
                return jsonify({"error": "This device is already configured as an MC node"}), 400
            if any(n.get("usb_serial") == usb_serial for n in active_mt):
                return jsonify({"error": "This device is already configured as an MT node"}), 400
        elif port:
            if any(n.get("port") == port and not n.get("usb_serial") for n in active_mc):
                return jsonify({"error": f"Port {port} is already configured as an MC node"}), 400
            if any(n.get("port") == port and not n.get("usb_serial") for n in active_mt):
                return jsonify({"error": f"Port {port} is already configured as an MT node"}), 400
    with CONFIG_LOCK:
        node["enabled"] = enabled
        save_config()
    if not enabled:
        mc_obj = None
        with mc_connections_lock:
            if node_id in mc_connections:
                mc_connections[node_id]["status"] = "disconnected"
                mc_obj = mc_connections[node_id].get("mc")
                mc_connections[node_id]["mc"]     = None
        if mc_obj is not None:
            try:
                from mesh_mc import run_mc
                run_mc(mc_obj.disconnect(), timeout=5)
            except Exception:
                pass
    else:
        with mc_connections_lock:
            state = mc_connections.get(node_id)
            already_connected = bool(state and state.get("status") == "connected" and state.get("mc"))
        if not already_connected:
            from mesh_mc import connect_mc_node
            threading.Thread(target=connect_mc_node, args=(node,), daemon=True).start()
    return jsonify({"ok": True})


@bp.route("/api/settings/mc_nodes/<node_id>/path_hash_mode", methods=["POST"])
def api_settings_mc_nodes_path_hash_mode(node_id):
    data = request.get_json(silent=True) or {}
    try:
        requested_mode = _parse_mc_path_hash_mode(data.get("path_hash_mode"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    with CONFIG_LOCK:
        mc_nodes = CONFIG.get("mc_nodes", [])
        node = next((n for n in mc_nodes if n["id"] == node_id), None)
        if not node:
            return jsonify({"error": "MC node not found"}), 404
        node["path_hash_mode"] = requested_mode
        save_config()

    applied_mode = requested_mode
    fallback = False
    warning = None
    connected = False
    with mc_connections_lock:
        connected = bool(
            mc_connections.get(node_id, {}).get("status") == "connected"
            and mc_connections.get(node_id, {}).get("mc")
        )

    if connected:
        try:
            from mesh_mc import set_path_hash_mode
            result = set_path_hash_mode(node_id, requested_mode)
            applied_mode = int(result.get("applied", requested_mode))
            fallback = bool(result.get("fallback")) or applied_mode != requested_mode
        except Exception as e:
            log.warning(f"[MC:{node_id}] path hash mode {requested_mode} failed: {e}")
            applied_mode = 0
            fallback = True
            warning = "Radio did not accept path hash mode command; using 1B/hop fallback."

        with mc_connections_lock:
            if node_id in mc_connections:
                mc_connections[node_id].setdefault("config", {})["path_hash_mode"] = requested_mode
                mc_connections[node_id].setdefault("node_info", {})["path_hash_mode"] = applied_mode

    return jsonify({
        "ok": True,
        "requested": requested_mode,
        "applied": applied_mode,
        "fallback": fallback,
        "connected": connected,
        "warning": warning,
    })


@bp.route("/api/settings/mc_nodes/<node_id>/force_flood", methods=["POST"])
def api_settings_mc_nodes_force_flood(node_id):
    data = request.get_json(silent=True) or {}
    enabled = _as_bool(data.get("force_flood", False))
    with CONFIG_LOCK:
        mc_nodes = CONFIG.get("mc_nodes", [])
        node = next((n for n in mc_nodes if n["id"] == node_id), None)
        if not node:
            return jsonify({"error": "MC node not found"}), 404
        node["force_flood"] = enabled
        save_config()
    with mc_connections_lock:
        if node_id in mc_connections:
            mc_connections[node_id].setdefault("config", {})["force_flood"] = enabled
    return jsonify({"ok": True, "force_flood": enabled})


@bp.route("/api/settings/mc_nodes/<node_id>/auto_add_contacts", methods=["POST"])
def api_settings_mc_nodes_auto_add_contacts(node_id):
    """Per-node contact auto-add preference (manual approval mode).

    auto_add_contacts True  -> the radio stores new contacts it hears (stock).
    auto_add_contacts False -> manual approval: the radio stores nothing it only
    hears; contacts go to OM's store and the user approves ("Add to radio").
    Default OFF: a request without the field must not turn auto-add on.
    Applied to the device immediately when connected; re-asserted on every
    connect."""
    data = request.get_json(silent=True) or {}
    enabled = _as_bool(data.get("auto_add_contacts", False))

    with CONFIG_LOCK:
        mc_nodes = CONFIG.get("mc_nodes", [])
        node = next((n for n in mc_nodes if n["id"] == node_id), None)
        if not node:
            return jsonify({"error": "MC node not found"}), 404
        node["auto_add_contacts"] = enabled
        save_config()

    with mc_connections_lock:
        if node_id in mc_connections:
            mc_connections[node_id].setdefault("config", {})["auto_add_contacts"] = enabled

    connected = False
    manual_active = None
    warning = None
    supported = True
    with mc_connections_lock:
        connected = bool(
            mc_connections.get(node_id, {}).get("status") == "connected"
            and mc_connections.get(node_id, {}).get("mc")
        )
    if connected:
        try:
            from mesh_mc import apply_mc_auto_add_contacts, get_mc_auto_add_state
            applied = apply_mc_auto_add_contacts(node_id)
            manual_active = bool(applied) if applied is not None else None
            supported, device_manual = get_mc_auto_add_state(node_id)
            if manual_active is None:
                manual_active = device_manual
        except Exception as e:
            log.warning(f"[MC:{node_id}] auto_add_contacts {enabled} failed: {e}")
            warning = ("Radio did not accept the auto-add command. It keeps its "
                       "current behaviour until it is reflashed with firmware that "
                       "supports manual contact mode.")

    return jsonify({
        "ok": True,
        "auto_add_contacts": enabled,
        "manual_add_active": manual_active,
        "supported": supported,
        "connected": connected,
        "warning": warning,
    })



@bp.route("/api/settings/mc_nodes/<node_id>/passive_collection", methods=["POST"])
def api_settings_mc_nodes_passive_collection(node_id):
    data = request.get_json(silent=True) or {}
    enabled = _as_bool(data.get("passive_collection", True))
    with CONFIG_LOCK:
        mc_nodes = CONFIG.get("mc_nodes", [])
        node = next((n for n in mc_nodes if n["id"] == node_id), None)
        if not node:
            return jsonify({"error": "MC node not found"}), 404
        node["passive_collection"] = enabled
        save_config()
    with mc_connections_lock:
        if node_id in mc_connections:
            mc_connections[node_id].setdefault("config", {})["passive_collection"] = enabled
    return jsonify({"ok": True, "passive_collection": enabled})


def _mc_scope_validate_regions(value):
    """Validate a list of region names from the user. Returns normalized list
    (bare names, no '#'), raising ValueError on any invalid entry."""
    from mesh_mc import _mc_normalize_region_name

    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("regions must be a list of region names")
    out = []
    for item in value:
        name = _mc_normalize_region_name(str(item))
        if name is not None:
            out.append(name)
    if len(out) != len(set(out)):
        raise ValueError("regions must not contain duplicates")
    return out


@bp.route("/api/settings/mc_nodes/<node_id>/regions", methods=["GET", "POST"])
def api_settings_mc_nodes_regions(node_id):
    """Read or replace a node's configured region catalog (config.json only —
    companions have no device-side region list; the catalog feeds the UI pickers
    and validates names)."""
    with CONFIG_LOCK:
        mc_nodes = CONFIG.get("mc_nodes", [])
        node = next((n for n in mc_nodes if n["id"] == node_id), None)
        if not node:
            return jsonify({"error": "MC node not found"}), 404
        if request.method == "GET":
            return jsonify({"ok": True, "regions": node.get("regions", [])})
        data = request.get_json(silent=True) or {}
        try:
            regions = _mc_scope_validate_regions(data.get("regions"))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        node["regions"] = regions
        save_config()
    return jsonify({"ok": True, "regions": regions})


@bp.route("/api/settings/mc_nodes/<node_id>/default_scope", methods=["GET", "POST"])
def api_settings_mc_nodes_default_scope(node_id):
    """Read or set the node's default flood scope region. Setting persists in
    config and, when the radio is connected, asserts the device's single scope
    slot immediately (so the change takes effect without waiting for a send)."""
    from mesh_mc import _mc_normalize_region_name, reset_mc_scope_cache

    with CONFIG_LOCK:
        mc_nodes = CONFIG.get("mc_nodes", [])
        node = next((n for n in mc_nodes if n["id"] == node_id), None)
        if not node:
            return jsonify({"error": "MC node not found"}), 404
        if request.method == "GET":
            return jsonify({"ok": True, "default_scope": node.get("default_scope") or ""})
        data = request.get_json(silent=True) or {}
        raw = (data.get("default_scope") or "").strip()
        try:
            scope = _mc_normalize_region_name(raw) or ""
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        node["default_scope"] = scope
        save_config()

        node["default_scope"] = scope
        save_config()

    applied = False
    warning = None
    with mc_connections_lock:
        connected = bool(
            mc_connections.get(node_id, {}).get("status") == "connected"
            and mc_connections.get(node_id, {}).get("mc")
        )
    if connected and scope:
        # Setting a default — assert it on the device now (the async helper
        # updates the cache, so a later send with the same scope is a no-op).
        from mesh_mc import _MC_SCOPE_UNKNOWN, _mc_scope_cache, assert_mc_scope_before_send

        try:
            _mc_scope_cache.pop(node_id, None)  # force assert even if same value
            assert_mc_scope_before_send(node_id, chan_idx=None)
            applied = True
        except Exception as e:
            warning = f"Saved, but the radio did not accept it: {e}"
    elif connected and not scope:
        # Cleared default — if OM had asserted a scope on the device, undo it so
        # the next unscoped send is genuinely unscoped. Read the cache BEFORE any
        # reset: after a reset we cannot know whether a device clear is owed.
        from mesh_mc import _MC_SCOPE_UNKNOWN, _mc_scope_cache, assert_mc_scope_before_send

        prior = _mc_scope_cache.get(node_id, _MC_SCOPE_UNKNOWN)
        if prior is not None and prior is not _MC_SCOPE_UNKNOWN:
            try:
                assert_mc_scope_before_send(node_id, chan_idx=None)
            except Exception as e:
                warning = f"Saved, but could not clear the device scope: {e}"
            else:
                applied = True
    else:
        reset_mc_scope_cache(node_id)  # offline — re-assert applies on connect

    return jsonify({
        "ok": True,
        "default_scope": scope,
        "connected": connected,
        "applied": applied,
        "warning": warning,
    })


@bp.route("/api/settings/mc_nodes/<node_id>/channel_scope/<int:chan_idx>", methods=["GET", "POST"])
def api_settings_mc_nodes_channel_scope(node_id, chan_idx):
    """Read or set the scope applied when sending on one channel slot."""
    from mesh_mc import MC_SCOPE_NONE, _mc_normalize_region_name, reset_mc_scope_cache

    with CONFIG_LOCK:
        mc_nodes = CONFIG.get("mc_nodes", [])
        node = next((n for n in mc_nodes if n["id"] == node_id), None)
        if not node:
            return jsonify({"error": "MC node not found"}), 404
        scopes = node.setdefault("channel_scopes", {})
        if request.method == "GET":
            return jsonify({"ok": True, "channel": chan_idx,
                            "scope": scopes.get(str(chan_idx)) or ""})
        data = request.get_json(silent=True) or {}
        # mode "none" = send unscoped even when the node has a default scope;
        # an empty scope (no mode) = inherit the node default, as before.
        if data.get("mode") == "none":
            scope = MC_SCOPE_NONE
        else:
            raw = (data.get("scope") or "").strip()
            try:
                scope = _mc_normalize_region_name(raw) or ""
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
        if scope:
            scopes[str(chan_idx)] = scope
        else:
            scopes.pop(str(chan_idx), None)
        save_config()

    reset_mc_scope_cache(node_id)  # next send on any channel re-asserts
    return jsonify({"ok": True, "channel": chan_idx, "scope": scope})


@bp.route("/api/settings/mc_nodes/<node_id>/regions/discover", methods=["POST"])
def api_settings_mc_nodes_regions_discover(node_id):
    """Phone-app-style region discovery: 0-hop sweep of nearby repeaters/rooms,
    then query each responder for its region list. TRANSMITS on the mesh (a
    DISCOVER_REQ + one anon query per answering repeater) — the same RF class
    as the Scan button. Returns {regions, perRepeater, noZeroHopRepeaters} so
    the UI can distinguish 'no repeaters heard' from 'answered but none
    reported'. Discovered names are NOT auto-saved — the UI offers them as
    chips the user can add to the catalog / set as a scope."""
    from mesh_mc import discover_mc_regions

    if not any(n.get("id") == node_id for n in CONFIG.get("mc_nodes", [])):
        return jsonify({"error": "MC node not found"}), 404
    # Same refusal as the Scan button, and BEFORE any TX: the sweep's own entry
    # gate would raise mid-flight instead, which reached the UI as a 500
    # "Region discovery failed: Silent Running active…" (found 2026-10-16, S453).
    if CONFIG.get("silent_mode"):
        return jsonify({"error": "Silent Running active: transmissions are blocked"}), 409
    try:
        result = discover_mc_regions(node_id, sweep_s=8, per_query_timeout=15, timeout=120)
        return jsonify({"ok": True, **result})
    except Exception as e:
        return jsonify({"error": f"Region discovery failed: {e}"}), 500



@bp.route("/api/settings/auth", methods=["GET"])
def api_settings_auth_get():
    return jsonify({
        "auth_enabled": get_auth_setting("auth_enabled", "0") == "1",
        "auth_username": get_auth_setting("auth_username", ""),
        # Lets the Settings switch refuse to enable login before a password exists (I24).
        "auth_password_set": bool(get_auth_setting("auth_password_hash", "")),
    })


@bp.route("/api/settings/exposed-banner/dismiss", methods=["POST"])
def api_settings_exposed_banner_dismiss():
    """Acknowledge the exposed-no-auth warning so it stops showing on every
    load. The operator has been told the instance is reachable beyond localhost
    without a login; this records that choice persistently. The banner returns
    only if the flag is cleared or auth is later enabled."""
    set_auth_setting("exposed_banner_dismissed", "1")
    return jsonify({"ok": True})


@bp.route("/api/settings/auth", methods=["POST"])
def api_settings_auth_set():
    from werkzeug.security import generate_password_hash
    data = request.get_json(silent=True) or {}

    # Toggle enable/disable
    if "auth_enabled" in data:
        enabled = _as_bool(data["auth_enabled"])
        # Don't allow enabling without credentials
        if enabled:
            username = str(data.get("auth_username") or get_auth_setting("auth_username", "") or "").strip()
            password = str(data.get("auth_password") or "").strip()
            if not username:
                return jsonify({"error": "Username is required to enable authentication."}), 400
            if not password and not get_auth_setting("auth_password_hash", ""):
                return jsonify({"error": "Password is required to enable authentication."}), 400
            if username:
                set_auth_setting("auth_username", username)
            if password:
                set_auth_setting("auth_password_hash", generate_password_hash(password))
        set_auth_setting("auth_enabled", "1" if enabled else "0")
        return jsonify({"ok": True, "auth_enabled": enabled})

    # Update credentials only (without changing enabled state)
    username = str(data.get("auth_username") or "").strip()
    password = str(data.get("auth_password") or "").strip()
    if not username and not password:
        return jsonify({"error": "Provide username and/or password to update."}), 400
    if username:
        set_auth_setting("auth_username", username)
    if password:
        set_auth_setting("auth_password_hash", generate_password_hash(password))
    return jsonify({"ok": True})


@bp.route("/api/settings/mt_node_cleanup/<radio_id>")
def api_settings_mt_node_cleanup_get(radio_id):
    """MT node-DB hygiene prefs (app-side): auto stale purge per radio."""
    with CONFIG_LOCK:
        node = next((n for n in CONFIG.get("nodes", []) if n.get("id") == radio_id), None)
    if not node:
        return jsonify({"error": "MT node not found"}), 404
    return jsonify({"ok": True, "radio_id": radio_id,
                    "auto_cleanup": bool(node.get("auto_cleanup", False)),
                    "auto_cleanup_days": int(node.get("auto_cleanup_days", 30))})


@bp.route("/api/settings/mt_node_cleanup/<radio_id>", methods=["POST"])
def api_settings_mt_node_cleanup_set(radio_id):
    """Store MT node-DB hygiene prefs for this radio (used by the periodic
    stale-node purge; no radio write needed - the purge acts later)."""
    data = request.get_json(silent=True) or {}
    try:
        days = int(data.get("days", data.get("auto_cleanup_days", 30)))
    except (TypeError, ValueError):
        return jsonify({"error": "days must be a number"}), 400
    days = max(7, min(365, days))
    enabled = _as_bool(data.get("enabled", data.get("auto_cleanup", False)))
    with CONFIG_LOCK:
        node = next((n for n in CONFIG.get("nodes", []) if n.get("id") == radio_id), None)
        if not node:
            return jsonify({"error": "MT node not found"}), 404
        node["auto_cleanup"] = enabled
        node["auto_cleanup_days"] = days
        save_config()
    return jsonify({"ok": True, "auto_cleanup": enabled, "auto_cleanup_days": days})
