// S543 round OM-MT3 - Neighbor Info map note + Settings -> Meshtastic section.
//
// Drives the REAL static/js/app.js in a fake DOM and pins:
//  - the map layer panel has ONE note (#map-neighbor-note) next to the toggle:
//      * toggle on + 0 reports -> exact "No neighbour reports yet..." text;
//      * reports exist but no drawable pair (no positions) -> "N reports, but
//        the nodes have no position";
//      * data with positions -> lines drawn as before, note cleared;
//      * toggle off -> note cleared;
//  - Settings -> Meshtastic Node settings has the "Neighbor Info" section
//    (template) and _renderNeighborInfoForm shows the radio's current state
//    (enabled, send over LoRa, interval in hours) and handles unreadable;
//  - saveNodeNeighborInfo POSTs the right payload ONCE, re-reads
//    /api/radio/<id>/config and shows the radio's ACTUAL state (not the draft)
//    with exactly ONE status line;
//  - EVERY save asks THE dialog (every module-config write reboots the radio):
//      * turning "Send over LoRa" ON -> red "Turn on sending neighbour reports";
//      * any other save (off, interval, enabled) -> neutral "Save Neighbor Info
//        settings?" (verb Save, not red);
//    nothing is sent until confirmed;
//  - saving with no change from the radio's current state writes nothing, asks
//    nothing and says "Nothing changed.";
//  - an interval below 14400 s / 4 h is refused with a clear message; a failed
//    POST shows one error (no toast/alert);
//  - ARMED (exact failure text):
//      * no note with 0 reports -> FAIL "toggle on with no data says nothing";
//      * save that reboots the radio without the dialog -> FAIL
//        "a save that reboots the radio did not ask";
//      * unchanged save writes -> FAIL "unchanged save wrote to the radio";
//      * write without the confirmation for transmit on -> FAIL
//        "write without the confirmation for transmit on".
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO = path.join(__dirname, '..');
const fullSrc = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');
const initAt = fullSrc.indexOf('// ── Init ──');
if (initAt < 0) throw new Error('could not find the Init section in app.js');
const baseSrc = fullSrc.slice(0, initAt);

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

// Template checks: the section exists in the radio-config draft+Save style.
{
  const m = tpl.match(/<details class="st-group" data-key="mt-neighbor-info"[\s\S]*?<\/details>/);
  assert(m, 'templates/index.html must have the Neighbor Info settings group (data-key="mt-neighbor-info")');
  const block = m[0];
  assert(/id="node-cfg-neighbor-enabled"[^>]*>/.test(block) && /class="st-switch"/.test(block),
    'Neighbor Info Enabled switch missing or not a st-switch');
  assert(/id="node-cfg-neighbor-transmit"/.test(block), 'Neighbor Info Send over LoRa switch missing');
  assert(/id="node-cfg-neighbor-interval"[^>]*type="number"/.test(block), 'Neighbor Info interval input missing');
  assert(block.includes('Your radio then sends the list of nodes it hears directly. Other nodes see it; it costs a little airtime.'),
    'Neighbor Info hint text missing');
  assert(/onclick="saveNodeNeighborInfo\(this\)"/.test(block), 'Neighbor Info Save button must call saveNodeNeighborInfo(this)');
  assert(/id="node-cfg-neighbor-status"/.test(block), 'Neighbor Info needs one status element');
  assert(/minimum 4 h \(14400 s\)/.test(block), 'the firmware minimum must be shown in the section');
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
  const storage = new Map(Object.entries({ activeTab: 'map' }));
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
  const flush = async (n = 24) => { for (let i = 0; i < n; i++) await Promise.resolve(); };
  const NOW = Math.floor(Date.now() / 1000);
  const mapLayers = __mapLayers;
  const lineLog = __lineLog;
  leafletMap = __mapState;
  document.getElementById('sense-panel').style.display = 'none';
  activeRadioId = 'era1';
  mapShowMt = true;

  // Fake feedback/dialog capture (real functions stay in place otherwise).
  let statusCalls = [];
  const realSetStatus = setStatus;
  setStatus = function (el, state, msg) {
    statusCalls.push({ id: el && el.id, state: String(state), msg: msg == null ? '' : String(msg) });
    return realSetStatus(el, state, msg);
  };
  let confirmCalls = [];
  showConfirm = function (msg, onOk, opts) { confirmCalls.push({ msg, onOk, opts }); };
  let toastCalls = [];
  showToast = function () { toastCalls.push(Array.prototype.slice.call(arguments)); };
  let alertCalls = [];
  showAlert = function () { alertCalls.push(Array.prototype.slice.call(arguments)); };

  let fetchLog = [];
  let fetchQueue = [];
  fetch = function (url, opts) {
    fetchLog.push({ url, opts });
    if (fetchQueue.length) return fetchQueue.shift()(url, opts);
    return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
  };
  const finalStatuses = () => statusCalls.filter(s => s.state !== 'saving' && s.state !== 'muted');

  const noteEl = document.getElementById('map-neighbor-note');

  // ── 1. Map note: 0 reports, reports without positions, data with lines ────
  allNodes = [
    { id: '!a1b2c36a', node_num: 0xa1b2c36a, radio_id: 'era1', long_name: 'Alpha', short_name: 'ALPH',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 100, latitude: 46.1, longitude: 14.5 },
    { id: '!c0ffee6a', node_num: 0xc0ffee6a, radio_id: 'era1', long_name: 'Bravo', short_name: 'BRAV',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 200, latitude: 46.2, longitude: 14.6 },
  ];

  // toggle off -> no note
  mapShowNeighborLinks = false;
  mtNeighborData = { reports: [], heard_by: {}, max_age_secs: 86400, loaded_at: NOW };
  renderMtNeighborLinks();
  check(noteEl.textContent === '' && noteEl.style.display === 'none',
    'toggle off must not show a map note; got ' + JSON.stringify(noteEl.textContent));

  // toggle on, 0 reports -> the exact honest note (one place)
  mapShowNeighborLinks = true;
  renderMtNeighborLinks();
  const ZERO_NOTE = 'No neighbour reports yet. Nodes only report when their Neighbor Info module is on (every 4 h or more).';
  check(noteEl.textContent === ZERO_NOTE && noteEl.style.display === '',
    'toggle on with no data says nothing (got ' + JSON.stringify(noteEl.textContent) + ')');

  // reports exist, but the nodes have no positions -> "N reports, but ..."
  const noPosNodes = [
    { id: '!a1b2c36a', node_num: 0xa1b2c36a, radio_id: 'era1', long_name: 'Alpha', short_name: 'ALPH',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 100, latitude: null, longitude: null },
    { id: '!c0ffee6a', node_num: 0xc0ffee6a, radio_id: 'era1', long_name: 'Bravo', short_name: 'BRAV',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 200, latitude: null, longitude: null },
  ];
  allNodes = noPosNodes;
  mtNeighborData = {
    reports: [
      { radio_id: 'era1', reporter_id: '!a1b2c36a', reporter_name: 'Alpha', received_ts: NOW - 60,
        neighbors: [{ node_id: '!c0ffee6a', name: 'Bravo', snr: 4.0 }] },
      { radio_id: 'era1', reporter_id: '!c0ffee6a', reporter_name: 'Bravo', received_ts: NOW - 30,
        neighbors: [{ node_id: '!a1b2c36a', name: 'Alpha', snr: 2.0 }] },
    ],
    heard_by: {}, max_age_secs: 86400, loaded_at: NOW,
  };
  lineLog.length = 0; mapLayers.clear();
  renderMtNeighborLinks();
  check(noteEl.textContent === '2 reports, but the nodes have no position' && noteEl.style.display === '',
    'reports without positions must say so once: got ' + JSON.stringify(noteEl.textContent));
  check(lineLog.filter(l => mapLayers.has(l)).length === 0,
    'no lines may be drawn when the nodes have no position');

  // data with positions -> lines as before, note cleared
  allNodes = [
    { id: '!a1b2c36a', node_num: 0xa1b2c36a, radio_id: 'era1', long_name: 'Alpha', short_name: 'ALPH',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 100, latitude: 46.1, longitude: 14.5 },
    { id: '!c0ffee6a', node_num: 0xc0ffee6a, radio_id: 'era1', long_name: 'Bravo', short_name: 'BRAV',
      role: 'CLIENT', hops_away: 1, last_heard_ts: NOW - 200, latitude: 46.2, longitude: 14.6 },
  ];
  lineLog.length = 0; mapLayers.clear();
  renderMtNeighborLinks();
  const drawn = lineLog.filter(l => mapLayers.has(l));
  check(drawn.length === 2, 'got ' + drawn.length + ' lines with positioned data, want 2');
  check(noteEl.textContent === '' && noteEl.style.display === 'none',
    'with lines drawn the note must be cleared, got ' + JSON.stringify(noteEl.textContent));

  // ── 2. Settings section renders the radio's current state ────────────────
  const enEl = document.getElementById('node-cfg-neighbor-enabled');
  const txEl = document.getElementById('node-cfg-neighbor-transmit');
  const intEl = document.getElementById('node-cfg-neighbor-interval');
  const roEl = document.getElementById('node-cfg-neighbor-readonly');
  const saveEl = document.getElementById('node-cfg-neighbor-save');

  _renderNeighborInfoForm({
    neighbor_info_readable: true, neighbor_info_enabled: true,
    neighbor_info_transmit_lora: true, neighbor_info_interval: 14400,
  });
  check(enEl.checked && !enEl.disabled && txEl.checked && !txEl.disabled &&
        intEl.value === '4' && !intEl.disabled && roEl.style.display === 'none' && !saveEl.disabled,
    'current state (enabled, LoRa on, 4 h) was not rendered: ' +
    JSON.stringify({en: enEl.checked, tx: txEl.checked, int: intEl.value, ro: roEl.style.display, save: saveEl.disabled}));

  _renderNeighborInfoForm({
    neighbor_info_readable: true, neighbor_info_enabled: false,
    neighbor_info_transmit_lora: false, neighbor_info_interval: 0,
  });
  check(!enEl.checked && !txEl.checked && intEl.value === '6',
    'disabled radio with interval 0 must render unchecked + default 6 h, got ' + JSON.stringify(intEl.value));

  _renderNeighborInfoForm({ neighbor_info_readable: false });
  check(enEl.disabled && txEl.disabled && intEl.disabled &&
        roEl.style.display === '' && saveEl.disabled,
    'unreadable module config must disable the controls and show the note');

  // ── 3. Changed save (interval): neutral dialog, then ONE write, re-read shows ACTUAL state ──
  _selectedNodeId = 'era1';
  _nodeCfgData = {
    neighbor_info_readable: true, neighbor_info_enabled: true,
    neighbor_info_transmit_lora: false, neighbor_info_interval: 14400,
  };
  enEl.checked = true; txEl.checked = false; intEl.value = '5';   // draft 18000 s
  confirmCalls = []; fetchLog = []; statusCalls = []; toastCalls = []; alertCalls = [];
  fetchQueue = [
    () => Promise.resolve({ ok: true, status: 200, json: async () => ({
      ok: true, neighbor_info_readable: true, neighbor_info_enabled: true,
      neighbor_info_transmit_lora: false, neighbor_info_interval: 18000 }) }),
    () => Promise.resolve({ ok: true, status: 200, json: async () => ({
      neighbor_info_readable: true, neighbor_info_enabled: true,
      neighbor_info_transmit_lora: false, neighbor_info_interval: 21600 }) }),   // actual, different from draft
  ];
  saveNodeNeighborInfo({});
  await flush(6);
  const postsBeforeOk3 = fetchLog.filter(f => f.opts && f.opts.method === 'POST').length;
  if (confirmCalls.length === 0 && postsBeforeOk3 > 0) {
    failures.push('a save that reboots the radio did not ask');
  } else if (confirmCalls.length !== 1) {
    failures.push('a changed save must ask THE dialog once; got ' + confirmCalls.length);
  } else {
    const c = confirmCalls[0];
    check(c.opts && c.opts.title === 'Save Neighbor Info settings?' &&
          c.opts.verb === 'Save' && c.opts.danger === false,
      'neutral save dialog options wrong: ' + JSON.stringify(c.opts));
    check(typeof c.msg === 'string' && c.msg.indexOf('Save Neighbor Info settings?') === 0 &&
          c.msg.indexOf('The radio restarts to apply this (OverMesh reconnects by itself).') >= 0,
      'neutral save dialog wording wrong: ' + c.msg);
    check(fetchLog.length === 0, 'nothing may be sent before the dialog is confirmed');
    c.onOk();
    await flush();
    check(fetchLog.length === 2 && /\\/config\\/neighbor_info$/.test(fetchLog[0].url) &&
          fetchLog[0].opts && fetchLog[0].opts.method === 'POST' &&
          /\\/config$/.test(fetchLog[1].url),
      'save must POST once then re-read /config once; got ' + JSON.stringify(fetchLog.map(f => f.url)));
    let sent = null;
    try { sent = JSON.parse(fetchLog[0].opts.body); } catch (e) {}
    check(sent && sent.neighbor_info_enabled === true && sent.neighbor_info_transmit_lora === false &&
          sent.neighbor_info_interval === 18000,
      'POST payload wrong: ' + JSON.stringify(sent));
    check(intEl.value === '6',
      'after saving the form must show the RE-READ state (6 h), not the draft 5 h; got ' + JSON.stringify(intEl.value));
    check(finalStatuses().length === 1,
      'save success must emit exactly one final status; got ' + JSON.stringify(finalStatuses()));
    const stOk = finalStatuses()[0] || { msg: '' };
    check(stOk.state === 'ok' && stOk.msg.indexOf('Saved.') === 0 &&
          stOk.msg.indexOf('Radio reports:') >= 0 && stOk.msg.indexOf('6 h (21600 s)') >= 0,
      'success status must show the radio\\'s actual state once: ' + JSON.stringify(stOk));
    check(toastCalls.length === 0 && alertCalls.length === 0,
      'save must stay inline (one feedback), no toast/alert');
  }

  // ── 4. Send over LoRa ON asks THE dialog; nothing sent before OK ──────────
  _nodeCfgData = {
    neighbor_info_readable: true, neighbor_info_enabled: true,
    neighbor_info_transmit_lora: false, neighbor_info_interval: 14400,
  };
  enEl.checked = true; txEl.checked = true; intEl.value = '4';
  confirmCalls = []; fetchLog = []; statusCalls = []; toastCalls = []; alertCalls = [];
  fetchQueue = [
    () => Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true,
      neighbor_info_readable: true, neighbor_info_enabled: true,
      neighbor_info_transmit_lora: true, neighbor_info_interval: 14400 }) }),
    () => Promise.resolve({ ok: true, status: 200, json: async () => ({
      neighbor_info_readable: true, neighbor_info_enabled: true,
      neighbor_info_transmit_lora: true, neighbor_info_interval: 14400 }) }),
  ];
  saveNodeNeighborInfo({});
  await flush(6);
  const postsBeforeOk = fetchLog.filter(f => f.opts && f.opts.method === 'POST').length;
  if (confirmCalls.length === 0 && postsBeforeOk > 0) {
    failures.push('write without the confirmation for transmit on');
  } else if (confirmCalls.length !== 1) {
    failures.push('transmit on must ask THE dialog once; got ' + confirmCalls.length);
  } else {
    const c = confirmCalls[0];
    check(typeof c.msg === 'string' && c.msg.indexOf('Turn on sending neighbour reports?') === 0,
      'confirmation wording drifted: ' + c.msg);
    check(c.msg.indexOf('restarts the radio') >= 0,
      'confirmation must say the module-config write restarts the radio: ' + c.msg);
    check(c.opts && c.opts.title === 'Turn on sending neighbour reports' &&
          c.opts.verb === 'Turn on' && c.opts.danger === true,
      'dialog options wrong: ' + JSON.stringify(c.opts));
    check(fetchLog.length === 0, 'nothing may be sent before the dialog is confirmed');
    c.onOk();
    await flush();
    const posts = fetchLog.filter(f => f.opts && f.opts.method === 'POST').length;
    check(posts === 1, 'confirming must send the save once; got ' + posts);
    let sentOn = null;
    try { sentOn = JSON.parse(fetchLog[0].opts.body); } catch (e) {}
    check(sentOn && sentOn.neighbor_info_transmit_lora === true && sentOn.neighbor_info_interval === 14400,
      'confirmed save payload wrong: ' + JSON.stringify(sentOn));
  }

  // ── 5. Send over LoRa OFF (was on) asks THE neutral dialog too ─────────────
  _nodeCfgData = {
    neighbor_info_readable: true, neighbor_info_enabled: true,
    neighbor_info_transmit_lora: true, neighbor_info_interval: 14400,
  };
  enEl.checked = true; txEl.checked = false; intEl.value = '4';
  confirmCalls = []; fetchLog = []; statusCalls = []; toastCalls = []; alertCalls = [];
  fetchQueue = [
    () => Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true,
      neighbor_info_readable: true, neighbor_info_enabled: true,
      neighbor_info_transmit_lora: false, neighbor_info_interval: 14400 }) }),
    () => Promise.resolve({ ok: true, status: 200, json: async () => ({
      neighbor_info_readable: true, neighbor_info_enabled: true,
      neighbor_info_transmit_lora: false, neighbor_info_interval: 14400 }) }),
  ];
  saveNodeNeighborInfo({});
  await flush(6);
  const postsBeforeOk5 = fetchLog.filter(f => f.opts && f.opts.method === 'POST').length;
  if (confirmCalls.length === 0 && postsBeforeOk5 > 0) {
    failures.push('a save that reboots the radio did not ask');
  } else if (confirmCalls.length !== 1) {
    failures.push('turning Send over LoRa off must ask THE dialog once; got ' + confirmCalls.length);
  } else {
    const cOff = confirmCalls[0];
    check(cOff.opts && cOff.opts.title === 'Save Neighbor Info settings?' &&
          cOff.opts.verb === 'Save' && cOff.opts.danger === false,
      'off-save dialog must be neutral (not red): ' + JSON.stringify(cOff.opts));
    check(typeof cOff.msg === 'string' && cOff.msg.indexOf('Save Neighbor Info settings?') === 0 &&
          cOff.msg.indexOf('The radio restarts to apply this (OverMesh reconnects by itself).') >= 0,
      'off-save dialog wording wrong: ' + cOff.msg);
    check(fetchLog.length === 0, 'off-save must send nothing before OK');
    cOff.onOk();
    await flush();
    let sentOff = null;
    try { sentOff = JSON.parse(fetchLog[0].opts.body); } catch (e) {}
    check(sentOff && sentOff.neighbor_info_transmit_lora === false,
      'turning Send over LoRa off must save transmit false; got ' + JSON.stringify(sentOff));
  }

  // ── 6. No change from the radio's current state: no dialog, no write, no reboot ──
  _nodeCfgData = {
    neighbor_info_readable: true, neighbor_info_enabled: true,
    neighbor_info_transmit_lora: false, neighbor_info_interval: 14400,
  };
  enEl.checked = true; txEl.checked = false; intEl.value = '4';
  confirmCalls = []; fetchLog = []; statusCalls = []; toastCalls = []; alertCalls = [];
  saveNodeNeighborInfo({});
  await flush(6);
  if (confirmCalls.length > 0) {
    confirmCalls.forEach(c => { if (c && typeof c.onOk === 'function') c.onOk(); });
    await flush();
  }
  const unchangedPosts = fetchLog.filter(f => f.opts && f.opts.method === 'POST').length;
  if (unchangedPosts > 0) failures.push('unchanged save wrote to the radio');
  check(confirmCalls.length === 0, 'unchanged save must not ask a dialog; got ' + confirmCalls.length);
  const stUnchanged = finalStatuses()[0] || { msg: '', state: '' };
  check(finalStatuses().length === 1 && stUnchanged.state === 'ok' &&
        stUnchanged.msg === 'Nothing changed.',
    'unchanged save must say "Nothing changed." once: ' + JSON.stringify(finalStatuses()));

  // Same when the radio reports interval 0 (firmware default 6 h) and the form
  // shows the default 6 h: no change, nothing written.
  _nodeCfgData = {
    neighbor_info_readable: true, neighbor_info_enabled: false,
    neighbor_info_transmit_lora: false, neighbor_info_interval: 0,
  };
  enEl.checked = false; txEl.checked = false; intEl.value = '6';
  confirmCalls = []; fetchLog = []; statusCalls = []; toastCalls = []; alertCalls = [];
  saveNodeNeighborInfo({});
  await flush(6);
  if (confirmCalls.length > 0) {
    confirmCalls.forEach(c => { if (c && typeof c.onOk === 'function') c.onOk(); });
    await flush();
  }
  const unchangedPosts2 = fetchLog.filter(f => f.opts && f.opts.method === 'POST').length;
  if (unchangedPosts2 > 0) failures.push('unchanged save wrote to the radio');
  const stUnchanged2 = finalStatuses()[0] || { msg: '', state: '' };
  check(finalStatuses().length === 1 && stUnchanged2.state === 'ok' &&
        stUnchanged2.msg === 'Nothing changed.',
    'unchanged default-interval save must say "Nothing changed." once: ' + JSON.stringify(finalStatuses()));

  // A radio interval that is not a whole hour renders rounded (15000 s -> 4.2 h);
  // saving the rendered form without editing it is still "Nothing changed."
  _nodeCfgData = {
    neighbor_info_readable: true, neighbor_info_enabled: true,
    neighbor_info_transmit_lora: false, neighbor_info_interval: 15000,
  };
  _renderNeighborInfoForm(_nodeCfgData);
  confirmCalls = []; fetchLog = []; statusCalls = []; toastCalls = []; alertCalls = [];
  saveNodeNeighborInfo({});
  await flush(6);
  check(confirmCalls.length === 0 && fetchLog.length === 0 &&
        (finalStatuses()[0] || {}).msg === 'Nothing changed.',
    'unchanged rounded-interval save must do nothing: ' + JSON.stringify({c: confirmCalls.length, f: fetchLog.length, s: finalStatuses()}));

  // ── 7. Interval below the firmware minimum is refused in the UI too ────────
  enEl.checked = true; txEl.checked = false; intEl.value = '3';
  confirmCalls = []; fetchLog = []; statusCalls = []; toastCalls = []; alertCalls = [];
  saveNodeNeighborInfo({});
  await flush(6);
  check(fetchLog.length === 0, 'interval below minimum must not POST; got ' + fetchLog.length + ' fetches');
  const stMin = finalStatuses()[0] || { msg: '', state: '' };
  check(finalStatuses().length === 1 && stMin.state === 'error' &&
        stMin.msg.indexOf('4 hours') >= 0 && stMin.msg.indexOf('14400') >= 0,
    'interval below minimum must give one clear error naming 4 hours / 14400: ' + JSON.stringify(stMin));

  // ── 8. A failed save shows ONE error (inline, no toast/alert, no re-read) ──
  enEl.checked = true; txEl.checked = false; intEl.value = '6';
  _nodeCfgData = {
    neighbor_info_readable: true, neighbor_info_enabled: true,
    neighbor_info_transmit_lora: false, neighbor_info_interval: 14400,
  };
  confirmCalls = []; fetchLog = []; statusCalls = []; toastCalls = []; alertCalls = [];
  fetchQueue = [
    () => Promise.resolve({ ok: false, status: 400, json: async () => ({
      error: 'Radio did not report its Neighbor Info module config.' }) }),
  ];
  saveNodeNeighborInfo({});
  await flush(6);
  check(confirmCalls.length === 1, 'changed save must ask before writing; got ' + confirmCalls.length);
  if (confirmCalls.length) { confirmCalls[0].onOk(); await flush(); }
  const stFail = finalStatuses()[0] || { msg: '', state: '' };
  check(finalStatuses().length === 1 && stFail.state === 'error' &&
        stFail.msg.indexOf('Radio did not report its Neighbor Info module config.') >= 0,
    'failed save must show one error with the server message: ' + JSON.stringify(finalStatuses()));
  check(fetchLog.length === 1, 'failed POST must not re-read; got ' + fetchLog.length + ' fetches');
  check(toastCalls.length === 0 && alertCalls.length === 0,
    'failed save must stay inline (one feedback), no toast/alert');

  return failures;
`;

async function runChecks(sourceText) {
  const sandbox = makeSandbox();
  return await vm.runInNewContext(
    sourceText + '\n;(async function(){\n' + SCENARIO + '\n})()',
    sandbox,
    { filename: 'app.js+mt3' }
  );
}

(async () => {
  // Real source: every check must pass.
  const failures = await runChecks(baseSrc);
  if (failures && failures.length) {
    console.error('FAIL: ' + failures.join('; '));
    process.exit(1);
  }
  console.log('ok: Neighbour links map note (0 reports / no positions / lines) + settings render, save, confirm, validation, error');

  // ── ARMED 1: no note with 0 reports -> FAIL "toggle on with no data says nothing"
  {
    const needle = "return 'No neighbour reports yet. Nodes only report when their Neighbor Info module is on (every 4 h or more).';";
    assert(baseSrc.includes(needle), 'ARM setup: zero-report note line not found');
    const bad = baseSrc.replace(needle, "return '';");
    const fails = await runChecks(bad);
    assert(fails.some(f => f.indexOf('toggle on with no data says nothing') >= 0),
      'ARM: removing the 0-report note must fail with "toggle on with no data says nothing"; got ' + JSON.stringify(fails));
    console.log('ARMED ok: no note with 0 reports -> FAIL "toggle on with no data says nothing"');
  }

  // ── ARMED 2: write without the confirmation for transmit on -> FAIL
  {
    const needle = `      showConfirm(
        'Turn on sending neighbour reports? Your radio then sends the list of nodes it hears directly over LoRa. Other nodes see it; it costs a little airtime. Saving restarts the radio.',
        apply,
        { title: 'Turn on sending neighbour reports', verb: 'Turn on', danger: true }
      );
      return;`;
    assert(baseSrc.includes(needle), 'ARM setup: transmit-on dialog not found');
    const bad = baseSrc.replace(needle, '      apply();\n      return;');
    const fails = await runChecks(bad);
    assert(fails.some(f => f.indexOf('write without the confirmation for transmit on') >= 0),
      'ARM: skipping the transmit-on dialog must fail with "write without the confirmation for transmit on"; got ' + JSON.stringify(fails));
    console.log('ARMED ok: write without the confirmation for transmit on -> FAIL "write without the confirmation for transmit on"');
  }

  // ── ARMED 3: save off without the dialog -> FAIL "a save that reboots the radio did not ask"
  {
    const needle = `    showConfirm(
      'Save Neighbor Info settings? The radio restarts to apply this (OverMesh reconnects by itself).',
      apply,
      { title: 'Save Neighbor Info settings?', verb: 'Save', danger: false }
    );`;
    assert(baseSrc.includes(needle), 'ARM setup: neutral save dialog not found');
    const bad = baseSrc.replace(needle, '    apply();');
    const fails = await runChecks(bad);
    assert(fails.some(f => f.indexOf('a save that reboots the radio did not ask') >= 0),
      'ARM: saving without the neutral dialog must fail with "a save that reboots the radio did not ask"; got ' + JSON.stringify(fails));
    console.log('ARMED ok: save off without the dialog -> FAIL "a save that reboots the radio did not ask"');
  }

  // ── ARMED 4: unchanged save writes -> FAIL "unchanged save wrote to the radio"
  {
    const needle = 'if (loadedReadable && enabled === loadedEnabled && transmit === loadedTx &&';
    assert(baseSrc.includes(needle), 'ARM setup: unchanged guard not found');
    const bad = baseSrc.replace(needle, 'if (false && loadedReadable && enabled === loadedEnabled && transmit === loadedTx &&');
    const fails = await runChecks(bad);
    assert(fails.some(f => f.indexOf('unchanged save wrote to the radio') >= 0),
      'ARM: removing the unchanged guard must fail with "unchanged save wrote to the radio"; got ' + JSON.stringify(fails));
    console.log('ARMED ok: unchanged save writes -> FAIL "unchanged save wrote to the radio"');
  }

  console.log('ok: S543 OM-MT3 Neighbor Info map note + settings section (armed)');
})().catch(e => { console.error('FAIL: ' + (e && e.stack || e)); process.exit(1); });
