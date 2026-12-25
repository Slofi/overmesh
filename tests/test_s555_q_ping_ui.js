// S555-Q: Ping panel UI + out/back traces + honest status states.
//
// Runs the REAL app.js functions against fake DOM/Leaflet/fetch:
//  - a repeater Ping renders Reachable + repeater name/owner + RTT + reply
//    SNR/RSSI + route back; the status table shows after a login;
//  - a silent login / missing status renders the honest wording with a
//    button opening RPTR Manage, never a success claim or a refusal claim;
//  - a companion Ping says plainly that companions do not answer and does not
//    fetch/transmit;
//  - with Traces ON, a direct Ping draws the request OUT along out_path and the
//    reply BACK along the reply packet's RX-log path (reversed), using the
//    existing _mcRxLaunch falling-star renderer; flood outbound waits for the
//    reply proof; Traces OFF launches nothing.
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
    '  setTraces,',
    '  render: _mcPingRenderResult, out: _mcPingTraceOut, onReply: _mcPingTraceOnReply,',
    '  isResponder: _mcPingResponderTarget, fmtRtt: _mcPingFmtRtt, doPing: doMcPing };',
  ].join('\n');
  const api = new Function('document', 'localStorage', 'state', 'launches', 'timers', 'fetched', code)(
    document, localStorage, state, launches, timers, fetched
  );
  return { api, state, launches, timers, fetched, els, storage: storageData };
}

// ── 1. Render a Reachable responder Ping result ─────────────────────────────
{
  const H = buildHarness();
  const d = {
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff',
    reachable: true, rate_limited: false,
    owner: { name: 'Krim RPTR', owner: 'Krim team' },
    rtt_ms: 123.4,
    reply: {
      reply_path: 'aabb', reply_path_len: 2, reply_path_hash_size: 1,
      reply_rssi: -71, reply_snr: 8.25, reply_route_type: 'DIRECT',
    },
    request: { out_path: 'aa', out_path_len: 1, direct: true, flood: false },
    status_state: 'ok',
    status: { bat: 4100, uptime: 3660, noise_floor: -83, last_rssi: -51, last_snr: 13.5, nb_recv: 10, nb_sent: 9 },
    login: { ok: true, source: 'saved', is_admin: true },
  };
  H.api.render(d, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2, latitude: 46.1, longitude: 14.1 }, false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  assert(html.includes('Reachable'), 'reachable reply must show Reachable');
  assert(html.includes('Krim RPTR'), 'repeater own name must be shown');
  assert(html.includes('Krim team'), 'repeater owner text must be shown');
  assert(html.includes('123 ms'), 'round-trip time must be shown');
  assert(html.includes('8.3 dB'), 'reply SNR must be shown');
  assert(html.includes('-71 dBm'), 'reply RSSI must be shown');
  assert(html.includes('stored route (hops not visible in a direct reply)'),
    'a DIRECT reply path must render as a stored route, never as zero hops');
  assert(html.includes('saved login'), 'status table must say which login was used');
  assert(html.includes('4.10 V'), 'full status must be rendered after login');
  assert(!html.includes('Status needs a login'), 'a successful status must not ask for a login');
}

// ── 2. Status needs a login + RPTR Manage button ────────────────────────────
{
  const H = buildHarness();
  const d = {
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff',
    reachable: true, rtt_ms: 80,
    owner: { name: 'Krim RPTR', owner: '' },
    reply: { reply_path: '', reply_path_len: 0, reply_rssi: -60, reply_snr: 5 },
    status_state: 'login_no_answer_reachable',
    login: { ok: false, source: 'guest' },
  };
  H.api.render(d, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2 }, false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  assert(html.includes('Reachable'), 'reachability is still shown when status needs a login');
  assert(html.includes('No answer to the guest login: this repeater most likely has a guest password. Status needs a login.'),
    'silent reachable login must show the exact guest-login wording');
  assert(!html.toLowerCase().includes('refused'), 'a silent login is never called refused');
  assert(html.includes("openMcRemoteManage('aabbccddeeff','r1','Krim')"),
    'the silent-login state must open RPTR Manage for this repeater');
  assert(!html.includes('saved login'), 'no status table may be invented');
}

// ── 3. No reply is honest, never "Reachable" ────────────────────────────────
{
  const H = buildHarness();
  const d = {
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff',
    reachable: false, rate_limited: false,
    note: 'No reply to the anonymous owner request.',
    status_state: 'not_attempted', status: null, login: null,
  };
  H.api.render(d, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2 }, false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  assert(html.includes('No reply'), 'a missing owner reply must say No reply');
  assert(!html.includes('Reachable'), 'a missing reply must never say Reachable');
  assert(html.includes('Trace Probe'), 'a failed ping may offer Trace Probe');
}

// ── 4. Traces ON: request OUT, reply BACK; Flood waits; OFF draws nothing ───
{
  const H = buildHarness();
  const direct = { adv_name: 'Krim', type: 2, out_path_len: 1, out_path: 'aa', latitude: 46.1, longitude: 14.1 };
  assert(H.api.out(direct, 'r1') === true, 'direct out_path must draw the request going out');
  assert(H.launches.length === 1 && H.launches[0].row.payload_type === 'REQ',
    'outbound leg must use the existing trace renderer with the REQ packet colour');
  assert(JSON.stringify(H.launches[0].points) === JSON.stringify([[46, 14], [46.05, 14.05], [46.1, 14.1]]),
    'outbound route must follow the known direct out_path');
  const replyData = {
    reachable: true,
    reply: { reply_path: 'bb', reply_path_len: 1, reply_path_hash_size: 1, reply_rssi: -71, reply_snr: 8.25, reply_route_type: 'DIRECT' },
    request: { out_path: 'aa', out_path_len: 1, direct: true, flood: false },
  };
  H.api.onReply(replyData, direct, 'r1', true);
  assert(H.launches.length === 2 && H.launches[1].row.payload_type === 'RESPONSE',
    'reply must be drawn BACK with the RESPONSE packet colour');
  assert(JSON.stringify(H.launches[1].points) === JSON.stringify([[46.1, 14.1], [46.05, 14.05], [46, 14]]),
    'return route must be the reply RX-log path reversed (repeater -> us)');

  // Flood/unknown outbound: nothing until the reply proves the route.
  const H2 = buildHarness();
  const flood = { adv_name: 'Krim', type: 2, out_path_len: -1, out_path: '', latitude: 46.1, longitude: 14.1 };
  assert(H2.api.out(flood, 'r1') === false, 'flood outbound must not be drawn before a reply');
  assert(H2.launches.length === 0, 'no draw before the reply proves the route');
  H2.api.onReply(replyData, flood, 'r1', false);
  assert(H2.launches.length === 1 && H2.launches[0].row.payload_type === 'REQ',
    'after the reply, the flood request is drawn out-to-target');
  assert(H2.timers.length >= 1, 'the return leg waits for the outbound star to leave');
  H2.api.runTimers();
  assert(H2.launches.length === 2 && H2.launches[1].row.payload_type === 'RESPONSE',
    'then the answer comes back');

  // Unreachable: no return leg, and flood stays undrawn.
  const H3 = buildHarness();
  H3.api.onReply({ reachable: false, reply: {} }, flood, 'r1', false);
  assert(H3.launches.length === 0, 'an unreachable ping must not draw a trace');

  // Traces OFF: drawing disabled entirely.
  const H4 = buildHarness({ tracesOn: false });
  H4.api.setTraces(false);
  H4.api.out(direct, 'r1');
  H4.api.onReply(replyData, direct, 'r1', false);
  H4.api.runTimers();
  assert(H4.launches.length === 0, 'Traces OFF must draw nothing');
}

// ── 6. doMcPing end-to-end: no saved password sends none; saved password sent
(async () => {
  const contact = { adv_name: 'Krim', type: 2, out_path_len: 1, out_path: 'aa', latitude: 46.1, longitude: 14.1 };
  const pingResponse = {
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff',
    target_type: 2, reachable: true, rate_limited: false,
    owner: { name: 'Krim RPTR', owner: 'Krim team' }, rtt_ms: 100,
    reply: { reply_path: 'bb', reply_path_len: 1, reply_path_hash_size: 1, reply_rssi: -70, reply_snr: 7, reply_route_type: 'DIRECT' },
    request: { out_path: 'aa', out_path_len: 1, direct: true, flood: false },
    status_state: 'login_no_answer_reachable',
    login: { ok: false, source: 'guest' },
  };
  {
    const H = buildHarness({ contacts: { aabbccddeeff: contact } });
    H.state.fetchJson = pingResponse;
    await H.api.doPing('aabbccddeeff', 'r1', 'Krim');
    assert(H.fetched.length === 1 && /\/api\/mc\/r1\/ping\/aabbccddeeff$/.test(H.fetched[0].url),
      'repeater Ping must call the new /ping endpoint');
    assert(H.fetched[0].options.body === '{}',
      'no saved password -> send no password (backend tries blank guest login)');
    assert(H.els['mc-statusreq-body'].innerHTML.includes('No answer to the guest login: this repeater most likely has a guest password. Status needs a login.'),
      'panel must show the honest wording when the guest login gets no answer');
    assert(H.launches.length === 2 && H.launches[0].row.payload_type === 'REQ' && H.launches[1].row.payload_type === 'RESPONSE',
      'doMcPing with Traces ON draws request OUT and reply BACK');
  }
  {
    const H = buildHarness({
      contacts: { aabbccddeeff: contact },
      storage: { 'mcRemotePassword:r1:aabbccddeeff': 'saved-secret' },
    });
    H.state.fetchJson = Object.assign({}, pingResponse, { status_state: 'ok', status: { bat: 4000 }, login: { ok: true, source: 'saved' } });
    await H.api.doPing('aabbccddeeff', 'r1', 'Krim');
    assert(H.fetched[0].options.body.includes('saved-secret'),
      'a password saved by RPTR Manage Remember is reused for Ping');
  }
  {
    const companion = { adv_name: 'Chatty', type: 1 };
    const H = buildHarness({ contacts: { aabbccddeeff: companion } });
    await H.api.doPing('aabbccddeeff', 'r1', 'Chatty');
    assert(H.fetched.length === 0, 'companion Ping must not send any request');
    assert(H.launches.length === 0, 'companion Ping must draw nothing');
    const html = H.els['mc-statusreq-body'].innerHTML;
    assert(html.includes('do not answer'), 'companion panel must explain what cannot be tested');
    assert(!html.includes('Reachable'), 'companion panel must not claim reachability');
  }
  console.log('ok: S555-Q Ping UI (panel, honest states, out/back traces, saved login, companion)');
})().catch(e => {
  console.error('FAIL:', e && e.stack || e);
  process.exit(1);
});
