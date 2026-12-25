// S555-Q2: Ping panel UI for a repeater / room server, as ONE readable panel.
//
// Runs the real app.js Ping functions against fake DOM/fetch:
//  - summary line at the top: "Hears us at X dB · battery 3.9 V (~67 %) · up 3 d";
//  - sections in order Trace -> Anonymous (owner, clock, regions) -> Guest
//    status (status, telemetry, neighbours);
//  - trace SNR "It hears us at X dB SNR, we hear it at Y dB SNR" and the
//    "no known route, trace skipped" case;
//  - clock difference + "clock wrong" flag when >5 minutes off;
//  - battery approx % (4.20 V=100 %, 3.30 V=0 %, clamped);
//  - each section shows its own "no answer" when nothing came back;
//  - a silent guest login with another step proving reachability shows
//    "No answer to the guest login: this repeater most likely has a guest
//    password. Status needs a login." + the Open RPTR Manage button;
//  - a blank guest login is never stored in localStorage; a saved login is
//    still sent when present.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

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

const fnNames = [
  '_mcPingTargetType', '_mcPingResponderTarget', '_mcPingFmtRtt',
  '_mcPingTraceRes', '_mcPingTraceOut', '_mcPingTraceOnReply',
  '_mcPingBatPctFromMv', '_mcPingBatPctFromV', '_mcPingFmtUptimeShort',
  '_mcPingFmtSnrSigned', '_mcPingFmtWait', '_mcPingWaitSuffix',
  '_mcPingTraceIsRelayed', '_mcPingTraceVia', '_mcPingTraceHopText',
  '_mcPingLoginLabel', '_mcPingStoredRelays', '_mcPingRouteBackInfo',
  '_mcPingRegionsHtml', '_mcPingClockUtc', '_mcPingClockHtml',
  '_mcPingSummaryText', '_mcPingTelemetryHtml', '_mcPingNeighboursHtml',
  '_mcPingCompanionHtml', '_mcPingStatusRowsHtml', '_mcPingRenderResult',
  'doMcPing',
];
const fnSource = fnNames.map(n => extractFunction(src, n)).join('\n\n');

function buildHarness(opts = {}) {
  const els = {};
  const mkEl = id => ({
    id, style: {}, dataset: {}, innerHTML: '', textContent: '',
    classList: { contains: () => false, toggle: () => {} },
  });
  for (const id of ['mc-statusreq-panel', 'mc-statusreq-title', 'mc-statusreq-body']) els[id] = mkEl(id);
  const document = {
    getElementById: id => (id === 'mc-ping-trace-block' ? (opts.traceBlock || null) : (els[id] || null)),
  };
  const storageData = Object.assign({}, opts.storage || {});
  const localStorage = {
    getItem: k => (k in storageData ? storageData[k] : null),
    setItem: (k, v) => { storageData[k] = String(v); },
    removeItem: k => { delete storageData[k]; },
  };
  const launches = [];
  const timers = [];
  const fetched = [];
  const state = {
    tracesOn: opts.tracesOn !== false,
    hoverCleared: 0,
    contacts: opts.contacts || {},
    updated: [],
    detailSizeCalls: [],
    traceStarts: [],
  };
  const code = [
    'let _mcStatusReqPending = null;',
    'let _mcPingPathActive = false;',
    'let _mcRxTracesOn = true;',
    'let _mcSenseLogEntries = [];',
    'const leafletMap = {};',
    'const BASE_PATH = "";',
    'function setTraces(v) { _mcRxTracesOn = !!v; }',
    'function escHtml(s) { return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }',
    'function jsSafe(s) { return String(s == null ? "" : s).replace(/\\\\/g,"\\\\\\\\").replace(/\'/g,"\\\\\'"); }',
    'function mcPathHopLabel(n) { return Number(n) === 0 ? "direct" : `${n} hops`; }',
    'function _mcDetailApplySize(panel, kind) { state.detailSizeCalls.push([panel.id, kind]); }',
    'function showMcHoverPath(p, on) { if (!on) state.hoverCleared++; }',
    'function _mcStartPingTrace(pk, rid, name) { state.traceStarts.push([pk, rid, name]); }',
    'function _mcRemotePasswordKey(pk, rid) { return `mcRemotePassword:${rid || ""}:${(pk || "").slice(0,12)}`; }',
    'function findMcContactByKeyPrefix(pk, rid) { return state.contacts[String(pk || "").slice(0,12)] || null; }',
    'function _mcSenseRadioPos(rid) { return [46.0, 14.0]; }',
    'function decodeMcPath(contact, rLat, rLon, rid) {',
    '  if (!contact) return null;',
    '  if (Number(contact.out_path_len) < 0) return { points: [[rLat, rLon], [46.1, 14.1]], flood: true, hops: [] };',
    '  const pts = [[rLat, rLon], [46.1, 14.1]];',
    '  if (Number(contact.out_path_len) > 0) pts.splice(1, 0, [46.05, 14.05]);',
    '  return { points: pts, flood: false, hops: Number(contact.out_path_len) > 0 ? [{hash:"aa", name:"HOP"}] : [] };',
    '}',
    'function decodeMcEventPath(evt, cLat, cLon, rLat, rLon, rid) {',
    '  if (evt && Number(evt.path_len) > 0) return { points: [[rLat, rLon], [46.05, 14.05], [cLat, cLon]], hops: [{hash:"bb", name:"REPLY HOP"}] };',
    '  if (cLat != null && cLon != null && rLat != null) return { points: [[rLat, rLon], [cLat, cLon]], hops: [] };',
    '  return null;',
    '}',
    'function decodeMcRelayPath() { return null; }',
    'function _mcRxLaunch(res) { launches.push(JSON.parse(JSON.stringify(res))); }',
    'function _mcAddPingLogEntry(data, contact, pathResult) {',
    '  _mcSenseLogEntries.unshift({ kind:"ping", name: (contact && contact.adv_name) || "target", radioId:data.radio_id, rawPath:data.observed_path || "", pathHashSize:data.observed_path_hash_size || null, hopLen:data.observed_path_len || 0, pathResult:null });',
    '  return 0;',
    '}',
    'function _mcInlineHopPathHtml(entry, pathResult, idx, fallback) { return fallback ? escHtml(fallback) : "-"; }',
    'function _mcLogHopListHtml() { return ""; }',
    'function _mcUpdateContactLastSeen(rid, pk, extra) { state.updated.push({rid, pk, extra}); }',
    'function _mcTraceProbeButton(pk, rid, name) { return `<button>Trace Probe ${escHtml(name)}</button>`; }',
    'function setTimeout(fn, ms) { timers.push(fn); return timers.length; }',
    'function clearTimeout() {}',
    'async function fetch(url, options) {',
    '  fetched.push({url, options});',
    '  if (state.fetchError) throw new Error(state.fetchError);',
    '  return { ok: state.fetchOk !== false, json: async () => (state.fetchJson || {}) };',
    '}',
    fnSource,
    'return { state, launches, timers, fetched,',
    '  runTimers() { while (timers.length) timers.shift()(); },',
    '  setTraces, render: _mcPingRenderResult,',
    '  batPctMv: _mcPingBatPctFromMv, batPctV: _mcPingBatPctFromV,',
    '  summary: _mcPingSummaryText, clockHtml: _mcPingClockHtml,',
    '  out: _mcPingTraceOut, onReply: _mcPingTraceOnReply, doPing: doMcPing };',
  ].join('\n');
  const api = new Function('document', 'localStorage', 'state', 'launches', 'timers', 'fetched', code)(
    document, localStorage, state, launches, timers, fetched
  );
  return { api, state, launches, timers, fetched, els, storage: storageData };
}

function fullQ2Result(over = {}) {
  return Object.assign({
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff',
    reachable: true, rate_limited: false,
    trace: {
      state: 'ok', sent: true, it_hears_us_snr: 8.26, we_hear_it_snr: 7.5,
      relays: [{ hash: 'aa', name: 'Relay One' }], path: [],
    },
    owner: { name: 'Krim RPTR', owner: 'Krim team', clock: 1700000000 },
    reply: { reply_path: 'bbcc', reply_path_len: 2, reply_path_hash_size: 1,
             reply_rssi: -71, reply_snr: 8.26, reply_route_type: 'DIRECT' },
    rtt_ms: 123.4,
    anonymous: {
      state: 'ok', rate_limited: false,
      owner: { state: 'ok', name: 'Krim RPTR', owner: 'Krim team', clock: 1700000000 },
      clock: { state: 'ok', clock: 1700000000, delta_s: -31536000, wrong: true, clock_wrong: true, source: 'owner' },
      regions: { state: 'ok', names: ['si', 'si-lj'] },
    },
    login: { ok: true, source: 'guest', is_admin: false, blank_guest_login: true },
    status_state: 'ok',
    status: {
      bat: 3900, uptime: 3 * 86400 + 3600, noise_floor: -83, last_rssi: -51,
      last_snr: 13.5, nb_recv: 10, nb_sent: 9, sent_flood: 4, sent_direct: 5,
      recv_flood: 6, recv_direct: 4, flood_dups: 2, direct_dups: 1,
      airtime: 120, rx_airtime: 45, tx_queue_len: 1, full_evts: 7, recv_errors: 3,
    },
    telemetry_state: 'ok',
    telemetry: { state: 'ok', battery_v: 3.91, mcu_temp_c: 22.5, readings: [] },
    neighbours_state: 'ok',
    neighbours: { state: 'ok', count: 3, results_count: 3,
                  list: [{ pubkey: 'bbbb', snr: 6.5, name: 'Krim A' },
                         { pubkey: 'cccc', snr: 2.0 }] },
  }, over);
}

// ── 1. Full Q2 panel: summary, sections, trace SNR, clock wrong, battery, telemetry, neighbours
{
  const H = buildHarness();
  const d = fullQ2Result();
  H.api.render(d, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2, latitude: 46, longitude: 14 }, false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  const text = html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
  assert(html.includes('class="mc-ping-summary"') && html.indexOf('mc-ping-summary') < html.indexOf('Trace'),
    'summary line must be at the top, before the sections');
  assert(text.includes('Trace via Relay One'),
    'a relayed trace summary must say Trace via <relay>, not Hears us');
  assert(!text.includes('Hears us at') && !text.includes('It hears us'),
    'a relayed trace must not claim it hears us / we hear it');
  assert(text.includes('battery 3.90 V (~67 %)'), 'summary must show battery V and approx %');
  assert(text.includes('up 3 d'), 'summary must show uptime in days');
  assert(text.includes('Relay One'), 'trace route relays rendered');
  assert(html.indexOf('>Trace<') < html.indexOf('>Anonymous<') &&
         html.indexOf('>Anonymous<') < html.indexOf('>Guest status<'),
    'sections must be in order Trace -> Anonymous -> Guest status');
  assert(text.includes('Krim RPTR') && text.includes('Krim team'), 'owner name/owner text shown');
  assert(text.includes('clock wrong'), 'clock more than 5 min off must be flagged');
  assert(text.includes('si') && text.includes('si-lj'), 'regions shown');
  assert(text.includes('blank login · guest'), 'guest login source shown');
  assert(text.includes('4.10 V') === false && text.includes('3.90 V'), 'battery V shown in status');
  assert(text.includes('~67 % Li-ion, approx.'), 'battery % labelled approx.');
  assert(text.includes('22.5 °C'), 'MCU temperature shown');
  assert(text.includes('3 neighbours') && text.includes('Krim A 6.5 dB SNR'),
    'neighbours count + strongest with SNR');
  assert(text.includes('TX flood / direct (relayed + own)'), 'relayed/transmit counts shown');
  assert(text.includes('Airtime TX / RX'), 'airtime shown');
  assert(text.includes('Errors (rx / full)'), 'errors shown');
  assert(text.includes('123 ms') && text.includes('8.3 dB') && text.includes('-71 dBm'),
    'legacy reply fields still shown');
}

// ── 2. No known route -> trace skipped; each section's own no answer ─────────
{
  const H = buildHarness();
  const d = fullQ2Result({
    reachable: false,
    trace: { state: 'skipped', sent: false, reason: 'no known route, trace skipped' },
    owner: null, reply: {}, rtt_ms: null,
    anonymous: {
      state: 'no_answer', rate_limited: false,
      owner: { state: 'no_answer', note: 'no answer' },
      clock: { state: 'no_answer' },
      regions: { state: 'no_answer', names: [] },
    },
    login: { ok: false, source: 'guest' },
    status_state: 'no_answer',
    status: null,
    telemetry_state: 'no_answer', telemetry: null,
    neighbours_state: 'no_answer', neighbours: null,
  });
  H.api.render(d, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2 }, false);
  const text = H.els['mc-statusreq-body'].innerHTML.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
  assert(text.includes('no known route, trace skipped'), 'no known route must say trace skipped');
  assert(text.includes('No reply'), 'nothing came back must show No reply');
  assert(!text.includes('Reachable'), 'nothing came back must not say Reachable');
  const noAnswerCount = (text.match(/no answer/g) || []).length;
  assert(noAnswerCount >= 6,
    `each section must show its own no answer line (found ${noAnswerCount})`);
  assert(text.includes('Owner : no answer') || /Owner\s*:\s*no answer/.test(text), 'owner no answer');
  assert(/Clock\s*:\s*no answer/.test(text), 'clock no answer');
  assert(/Regions\s*:\s*no answer/.test(text), 'regions no answer');
  assert(/Telemetry\s*:\s*no answer/.test(text), 'telemetry no answer');
  assert(/Neighbours\s*:\s*no answer/.test(text), 'neighbours no answer');
}

// ── 3. Silent guest login (reachable): exact text + RPTR Manage button ──────
{
  const H = buildHarness();
  const d = fullQ2Result({
    status_state: 'login_no_answer_reachable',
    status: null,
    login: { ok: false, source: 'guest' },
    telemetry_state: 'needs_login', telemetry: null,
    neighbours_state: 'needs_login', neighbours: null,
  });
  H.api.render(d, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2 }, false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  const expected = 'No answer to the guest login: this repeater most likely has a guest password. Status needs a login.';
  assert(html.includes(expected),
    'silent reachable guest login must show the exact most-likely message');
  assert(!html.toLowerCase().includes('refused'),
    'a silent login must never be called refused');
  assert(html.includes("openMcRemoteManage('aabbccddeeff','r1','Krim')") &&
         html.includes('Open RPTR Manage'), 'RPTR Manage button must be present');
  assert(!html.includes('saved login'), 'no saved login may be claimed');
}

// ── 4. Battery % helper + clamp; clock threshold helper ─────────────────────
{
  const H = buildHarness();
  assert(H.api.batPctMv(4200) === 100, '4.20 V = 100 %');
  assert(H.api.batPctMv(3300) === 0, '3.30 V = 0 %');
  assert(H.api.batPctMv(3750) === 50, 'midpoint linear');
  assert(H.api.batPctMv(4500) === 100, 'clamped above 4.20 V');
  assert(H.api.batPctMv(3000) === 0, 'clamped below 3.30 V');
  assert(H.api.batPctV(4.20) === 100 && H.api.batPctV(3.30) === 0, 'volts helper');
  const wrong = H.api.clockHtml({ state: 'ok', clock: 1000000, delta_s: -301, wrong: true });
  assert(wrong.includes('clock wrong'), 'clock >5 min off flagged');
  const okClock = H.api.clockHtml({ state: 'ok', clock: 1000000, delta_s: 120, wrong: false });
  assert(!okClock.includes('clock wrong'), 'clock within 5 min not flagged');
}

// ── 4b. Trace there and back along the TRACE relays ─────────────────────────
{
  const direct = { adv_name: 'Krim', type: 2, out_path_len: 0, out_path: '', latitude: 46.1, longitude: 14.1 };
  const H = buildHarness({
    contacts: {
      aa: { adv_name: 'Relay One', latitude: 46.05, longitude: 14.05 },
      aabbccddeeff: direct,
    },
  });
  assert(H.api.out(direct, 'r1') === true, 'known route draws the request going out');
  assert(H.launches.length === 1 && H.launches[0].row.payload_type === 'REQ', 'outbound uses REQ');
  H.api.onReply({
    reachable: true,
    trace: { state: 'ok', relays: [{ hash: 'aa', name: 'Relay One' }], it_hears_us_snr: 8.26, we_hear_it_snr: 7.5 },
    reply: {},
  }, direct, 'r1', true);
  assert(H.launches.length === 2 && H.launches[1].row.payload_type === 'RESPONSE',
    'after a successful TRACE the answer is drawn back along its relays');
  assert(JSON.stringify(H.launches[1].points) === JSON.stringify([[46.1, 14.1], [46.05, 14.05], [46, 14]]),
    'return leg follows target -> relay -> us');
}

// ── 4c. no known route skips drawing ───────────────────────────────────────
{
  const flood = { adv_name: 'Krim', type: 2, out_path_len: -1, out_path: '', latitude: 46.1, longitude: 14.1 };
  const H = buildHarness({ contacts: { aabbccddeeff: flood } });
  assert(H.api.out(flood, 'r1') === false, 'no known route draws nothing');
  H.api.onReply({ reachable: true, trace: { state: 'skipped' }, reply: {} }, flood, 'r1', false);
  assert(H.launches.length === 0, 'trace skipped must not draw a route');
}

// ── 5. Summary helper directly ──────────────────────────────────────────────
{
  const H = buildHarness();
  const s = H.api.summary({
    trace: { state: 'ok', it_hears_us_snr: 8.26 },
    status: { bat: 3900, uptime: 3 * 86400 },
    reachable: true,
  });
  assert(s === 'Hears us at 8.3 dB · battery 3.90 V (~67 %) · up 3 d',
    'summary format must match the panel contract, got: ' + s);
}

// ── 6. doMcPing: blank guest is not stored; saved login is reused ───────────
(async () => {
  const contact = { adv_name: 'Krim', type: 2, out_path_len: 0, out_path: '', latitude: 46, longitude: 14 };
  {
    const H = buildHarness({ contacts: { aabbccddeeff: contact } });
    H.state.fetchJson = fullQ2Result();
    await H.api.doPing('aabbccddeeff', 'r1', 'Krim');
    assert(H.fetched.length === 1 && H.fetched[0].options.body === '{}',
      'no saved password -> blank guest request body (no password field)');
    assert(!Object.keys(H.storage).some(k => k.startsWith('mcRemotePassword:')),
      'blank guest login must never be stored as a saved login');
    assert(H.fetched[0].url.includes('/ping/aabbccddeeff'), 'calls /ping endpoint');
  }
  {
    const H = buildHarness({
      contacts: { aabbccddeeff: contact },
      storage: { 'mcRemotePassword:r1:aabbccddeeff': 'saved-secret' },
    });
    H.state.fetchJson = fullQ2Result({ login: { ok: true, source: 'saved', is_admin: true } });
    await H.api.doPing('aabbccddeeff', 'r1', 'Krim');
    assert(H.fetched[0].options.body.includes('saved-secret'),
      'saved RPTR Manage password must be sent for Ping');
    assert(H.storage['mcRemotePassword:r1:aabbccddeeff'] === 'saved-secret',
      'saved login unchanged');
  }
  console.log('ok: S555-Q2 Ping UI (summary, sections, no-answer lines, battery %, clock wrong, silent guest, no blank save)');
})().catch(e => {
  console.error('FAIL:', e && e.stack || e);
  process.exit(1);
});
