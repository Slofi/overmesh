// S543 round OM-E — the MC radio's OWN node appears like the MT own node.
//
// Drives the REAL static/js/app.js in a tiny DOM/Leaflet sandbox with a fake
// connected MC radio + SELF_INFO (public_key, node_name, lat/lon):
//  - the own node row appears in the MC Nodes list by its real name only (no
//    YOU badge after OM-L), pinned like MT's local row, and is found by search;
//  - the map gets ONE own marker only when lat/lon are set (non-zero), marked
//    like the MT local node (blue pulse) with a YOU popup; no duplicate green
//    radio marker at the same spot;
//  - the header Contacts count excludes it (radio truth);
//  - History shows the own row by its real name only and offers no Delete;
//  - no DM / Route / Ping / Manage / Add-to-radio / Delete actions on it;
//    Share uses the OM-D self share route; popup hides the same actions;
//  - disconnected -> the own node is absent from list/history/map;
//  - a contact with the same full key is shown once (dedupe by full key).
//
// ARMED:
//  - dropping the own-node injection -> FAIL "MC own node missing from Nodes"
//  - counting the own node as a contact -> FAIL "MC own node counted as a contact"
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO = path.join(__dirname, '..');
const fullSrc = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const initAt = fullSrc.indexOf('// ── Init ──');
if (initAt < 0) throw new Error('could not find the Init section in app.js');
const src = fullSrc.slice(0, initAt);

function makeClassList() {
  const set = new Set();
  return {
    add: (...c) => c.forEach(x => set.add(x)),
    remove: (...c) => c.forEach(x => set.delete(x)),
    toggle: (c, force) => {
      const on = force === undefined ? !set.has(c) : !!force;
      if (on) set.add(c); else set.delete(c);
      return on;
    },
    contains: c => set.has(c),
  };
}

function makeElement(id) {
  return {
    id,
    style: {},
    dataset: {},
    classList: makeClassList(),
    textContent: '',
    innerHTML: '',
    value: '',
    checked: false,
    disabled: false,
    hidden: false,
    offsetHeight: 0,
    offsetWidth: 0,
    scrollHeight: 0,
    scrollTop: 0,
    getBoundingClientRect: () => ({ top: 0, left: 0, bottom: 0, right: 0, width: 0, height: 0 }),
    appendChild() {},
    removeChild() {},
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    focus() {},
    click() {},
    close() {},
    getContext: () => null,
  };
}

function makeSandbox() {
  const elements = new Map();
  const created = [];
  function el(id) {
    if (!elements.has(id)) elements.set(id, makeElement(id));
    return elements.get(id);
  }
  const storage = new Map(Object.entries({
    activeTab: 'nodes',
    mapShowMc: '1',
    mapShowMt: '0',
    mcHide: '0',
  }));
  function FakeLayer() {}
  FakeLayer.prototype.addTo = function () { return this; };
  FakeLayer.prototype.on = function () { return this; };
  FakeLayer.prototype.off = function () { return this; };
  FakeLayer.prototype.setStyle = function () { return this; };
  FakeLayer.prototype.remove = function () {};
  function SubLayer() {}
  SubLayer.prototype = FakeLayer.prototype;
  FakeLayer.extend = function () { return SubLayer; };
  const L = {
    TileLayer: FakeLayer,
    Layer: FakeLayer,
    Control: FakeLayer,
    divIcon: opts => ({ opts }),
    icon: opts => ({ opts }),
    point: (x, y) => ({ x, y }),
    marker: (latlng, opts) => ({
      _latlng: latlng,
      _opts: opts || {},
      _popup: '',
      _tooltip: '',
      bindPopup(p) { this._popup = p; return this; },
      bindTooltip(t) { this._tooltip = t; return this; },
      addTo() { return this; },
      on() { return this; },
      closeTooltip() { return this; },
      openTooltip() { return this; },
      openPopup() { return this; },
      closePopup() { return this; },
      setLatLng() { return this; },
      setIcon() { return this; },
      setPopupContent(p) { this._popup = p; return this; },
      setTooltipContent(t) { this._tooltip = t; return this; },
      setZIndexOffset() { return this; },
      getLatLng() { return { lat: latlng[0], lng: latlng[1] }; },
      getElement() { return null; },
    }),
    polyline: () => ({
      addTo() { return this; },
      bindPopup() { return this; },
      setStyle() { return this; },
      getBounds() { return { isValid: () => false }; },
      remove() {},
    }),
    circle: () => ({
      addTo() { return this; },
      bindPopup() { return this; },
      setStyle() { return this; },
    }),
    layerGroup: () => ({
      addTo() { return this; },
      clearLayers() {},
      addLayer() {},
    }),
  };
  L.TileLayer.prototype = { addTo() { return this; }, on() { return this; } };
  L.Layer.prototype = { extend() { return L.TileLayer; } };
  L.Control.prototype = { extend() { return L.TileLayer; }, addTo() { return this; } };

  const document = {
    body: makeElement('body'),
    documentElement: makeElement('html'),
    getElementById: id => {
      if (elements.has(id)) return elements.get(id);
      const c = created.find(x => x && x.id === id);
      if (c) return c;
      return el(id);
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: tag => {
      const e = makeElement(tag);
      created.push(e);
      return e;
    },
    createTextNode: () => ({}),
    addEventListener() {},
    removeEventListener() {},
  };
  const sandbox = {
    console,
    L,
    window: null,
    document,
    localStorage: {
      getItem: k => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: k => storage.delete(k),
    },
    navigator: { setAppBadge() {}, clearAppBadge() {}, clipboard: { writeText: () => Promise.resolve() } },
    fetch: () => new Promise(() => {}),
    setTimeout: () => 0,
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
    requestAnimationFrame: () => 0,
    cancelAnimationFrame: () => {},
    Event: class {},
    CustomEvent: class {},
    TextEncoder,
    TextDecoder,
    Blob: class {},
    URL: { createObjectURL: () => '', revokeObjectURL: () => {} },
    Notification: undefined,
    ResizeObserver: class { observe() {} disconnect() {} },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  sandbox.window.addEventListener = () => {};
  sandbox.window.removeEventListener = () => {};
  sandbox.window.setTimeout = sandbox.setTimeout;
  sandbox.window.clearTimeout = sandbox.clearTimeout;
  sandbox.window.setInterval = sandbox.setInterval;
  sandbox.window.clearInterval = sandbox.clearInterval;
  sandbox.window.requestAnimationFrame = sandbox.requestAnimationFrame;
  sandbox.window.innerWidth = 1280;
  sandbox.window.innerHeight = 800;
  sandbox.window.devicePixelRatio = 1;
  sandbox.window.location = { href: '' };
  sandbox.window.BASE_PATH = '';
  sandbox.window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
  return sandbox;
}

const COMMON_SETUP = `
  document.getElementById('sense-panel').style.display = 'none';
  document.getElementById('sense-log-panel').style.display = 'none';
  leafletMap = {
    addLayer() { return this; }, removeLayer() { return this; }, hasLayer() { return true; },
    invalidateSize() {}, getZoom() { return 12; }, setView() { return this; }, flyTo() { return this; },
    closePopup() {}, openPopup() {}, latLngToLayerPoint() { return { x: 0, y: 0 }; },
    layerPointToLatLng() { return { lat: 0, lng: 0 }; }, getCenter() { return { lat: 46, lng: 14 }; },
  };
  const FULL_KEY = '0123456789abcdef'.repeat(4);
  const OTHER_KEY = 'fedcba9876543210'.repeat(4);
  const OWN_ID = FULL_KEY.slice(0, 12);
  const OTHER_ID = OTHER_KEY.slice(0, 12);
  const NOW = Math.floor(Date.now() / 1000);
  mcLastStatus = {
    era3: { id: 'era3', name: 'ERA-3 radio', node_name: 'ERA-3 Škocjan', status: 'connected',
            public_key: FULL_KEY, lat: 46.05, lon: 14.5, contacts: 1, max_contacts: 350 },
    t114: { id: 't114', name: 'T114', node_name: 'T114 node', status: 'disconnected',
            public_key: OTHER_KEY, lat: null, lon: null },
  };
  mcContacts = {
    era3: {
      [OTHER_ID]: { id: OTHER_ID, full_key: OTHER_KEY, long_name: 'Krvavec RPTR', short_name: 'KRVA',
                    type: 1, latitude: 46.1, longitude: 14.6, last_heard_ts: NOW - 10,
                    last_seen_ts: NOW - 10, last_seen: '10s ago', source_state: 'live', network: 'mc' },
    },
  };
  activeMcRadioId = 'era3';
  mapShowMc = true;
  mapShowMt = false;
  currentTab = 'nodes';
  currentView = 'live';
  favFirst = true;
  liveSort = { col: 'last_heard_ts', dir: -1 };
  mcFavs = {};
  mcIgnored = new Set();
  mcNotesCache = {};
  mcMessages = [];
  historyShowMc = true;
  mcShowIgnored = false;
  dbFavFirst = true;
  function rowFor(html, id) {
    return html.split('<tr').find(chunk => chunk.includes('data-id="' + id + '"')) || '';
  }
  function histRowFor(html, name) {
    return html.split('<tr').find(chunk => chunk.includes(name)) || '';
  }
`;

function runScenario(scenario, srcText = src) {
  const sandbox = makeSandbox();
  const wrapped = srcText + '\n;(function(){\n' + scenario + '\n})()';
  return vm.runInNewContext(wrapped, sandbox, { filename: 'app.js+scenario' });
}

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

// ── Main behaviour ───────────────────────────────────────────────────────────
console.log('running main OM-E scenario...');
const failures = runScenario(COMMON_SETUP + `
  const failures = [];
  const check = (cond, msg) => { if (!cond) failures.push(msg); };
  const alerts = [];
  showAlert = function (msg) { alerts.push(String(msg)); };

  // 1. Own node row in the MC Nodes list, marked as own, actions guarded
  renderLive();
  const liveHtml = document.getElementById('live-tbody').innerHTML;
  const ownRow = rowFor(liveHtml, OWN_ID);
  const otherRow = rowFor(liveHtml, OTHER_ID);
  check(!!ownRow, 'MC own node missing from Nodes');
  check(ownRow.includes('ERA-3 Škocjan') && !/mc-own-badge/.test(ownRow) && !/>YOU</.test(ownRow),
        'own node row must show its real name only, no YOU badge (OM-L)');
  check(/openMcSelfShare\\('era3'\\)/.test(ownRow) && />Share</.test(ownRow),
        'Share on the own node must use OM-D self share (openMcSelfShare(era3))');
  check(!/doMcDm\\(/.test(ownRow), 'own node row must not offer DM');
  check(!/openMcRouteEditor\\(/.test(ownRow), 'own node row must not offer Route editor');
  check(!/doMcPing\\(/.test(ownRow), 'own node row must not offer Ping');
  check(!/openMcRemoteManage\\(/.test(ownRow), 'own node row must not offer Manage');
  check(!/storeMcContact\\(/.test(ownRow), 'own node row must not offer Add to radio');
  check(!/deleteMcContact\\(/.test(ownRow), 'own node row must not offer Delete');
  check(/doMcDm\\(/.test(otherRow) && /openMcRouteEditor\\(/.test(otherRow) && /doMcPing\\(/.test(otherRow),
        'ordinary contact row must keep its actions');
  check(/deleteMcContact\\(/.test(otherRow), 'ordinary contact row must keep Delete');
  check(liveHtml.indexOf('data-id="' + OWN_ID + '"') < liveHtml.indexOf('data-id="' + OTHER_ID + '"'),
        'own node must be pinned above normal MC contacts');
  check(/MC: 2/.test(document.getElementById('nodes-count').textContent || ''),
        'MC nodes list count should include the own row (got ' + document.getElementById('nodes-count').textContent + ')');

  // 2. Search finds the own node (Nodes tab)
  document.getElementById('node-search').value = 'era-3';
  renderLive();
  check(!!rowFor(document.getElementById('live-tbody').innerHTML, OWN_ID),
        'Nodes search must find the own node');
  document.getElementById('node-search').value = 'krvavec';
  renderLive();
  check(!rowFor(document.getElementById('live-tbody').innerHTML, OWN_ID),
        'Nodes search must filter the own node out when it does not match');
  document.getElementById('node-search').value = '';
  renderLive();

  // 3. Header Contacts count excludes the own node (radio truth)
  function headerCountErrors() {
    updateHeaderMcCount();
    const html = document.getElementById('header-mc-count').innerHTML;
    const m = html.match(/Contacts:[^0-9]*(\\d+)/);
    const got = m ? Number(m[1]) : null;
    if (got !== 1) return ['MC own node counted as a contact: got ' + got + ', want 1'];
    return [];
  }
  check(headerCountErrors().length === 0, headerCountErrors().join('; '));

  // 4. History row: marked own, no Delete
  _renderHistoryRows([]);
  const histHtml = document.getElementById('history-tbody').innerHTML;
  const histOwn = histRowFor(histHtml, 'ERA-3 Škocjan');
  check(!!histOwn, 'own node must appear in History while connected');
  check(histOwn.includes('ERA-3 Škocjan') && !/mc-own-badge/.test(histOwn) && !/>YOU</.test(histOwn),
        'History own row must show its real name only, no YOU badge (OM-L)');
  check(!/deleteMcContact\\(/.test(histOwn), 'History own row must not offer Delete');

  // 5. Map marker only when lat/lon are set, marked like MT local, one marker
  mcMapMarkers = []; mcClusterMarkers = {}; mcMapMarkerById = {};
  renderMcMapMarkers();
  const ownMarkers = mcMapMarkers.filter(m => (m._omMcMapData || {}).full_key === FULL_KEY);
  check(ownMarkers.length === 1, 'map must get exactly one own-node marker, got ' + ownMarkers.length);
  if (ownMarkers.length) {
    const om = ownMarkers[0]._omMcMapData || {};
    const iconHtml = ownMarkers[0]._opts.icon && ownMarkers[0]._opts.icon.opts
      ? ownMarkers[0]._opts.icon.opts.html : '';
    const pop = ownMarkers[0]._popup || '';
    check(om.is_local === true, 'map own marker data must be is_local');
    check(/map-node-pulse/.test(iconHtml), 'map own marker must use the MT local icon (pulse)');
    check(pop.includes('YOU'), 'map own popup must show YOU');
    check(pop.includes("openMcSelfShare('era3')"), 'map own popup Share must use self share');
    check(!pop.includes('doMcDm') && !pop.includes('doMcPing') && !pop.includes('openMcRouteEditor') && !pop.includes('deleteMcContact'),
          'map own popup must not offer DM/Ping/Path/Delete');
  }
  check(!mcMapMarkers.some(m => (m._omMcMapData || {})._kind === 'radio'),
        'no duplicate MC Radio green marker at the own position');

  // lat/lon unset (zero) -> no own marker and no fallback radio marker at 0,0
  mcLastStatus.era3.lat = 0; mcLastStatus.era3.lon = 0;
  mcMapMarkers = []; mcClusterMarkers = {}; mcMapMarkerById = {};
  renderMcMapMarkers();
  check(!mcMapMarkers.some(m => (m._omMcMapData || {}).full_key === FULL_KEY),
        'no own map marker when lat/lon are zero/unset');
  check(!mcMapMarkers.some(m => Number(m._latlng && m._latlng[0]) === 0 && Number(m._latlng && m._latlng[1]) === 0),
        'no map marker at 0,0 for the own radio');
  check(mcMapMarkers.length === 1, 'the ordinary contact marker stays; expected 1, got ' + mcMapMarkers.length);
  mcLastStatus.era3.lat = 46.05; mcLastStatus.era3.lon = 14.5;

  // 6. Contact popup on the own node: name only (no YOU), Share, no DM/Ping/Manage
  showMcContactPopup({ stopPropagation() {}, clientX: 10, clientY: 10 }, OWN_ID, 'era3', 'ERA-3 Škocjan');
  const popupHtml = document.getElementById('mc-contact-popup').innerHTML;
  check(popupHtml.includes('ERA-3 Škocjan') && !popupHtml.includes('YOU'),
        'own contact popup must show its real name only, no YOU badge (OM-L)');
  check(popupHtml.includes("openMcSelfShare('era3')"), 'own contact popup must offer Share (self share)');
  check(!popupHtml.includes('doMcDm') && !popupHtml.includes('doMcPing') && !popupHtml.includes('openMcRemoteManage'),
        'own contact popup must not offer DM/Ping/Manage');

  // 7. Delete and cleanup paths skip the own node
  alerts.length = 0;
  deleteMcContact(OWN_ID, 'ERA-3 Škocjan', 'era3');
  check(alerts.some(a => /own node/i.test(a)), 'deleteMcContact must refuse the own node');
  check(!document.getElementById('mc-delete-modal').classList.contains('open'),
        'delete popup must not open for the own node');
  const origQsa = document.querySelectorAll;
  const ownCb = { dataset: { id: OWN_ID, radio: 'era3', network: 'mc' }, checked: true };
  document.querySelectorAll = function (sel) {
    if (sel === '.node-cleanup-cb' || sel === '.node-cleanup-cb:checked') return [ownCb];
    return [];
  };
  alerts.length = 0;
  commitNodeCleanup('all');
  document.querySelectorAll = origQsa;
  check(alerts.includes('There is nothing to delete.'),
        'cleanup commit must skip the own node (got alerts ' + JSON.stringify(alerts) + ')');

  // 8. Dedupe by full key: a real contact with the same key is shown once, as own
  mcContacts.era3[OWN_ID] = { id: OWN_ID, full_key: FULL_KEY, long_name: 'Old self', short_name: 'OLD',
                              type: 2, latitude: 1, longitude: 2, last_advert: 100, is_local: false };
  const deduped = _mcDedupeContacts({ onlyConnected: true });
  const sameKey = deduped.filter(c => String(c.full_key || '').toLowerCase() === FULL_KEY);
  check(sameKey.length === 1, 'contact with the same full key must be shown once, got ' + sameKey.length);
  if (sameKey.length) {
    check(sameKey[0].is_local === true, 'the deduped own row must be marked local');
    check(sameKey[0].long_name === 'ERA-3 Škocjan',
          'the deduped own row must be built from self info, got ' + sameKey[0].long_name);
  }
  delete mcContacts.era3[OWN_ID];

  // 9. Disconnected -> absent from list, history, map and dedupe (even stale cache)
  mcLastStatus.era3.status = 'disconnected';
  mcContacts.era3[OWN_ID] = { id: OWN_ID, full_key: FULL_KEY, long_name: 'ERA-3 Škocjan', short_name: 'ERA-',
                              type: 1, latitude: 46.05, longitude: 14.5, is_local: true,
                              last_seen_ts: NOW, source_state: 'live' };
  renderLive();
  check(!rowFor(document.getElementById('live-tbody').innerHTML, OWN_ID),
        'disconnected -> own node must be absent from the Nodes list');
  _renderHistoryRows([]);
  check(!histRowFor(document.getElementById('history-tbody').innerHTML, 'ERA-3 Škocjan'),
        'disconnected -> own node must be absent from History');
  mcMapMarkers = []; mcClusterMarkers = {}; mcMapMarkerById = {};
  renderMcMapMarkers();
  check(!mcMapMarkers.some(m => (m._omMcMapData || {}).full_key === FULL_KEY),
        'disconnected -> own node must be absent from the map');
  renderLive();
  check(!rowFor(document.getElementById('live-tbody').innerHTML, OWN_ID),
        'disconnected -> own node must be absent from the Nodes list');
  delete mcContacts.era3[OWN_ID];
  mcLastStatus.era3.status = 'connected';

  return failures;
`);

assert(Array.isArray(failures), 'scenario did not return failures array');
assert(failures.length === 0, failures.join('; '));
console.log('ok: MC own node in Nodes/History/map/search/popup, actions guarded, counts and cleanup honest');

// ── ARMED 1: drop the own-node injection -> FAIL "MC own node missing from Nodes" ──
const ownInjectionBlock = "      const own = _mcOwnContact(rid);\n      if (!own) return;";
assert(src.includes(ownInjectionBlock), 'ARM setup: own-node injection block not found in _mcDedupeContacts');
const noOwnSrc = src.replace(ownInjectionBlock,
  "      const own = null;\n      if (!own) return;");
assert(noOwnSrc !== src, 'ARM setup: mutation did not change source');
const armMiss = runScenario(COMMON_SETUP + `
  const errs = [];
  leafletMap = leafletMap || {};
  mcLastStatus.era3.status = 'connected';
  mcContacts = { era3: {} };
  renderLive();
  const html = document.getElementById('live-tbody').innerHTML;
  if (!rowFor(html, FULL_KEY.slice(0, 12))) errs.push('MC own node missing from Nodes');
  return errs;
`, noOwnSrc);
assert(Array.isArray(armMiss), 'ARM 1: scenario did not return an array');
assert(armMiss.length === 1 && armMiss[0] === 'MC own node missing from Nodes',
  'ARM 1: dropping the own-node injection must FAIL "MC own node missing from Nodes"; got ' +
  JSON.stringify(armMiss) + ', want ["MC own node missing from Nodes"]');
console.log('ARMED 1 ok: dropping own-node injection -> got ["MC own node missing from Nodes"] (FAIL as required)');

// ── ARMED 2: count the own node as a contact -> FAIL ─────────────────────────
const countLine = "const total = _mcDedupeContacts({ onlyConnected: true }).filter(c => !c.is_local).length;";
assert(src.includes(countLine), 'ARM setup: updateHeaderMcCount own-node exclusion line not found');
const badCountSrc = src.replace(countLine,
  "const total = _mcDedupeContacts({ onlyConnected: true }).length;");
assert(badCountSrc !== src, 'ARM setup: count mutation did not change source');
const armCount = runScenario(COMMON_SETUP + `
  const errs = [];
  updateHeaderMcCount();
  const html = document.getElementById('header-mc-count').innerHTML;
  const m = html.match(/Contacts:[^0-9]*(\\d+)/);
  const got = m ? Number(m[1]) : null;
  if (got !== 1) errs.push('MC own node counted as a contact: got ' + got + ', want 1');
  return errs;
`, badCountSrc);
assert(Array.isArray(armCount) && armCount.length === 1 &&
  /MC own node counted as a contact: got 2, want 1/.test(armCount[0]),
  'ARM 2: counting the own node as a contact must FAIL with got 2, want 1; got ' +
  JSON.stringify(armCount));
console.log('ARMED 2 ok: counting own node as contact -> got ' + JSON.stringify(armCount) + ' (FAIL as required)');

console.log('ok: S543 OM-E — MC radio own node mirrors the MT local node (armed)');
