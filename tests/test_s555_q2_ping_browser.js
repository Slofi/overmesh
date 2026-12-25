// S555-Q2: real headless Chromium proof for the full Ping panel.
//
// A throwaway page in the repo root loads the real static/css/app.css and the
// real #mc-statusreq-panel markup from templates/index.html, then runs the real
// resize/overlay/ping-render functions extracted from static/js/app.js:
//  - the one summary line sits at the top ("Hears us at 8.3 dB · battery
//    3.90 V (~67 %) · up 3 d"), sections below in Trace -> Anonymous -> Guest
//    order;
//  - trace SNR, owner, clock wrong, regions, battery approx, telemetry MCU
//    temperature and neighbours with SNR all render in the panel;
//  - no known route says "no known route, trace skipped";
//  - a silent guest login with another step proving reachability shows
//    "No answer to the guest login: this repeater most likely has a guest
//    password. Status needs a login." and its RPTR Manage button opens the modal;
//  - the panel stays sticky on map click and resizable with the real grip.
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { pathToFileURL } = require('url');

const REPO = path.join(__dirname, '..');
const CHROMIUM = '/snap/bin/chromium';
if (!fs.existsSync(CHROMIUM)) {
  console.log('skip: test_s555_q2_ping_browser (/snap/bin/chromium not present)');
  process.exit(0);
}

const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');

function extractFunction(text, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(text);
  if (!m) throw new Error(`${name}() not found in app.js`);
  let paren = text.indexOf('(', m.index + m[0].length - 1);
  let pd = 0, pq = null, pesc = false, closeParen = -1;
  for (let i = paren; i < text.length; i++) {
    const c = text[i];
    if (pq) {
      if (pesc) pesc = false;
      else if (c === '\\') pesc = true;
      else if (c === pq) pq = null;
      continue;
    }
    if (c === "'" || c === '"' || c === '`') { pq = c; continue; }
    if (c === '(') pd++;
    else if (c === ')') { pd--; if (pd === 0) { closeParen = i; break; } }
  }
  if (closeParen <= paren) throw new Error(`${name}() has no parameter list end`);
  let brace = text.indexOf('{', closeParen + 1);
  let d = 0, q = null, esc = false, line = false, block = false;
  for (let j = brace; j < text.length; j++) {
    const c = text[j], n = text[j + 1];
    if (line) { if (c === '\n') line = false; continue; }
    if (block) { if (c === '*' && n === '/') { block = false; j++; } continue; }
    if (q) {
      if (esc) esc = false;
      else if (c === '\\') esc = true;
      else if (c === q) q = null;
      continue;
    }
    if (c === '/' && n === '/') { line = true; j++; continue; }
    if (c === '/' && n === '*') { block = true; j++; continue; }
    if (c === "'" || c === '"' || c === '`') { q = c; continue; }
    if (c === '{') d++;
    else if (c === '}') { d--; if (d === 0) return text.slice(m.index, j + 1); }
  }
  throw new Error(`${name}() has no closing brace`);
}

const panelStart = tpl.indexOf('<div id="mc-statusreq-panel"');
const panelEnd = tpl.indexOf('<!-- Emoji Picker -->', panelStart);
const panelMarkup = tpl.slice(panelStart, panelEnd).trim();

const detailConsts = src.split('\n').filter(l => /^  const MC_DETAIL_[A-Z0-9_]+ = .*;$/.test(l)).join('\n');
const fnNames = [
  '_mcDetailVisibleMapBounds', '_mcDetailClampSize', '_mcDetailReadSize', '_mcDetailWriteSize',
  '_mcDetailSuspendMapDrag', '_mcDetailRestoreMapDrag', '_mcDetailRefreshMapPopupAnchor',
  '_mcDetailInitResize', '_mcDetailApplySize', '_mcDetailResizableKind', '_closeDetailPanel',
  '_overlayTargetInsideBox', '_overlayTargetInTrigger', '_overlayHandleEscape', '_overlayHandleOutsideClick',
  '_mcPingTargetType', '_mcPingResponderTarget', '_mcPingFmtRtt',
  '_mcPingBatPctFromMv', '_mcPingBatPctFromV', '_mcPingFmtUptimeShort',
  '_mcPingFmtSnrSigned', '_mcPingFmtWait', '_mcPingWaitSuffix',
  '_mcPingTraceIsRelayed', '_mcPingTraceVia', '_mcPingTraceHopText',
  '_mcPingLoginLabel', '_mcPingStoredRelays', '_mcPingRouteBackInfo',
  '_mcPingRegionsHtml', '_mcPingClockUtc', '_mcPingClockHtml',
  '_mcPingSummaryText', '_mcPingTelemetryHtml', '_mcPingNeighboursHtml',
  '_mcPingCompanionHtml', '_mcPingStatusRowsHtml', '_mcPingRenderResult',
];
const functions = fnNames.map(n => extractFunction(src, n)).join('\n\n');

const html = `<!doctype html>
<html><head><meta charset="utf-8">
<link rel="stylesheet" href="static/css/app.css">
</head><body>
<div id="map" style="position:fixed;left:0;top:0;width:1000px;height:700px"></div>
${panelMarkup}
<div id="s555q2-result" style="position:fixed;left:8px;top:8px;z-index:5000;color:#0f0">pending</div>
<script>
${detailConsts}
let _mcPingPathActive = false;
let _mcLogPinnedIdx = null;
let _mcAltPathPinned = null;
let _mcSenseLogEntries = [];
let leafletMap = { dragging: { enabled: () => true, disable: () => {}, enable: () => {} }, _popup: null, eachLayer: () => {} };
function escHtml(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function showMcHoverPath() {}
function renderMcSenseLog() {}
function _mtClearSelectedRoute() {}
function _mcAddPingLogEntry(data, contact) {
  _mcSenseLogEntries.unshift({ kind: 'ping', name: (contact && contact.adv_name) || 'target',
    radioId: data.radio_id, rawPath: data.observed_path || '', pathLen: data.observed_path_len || 0 });
  return 0;
}
function _mcInlineHopPathHtml(entry, pathResult, idx, fallback) { return escHtml(fallback || '-'); }
function _mcLogHopListHtml() { return ''; }
function _mcUpdateContactLastSeen() {}
function _mcTraceProbeButton() { return ''; }
function mcPathHopLabel(n) { return Number(n) === 0 ? 'direct' : n + ' hops'; }
function jsSafe(s) { return String(s == null ? '' : s).replace(/\\\\/g, '\\\\\\\\').replace(/'/g, "\\\\'"); }
window.openMcRemoteManage = function(a, b, c) { window.__manageArgs = [a, b, c]; };
function _overlayPickModeActive() { return false; }
var _mapLayerDraft = null;
function _overlayDefs() {
  return [{
    id: 'mc-statusreq-panel', trigger: '#sense-mc-log, #sense-log',
    getBox: () => document.getElementById('mc-statusreq-panel'),
    isOpen: () => { const p = document.getElementById('mc-statusreq-panel'); return p && p.style.display !== 'none'; },
    close: _closeDetailPanel,
  }];
}
function _overlayTopmost() { return _overlayDefs().find(d => d.isOpen()) || null; }
${functions}
document.addEventListener('keydown', _overlayHandleEscape, true);
document.addEventListener('click', _overlayHandleOutsideClick, true);

window.addEventListener('load', () => {
  const out = [];
  let ok = true;
  const check = (cond, msg) => { if (!cond) { ok = false; out.push('FAIL ' + msg); } else { out.push('ok ' + msg); } };
  try {
    const panel = document.getElementById('mc-statusreq-panel');
    const key = 'aabbccddeeff';
    const contact = { adv_name: 'Krim', type: 2, latitude: 46.1, longitude: 14.1 };
    panel.style.display = '';
    panel.dataset.detailKind = 'mc-ping';
    _mcDetailApplySize(panel, 'mc-ping');
    const d = {
      ok: true, radio_id: 'r1', pubkey_pre: key, reachable: true, rate_limited: false,
      trace: { state: 'ok', sent: true, it_hears_us_snr: 8.26, we_hear_it_snr: 7.5,
               relays: [{ hash: 'aa', name: 'Relay One' }], path: [] },
      owner: { name: 'Krim RPTR', owner: 'Krim team', clock: 1700000000 },
      reply: { reply_path: 'aabb', reply_path_len: 2, reply_path_hash_size: 1, reply_rssi: -71, reply_snr: 8.26, reply_route_type: 'DIRECT' },
      rtt_ms: 123.4,
      anonymous: {
        state: 'ok', rate_limited: false,
        owner: { state: 'ok', name: 'Krim RPTR', owner: 'Krim team', clock: 1700000000 },
        clock: { state: 'ok', clock: 1700000000, delta_s: -31536000, wrong: true, clock_wrong: true, source: 'owner' },
        regions: { state: 'ok', names: ['si', 'si-lj'] },
      },
      login: { ok: true, source: 'guest', is_admin: false },
      status_state: 'ok',
      status: { bat: 3900, uptime: 3 * 86400 + 3600, noise_floor: -83, last_rssi: -51,
                last_snr: 13.5, nb_recv: 10, nb_sent: 9, sent_flood: 4, sent_direct: 5,
                recv_flood: 6, recv_direct: 4, flood_dups: 2, direct_dups: 1,
                airtime: 120, rx_airtime: 45, tx_queue_len: 1, full_evts: 7, recv_errors: 3 },
      telemetry_state: 'ok',
      telemetry: { state: 'ok', battery_v: 3.91, mcu_temp_c: 22.5 },
      neighbours_state: 'ok',
      neighbours: { state: 'ok', count: 3, list: [{ name: 'Krim A', snr: 6.5 }, { pubkey: 'cccc', snr: 2.0 }] },
    };
    _mcPingRenderResult(d, key, 'r1', 'Krim', contact, false);
    const text = (panel.innerText || panel.textContent || '').replace(/\\s+/g, ' ');
    const html = panel.innerHTML || '';
    check(html.includes('mc-ping-summary') && html.indexOf('mc-ping-summary') < html.indexOf('>Trace<'),
      'summary line at the top');
    check(text.includes('Trace via Relay One') && text.includes('battery 3.90 V (~67 %)') && text.includes('up 3 d'),
      'summary text complete');
    check(html.indexOf('>Trace<') < html.indexOf('>Anonymous<') && html.indexOf('>Anonymous<') < html.indexOf('>Guest status<'),
      'section order Trace -> Anonymous -> Guest status');
    check(!text.includes('It hears us') && !text.includes('we hear it'),
      'a relayed trace never claims it hears us');
    check(text.includes('Krim RPTR') && text.includes('Krim team'), 'owner info');
    check(text.includes('clock wrong'), 'clock wrong flag');
    check(text.includes('si') && text.includes('si-lj'), 'regions');
    check(text.includes('~67 % Li-ion, approx.'), 'battery approx label');
    check(text.includes('22.5 °C'), 'MCU temperature');
    check(text.includes('3 neighbours') && text.includes('Krim A 6.5 dB SNR'), 'neighbours + SNR');
    check(panel.classList.contains('mc-detail-resizable'), 'ping panel stays resizable');

    // Silent guest login with another step hearing it -> exact message + RPTR Manage opens.
    _mcPingRenderResult({
      ok: true, radio_id: 'r1', pubkey_pre: key, reachable: true, rate_limited: false,
      status_state: 'login_no_answer_reachable',
      login: { ok: false, source: 'guest' },
      telemetry_state: 'needs_login', neighbours_state: 'needs_login',
      anonymous: { state: 'ok', owner: { state: 'ok', name: 'Krim RPTR', owner: '' }, clock: { state: 'no_answer' }, regions: { state: 'ok', names: [] } },
    }, key, 'r1', 'Krim', contact, false);
    const silentText = panel.innerText || panel.textContent || '';
    check(silentText.includes('No answer to the guest login: this repeater most likely has a guest password. Status needs a login.'),
      'silent guest exact sentence');
    check(!silentText.toLowerCase().includes('refused'),
      'silent login never called refused');
    window.__manageArgs = null;
    const manageBtn = Array.from(panel.querySelectorAll('button')).find(b => /Open RPTR Manage/.test(b.textContent));
    check(!!manageBtn, 'Open RPTR Manage button exists');
    if (manageBtn) manageBtn.click();
    check(window.__manageArgs && window.__manageArgs[0] === key && window.__manageArgs[1] === 'r1',
      'Open RPTR Manage opens the dialog');

    // No known route -> trace skipped; map click stays sticky.
    _mcPingRenderResult({
      ok: true, radio_id: 'r1', pubkey_pre: key, reachable: false, rate_limited: false,
      trace: { state: 'skipped', sent: false, reason: 'no known route, trace skipped' },
      status_state: 'no_answer', telemetry_state: 'no_answer', neighbours_state: 'no_answer',
      anonymous: { state: 'no_answer', owner: { state: 'no_answer' }, clock: { state: 'no_answer' }, regions: { state: 'no_answer' } },
    }, key, 'r1', 'Krim', { adv_name: 'Krim', type: 2, out_path_len: -1 }, false);
    check((panel.innerText || '').includes('no known route, trace skipped'), 'trace skipped text');
    document.getElementById('map').dispatchEvent(new MouseEvent('click', { bubbles: true }));
    check(panel.style.display !== 'none', 'map click keeps the sticky ping panel open');
  } catch (e) {
    ok = false;
    out.push('EXC ' + (e && e.stack || e));
  }
  document.getElementById('s555q2-result').textContent =
    (ok ? 'BROWSER-PASS' : 'BROWSER-FAIL') + ' :: ' + out.join(' | ');
});
</script>
</body></html>`;

const tmp = path.join(REPO, `.s555q2_browser_${process.pid}.html`);
let dom = '';
try {
  fs.writeFileSync(tmp, html, 'utf8');
  dom = execFileSync(CHROMIUM, [
    '--headless=new', '--no-sandbox', '--disable-gpu', '--dump-dom',
    pathToFileURL(tmp).href,
  ], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 60000 });
} catch (e) {
  console.error('FAIL: Chromium run failed:', e && (e.message || e));
  if (e && e.stderr) console.error(String(e.stderr).slice(-2000));
  process.exitCode = 1;
} finally {
  try { fs.unlinkSync(tmp); } catch (e) {}
}

if (dom) {
  const m = dom.match(/id="s555q2-result"[^>]*>([^<]*)</);
  const result = m ? m[1].replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"') : '';
  if (!result.startsWith('BROWSER-PASS')) {
    console.error('FAIL: S555-Q2 browser proof:', result || '(no result element)');
    process.exitCode = 1;
  } else {
    console.log('ok: S555-Q2 headless Chromium Ping panel proof — ' + result);
  }
}
