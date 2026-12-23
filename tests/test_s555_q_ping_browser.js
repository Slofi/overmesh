// S555-Q: real headless Chromium proof for the Ping panel UI.
//
// A throwaway page in the repo root loads the real static/css/app.css and the
// real #mc-statusreq-panel markup from templates/index.html, then runs the real
// resize/overlay/ping-render functions extracted from static/js/app.js:
//  - reachable ping result renders Reachable + owner + RTT + SNRs + route back;
//  - Ping mode gets the resizable grip, applies the stored size, and a real
//    PointerEvent drag on the grip changes the rendered size and stores it;
//  - a click on #map does NOT close the sticky ping panel; X and Escape DO;
//  - the needs-login state renders "Status needs a login" and its button opens
//    RPTR Manage for that repeater;
//  - a companion result explains that companions do not answer.
//
// Chromium is optional on non-test hosts: if /snap/bin/chromium is missing the
// test prints a skip line (the JS/Node tests still cover the same logic).
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { pathToFileURL } = require('url');

const REPO = path.join(__dirname, '..');
const CHROMIUM = '/snap/bin/chromium';
if (!fs.existsSync(CHROMIUM)) {
  console.log('skip: test_s555_q_ping_browser (/snap/bin/chromium not present)');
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
<div id="s555q-result" style="position:fixed;left:8px;top:8px;z-index:5000;color:#0f0">pending</div>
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
      owner: { name: 'Krim RPTR', owner: 'Krim team' }, rtt_ms: 123.4,
      reply: { reply_path: 'aabb', reply_path_len: 2, reply_path_hash_size: 1, reply_rssi: -71, reply_snr: 8.25, reply_route_type: 'DIRECT' },
      request: { out_path: 'aa', out_path_len: 1, direct: true, flood: false },
      status_state: 'ok', status: { bat: 4100, uptime: 3660, noise_floor: -83, last_rssi: -51, last_snr: 13.5, nb_recv: 10 },
      login: { ok: true, source: 'saved', is_admin: true },
    };
    _mcPingRenderResult(d, key, 'r1', 'Krim', contact, false);
    const text = panel.innerText || panel.textContent || '';
    check(text.includes('Reachable'), 'Reachable rendered');
    check(text.includes('Krim RPTR') && text.includes('Krim team'), 'repeater name and owner rendered');
    check(text.includes('123 ms'), 'round-trip rendered');
    check(text.includes('8.3 dB') && text.includes('-71 dBm'), 'reply SNR/RSSI rendered');
    check(text.includes('aabb'), 'route back rendered');
    check(text.includes('4.10 V'), 'status rendered');
    check(panel.classList.contains('mc-detail-resizable'), 'ping panel has resizable class');

    const grip = document.getElementById('mc-detail-resize-handle');
    const gs = getComputedStyle(grip);
    check(gs.display !== 'none', 'resize grip visible in Ping mode');
    check(gs.position === 'absolute', 'grip positioned absolute');

    // Same stored size as mc-log/mt-sense.
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 520, h: 340 }));
    _mcDetailApplySize(panel, 'mc-ping');
    let rect = panel.getBoundingClientRect();
    check(Math.abs(rect.width - 520) <= 2 && Math.abs(rect.height - 340) <= 2,
      'ping panel applies the shared stored size (got ' + Math.round(rect.width) + 'x' + Math.round(rect.height) + ')');

    // Real pointer drag on the grip.
    const gr = grip.getBoundingClientRect();
    const sx = gr.left + gr.width - 8, sy = gr.top + gr.height - 8;
    grip.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 7, button: 0, clientX: sx, clientY: sy, bubbles: true }));
    grip.dispatchEvent(new PointerEvent('pointermove', { pointerId: 7, button: 0, clientX: sx + 36, clientY: sy + 24, bubbles: true }));
    grip.dispatchEvent(new PointerEvent('pointerup', { pointerId: 7, button: 0, clientX: sx + 36, clientY: sy + 24, bubbles: true }));
    rect = panel.getBoundingClientRect();
    check(Math.abs(rect.width - 556) <= 3 && Math.abs(rect.height - 364) <= 3,
      'pointer drag resizes the ping panel (got ' + Math.round(rect.width) + 'x' + Math.round(rect.height) + ')');
    const stored = JSON.parse(localStorage.getItem('mcDetailPanelSize') || '{}');
    check(Math.abs(stored.w - rect.width) <= 3 && Math.abs(stored.h - rect.height) <= 3,
      'pointer drag stores the new size in localStorage');

    // Map click must not close the sticky ping panel.
    document.getElementById('map').dispatchEvent(new MouseEvent('click', { bubbles: true }));
    check(panel.style.display !== 'none', 'map click keeps the sticky ping panel open');

    // Needs-login state + RPTR Manage button.
    window.__manageArgs = null;
    _mcPingRenderResult({
      ok: true, radio_id: 'r1', pubkey_pre: key, reachable: true, rtt_ms: 90,
      owner: { name: 'Krim RPTR', owner: '' },
      reply: { reply_path: '', reply_path_len: 0, reply_rssi: -60, reply_snr: 5 },
      status_state: 'login_no_answer_reachable',
      login: { ok: false, source: 'guest' },
    }, key, 'r1', 'Krim', contact, false);
    check((panel.innerText || '').includes('No answer to the guest login: this repeater most likely has a guest password. Status needs a login.'),
      'silent guest login exact wording rendered');
    const manageBtn = Array.from(panel.querySelectorAll('button')).find(b => /Open RPTR Manage/.test(b.textContent));
    check(!!manageBtn, 'Open RPTR Manage button exists');
    if (manageBtn) manageBtn.click();
    check(window.__manageArgs && window.__manageArgs[0] === key && window.__manageArgs[1] === 'r1',
      'Open RPTR Manage opens the dialog for this repeater');

    // X closes.
    const closeBtn = panel.querySelector('.surface-close');
    if (closeBtn) closeBtn.click();
    check(panel.style.display === 'none', 'X closes the ping panel');

    // Esc closes.
    _mcDetailApplySize(panel, 'mc-ping');
    panel.style.display = '';
    panel.dataset.detailKind = 'mc-ping';
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    check(panel.style.display === 'none', 'Escape closes the ping panel');

    // Companion result is honest.
    _mcPingRenderResult({ companion: true, status_state: 'unsupported' }, key, 'r1', 'Chatty', { type: 1 }, false);
    check((panel.innerText || '').includes('do not answer'), 'companion explanation rendered');
  } catch (e) {
    ok = false;
    out.push('EXC ' + (e && e.stack || e));
  }
  document.getElementById('s555q-result').textContent =
    (ok ? 'BROWSER-PASS' : 'BROWSER-FAIL') + ' :: ' + out.join(' | ');
});
</script>
</body></html>`;

const tmp = path.join(REPO, `.s555q_browser_${process.pid}.html`);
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
  const m = dom.match(/id="s555q-result"[^>]*>([^<]*)</);
  const result = m ? m[1].replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"') : '';
  if (!result.startsWith('BROWSER-PASS')) {
    console.error('FAIL: S555-Q browser proof:', result || '(no result element)');
    process.exitCode = 1;
  } else {
    console.log('ok: S555-Q headless Chromium Ping panel proof — ' + result);
  }
}
