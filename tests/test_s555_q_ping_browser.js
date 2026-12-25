// S555-Q: real headless Chromium proof for the Ping panel UI.
//
// A throwaway page in the repo root loads the real static/css/app.css and the
// real #mc-statusreq-panel markup from templates/index.html, then runs the real
// resize/overlay/ping-render functions extracted from static/js/app.js:
//  - reachable ping result renders Reachable + owner + RTT + SNRs + route back;
//  - Ping mode gets the resizable TOP-LEFT grip (44x44, nwse-resize, title/X
//    clear of it), applies the stored size, and a real PointerEvent drag
//    UP-LEFT grows the panel while the bottom-right anchor stays put; the new
//    size is stored, and the body content re-fits at 240x150 and at 820x620
//    (no horizontal overflow, long names/paths wrap, no clipped ellipsis);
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
    check(text.includes('stored route (hops not visible in a direct reply)'), 'route back rendered');
    check(text.includes('4.10 V'), 'status rendered');
    check(panel.classList.contains('mc-detail-resizable'), 'ping panel has resizable class');

    const grip = document.getElementById('mc-detail-resize-handle');
    const body = document.getElementById('mc-statusreq-body');
    const titleEl = document.getElementById('mc-statusreq-title');
    const closeBtn = panel.querySelector('.surface-close');
    const gs = getComputedStyle(grip);
    check(gs.display !== 'none', 'resize grip visible in Ping mode');
    check(gs.position === 'absolute', 'grip positioned absolute');
    check(gs.cursor === 'nwse-resize', 'grip shows nwse-resize cursor (' + gs.cursor + ')');

    // Same stored size as mc-log/mt-sense.
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 520, h: 340 }));
    _mcDetailApplySize(panel, 'mc-ping');
    _mcPingRenderResult(d, key, 'r1', 'Krim', contact, false);
    let rect = panel.getBoundingClientRect();
    check(Math.abs(rect.width - 520) <= 2 && Math.abs(rect.height - 340) <= 2,
      'ping panel applies the shared stored size (got ' + Math.round(rect.width) + 'x' + Math.round(rect.height) + ')');

    // Grip is in the TOP-LEFT corner (not bottom-right), 44x44, and does not
    // cover the title or the X (which is top-right).
    let gr = grip.getBoundingClientRect();
    check(Math.abs(gr.left - rect.left) <= 2 && Math.abs(gr.top - rect.top) <= 2,
      'grip sits at the panel top-left corner (grip ' + Math.round(gr.left) + ',' + Math.round(gr.top) + ' vs panel ' + Math.round(rect.left) + ',' + Math.round(rect.top) + ')');
    check(gr.right <= rect.left + 50 && gr.bottom <= rect.top + 50,
      'grip is not in the old bottom-right corner');
    check(Math.abs(gr.width - 44) <= 1 && Math.abs(gr.height - 44) <= 1,
      'grip keeps the 44x44 finger target (got ' + Math.round(gr.width) + 'x' + Math.round(gr.height) + ')');
    const titleRect = titleEl.getBoundingClientRect();
    check(titleRect.left >= gr.right - 1,
      'grip does not cover the title (title starts at ' + Math.round(titleRect.left) + ', grip ends ' + Math.round(gr.right) + ')');
    const closeRect = closeBtn.getBoundingClientRect();
    check(closeRect.top >= rect.top - 1 && closeRect.right <= rect.right + 1 && closeRect.left > gr.right,
      'X stays clear at the top-right');

    // Real pointer drag UP-LEFT on the grip grows the ping panel; the
    // bottom-right anchor edge stays put.
    const beforeDrag = { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom };
    const sx = gr.left + gr.width / 2, sy = gr.top + gr.height / 2;
    grip.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 7, button: 0, clientX: sx, clientY: sy, bubbles: true }));
    grip.dispatchEvent(new PointerEvent('pointermove', { pointerId: 7, button: 0, clientX: sx - 36, clientY: sy - 24, bubbles: true }));
    grip.dispatchEvent(new PointerEvent('pointerup', { pointerId: 7, button: 0, clientX: sx - 36, clientY: sy - 24, bubbles: true }));
    rect = panel.getBoundingClientRect();
    check(Math.abs(rect.width - 556) <= 3 && Math.abs(rect.height - 364) <= 3,
      'drag up-left grows the ping panel (got ' + Math.round(rect.width) + 'x' + Math.round(rect.height) + ')');
    check(Math.abs(rect.right - beforeDrag.right) <= 1 && Math.abs(rect.bottom - beforeDrag.bottom) <= 1,
      'bottom-right anchor edge unchanged on drag (right ' + Math.round(rect.right) + '/' + Math.round(beforeDrag.right) + ', bottom ' + Math.round(rect.bottom) + '/' + Math.round(beforeDrag.bottom) + ')');
    check(rect.left < beforeDrag.left - 20 && rect.top < beforeDrag.top - 10,
      'grip drag grew the panel up/left');
    const stored = JSON.parse(localStorage.getItem('mcDetailPanelSize') || '{}');
    check(Math.abs(stored.w - rect.width) <= 3 && Math.abs(stored.h - rect.height) <= 3,
      'pointer drag stores the new size in localStorage');

    // Re-fit proof at the minimum (240x150) and a large size (820x620) with
    // long unbroken node names/paths in every ping section.
    const longTok = 'REPEATER_WITH_A_VERY_LONG_UNBROKEN_NAME_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ';
    const dLong = Object.assign({}, d, {
      summary: 'Reachable · ' + longTok + ' · ' + longTok,
      trace: { state: 'ok', sent: true, it_hears_us_snr: 8.26, we_hear_it_snr: 7.5,
               relays: [{ hash: 'aa', name: longTok }, { hash: 'bb', name: longTok }], path: [] },
      anonymous: {
        state: 'ok', rate_limited: false,
        owner: { state: 'ok', name: longTok, owner: longTok, clock: 1700000000 },
        clock: { state: 'ok', clock: 1700000000, delta_s: -31536000, wrong: true, clock_wrong: true },
        regions: { state: 'ok', names: [longTok, 'si-lj'] },
      },
      reply: { reply_path: longTok, reply_path_len: 6, reply_path_hash_size: 1, reply_rssi: -71, reply_snr: 8.25, reply_route_type: 'DIRECT' },
      status: { bat: 3900, uptime: 3 * 86400 + 3600, noise_floor: -83, last_rssi: -51, last_snr: 13.5,
                nb_recv: 10, nb_sent: 9, sent_flood: 4, sent_direct: 5, recv_flood: 6, recv_direct: 4,
                flood_dups: 2, direct_dups: 1, airtime: 120, rx_airtime: 45, tx_queue_len: 1, full_evts: 7, recv_errors: 3 },
      telemetry_state: 'ok', telemetry: { state: 'ok', battery_v: 3.91, mcu_temp_c: 22.5 },
      neighbours_state: 'ok', neighbours: { state: 'ok', count: 1, list: [{ name: longTok, snr: 6.5 }] },
    });
    function fitCheck(where, expectBodyFill) {
      const pr = panel.getBoundingClientRect(), br = body.getBoundingClientRect();
      check(body.scrollWidth <= body.clientWidth + 1,
        where + ': body scrollWidth <= clientWidth (' + body.scrollWidth + ' <= ' + body.clientWidth + ')');
      let rightOver = 0, clipped = 0;
      for (const el of body.querySelectorAll('*')) {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) rightOver = Math.max(rightOver, r.right - br.right);
        const cs = getComputedStyle(el);
        if ((cs.overflowX === 'hidden' || cs.overflowY === 'hidden' || cs.textOverflow === 'ellipsis')
            && (el.scrollWidth > el.clientWidth + 1 || (cs.overflowY === 'hidden' && el.scrollHeight > el.clientHeight + 1))) {
          clipped++;
        }
      }
      check(rightOver <= 1.5, where + ': no element wider than the body (worst right overflow ' + rightOver.toFixed(2) + ')');
      check(clipped === 0, where + ': no element clipped by overflow:hidden/ellipsis (' + clipped + ')');
      check(pr.bottom - br.bottom <= 15 && br.height > 35,
        where + ': body fills the panel height (panel ' + Math.round(pr.height) + ', body ' + Math.round(br.height) + ', bottom gap ' + Math.round(pr.bottom - br.bottom) + ')');
      if (expectBodyFill) {
        check(br.height >= pr.height - 80,
          where + ': body fills the large panel height (body ' + Math.round(br.height) + ' of ' + Math.round(pr.height) + ')');
        check(body.scrollHeight > body.clientHeight
          ? getComputedStyle(body).overflowY === 'auto'
          : true,
          where + ': vertical scroll only because the long content is genuinely taller (sh/ch ' + body.scrollHeight + '/' + body.clientHeight + ')');
      }
      const sum = body.querySelector('.mc-ping-summary');
      if (sum) {
        const sr = sum.getBoundingClientRect();
        check(sum.scrollWidth <= sum.clientWidth + 1 && sr.height > 18,
          where + ': long summary wraps instead of overflowing (height ' + Math.round(sr.height) + ', scrollWidth ' + sum.scrollWidth + '/' + sum.clientWidth + ')');
      }
      const firstTd = body.querySelector('td');
      if (firstTd) {
        check(getComputedStyle(firstTd).whiteSpace === 'normal',
          where + ': table cells no longer force nowrap');
      }
      check(getComputedStyle(body).overflowY === 'auto' && getComputedStyle(body).overflowX === 'auto',
        where + ': body scrolls only its own overflow (overflow auto)');
      out.push('MEASURE ping ' + where + ' panel=' + Math.round(pr.width) + 'x' + Math.round(pr.height) +
        ' body=' + Math.round(br.width) + 'x' + Math.round(br.height) +
        ' sw/cw=' + body.scrollWidth + '/' + body.clientWidth +
        ' sh/ch=' + body.scrollHeight + '/' + body.clientHeight +
        ' worstRight=' + rightOver.toFixed(1));
    }
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 240, h: 150 }));
    _mcDetailApplySize(panel, 'mc-ping');
    _mcPingRenderResult(dLong, key, 'r1', 'Krim', contact, false);
    check(body.scrollHeight > body.clientHeight,
      'min size: content is really taller, so vertical scrolling is available (' + body.scrollHeight + ' > ' + body.clientHeight + ')');
    fitCheck('min 240x150', false);
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 820, h: 620 }));
    _mcDetailApplySize(panel, 'mc-ping');
    _mcPingRenderResult(dLong, key, 'r1', 'Krim', contact, false);
    fitCheck('large 820x620', true);
    // At large size the full Ping content is either fully visible or scrolls
    // vertically inside the body (never clipped by the panel).
    _mcPingRenderResult(d, key, 'r1', 'Krim', contact, false);
    check(body.scrollHeight <= body.clientHeight + 2 || getComputedStyle(body).overflowY === 'auto',
      'large 820x620: fully visible or vertical scroll only when really taller (scrollHeight ' + body.scrollHeight + ' / clientHeight ' + body.clientHeight + ')');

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
    '--window-size=1200,800',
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
