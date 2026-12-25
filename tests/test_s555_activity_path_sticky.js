// S555 (Filip): "On Map/Sense, when I click on the MC Activity entry, like a
// RPTR ADV, it does draw a path on the map, and the pop-up window appears, but
// moving the map closes it all, make it permanent, until I click on the 'X' on
// the pop-up, so I can view and zoom on the path."
//
// The real overlay manager, click handler, path renderer, detail pop-up and
// map move/zoom handlers run here against a fake Leaflet and fake DOM. Pinned:
//  - opening an MC activity entry draws its path and shows #mc-statusreq-panel;
//  - move/zoom/dragstart/movestart/zoomstart/moveend/zoomend, a map click and an
//    activity-list refresh with a new entry keep the path AND the pop-up;
//  - the pop-up's X hides it and removes the path;
//  - a second entry replaces the first path and pop-up (one at a time);
//  - a click away from the map (e.g. switching tab) still closes it as today;
//  - another panel mode (e.g. ping) still closes on a map click as before;
//  - MT sense entries use the same panel/overlay closer, so they get the same
//    sticky-on-map behavior.
//
// S555 follow-up (Filip): "also, resizable pop-up windows for this, so map is
// more visible", then T3: "the resizer ... is in the wrong corner. It is in
// lower right one, and should be in upper left corner.. also, resizing should
// also re-fit the content of the pop-up, not just hide it". Pinned too:
//  - the MC activity (and MT sense twin) pop-up has a TOP-LEFT diagonal resize
//    grip driven by POINTER events (mouse + touch), with pointer capture and
//    touch-action: none; dragging up/left grows the panel and the bottom-right
//    anchor edge stays put; the head reserves the grip so title/X stay clear;
//  - the map's drag handler is disabled while the grip is dragged and restored
//    after (pointerup / pointercancel);
//  - the new size is applied within min (240x150) and max (visible map area)
//    bounds, and the body re-fits/wraps its content and scrolls when taller;
//  - the chosen size is stored in localStorage under one key and reused when
//    the pop-up opens again; a stored size that does not fit is clamped;
//  - any open Leaflet popup has update() called after a resize so its anchor
//    stays on its map point, and map move/zoom keeps the resized pop-up open;
//  - other panel modes (ping, scan, neighbours) keep the old default size and
//    no grip; no stored size means today's default size.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');
const css = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8');

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}

// Balanced-brace extractor that ignores braces inside strings, template
// literals and comments (the same helper style as test_om_x3.js).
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

// The real MC path and resize constants, so the shipped values are used.
const consts = src.split('\n').filter(l => /^  const MC_PATH_[A-Z0-9_]+ = [0-9.]+;/.test(l)).join('\n');
assert(/MC_PATH_PIECES/.test(consts), 'MC_PATH_PIECES present');
const detailConsts = src.split('\n').filter(l => /^  const MC_DETAIL_[A-Z0-9_]+ = .*;$/.test(l)).join('\n');
assert(/MC_DETAIL_SIZE_KEY/.test(detailConsts) && /MC_DETAIL_MIN_W/.test(detailConsts),
  'MC_DETAIL_* constants present in app.js');

// The real map move/zoom/drag handlers from initMap().
const mapEventsStart = src.indexOf('    // Save map position on every move so it survives refresh');
const mapEventsEnd = src.indexOf('    // Position pick mode + mark pick mode', mapEventsStart);
assert(mapEventsStart >= 0 && mapEventsEnd > mapEventsStart, 'initMap move/zoom handlers not found');
const mapEventsBlock = src.slice(mapEventsStart, mapEventsEnd);

// The refresh path in addMcSenseLogEntry(): new packet shifts the pinned index
// and re-renders the activity list. Pin the lines this test reproduces.
assert(/if \(_mcLogPinnedIdx !== null\) _mcLogPinnedIdx\+\+;\n\s*_mcSenseLogEntries\.unshift\(entry\);/.test(src),
  'addMcSenseLogEntry must bump the pinned index before unshifting the new entry');
assert(/renderMcSenseLog\(\);\n\s*\}\n\n  \/\/ Stable index/.test(src),
  'addMcSenseLogEntry must re-render the activity log after the new entry');

// ---- fake Leaflet ---------------------------------------------------------
function makeFakeL() {
  function layer(kind, latlngs, options) {
    return {
      kind,
      latlngs: JSON.parse(JSON.stringify(latlngs == null ? [] : latlngs)),
      options: Object.assign({}, options),
      addedTo: null,
      removed: false,
      tooltip: null,
      tooltipOpen: false,
      addTo(m) { m.layers.push(this); this.addedTo = m; return this; },
      bindTooltip(text, opts) { this.tooltip = { text, opts: Object.assign({}, opts) }; return this; },
      openTooltip() { this.tooltipOpen = true; return this; },
      getTooltip() { return this.tooltip ? { getElement: () => this.el || null } : null; },
      setStyle(o) { Object.assign(this.options, o); },
    };
  }
  return {
    polyline: (ll, o) => layer('polyline', ll, o),
    circleMarker: (ll, o) => Object.assign(layer('circleMarker', [ll], o), { latlng: ll }),
    marker: (ll, o) => Object.assign(layer('marker', [ll], o), { latlng: ll }),
    divIcon: o => Object.assign({ divIcon: true }, o),
    point: (x, y) => ({ x, y }),
  };
}

function makeFakeMap(layers) {
  const map = {
    layers,
    _events: {},
    _popup: null,
    _popupLayers: [],
    pannedTo: null,
    draggingEnabled: true,
    dragDisables: 0,
    dragEnables: 0,
    popupUpdates: 0,
    on(types, fn) {
      String(types).split(/\s+/).forEach(t => {
        if (!this._events[t]) this._events[t] = [];
        this._events[t].push(fn);
      });
      return this;
    },
    fire(type) {
      (this._events[type] || []).slice().forEach(fn => fn({ type }));
    },
    getZoom: () => 10,
    getCenter: () => ({ lat: 46, lng: 14 }),
    getPopup() { return this._popup; },
    eachLayer(fn) { this._popupLayers.slice().forEach(l => fn(l)); },
    latLngToLayerPoint: ([lat, lon]) => ({ x: lon * 1000, y: -lat * 1000 }),
    layerPointToLatLng: ({ x, y }) => ({ lat: -y / 1000, lng: x / 1000 }),
    panTo(ll) { this.pannedTo = ll; return this; },
    removeLayer(l) {
      const i = this.layers.indexOf(l);
      if (i >= 0) this.layers.splice(i, 1);
      l.removed = true;
    },
  };
  map.dragging = {
    enabled: () => map.draggingEnabled,
    disable: () => { map.draggingEnabled = false; map.dragDisables++; },
    enable: () => { map.draggingEnabled = true; map.dragEnables++; },
  };
  return map;
}

function makeEl(id) {
  const classes = new Set();
  const obj = {
    id,
    style: { display: '', width: '', height: '', maxHeight: '', boxSizing: '', overflowY: '' },
    dataset: {},
    innerHTML: '',
    textContent: '',
    value: '',
    scrollHeight: 0,
    scrollTop: 0,
    clientHeight: 100,
    _listeners: {},
    _captures: [],
    _releases: [],
    classList: {
      toggle(cls, on) {
        if (on === undefined) { if (classes.has(cls)) classes.delete(cls); else classes.add(cls); }
        else if (on) classes.add(cls); else classes.delete(cls);
      },
      contains(cls) { return classes.has(cls); },
      add(cls) { classes.add(cls); },
      remove(cls) { classes.delete(cls); },
    },
    addEventListener(type, fn) { (obj._listeners[type] = obj._listeners[type] || []).push(fn); },
    setPointerCapture(pid) { obj._captures.push(pid); },
    releasePointerCapture(pid) { obj._releases.push(pid); },
    getBoundingClientRect() { return { width: 490, height: 300, right: 1000, bottom: 760 }; },
    contains(t) { return t === obj; },
  };
  return obj;
}

function buildHarness() {
  const FAKE_L = makeFakeL();
  const panel = makeEl('mc-statusreq-panel');
  panel.style.display = 'none';
  panel.style.width = 'min(460px, calc(100vw - 24px))';
  panel.style.height = '';
  panel.style.maxHeight = '70vh';
  panel.style.overflowY = 'auto';
  // Model the real fixed bottom-right anchor: width/height grow up/left, the
  // right/bottom edges stay at 1000/760.
  panel.getBoundingClientRect = () => {
    const width = parseFloat(panel.style.width) || 490;
    const height = parseFloat(panel.style.height) || 300;
    return { width, height, left: 1000 - width, top: 760 - height, right: 1000, bottom: 760 };
  };
  const titleEl = makeEl('mc-statusreq-title');
  const bodyEl = makeEl('mc-statusreq-body');
  const logEl = makeEl('sense-mc-log');
  const searchEl = makeEl('sense-mc-log-search');
  const handleEl = makeEl('mc-detail-resize-handle');
  const mapEl = makeEl('map');
  mapEl.getBoundingClientRect = () => ({ width: 700, height: 500, right: 1000, bottom: 720 });
  const els = {
    'mc-statusreq-panel': panel,
    'mc-statusreq-title': titleEl,
    'mc-statusreq-body': bodyEl,
    'sense-mc-log': logEl,
    'sense-mc-log-search': searchEl,
    'mc-detail-resize-handle': handleEl,
    'map': mapEl,
  };
  const doc = {
    getElementById(id) { return els[id] || null; },
    querySelectorAll() { return []; },
    addEventListener() {},
  };
  const mapLayers = [];
  const fakeMap = makeFakeMap(mapLayers);
  const store = {};
  const storage = {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); },
    removeItem(k) { delete store[k]; },
  };

  const code = [
    consts,
    detailConsts,
    'let _mcHoverLines = [];',
    'let _mcHoverHopLabels = [];',
    'let _mcActiveHoverPath = null;',
    'let _mcLogPinnedIdx = null;',
    'let _mcAltPathPinned = null;',
    'let _mcSenseLogEntries = [];',
    'let _mcShownPathByEntry = new WeakMap();',
    'let _mcPingPathActive = false;',
    'let leafletMap = FAKE_MAP;',
    'let _showTrMap = false;',
    'let _traceMapLines = [];',
    'let mapShowMt = false;',
    'let allNodes = [];',
    'let _wpPickMode = false;',
    'let _mapPickMode = false;',
    'const L = FAKE_L;',
    'const localStorage = STORAGE;',
    'const _MC_TYPE_LABELS = ["?", "CLI", "RPT", "ROOM", "SENS"];',
    'const _MC_TYPE_COLORS = ["var(--muted)", "var(--muted)", "#f59e0b", "#818cf8", "#34d399"];',
    'function _currentMtTraceMapData() { return null; }',
    'function _drawTraceRouteOnMap() {}',
    'function updateMapMarkers() {}',
    'const mapLockCalls = [];',
    'function setMapLock(v) { mapLockCalls.push(v); }',
    'function _snrLineColor(snr) { if (snr == null) return "#a78bfa"; if (snr >= 0) return "#4ade80"; if (snr >= -10) return "#facc15"; return "#f87171"; }',
    'function _mcAltHopLabelClear() {}',
    'function escHtml(s) { return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }',
    'function _mcHopConfidenceLabel() { return ""; }',
    'function _distanceLabel(km) { return Math.round(km) + " km"; }',
    // Overlay manager stubs (every other overlay closer must exist when _overlayDefs() runs).
    'function _lastMapPanel() { return null; }',
    'function _closeLastMapPanel() {}',
    'function _closeMcSenseDetail() {}',
    'function closeMapDM() {}',
    'function closeAlertsPanel() {}',
    'function _closePowerMenu() {}',
    'function _closeLiveColsMenu() {}',
    'function _closeMcAdvertMenu() {}',
    'function _closeEmojiPicker() {}',
    'function _closeMapLayerPanel() {}',
    'function _closeHopPopover() {}',
    'function _closeFloatingById() {}',
    'function _tocHideMentionDropdown() {}',
    'function tocHideMissionSuggestions() {}',
    'function closeOmIntro() {}',
    'function closeOmManual() {}',
    'function closePolarCustomize() {}',
    'function _tocPickTemplateClose() {}',
    'function mcDeleteCancel() {}',
    'function closeNodeCleanupModal() {}',
    'function srConfirmCancel() {}',
    'function closeModal() {}',
    'function closeCPicker() {}',
    'function alertClose() {}',
    'function confirmCancel() {}',
    // MC activity path helpers/state.
    'function _mcFreshPath(entry) { return entry && entry.pathResult ? entry.pathResult : null; }',
    'function _mcSenseRadioPos() { return [46.0, 14.0]; }',
    'function _mcGuessLine(entry, rLat, rLon) { return { points: [[rLat, rLon], [entry.lat, entry.lon]], kind: "advert" }; }',
    'function centerMcOnMap() {}',
    'function _mcSetAltCopyStatus() {}',
    'function _mcSetAltCopyActive() {}',
    'function _mtClearSelectedRoute() {}',
    'function findMcContactByKeyPrefix() { return null; }',
    'function _mcAdvertHopLabel(entry, compact) { return compact ? "direct" : "Direct, no repeater"; }',
    'function _mcAltPathMeta() { return null; }',
    'function _mcContactSeenLabel() { return "-"; }',
    'function _mcRawHopHashesForEntry() { return []; }',
    'function _mcLogHopListHtml() { return ""; }',
    'function _mcAltPathsHtml() { return ""; }',
    'function _mcLogTs(e) { return e.ts || "12:00:00"; }',
    'function _mcSenseLogEntrySearchText(e) { return String(e.name || ""); }',
    'function mcPathHopColor() { return "#3b82f6"; }',
    'function _mcRememberShownPath(entry, pathResult) { if (entry && pathResult && typeof entry === "object") _mcShownPathByEntry.set(entry, pathResult); }',
    extractFunction(src, '_mcSortedPathHops'),
    extractFunction(src, '_mcPathDistanceFractions'),
    extractFunction(src, '_mcPathPieceStyle'),
    extractFunction(src, '_mcSegmentPixelLength'),
    extractFunction(src, '_mcChevronCount'),
    extractFunction(src, '_mcWingArm'),
    extractFunction(src, '_mcWingLatLngs'),
    extractFunction(src, '_mcPathSegmentSnr'),
    extractFunction(src, '_mcPathPointSnr'),
    extractFunction(src, '_mcPathWarningText'),
    extractFunction(src, '_mcPathWarnIndex'),
    extractFunction(src, '_mcHopTooltipHtml'),
    extractFunction(src, 'showMcHoverPath'),
    // Overlay manager (real).
    extractFunction(src, '_overlayClassOpen'),
    extractFunction(src, '_overlayClassVisible'),
    extractFunction(src, '_overlayShown'),
    extractFunction(src, '_overlayModalBox'),
    extractFunction(src, '_closeDetailPanel'),
    extractFunction(src, '_overlayDefs'),
    extractFunction(src, '_overlayPickModeActive'),
    extractFunction(src, '_overlayTopmost'),
    extractFunction(src, '_overlayTargetInsideBox'),
    extractFunction(src, '_overlayTargetInTrigger'),
    extractFunction(src, '_overlayHandleOutsideClick'),
    // Detail pop-up and list renderers (real).
    extractFunction(src, '_mcDetailResizableKind'),
    extractFunction(src, '_mcDetailVisibleMapBounds'),
    extractFunction(src, '_mcDetailClampSize'),
    extractFunction(src, '_mcDetailReadSize'),
    extractFunction(src, '_mcDetailWriteSize'),
    extractFunction(src, '_mcDetailSuspendMapDrag'),
    extractFunction(src, '_mcDetailRestoreMapDrag'),
    extractFunction(src, '_mcDetailRefreshMapPopupAnchor'),
    extractFunction(src, '_mcDetailInitResize'),
    extractFunction(src, '_mcDetailApplySize'),
    extractFunction(src, '_showLogEntryDetail'),
    extractFunction(src, 'renderMcSenseLog'),
    extractFunction(src, '_mcLogClick'),
    // Real map move/zoom/dragstart handlers from initMap().
    mapEventsBlock,
    `return {
       click: _mcLogClick,
       closeDetail: _closeDetailPanel,
       outsideClick: _overlayHandleOutsideClick,
       show: showMcHoverPath,
       setEntries: list => { _mcSenseLogEntries = list; },
       refreshWith: entry => {
         if (_mcLogPinnedIdx !== null) _mcLogPinnedIdx++;
         _mcSenseLogEntries.unshift(entry);
         if (_mcSenseLogEntries.length > 200) _mcSenseLogEntries.pop();
         renderMcSenseLog();
       },
       applyDetailSize: kind => {
         panel.dataset.detailKind = kind;
         _mcDetailApplySize(panel, kind);
       },
       resizableKind: _mcDetailResizableKind,
       state: () => ({
         pinned: _mcLogPinnedIdx,
         activePath: _mcActiveHoverPath,
         hoverLines: _mcHoverLines,
         labels: _mcHoverHopLabels,
         mapLocks: mapLockCalls,
       }),
       panel, titleEl, bodyEl, logEl, map: FAKE_MAP, handleEl: HANDLE_EL,
       sizeKey: MC_DETAIL_SIZE_KEY, minW: MC_DETAIL_MIN_W, minH: MC_DETAIL_MIN_H,
       defaultWidth: MC_DETAIL_DEFAULT_WIDTH, defaultMaxHeight: MC_DETAIL_DEFAULT_MAX_HEIGHT,
     };`,
  ].join('\n');
  const api = new Function('FAKE_L', 'FAKE_MAP', 'document', 'STORAGE', 'window',
    'panel', 'titleEl', 'bodyEl', 'logEl', 'HANDLE_EL', code)(
    FAKE_L, fakeMap, doc, storage, { innerWidth: 1024, innerHeight: 768 },
    panel, titleEl, bodyEl, logEl, handleEl);
  return { api, panel, titleEl, logEl, handleEl, fakeMap, store };
}

const P1 = [[46.000, 14.000], [46.050, 14.050], [46.100, 14.100]];
const P2 = [[45.000, 15.000], [45.050, 15.050], [45.100, 15.100]];
const P3 = [[44.000, 13.000], [44.050, 13.050], [44.100, 13.100]];

function advertEntry(name, id, P, lat, lon, ts) {
  return {
    kind: 'advert', name, id, radioId: 'r1', typeIdx: 2, hopLen: 2, hopStr: '2 hops',
    pathKnown: true, rawPath: 'aabbccdd', pathHashSize: 2, partial: false,
    lat, lon, ts, ts_epoch: 100, pathResult: { points: P, kind: 'advert', partial: false, hops: [] },
  };
}

const e1 = advertEntry('RPTR ALPHA', 'aa11', P1, 46.100, 14.100, '12:00:01');
const e2 = advertEntry('RPTR BETA', 'bb22', P2, 45.100, 15.100, '12:00:02');
const e3 = advertEntry('RPTR GAMMA', 'cc33', P3, 44.100, 13.100, '12:00:03');

const { api, panel, titleEl } = buildHarness();
api.setEntries([e1, e2]);

// Target helpers mirror what the real DOM gives a capture click.
const mapDom = { id: 'map' };
function mapTarget() {
  return { closest(sel) {
    return String(sel || '').split(',').map(s => s.trim()).includes('#map') ? mapDom : null;
  } };
}
function logTarget() {
  return { closest(sel) {
    return String(sel || '').includes('#sense-mc-log') ? api.logEl : null;
  } };
}
const awayTarget = { closest() { return null; } };

function hasLatPrefix(prefix) {
  return api.map.layers.some(l => {
    const pts = l.latlngs && l.latlngs.length ? l.latlngs : (l.latlng ? [l.latlng] : []);
    return JSON.stringify(pts).includes(prefix);
  });
}
function assertPinned(where) {
  assert(panel.style.display !== 'none', `${where}: the activity pop-up must stay open`);
  assert(panel.dataset.detailKind === 'mc-log', `${where}: panel must still show an MC activity entry`);
  const st = api.state();
  assert(st.pinned !== null, `${where}: the activity entry must stay pinned`);
  assert(st.hoverLines.length > 0, `${where}: the drawn path layers must stay on the map`);
  assert(hasLatPrefix('46.'), `${where}: path for RPTR ALPHA must still be on the map`);
}

// ── 1. Open the first activity entry: path + pop-up appear ─────────────────
api.click(0);
assert(panel.style.display !== 'none', 'clicking an MC activity entry must open the detail pop-up');
assert(panel.dataset.detailKind === 'mc-log', 'the pop-up must be in MC activity detail mode');
assert(titleEl.textContent === 'RPTR ALPHA', `pop-up title must name the entry, got ${titleEl.textContent}`);
assert(api.state().hoverLines.length > 0, 'clicking an MC activity entry must draw its path');
assert(hasLatPrefix('46.'), 'the first path must be drawn on the map');
assert(!hasLatPrefix('45.'), 'only the clicked entry path may be drawn');
assert(api.state().pinned === 0, 'the clicked entry must be pinned');
assert(api.map.pannedTo && Math.abs(api.map.pannedTo[0] - 46.1) < 1e-9,
  'opening an entry keeps its existing single pan to the contact');

// ── 2. Map move/zoom/drag events keep path + pop-up ────────────────────────
for (const ev of ['move', 'zoom', 'dragstart', 'movestart', 'zoomstart', 'moveend', 'zoomend']) {
  api.map.fire(ev);
  assertPinned(`after map ${ev}`);
}
assert(api.state().mapLocks.includes(false), 'dragstart still unlocks the map lock');
assert(hasLatPrefix('46.'), 'zoomend redraws the same path, not the other entry');
assert(!hasLatPrefix('45.'), 'zoomend must not draw another entry path');

// ── 3. A click on the empty map (and on a Leaflet control inside #map) ─────
api.outsideClick({ target: mapTarget() });
assertPinned('after a map click');
api.outsideClick({ target: { closest(sel) { return String(sel).includes('#map') ? mapDom : null; } } });
assertPinned('after a map zoom-button click');

// ── 4. The activity list refreshes with a new entry ────────────────────────
api.refreshWith(e3);
assertPinned('after an activity-list refresh');
assert(api.state().pinned === 1, `the pin must follow the entry across a refresh (got ${api.state().pinned})`);
assert(api.logEl.innerHTML.includes('RPTR GAMMA'), 'the refreshed activity list must render the new entry');
assert(api.logEl.innerHTML.includes('RPTR ALPHA'), 'the refreshed activity list must keep the pinned entry row');

// ── 5. A second entry replaces the first path + pop-up ─────────────────────
// Entries are now [GAMMA, ALPHA, BETA]; click BETA at index 2.
api.outsideClick({ target: logTarget() });  // clicking inside the log is the trigger
assertPinned('after clicking inside the activity log trigger');
api.click(2);
assert(panel.style.display !== 'none', 'the pop-up must stay open for the second entry');
assert(titleEl.textContent === 'RPTR BETA', `second entry must replace the pop-up, got ${titleEl.textContent}`);
assert(api.state().pinned === 2, 'the second entry must be pinned');
assert(api.state().hoverLines.length > 0, 'the second path must be drawn');
assert(hasLatPrefix('45.'), 'the second path must be on the map');
assert(!hasLatPrefix('46.'), 'the first path must be removed when the second entry is opened');
assert(!hasLatPrefix('44.'), 'untouched third entry must not be drawn');

// ── 6. The pop-up X closes it AND removes the path ─────────────────────────
assert(/<div id="mc-statusreq-panel"[\s\S]*?class="surface-close"[^>]*onclick="_closeDetailPanel\(\)"/.test(tpl),
  'the activity pop-up X must call _closeDetailPanel()');
api.closeDetail();  // what the X onclick runs
assert(panel.style.display === 'none', 'X must hide the activity pop-up');
assert(api.state().pinned === null, 'X must clear the pinned entry');
assert(api.state().hoverLines.length === 0, 'X must remove the path layers');
assert(api.map.layers.length === 0, 'no path layer may remain on the map after X');
assert(api.state().activePath === null, 'X must clear the active path');

// ── 7. Scan/neighbours still close on a map click; Ping is sticky (S555-Q) ──
panel.dataset.detailKind = 'mc-neighbors';
panel.style.display = '';
api.outsideClick({ target: mapTarget() });
assert(panel.style.display === 'none', 'a neighbours pop-up must still close on a map click');
panel.dataset.detailKind = 'mc-ping';
panel.style.display = '';
api.outsideClick({ target: mapTarget() });
assert(panel.style.display !== 'none', 'a ping pop-up must stay open on a map click (S555-Q)');

// ── 8. Clicking away from the map (e.g. another tab) still closes as today ─
api.click(1);  // ALPHA, now at index 1
assertPinned('after reopening ALPHA');
api.outsideClick({ target: awayTarget });
assert(panel.style.display === 'none', 'a click away from the map must still close the pop-up');
assert(api.state().hoverLines.length === 0, 'a click away from the map must still remove the path');

// ── 9. MT sense entries share #mc-statusreq-panel -> same sticky behavior ──
panel.dataset.detailKind = 'mt-sense';
panel.style.display = '';
api.outsideClick({ target: mapTarget() });
assert(panel.style.display !== 'none', 'an MT sense detail pop-up shares the panel and must stay on a map click');
api.outsideClick({ target: awayTarget });
assert(panel.style.display === 'none', 'an MT sense detail pop-up must still close away from the map');

// ══ S555 follow-up: resizable MC activity / MT sense pop-up ════════════════
// Fresh harness so the sticky checks above keep their exact state.
const R = buildHarness();
R.api.setEntries([e1, e2]);
const rp = R.panel;
const rh = R.handleEl;
let layerPopupUpdates = 0;
const layerPopup = { isOpen: () => true, update: () => { layerPopupUpdates++; } };
R.api.map._popup = { update: () => { R.api.map.popupUpdates++; } };
R.api.map._popupLayers = [{ getPopup: () => layerPopup }];

function pev(over) {
  return Object.assign({
    pointerId: 1, pointerType: 'mouse', button: 0, clientX: 500, clientY: 400,
    prevented: 0, stopped: 0,
    preventDefault() { this.prevented++; },
    stopPropagation() { this.stopped++; },
  }, over || {});
}
function handleHandler(type) {
  const fns = rh._listeners[type];
  assert(fns && fns.length, `resize grip must listen for ${type}`);
  return fns[0];
}

// ── 10. Default open: resizable grip appears, no stored size -> today's size ─
R.api.click(0);
assert(rp.style.display !== 'none', 'resize harness: the activity pop-up must be open');
assert(rp.classList.contains('mc-detail-resizable'), 'MC activity pop-up must get the resizable class');
assert(R.api.resizableKind('mc-log') && R.api.resizableKind('mt-sense') && R.api.resizableKind('mc-ping'),
  'MC activity, its MT sense twin and Ping are resizable');
assert(!R.api.resizableKind('mc-scan-live') && !R.api.resizableKind('mc-neighbors'),
  'scan/neighbours panel contents are not resizable');
assert(rp.style.width === R.api.defaultWidth,
  `no stored size must keep today's default width, got ${rp.style.width}`);
assert(R.store[R.api.sizeKey] == null, 'no size is stored just by opening the pop-up');
assert(rp.style.overflowY === 'hidden',
  'resizable panel stops scrolling itself so the body scrolls and the grip stays pinned');

// ── 11. Pointer drag resizes within min/max, disables map drag while dragging ─
const hDown = handleHandler('pointerdown');
const hMove = handleHandler('pointermove');
const hUp = handleHandler('pointerup');
const hCancel = handleHandler('pointercancel');
assert(rh._listeners.lostpointercapture && rh._listeners.lostpointercapture.length,
  'resize grip must also end cleanly on lost pointer capture');
assert(!rh._listeners.mousedown && !rh._listeners.touchstart,
  'resize grip uses pointer events only (mouse and touch share one path)');

let evDown = pev({ pointerId: 7, clientX: 500, clientY: 400 });
hDown(evDown);
assert(evDown.prevented >= 1 && evDown.stopped >= 1,
  'handle pointerdown must prevent default page pan and stop propagation');
assert(rh._captures.includes(7), 'handle pointerdown must capture the pointer');
assert(R.api.map.draggingEnabled === false && R.api.map.dragDisables === 1,
  'map dragging must be disabled while the handle is held');
assert(rp.style.boxSizing === 'border-box', 'resized panel switches to border-box so width is the visible size');
assert(rp.style.width === '490px' && rp.style.height === '300px',
  `drag start keeps the current rectangle, got ${rp.style.width} x ${rp.style.height}`);
const anchorBefore = rp.getBoundingClientRect();

// Top-left grip: drag UP-LEFT by 80x60 (negative dx/dy) -> grows to 570x360,
// and the fixed right/bottom anchor edge does not move.
hMove(pev({ pointerId: 7, clientX: 420, clientY: 340 }));
assert(rp.style.width === '570px' && rp.style.height === '360px',
  `mouse drag up-left grows the pop-up, got ${rp.style.width} x ${rp.style.height}`);
const anchorGrown = rp.getBoundingClientRect();
assert(anchorGrown.right === anchorBefore.right && anchorGrown.bottom === anchorBefore.bottom,
  'the bottom-right anchor edge stays where it is while the top-left grows');
assert(anchorGrown.left < anchorBefore.left && anchorGrown.top < anchorBefore.top,
  'the top-left corner moves up/left when the pop-up grows');
assert(R.api.map.draggingEnabled === false, 'map dragging stays disabled during the drag');

// A different pointer id must not move it.
hMove(pev({ pointerId: 9, clientX: 0, clientY: 0 }));
assert(rp.style.width === '570px' && rp.style.height === '360px',
  'a different pointer id cannot resize the pop-up');

// Oversized drag up-left clamps to the visible map area (700x500 here).
hMove(pev({ pointerId: 7, clientX: -5000, clientY: -5000 }));
assert(rp.style.width === '700px' && rp.style.height === '500px',
  `oversized drag clamps to the map area, got ${rp.style.width} x ${rp.style.height}`);

// Undersized drag down-right clamps to the minimum so X + first lines stay usable.
hMove(pev({ pointerId: 7, clientX: 6000, clientY: 6000 }));
assert(rp.style.width === R.api.minW + 'px' && rp.style.height === R.api.minH + 'px',
  `undersized drag clamps to the minimum, got ${rp.style.width} x ${rp.style.height}`);

// Choose 580x350 (up-left by 90x50 from the 490x300 start), and check the
// Leaflet popup anchor refresh fired on resize.
const beforePopupUpdates = R.api.map.popupUpdates;
hMove(pev({ pointerId: 7, clientX: 410, clientY: 350 }));
assert(rp.style.width === '580px' && rp.style.height === '350px',
  `chosen drag size is 580x350, got ${rp.style.width} x ${rp.style.height}`);
assert(R.api.map.popupUpdates > beforePopupUpdates && layerPopupUpdates > 0,
  'resizing refreshes open Leaflet popup anchors (update())');

// pointerup restores map dragging, releases capture and stores the size.
hUp(pev({ pointerId: 7, clientX: 410, clientY: 350 }));
assert(R.api.map.draggingEnabled === true && R.api.map.dragEnables === 1,
  'map dragging must be restored after the handle drag');
assert(rh._releases.includes(7), 'pointerup releases pointer capture');
assert(R.store[R.api.sizeKey] === JSON.stringify({ w: 580, h: 350 }),
  `chosen size must be stored under ${R.api.sizeKey}, got ${R.store[R.api.sizeKey]}`);

// No resize after pointerup.
hMove(pev({ pointerId: 7, clientX: 100, clientY: 100 }));
assert(rp.style.width === '580px' && rp.style.height === '350px',
  'pointermove after pointerup must not resize');

// ── 12. Stored size is reused next time the pop-up opens ────────────────────
R.api.closeDetail();
assert(rp.style.display === 'none', 'X hides the resized pop-up as before');
R.api.click(0);
assert(rp.style.width === '580px' && rp.style.height === '350px',
  `reopened pop-up must reuse the stored size, got ${rp.style.width} x ${rp.style.height}`);
assert(rp.classList.contains('mc-detail-resizable'), 'reopened pop-up is resizable again');

// ── 13. A stored size that does not fit the current window is clamped ───────
R.store[R.api.sizeKey] = JSON.stringify({ w: 99999, h: 99999 });
R.api.closeDetail();
R.api.click(0);
assert(rp.style.width === '700px' && rp.style.height === '500px',
  `oversized stored size clamps to the map area, got ${rp.style.width} x ${rp.style.height}`);

R.store[R.api.sizeKey] = JSON.stringify({ w: 10, h: 10 });
R.api.closeDetail();
R.api.click(0);
assert(rp.style.width === R.api.minW + 'px' && rp.style.height === R.api.minH + 'px',
  `undersized stored size clamps to the minimum, got ${rp.style.width} x ${rp.style.height}`);

// ── 14. Touch pointer drag works and pointercancel restores map dragging ────
R.store[R.api.sizeKey] = JSON.stringify({ w: 500, h: 320 });
R.api.closeDetail();
R.api.click(0);
let touchDown = pev({ pointerId: 11, pointerType: 'touch', clientX: 500, clientY: 400 });
hDown(touchDown);
assert(R.api.map.draggingEnabled === false, 'touch drag disables map dragging too');
assert(rh._captures.includes(11), 'touch pointer is captured on the grip');
hMove(pev({ pointerId: 11, pointerType: 'touch', clientX: 480, clientY: 390 }));
assert(rp.style.width === '520px' && rp.style.height === '330px',
  `touch drag up-left grows the pop-up, got ${rp.style.width} x ${rp.style.height}`);
hUp(pev({ pointerId: 11, pointerType: 'touch', clientX: 480, clientY: 390 }));
assert(R.api.map.draggingEnabled === true, 'touch pointerup restores map dragging');
assert(R.store[R.api.sizeKey] === JSON.stringify({ w: 520, h: 330 }),
  'touch-chosen size is remembered');

// A right mouse button press must not start a resize or disable the map.
const dragDisablesBefore = R.api.map.dragDisables;
hDown(pev({ pointerId: 12, button: 2, clientX: 500, clientY: 400 }));
assert(R.api.map.dragDisables === dragDisablesBefore && R.api.map.draggingEnabled === true,
  'a non-left mouse button must not start a resize');

// pointercancel ends the drag and restores map dragging too.
hDown(pev({ pointerId: 13, clientX: 500, clientY: 400 }));
assert(R.api.map.draggingEnabled === false, 'new drag disables map dragging');
hCancel({ pointerId: 13 });
assert(R.api.map.draggingEnabled === true, 'pointercancel restores map dragging');
assert(rh._releases.includes(13), 'pointercancel releases pointer capture');

// ── 15. After a resize the pop-up stays through map pan/zoom ────────────────
R.store[R.api.sizeKey] = JSON.stringify({ w: 580, h: 350 });
R.api.closeDetail();
R.api.click(0);
for (const ev of ['move', 'zoom', 'dragstart', 'movestart', 'zoomstart', 'moveend', 'zoomend']) {
  R.api.map.fire(ev);
  assert(rp.style.display !== 'none', `resized pop-up stays open after map ${ev}`);
  assert(rp.style.width === '580px' && rp.style.height === '350px',
    `resize survives map ${ev}`);
}

// ── 16. Ping shares the resizable size; scan/neighbours keep default ────────
R.api.applyDetailSize('mc-ping');
assert(rp.classList.contains('mc-detail-resizable'), 'ping pop-up must be resizable (S555-Q)');
assert(rp.style.width === '580px' && rp.style.height === '350px',
  `ping pop-up reuses the same stored size, got ${rp.style.width} x ${rp.style.height}`);
R.api.applyDetailSize('mc-scan-live');
assert(!rp.classList.contains('mc-detail-resizable'), 'scan pop-up must not be resizable');
assert(rp.style.width === R.api.defaultWidth && rp.style.height === '' &&
       rp.style.maxHeight === R.api.defaultMaxHeight && rp.style.boxSizing === '' &&
       rp.style.overflowY === 'auto',
  `scan pop-up must keep the default sizing, got ${rp.style.width} / ${rp.style.height}`);
R.api.applyDetailSize('mt-sense');
assert(rp.classList.contains('mc-detail-resizable'), 'MT sense twin gets the same resizable mode');
assert(rp.style.width === '580px' && rp.style.height === '350px',
  `MT sense twin reuses the same stored size, got ${rp.style.width} x ${rp.style.height}`);

// ── 17. Markup, CSS and call sites ──────────────────────────────────────────
assert(/<div id="mc-statusreq-panel"[\s\S]*?<div id="mc-statusreq-head"[\s\S]*?<div id="mc-statusreq-body"[\s\S]*?<div id="mc-detail-resize-handle"/.test(tpl),
  'the resize grip must sit inside the MC detail panel after its body, under a head row');
assert(/id="mc-detail-resize-handle"[^>]*class="mc-detail-resize-handle"[^>]*title="Drag to resize"/.test(tpl),
  'the grip must be labelled for dragging');
const gripCss = (css.match(/#mc-detail-resize-handle\s*\{([^}]*)\}/) || [])[1] || '';
assert(gripCss, '#mc-detail-resize-handle CSS rule exists');
assert(/position:\s*absolute/.test(gripCss) && /left:\s*0/.test(gripCss) && /top:\s*0/.test(gripCss),
  'the grip sits at the top-left corner of the pop-up');
assert(!/right:\s*0/.test(gripCss) && !/bottom:\s*0/.test(gripCss),
  'the grip is not at the old bottom-right corner');
const gripW = parseInt((gripCss.match(/width:\s*(\d+)px/) || [])[1], 10);
const gripH = parseInt((gripCss.match(/height:\s*(\d+)px/) || [])[1], 10);
assert(gripW >= 40 && gripH >= 40, `the grip is finger-sized (>=40x40), got ${gripW}x${gripH}`);
assert(/touch-action:\s*none/.test(gripCss), 'the grip sets touch-action: none');
assert(/cursor:\s*nwse-resize/.test(gripCss), 'the grip shows the diagonal resize cursor');
const gripAfter = (css.match(/#mc-detail-resize-handle::after\s*\{([^}]*)\}/) || [])[1] || '';
assert(/linear-gradient/.test(gripAfter) && /left:\s*6px/.test(gripAfter) && /top:\s*6px/.test(gripAfter),
  'the grip has the diagonal hatch drawn in the top-left corner');
assert(!/right:\s*6px/.test(gripAfter) && !/bottom:\s*6px/.test(gripAfter),
  'the hatch is not drawn in the old bottom-right corner');
// The head row reserves room for the 44px grip so it never covers the title;
// the X stays pinned to the right.
const headCss = (css.match(/#mc-statusreq-panel\.mc-detail-resizable #mc-statusreq-head\s*\{([^}]*)\}/) || [])[1] || '';
assert(headCss && /padding-left:\s*(\d+)px/.test(headCss) &&
  parseInt((headCss.match(/padding-left:\s*(\d+)px/) || [])[1], 10) >= 30,
  'the head row leaves room for the top-left grip so the title is not covered');
const headTitleCss = (css.match(/#mc-statusreq-panel\.mc-detail-resizable #mc-statusreq-title\s*\{([^}]*)\}/) || [])[1] || '';
assert(/min-width:\s*0/.test(headTitleCss) && /overflow-wrap:\s*anywhere/.test(headTitleCss),
  'the title wraps inside the reserved head row instead of pushing the X out');
const headCloseCss = (css.match(/#mc-statusreq-panel\.mc-detail-resizable #mc-statusreq-head \.surface-close\s*\{([^}]*)\}/) || [])[1] || '';
assert(/flex-shrink:\s*0/.test(headCloseCss), 'the X stays visible at the top-right');
const panelCss = (css.match(/#mc-statusreq-panel\.mc-detail-resizable\s*\{([^}]*)\}/) || [])[1] || '';
assert(/flex-direction:\s*column/.test(panelCss) && /overflow:\s*hidden/.test(panelCss),
  'resizable panel is a column so the grip and head stay put');
const bodyCss = (css.match(/#mc-statusreq-panel\.mc-detail-resizable #mc-statusreq-body\s*\{([^}]*)\}/) || [])[1] || '';
assert(/overflow:\s*auto/.test(bodyCss) && /min-height:\s*0/.test(bodyCss) && /flex:\s*1/.test(bodyCss),
  'body fills the resized pop-up height and scrolls only when taller');
assert(/overflow-wrap:\s*anywhere/.test(bodyCss) && /word-break:\s*break-word/.test(bodyCss),
  'body text re-fits/wraps to the new width instead of clipping');
assert(/#mc-statusreq-panel\.mc-detail-resizable #mc-statusreq-body th,[\s\S]*?#mc-statusreq-body td\s*\{[^}]*white-space:\s*normal\s*!important/.test(css),
  'table label cells wrap in the resizable pop-up (no nowrap clipping)');
assert(/#mc-statusreq-panel\.mc-detail-resizable #mc-statusreq-body \.contact-detail-grid\s*\{[^}]*fit-content\(45%\)/.test(css),
  'MT sense key/value grid reflows to the new width');
assert(/#mc-statusreq-panel\.mc-detail-resizable #mc-statusreq-body \.mc-hop-focus-name,[\s\S]*?\.mc-hop-focus-id[\s\S]*?\{[^}]*overflow:\s*visible/.test(css),
  'long hop names/paths wrap instead of being ellipsized away');
assert(!/white-space:nowrap/.test(extractFunction(src, '_showLogEntryDetail').match(/const td = \(label, val\) =>[\s\S]*?;\n/)[0]),
  'MC activity table cells no longer force nowrap');
assert(!/white-space:nowrap/.test(extractFunction(src, '_mcPingRenderResult').match(/const td = \(label, val\) =>[\s\S]*?;\n/)[0]),
  'Ping table cells no longer force nowrap');
assert(!/white-space:nowrap/.test(extractFunction(src, '_mcPingStatusRowsHtml').match(/const td = \(label, val\) =>[\s\S]*?;\n/)[0]),
  'Guest status table cells no longer force nowrap');
assert(/#mc-statusreq-panel\.mc-detail-resizable #mc-detail-resize-handle\s*\{\s*display:\s*block/.test(css),
  'the grip is shown only in resizable detail modes');
assert(extractFunction(src, '_showLogEntryDetail').includes("_mcDetailApplySize(panel, 'mc-log')"),
  'MC activity detail applies the resizable mode/size');
assert(extractFunction(src, '_showMtSenseEntryDetail').includes("_mcDetailApplySize(panel, 'mt-sense')"),
  'MT sense twin applies the same resizable mode/size');
assert(extractFunction(src, 'doMcPing').includes("_mcDetailApplySize(panel, 'mc-ping')"),
  'ping pop-up applies the shared resizable mode/size');
assert(extractFunction(src, 'doMcNeighbors').includes("_mcDetailApplySize(panel, 'mc-neighbors')"),
  'neighbours pop-up resets to the default size');
assert(extractFunction(src, '_mcScanLiveShow').includes("_mcDetailApplySize(panel, 'mc-scan-live')"),
  'scan live pop-up resets to the default size');
assert(extractFunction(src, 'showMcScanResults').includes("_mcDetailApplySize(panel, 'mc-scan-results')"),
  'scan results pop-up resets to the default size');

console.log('ok: MC activity path + pop-up stay through map moves/zooms/clicks and list refresh; only X clears them; a second entry replaces them; the pop-up resizes from its top-left grip (mouse + touch, bottom-right anchored), clamps to the map area, remembers its size, re-fits its content and restores the map drag');
