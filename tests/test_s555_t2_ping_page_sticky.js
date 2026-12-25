// S555-T2 (Filip): "make the pinging window (pop-up) stick when I change pages."
//
// Real headless Chromium proof against the real #mc-statusreq-panel markup,
// the real tab buttons, the real app.css, and the real overlay/panel/switchTab/
// doMcPing functions extracted from static/js/app.js.
//
// Pinned:
//  - a Ping panel opens, then clicking every OM page tab (Nodes, Chat, Map,
//    Bot, Log, Settings) keeps it open, visible, on top, at the same stored
//    size and with the same content; returning to a page keeps it too;
//  - a Ping that is still running fills the same panel after a page change;
//  - the panel's X and Escape still close it;
//  - another panel mode (mc-log, mc-neighbors) still closes on a page change
//    exactly as before;
//  - the panel stays a fixed bottom-right surface above the page content and
//    leaves a page's own top-right close/back button clickable.
//
// ARMED: removing the mc-ping early return in _overlayHandleOutsideClick makes
// the first tab click close the panel and this test FAILs on that line.
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { pathToFileURL } = require('url');

const REPO = path.join(__dirname, '..');
const CHROMIUM = '/snap/bin/chromium';
if (!fs.existsSync(CHROMIUM)) {
  console.log('skip: test_s555_t2_ping_page_sticky (/snap/bin/chromium not present)');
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

const tabsStart = tpl.indexOf('<div class="tabs">');
const tabsEnd = tpl.indexOf('<div class="header-sep">', tabsStart);
assert(tabsStart >= 0 && tabsEnd > tabsStart, 'tab buttons markup not found');
const tabsMarkup = tpl.slice(tabsStart, tabsEnd).trim();

const detailConsts = src.split('\n').filter(l => /^  const MC_DETAIL_[A-Z0-9_]+ = .*;$/.test(l)).join('\n');
assert(/MC_DETAIL_SIZE_KEY/.test(detailConsts), 'MC_DETAIL_* constants present in app.js');

const fnNames = [
  '_mcDetailVisibleMapBounds', '_mcDetailClampSize', '_mcDetailReadSize', '_mcDetailWriteSize',
  '_mcDetailSuspendMapDrag', '_mcDetailRestoreMapDrag', '_mcDetailRefreshMapPopupAnchor',
  '_mcDetailInitResize', '_mcDetailApplySize', '_mcDetailResizableKind', '_closeDetailPanel',
  '_overlayClassOpen', '_overlayClassVisible', '_overlayShown', '_overlayModalBox',
  '_overlayDefs', '_overlayPickModeActive', '_overlayTopmost',
  '_overlayTargetInsideBox', '_overlayTargetInTrigger', '_overlayHandleEscape', '_overlayHandleOutsideClick',
  'switchTab',
  '_mcPingTargetType', '_mcPingResponderTarget', '_mcPingFmtRtt',
  '_mcPingBatPctFromMv', '_mcPingBatPctFromV', '_mcPingFmtUptimeShort',
  '_mcPingFmtSnrSigned', '_mcPingFmtWait', '_mcPingWaitSuffix',
  '_mcPingTraceIsRelayed', '_mcPingTraceVia', '_mcPingTraceHopText',
  '_mcPingLoginLabel', '_mcPingStoredRelays', '_mcPingRouteBackInfo',
  '_mcPingRegionsHtml', '_mcPingClockUtc', '_mcPingClockHtml',
  '_mcPingSummaryText', '_mcPingTelemetryHtml', '_mcPingNeighboursHtml',
  '_mcPingCompanionHtml', '_mcPingStatusRowsHtml', '_mcPingRenderResult', 'doMcPing',
];
const functions = fnNames.map(n => extractFunction(src, n)).join('\n\n');

const pageNames = ['nodes', 'chat', 'map', 'bot', 'log', 'settings'];
const pagesMarkup = pageNames.map((name, i) =>
  `<div class="panel${i === 0 ? ' active' : ''}" id="panel-${name}">` +
  `<button class="page-close" type="button" style="position:fixed;top:70px;right:20px;z-index:50">Back</button>` +
  `<div class="page-body">${name} page</div></div>`
).join('\n');

const html = `<!doctype html>
<html><head><meta charset="utf-8">
<link rel="stylesheet" href="static/css/app.css">
</head><body>
<div id="content">
${pagesMarkup}
</div>
${tabsMarkup}
${panelMarkup}
<div id="s555t2-result" style="position:fixed;left:8px;top:8px;z-index:9000;color:#0f0">pending</div>
<script>
${detailConsts}
let _wpPickMode = false, _mapPickMode = false, _mapLayerDraft = null;
let _mcPingPathActive = false, _mcLogPinnedIdx = null, _mcAltPathPinned = null;
let _mcSenseLogEntries = [];
let _mcStatusReqPending = null, _mcRxTracesOn = false;
let _mcPingInFlight = new Set();
let currentTab = 'nodes';
let _mapStaticLoaded = false, _showTrMap = false, _pendingTraceMapData = null;
let _activeMtRouteKey = null, _lastTraceData = null;
let leafletMap = {
  dragging: { enabled: () => true, disable: () => {}, enable: () => {} },
  _popup: null, eachLayer: () => {}, invalidateSize() {}, closePopup() {},
};
window._mapResizeObserver = {};
window.requestAnimationFrame = () => 0;
const BASE_PATH = '';
const mcLastStatus = {};
function escHtml(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function jsSafe(s) { return String(s == null ? '' : s).replace(/\\\\/g, '\\\\\\\\').replace(/'/g, "\\\\'"); }
function _closeHopPopover() {}
function initNodesFilterPills() {}
function renderLive() {}
function _chatScrollApply() {}
function initChat() {}
function updateUnreadDots() {}
function initLogSubtab() {}
function tocLoad() {}
function initMapFilterPills() {}
function initMap() {}
function updateMapMarkers() {}
function renderMcMapMarkers() {}
function loadWaypoints() {}
function loadNotes() {}
function loadGpsSettings() {}
function toggleSensePanel() {}
function settleMapLayout() {}
function initBot() {}
function initSettings() {}
function updatePipVisibility() {}
function _drawTraceRouteOnMap() {}
function showMcHoverPath() {}
function renderMcSenseLog() {}
function _mtClearSelectedRoute() {}
function _closeMapLayerPanel() {}
function _closeMcSenseDetail() {}
function _closeLastMapPanel() {}
function _lastMapPanel() { return null; }
function closeMapDM() {}
function closeAlertsPanel() {}
function _closePowerMenu() {}
function _closeLiveColsMenu() {}
function _closeMcAdvertMenu() {}
function _closeEmojiPicker() {}
function _closeFloatingById() {}
function _tocHideMentionDropdown() {}
function tocHideMissionSuggestions() {}
function closeOmIntro() {}
function closeOmManual() {}
function closePolarCustomize() {}
function _tocPickTemplateClose() {}
function mcDeleteCancel() {}
function closeNodeCleanupModal() {}
function srConfirmCancel() {}
function closeModal() {}
function closeCPicker() {}
function alertClose() {}
function confirmCancel() {}
function cancelMapLayerDraft() {}
function _mcPingNodeKey(pk, rid) {
  return (rid || '') + ':' + String(pk || '').slice(0, 12).toLowerCase();
}
function _mcSyncPingButtons() {}
function _mcStartPingTrace() {}
function _mcPingTraceOut() { return false; }
function _mcPingTraceOnReply() {}
function _mcRemotePasswordKey(pk, rid) {
  return 'mcRemotePassword:' + (rid || '') + ':' + String(pk || '').slice(0, 12);
}
const __contacts = {
  aabbccddeeff: { adv_name: 'Krim', type: 2, out_path_len: 0, latitude: 46.1, longitude: 14.1 },
};
function findMcContactByKeyPrefix(pk) { return __contacts[String(pk || '').slice(0, 12)] || null; }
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
window.openMcRemoteManage = function() {};
${functions}
document.addEventListener('keydown', _overlayHandleEscape, true);
document.addEventListener('click', _overlayHandleOutsideClick, true);

function __tabBtn(name) {
  return Array.from(document.querySelectorAll('.tab')).find(b =>
    new RegExp("switchTab\\\\('" + name + "'\\\\)").test(b.getAttribute('onclick') || ''));
}

window.addEventListener('load', async () => {
  const out = [];
  let ok = true;
  const check = (cond, msg) => {
    if (!cond) { ok = false; out.push('FAIL ' + msg); }
    else { out.push('ok ' + msg); }
  };
  try {
    const panel = document.getElementById('mc-statusreq-panel');
    const title = document.getElementById('mc-statusreq-title');
    const body = document.getElementById('mc-statusreq-body');
    const tabNames = ${JSON.stringify(pageNames)};

    // Same stored size as the other resizable detail pop-ups.
    localStorage.setItem('mcDetailPanelSize', JSON.stringify({ w: 500, h: 320 }));

    // A Ping starts on the Nodes page and its request is still in flight.
    let resolvePing = null;
    window.fetch = () => new Promise(resolve => {
      resolvePing = () => resolve({
        ok: true, status: 200,
        json: async () => ({
          ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff', reachable: true,
          rate_limited: false, owner: { name: 'Krim RPTR', owner: 'Krim team' }, rtt_ms: 123.4,
          reply: { reply_path: 'aabb', reply_path_len: 2, reply_path_hash_size: 1,
                   reply_rssi: -71, reply_snr: 8.25, reply_route_type: 'DIRECT' },
          request: { out_path: 'aa', out_path_len: 1, direct: true, flood: false },
          status_state: 'ok',
          status: { bat: 4100, uptime: 3660, noise_floor: -83, last_rssi: -51,
                    last_snr: 13.5, nb_recv: 10, nb_sent: 9 },
          login: { ok: true, source: 'saved', is_admin: true },
        }),
      });
    });
    const pingPromise = doMcPing('aabbccddeeff', 'r1', 'Krim', false);
    check(panel.dataset.detailKind === 'mc-ping', 'Ping opens the panel in mc-ping mode');
    check(panel.style.display !== 'none' && getComputedStyle(panel).display !== 'none',
      'Ping panel is visible before switching pages');
    check((body.textContent || '').includes('Pinging'), 'Ping panel says Pinging while the request runs');
    check(!!resolvePing, 'Ping request is in flight');

    // Clicking another page tab must not close it (this is what the fix is for).
    const chatTab = __tabBtn('chat');
    check(!!chatTab, 'Chat tab button exists');
    chatTab.click();
    check(currentTab === 'chat', 'Chat tab switch ran');
    check(panel.style.display !== 'none' && getComputedStyle(panel).display !== 'none',
      'clicking the Chat tab keeps the Ping panel open');
    check((body.textContent || '').includes('Pinging'),
      'the running Ping panel still shows Pinging after the page change');

    // The in-flight Ping fills the same panel while the user is on Chat.
    resolvePing();
    await pingPromise;
    await new Promise(r => setTimeout(r, 0));
    check(currentTab === 'chat', 'the Ping reply does not change the active page');
    check(panel.style.display !== 'none' && getComputedStyle(panel).display !== 'none',
      'the Ping reply keeps the panel visible on Chat');
    check((body.textContent || '').includes('Reachable') && (body.textContent || '').includes('Krim RPTR'),
      'the in-flight Ping fills the panel while on another page');
    check(panel.dataset.detailKind === 'mc-ping', 'the panel is still in mc-ping mode after the reply');

    const snapshotHtml = panel.innerHTML;
    const snapshotTitle = title.textContent;
    const storedRect = panel.getBoundingClientRect();
    check(Math.abs(storedRect.width - 500) <= 2 && Math.abs(storedRect.height - 320) <= 2,
      'Ping panel uses the shared stored size (' + Math.round(storedRect.width) + 'x' + Math.round(storedRect.height) + ')');
    const cs = getComputedStyle(panel);
    check(cs.position === 'fixed' && cs.right === '12px' && cs.bottom === '20px' && cs.zIndex === '900',
      'Ping panel stays fixed bottom-right on top (position/right/bottom/z-index)');

    // Visit every OM page, then come back: the same Ping stays open unchanged.
    for (const name of tabNames.concat(['nodes'])) {
      const btn = __tabBtn(name);
      check(!!btn, 'tab button exists for ' + name);
      if (!btn) continue;
      btn.click();
      check(currentTab === name, 'switched to ' + name);
      const vis = panel.style.display !== 'none' && getComputedStyle(panel).display !== 'none';
      check(vis, 'Ping panel is still open on ' + name);
      check(panel.dataset.detailKind === 'mc-ping', 'still mc-ping mode on ' + name);
      check(title.textContent === snapshotTitle && panel.innerHTML === snapshotHtml,
        'same Ping content on ' + name);
      const r = panel.getBoundingClientRect();
      check(Math.abs(r.width - 500) <= 2 && Math.abs(r.height - 320) <= 2,
        'same stored size on ' + name);
      // On top of the page content: a point inside the panel hits the panel.
      const hit = document.elementFromPoint(r.left + 12, r.top + 12);
      check(hit && (hit === panel || panel.contains(hit)), 'Ping panel is on top on ' + name);
      // A page's own top-right close/back button is not covered by it.
      const pageBtn = document.querySelector('#panel-' + name + ' .page-close');
      if (pageBtn) {
        const pr = pageBtn.getBoundingClientRect();
        const ph = document.elementFromPoint(pr.left + pr.width / 2, pr.top + pr.height / 2);
        check(ph === pageBtn || (ph && pageBtn.contains(ph)),
          'page close/back button is clickable on ' + name);
      }
    }

    // X still closes it.
    const closeBtn = panel.querySelector('.surface-close');
    check(!!closeBtn, 'Ping panel has its X close button');
    if (closeBtn) closeBtn.click();
    check(panel.style.display === 'none', 'X closes the Ping panel');

    // Escape still closes it.
    panel.dataset.detailKind = 'mc-ping';
    _mcDetailApplySize(panel, 'mc-ping');
    panel.style.display = '';
    title.textContent = 'Krim';
    body.innerHTML = '<span>Reachable</span>';
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    check(panel.style.display === 'none', 'Escape closes the Ping panel');

    // Other panel modes keep today's behavior: a page change still closes them.
    panel.dataset.detailKind = 'mc-log';
    panel.style.display = '';
    title.textContent = 'Activity';
    body.innerHTML = 'Activity detail';
    __tabBtn('chat').click();
    check(panel.style.display === 'none', 'mc-log still closes on a page change as before');

    panel.dataset.detailKind = 'mc-neighbors';
    panel.style.display = '';
    title.textContent = 'Neighbours';
    body.innerHTML = 'Neighbours detail';
    __tabBtn('settings').click();
    check(panel.style.display === 'none', 'mc-neighbors still closes on a page change as before');
  } catch (e) {
    ok = false;
    out.push('EXC ' + (e && e.stack || e));
  }
  document.getElementById('s555t2-result').textContent =
    (ok ? 'BROWSER-PASS' : 'BROWSER-FAIL') + ' :: ' + out.join(' | ');
});
</script>
</body></html>`;

const tmp = path.join(REPO, `.s555t2_browser_${process.pid}.html`);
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
  const m = dom.match(/id="s555t2-result"[^>]*>([^<]*)</);
  const result = m ? m[1].replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"') : '';
  if (!result.startsWith('BROWSER-PASS')) {
    console.error('FAIL: S555-T2 Ping panel page-sticky proof:', result || '(no result element)');
    process.exitCode = 1;
  } else {
    console.log('ok: S555-T2 Ping panel stays open across every page with the same content and stored size; X/Esc still close; other modes close as before — ' + result);
  }
}
