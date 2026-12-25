#!/usr/bin/env bash
set -euo pipefail

# Run against THIS checkout, wherever it lives: derive the repo root from the
# script's own location instead of a hard-coded path (that made the runner test
# the live install no matter where it was launched from, and broke on hosts
# whose checkout is elsewhere, e.g. gandalf's /home/gandalf/overmesh).
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Prefer the repo's own venv (meshtastic and the app deps live there); fall back
# to system python3 so the runner still works without a venv.
if [ -x ./venv/bin/python ]; then
  PY=./venv/bin/python
else
  PY=python3
fi
"$PY" -m unittest discover -s tests -p 'test_*.py'
node tests/test_mc_path_template.js
node tests/test_mc_path_viterbi.js
node tests/test_mc_cleanup_favourites.js
node tests/test_update_notice.js
node tests/test_waypoint_dialog.js
node tests/test_message_notif_layout.js
node tests/test_mc_scan_results_ui.js
node tests/test_map_keys_ui.js
node tests/test_net_choice_ui.js
node tests/test_net_pill_dots.js
node tests/test_sense_map_load_order.js
node tests/test_tile_download_reason.js
node tests/test_shared_layer_zoom.js
node tests/test_pip_traces.js
node tests/test_pip_layer.js
node tests/test_pip_own_position.js
node tests/test_pip_resize_touch.js
node tests/test_rx_direct_sender.js
node tests/test_rx_relayed_sender.js
node tests/test_map_tile_seams.js
node tests/test_mc_path_warn_mark.js
node tests/test_mc_advert_heard_path.js
node tests/test_sense_traces_default_on.js
node tests/test_mc_trace_speed.js
node tests/test_mc_rx_obs_live.js
node tests/test_mc_rx_msg_wait.js
node tests/test_mc_scope_none_ui.js
node tests/test_om_position_source.js
node tests/test_gps_share_dialog.js
node tests/test_settings_layout.js
node tests/test_mc_alt_paths.js
node tests/test_mc_alt_select_persist.js
node tests/test_mc_dm_path_bar.js
node tests/test_mc_alt_copy_fallback.js
node tests/test_mt_sense_log_keeps_history.js
node tests/test_mc_activity_channel.js
node tests/test_mc_path_star_style.js
node tests/test_mc_event_path_gap.js
node tests/test_mc_alt_pin_sweep.js
node tests/test_mc_hop_title_cost.js
node tests/test_mc_route_picker.js
node tests/test_mc_rptr_status.js
node tests/test_mc_heat_points.js
node tests/test_mc_passive_intel.js
node tests/test_chat_resync.js
node tests/test_chat_scroll_bottom.js
node tests/test_chat_wake_feed.js
node tests/test_mc_bot_reply_once.js
node tests/test_mc_hop_popover.js
node tests/test_hop_click_jump.js
node tests/test_polar_grid_extra_lines.js
node tests/test_popup_style_consistency.js
node tests/test_confirm_dialog.js
node tests/test_om_x2.js
node tests/test_om_x3.js
node tests/test_om_x4.js
node tests/test_s543_om_y.js
node tests/test_s543_om_z.js
node tests/test_s543_om_c.js
node tests/test_s543_om_d.js
node tests/test_s543_om_e.js
node tests/test_s543_om_f.js
node tests/test_s543_om_k.js
node tests/test_s543_om_g.js
node tests/test_s543_om_l.js
node tests/test_s543_om_m.js
node tests/test_s543_om_n.js
node tests/test_s543_om_q.js
node tests/test_s543_om_t.js
node tests/test_s543_om_mt1.js
node tests/test_s543_om_mt2.js
node tests/test_s543_om_mt3.js
node tests/test_s543_om_info.js
node tests/test_chat_position_links.js
node tests/test_om_loc2_shared_position.js
node tests/test_s555_activity_path_sticky.js
node tests/test_s555_q_details_label.js
node tests/test_s555_q_ping_ui.js
node tests/test_s555_q_ping_browser.js
node tests/test_s555_q2_ping_ui.js
node tests/test_s555_q2_ping_browser.js
node tests/test_s555_r_lite_ping.js
node tests/test_s555_r_ping_ui.js
node tests/test_s555_r2_ping_ui.js
node tests/test_s555_s_ping_inflight_ui.js
node tests/test_s555_t_ping_not_sent.js
node tests/test_s555_t2_ping_page_sticky.js
node tests/test_s555_t3_resize_refit_browser.js
node tests/test_s555_t5_ping_panel.js
node tests/test_s556_u_ping_password_ui.js
node tests/test_s556_u_lite_ping_password.js
node tests/test_s556_v_ping_ui.js

# JS lint (no-undef) — the only check that sees client-side ReferenceErrors,
# which never reach the server journal. It MUST run with the repo as the base
# path: run from anywhere else and the browser files resolve outside the
# config's tree, eslint answers "File ignored", and a clean result checks
# nothing (that is how a three-month ReferenceError sat in lite.js unnoticed).
# The binary is a dev dependency — restore it with `npm ci` in the repo root.
if [ ! -x ./node_modules/.bin/eslint ]; then
  echo "lint: ./node_modules/.bin/eslint not found — run 'npm ci' in the repo root" >&2
  exit 1
fi
./node_modules/.bin/eslint --config eslint.config.mjs static/js/chat-text.js static/js/app.js static/js/lite.js
echo "ok: eslint no-undef clean (static/js/chat-text.js + static/js/app.js + static/js/lite.js)"
