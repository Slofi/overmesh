// S555-R: Ping panel shows the LOGIN_OK proof and never guesses SNR/route.
//
// Runs the real app.js Ping render functions against a fake DOM:
//  - LOGIN_OK renders "Login OK — it hears us" with the login reply's RTT,
//    SNR, RSSI and route;
//  - a reachable result with no own-reply RX match shows "not captured" for
//    Reply SNR / Reply RSSI / Route back (never a guessed "direct");
//  - anonymous owner skipped on a flood route shows "skipped: needs a direct
//    route" while still showing the owner fetched via the logged-in REQ;
//  - a login clock fallback (source login) renders as a valid clock.
//
// Armed (fails on Q/Q2 UI):
//  * missing login proof line or missing login SNR/RSSI/route/RTT -> FAILS;
//  * guessed "direct" route when no RX row matched -> FAILS;
//  * dropped "skipped: needs a direct route" note -> FAILS.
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
  '_mcPingBatPctFromMv', '_mcPingBatPctFromV', '_mcPingFmtUptimeShort',
  '_mcPingFmtSnrSigned', '_mcPingFmtWait', '_mcPingWaitSuffix',
  '_mcPingTraceIsRelayed', '_mcPingTraceVia', '_mcPingTraceHopText',
  '_mcPingLoginLabel', '_mcPingStoredRelays', '_mcPingRouteBackInfo',
  '_mcPingRegionsHtml', '_mcPingClockUtc', '_mcPingClockHtml',
  '_mcPingSummaryText', '_mcPingTelemetryHtml', '_mcPingNeighboursHtml',
  '_mcPingCompanionHtml', '_mcPingStatusRowsHtml', '_mcPingRenderResult',
];
const fnSource = fnNames.map(n => extractFunction(src, n)).join('\n\n');

function buildHarness() {
  const els = {};
  const mkEl = id => ({
    id, style: {}, dataset: {}, innerHTML: '', textContent: '',
    classList: { contains: () => false, toggle: () => {} },
  });
  for (const id of ['mc-statusreq-panel', 'mc-statusreq-title', 'mc-statusreq-body']) {
    els[id] = mkEl(id);
  }
  const document = { getElementById: id => els[id] || null };
  const localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
  const state = { contacts: {}, updated: [] };
  const code = [
    'let _mcStatusReqPending = null;',
    'let _mcPingPathActive = false;',
    'let _mcRxTracesOn = true;',
    'let _mcSenseLogEntries = [];',
    'const leafletMap = {};',
    'function escHtml(s) { return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }',
    'function jsSafe(s) { return String(s == null ? "" : s); }',
    'function mcPathHopLabel(n) { return Number(n) === 0 ? "direct" : `${n} hops`; }',
    'function _mcDetailApplySize() {}',
    'function showMcHoverPath() {}',
    'function _mcStartPingTrace() {}',
    'function _mcRemotePasswordKey(pk, rid) { return `mcRemotePassword:${rid || ""}:${(pk || "").slice(0,12)}`; }',
    'function findMcContactByKeyPrefix() { return null; }',
    'function _mcSenseRadioPos() { return [46, 14]; }',
    'function decodeMcPath() { return null; }',
    'function decodeMcEventPath() { return null; }',
    'function decodeMcRelayPath() { return null; }',
    'function _mcRxLaunch() {}',
    'function _mcAddPingLogEntry() { _mcSenseLogEntries.unshift({ kind: "ping", pathResult: null }); return 0; }',
    'function _mcInlineHopPathHtml(entry, pathResult, idx, fallback) { return escHtml(fallback || "-"); }',
    'function _mcLogHopListHtml() { return ""; }',
    'function _mcUpdateContactLastSeen(rid, pk, extra) { state.updated.push({rid, pk, extra}); }',
    'function _mcTraceProbeButton() { return ""; }',
    fnSource,
    'return { render: _mcPingRenderResult };',
  ].join('\n');
  const api = new Function('document', 'localStorage', 'state', code)(
    document, localStorage, state
  );
  return { api, els };
}

// 1. LOGIN_OK proof line with reply SNR/RSSI/route/RTT.
{
  const H = buildHarness();
  H.api.render({
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff', reachable: true,
    login: {
      ok: true, source: 'guest', is_admin: false, rtt_ms: 123.4,
      reply: {
        reply_captured: true, reply_snr: 8.25, reply_rssi: -71,
        reply_path: 'bbcc', reply_path_len: 2, reply_path_hash_size: 1,
        reply_route_type: 'FLOOD',
      },
      server_timestamp: 1700000000,
    },
    reply: {
      reply_captured: true, reply_snr: 8.25, reply_rssi: -71,
      reply_path: 'bbcc', reply_path_len: 2, reply_path_hash_size: 1,
      reply_route_type: 'FLOOD',
    },
    rtt_ms: 123.4,
    anonymous: {
      state: 'skipped',
      owner: { state: 'skipped', note: 'skipped: needs a direct route' },
      clock: { state: 'ok', clock: 1700000000, delta_s: -31536000, wrong: true, source: 'login' },
      regions: { state: 'skipped', note: 'skipped: needs a direct route' },
    },
    status_state: 'ok', status: { bat: 3900, uptime: 3600 },
  }, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2 }, false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  assert(html.includes('mc-ping-login-proof'), 'login proof line must be rendered');
  assert(html.includes('Login OK — it hears us'), 'login proof must say it hears us');
  assert(html.includes('SNR 8.3 dB') && html.includes('RSSI -71 dBm'),
    'login proof must show the login reply SNR and RSSI');
  assert(html.includes('route bbcc'), 'login proof must show the reply route');
  assert(html.includes('RTT 123 ms'), 'login proof must show the reply RTT');
  assert(html.includes('skipped: needs a direct route'),
    'anonymous skipped note must be shown');
  assert(html.includes('clock wrong'), 'login clock fallback is a real clock comparison');
}

// 2. Reachable but no own-reply RX match: "not captured", never guessed "direct".
{
  const H = buildHarness();
  H.api.render({
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff', reachable: true,
    login: {
      ok: true, source: 'guest', rtt_ms: 90,
      reply: { reply_captured: false, reply_snr: null, reply_rssi: null,
               reply_path: '', reply_path_len: null },
    },
    reply: { reply_captured: false, reply_snr: null, reply_rssi: null,
             reply_path: '', reply_path_len: null },
    rtt_ms: 90,
    anonymous: {
      state: 'skipped',
      owner: { state: 'skipped', note: 'skipped: needs a direct route' },
      clock: { state: 'skipped', note: 'skipped: needs a direct route' },
      regions: { state: 'skipped', note: 'skipped: needs a direct route' },
    },
    status_state: 'ok', status: { bat: 3900 },
  }, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2 }, false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  const text = html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
  assert(text.includes('Reply SNR : not captured') || text.includes('Reply SNR not captured'),
    'unmatched Reply SNR must say not captured');
  assert(text.includes('Reply RSSI : not captured') || text.includes('Reply RSSI not captured'),
    'unmatched Reply RSSI must say not captured');
  assert(text.includes('Route back : not captured') || text.includes('route not captured'),
    'unmatched route must say not captured');
  assert(!/>direct</.test(html), 'no route may be guessed as direct without an RX match');
}

// 3. Owner fetched via logged-in REQ while anonymous owner is skipped.
{
  const H = buildHarness();
  H.api.render({
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff', reachable: true,
    login: { ok: true, source: 'saved', is_admin: true, rtt_ms: 50,
             reply: { reply_captured: true, reply_snr: 6.5, reply_rssi: -88,
                      reply_path: '', reply_path_len: 0, reply_path_hash_size: 1 } },
    owner: { name: 'Krim RPTR', owner: 'Krim team', source: 'login_req' },
    owner_source: 'login_req',
    reply: { reply_captured: true, reply_snr: 6.5, reply_rssi: -88,
             reply_path: '', reply_path_len: 0, reply_path_hash_size: 1 },
    rtt_ms: 50,
    anonymous: {
      state: 'skipped',
      owner: { state: 'skipped', note: 'skipped: needs a direct route' },
      clock: { state: 'ok', clock: 1700000000, delta_s: 0, wrong: false, source: 'login' },
      regions: { state: 'skipped', note: 'skipped: needs a direct route' },
    },
    status_state: 'ok', status: { bat: 4000 },
  }, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2 }, false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  assert(html.includes('Krim RPTR') && html.includes('Krim team'),
    'logged-in owner info must be shown next to the skipped anonymous note');
  assert(html.includes('skipped: needs a direct route'),
    'the anonymous skip reason must remain visible');
}

console.log('ok: S555-R Ping UI (login proof, not captured, skipped anonymous, logged-in owner)');
