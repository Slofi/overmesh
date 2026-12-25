// S555-T4 (Filip): a target not on the radio's contact list -> clear notice,
// zero sends, and the existing "Add to radio" action offered next to it.
//
// Runs the real app.js Ping render/summary/section functions and the real
// lite.js one-liner against a not_sent/not_on_radio result and asserts every
// surface carries the exact notice. Also keeps the tx_packets == 0 wording
// rule: never "no answer" / "did not hear us" when nothing was transmitted.
//
// Armed: on the round-T wording ("could not be added" / table full) or on the
// pre-round-T "did not hear us" wording every check FAILS.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const liteSrc = fs.readFileSync(path.join(REPO, 'static/js/lite.js'), 'utf8');

const MSG = "Not sent: this repeater is not on the radio's contact list. "
  + "Add it to the radio first, then Ping.";
const TX0_MSG = "Not sent: Device rejected remote login: "
  + "ERR_CODE_ILLEGAL_ARG (error_code 6)";

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}

function extractFunction(text, name) {
  const re = new RegExp(String.raw`(?:async\s+)?function\s+${name}\s*\(`);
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
    'function _mcUpdateContactLastSeen() {}',
    'function _mcTraceProbeButton() { return ""; }',
    fnSource,
    'return { render: _mcPingRenderResult, summary: _mcPingSummaryText, telemetry: _mcPingTelemetryHtml, neighbours: _mcPingNeighboursHtml, regions: _mcPingRegionsHtml, clock: _mcPingClockHtml };',
  ].join('\n');
  const api = new Function('document', 'localStorage', code)(document, localStorage);
  return { api, els };
}

function makeNotSentResult(over) {
  return Object.assign({
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff',
    reachable: false, air_packets: 0, rate_limited: false, not_on_radio: true,
    tx_breakdown: { trace: 0, anon_owner: 0, anon_clock: 0, anon_regions: 0,
      login: 0, status: 0, telemetry: 0, neighbours: 0, owner_info: 0 },
    login: { ok: false, source: 'guest', error: MSG, not_sent: true,
      reason: MSG, not_on_radio: true, packets_sent: 0 },
    status_state: 'not_sent', status_message: MSG, status_error: MSG, note: MSG,
    status: null,
    telemetry_state: 'not_sent', telemetry: null, telemetry_error: MSG,
    neighbours_state: 'not_sent', neighbours: null, neighbours_error: MSG,
    trace: { state: 'not_sent', sent: false, error: MSG, note: MSG, path: [], relays: [] },
    anonymous: {
      state: 'not_sent', rate_limited: false,
      owner: { state: 'not_sent', note: MSG, error: MSG },
      clock: { state: 'not_sent', note: MSG, error: MSG, clock: null },
      regions: { state: 'not_sent', names: [], note: MSG, error: MSG },
    },
    summary: MSG,
  }, over);
}

const H = buildHarness();
const d = makeNotSentResult();
H.api.render(d, 'aabbccddeeff', 'r1', 'SI-LJ-Trnovo II', { adv_name: 'SI-LJ-Trnovo II', type: 2 }, false);
const html = H.els['mc-statusreq-body'].innerHTML;
assert(html.includes('class="mc-ping-summary"') && html.includes(MSG),
  'the panel summary line must carry the exact Not sent notice');
assert(html.includes('mc-ping-not-on-radio') && html.includes(MSG),
  'the Ping panel must show the full not-on-radio notice block');
assert(html.includes('data-mc-add-to-radio="1"')
  && html.includes("storeMcContact('aabbccddeeff','r1')")
  && html.includes('>Add to radio</button>'),
  'the existing Add to radio action must be offered as a button beside the notice');
assert(html.includes('Not sent'), 'the status label must say Not sent');
assert(!html.toLowerCase().includes('no answer'),
  'tx_packets == 0 must not render "no answer" anywhere in the panel: ' + html);
assert(!html.toLowerCase().includes('did not hear us'),
  'tx_packets == 0 must not render "did not hear us"');
assert(!html.includes('No reply'),
  'tx_packets == 0 must not render the No reply status label');
assert(!html.includes('could not be added'),
  'the round-T auto-add wording must be gone');
assert(!html.includes('Open RPTR Manage'),
  'a Not sent result must not invite a login retry while nothing was sent');

// A genuine tx_packets == 0 result with another reason still uses "Not sent:".
const d2 = makeNotSentResult({
  not_on_radio: false,
  login: { ok: false, source: 'guest', error: TX0_MSG, not_sent: true,
    reason: TX0_MSG, packets_sent: 0 },
  status_message: TX0_MSG, status_error: TX0_MSG, note: TX0_MSG, summary: TX0_MSG,
  trace: { state: 'not_sent', sent: false, error: TX0_MSG, note: TX0_MSG, path: [], relays: [] },
  anonymous: {
    state: 'not_sent', rate_limited: false,
    owner: { state: 'not_sent', note: TX0_MSG, error: TX0_MSG },
    clock: { state: 'not_sent', note: TX0_MSG, error: TX0_MSG, clock: null },
    regions: { state: 'not_sent', names: [], note: TX0_MSG, error: TX0_MSG },
  },
});
H.api.render(d2, 'aabbccddeeff', 'r1', 'SI-LJ-Trnovo II', { adv_name: 'SI-LJ-Trnovo II', type: 2 }, false);
const html2 = H.els['mc-statusreq-body'].innerHTML;
assert(html2.includes(TX0_MSG), 'tx 0 panel must carry the Not sent real device reason');
assert(!html2.includes('mc-ping-not-on-radio'),
  'a device error that is NOT the missing-contact case must not show the not-on-radio notice');
assert(!html2.toLowerCase().includes('no answer')
  && !html2.toLowerCase().includes('did not hear us'),
  'tx 0 with a device error must still never say no answer / did not hear us');

// Summary fallback for the new state, plus tx==0 fallback without the state.
assert(H.api.summary({ status_state: 'not_sent', status_message: MSG }) === MSG,
  'summary helper must return status_message for not_sent');
assert(H.api.summary({ reachable: false, air_packets: 0, note: TX0_MSG }) === TX0_MSG,
  'summary helper must never fall back to No reply when tx_packets == 0');
assert(H.api.summary({ reachable: false, air_packets: 0 }) === 'Not sent: nothing was transmitted',
  'tx 0 without text must still say Not sent, never No answer/No reply');

// Section helpers follow the same wording.
for (const [name, out] of [
  ['telemetry', H.api.telemetry(null, 'not_sent', MSG)],
  ['neighbours', H.api.neighbours(null, 'not_sent', MSG)],
  ['regions', H.api.regions({ state: 'not_sent', note: MSG, error: MSG })],
  ['clock', H.api.clock({ state: 'not_sent', note: MSG, error: MSG })],
]) {
  assert(out.includes(MSG), `${name} section must carry the Not sent reason`);
  assert(!out.toLowerCase().includes('no answer'), `${name} section must not say no answer`);
}

// RPTR Manage (real app.js mcRemoteRead) shows the notice and offers the
// existing Add to radio action instead of a plain "Error:" string.
const mraStart = src.indexOf('async function mcRemoteRead(');
const mraEnd = src.indexOf('\n  async function mcRemoteCommand(', mraStart);
assert(mraStart >= 0 && mraEnd > mraStart, 'mcRemoteRead() not found in app.js');
const mra = src.slice(mraStart, mraEnd);
assert(mra.includes('not_on_radio'), 'RPTR Manage must read the not_on_radio flag');
assert(mra.includes('mc-not-on-radio'), 'RPTR Manage must render the notice block');
assert(mra.includes("storeMcContact('${jsSafe(pk)}','${jsSafe(rid)}')"),
  'RPTR Manage must offer the existing Add to radio button beside the notice');

// OM Lite one-liner follows too, both for a result and for the 503 error body.
const lm = liteSrc.match(/function _mcLitePingLine\(d\) \{[\s\S]*?\n\}/);
assert(lm, '_mcLitePingLine() not found in lite.js');
const liteLine = new Function(`${lm[0]}; return _mcLitePingLine;`)();
assert(liteLine(d) === MSG, 'OM Lite must show the exact notice for a not_on_radio result');
assert(liteLine({ not_on_radio: true }) === MSG,
  'OM Lite must show the notice even when only the flag is present');
assert(liteLine({ error: MSG }) === MSG,
  'OM Lite must show the Not sent 503 error text, not No reply');
assert(liteLine(d2) === TX0_MSG,
  'OM Lite must use the tx_packets == 0 Not sent reason');
for (const got of [liteLine(d), liteLine({ error: MSG }), liteLine(d2)]) {
  assert(!got.toLowerCase().includes('no answer'), 'OM Lite must not say no answer at tx 0');
  assert(!got.toLowerCase().includes('did not hear us'), 'OM Lite must not say did not hear us at tx 0');
}
assert(liteLine({ reachable: false }) === 'No reply',
  'a genuine non-tx-0 legacy reply shape keeps its old fallback');

console.log('ok: S555-T4 not-on-radio notice + Add to radio button + tx_packets == 0 wording'); 
