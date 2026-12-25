// S555-R2: the three silent-login wordings in the Ping panel, summary and
// OM Lite one-liner.
//
// Runs the real app.js Ping render/summary functions against a fake DOM and
// the real lite.js _mcLitePingLine():
//  - login_no_answer_reachable -> "No answer to the guest login: this repeater
//    most likely has a guest password. Status needs a login." + RPTR Manage;
//  - login_no_answer_unreachable -> "No answer: the repeater did not hear us,
//    or it has a guest password." + RPTR Manage;
//  - saved_login_no_answer -> "No answer to the saved login (wrong password,
//    or not heard).";
//  - the summary helper and OM Lite one-liner return the same wording;
//  - a silent login never renders or says "refused".
//
// Armed: on R wording (needs_login + "this repeater has a guest password:
// status needs a login" / "saved login was refused: ...") every check FAILS.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const liteSrc = fs.readFileSync(path.join(REPO, 'static/js/lite.js'), 'utf8');

const REACHABLE = 'No answer to the guest login: this repeater most likely has a guest password. Status needs a login.';
const UNREACHABLE = 'No answer: the repeater did not hear us, or it has a guest password.';
const SAVED = 'No answer to the saved login (wrong password, or not heard).';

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
    'return { render: _mcPingRenderResult, summary: _mcPingSummaryText };',
  ].join('\n');
  const api = new Function('document', 'localStorage', code)(document, localStorage);
  return { api, els };
}

function makeResult(over) {
  return Object.assign({
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff',
    reachable: true, rate_limited: false,
    login: { ok: false, source: 'guest' },
    status_state: 'login_no_answer_reachable',
    telemetry_state: 'needs_login', telemetry: null,
    neighbours_state: 'needs_login', neighbours: null,
    anonymous: {
      state: 'ok', rate_limited: false,
      owner: { state: 'ok', name: 'Krim RPTR', owner: 'Krim team', clock: 1700000000 },
      clock: { state: 'ok', clock: 1700000000, delta_s: 0, wrong: false },
      regions: { state: 'ok', names: ['si'] },
    },
    trace: { state: 'skipped', sent: false, reason: 'no known route, trace skipped' },
  }, over);
}

const cases = [
  {
    state: 'login_no_answer_reachable', text: REACHABLE, reachable: true,
    login: { ok: false, source: 'guest' }, manage: true,
  },
  {
    state: 'login_no_answer_unreachable', text: UNREACHABLE, reachable: false,
    login: { ok: false, source: 'guest' }, manage: true,
  },
  {
    state: 'saved_login_no_answer', text: SAVED, reachable: false,
    login: { ok: false, source: 'saved' }, manage: false,
  },
];

for (const c of cases) {
  const H = buildHarness();
  const d = makeResult({
    reachable: c.reachable, status_state: c.state, login: c.login,
  });
  H.api.render(d, 'aabbccddeeff', 'r1', 'Krim', { adv_name: 'Krim', type: 2 }, false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  assert(html.includes(c.text),
    `${c.state} must render the exact wording, got: ${html.slice(0, 400)}`);
  assert(html.includes('mc-ping-summary') && html.includes(c.text),
    `${c.state} summary must carry the wording`);
  assert(!html.toLowerCase().includes('refused'),
    `${c.state} must never say refused`);
  assert(!html.includes('this repeater has a guest password: status needs a login'),
    `${c.state} must not use the old guest-password claim`);
  const hasManage = html.includes("openMcRemoteManage('aabbccddeeff','r1','Krim')")
    && html.includes('Open RPTR Manage');
  assert(hasManage === c.manage,
    `${c.state} RPTR Manage button presence must be ${c.manage}`);
  assert(H.api.summary({ status_state: c.state }) === c.text,
    `${c.state} summary helper fallback must equal the exact wording`);
}

// OM Lite one-liner: the same three wordings, never "refused".
const lm = liteSrc.match(/function _mcLitePingLine\(d\) \{[\s\S]*?\n\}/);
assert(lm, '_mcLitePingLine() not found in lite.js');
assert(!lm[0].toLowerCase().includes('refused'),
  '_mcLitePingLine must not mention refused');
const liteLine = new Function(`${lm[0]}; return _mcLitePingLine;`)();
for (const c of cases) {
  const got = liteLine({
    reachable: c.reachable, status_state: c.state,
    login: c.login, status_message: c.text,
  });
  assert(got === c.text,
    `OM Lite ${c.state} one-liner must be the exact wording, got: ${got}`);
  assert(!got.toLowerCase().includes('refused'),
    `OM Lite ${c.state} must never say refused`);
}

// Help text describes the three honest cases and drops the old claim.
assert(src.includes(REACHABLE) && src.includes(UNREACHABLE) && src.includes(SAVED),
  'Ping help text must include the three honest wordings');
assert(!src.includes('If the login is refused'), 'old help wording must be gone');
assert(!src.includes('this repeater has a guest password: status needs a login'),
  'old guest-password claim must be gone from app.js');
assert(!src.includes('saved login was refused'),
  'old saved-login refusal wording must be gone from app.js');

console.log('ok: S555-R2 Ping UI (three silent-login wordings in panel, summary and OM Lite; no refused claim)');
