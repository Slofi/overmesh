// S543 round OM-MT1 — MT "heard via" and own-radio firmware/role in the UI.
//
// Drives the REAL static/js/app.js in a fake DOM and pins:
//  - one relay byte matching two NodeDB nodes -> "via ? (2 candidates)" with
//    BOTH candidates listed, never a certain name;
//  - one match -> "via <name>"; 0 / missing -> nothing;
//  - candidates ordered: heard directly, ROUTER/REPEATER roles, recently heard;
//  - chat message meta, Sense log/card, node popup Last-seen line show it;
//  - history rows (is_history) show it from the stored relay_node;
//  - Settings -> Meshtastic radio rows show firmware / hardware / role, with
//    "unknown" when the radio did not report them.
//  - ARMED: a 1-byte relay shown as certain, or treating the relay byte as a
//    full node number (no matches), FAILS.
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
    setAttribute() {},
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
    polyline: () => ({ addTo() { return this; }, bindPopup() { return this; }, setStyle() { return this; }, getBounds() { return { isValid: () => false }; }, remove() {} }),
    circle: () => ({ addTo() { return this; }, bindPopup() { return this; }, setStyle() { return this; } }),
    layerGroup: () => ({ addTo() { return this; }, clearLayers() {}, addLayer() {} }),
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
  activeRadioId = 'era1';
  allNodes = [
    { id: '!a1b2c36a', node_num: 0xa1b2c36a, radio_id: 'era1', long_name: 'Alpha', short_name: 'ALPH',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 100, latitude: 46.1, longitude: 14.5 },
    { id: '!c0ffee6a', node_num: 0xc0ffee6a, radio_id: 'era1', long_name: 'Bravo', short_name: 'BRAV',
      role: 'ROUTER', hops_away: 2, last_heard_ts: NOW - 200, latitude: 46.2, longitude: 14.6 },
    { id: '!d00d116b', node_num: 0xd00d116b, radio_id: 'era1', long_name: 'Solo', short_name: 'SOLO',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 300, latitude: 46.3, longitude: 14.7 },
  ];

  // ── 1. one relay byte, two matching nodes -> ambiguous, both candidates ──
  const amb = _mtRelayVia(0x6a, 'era1');
  const ambNames = (amb?.candidates || []).map(c => c.name);
  check(amb && amb.status === 'ambiguous',
    'got status ' + JSON.stringify(amb && amb.status) + ', want "ambiguous" — 1-byte relay shown as certain?');
  check(amb && amb.label === 'via ? (2 candidates)',
    'got label ' + JSON.stringify(amb && amb.label) + ", want 'via ? (2 candidates)'");
  check(ambNames.includes('Alpha') && ambNames.includes('Bravo'),
    'got candidates ' + JSON.stringify(ambNames) + ', want both Alpha and Bravo — relay byte treated as a full node number?');
  check(amb && !/\\bAlpha\\b|\\bBravo\\b/.test(amb.label),
    '1-byte relay shown as certain in the label: ' + (amb && amb.label));

  // ── 2. one match -> via <name> ──────────────────────────────────────────
  const one = _mtRelayVia(0x6b, 'era1');
  check(one && one.status === 'exact' && one.label === 'via Solo',
    'got ' + JSON.stringify(one && one.label) + ", want 'via Solo'");

  // ── 3. 0 / missing -> nothing ───────────────────────────────────────────
  check(_mtRelayVia(0, 'era1') === null, 'relay 0 must show nothing');
  check(_mtRelayVia(null, 'era1') === null, 'missing relay must show nothing');
  check(_mtRelayVia(undefined, 'era1') === null, 'undefined relay must show nothing');

  // ── 4. candidate preference: direct, ROUTER/REPEATER, recently heard ────
  allNodes = allNodes.concat([
    { id: '!0000006c', node_num: 0x0000006c, radio_id: 'era1', long_name: 'RecentClient', short_name: 'RECC',
      role: 'CLIENT', hops_away: 2, last_heard_ts: NOW - 10 },
    { id: '!1111116c', node_num: 0x1111116c, radio_id: 'era1', long_name: 'DirectClient', short_name: 'DIRC',
      role: 'CLIENT', hops_away: 0, last_heard_ts: NOW - 500 },
    { id: '!2222226c', node_num: 0x2222226c, radio_id: 'era1', long_name: 'OldRouter', short_name: 'OLDR',
      role: 'ROUTER', hops_away: 1, last_heard_ts: NOW - 900 },
    { id: '!3333336c', node_num: 0x3333336c, radio_id: 'era1', long_name: 'NewRepeater', short_name: 'NEWR',
      role: 'REPEATER', hops_away: 2, last_heard_ts: NOW - 50 },
  ]);
  const pref = _mtRelayCandidates(0x6c, 'era1').map(c => c.name);
  check(pref[0] === 'DirectClient', 'direct candidate must lead, got ' + JSON.stringify(pref));
  check(pref[1] === 'NewRepeater' && pref[2] === 'OldRouter',
    'ROUTER/REPEATER roles before plain clients, got ' + JSON.stringify(pref));
  check(pref[3] === 'RecentClient', 'plain client order by recency, got ' + JSON.stringify(pref));

  // ── 5. chat message meta: live + stored history ─────────────────────────
  const mAmb = { id: 'm1', from_id: '!deadbeef', from_name: 'Sender', to_id: '^all', channel: 0,
    text: 'hello', ts: NOW, snr: 5, sent: false, radio_id: 'era1', relay_node: 0x6a, pkt_id: 1 };
  const elAmb = buildMsgEl(mAmb);
  check(/via \\? \\(2 candidates\\)/.test(elAmb.innerHTML),
    'chat meta missing via ? (2 candidates): ' + elAmb.innerHTML);
  check(elAmb.innerHTML.includes('Alpha') && elAmb.innerHTML.includes('Bravo'),
    'chat meta title must name both candidates: ' + elAmb.innerHTML);
  const elHist = buildMsgEl(Object.assign({}, mAmb, { id: 'm-h', is_history: true }));
  check(/via \\? \\(2 candidates\\)/.test(elHist.innerHTML),
    'history message must show heard via: ' + elHist.innerHTML);
  const elOne = buildMsgEl(Object.assign({}, mAmb, { id: 'm2', relay_node: 0x6b }));
  check(elOne.innerHTML.includes('via Solo'), 'one match must show via Solo: ' + elOne.innerHTML);
  const elDirect = buildMsgEl(Object.assign({}, mAmb, { id: 'm3', relay_node: 0 }));
  check(!/via\\b/.test(elDirect.innerHTML), 'direct packet must show no via: ' + elDirect.innerHTML);
  const elMissing = buildMsgEl(Object.assign({}, mAmb, { id: 'm4', relay_node: undefined }));
  check(!/via\\b/.test(elMissing.innerHTML), 'missing relay must show no via: ' + elMissing.innerHTML);

  // ── 6. Sense log + card meta ────────────────────────────────────────────
  const senseLog = document.getElementById('sense-log');
  let senseLines = [];
  senseLog.prepend = node => { senseLines.unshift(node); };
  senseLog.querySelectorAll = () => [];
  const origGet = document.getElementById.bind(document);
  document.getElementById = id => {
    if (id === 'sense-log') return senseLog;
    if (id === 'sense-log-empty') return null;
    if (String(id).startsWith('sense-mt-pkt-')) return null;
    return origGet(id);
  };
  _senseAddLogEntry({ from_id: '!deadbeef', name: 'Sender', short_name: 'SNDR',
    portnum: 'TEXT_MESSAGE_APP', snr: 5, hops: 1, ts: NOW, pkt_id: 11,
    radio_id: 'era1', relay_node: 0x6a, text: 'hi' });
  const senseHtml = senseLines[0] ? senseLines[0].innerHTML : '';
  check(senseHtml.includes('via ? (2 candidates:') && senseHtml.includes('Alpha') && senseHtml.includes('Bravo'),
    'Sense log must show via ? with both candidates: ' + senseHtml);
  senseLines = [];
  _senseAddLogEntry({ from_id: '!deadbeef', name: 'Sender', short_name: 'SNDR',
    portnum: 'TEXT_MESSAGE_APP', snr: 5, hops: 1, ts: NOW, pkt_id: 12,
    radio_id: 'era1', relay_node: 0, text: 'direct' });
  const senseDirect = senseLines[0] ? senseLines[0].innerHTML : '';
  check(!/via\\b/.test(senseDirect), 'direct Sense row must show no via: ' + senseDirect);
  const cardMeta = _senseNodeMeta({ from_id: '!deadbeef', radio_id: 'era1', relay_node: 0x6a, snr: 5, hops: 1 });
  check(cardMeta.includes('via ? (2 candidates:') && cardMeta.includes('Alpha') && cardMeta.includes('Bravo'),
    'Sense card meta must show via ? with candidates: ' + cardMeta);

  document.getElementById = origGet;

  // ── 7. node popup Last-seen line ────────────────────────────────────────
  const popup = nodePopupHtml({ id: '!deadbeef', radio_id: 'era1', long_name: 'Sender', short_name: 'SNDR',
    snr: 5, battery: 90, hops_away: 1, latitude: 46.05, longitude: 14.5,
    last_heard_ts: NOW - 5, last_heard: '5s ago', relay_node: 0x6a });
  check(popup.includes('Last seen:') && popup.includes('via ? (2 candidates:')
    && popup.includes('Alpha') && popup.includes('Bravo'),
    'node popup Last seen line must show heard via with both candidates: ' + popup);
  const popupDirect = nodePopupHtml({ id: '!deadbeef', radio_id: 'era1', long_name: 'Sender', short_name: 'SNDR',
    snr: 5, battery: 90, hops_away: 1, latitude: 46.05, longitude: 14.5,
    last_heard_ts: NOW - 5, last_heard: '5s ago', relay_node: 0 });
  check(!/via\\b/.test(popupDirect), 'direct node popup must show no via: ' + popupDirect);

  // ── 8. Settings -> Meshtastic radio rows: firmware / hardware / role ─────
  _renderSettingsRadios({ nodes: [
    { id: 'era1', name: 'ERA-1', port: '/dev/ttyUSB0', usb_serial: '', enabled: true,
      status: 'connected', firmware_version: '2.7.10.abc', hardware_model: 'Heltec WSL V3',
      radio_role: 'CLIENT' },
    { id: 'era2', name: 'NoMeta', port: '/dev/ttyUSB1', usb_serial: '', enabled: true,
      status: 'connected' },
  ] });
  const settingsHtml = document.getElementById('settings-nodes-list').innerHTML;
  check(settingsHtml.includes('2.7.10.abc') && settingsHtml.includes('Heltec WSL V3') && settingsHtml.includes('CLIENT'),
    'radio row must show firmware, hardware and role: ' + settingsHtml);
  const noMetaRow = settingsHtml.split('<div class="radio-row"').find(x => x.includes('NoMeta')) || '';
  const unknownCount = (noMetaRow.match(/unknown/g) || []).length;
  check(unknownCount >= 3,
    'missing firmware/hardware/role must show unknown x3, got ' + unknownCount + ': ' + noMetaRow);

  return failures;
`;

const sandbox = makeSandbox();
const failures = vm.runInNewContext(src + '\n;(function(){\n' + SCENARIO + '\n})()', sandbox, { filename: 'app.js+mt1' });
if (failures && failures.length) {
  console.error('FAIL: ' + failures.join('; '));
  process.exit(1);
}
console.log('ok: MT heard via + radio firmware/role UI');
