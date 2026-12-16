// S543 round OM-INFO — one "Info" section per radio in Settings, for BOTH
// Meshtastic and MeshCore, same layout on both sides.
//
// Template pins:
//  - MT: #mt-info-section at the TOP of the radio settings (before any details
//    group, NOT inside a collapsed group), with #mt-info-content/#mt-info-asof,
//    a ↻ Refresh calling refreshMtInfo and the every-15-min hint.
//  - MC: #mc-info-section at the TOP of the radio settings (same), ↻ Refresh
//    calling loadMcInfo, and the old "Device info"/"Node stats" blocks GONE
//    from the Device group (reboot/debug stay there).
//  - ARMED: putting an old MC Node stats block back -> FAIL "duplicate stats".
// JS pins (real app.js in a fake DOM):
//  - _renderMtInfo renders LocalStats + deviceMetrics with units, "as of <age>",
//    missing values as "-", and exact "Your radio has not sent its statistics yet."
//    when no LocalStats ever arrived; battery 101 = firmware's USB powered.
//  - refreshMtInfo POSTs /stats/refresh once and renders the fresh values.
//  - loadMcInfo fetches /device_info + /stats, merges them into ONE table with
//    "as of <fetch time>" and writes nothing to the removed old blocks.
//  - opening Settings -> MeshCore (switchSettingsTab('mc')) loads the Info section.
//  - loadNodeConfig renders the MT Info section from the config response's stats.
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

// ── Template checks ────────────────────────────────────────────────────────
function settingsPanel(text) {
  const start = text.indexOf('<div class="panel" id="panel-settings">');
  const end = text.indexOf('<!-- Pip map', start);
  return text.slice(start, end);
}

// Armed detector for the old MC stats blocks: any copy of them (or a second
// MC info table) is reported with the exact failure phrase.
function mcDuplicateErrors(text) {
  const panel = settingsPanel(text);
  const errs = [];
  if (!panel) return ['settings panel missing'];
  for (const oldId of ['mc-stats-content', 'mc-device-info-content']) {
    if (panel.indexOf(`id="${oldId}"`) >= 0) errs.push('duplicate stats');
  }
  const devStart = panel.indexOf('<details class="st-group" data-key="mc-device">');
  if (devStart < 0) {
    errs.push('mc-device group missing');
  } else {
    const devBlock = panel.slice(devStart, panel.indexOf('</details>', devStart));
    if (/Node stats|Device info|mc-stats-content|mc-device-info-content/.test(devBlock)) {
      errs.push('duplicate stats');
    }
  }
  if ((panel.match(/id="mc-info-content"/g) || []).length !== 1) errs.push('duplicate stats');
  if ((panel.match(/loadMcInfo\(/g) || []).length !== 1) errs.push('duplicate stats');
  return Array.from(new Set(errs));
}

{
  const mtStart = tpl.indexOf('<div id="node-cfg-content"');
  const mtEnd = tpl.indexOf('</div><!-- /node-cfg-content -->', mtStart);
  const mtBlock = tpl.slice(mtStart, mtEnd);
  const mtInfo = mtBlock.indexOf('id="mt-info-section"');
  const mtFirstGroup = mtBlock.indexOf('<details class="st-group" data-key="mt-identity"');
  assert(mtInfo >= 0, 'MT Info section (#mt-info-section) missing');
  assert(mtFirstGroup >= 0 && mtInfo < mtFirstGroup,
    'MT Info must be at the TOP of the radio settings, before the details groups');
  assert(!mtBlock.slice(0, mtInfo).includes('<details'),
    'MT Info must NOT be buried inside a collapsed group');
  assert(mtBlock.includes('id="mt-info-content"') && mtBlock.includes('id="mt-info-asof"'),
    'MT Info needs content + as-of elements');
  assert(/onclick="refreshMtInfo\(this\)"/.test(mtBlock), 'MT Info needs a ↻ refresh calling refreshMtInfo');
  assert(mtBlock.includes('Updated whenever the radio sends its stats (every 15 min).'),
    'MT Info hint missing "Updated whenever the radio sends its stats (every 15 min)."');
  const mtHint = mtBlock.match(/id="mt-info-hint"[^>]*>([^<]+)</);
  assert(mtHint && /memory/i.test(mtHint[1]) && /restart/i.test(mtHint[1]),
    'MT Info hint must say the last values are memory-only and a restart clears them');

  const mcStart = tpl.indexOf('<div class="settings-section" id="mc-node-settings-section"');
  const mcEnd = tpl.indexOf('</div><!-- /mc-node-settings-section -->', mcStart);
  const mcBlock = tpl.slice(mcStart, mcEnd);
  const mcInfo = mcBlock.indexOf('id="mc-info-section"');
  const mcFirstGroup = mcBlock.indexOf('<details class="st-group" data-key="mc-radio"');
  assert(mcInfo >= 0, 'MC Info section (#mc-info-section) missing');
  assert(mcFirstGroup >= 0 && mcInfo < mcFirstGroup,
    'MC Info must be at the TOP of the radio settings, before the details groups');
  assert(!mcBlock.slice(0, mcInfo).includes('<details'),
    'MC Info must NOT be buried inside a collapsed group');
  assert(mcBlock.includes('id="mc-info-content"') && mcBlock.includes('id="mc-info-asof"'),
    'MC Info needs content + as-of elements');
  assert(/onclick="loadMcInfo\(/.test(mcBlock), 'MC Info needs a ↻ refresh calling loadMcInfo');
  assert(mcBlock.indexOf('id="info"') < 0, 'unexpected id="info"');

  const dupes = mcDuplicateErrors(tpl);
  assert(dupes.length === 0, 'duplicate stats: ' + dupes.join(', '));

  const devStart = mcBlock.indexOf('<details class="st-group" data-key="mc-device">');
  const devBlock = mcBlock.slice(devStart, mcBlock.indexOf('</details>', devStart));
  assert(/id="mc-debug-btn"/.test(devBlock) && /rebootMcNode\(this\)/.test(devBlock),
    'the MC Device group must keep Debug events + Reboot device');
}

// ── Fake DOM sandbox (same shape as test_s543_om_mt3.js) ──────────────────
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
    options: [],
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
  const mapState = {
    removeLayer() {}, hasLayer() { return false; }, addLayer() {},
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
    marker: () => ({
      bindPopup() { return this; }, bindTooltip() { return this; },
      addTo() { return this; }, on() { return this; },
      closeTooltip() {}, openTooltip() {}, openPopup() {}, closePopup() {},
      setLatLng() { return this; }, setIcon() { return this; },
      setPopupContent() { return this; }, setTooltipContent() { return this; },
      setZIndexOffset() { return this; }, getLatLng: () => ({ lat: 0, lng: 0 }),
      getElement: () => null,
    }),
    polyline: () => ({
      bindTooltip() { return this; }, addTo() { return this; },
      setStyle() { return this; }, getBounds: () => ({ isValid: () => false }),
      remove() {},
    }),
    circle: () => ({ addTo() { return this; }, bindPopup() { return this; }, setStyle() { return this; } }),
    layerGroup: () => ({
      addTo() { return this; }, clearLayers() {}, addLayer() {},
      getBounds: () => ({ pad: () => ({ isValid: () => false }) }),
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

// Shared S544 OM-FW checks: row extraction + got/want assertions. Kept as a
// string so the same checks run on the real app.js and on the armed mutations.
const FW_HELPERS = `
  function mcRowVal(html, label) {
    const m = html.match(new RegExp('>' + label + '</td><td>([^<]*)</td>'));
    return m ? m[1] : null;
  }
  function mcClean(v) {
    if (v === null || v === undefined || typeof v === 'boolean') return '';
    return String(v).trim();
  }
  function mcFwErrors(html, dev) {
    const errs = [];
    const ver = mcClean(dev.ver);
    const proto = mcClean(dev['fw ver']);
    const wantFw = ver && proto ? ver + ' · protocol ' + proto
      : ver ? ver
      : proto ? 'protocol ' + proto : '-';
    const gotFw = mcRowVal(html, 'Firmware');
    if (gotFw !== wantFw) {
      if (proto && gotFw === proto) {
        errs.push("protocol code shown as firmware: got '" + gotFw + "', want '" + wantFw + "'");
      } else {
        errs.push("firmware row: got '" + gotFw + "', want '" + wantFw + "'");
      }
    }
    const wantBuild = mcClean(dev.fw_build) || '-';
    const gotBuild = mcRowVal(html, 'Build');
    if (gotBuild !== wantBuild) {
      if (!mcClean(dev.fw_build) && ver && gotBuild === ver) {
        errs.push("build falls back to ver: got '" + gotBuild + "', want '" + wantBuild + "'");
      } else {
        errs.push("build row: got '" + gotBuild + "', want '" + wantBuild + "'");
      }
    }
    const mode = dev.path_hash_mode;
    let wantHash = '-';
    if (mode !== null && mode !== undefined && mode !== '' && typeof mode !== 'boolean') {
      const m = Number(mode);
      if (Number.isInteger(m) && m >= 0 && m <= 2) {
        const bytes = m + 1;
        wantHash = bytes + ' byte' + (bytes === 1 ? '' : 's') + ' per hop';
      }
    }
    const gotHash = mcRowVal(html, 'Path hash');
    if (gotHash !== wantHash) {
      errs.push("path hash row: got '" + gotHash + "', want '" + wantHash + "'");
    }
    return errs;
  }
`;

const SCENARIO = `
  const failures = [];
  const check = (cond, msg) => { if (!cond) failures.push(msg); };
  const flush = async (n = 16) => { for (let i = 0; i < n; i++) await Promise.resolve(); };
  const NOW = Math.floor(Date.now() / 1000);
  const mtContent = document.getElementById('mt-info-content');
  const mtAsof = document.getElementById('mt-info-asof');
  const mcContent = document.getElementById('mc-info-content');
  const mcAsof = document.getElementById('mc-info-asof');

  // ── 1. MT Info renders LocalStats + own deviceMetrics with units and age ──
  _renderMtInfo({
    has_local_stats: true,
    local_stats_ts: NOW - 180,
    local_stats_age_secs: 180,
    local_stats: {
      uptime_seconds: 7200, channel_utilization: 4.5, air_util_tx: 0.8,
      num_packets_rx: 456, num_packets_tx: 123, num_packets_rx_bad: 7,
      num_rx_dupe: 3, num_tx_relay: 9, num_online_nodes: 5, num_total_nodes: 42,
      noise_floor: -104,
    },
    device_metrics: { battery_level: 87, voltage: 4.11, uptime_seconds: 7000 },
  }, {
    firmware_version: '2.7.10.abcdef', hardware_model: 'Heltec WSL V3', radio_role: 'CLIENT',
  });
  const mtHtml = mtContent.innerHTML;
  for (const label of ['Firmware', 'Hardware / Model', 'Role', 'Battery', 'Uptime',
    'Noise floor', 'Channel utilisation', 'TX airtime', 'Packets received', 'Packets sent',
    'Packets bad', 'Duplicates', 'Relayed', 'Nodes online / total']) {
    check(mtHtml.includes('>' + label + '</td>'), 'MT Info row missing: ' + label);
  }
  check(mtHtml.includes('2.7.10.abcdef'), 'MT firmware not rendered: ' + mtHtml);
  check(mtHtml.includes('Heltec WSL V3'), 'MT hardware not rendered');
  check(mtHtml.includes('>CLIENT<'), 'MT role not rendered');
  check(mtHtml.includes('87% (4.11 V)'), 'MT battery not rendered with voltage: ' + mtHtml);
  check(mtHtml.includes('2h 0m'), 'MT uptime not rendered with units');
  check(mtHtml.includes('-104 dBm'), 'MT noise floor not rendered in dBm');
  check(mtHtml.includes('4.5 %') && mtHtml.includes('0.8 %'), 'MT utilisation/airtime missing %');
  check(mtHtml.includes('>456<') && mtHtml.includes('>123<') && mtHtml.includes('>7<'),
    'MT packet counters missing');
  check(mtHtml.includes('>3<') && mtHtml.includes('>9<'), 'MT dupe/relayed missing');
  check(mtHtml.includes('5 / 42'), 'MT nodes online/total missing: ' + mtHtml);
  check(!mtHtml.includes('Your radio has not sent its statistics yet.'),
    'a stored LocalStats must not show the not-sent note');
  check(/^as of 3m ago \\(\\d{2}:\\d{2}:\\d{2}\\)$/.test(mtAsof.textContent),
    'MT as-of must show the LocalStats age: ' + JSON.stringify(mtAsof.textContent));

  // ── 2. Missing values show "-" (e.g. noise_floor on firmware < 2.7.25) ────
  _renderMtInfo({
    has_local_stats: true,
    local_stats_ts: NOW - 10,
    local_stats_age_secs: 10,
    local_stats: { uptime_seconds: 60, num_packets_rx: 0 },
    device_metrics: null,
  }, { firmware_version: 'unknown', hardware_model: 'unknown', radio_role: 'unknown' });
  const missHtml = mtContent.innerHTML;
  check(missHtml.includes('>Firmware</td><td>-<'), 'unknown firmware must show "-"');
  check(missHtml.includes('>Noise floor</td><td>-<'), 'missing noise floor must show "-": ' + missHtml);
  check(missHtml.includes('>Packets received</td><td>0<'), 'a real zero counter must show 0, not "-"');
  check(missHtml.includes('>Battery</td><td>-<'), 'missing battery must show "-"');

  // ── 3. Never sent LocalStats: exact sentence + as of - ───────────────────
  _renderMtInfo({
    has_local_stats: false, local_stats: null, local_stats_ts: null,
    local_stats_age_secs: null, device_metrics: null,
  }, { firmware_version: '2.7.10', hardware_model: 'Heltec WSL V3', radio_role: 'CLIENT' });
  check(mtContent.innerHTML.includes('Your radio has not sent its statistics yet.'),
    'empty MT stats must show the exact not-sent sentence');
  check(mtAsof.textContent === 'as of -', 'empty MT stats must show "as of -"');
  check(mtContent.innerHTML.includes('>Noise floor</td><td>-<'),
    'empty MT stats must still show "-" values');

  // ── 4. MT refresh POSTs once and renders the fresh values ─────────────────
  _selectedNodeId = 'mt1';
  _nodeCfgData = {
    firmware_version: '2.7.10', hardware_model: 'Heltec WSL V3', radio_role: 'CLIENT',
  };
  let fetchLog = [];
  fetch = function (url, opts) {
    fetchLog.push({ url, opts });
    return Promise.resolve({ ok: true, status: 200, json: async () => ({
      ok: true, fetched: true, error: null,
      radio_info: { firmware_version: '2.7.25', hardware_model: 'Heltec WSL V3', role: 'ROUTER' },
      stats: {
        has_local_stats: true, local_stats_ts: NOW, local_stats_age_secs: 0,
        local_stats: { uptime_seconds: 30, noise_floor: -98, num_packets_rx: 999 },
        device_metrics: { battery_level: 101, voltage: 4.2 },
      },
    }) });
  };
  const btn = { textContent: '↻ Refresh', disabled: false };
  refreshMtInfo(btn);
  await flush();
  check(fetchLog.length === 1 && fetchLog[0].url === '/api/radio/mt1/stats/refresh' &&
        fetchLog[0].opts && fetchLog[0].opts.method === 'POST',
    'MT refresh must POST /api/radio/<id>/stats/refresh once: ' + JSON.stringify(fetchLog));
  check(mtContent.innerHTML.includes('-98 dBm') && mtContent.innerHTML.includes('>999<'),
    'MT refresh must render the freshly fetched values');
  check(mtContent.innerHTML.includes('USB powered'),
    'battery 101 must show as USB powered (firmware magic value)');
  check(mtContent.innerHTML.includes('>ROUTER<'), 'refreshed role must be rendered');
  check(mtAsof.textContent.includes('as of just now'), 'fresh LocalStats age must say just now');
  check(document.getElementById('mt-info-status').textContent === 'Fresh statistics received.',
    'refresh success status missing');
  check(btn.disabled === false && btn.textContent === '↻ Refresh',
    'refresh button must return to its idle state');

  // ── 5. MC Info fetches /device_info + /stats and merges into ONE table ────
  mcSettingsRadioId = 'mc1';
  activeMcRadioId = 'mc1';
  mcLastStatus.mc1 = { status: 'connected', name: 'TTGO' };
  fetchLog = [];
  fetch = function (url) {
    fetchLog.push(url);
    if (url === '/api/mc/mc1/device_info') {
      return Promise.resolve({ ok: true, status: 200, json: async () => ({
        device: { 'fw ver': '1.7.3', fw_build: 'abc123', max_contacts: 300, max_channels: 8, repeat: true },
        battery: { level: 4150, used_kb: 100, total_kb: 500 },
        node_info: { public_key: 'aabbccddeeff00112233', id: 'aabbccddeeff' },
      }) });
    }
    if (url === '/api/mc/mc1/stats') {
      return Promise.resolve({ ok: true, status: 200, json: async () => ({
        core: { battery_mv: 4150, uptime_secs: 3600, errors: 2, queue_len: 0 },
        radio: { noise_floor: -104, last_rssi: -51, last_snr: 13.5, tx_air_secs: 2477, rx_air_secs: 3036 },
        packets: { recv: 4239, sent: 3285, flood_tx: 3169, direct_tx: 116,
                   flood_rx: 3744, direct_rx: 494, recv_errors: 1174 },
      }) });
    }
    return Promise.resolve({ ok: false, status: 404, json: async () => ({ error: 'not found' }) });
  };
  loadMcInfo('mc1');
  await flush();
  check(fetchLog.includes('/api/mc/mc1/device_info') && fetchLog.includes('/api/mc/mc1/stats'),
    'MC Info must fetch /device_info and /stats: ' + JSON.stringify(fetchLog));
  const mcHtml = mcContent.innerHTML;
  for (const label of ['Firmware', 'Hardware / Model', 'Battery', 'Uptime', 'Noise floor',
    'RX + TX airtime', 'Packets received', 'Packets sent', 'Packets bad', 'Last RSSI', 'Last SNR']) {
    check(mcHtml.includes('>' + label + '</td>'), 'MC Info row missing: ' + label);
  }
  check(mcHtml.includes('1.7.3') && mcHtml.includes('abc123'), 'MC firmware/build missing');
  check(mcHtml.includes('4.15 V'), 'MC battery missing in V');
  check(mcHtml.includes('1h 0m'), 'MC uptime missing with units');
  check(mcHtml.includes('-104 dBm'), 'MC noise floor missing in dBm');
  check(mcHtml.includes('RX 50m 36s') && mcHtml.includes('TX 41m 17s'), 'MC airtime missing: ' + mcHtml);
  check(mcHtml.includes('>4239<') && mcHtml.includes('>3285<') && mcHtml.includes('>1174<'),
    'MC packet counters missing');
  check(mcHtml.includes('-51 dBm') && mcHtml.includes('13.5 dB'), 'MC last RSSI/SNR missing');
  check(mcHtml.includes('100 KB / 500 KB') && mcHtml.includes('>300<') && mcHtml.includes('>Yes<'),
    'MC old Device info values must move into the Info table');
  check(mcHtml.includes('aabbccddeeff00112233'), 'MC radio key must move into the Info table');
  check(/^as of \\d{2}:\\d{2}:\\d{2}$/.test(mcAsof.textContent) ||
        /^as of \\d{1,2}:\\d{2}:\\d{2} (AM|PM)$/.test(mcAsof.textContent),
    'MC as-of must be the fetch time: ' + JSON.stringify(mcAsof.textContent));
  check(document.getElementById('mc-stats-content').innerHTML === '' &&
        document.getElementById('mc-device-info-content').innerHTML === '',
    'MC Info must not write the removed old stats blocks');

  // ── 6. Opening Settings -> MeshCore loads the Info section ────────────────
  fetchLog = [];
  loadMcChannelsList = () => {};
  loadMcScopeSettings = () => {};
  settingsMcScanPorts = () => {};
  loadPassiveIntelManager = () => {};
  renderPassiveCollectors = () => {};
  document.getElementById('settings-mc-port-select').options = [{ value: 'port1' }];
  mcSettingsRadioId = null;
  activeMcRadioId = 'mc1';
  switchSettingsTab('mc');
  await flush();
  check(fetchLog.includes('/api/mc/mc1/device_info') && fetchLog.includes('/api/mc/mc1/stats'),
    'opening Settings -> MeshCore must load the MC Info section: ' + JSON.stringify(fetchLog));

  // ── 7. loadNodeConfig renders the MT Info section from the config API ─────
  _selectedNodeId = 'mt1';
  _nodeCfgData = null;
  fetchLog = [];
  fetch = function (url) {
    fetchLog.push(url);
    return Promise.resolve({ ok: true, status: 200, json: async () => ({
      long_name: 'Own', short_name: 'OWN', hw_model: 'HELTEC',
      device_roles: { 0: 'CLIENT' }, lora_regions: { 3: 'EU_868' }, modem_presets: { 0: 'LONG_FAST' },
      role: 0, region: 3, modem_preset: 0, tx_power: 0, hop_limit: 3,
      gps_mode: 1, pos_broadcast_secs: 0, smart_position: false, pos_precision: 13,
      fixed_position: false, power_saving: false, shutdown_after_secs: 0,
      screen_on_secs: 0, flip_screen: false, display_units: 0,
      tel_device: 0, tel_env: 0, mqtt_enabled: false, mqtt_map: false,
      bt_enabled: false, bt_mode: 0, bt_fixed_pin: 0,
      wifi_enabled: false, wifi_ap_mode: false, wifi_ssid: '', wifi_psk_set: false,
      firmware_version: '2.7.10', hardware_model: 'Heltec WSL V3', radio_role: 'CLIENT',
      stats: {
        has_local_stats: true, local_stats_ts: NOW - 120, local_stats_age_secs: 120,
        local_stats: { uptime_seconds: 600, noise_floor: -102, num_packets_rx: 777 },
        device_metrics: { battery_level: 101, voltage: 4.2 },
      },
    }) });
  };
  loadNodeChannels = () => {};
  loadMtCleanupPrefs = () => {};
  _renderNeighborInfoForm = () => {};
  btModeChange = () => {};
  loadNodeConfig();
  await flush();
  check(fetchLog.includes('/api/radio/mt1/config'), 'loadNodeConfig must fetch /config');
  check(mtContent.innerHTML.includes('-102 dBm') && mtContent.innerHTML.includes('>777<') &&
        mtContent.innerHTML.includes('USB powered'),
    'loadNodeConfig must render the config response stats in MT Info: ' + mtContent.innerHTML);
  check(mtAsof.textContent.includes('as of 2m ago'),
    'MT Info as-of from config must use the LocalStats age: ' + JSON.stringify(mtAsof.textContent));

  // ── 8. MC firmware truth (S544 OM-FW) ────────────────────────────────────
  const RAW_MC_DEV = {
    ble_pin: 0, 'fw ver': 14, fw_build: '15 Oct 2026', max_channels: 40,
    max_contacts: 350, model: 'Heltec V3', path_hash_mode: 1, repeat: false,
    ver: 'v1.18.0',
  };
  const mcInfo = (dev) => {
    _renderMcInfo({ device: dev, battery: {}, node_info: {} }, { core: {}, radio: {}, packets: {} }, NOW, '');
    return mcContent.innerHTML;
  };
  const rawFwHtml = mcInfo(RAW_MC_DEV);
  for (const e of mcFwErrors(rawFwHtml, RAW_MC_DEV)) failures.push(e);
  check(mcRowVal(rawFwHtml, 'Firmware') === 'v1.18.0 · protocol 14',
    'raw Firmware got ' + JSON.stringify(mcRowVal(rawFwHtml, 'Firmware')) +
    ', want "v1.18.0 · protocol 14"');
  check(mcRowVal(rawFwHtml, 'Build') === '15 Oct 2026',
    'raw Build got ' + JSON.stringify(mcRowVal(rawFwHtml, 'Build')) + ', want "15 Oct 2026"');
  check(mcRowVal(rawFwHtml, 'Path hash') === '2 bytes per hop',
    'raw Path hash got ' + JSON.stringify(mcRowVal(rawFwHtml, 'Path hash')) + ', want "2 bytes per hop"');

  // Older firmware: no ver -> "protocol 14", never a bare number.
  const noVerDev = { 'fw ver': 14, fw_build: '15 Oct 2026', path_hash_mode: 1 };
  const noVerHtml = mcInfo(noVerDev);
  for (const e of mcFwErrors(noVerHtml, noVerDev)) failures.push(e);
  check(mcRowVal(noVerHtml, 'Firmware') === 'protocol 14',
    'no-ver Firmware got ' + JSON.stringify(mcRowVal(noVerHtml, 'Firmware')) + ', want "protocol 14"');
  check(mcRowVal(noVerHtml, 'Firmware') !== '14',
    'no-ver Firmware must never show a bare protocol number');

  // Nothing present -> "-" on all three rows.
  const nothingDev = {};
  const nothingHtml = mcInfo(nothingDev);
  for (const e of mcFwErrors(nothingHtml, nothingDev)) failures.push(e);
  check(mcRowVal(nothingHtml, 'Firmware') === '-' &&
        mcRowVal(nothingHtml, 'Build') === '-' &&
        mcRowVal(nothingHtml, 'Path hash') === '-',
    'empty device_info got Firmware=' + JSON.stringify(mcRowVal(nothingHtml, 'Firmware')) +
    ', Build=' + JSON.stringify(mcRowVal(nothingHtml, 'Build')) +
    ', Path hash=' + JSON.stringify(mcRowVal(nothingHtml, 'Path hash')) +
    ', want "-" on all three');

  // ver without fw_build -> Build stays "-" (no dev.ver fallback there).
  const noBuildDev = { ver: 'v1.18.0', 'fw ver': 14 };
  for (const e of mcFwErrors(mcInfo(noBuildDev), noBuildDev)) failures.push(e);
  // ver without protocol code -> just the version string.
  const noProtoDev = { ver: 'v1.18.0', fw_build: '15 Oct 2026' };
  for (const e of mcFwErrors(mcInfo(noProtoDev), noProtoDev)) failures.push(e);

  // Path hash mapping 0/1/2 = 1/2/3 bytes per hop, consistent with _mcPathHashModeLabel.
  for (const mode of [0, 1, 2]) {
    const bytes = mode + 1;
    const wantLabel = bytes + 'B/hop';
    check(_mcPathHashModeLabel(mode) === wantLabel,
      'path hash label cross-check mode ' + mode + ' got ' + JSON.stringify(_mcPathHashModeLabel(mode)) + ', want ' + JSON.stringify(wantLabel));
    const dev = { path_hash_mode: mode };
    const html = mcInfo(dev);
    const wantText = bytes + ' byte' + (bytes === 1 ? '' : 's') + ' per hop';
    check(mcRowVal(html, 'Path hash') === wantText,
      'path_hash_mode ' + mode + ' got ' + JSON.stringify(mcRowVal(html, 'Path hash')) + ', want ' + JSON.stringify(wantText));
  }
  const strModeHtml = mcInfo({ path_hash_mode: '1' });
  check(mcRowVal(strModeHtml, 'Path hash') === '2 bytes per hop',
    'string path_hash_mode got ' + JSON.stringify(mcRowVal(strModeHtml, 'Path hash')) + ', want "2 bytes per hop"');
  for (const bad of [null, 3, -1, 'x']) {
    const html = mcInfo({ path_hash_mode: bad });
    check(mcRowVal(html, 'Path hash') === '-',
      'invalid path_hash_mode ' + String(bad) + ' got ' + JSON.stringify(mcRowVal(html, 'Path hash')) + ', want "-"');
  }

  return failures;
`;

async function runChecks(sourceText) {
  const sandbox = makeSandbox();
  return await vm.runInNewContext(
    sourceText + '\n' + FW_HELPERS + '\n;(async function(){\n' + SCENARIO + '\n})()',
    sandbox,
    { filename: 'app.js+info' }
  );
}

async function runFwScenario(sourceText, device) {
  const sandbox = makeSandbox();
  const scenario = `
    const dev = ${JSON.stringify(device)};
    _renderMcInfo({ device: dev, battery: {}, node_info: {} }, { core: {}, radio: {}, packets: {} }, 1700000000, '');
    const html = document.getElementById('mc-info-content').innerHTML;
    return mcFwErrors(html, dev);
  `;
  return await vm.runInNewContext(
    sourceText + '\n' + FW_HELPERS + '\n;(async function(){\n' + scenario + '\n})()',
    sandbox,
    { filename: 'app.js+fw-arm' }
  );
}

(async () => {
  const failures = await runChecks(baseSrc);
  if (failures && failures.length) {
    console.error('FAIL: ' + failures.join('; '));
    process.exit(1);
  }
  console.log('ok: radio Info sections (MT LocalStats + deviceMetrics, MC device_info+stats, both load on open/refresh)');

  // ── ARMED: keeping the old MC Node stats block -> FAIL "duplicate stats" ──
  {
    const needle = '<div class="st-group-body">\n          <div class="st-danger">\n            <div class="st-sub" style="margin-top:0">Device actions</div>';
    assert(tpl.includes(needle), 'ARM setup: mc-device group body not found');
    const bad = tpl.replace(
      needle,
      '<div class="st-group-body">\n          <div class="st-sub-row"><div class="st-sub" style="margin:0">Node stats</div></div>\n          <div id="mc-stats-content">-</div>\n          <div class="st-danger">\n            <div class="st-sub" style="margin-top:0">Device actions</div>'
    );
    const errs = mcDuplicateErrors(bad);
    assert(errs.some(e => e === 'duplicate stats'),
      'ARM: keeping the old MC Node stats block must fail with "duplicate stats"; got ' + JSON.stringify(errs));
    console.log('ARMED ok: old MC Node stats block kept -> FAIL "duplicate stats"');
  }

  // ── ARMED: dev['fw ver'] shown as Firmware -> FAIL "protocol code shown as firmware" ──
  {
    const GOOD_FW = [
      "    const mcVer = _mcInfoCleanText(dev.ver);",
      "    const mcProto = _mcInfoCleanText(dev['fw ver']);",
      "    const fwVer = mcVer && mcProto",
      "      ? `${mcVer} · protocol ${mcProto}`",
      "      : (mcVer || (mcProto ? `protocol ${mcProto}` : '-'));",
      "    const fwBld = _mcInfoCleanText(dev.fw_build) || '-';",
    ].join('\n');
    const BAD_FW = [
      "    const fwVerRaw = dev['fw ver'] !== null && dev['fw ver'] !== undefined",
      "      ? dev['fw ver']",
      "      : (dev.fw_ver !== null && dev.fw_ver !== undefined ? dev.fw_ver : dev.firmware);",
      "    const fwVer = (fwVerRaw !== null && fwVerRaw !== undefined && String(fwVerRaw) !== '') ? String(fwVerRaw) : '-';",
      "    const fwBldRaw = dev.fw_build || dev.ver || dev.build;",
      "    const fwBld = fwBldRaw ? String(fwBldRaw) : '-';",
    ].join('\n');
    assert(baseSrc.includes(GOOD_FW), 'ARM setup: new firmware block not found in app.js');
    const badSrc = baseSrc.replace(GOOD_FW, BAD_FW);
    assert(badSrc !== baseSrc, 'ARM setup: firmware block replacement had no effect');
    const RAW = { ble_pin: 0, 'fw ver': 14, fw_build: '15 Oct 2026', max_channels: 40, max_contacts: 350, model: 'Heltec V3', path_hash_mode: 1, repeat: false, ver: 'v1.18.0' };
    const rawErrs = await runFwScenario(badSrc, RAW);
    const rawHit = rawErrs.find(e => e.indexOf('protocol code shown as firmware') >= 0);
    assert(rawHit, 'ARM: dev[\'fw ver\'] shown as Firmware must fail with "protocol code shown as firmware"; got ' + JSON.stringify(rawErrs));
    console.log('ARMED ok: dev[\'fw ver\'] shown as Firmware -> FAIL "' + rawHit + '"');
    const oldErrs = await runFwScenario(badSrc, { 'fw ver': 14, fw_build: '15 Oct 2026' });
    const oldHit = oldErrs.find(e => e.indexOf('protocol code shown as firmware') >= 0);
    assert(oldHit, 'ARM: old firmware without ver must fail with "protocol code shown as firmware"; got ' + JSON.stringify(oldErrs));
    console.log('ARMED ok: older firmware bare protocol number -> FAIL "' + oldHit + '"');
  }

  // ── ARMED: Build falling back to dev.ver -> FAIL ──────────────────────────
  {
    const GOOD_BUILD = "    const fwBld = _mcInfoCleanText(dev.fw_build) || '-';";
    const BAD_BUILD = "    const fwBld = _mcInfoCleanText(dev.fw_build || dev.ver) || '-';";
    assert(baseSrc.includes(GOOD_BUILD), 'ARM setup: new build line not found in app.js');
    const badSrc = baseSrc.replace(GOOD_BUILD, BAD_BUILD);
    assert(badSrc !== baseSrc, 'ARM setup: build line replacement had no effect');
    const errs = await runFwScenario(badSrc, { ver: 'v1.18.0', 'fw ver': 14 });
    const hit = errs.find(e => e.indexOf('build falls back to ver') >= 0);
    assert(hit, 'ARM: Build falling back to ver must fail with "build falls back to ver"; got ' + JSON.stringify(errs));
    console.log('ARMED ok: Build falling back to dev.ver -> FAIL "' + hit + '"');
  }

  console.log('ok: S544 OM-FW MC firmware version + protocol code, build and path hash (armed)');
})().catch(e => { console.error('FAIL: ' + (e && e.stack || e)); process.exit(1); });
