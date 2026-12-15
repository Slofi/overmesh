// S543 round OM-MT2 — MT Neighbour Info in the UI (popup + map links + settings).
//
// Drives the REAL static/js/app.js in a fake DOM and pins:
//  - node popup "Hears directly": neighbour name from NodeDB (else the id),
//    SNR with the app's snr-good/ok/bad colouring, report age;
//  - the exact empty text when the node has no report;
//  - "Heard directly by": the reverse lookup (which reporters list this node);
//  - map "Neighbour links": off by default, only when the toggle is on AND MT
//    is the visible network (MT pill / Sense focus), only between nodes that
//    both have positions, SNR colour/opacity, tooltip "A hears B: SNR x dB,
//    n min ago";
//  - reports older than 24 h are hidden from popup and map;
//  - Settings -> Meshtastic shows the own radio's Neighbor Info module state
//    (enabled + interval) read-only with the "other nodes only report if
//    their module is on" hint;
//  - ARMED: drawing without the toggle FAILS ("draw without the toggle");
//    keeping stale neighbours in the popup FAILS ("stale neighbours kept").
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO = path.join(__dirname, '..');
const fullSrc = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const initAt = fullSrc.indexOf('// ── Init ──');
if (initAt < 0) throw new Error('could not find the Init section in app.js');
const src = fullSrc.slice(0, initAt);

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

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
    children: [],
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
    setAttribute(k, v) { this['attr_' + k] = v; },
    removeAttribute() {},
    focus() {},
    click() {},
    close() {},
    getContext: () => null,
    prepend(node) { this.children.unshift(node); },
    remove() {},
  };
}

function makeSandbox() {
  const elements = new Map();
  const created = [];
  function el(id) {
    if (!elements.has(id)) elements.set(id, makeElement(id));
    return elements.get(id);
  }
  const storage = new Map(Object.entries({ activeTab: 'nodes' }));
  const mapLayers = new Set();
  const lineLog = [];
  const mapState = {
    removeLayer(l) { mapLayers.delete(l); },
    hasLayer(l) { return mapLayers.has(l); },
    addLayer(l) { mapLayers.add(l); },
    setView() {}, fitBounds() {}, getZoom() { return 12; },
    closePopup() {}, openPopup() {},
    latLngToLayerPoint: () => ({ x: 0, y: 0 }),
    layerPointToLatLng: () => ({ lat: 0, lng: 0 }),
  };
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
    TileLayer: FakeLayer, Layer: FakeLayer, Control: FakeLayer,
    divIcon: opts => ({ opts }), icon: opts => ({ opts }),
    point: (x, y) => ({ x, y }),
    marker: (latlng, opts) => ({
      _latlng: latlng, _opts: opts || {}, _popup: '', _tooltip: '',
      bindPopup(p) { this._popup = p; return this; },
      bindTooltip(t) { this._tooltip = t; return this; },
      addTo() { return this; }, on() { return this; },
      closeTooltip() { return this; }, openTooltip() { return this; },
      openPopup() { return this; }, closePopup() { return this; },
      setLatLng() { return this; }, setIcon() { return this; },
      setPopupContent(p) { this._popup = p; return this; },
      setTooltipContent(t) { this._tooltip = t; return this; },
      setZIndexOffset() { return this; },
      getLatLng() { return { lat: latlng[0], lng: latlng[1] }; },
      getElement() { return null; },
    }),
    polyline: (latlngs, opts) => {
      const line = {
        _latlngs: latlngs, _opts: opts || {}, _tooltip: '', _addedTo: null,
        bindTooltip(t) { this._tooltip = t; return this; },
        addTo(map) { this._addedTo = map; mapLayers.add(this); return this; },
        setStyle(s) { Object.assign(this._opts, s); return this; },
        getBounds() { return { isValid: () => false }; },
        remove() { mapLayers.delete(this); },
      };
      lineLog.push(line);
      return line;
    },
    circle: () => ({ addTo() { return this; }, bindPopup() { return this; }, setStyle() { return this; } }),
    layerGroup: () => ({
      addTo() { return this; }, clearLayers() {}, addLayer() {},
      getBounds() { return { pad: () => ({ isValid: () => false }) }; },
    }),
  };
  L.TileLayer.prototype = { addTo() { return this; }, on() { return this; }, bindTooltip() { return this; }, bindPopup() { return this; }, setStyle() { return this; } };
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
    console, L, window: null, document,
    localStorage: {
      getItem: k => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: k => storage.delete(k),
    },
    navigator: { setAppBadge() {}, clearAppBadge() {}, clipboard: { writeText: () => Promise.resolve() } },
    fetch: () => new Promise(() => {}),
    setTimeout: () => 0, clearTimeout: () => {},
    setInterval: () => 0, clearInterval: () => {},
    requestAnimationFrame: () => 0, cancelAnimationFrame: () => {},
    Event: class {}, CustomEvent: class {},
    TextEncoder, TextDecoder, Blob: class {},
    URL: { createObjectURL: () => '', revokeObjectURL: () => {} },
    Notification: undefined,
    ResizeObserver: class { observe() {} disconnect() {} },
    __mapLayers: mapLayers, __lineLog: lineLog, __mapState: mapState,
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

const SCENARIO = `
  const failures = [];
  const check = (cond, msg) => { if (!cond) failures.push(msg); };
  const NOW = Math.floor(Date.now() / 1000);
  const mapLayers = __mapLayers;
  const lineLog = __lineLog;
  leafletMap = __mapState;
  // Map context: Sense panel closed so \`_effectiveMapShowMt()\` follows the MT pill.
  document.getElementById('sense-panel').style.display = 'none';
  activeRadioId = 'era1';

  allNodes = [
    { id: '!11223344', node_num: 0x11223344, radio_id: 'era1', long_name: 'Reporter', short_name: 'REPR',
      role: 'ROUTER', hops_away: 0, last_heard_ts: NOW - 60, latitude: 46.0, longitude: 14.4 },
    { id: '!a1b2c36a', node_num: 0xa1b2c36a, radio_id: 'era1', long_name: 'Alpha', short_name: 'ALPH',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 100, latitude: 46.1, longitude: 14.5 },
    { id: '!c0ffee6a', node_num: 0xc0ffee6a, radio_id: 'era1', long_name: 'Bravo', short_name: 'BRAV',
      role: 'CLIENT', hops_away: 2, last_heard_ts: NOW - 200, latitude: 46.2, longitude: 14.6 },
    { id: '!d00d116b', node_num: 0xd00d116b, radio_id: 'era1', long_name: 'NoPos', short_name: 'NOPO',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 300, latitude: null, longitude: null },
    { id: '!deadbeef', node_num: 0xdeadbeef, radio_id: 'era1', long_name: '!deadbeef', short_name: '?',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 400, latitude: 46.3, longitude: 14.7 },
  ];

  const reports = [
    { radio_id: 'era1', reporter_id: '!11223344', reporter_name: 'Reporter',
      received_ts: NOW - 300, neighbors: [
        { node_id: '!a1b2c36a', name: 'Alpha', snr: 7.5 },
        { node_id: '!c0ffee6a', name: 'Bravo', snr: -12.25 },
        { node_id: '!d00d116b', name: 'NoPos', snr: 0.5 },
      ] },
    { radio_id: 'era1', reporter_id: '!c0ffee6a', reporter_name: 'Bravo',
      received_ts: NOW - 60, neighbors: [
        { node_id: '!a1b2c36a', name: 'Alpha', snr: 3.25 },
      ] },
  ];
  mtNeighborData = { reports, heard_by: {}, max_age_secs: 86400, loaded_at: NOW };

  // ── 1. toggle is off by default (the real global initialized from storage) ──
  check(mapShowNeighborLinks === false,
    'got mapShowNeighborLinks ' + mapShowNeighborLinks + ', want false (off by default)');
  check(srcHasNeighbourToggle, 'map layer panel must create #map-neighbor-links-btn');

  // ── 2. node popup: Hears directly + age + SNR colour + id fallback ────────
  const repNode = allNodes[0];
  const popup = nodePopupHtml(repNode);
  check(popup.includes('Hears directly'), 'popup missing Hears directly: ' + popup);
  check(popup.includes('Alpha') && popup.includes('Bravo'),
    'popup must list Alpha and Bravo: ' + popup);
  check(popup.includes('snr-good') && popup.includes('7.5 dB'),
    'SNR 7.5 must use snr-good colouring: ' + popup);
  check(popup.includes('snr-bad') && popup.includes('-12.25 dB'),
    'SNR -12.25 must use snr-bad colouring: ' + popup);
  check(popup.includes('5m ago'), 'popup must show the report age (5m ago): ' + popup);

  // Unknown neighbour id falls back to the id, and a newer report from the
  // same reporter replaces the previous neighbour list in the popup.
  const replacedReports = [
    { radio_id: 'era1', reporter_id: '!11223344', reporter_name: 'Reporter', received_ts: NOW - 30,
      neighbors: [{ node_id: '!99998888', name: '!99998888', snr: 1.0 }] },
    reports[1],
  ];
  mtNeighborData = { reports: replacedReports, heard_by: {}, max_age_secs: 86400, loaded_at: NOW };
  const popupReplaced = nodePopupHtml(repNode);
  check(popupReplaced.includes('!99998888') && !popupReplaced.includes('Alpha'),
    'newer report must replace old neighbours (stale neighbours kept?): ' + popupReplaced);
  mtNeighborData = { reports, heard_by: {}, max_age_secs: 86400, loaded_at: NOW };

  // ── 3. node popup: no report -> exact message ──────────────────────────────
  const emptyPopup = nodePopupHtml(allNodes[4]);
  check(emptyPopup.includes('No neighbour report from this node (its Neighbor Info module is off or it has not reported yet)'),
    'missing report must show the exact empty message: ' + emptyPopup);

  // ── 4. reverse lookup: who lists Alpha ─────────────────────────────────────
  const alphaPopup = nodePopupHtml(allNodes[1]);
  const heardByIdx = alphaPopup.indexOf('Heard directly by');
  check(heardByIdx >= 0, 'popup missing Heard directly by: ' + alphaPopup);
  const heardByHtml = alphaPopup.slice(heardByIdx);
  check(heardByHtml.includes('Reporter') && heardByHtml.includes('Bravo'),
    'reverse lookup must list both reporters (Reporter and Bravo): ' + heardByHtml);
  check(heardByHtml.includes('7.5 dB') && heardByHtml.includes('3.25 dB'),
    'reverse lookup must carry each reporter SNR: ' + heardByHtml);

  // ── 5. map links: toggle ON, MT visible, both endpoints positioned ─────────
  lineLog.length = 0; mapLayers.clear();
  mapShowMt = true;
  mapShowNeighborLinks = true;
  renderMtNeighborLinks();
  // Reporter->Alpha, Reporter->Bravo, Bravo->Alpha are positioned; NoPos is skipped.
  const drawn = lineLog.filter(l => mapLayers.has(l));
  check(drawn.length === 3,
    'got ' + drawn.length + ' lines, want 3 (only positioned pairs): ' +
    JSON.stringify(drawn.map(l => l._latlngs)));
  const alphaLine = drawn.find(l => l._tooltip.includes('Reporter hears Alpha'));
  check(!!alphaLine, 'missing Reporter hears Alpha line; got ' +
    JSON.stringify(drawn.map(l => l._tooltip)));
  const wantTip = 'Reporter hears Alpha: SNR 7.5 dB, 5 min ago';
  check(alphaLine && alphaLine._tooltip === wantTip,
    'got tooltip ' + JSON.stringify(alphaLine && alphaLine._tooltip) + ', want ' + JSON.stringify(wantTip));
  check(alphaLine && alphaLine._opts.color === '#3fb950' && alphaLine._opts.opacity === 0.9,
    'SNR 7.5 line must be green/0.9, got ' + JSON.stringify(alphaLine && alphaLine._opts));
  const bravoLine = drawn.find(l => l._tooltip.includes('Reporter hears Bravo'));
  check(bravoLine && bravoLine._opts.color === '#f85149' && bravoLine._opts.opacity === 0.45,
    'SNR -12.25 line must be red/0.45, got ' + JSON.stringify(bravoLine && bravoLine._opts));
  check(!drawn.some(l => l._tooltip.includes('NoPos')),
    'a neighbour without a position must not get a line');

  // ── 6. ARMED: drawing without the toggle must not happen ───────────────────
  lineLog.length = 0; mapLayers.clear();
  mapShowNeighborLinks = false;
  renderMtNeighborLinks();
  const offLines = lineLog.filter(l => mapLayers.has(l));
  check(offLines.length === 0,
    'got ' + offLines.length + ' lines with the toggle off, want 0 — draw without the toggle?');

  // Turning the real toggle off clears lines that were drawn.
  mapShowNeighborLinks = true;
  renderMtNeighborLinks();
  check(mapLayers.size > 0, 'setup: lines should be drawn with the toggle on');
  document.getElementById('map-neighbor-links-btn').classList.add('active');
  toggleNeighborLinks();
  check(mapShowNeighborLinks === false, 'toggleNeighborLinks() must flip the view control off');
  check(mapLayers.size === 0, 'got ' + mapLayers.size + ' lines after toggle off, want 0');
  // Toggle back on for the visibility tests (loadMtNeighbors fetch is inert here).
  toggleNeighborLinks();
  check(mapShowNeighborLinks === true, 'toggleNeighborLinks() must flip the view control on');

  // ── 7. MT visibility pill: only when MT is shown ───────────────────────────
  lineLog.length = 0; mapLayers.clear();
  mapShowMt = false;
  renderMtNeighborLinks();
  const mtHidden = lineLog.filter(l => mapLayers.has(l));
  check(mtHidden.length === 0,
    'got ' + mtHidden.length + ' lines with MT pill off, want 0 — drew neighbour links with MT hidden?');
  mapShowMt = true;

  // Sense focused on MC also counts as MT not shown.
  document.getElementById('sense-panel').style.display = '';
  _senseNet = 'mc';
  lineLog.length = 0; mapLayers.clear();
  renderMtNeighborLinks();
  const senseMc = lineLog.filter(l => mapLayers.has(l));
  check(senseMc.length === 0,
    'got ' + senseMc.length + ' lines with Sense on MC, want 0 — MT-hidden lines drawn?');
  document.getElementById('sense-panel').style.display = 'none';
  _senseNet = 'mt';

  // ── 8. old reports (> 24 h) are hidden from popup and map ──────────────────
  const oldTs = NOW - 25 * 3600;
  mtNeighborData = {
    reports: [{ radio_id: 'era1', reporter_id: '!11223344', reporter_name: 'Reporter',
      received_ts: oldTs, neighbors: [{ node_id: '!a1b2c36a', name: 'Alpha', snr: 7.5 }] }],
    heard_by: {}, max_age_secs: 86400, loaded_at: NOW,
  };
  const oldPopup = nodePopupHtml(repNode);
  check(oldPopup.includes('No neighbour report from this node'),
    'old report must be hidden from the popup: ' + oldPopup);
  lineLog.length = 0; mapLayers.clear();
  renderMtNeighborLinks();
  const oldLines = lineLog.filter(l => mapLayers.has(l));
  check(oldLines.length === 0,
    'got ' + oldLines.length + ' lines from a 25 h old report, want 0 — old report drew a line?');

  // ── 9. Settings -> Meshtastic: own Neighbor Info module, read-only ─────────
  _renderSettingsRadios({ nodes: [
    { id: 'era1', name: 'ERA-1', port: '/dev/ttyUSB0', usb_serial: '', enabled: true,
      status: 'connected', firmware_version: '2.7.10.abc', hardware_model: 'Heltec WSL V3',
      radio_role: 'CLIENT', neighbor_info_readable: true, neighbor_info_enabled: true,
      neighbor_info_interval: 14400 },
    { id: 'era2', name: 'Unreadable', port: '/dev/ttyUSB1', usb_serial: '', enabled: true,
      status: 'connected', firmware_version: 'unknown', hardware_model: 'unknown',
      radio_role: 'unknown' },
    { id: 'era3', name: 'OffRadio', port: '/dev/ttyUSB2', usb_serial: '', enabled: true,
      status: 'connected', neighbor_info_readable: true, neighbor_info_enabled: false,
      neighbor_info_interval: 0 },
  ] });
  const settingsHtml = document.getElementById('settings-nodes-list').innerHTML;
  const rowEra1 = settingsHtml.split('<div class="radio-row"').find(x => x.includes('ERA-1')) || '';
  const niLine = rowEra1.slice(rowEra1.indexOf('radio-row-neighbor'));
  check(niLine.includes('Neighbor Info module:') && niLine.includes('enabled') &&
        niLine.includes('every 14400 s'),
    'radio row must show own Neighbor Info enabled + interval: ' + niLine);
  check(niLine.includes('read-only') &&
        niLine.includes('other nodes only report if their Neighbor Info module is on'),
    'radio row must carry the read-only hint: ' + niLine);
  const niBlockEnd = niLine.indexOf('</div>');
  const niBlock = niBlockEnd >= 0 ? niLine.slice(0, niBlockEnd) : niLine;
  check(!/<(input|select|textarea|button)\\b/.test(niBlock),
    'Neighbor Info state must be read-only (no input/button): ' + niBlock);
  const rowUnreadable = settingsHtml.split('<div class="radio-row"').find(x => x.includes('Unreadable')) || '';
  check(rowUnreadable.includes('unknown (radio did not report its module config)'),
    'unreadable module config must show unknown: ' + rowUnreadable);
  const rowOff = settingsHtml.split('<div class="radio-row"').find(x => x.includes('OffRadio')) || '';
  check(rowOff.includes('disabled') && rowOff.includes('interval default'),
    'disabled module must show disabled + interval default: ' + rowOff);

  return failures;
`;

const sandbox = makeSandbox();
sandbox.srcHasNeighbourToggle = src.includes("map-neighbor-links-btn")
  && src.includes("'Neighbour links'")
  && src.includes("L.DomUtil.create('button', 'map-layer-opt map-neighbor-links-btn'");
const failures = vm.runInNewContext(src + '\n;(function(){\n' + SCENARIO + '\n})()', sandbox, { filename: 'app.js+mt2' });
if (failures && failures.length) {
  console.error('FAIL: ' + failures.join('; '));
  process.exit(1);
}
console.log('ok: MT Neighbour Info popup, reverse lookup, map links, settings read-only');
