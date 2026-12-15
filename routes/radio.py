import base64
import json
import os
import concurrent.futures

from flask import Blueprint, jsonify, request
from meshtastic.protobuf import apponly_pb2

from config import CONFIG, CONFIG_LOCK, save_config
from db import delete_channel_messages
from helpers import (
    _as_bool,
    forget_fixed_node_position,
    get_fixed_node_position,
    mt_node_id_from_num,
    push_to_sse,
    remember_fixed_node_position,
)
from mesh import (
    DEVICE_ROLES,
    LORA_REGIONS,
    MODEM_PRESETS,
    get_iface_by_radio,
    get_mt_neighbor_info_config,
    get_mt_radio_info,
    get_mt_stats_snapshot,
    request_mt_own_stats,
)
from state import chat_lock, chat_messages, connections, connections_lock
from routes.mc import _qr_svg
import logging
log = logging.getLogger(__name__)


bp = Blueprint('radio', __name__)

# Neighbor Info firmware limits (meshtastic/firmware src/mesh/Default.h):
#   min_neighbor_info_broadcast_secs     4 * 60 * 60 = 14400 s (4 h)
#   default_neighbor_info_broadcast_secs 6 * 60 * 60 = 21600 s (6 h)
# Enforced by the firmware in AdminModule::handleSetModuleConfig (below the
# minimum it replaces the value with the 21600 s default); OM refuses it
# explicitly instead of silently letting the radio change the number.
NEIGHBOR_INFO_MIN_INTERVAL = 14400
NEIGHBOR_INFO_DEFAULT_INTERVAL = 21600


@bp.route("/api/radio/<radio_id>/config")
def api_radio_config_get(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    try:
        # Owner info from live node data
        local_info = getattr(iface, "myInfo", None)
        local_num  = getattr(local_info, "my_node_num", None)
        user = {}
        if local_num and iface.nodes:
            for n in iface.nodes.values():
                if n.get("num") == local_num:
                    user = n.get("user", {})
                    break

        lc = getattr(iface.localNode, "localConfig",  None)
        mc = getattr(iface.localNode, "moduleConfig", None)

        def _int(obj, *attrs):
            try:
                v = obj
                for a in attrs: v = getattr(v, a)
                return int(v)
            except Exception: return 0

        def _bool(obj, *attrs):
            try:
                v = obj
                for a in attrs: v = getattr(v, a)
                return bool(v)
            except Exception: return False

        def _str(obj, *attrs):
            try:
                v = obj
                for a in attrs: v = getattr(v, a)
                return str(v or "")
            except Exception: return ""

        # device + lora
        role                 = _int(lc,  "device", "role")
        led_heartbeat_disabled = _bool(lc, "device", "led_heartbeat_disabled")
        region    = _int(lc, "lora", "region")
        preset    = _int(lc, "lora", "modem_preset")
        tx_power  = _int(lc, "lora", "tx_power")
        hop_limit = _int(lc, "lora", "hop_limit") or 3
        # LoRa-level MQTT participation (both were invisible in OM):
        #  ok_to_mqtt  - sets the ok_to_mqtt bit on OUR outgoing packets, which is what
        #                lets other gateways uplink them (community maps ask for it).
        #  ignore_mqtt - we refuse packets that travelled via MQTT (keeps internet
        #                traffic out of the local mesh). Independent of uplinking.
        lora_ok_to_mqtt  = _bool(lc, "lora", "config_ok_to_mqtt")
        lora_ignore_mqtt = _bool(lc, "lora", "ignore_mqtt")

        # position — get live position data for local node (used for coords + precisionBits)
        node_hex = mt_node_id_from_num(local_num)
        pos_data = {}
        if node_hex and iface.nodes:
            pos_data = iface.nodes.get(node_hex, {}).get("position", {})
        if not pos_data and local_num and iface.nodesByNum:
            pos_data = iface.nodesByNum.get(local_num, {}).get("position", {})

        # node config entry for persistent fallback values (set by OM when user saves)
        node_cfg_entry = next((n for n in CONFIG.get("nodes", []) if n["id"] == radio_id), {})

        gps_mode             = _int(lc,  "position", "gps_mode")
        pos_broadcast_secs   = _int(lc,  "position", "position_broadcast_secs")
        smart_position       = _bool(lc, "position", "position_broadcast_smart_enabled")
        fixed_position       = _bool(lc, "position", "fixed_position")

        # precision_bits: read from node's position data (live), fallback to our saved config value
        pos_precision = (pos_data.get("precisionBits")
                         or node_cfg_entry.get("precision_bits")
                         or 13)

        # fixed coords: live position data → OM-saved config fallback
        fixed_lat = fixed_lon = fixed_alt = None
        if fixed_position:
            if pos_data.get("latitude") is not None:
                fixed_lat = pos_data["latitude"]
                fixed_lon = pos_data.get("longitude")
                fixed_alt = pos_data.get("altitude", 0)
            if fixed_lat is None:
                fixed_lat = node_cfg_entry.get("fixed_lat")
                fixed_lon = node_cfg_entry.get("fixed_lon")
                fixed_alt = node_cfg_entry.get("fixed_alt", 0)
            if fixed_lat is None:
                remembered = get_fixed_node_position(node_hex)
                if remembered:
                    fixed_lat = remembered["lat"]
                    fixed_lon = remembered["lon"]
                    fixed_alt = remembered.get("alt", 0)

        # power
        power_saving        = _bool(lc, "power", "is_power_saving")
        shutdown_after_secs = _int(lc,  "power", "on_battery_shutdown_after_secs")

        # display
        screen_on_secs = _int(lc,  "display", "screen_on_secs")
        flip_screen    = _bool(lc, "display", "flip_screen")
        display_units  = _int(lc,  "display", "units")

        # telemetry (module config) — INT32_MAX (2147483647) means "use firmware default", normalize to 0
        tel_device = _int(mc, "telemetry", "device_update_interval")
        tel_env    = _int(mc, "telemetry", "environment_update_interval")
        if tel_device == 2147483647: tel_device = 0
        if tel_env    == 2147483647: tel_env    = 0

        # mqtt (module config)
        mqtt_enabled    = _bool(mc, "mqtt", "enabled")
        mqtt_root       = _str(mc,  "mqtt", "root")
        mqtt_address    = _str(mc,  "mqtt", "address")
        mqtt_username   = _str(mc,  "mqtt", "username")
        mqtt_pwd_set    = bool(_str(mc, "mqtt", "password"))
        mqtt_encryption = _bool(mc, "mqtt", "encryption_enabled")
        mqtt_json       = _bool(mc, "mqtt", "json_enabled")
        mqtt_tls        = _bool(mc, "mqtt", "tls_enabled")
        mqtt_map        = _bool(mc, "mqtt", "map_reporting_enabled")
        # Map reporting needs BOTH the module toggle above and this per-node opt-in;
        # with the opt-in unset the firmware silently skips the map report.
        mqtt_map_loc    = _bool(mc, "mqtt", "map_report_settings", "should_report_location")
        mqtt_map_secs   = _int(mc,  "mqtt", "map_report_settings", "publish_interval_secs")
        mqtt_map_prec   = _int(mc,  "mqtt", "map_report_settings", "position_precision")

        # bluetooth
        bt_enabled   = _bool(lc, "bluetooth", "enabled")
        bt_mode      = _int(lc,  "bluetooth", "mode")
        bt_fixed_pin = _int(lc,  "bluetooth", "fixed_pin")

        # network / wifi
        wifi_enabled  = _bool(lc, "network", "wifi_enabled")
        wifi_ap_mode  = _bool(lc, "network", "wifi_ap_mode")
        wifi_ssid     = _str(lc,  "network", "wifi_ssid")
        wifi_psk_set  = bool(_str(lc, "network", "wifi_psk"))

        # Radio-reported identity from DeviceMetadata (filled during connect).
        # Read-only; "unknown" for anything the radio did not report. The
        # editable `role` below is still the LocalConfig device role.
        radio_info = get_mt_radio_info(iface)
        # Read-only state of the own radio's Neighbor Info module (from the
        # config handshake; nothing is requested or written over the air).
        neighbor_info = get_mt_neighbor_info_config(iface)
        with connections_lock:
            if connections.get(radio_id):
                connections[radio_id]["radio_info"] = radio_info
                connections[radio_id]["neighbor_info"] = neighbor_info

        return jsonify({
            "long_name":    user.get("longName",  ""),
            "short_name":   user.get("shortName", ""),
            "hw_model":     user.get("hwModel",   ""),
            # radio-reported identity (read-only)
            "radio_info":       radio_info,
            "firmware_version": radio_info["firmware_version"],
            "hardware_model":   radio_info["hardware_model"],
            "radio_role":       radio_info["role"],
            # own Neighbor Info module state + firmware interval limits
            "neighbor_info":               neighbor_info,
            "neighbor_info_readable":      neighbor_info["readable"],
            "neighbor_info_enabled":       neighbor_info["enabled"],
            "neighbor_info_interval":      neighbor_info["update_interval"],
            "neighbor_info_transmit_lora": neighbor_info["transmit_over_lora"],
            "neighbor_info_min_interval":     NEIGHBOR_INFO_MIN_INTERVAL,
            "neighbor_info_default_interval": NEIGHBOR_INFO_DEFAULT_INTERVAL,
            # own-radio stats captured from TELEMETRY_APP (memory only; restart
            # clears until the radio sends again) — S543 OM-INFO
            "stats": get_mt_stats_snapshot(radio_id),
            # device
            "role":                  role,
            "led_heartbeat_disabled": led_heartbeat_disabled,
            "device_roles":          DEVICE_ROLES,
            # lora
            "region":        region,
            "modem_preset":  preset,
            "tx_power":      tx_power,
            "hop_limit":     hop_limit,
            "lora_ok_to_mqtt":  lora_ok_to_mqtt,
            "lora_ignore_mqtt": lora_ignore_mqtt,
            "lora_regions":  LORA_REGIONS,
            "modem_presets": MODEM_PRESETS,
            # position
            "gps_mode":            gps_mode,
            "pos_broadcast_secs":  pos_broadcast_secs,
            "smart_position":      smart_position,
            "pos_precision":       pos_precision,
            "fixed_position":      fixed_position,
            "fixed_lat":           fixed_lat,
            "fixed_lon":           fixed_lon,
            "fixed_alt":           fixed_alt or 0,
            # power
            "power_saving":        power_saving,
            "shutdown_after_secs": shutdown_after_secs,
            # display
            "screen_on_secs": screen_on_secs,
            "flip_screen":    flip_screen,
            "display_units":  display_units,
            # telemetry
            "tel_device": tel_device,
            "tel_env":    tel_env,
            # mqtt
            "mqtt_enabled":    mqtt_enabled,
            "mqtt_root":       mqtt_root,
            "mqtt_address":    mqtt_address,
            "mqtt_username":   mqtt_username,
            "mqtt_pwd_set":    mqtt_pwd_set,
            "mqtt_encryption": mqtt_encryption,
            "mqtt_json":       mqtt_json,
            "mqtt_tls":        mqtt_tls,
            "mqtt_map":        mqtt_map,
            "mqtt_map_location":  mqtt_map_loc,
            "mqtt_map_interval":  mqtt_map_secs,
            "mqtt_map_precision": mqtt_map_prec,
            # bluetooth
            "bt_enabled":   bt_enabled,
            "bt_mode":      bt_mode,
            "bt_fixed_pin": bt_fixed_pin,
            # network
            "wifi_enabled":  wifi_enabled,
            "wifi_ap_mode":  wifi_ap_mode,
            "wifi_ssid":     wifi_ssid,
            "wifi_psk_set":  wifi_psk_set,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Own-radio Info (S543 OM-INFO): LocalStats + deviceMetrics
# ---------------------------------------------------------------------------

@bp.route("/api/radio/<radio_id>/stats")
def api_radio_stats_get(radio_id):
    """Latest own-radio stats (captured from TELEMETRY_APP by the own node)."""
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    return jsonify({"ok": True, "stats": get_mt_stats_snapshot(radio_id)})


@bp.route("/api/radio/<radio_id>/stats/refresh", methods=["POST"])
def api_radio_stats_refresh(radio_id):
    """Ask the OWN radio for fresh LocalStats over the local link only.

    The request is addressed to the radio's own node number, which firmware
    Router::sendLocal() handles locally (no LoRa transmission; see
    mesh.request_mt_own_stats and the firmware references there).
    """
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    try:
        fetched, err = request_mt_own_stats(radio_id)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    except Exception as e:
        log.warning(f"[MT] own stats refresh failed: {e}")
        return jsonify({"error": str(e)}), 500
    return jsonify({
        "ok": True,
        "fetched": bool(fetched),
        "error": err,
        "radio_info": get_mt_radio_info(iface),
        "stats": get_mt_stats_snapshot(radio_id),
    })


@bp.route("/api/radio/<radio_id>/owner", methods=["POST"])
def api_radio_owner_set(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data       = request.get_json(silent=True) or {}
    long_name  = (data.get("long_name")  or "").strip()[:39]
    short_name = (data.get("short_name") or "").strip()[:4]
    if not long_name or not short_name:
        return jsonify({"error": "Long name and short name are required"}), 400
    try:
        iface.localNode.setOwner(long_name=long_name, short_name=short_name)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/config/device", methods=["POST"])
def api_radio_config_device(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    try:
        role = int(data.get("role", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "role must be a number"}), 400
    try:
        iface.localNode.localConfig.device.role = role
        if "led_heartbeat_disabled" in data:
            iface.localNode.localConfig.device.led_heartbeat_disabled = _as_bool(data["led_heartbeat_disabled"])
        iface.localNode.writeConfig("device")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/config/lora", methods=["POST"])
def api_radio_config_lora(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    try:
        int_fields = {k: int(data[k]) for k in ("region","modem_preset","tx_power","hop_limit") if k in data}
    except (TypeError, ValueError) as e:
        return jsonify({"error": f"Invalid numeric value: {e}"}), 400
    try:
        lc = iface.localNode.localConfig
        if "region"       in int_fields: lc.lora.region       = int_fields["region"]
        if "modem_preset" in int_fields: lc.lora.modem_preset = int_fields["modem_preset"]
        if "tx_power"     in int_fields: lc.lora.tx_power     = int_fields["tx_power"]
        if "hop_limit"    in int_fields: lc.lora.hop_limit    = int_fields["hop_limit"]
        if "ok_to_mqtt"  in data: lc.lora.config_ok_to_mqtt = _as_bool(data["ok_to_mqtt"])
        if "ignore_mqtt" in data: lc.lora.ignore_mqtt       = _as_bool(data["ignore_mqtt"])
        iface.localNode.writeConfig("lora")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


_CONFIG_SECTIONS_LOCAL = ("device", "position", "lora", "power", "display", "network", "bluetooth")
_CONFIG_SECTIONS_MODULE = ("mqtt", "telemetry", "ambientLighting", "cannedMessage", "detectionSensor",
                           "externalNotification", "rangeTest", "serial", "storeForward", "audio",
                           "remoteHardware", "neighbor_info", "paxcounter")


@bp.route("/api/radio/<radio_id>/config/reload", methods=["POST"])
def api_radio_config_reload(radio_id):
    """Ask the radio to resend one config section.

    Why this exists: config writes go out as fire-and-forget admin messages, so a
    successful `writeConfig()` does NOT prove the radio applied the value. A node that
    reboots (which a config write itself can trigger) silently drops it, and OM then
    shows the value it *tried* to set - seen live 2026-09-12, twice (a position write
    and a map-interval write both "succeeded" while the radio kept the old value).

    The UI calls this right after a save, waits briefly, re-reads /config and compares
    what it sent against what the radio now reports.
    """
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    section = (data.get("section") or "").strip()
    node = getattr(iface, "localNode", None)
    if section in _CONFIG_SECTIONS_LOCAL:
        container = getattr(node, "localConfig", None)
    elif section in _CONFIG_SECTIONS_MODULE:
        container = getattr(node, "moduleConfig", None)
    else:
        container = None
    if container is None or not hasattr(container, section):
        return jsonify({"error": f"Unknown config section {section!r}"}), 400
    field = container.DESCRIPTOR.fields_by_name.get(section)
    if field is None:
        return jsonify({"error": f"Config section {section!r} does not exist on this firmware"}), 400
    try:
        node.requestConfig(field)
    except Exception as e:
        return jsonify({"error": f"Could not ask the radio for its config: {e}"}), 500
    # Deliberately no sleep: the caller waits, so a slow radio cannot block other requests.
    return jsonify({"ok": True, "section": section})


@bp.route("/api/radio/<radio_id>/channels")
def api_radio_channels_get(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    try:
        result = []
        for i, ch in enumerate(iface.localNode.channels):
            role     = int(getattr(ch, "role", 0))
            settings = getattr(ch, "settings", None)
            name     = (getattr(settings, "name", "") or "") if settings else ""
            psk      = bytes(getattr(settings, "psk", b"")) if settings else b""
            result.append({
                "index":   i,
                "name":    name,
                "role":    role,
                "psk_set": len(psk) > 0,
                # Per-channel MQTT gates: uplink = publish this channel's packets to the
                # broker; downlink = pull the network's MQTT traffic into the local mesh.
                "uplink_enabled":   bool(getattr(settings, "uplink_enabled", False)) if settings else False,
                "downlink_enabled": bool(getattr(settings, "downlink_enabled", False)) if settings else False,
                "psk_b64": base64.b64encode(psk).decode("ascii") if psk else "",
                "psk_hex": psk.hex() if psk else "",
            })
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _mt_channel_role_label(role):
    return {0: "Disabled", 1: "Primary", 2: "Secondary"}.get(int(role or 0), str(role))


def _mt_channel_url(iface, ch):
    channel_set = apponly_pb2.ChannelSet()
    channel_set.settings.add().CopyFrom(ch.settings)
    lora = getattr(getattr(iface.localNode, "localConfig", None), "lora", None)
    if lora is not None:
        channel_set.lora_config.CopyFrom(lora)
    encoded = base64.urlsafe_b64encode(channel_set.SerializeToString()).decode("ascii")
    encoded = encoded.replace("=", "").replace("+", "-").replace("/", "_")
    return f"https://meshtastic.org/e/#{encoded}"


@bp.route("/api/radio/<radio_id>/channels/<int:ch_index>/share")
def api_radio_channel_share(radio_id, ch_index):
    if ch_index < 0 or ch_index > 7:
        return jsonify({"error": "Channel index must be 0–7"}), 400
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    try:
        channels = list(iface.localNode.channels)
        if ch_index >= len(channels):
            return jsonify({"error": "Channel not found"}), 404
        ch = channels[ch_index]
        role = int(getattr(ch, "role", 0))
        if role == 0:
            return jsonify({"error": "Disabled channels cannot be shared"}), 400
        settings = getattr(ch, "settings", None)
        name = (getattr(settings, "name", "") or "") if settings else ""
        psk = bytes(getattr(settings, "psk", b"")) if settings else b""
        with connections_lock:
            radio_name = connections.get(radio_id, {}).get("config", {}).get("name", radio_id)
        details = {
            "network": "Meshtastic",
            "index": ch_index,
            "name": name,
            "role": role,
            "role_label": _mt_channel_role_label(role),
            "psk_set": bool(psk),
            "radio_id": radio_id,
            "radio_name": radio_name,
        }
        uri = _mt_channel_url(iface, ch)
        return jsonify({
            "ok": True,
            "uri": uri,
            "qr_svg": _qr_svg(uri),
            "details": details,
            "json": json.dumps(details, separators=(",", ":"), sort_keys=True),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/config/position", methods=["POST"])
def api_radio_config_position(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    try:
        from meshtastic.protobuf import mesh_pb2, admin_pb2

        lc  = iface.localNode.localConfig
        pos = lc.position
        if "gps_mode" in data:
            try:    pos.gps_mode = int(data["gps_mode"])
            except (TypeError, ValueError): return jsonify({"error": "gps_mode must be a number"}), 400
        if "pos_broadcast_secs" in data:
            try:    pos.position_broadcast_secs = int(data["pos_broadcast_secs"])
            except (TypeError, ValueError): return jsonify({"error": "pos_broadcast_secs must be a number"}), 400
        if "smart_position"     in data:
            try:    pos.position_broadcast_smart_enabled = _as_bool(data["smart_position"])
            except AttributeError: pass
        # NOTE: position_precision field does not exist in current meshtastic protobuf —
        # precision_bits is set on the Position message (admin), not via PositionConfig
        fixed = data.get("fixed_position")
        if fixed is not None:
            pos.fixed_position = bool(fixed)
        iface.localNode.writeConfig("position")

        local_num = getattr(iface.myInfo, "my_node_num", None)
        node_cfg_entry = next((n for n in CONFIG.get("nodes", []) if n["id"] == radio_id), None)
        try:
            precision = int(data["pos_precision"]) if "pos_precision" in data else None
        except (TypeError, ValueError):
            return jsonify({"error": "pos_precision must be a number"}), 400

        if fixed and data.get("lat") is not None and data.get("lon") is not None:
            try:
                lat = float(data["lat"]); lon = float(data["lon"]); alt = int(data.get("alt", 0))
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid coordinates or altitude"}), 400

            # Build position admin message — includes precision_bits so it's actually sent to node
            p = mesh_pb2.Position()
            if lat != 0.0: p.latitude_i  = int(lat * 1e7)
            if lon != 0.0: p.longitude_i = int(lon * 1e7)
            if alt != 0:   p.altitude    = alt
            if precision is not None: p.precision_bits = precision
            try:
                a = admin_pb2.AdminMessage()
                a.set_fixed_position.CopyFrom(p)
                iface.localNode.ensureSessionKey()
                iface.localNode._sendAdmin(a)
            except Exception as e:
                # This used to be swallowed ("best-effort"), so the API reported success
                # while the radio never received the position — and the optimistic
                # in-memory update below then made the UI show a position the device did
                # not have. (Consequence seen in the field: with a fixed position plus
                # gpsMode NOT_PRESENT the firmware never seeds localPosition at boot, so
                # the MQTT map report kept being skipped with "no position available".)
                log.error("[MT] %s: could not send the fixed position to the radio: %r",
                          radio_id, e)
                return jsonify({"error": f"Could not send the position to the radio: {e}"}), 500

            # Update in-memory position immediately
            try:
                if local_num is not None and local_num in iface.nodesByNum:
                    mem_pos = {"latitude": lat, "longitude": lon, "altitude": alt,
                               "latitudeI": int(lat * 1e7), "longitudeI": int(lon * 1e7),
                               "fixedPosition": True}
                    if precision is not None:
                        mem_pos["precisionBits"] = precision
                    iface.nodesByNum[local_num]["position"] = mem_pos
            except Exception as e:
                log.warning("[MT] %s: position saved on the radio but the local copy "
                            "could not be updated: %r", radio_id, e)

            # Cache in connections (in-memory session)
            with connections_lock:
                entry = connections.get(radio_id)
                if entry is not None:
                    entry["fixed_lat"] = lat
                    entry["fixed_lon"] = lon

            # Persist to config.json — survives OM service restarts
            if node_cfg_entry is not None:
                with CONFIG_LOCK:
                    node_cfg_entry["fixed_lat"] = lat
                    node_cfg_entry["fixed_lon"] = lon
                    node_cfg_entry["fixed_alt"] = alt
                    if precision is not None:
                        node_cfg_entry["precision_bits"] = precision
                    save_config()

            node_hex = mt_node_id_from_num(local_num)
            if node_hex:
                remember_fixed_node_position(node_hex, lat, lon, alt, precision)

        elif fixed is False:
            try:    iface.localNode.removeFixedPosition()
            except Exception: pass
            with connections_lock:
                entry = connections.get(radio_id)
                if entry is not None:
                    entry.pop("fixed_lat", None)
                    entry.pop("fixed_lon", None)
            if node_cfg_entry is not None:
                with CONFIG_LOCK:
                    for k in ("fixed_lat", "fixed_lon", "fixed_alt", "precision_bits"):
                        node_cfg_entry.pop(k, None)
                    save_config()
            node_hex = mt_node_id_from_num(local_num)
            if node_hex:
                forget_fixed_node_position(node_hex)

        elif fixed is None and precision is not None:
            # Precision-only change (fixed_position not being toggled, no coord update)
            if node_cfg_entry is not None:
                with CONFIG_LOCK:
                    node_cfg_entry["precision_bits"] = precision
                    save_config()
            try:
                if local_num is not None and local_num in iface.nodesByNum:
                    iface.nodesByNum[local_num].setdefault("position", {})["precisionBits"] = precision
            except Exception as e:
                log.debug("[MT] could not update the in-memory precisionBits: %r", e)

        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/config/power", methods=["POST"])
def api_radio_config_power(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    try:
        pwr = iface.localNode.localConfig.power
        if "power_saving"        in data: pwr.is_power_saving              = _as_bool(data["power_saving"])
        if "shutdown_after_secs" in data: pwr.on_battery_shutdown_after_secs = int(data["shutdown_after_secs"])
        iface.localNode.writeConfig("power")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/config/display", methods=["POST"])
def api_radio_config_display(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    try:
        disp = iface.localNode.localConfig.display
        if "screen_on_secs" in data: disp.screen_on_secs = int(data["screen_on_secs"])
        if "flip_screen"    in data: disp.flip_screen    = _as_bool(data["flip_screen"])
        if "display_units"  in data: disp.units          = int(data["display_units"])
        iface.localNode.writeConfig("display")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/config/telemetry", methods=["POST"])
def api_radio_config_telemetry(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    try:
        tel = iface.localNode.moduleConfig.telemetry
        if "tel_device" in data: tel.device_update_interval      = int(data["tel_device"])
        if "tel_env"    in data: tel.environment_update_interval  = int(data["tel_env"])
        iface.localNode.writeConfig("telemetry")  # writeConfig covers module sections too
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/config/mqtt", methods=["POST"])
def api_radio_config_mqtt(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    try:
        mqtt = iface.localNode.moduleConfig.mqtt
        if "mqtt_enabled"    in data: mqtt.enabled            = _as_bool(data["mqtt_enabled"])
        if "mqtt_address"    in data: mqtt.address            = str(data["mqtt_address"])
        if "mqtt_username"   in data: mqtt.username           = str(data["mqtt_username"])
        if data.get("mqtt_password"):  mqtt.password          = str(data["mqtt_password"])
        if "mqtt_encryption" in data: mqtt.encryption_enabled = _as_bool(data["mqtt_encryption"])
        if "mqtt_json"       in data: mqtt.json_enabled       = _as_bool(data["mqtt_json"])
        if "mqtt_tls"        in data: mqtt.tls_enabled        = _as_bool(data["mqtt_tls"])
        if "mqtt_map"        in data: mqtt.map_reporting_enabled = _as_bool(data["mqtt_map"])
        if "mqtt_map_location" in data:
            mqtt.map_report_settings.should_report_location = _as_bool(data["mqtt_map_location"])
        if data.get("mqtt_map_interval"):
            try:
                secs = int(data["mqtt_map_interval"])
            except (TypeError, ValueError):
                return jsonify({"error": "mqtt_map_interval must be a number"}), 400
            if secs < 3600:
                return jsonify({"error": "Map report interval minimum is 3600 s "
                                         "(1 hour): the firmware's documented minimum."}), 400
            mqtt.map_report_settings.publish_interval_secs = min(secs, 86400)
        if data.get("mqtt_map_precision"):
            try:
                prec = int(data["mqtt_map_precision"])
            except (TypeError, ValueError):
                return jsonify({"error": "mqtt_map_precision must be a number"}), 400
            if not (12 <= prec <= 15):
                return jsonify({"error": "mqtt_map_precision must be 12-15"}), 400
            mqtt.map_report_settings.position_precision = prec
        # Meshtastic's "Root topic" (community servers often require their own,
        # e.g. si/meshnet/slovenia) — it was missing from this form entirely.
        if "mqtt_root"       in data: mqtt.root                 = str(data["mqtt_root"])
        iface.localNode.writeConfig("mqtt")  # writeConfig covers module sections too
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/config/neighbor_info", methods=["POST"])
def api_radio_config_neighbor_info(radio_id):
    """Save the radio's own Neighbor Info module config.

    Verified against the installed meshtastic 2.7.8 library:
      * moduleConfig.neighbor_info is ModuleConfig.NeighborInfoConfig with
        enabled, update_interval (seconds, minimum 14400), transmit_over_lora;
      * Node.writeConfig("neighbor_info") copies it into
        AdminMessage.set_module_config.neighbor_info and sends one admin
        message (node.py:239-240, 257). It is fire-and-forget (onResponse=None
        for the local node), so the response below reads the in-memory state
        back and the UI re-reads /config.
      * firmware AdminModule.cpp:913/915/991-993/1018/1364-1374 saves the module
        config and schedules a reboot (shouldReboot stays true); below the
        14400 s minimum it silently replaces update_interval with the 21600 s
        default. OM refuses the too-low value instead.
    """
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    try:
        ni = iface.localNode.moduleConfig.neighbor_info
    except Exception:
        return jsonify({"error": "Radio did not report its Neighbor Info module config."}), 400

    interval = None
    if "neighbor_info_interval" in data and data.get("neighbor_info_interval") is not None:
        try:
            interval = int(data["neighbor_info_interval"])
        except (TypeError, ValueError):
            return jsonify({"error": "neighbor_info_interval must be a number of seconds"}), 400
        if interval < NEIGHBOR_INFO_MIN_INTERVAL:
            return jsonify({
                "error": "Neighbor Info interval minimum is 14400 s (4 hours): the firmware's minimum."
            }), 400

    # Snapshot so a failed write does not leave OM's in-memory copy ahead of
    # the radio (a later read would then show a value the radio never saved).
    old_enabled = bool(ni.enabled)
    old_transmit = bool(ni.transmit_over_lora)
    old_interval = int(ni.update_interval)
    try:
        if "neighbor_info_enabled" in data:
            ni.enabled = _as_bool(data["neighbor_info_enabled"])
        if "neighbor_info_transmit_lora" in data:
            ni.transmit_over_lora = _as_bool(data["neighbor_info_transmit_lora"])
        if interval is not None:
            ni.update_interval = interval
        iface.localNode.writeConfig("neighbor_info")
    except Exception as e:
        try:
            ni.enabled = old_enabled
            ni.transmit_over_lora = old_transmit
            ni.update_interval = old_interval
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500

    state = get_mt_neighbor_info_config(iface)
    with connections_lock:
        if connections.get(radio_id):
            connections[radio_id]["neighbor_info"] = state
    return jsonify({
        "ok": True,
        "neighbor_info": state,
        "neighbor_info_readable": state["readable"],
        "neighbor_info_enabled": state["enabled"],
        "neighbor_info_interval": state["update_interval"],
        "neighbor_info_transmit_lora": state["transmit_over_lora"],
        "neighbor_info_min_interval": NEIGHBOR_INFO_MIN_INTERVAL,
        "neighbor_info_default_interval": NEIGHBOR_INFO_DEFAULT_INTERVAL,
    })


@bp.route("/api/radio/<radio_id>/config/bluetooth", methods=["POST"])
def api_radio_config_bluetooth(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    if "bt_mode" in data:
        try:
            if int(data["bt_mode"]) not in (0, 1, 2):
                return jsonify({"error": "bt_mode must be 0, 1 or 2"}), 400
        except (TypeError, ValueError):
            return jsonify({"error": "bt_mode must be a number"}), 400
    if "bt_fixed_pin" in data:
        try:
            pin = int(data["bt_fixed_pin"])
        except (TypeError, ValueError):
            return jsonify({"error": "bt_fixed_pin must be a number"}), 400
        if not (0 <= pin <= 999999):
            return jsonify({"error": "bt_fixed_pin must be 0–999999"}), 400
    try:
        bt = iface.localNode.localConfig.bluetooth
        if "bt_enabled"   in data: bt.enabled   = _as_bool(data["bt_enabled"])
        if "bt_mode"      in data: bt.mode       = int(data["bt_mode"])
        if "bt_fixed_pin" in data: bt.fixed_pin  = int(data["bt_fixed_pin"])
        iface.localNode.writeConfig("bluetooth")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/config/network", methods=["POST"])
def api_radio_config_network(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    if "wifi_ssid" in data and len(str(data["wifi_ssid"])) > 32:
        return jsonify({"error": "SSID too long (max 32 characters)"}), 400
    # Keys this radio library cannot set are reported back, never assigned blindly:
    # a stray name used to raise AttributeError and surface as a bare HTTP 500.
    ignored = []
    try:
        net = iface.localNode.localConfig.network
        if "wifi_enabled" in data: net.wifi_enabled  = _as_bool(data["wifi_enabled"])
        if "wifi_ssid"    in data: net.wifi_ssid      = str(data["wifi_ssid"])
        if data.get("wifi_psk"):    net.wifi_psk       = str(data["wifi_psk"])
        # NetworkConfig in the installed library (meshtastic 2.7.10) has no
        # wifi_ap_mode field at all — assigning it raised AttributeError.
        if "wifi_ap_mode" in data:
            ignored.append("wifi_ap_mode")
            log.warning("[MT] network save: wifi_ap_mode is not supported by the installed "
                        "meshtastic library — ignored")
        iface.localNode.writeConfig("network")
        return jsonify({"ok": True, "ignored": ignored})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _decode_mt_channel_url(url):
    """Parse a meshtastic.org/e/ or meshtastic://e/ URL. Returns (name, psk_bytes) or raises ValueError."""
    fragment = None
    if '#' in url:
        fragment = url.split('#', 1)[1].strip()
    elif url.startswith('meshtastic://e/'):
        fragment = url[len('meshtastic://e/'):].strip()
    if not fragment:
        raise ValueError("Could not extract channel data from URL")
    padded = fragment + '=' * (-len(fragment) % 4)
    padded = padded.replace('-', '+').replace('_', '/')
    try:
        raw = base64.b64decode(padded)
        channel_set = apponly_pb2.ChannelSet()
        channel_set.ParseFromString(raw)
    except Exception as e:
        raise ValueError(f"Failed to decode channel data: {e}")
    if not channel_set.settings:
        raise ValueError("No channel settings found in URL")
    s = channel_set.settings[0]
    return s.name or "", bytes(s.psk) if s.psk else b""


@bp.route("/api/parse-channel-url", methods=["POST"])
def api_parse_channel_url():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "No URL provided"}), 400
    try:
        name, psk = _decode_mt_channel_url(url)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({
        "ok": True,
        "name": name,
        "psk_set": bool(psk),
        "psk_b64": base64.b64encode(psk).decode("ascii") if psk else "",
    })


@bp.route("/api/radio/<radio_id>/channels/import", methods=["POST"])
def api_radio_channel_import(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    try:
        ch_index = int(data.get("index", 1))
    except (TypeError, ValueError):
        return jsonify({"error": "index must be a number"}), 400
    if ch_index < 0 or ch_index > 7:
        return jsonify({"error": "Channel index must be 0–7"}), 400
    try:
        name, psk = _decode_mt_channel_url(url)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    try:
        ch = iface.localNode.channels[ch_index]
        ch.role = 1 if ch_index == 0 else 2
        ch.settings.name = name[:11]
        ch.settings.psk  = psk if psk else bytes([1])
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            fut = ex.submit(iface.localNode.writeChannel, ch_index)
            try:
                fut.result(timeout=15)
            except concurrent.futures.TimeoutError:
                return jsonify({"error": "Node did not confirm write (timeout). Channel may still have been saved. Check node channels."}), 504
        return jsonify({"ok": True, "name": name, "index": ch_index, "psk_set": bool(psk)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/channels/<int:ch_index>", methods=["POST"])
def api_radio_channel_set(radio_id, ch_index):
    if ch_index < 0 or ch_index > 7:
        return jsonify({"error": "Channel index must be 0–7"}), 400
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    data = request.get_json(silent=True) or {}
    try:
        role = int(data.get("role", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "role must be a number"}), 400
    name = (data.get("name") or "")
    if len(name) > 11:
        return jsonify({"error": f"Channel name too long ({len(name)} chars, max 11)"}), 400
    psk_type = data.get("psk_type", "keep")   # keep / default / random / custom
    psk_hex  = data.get("psk_hex", "").replace(":", "").replace(" ", "")
    try:
        # If promoting to PRIMARY, demote existing PRIMARY to SECONDARY first
        if role == 1:
            for i, c in enumerate(iface.localNode.channels):
                if i != ch_index and int(getattr(c, "role", 0)) == 1:
                    iface.localNode.channels[i].role = 2
                    iface.localNode.writeChannel(i)

        ch = iface.localNode.channels[ch_index]
        ch.role = role

        if role == 0:   # DISABLED — clear settings
            ch.settings.name = ""
            ch.settings.psk  = b""
        else:
            ch.settings.name = name
            if psk_type == "default":
                ch.settings.psk = bytes([1])        # firmware expands to default Meshtastic key
            elif psk_type == "random":
                ch.settings.psk = os.urandom(32)
            elif psk_type == "custom":
                if not psk_hex:
                    return jsonify({"error": "Custom PSK is empty"}), 400
                try:
                    psk_bytes = bytes.fromhex(psk_hex)
                except ValueError:
                    try:
                        import base64
                        psk_bytes = base64.b64decode(psk_hex, validate=True)
                    except Exception:
                        return jsonify({"error": "Invalid key. Enter as hex or base64"}), 400
                ch.settings.psk = psk_bytes
            # else "keep" — don't touch psk
            if "uplink_enabled" in data:
                ch.settings.uplink_enabled = _as_bool(data["uplink_enabled"])
            if "downlink_enabled" in data:
                ch.settings.downlink_enabled = _as_bool(data["downlink_enabled"])

        iface.localNode.writeChannel(ch_index)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/channels/<int:ch_index>/history", methods=["POST"])
def api_radio_channel_history_clear(radio_id, ch_index):
    if ch_index < 0 or ch_index > 7:
        return jsonify({"error": "Channel index must be 0–7"}), 400
    if not any(n.get("id") == radio_id for n in CONFIG.get("nodes", [])):
        return jsonify({"error": "Radio not found"}), 404
    try:
        removed_db = delete_channel_messages(radio_id, ch_index)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    with chat_lock:
        before = len(chat_messages)
        chat_messages[:] = [
            m for m in chat_messages
            if not (
                m.get("radio_id") == radio_id
                and not m.get("is_dm")
                and int(m.get("channel", 0) or 0) == ch_index
            )
        ]
        removed_mem = before - len(chat_messages)
    push_to_sse({
        "type": "mt_channel_history_cleared",
        "radio_id": radio_id,
        "channel": ch_index,
    })
    return jsonify({"ok": True, "removed_db": removed_db, "removed_mem": removed_mem})


@bp.route("/api/radio/<radio_id>/reboot", methods=["POST"])
def api_radio_reboot(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    try:
        iface.localNode.reboot(secs=5)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/radio/<radio_id>/shutdown", methods=["POST"])
def api_radio_shutdown(radio_id):
    iface = get_iface_by_radio(radio_id)
    if not iface:
        return jsonify({"error": "Radio not connected"}), 503
    try:
        iface.localNode.shutdown(secs=5)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
