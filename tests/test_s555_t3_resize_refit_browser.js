// S555-T3 (Filip): "the resizer for pop-up windows is in the wrong corner. It
// is in lower right one, and should be in upper left corner.. also, resizing
// should also re-fit the content of the pop-up, not just hide it.."
//
// Real headless Chromium proof against the real static/css/app.css and the real
// #mc-statusreq-panel markup from templates/index.html, running the real resize
// and detail-render functions extracted from static/js/app.js:
//  - the grip sits at the TOP-LEFT (44x44, nwse-resize, title/X clear);
//  - dragging UP-LEFT grows the panel; the bottom-right anchor edge does not
//    move; dragging DOWN-RIGHT shrinks it; pointer/touch both store the size;
//  - the MC activity detail and MT sense detail re-fit at 240x150 and 820x620:
//    no horizontal overflow (body.scrollWidth <= clientWidth), no descendant
//    wider than the body, long node names/paths/messages wrap instead of being
//    clipped/ellipsized, tables and the key/value grid reflow, and the body
//    fills the panel height (vertical scroll only when the content is taller).
//
// ARMED: putting the grip back at bottom-right or restoring nowrap/ellipsis
// clipping makes this test FAIL (see the corner/wrap assertions).
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { pathToFileURL } = require('url');

const REPO = path.join(__dirname, '..');
const CHROMIUM = '/snap/bin/chromium';
if (!fs.existsSync(CHROMIUM)) {
  console.log('skip: test_s555_t3_resize_refit_browser (/snap/bin/chromium not present)');
  process.exit(0);
}

const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}

function extractFunction(text, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(text);
  assert(m, `${name}() not found in app.js`);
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
  assert(closeParen > paren, `${name}() has no parameter list end`);
  let brace = text.indexOf('{', closeParen + 1);
  assert(brace >= 0, `${name}() has no body`);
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
  assert(false, `${name}() has no closing brace`);
}

const panelStart = tpl.indexOf('<div id="mc-statusreq-panel"');
const panelEnd = tpl.indexOf('<!-- Emoji Picker -->', panelStart);
assert(panelStart >= 0 && panelEnd > panelStart, 'mc-statusreq-panel markup not found');
const panelMarkup = tpl.slice(panelStart, panelEnd).trim();

const detailConsts = src.split('\n').filter(l => /^  const MC_DETAIL_[A-Z0-9_]+ = .*;$/.test(l)).join('\n');
assert(/MC_DETAIL_SIZE_KEY/.test(detailConsts), 'MC_DETAIL_* constants present in app.js');

const fnNames = [
  '_mcDetailVisibleMapBounds', '_mcDetailClampSize', '_mcDetailReadSize', '_mcDetailWriteSize',
  '_mcDetailSuspendMapDrag', '_mcDetailRestoreMapDrag', '_mcDetailRefreshMapPopupAnchor',
  '_mcDetailInitResize', '_mcDetailApplySize', '_mcDetailResizableKind', '_closeDetailPanel',
  '_detailRows', '_showMtSenseEntryDetail', '_mtSenseEntryDetailRows',
  '_showLogEntryDetail', '_mcLogHopListHtml',
];
const functions = fnNames.map(n => extractFunction(src, n)).join('\n\n');

const html = `<!doctype html>
<html><head><meta charset="utf-8">
<link rel="stylesheet" href="static/css/app.css">
</head><body>
<div id="map" style="position:fixed;left:0;top:0;width:1000px;height:700px"></div>
${panelMarkup}
<div id="s555t3-result" style="position:fixed;left:8px;top:8px;z-index:5000;color:#0f0">pending</div>
<script>
${detailConsts}
let _mcPingPathActive = false;
let _mcLogPinnedIdx = null;
let _mcAltPathPinned = null;
let _mcSenseLogEntries = [];
let activeRadioId = 'r1';
let allNodes = [];
let mcLastStatus = {};
let mcKnownChannels = { 0: 'Public channel' };
let mcContacts = {};
let leafletMap = { dragging: { enabled: () => true, disable: () => {}, enable: () => {} }, _popup: null, eachLayer: () => {}, getZoom: () => 10 };
function escHtml(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function jsSafe(s) { return String(s == null ? '' : s).replace(/\\\\/g, '\\\\\\\\').replace(/'/g, "\\\\'"); }
function renderChatText(t) { return escHtml(t); }
function _mcRememberShownPath() {}
function _mtClearSelectedRoute() {}
function _formatAppDateTime() { return '2026-12-23 10:00:00'; }
function battDisplay(v) { return v == null ? '' : Math.round(Number(v)) + ' %'; }
function _nodeLatLon() { return null; }
function _mtRelayVia() { return { full: 'Heard directly on primary radio' }; }
function _mtSensePacketTypeLabel() { return 'Position'; }
function _mcLogTs() { return '10:00:00'; }
function _mcSortedPathHops(pr) { return (pr && pr.hops) || []; }
function _mcRawHopHashesForEntry(e) { return ((e && e.pathResult && e.pathResult.hops) || []).map(h => h.hash); }
function _mcHopGpsPoint(hop) { return hop && hop.point ? hop.point : null; }
function _mcHopConfidenceLabel(h) { return (h && h.conf) || ''; }
function _distanceLabel(km) { return Math.round(Number(km) || 0) + ' km'; }
function _mcResolveEntryPath(entry) { return { path: entry.pathResult, quality: 'packet metadata', refreshed: false }; }
function _mcMessageHopMeta() { return { detail: '2 hops · 16B/hop · from RX metadata' }; }
function _mcAltPathMeta() { return null; }
function _mcRxConfidenceMeta() { return null; }
function _mcAltPathsHtml() {
  return '<details class="mc-hop-details mc-alt-paths"><summary>Alternate paths (1)</summary>' +
    '<div class="mc-hop-list"><div class="mc-alt-copy"><div class="mc-alt-copy-head">' +
    '<span class="mc-alt-copy-title">Copy 2 of 2</span><span class="mc-alt-copy-meta">long alternate metadata</span></div>' +
    '<div class="mc-alt-hop"><span class="mc-alt-hop-idx">1</span><span class="mc-alt-hop-name">LONG_ALTERNATE_HOP_NAME_WITH_NO_BREAKS_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ</span>' +
    '<span class="mc-alt-hop-conf">SNR 4.2 dB</span></div></div></div></details>';
}
${functions}

window.addEventListener('load', () => {
  const out = [];
  let ok = true;
  const check = (cond, msg) => { if (!cond) { ok = false; out.push('FAIL ' + msg); } else out.push('ok ' + msg); };
  const longTok = 'NODE_WITH_A_VERY_LONG_UNBROKEN_NAME_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_END';
  try {
    const panel = document.getElementById('mc-statusreq-panel');
    const body = document.getElementById('mc-statusreq-body');
    const title = document.getElementById('mc-statusreq-title');
    const grip = document.getElementById('mc-detail-resize-handle');
    const closeBtn = panel.querySelector('.surface-close');
    panel.style.display = '';

    const mcEntry = {
      kind: 'message', name: longTok, channel: 0, radioId: 'r1',
      fromId: longTok, pathHashSize: 2, ts_epoch: 1700000000,
      text: 'Message with a long unbroken token ' + longTok + ' and another ' + longTok,
      hopLen: 2, rawPath: 'aabbccddeeff0011',
      pathResult: {
        points: [[46.0, 14.0], [46.1, 14.1], [46.2, 14.2]],
        hops: [
          { hash: 'aabbccdd', contactId: longTok, name: longTok, legKm: 12.34, point: [46.1, 14.1], conf: 'direct' },
          { hash: 'eeff0011', contactId: longTok + '_2', name: longTok + '_2', legKm: 2.2, point: [46.2, 14.2], conf: 'direct' },
        ],
      },
    };
    _mcSenseLogEntries = [mcEntry];

    function fitCheck(mode, where, expectTall) {
      const pr = panel.getBoundingClientRect(), br = body.getBoundingClientRect();
      body.querySelectorAll('details').forEach(d => { d.open = true; });
      // Re-measure after opening the hop details.
      const pr2 = panel.getBoundingClientRect(), br2 = body.getBoundingClientRect();
      check(body.scrollWidth <= body.clientWidth + 1,
        mode + ' ' + where + ': body scrollWidth <= clientWidth (' + body.scrollWidth + ' <= ' + body.clientWidth + ')');
      let rightOver = 0, clipped = 0, worstSel = '';
      for (const el of body.querySelectorAll('*')) {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) {
          const over = r.right - br2.right;
          if (over > rightOver) { rightOver = over; worstSel = el.tagName + (el.className ? '.' + el.className : ''); }
        }
        const cs = getComputedStyle(el);
        if ((cs.overflowX === 'hidden' || cs.overflowY === 'hidden' || cs.textOverflow === 'ellipsis')
            && (el.scrollWidth > el.clientWidth + 1
                || ((cs.overflowX === 'hidden' || cs.overflowY === 'hidden') && el.scrollHeight > el.clientHeight + 1))) {
          clipped++;
        }
      }
      check(rightOver <= 1.5,
        mode + ' ' + where + ': no element wider than the body (worst ' + rightOver.toFixed(2) + ' on ' + (worstSel || '-') + ')');
      check(clipped === 0, mode + ' ' + where + ': nothing clipped/hidden by overflow or ellipsis (' + clipped + ')');
      check(pr2.bottom - br2.bottom <= 15 && br2.height > 35,
        mode + ' ' + where + ': body fills the panel height (panel ' + Math.round(pr2.height) + ', body ' + Math.round(br2.height) + ', gap ' + Math.round(pr2.bottom - br2.bottom) + ')');
      if (where.indexOf('large') === 0) {
        check(br2.height >= pr2.height - 80,
          mode + ' ' + where + ': body fills the large panel (body ' + Math.round(br2.height) + ' of ' + Math.round(pr2.height) + ')');
      }
      if (expectTall) {
        check(body.scrollHeight > body.clientHeight && getComputedStyle(body).overflowY === 'auto',
          mode + ' ' + where + ': vertical scroll only because content is taller (sh/ch ' + body.scrollHeight + '/' + body.clientHeight + ')');
      } else {
        check(body.scrollHeight <= body.clientHeight + 2,
          mode + ' ' + where + ': no scrollbar when reflowed content fits (sh/ch ' + body.scrollHeight + '/' + body.clientHeight + ')');
      }
      // Every visible element with nowrap/ellipsis was restored to wrapping.
      const noWrapLeft = Array.from(body.querySelectorAll('*')).filter(el => {
        const cs = getComputedStyle(el);
        return cs.whiteSpace === 'nowrap' && (el.textContent || '').length > 0;
      });
      check(noWrapLeft.length === 0,
        mode + ' ' + where + ': no nowrap text left (' + noWrapLeft.length + ')');
      const hopNames = Array.from(body.querySelectorAll('.mc-hop-focus-name, .mc-hop-focus-id, .mc-alt-hop-name'));
      if (hopNames.length) {
        let bad = 0, maxH = 0;
        for (const el of hopNames) {
          const cs = getComputedStyle(el);
          if (cs.whiteSpace !== 'normal' || cs.textOverflow === 'ellipsis' || el.scrollWidth > el.clientWidth + 1) bad++;
          maxH = Math.max(maxH, el.getBoundingClientRect().height);
        }
        check(bad === 0 && (where.indexOf('min') !== 0 || maxH > 20),
          mode + ' ' + where + ': long hop names/paths wrap fully (bad ' + bad + ', tallest ' + Math.round(maxH) + 'px)');
      }
      const tds = Array.from(body.querySelectorAll('td, th'));
      if (tds.length) {
        check(tds.every(td => getComputedStyle(td).whiteSpace === 'normal'),
          mode + ' ' + where + ': table cells wrap (' + tds.length + ' cells, none nowrap)');
      }
      const bubble = body.querySelector('.msg-bubble');
      if (bubble) {
        check(bubble.scrollWidth <= bubble.clientWidth + 1 && bubble.getBoundingClientRect().height > 20,
          mode + ' ' + where + ': long message text wraps (h ' + Math.round(bubble.getBoundingClientRect().height) + ', sw/cw ' + bubble.scrollWidth + '/' + bubble.clientWidth + ')');
      }
      out.push('MEASURE ' + mode + ' ' + where +
        ' panel=' + Math.round(pr2.width) + 'x' + Math.round(pr2.height) +
        ' body=' + Math.round(br2.width) + 'x' + Math.round(br2.height) +
        ' sw/cw=' + body.scrollWidth + '/' + body.clientWidth +
        ' sh/ch=' + body.scrollHeight + '/' + body.clientHeight +
        ' worstRight=' + rightOver.toFixed(1));
    }

    // ── 1. MC activity: top-left grip geometry, title/X clear, drag up-left ──
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 520, h: 340 }));
    _showLogEntryDetail(mcEntry);
    let pr = panel.getBoundingClientRect();
    let gr = grip.getBoundingClientRect();
    check(panel.classList.contains('mc-detail-resizable'), 'MC activity panel is resizable');
    check(Math.abs(gr.left - pr.left) <= 2 && Math.abs(gr.top - pr.top) <= 2,
      'MC activity grip at top-left (grip ' + Math.round(gr.left) + ',' + Math.round(gr.top) + ' panel ' + Math.round(pr.left) + ',' + Math.round(pr.top) + ')');
    check(gr.right <= pr.left + 50 && gr.bottom <= pr.top + 50,
      'MC activity grip is not in the old bottom-right corner');
    check(Math.abs(gr.width - 44) <= 1 && Math.abs(gr.height - 44) <= 1,
      'MC activity grip stays 44x44 (' + Math.round(gr.width) + 'x' + Math.round(gr.height) + ')');
    check(getComputedStyle(grip).cursor === 'nwse-resize', 'MC activity grip cursor nwse-resize');
    const titleR = title.getBoundingClientRect(), closeR = closeBtn.getBoundingClientRect();
    check(titleR.left >= gr.right - 1, 'MC activity grip does not cover the title (' + Math.round(titleR.left) + ' >= ' + Math.round(gr.right) + ')');
    check(closeR.left > gr.right && closeR.right <= pr.right + 1 && closeR.top >= pr.top - 1,
      'MC activity X stays clear at top-right');
    const before = { left: pr.left, top: pr.top, right: pr.right, bottom: pr.bottom };
    const gx = gr.left + gr.width / 2, gy = gr.top + gr.height / 2;
    grip.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 21, button: 0, clientX: gx, clientY: gy, bubbles: true }));
    grip.dispatchEvent(new PointerEvent('pointermove', { pointerId: 21, button: 0, clientX: gx - 50, clientY: gy - 30, bubbles: true }));
    grip.dispatchEvent(new PointerEvent('pointerup', { pointerId: 21, button: 0, clientX: gx - 50, clientY: gy - 30, bubbles: true }));
    pr = panel.getBoundingClientRect();
    check(Math.abs(pr.width - 570) <= 3 && Math.abs(pr.height - 370) <= 3,
      'MC activity drag up-left grows (got ' + Math.round(pr.width) + 'x' + Math.round(pr.height) + ')');
    check(Math.abs(pr.right - before.right) <= 1 && Math.abs(pr.bottom - before.bottom) <= 1,
      'MC activity bottom-right anchor unchanged (right ' + Math.round(pr.right) + '/' + Math.round(before.right) + ', bottom ' + Math.round(pr.bottom) + '/' + Math.round(before.bottom) + ')');
    check(pr.left < before.left - 20 && pr.top < before.top - 10, 'MC activity panel grew up/left');
    const stored = JSON.parse(localStorage.getItem('mcDetailPanelSize') || '{}');
    check(Math.abs(stored.w - pr.width) <= 3 && Math.abs(stored.h - pr.height) <= 3,
      'MC activity stores the resized size');
    // Dragging down-right shrinks while the bottom-right anchor stays put.
    gr = grip.getBoundingClientRect();
    const gx2 = gr.left + gr.width / 2, gy2 = gr.top + gr.height / 2;
    const before2 = panel.getBoundingClientRect();
    grip.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 22, pointerType: 'touch', button: 0, clientX: gx2, clientY: gy2, bubbles: true }));
    grip.dispatchEvent(new PointerEvent('pointermove', { pointerId: 22, pointerType: 'touch', button: 0, clientX: gx2 + 30, clientY: gy2 + 20, bubbles: true }));
    grip.dispatchEvent(new PointerEvent('pointerup', { pointerId: 22, pointerType: 'touch', button: 0, clientX: gx2 + 30, clientY: gy2 + 20, bubbles: true }));
    pr = panel.getBoundingClientRect();
    check(Math.abs(pr.width - 540) <= 3 && Math.abs(pr.height - 350) <= 3,
      'touch drag down-right shrinks (got ' + Math.round(pr.width) + 'x' + Math.round(pr.height) + ')');
    check(Math.abs(pr.right - before2.right) <= 1 && Math.abs(pr.bottom - before2.bottom) <= 1,
      'touch shrink keeps the bottom-right anchor');

    // ── 2. MC activity re-fit at min 240x150 and large 820x620 ──────────────
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 240, h: 150 }));
    _showLogEntryDetail(mcEntry);
    fitCheck('mc-log', 'min 240x150', true);
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 820, h: 620 }));
    _showLogEntryDetail(mcEntry);
    fitCheck('mc-log', 'large 820x620', false);

    // ── 3. MT sense detail re-fit at min 240x150 and large 820x620 ──────────
    const mtEntry = {
      name: longTok, from_id: longTok, radio_id: 'r1', radio_name: longTok,
      ts: 1700000000, snr: 6.5, rssi: -71, hops: 2,
      relay_node: longTok, battery: 85, voltage: 4.05,
      lat: 46.123456, lon: 14.654321, alt: 512, sats: 9,
      hw_model: longTok, role: longTok, ch_util: 12.5, air_util: 3.5,
      pkt_id: 123456789, msg_id: 987654321,
      text: 'MT message ' + longTok + ' ' + longTok,
    };
    allNodes = [{ id: longTok, radio_id: 'r1', latitude: 46.1, longitude: 14.1, hw_model: longTok, role: longTok }];
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 240, h: 150 }));
    _showMtSenseEntryDetail(mtEntry, 'mt-long');
    check(panel.dataset.detailKind === 'mt-sense', 'MT sense panel opened');
    fitCheck('mt-sense', 'min 240x150', true);
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 820, h: 620 }));
    _showMtSenseEntryDetail(mtEntry, 'mt-long');
    fitCheck('mt-sense', 'large 820x620', true);

    // The title/X must remain clear at the minimum size too.
    pr = panel.getBoundingClientRect();
    gr = grip.getBoundingClientRect();
    const trMin = title.getBoundingClientRect(), crMin = closeBtn.getBoundingClientRect();
    check(trMin.left >= gr.right - 1, 'min 240x150: title stays clear of the grip');
    check(crMin.left > gr.right && crMin.right <= pr.right + 1, 'min 240x150: X stays clear at top-right');
  } catch (e) {
    ok = false;
    out.push('EXC ' + (e && e.stack || e));
  }
  document.getElementById('s555t3-result').textContent =
    (ok ? 'BROWSER-PASS' : 'BROWSER-FAIL') + ' :: ' + out.join(' | ');
});
</script>
</body></html>`;

const tmp = path.join(REPO, `.s555t3_browser_${process.pid}.html`);
let dom = '';
try {
  fs.writeFileSync(tmp, html, 'utf8');
  dom = execFileSync(CHROMIUM, [
    '--headless=new', '--no-sandbox', '--disable-gpu', '--dump-dom',
    '--window-size=1200,800', '--virtual-time-budget=5000',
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
  const m = dom.match(/id="s555t3-result"[^>]*>([^<]*)</);
  const result = m ? m[1].replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"') : '';
  if (!result.startsWith('BROWSER-PASS')) {
    console.error('FAIL: S555-T3 resize/refit browser proof:', result || '(no result element)');
    process.exitCode = 1;
  } else {
    console.log('ok: S555-T3 headless Chromium top-left grip + content re-fit proof — ' + result);
  }
}
