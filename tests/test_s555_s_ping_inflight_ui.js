// S555-S: UI half of the one-Ping-per-node guard.
//
// Runs the real app.js doMcPing()/helpers and the real lite.js nodeAction() +
// _mcLitePingLine() against a fake DOM/fetch:
//  - full OM: while a Ping request for a node is open, every Ping button for
//    that (radio, node) shows "Pinging…" and is disabled; other nodes/radios
//    stay enabled; buttons return to "Ping" when the request ends;
//  - full OM: a 409 renders "A Ping to this node is already running." in the
//    panel as a muted one-liner, not a red error alert;
//  - OM Lite: a 409 shows the same one-liner in ns-result and logs no activity;
//  - all full-OM Ping button templates carry data-mc-ping-key.
//
// Armed:
//  * removing the UI in-flight state/button sync -> the Pinging…/disabled
//    assertions FAIL;
//  * rendering 409 through the generic red error branch -> the "not an error
//    alert" assertion FAILS;
//  * removing OM Lite's 409 handling -> the Lite one-liner assertion FAILS.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const liteSrc = fs.readFileSync(path.join(REPO, 'static/js/lite.js'), 'utf8');

const INFLIGHT = 'A Ping to this node is already running.';
const PINGING = 'Pinging…';

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}

function extractFunction(text, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(text);
  assert(m, `${name}() not found`);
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

// ── 1. Every full-OM Ping button template carries the node state key ────────
const keyedButtons = src.match(/data-mc-ping-key="\$\{/g) || [];
assert(keyedButtons.length >= 6,
  `all full-OM Ping buttons must carry data-mc-ping-key (found ${keyedButtons.length}, want >= 6)`);

// ── 2. Full OM harness around the real doMcPing + Ping render helpers ───────
const fnNames = [
  '_mcPingNodeKey', '_mcPingBtnDisabled', '_mcPingBtnLabel', '_mcSyncPingButtons',
  '_mcPingTargetType', '_mcPingResponderTarget', '_mcPingFmtRtt',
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

function makeButton(key, id) {
  return {
    id,
    disabled: false,
    textContent: 'Ping',
    getAttribute(name) { return name === 'data-mc-ping-key' ? key : null; },
  };
}

function buildHarness() {
  const els = {};
  const mkEl = id => ({
    id, style: {}, dataset: {}, innerHTML: '', textContent: '',
    classList: { contains: () => false, toggle: () => {} },
  });
  for (const id of ['mc-statusreq-panel', 'mc-statusreq-title', 'mc-statusreq-body']) {
    els[id] = mkEl(id);
  }
  const buttons = [
    makeButton('r1:aabbccddeeff', 'nodes-row'),
    makeButton('r1:aabbccddeeff', 'map-popup'),
    makeButton('r1:ffffffffffff', 'other-node'),
    makeButton('r2:aabbccddeeff', 'other-radio'),
  ];
  const document = {
    getElementById: id => (id === 'mc-ping-trace-block' ? null : (els[id] || null)),
    querySelectorAll: sel => (sel === '[data-mc-ping-key]' ? buttons : []),
  };
  const localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
  const state = {
    contacts: {},
    fetched: [],
    deferred: [],
    timers: [],
  };
  const code = [
    'let _mcStatusReqPending = null;',
    'let _mcPingPathActive = false;',
    'let _mcRxTracesOn = true;',
    'let _mcPingInFlight = new Set();',
    'let _mcSenseLogEntries = [];',
    'const leafletMap = {};',
    'const BASE_PATH = "";',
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
    'function _mcPingTraceOut() { return false; }',
    'function _mcPingTraceOnReply() {}',
    'function _mcAddPingLogEntry() { _mcSenseLogEntries.unshift({ kind: "ping", pathResult: null }); return 0; }',
    'function _mcInlineHopPathHtml(entry, pathResult, idx, fallback) { return escHtml(fallback || "-"); }',
    'function _mcLogHopListHtml() { return ""; }',
    'function _mcUpdateContactLastSeen() {}',
    'function _mcTraceProbeButton() { return ""; }',
    'function setTimeout(fn, ms) { state.timers.push({ fn, ms }); return state.timers.length; }',
    'function clearTimeout() {}',
    'async function fetch(url, options) {',
    '  state.fetched.push({ url, options });',
    '  return await new Promise(resolve => state.deferred.push(resolve));',
    '}',
    fnSource,
    'return { state, doPing: doMcPing, btnDisabled: _mcPingBtnDisabled, btnLabel: _mcPingBtnLabel };',
  ].join('\n');
  const api = new Function('document', 'localStorage', 'state', code)(
    document, localStorage, state
  );
  return { api, els, buttons, state };
}

function resolveNext(H, status, body) {
  const resolve = H.state.deferred.shift();
  assert(resolve, 'no pending fetch to resolve');
  resolve({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  });
}

function pingResult(over = {}) {
  return Object.assign({
    ok: true, radio_id: 'r1', pubkey_pre: 'aabbccddeeff',
    reachable: false, rate_limited: false,
    login: { ok: false, source: 'guest' },
    status_state: 'login_no_answer_unreachable',
    telemetry_state: 'needs_login', neighbours_state: 'needs_login',
    anonymous: {
      state: 'no_answer', rate_limited: false,
      owner: { state: 'no_answer' }, clock: { state: 'no_answer' },
      regions: { state: 'no_answer', names: [] },
    },
    trace: { state: 'skipped', sent: false, reason: 'no known route, trace skipped' },
    request: { out_path: '', out_path_len: -1, direct: false, flood: true },
  }, over);
}

(async () => {
  // 2a. While the request is open: this node's buttons show Pinging… and are
  // disabled; other nodes/radios stay Ping/enabled. After the reply they reset.
  {
    const H = buildHarness();
    const p = H.api.doPing('aabbccddeeff', 'r1', 'Krim');
    assert(H.state.fetched.length === 1, 'Ping must call /ping once');
    const [b1, b2, otherNode, otherRadio] = H.buttons;
    assert(b1.disabled === true && b1.textContent === PINGING,
      'Nodes Ping button must be disabled and say Pinging… while open');
    assert(b2.disabled === true && b2.textContent === PINGING,
      'every Ping button for the same node must mirror the open request');
    assert(otherNode.disabled === false && otherNode.textContent === 'Ping',
      'another node must keep its Ping button enabled');
    assert(otherRadio.disabled === false && otherRadio.textContent === 'Ping',
      'the same node on another radio must stay enabled');
    assert(H.api.btnDisabled('aabbccddeeff', 'r1') === true,
      'render-time helper must see the node as busy');
    assert(H.api.btnLabel('aabbccddeeff', 'r1') === PINGING,
      'render-time label must be Pinging…');
    assert(H.api.btnDisabled('ffffffffffff', 'r1') === false,
      'render-time helper must not mark another node busy');

    // A second local click while open must not send another /ping request.
    const p2 = H.api.doPing('aabbccddeeff', 'r1', 'Krim');
    await p2;
    assert(H.state.fetched.length === 1,
      'a second local Ping while one is open must send no second request');
    assert(H.els['mc-statusreq-body'].innerHTML.includes(INFLIGHT),
      'local duplicate must show the in-flight one-liner');
    assert(b1.disabled === true && b1.textContent === PINGING,
      'first request still open keeps the buttons disabled');

    resolveNext(H, 200, pingResult());
    await p;
    assert(b1.disabled === false && b1.textContent === 'Ping',
      'buttons must return to Ping after the request ends');
    assert(b2.disabled === false && b2.textContent === 'Ping',
      'every button for the node must re-enable after the request ends');
  }

  // 2b. Server 409 in full OM: muted one-liner in the panel, not a red alert.
  {
    const H = buildHarness();
    const p = H.api.doPing('aabbccddeeff', 'r1', 'Krim');
    resolveNext(H, 409, { error: INFLIGHT, in_flight: true });
    await p;
    const html = H.els['mc-statusreq-body'].innerHTML;
    assert(html.includes(INFLIGHT),
      `full OM 409 panel must show "${INFLIGHT}", got: ${html}`);
    assert(!html.includes('var(--red)'),
      'full OM 409 must not be rendered as a red error alert');
    assert(html.includes('var(--muted)'),
      'full OM 409 one-liner uses the muted, non-error style');
    assert(H.buttons[0].disabled === false && H.buttons[0].textContent === 'Ping',
      'buttons restore once the 409 response closes the request');
  }

  // ── 3. OM Lite: 409 one-liner through the real nodeAction() ───────────────
  const liteLineSrc = extractFunction(liteSrc, '_mcLitePingLine');
  const liteNodeActionSrc = extractFunction(liteSrc, 'nodeAction');
  const liteLine = new Function(`${liteLineSrc}; return _mcLitePingLine;`)();
  assert(liteLine({ error: INFLIGHT, in_flight: true }) === INFLIGHT,
    'OM Lite _mcLitePingLine must map in_flight to the one-liner');
  assert(liteLine({ error: 'boom' }) === 'No reply',
    'OM Lite generic error must still be No reply');

  {
    const calls = [];
    const fetchState = { urls: [] };
    const code = [
      'const S = { selectedNode: { id: "aabbccddeeff", type: "mc", radioId: "r1" }, favNodes: new Set() };',
      'const localStorage = { getItem: () => null, setItem() {}, removeItem() {} };',
      'function addActivity(...args) { calls.push(args); }',
      'function renderNodes() {}',
      'function closeAllSheets() {}',
      'function switchTab() {}',
      'function renderChatSidebar() {}',
      'function renderMessages() {}',
      'function renderActiveDms() {}',
      'function openSheet() {}',
      'function toast() {}',
      'const map = {};',
      'const els = { "ns-result": { textContent: "" } };',
      'const document = { getElementById: id => els[id] || null };',
      'function fetch(url, options) {',
      '  fetchState.urls.push(url);',
      '  return Promise.resolve({ ok: false, status: 409, json: async () => ({ error: "Conflict" }) });',
      '}',
      liteLineSrc,
      liteNodeActionSrc,
      'return { nodeAction, els };',
    ].join('\n');
    const liteApi = new Function('calls', 'fetchState', code)(calls, fetchState);
    liteApi.nodeAction('ping');
    await new Promise(resolve => setTimeout(resolve, 0));
    assert(fetchState.urls.length === 1 && fetchState.urls[0].includes('/ping/aabbccddeeff'),
      'OM Lite Ping must call /api/mc/<radio>/ping/<node>');
    assert(liteApi.els['ns-result'].textContent === INFLIGHT,
      `OM Lite 409 must show "${INFLIGHT}", got: ${liteApi.els['ns-result'].textContent}`);
    assert(calls.length === 0,
      'OM Lite 409 one-liner must not add an activity entry');
  }

  console.log('ok: S555-S Ping in-flight UI (Pinging…/disabled buttons, full OM 409 muted one-liner, OM Lite 409 one-liner)');
})().catch(e => {
  console.error('FAIL:', e && e.stack || e);
  process.exit(1);
});
