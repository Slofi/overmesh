// S543 round OM-L — the MC own node in lists looks like the MT own node:
// its real name only, no YOU badge, sorted by the same rule as MT.
//
// Filip (after 2026.12.15.3): "change the YOU to the actual nodes name pls" +
// "same as on the MT side..".
//
// The map POPUPS keep their YOU tag on both MT and MC; only the list places
// (Nodes Live, History, Sense MC contact card) drop it.
//
// Drives the REAL static/js/app.js in a DOM/Leaflet sandbox:
//  - Nodes Live own row: SELF_INFO name, no YOU, no mc-own-badge; Share=self;
//  - sorting equals MT's rule: sortedLive() pins local, then favourites/rest;
//  - History own row: real name, no YOU; last-heard order + fav-first, no pin;
//  - Sense MC contact card: real name, no YOU; Share/protection intact;
//  - MT and MC map popups (single + cluster) still carry the YOU tag;
//  - ARMED: putting the YOU badge back -> FAIL "MC own node still shows YOU in Nodes".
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
    setAttribute() {},
    removeAttribute() {},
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
  const OLD_KEY = 'aaaabbbbccccdddd'.repeat(4);
  const OWN_ID = FULL_KEY.slice(0, 12);
  const OTHER_ID = OTHER_KEY.slice(0, 12);
  const OLD_ID = OLD_KEY.slice(0, 12);
  const NOW = Math.floor(Date.now() / 1000);
  mcLastStatus = {
    era3: { id: 'era3', name: 'ERA-3 radio', node_name: 'ERA-3 Škocjan', status: 'connected',
            public_key: FULL_KEY, lat: 46.05, lon: 14.5, contacts: 2, max_contacts: 350 },
    t114: { id: 't114', name: 'T114', node_name: 'T114 node', status: 'disconnected',
            public_key: OTHER_KEY, lat: null, lon: null },
  };
  mcContacts = {
    era3: {
      [OTHER_ID]: { id: OTHER_ID, full_key: OTHER_KEY, long_name: 'Krvavec RPTR', short_name: 'KRVA',
                    type: 1, latitude: 46.1, longitude: 14.6, last_heard_ts: NOW - 10,
                    last_seen_ts: NOW - 10, last_seen: '10s ago', source_state: 'live', network: 'mc' },
      [OLD_ID]: { id: OLD_ID, full_key: OLD_KEY, long_name: 'Alpine RPTR', short_name: 'ALPI',
                  type: 1, latitude: 46.2, longitude: 14.7, last_heard_ts: NOW - 300,
                  last_seen_ts: NOW - 300, last_seen: '5m ago', source_state: 'live', network: 'mc' },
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

const SCENARIO = `
  const failures = [];
  const check = (cond, msg) => { if (!cond) failures.push(msg); };

  // 1. Nodes Live: real SELF_INFO name, no YOU badge
  renderLive();
  const liveHtml = document.getElementById('live-tbody').innerHTML;
  const ownRow = rowFor(liveHtml, OWN_ID);
  check(!!ownRow, 'MC own node missing from Nodes');
  check(ownRow.includes('ERA-3 Škocjan'), 'MC own node must show its real name in Nodes');
  check(!/mc-own-badge/.test(ownRow) && !/>YOU</.test(ownRow), 'MC own node still shows YOU in Nodes');
  check(ownRow.includes("openMcSelfShare('era3')") && !ownRow.includes('doMcDm(') && !ownRow.includes('deleteMcContact('),
        'own node Share/protection must stay (OM-E)');

  // 2. Sorting equals MT's rule: sortedLive() pins local above the rest (even
  //    when its name sorts last), then favourites, then the rest.
  liveSort = { col: 'long_name', dir: 1 };
  favFirst = false;
  const mtSorted = sortedLive([
    { id: 'mt-remote', long_name: 'AAA Remote', is_local: false, last_heard_ts: NOW - 10 },
    { id: 'mt-local',  long_name: 'ZZZ MT Own', is_local: true,  last_heard_ts: NOW },
  ]);
  const mtOwnFirstByName = !!(mtSorted[0] && mtSorted[0].id === 'mt-local');
  check(mtOwnFirstByName, 'MT sortedLive() must pin local first (rule reference)');

  const savedOwnName = mcLastStatus.era3.node_name;
  const savedOtherName = mcContacts.era3[OTHER_ID].long_name;
  mcLastStatus.era3.node_name = 'ZZZ MC Own';
  mcContacts.era3[OTHER_ID].long_name = 'AAA Remote';
  renderLive();
  const liveByName = document.getElementById('live-tbody').innerHTML;
  const mcOwnFirstByName = liveByName.indexOf('data-id="' + OWN_ID + '"') < liveByName.indexOf('data-id="' + OTHER_ID + '"');
  check(mcOwnFirstByName === mtOwnFirstByName,
        'MC own row order by name must equal MT rule (got own-first=' + mcOwnFirstByName + ', MT=' + mtOwnFirstByName + ')');
  mcLastStatus.era3.node_name = savedOwnName;
  mcContacts.era3[OTHER_ID].long_name = savedOtherName;

  // By last heard like the others: own (just now) above Krvavec (10 s) above Alpine (5 min)
  liveSort = { col: 'last_heard_ts', dir: -1 };
  favFirst = true;
  renderLive();
  const liveByHeard = document.getElementById('live-tbody').innerHTML;
  const pOwn = liveByHeard.indexOf('data-id="' + OWN_ID + '"');
  const pOther = liveByHeard.indexOf('data-id="' + OTHER_ID + '"');
  const pOld = liveByHeard.indexOf('data-id="' + OLD_ID + '"');
  check(pOwn >= 0 && pOwn < pOther && pOther < pOld,
        'MC own row must sort by last heard like the others (got positions ' + [pOwn, pOther, pOld].join(',') + ')');

  // 3. History: real name, no YOU, no Delete; MT rule = favourite first then
  //    last heard, no local-node pin.
  _renderHistoryRows([]);
  const histHtml = document.getElementById('history-tbody').innerHTML;
  const histOwn = histRowFor(histHtml, 'ERA-3 Škocjan');
  check(!!histOwn, 'own node must appear in History while connected');
  check(histOwn.includes('ERA-3 Škocjan'), 'History own row must show its real name');
  check(!/mc-own-badge/.test(histOwn) && !/>YOU</.test(histOwn), 'MC own node still shows YOU in History');
  check(!histOwn.includes('deleteMcContact('), 'History own row must not offer Delete');
  const hOwn = histHtml.indexOf('ERA-3 Škocjan');
  const hOther = histHtml.indexOf('Krvavec RPTR');
  const hOld = histHtml.indexOf('Alpine RPTR');
  check(hOwn >= 0 && hOwn < hOther && hOther < hOld,
        'History own row must sort by last heard like the others (got positions ' + [hOwn, hOther, hOld].join(',') + ')');
  mcFavs[OTHER_ID] = true;
  dbFavFirst = true;
  _renderHistoryRows([]);
  const histFavHtml = document.getElementById('history-tbody').innerHTML;
  check(histFavHtml.indexOf('Krvavec RPTR') < histFavHtml.indexOf('ERA-3 Škocjan'),
        'History own row must not be pinned above favourites (MT rule)');
  delete mcFavs[OTHER_ID];

  // 4. Real name follows SELF_INFO (not hardcoded)
  mcLastStatus.era3.node_name = 'Škocjan Nova';
  renderLive();
  check(rowFor(document.getElementById('live-tbody').innerHTML, OWN_ID).includes('Škocjan Nova'),
        'Nodes own row must use the SELF_INFO name');
  _renderHistoryRows([]);
  check(histRowFor(document.getElementById('history-tbody').innerHTML, 'Škocjan Nova').includes('Škocjan Nova'),
        'History own row must use the SELF_INFO name');
  mcLastStatus.era3.node_name = savedOwnName;

  // 5. Sense MC contact card (showMcContactPopup): real name, no YOU;
  //    Share self link + protections kept.
  showMcContactPopup({ stopPropagation() {}, clientX: 10, clientY: 10 }, OWN_ID, 'era3', 'ERA-3 Škocjan');
  const popupHtml = document.getElementById('mc-contact-popup').innerHTML;
  check(popupHtml.includes('ERA-3 Škocjan'), 'own contact card must show its real name');
  check(!popupHtml.includes('YOU'), 'MC own node still shows YOU in contact card');
  check(popupHtml.includes("openMcSelfShare('era3')"), 'own contact card must keep Share (self share)');
  check(!popupHtml.includes('doMcDm(') && !popupHtml.includes('doMcPing(') && !popupHtml.includes('openMcRemoteManage('),
        'own contact card must keep hiding DM/Ping/Manage');

  // 6. Map POPUPS keep the YOU tag on both MT and MC (single + cluster)
  const mtLocal = { id: '!mtloc', long_name: 'ERA-1', short_name: 'ERA1', is_local: true,
                    latitude: 46.05, longitude: 14.5, last_heard_ts: NOW, radio_id: 'r1', hw_model: 'RAK' };
  const mtPop = nodePopupHtml(mtLocal);
  check(mtPop.includes('>YOU<'), 'MT single map popup must still show the YOU tag');
  mapMarkers = {}; clusterMarkers = {}; mapShowMt = true; mapLabels = false;
  updateMapMarkers([
    mtLocal,
    { id: '!mtrem', long_name: 'Remote', short_name: 'REM', is_local: false,
      latitude: 46.05, longitude: 14.5, last_heard_ts: NOW - 5, radio_id: 'r1' },
  ]);
  const mtClusterPopups = Object.values(clusterMarkers).filter(m => m && m._popup).map(m => m._popup);
  check(mtClusterPopups.some(p => p.includes('>YOU<')), 'MT cluster map popup must still show the YOU tag');
  mapShowMt = false;

  mcMapMarkers = []; mcClusterMarkers = {}; mcMapMarkerById = {};
  renderMcMapMarkers();
  const mcOwnMarker = mcMapMarkers.find(m => (m._omMcMapData || {}).full_key === FULL_KEY);
  check(!!mcOwnMarker && String(mcOwnMarker._popup || '').includes('YOU'),
        'MC single map popup must still show the YOU tag');
  const ownContact = _mcOwnContact('era3');
  const mcClusterItem = ownContact ? _mcClusterItemHtml(ownContact) : '';
  check(mcClusterItem.includes('YOU'), 'MC cluster map popup must still show the YOU tag');

  return failures;
`;

// ── Main behaviour ───────────────────────────────────────────────────────────
console.log('running main OM-L scenario...');
const failures = runScenario(COMMON_SETUP + SCENARIO);
assert(Array.isArray(failures), 'scenario did not return failures array');
assert(failures.length === 0, failures.join('; '));
console.log('ok: MC own node in Nodes/History/Sense card shows its name only (no YOU), sorts like MT, popups keep YOU');

// ── ARMED: put the YOU badge back -> FAIL "MC own node still shows YOU in Nodes" ──
const liveNameLine = "        const name   = mcContactNameHtml(c, c.long_name || c.name || c.id || '?', c._rid);";
assert(src.includes(liveNameLine), 'ARM setup: Live own-row name line not found in renderLive');
const badBadgeSrc = src.replace(liveNameLine,
  "        const name   = mcContactNameHtml(c, c.long_name || c.name || c.id || '?', c._rid)\n" +
  "          + (isLocal ? ' <span class=\"mc-own-badge\" title=\"This radio\\'s own node\">YOU</span>' : '');");
assert(badBadgeSrc !== src, 'ARM setup: badge mutation did not change source');
const armBadge = runScenario(COMMON_SETUP + SCENARIO, badBadgeSrc);
assert(Array.isArray(armBadge), 'ARM: scenario did not return an array');
assert(armBadge.length === 1 && armBadge[0] === 'MC own node still shows YOU in Nodes',
  'ARM: putting the YOU badge back must FAIL "MC own node still shows YOU in Nodes"; got ' +
  JSON.stringify(armBadge) + ', want ["MC own node still shows YOU in Nodes"]');
console.log('ARMED ok: putting the YOU badge back -> got ["MC own node still shows YOU in Nodes"] (FAIL as required)');

// ── ARMED 2: drop the MT-style local pin -> FAIL the sorting-equality check ──
const pinLine = "      const _pinMcLocal = (arr) => [...arr.filter(c => c.is_local), ...arr.filter(c => !c.is_local)];";
assert(src.includes(pinLine), 'ARM 2 setup: _pinMcLocal line not found in renderLive');
const unpinnedSrc = src.replace(pinLine, "      const _pinMcLocal = (arr) => arr;");
assert(unpinnedSrc !== src, 'ARM 2 setup: pin mutation did not change source');
const armPin = runScenario(COMMON_SETUP + SCENARIO, unpinnedSrc);
assert(Array.isArray(armPin), 'ARM 2: scenario did not return an array');
assert(armPin.length === 1 &&
  armPin[0] === 'MC own row order by name must equal MT rule (got own-first=false, MT=true)',
  'ARM 2: dropping the MT-style pin must FAIL the sorting-equality check; got ' +
  JSON.stringify(armPin) + ', want ["MC own row order by name must equal MT rule (got own-first=false, MT=true)"]');
console.log('ARMED 2 ok: dropping the MT-style local pin -> got ' + JSON.stringify(armPin) + ' (FAIL as required)');

console.log('ok: S543 OM-L — MC own node uses its name in lists like the MT own node (armed)');
