// S556-U (Filip): enter a repeater password in the Ping panel.
//
// Runs the REAL app.js Ping render/doMcPing helpers against a fake DOM/fetch:
//  - the Password… control is PROMINENT (with the plain line "This repeater
//    may have a guest password. Enter it to read battery and status.") in all
//    three no-answer states: login_no_answer_reachable,
//    login_no_answer_unreachable, saved_login_no_answer;
//  - otherwise it is a small collapsible "Password…" link;
//  - a typed password goes only in the POST body, never in the URL or render;
//  - it is saved under RPTR Manage's exact localStorage key ONLY after
//    LOGIN_OK (guest or admin) and only when Remember allows;
//  - a typed password that got no answer is NOT saved and the panel says
//    "Not saved: no answer to this password.";
//  - an empty entry clears the saved password and pings the blank guest;
//  - the result line names the role and password mode (typed/saved/blank),
//    never the password;
//  - RPTR Manage's Read status wording no longer claims it works without a
//    login/password.
//
// Armed: on pre-S556-U app.js the no-answer control, save-only-after-OK,
// empty-clear and typed/saved/blank result-label checks all FAIL.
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
  '_mcPingCompanionHtml', '_mcPingStatusRowsHtml',
  '_mcPingPasswordControlHtml', '_mcPingRenderResult',
  'doMcPing', 'doMcPingWithPassword',
];
const fnSource = fnNames.map(n => extractFunction(src, n)).join('\n\n');

const KEY = 'aabbccddeeff';
const RADIO = 'r1';
const PASSWORD_KEY = 'mcRemotePassword:r1:aabbccddeeff';
const SECRET = 'S3cret-Guest-Pass!';
const PROMINENT_LINE = 'This repeater may have a guest password. Enter it to read battery and status.';

function pingResult(over = {}) {
  return Object.assign({
    ok: true, radio_id: RADIO, pubkey_pre: KEY, reachable: true, rate_limited: false,
    login: { ok: true, source: 'typed', password_source: 'typed', is_admin: false, acl_permissions: 0 },
    status_state: 'ok',
    status: { bat: 3900, uptime: 3600 },
    telemetry_state: 'ok', telemetry: { state: 'ok', battery_v: 3.9, mcu_temp_c: 22.5 },
    neighbours_state: 'ok', neighbours: { state: 'ok', count: 0, results_count: 0, list: [] },
    anonymous: {
      state: 'skipped', rate_limited: false,
      owner: { state: 'skipped' }, clock: { state: 'skipped' },
      regions: { state: 'skipped', names: [] },
    },
    trace: { state: 'skipped', sent: false, reason: 'no known route, trace skipped' },
    request: { out_path: '', out_path_len: -1, direct: false, flood: true },
  }, over);
}

function buildHarness(storageInit = {}) {
  const els = {};
  const mkEl = id => ({
    id, style: {}, dataset: {}, innerHTML: '', textContent: '', value: '', checked: false,
    classList: { contains: () => false, toggle: () => {} },
  });
  for (const id of ['mc-statusreq-panel', 'mc-statusreq-title', 'mc-statusreq-body']) {
    els[id] = mkEl(id);
  }
  const document = { getElementById: id => els[id] || null };
  const storageData = Object.assign({}, storageInit);
  const localStorage = {
    getItem: k => (k in storageData ? storageData[k] : null),
    setItem: (k, v) => { storageData[k] = String(v); },
    removeItem: k => { delete storageData[k]; },
  };
  const state = {
    contacts: {
      [KEY]: { adv_name: 'Krim RPTR', type: 2, out_path_len: -1, out_path: '', latitude: 46.1, longitude: 14.1 },
    },
    fetched: [],
    nextResponse: pingResult(),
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
    'function jsSafe(s) { return String(s == null ? "" : s).replace(/\\\\/g,"\\\\\\\\").replace(/\'/g,"\\\\\'").replace(/"/g,"&quot;"); }',
    'function mcPathHopLabel(n) { return Number(n) === 0 ? "direct" : `${n} hops`; }',
    'function _mcDetailApplySize() {}',
    'function showMcHoverPath() {}',
    'function _mcStartPingTrace() {}',
    'function _mcRemotePasswordKey(pk, rid) { return `mcRemotePassword:${rid || ""}:${(pk || "").slice(0,12)}`; }',
    'function findMcContactByKeyPrefix(pk) { return state.contacts[KEY] || null; }',
    'function _mcSenseRadioPos() { return [46.0, 14.0]; }',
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
    'function setTimeout(fn, ms) { return 1; }',
    'function clearTimeout() {}',
    'async function fetch(url, options) {',
    '  state.fetched.push({ url, options });',
    '  const body = state.nextResponse;',
    '  return { ok: true, status: 200, json: async () => body };',
    '}',
    fnSource,
    'return { state, render: _mcPingRenderResult, doPing: doMcPing, doPingWithPassword: doMcPingWithPassword, loginLabel: _mcPingLoginLabel, summary: _mcPingSummaryText };',
  ].join('\n');
  const api = new Function('document', 'localStorage', 'state', 'KEY', code)(
    document, localStorage, state, KEY
  );
  return { api, els, state, storage: storageData };
}

function textOf(html) {
  return html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
}

(async () => {
  // ── 1. No-answer states show the prominent password control ───────────────
  for (const ss of ['login_no_answer_reachable', 'login_no_answer_unreachable', 'saved_login_no_answer']) {
    const H = buildHarness();
    const d = pingResult({
      reachable: ss !== 'login_no_answer_unreachable',
      status_state: ss,
      status: null,
      login: { ok: false, source: ss === 'saved_login_no_answer' ? 'saved' : 'guest' },
    });
    H.api.render(d, KEY, RADIO, 'Krim RPTR', H.api.state.contacts[KEY], false);
    const html = H.els['mc-statusreq-body'].innerHTML;
    assert(html.includes('mc-ping-password-prominent'), `${ss}: password control must be prominent`);
    assert(html.includes(PROMINENT_LINE), `${ss}: prominent control must carry the exact plain line`);
    assert(html.includes('id="mc-ping-password"'), `${ss}: password input present`);
    assert(html.includes('type="password"'), `${ss}: input must be type=password`);
    assert(html.includes('autocomplete="off"'), `${ss}: input must have autocomplete=off`);
    assert(html.includes('doMcPingWithPassword('), `${ss}: Enter/button must Ping again with the password`);
    assert(html.includes('id="mc-ping-password-remember"'), `${ss}: Remember rule checkbox present`);
  }

  // ── 2. Successful / normal result shows the small Password… link ──────────
  {
    const H = buildHarness();
    const d = pingResult({ login: { ok: true, source: 'guest', password_source: 'blank', is_admin: false } });
    H.api.render(d, KEY, RADIO, 'Krim RPTR', H.api.state.contacts[KEY], false);
    const html = H.els['mc-statusreq-body'].innerHTML;
    assert(html.includes('<details class="mc-ping-password"'), 'normal result must show the collapsible Password… link');
    assert(html.includes('>Password…</summary>'), 'the summary text must be Password…');
    assert(!html.includes(PROMINENT_LINE), 'successful login must not show the prominent no-answer line');
  }

  // ── 3. Typed password: POST body only, saved only after LOGIN_OK ──────────
  {
    const H = buildHarness();
    elsPassword(H, SECRET, true);
    H.state.nextResponse = pingResult();
    await H.api.doPingWithPassword(KEY, RADIO, 'Krim RPTR', false);
    const req = H.state.fetched[0];
    assert(req.options.method === 'POST', 'typed password Ping must be a POST');
    assert(!req.url.includes(SECRET), 'the password must never be put in the URL');
    const body = JSON.parse(req.options.body);
    assert(body.password === SECRET, 'typed password must be carried in the POST body');
    assert(body.password_source === 'typed', 'typed password must be marked typed for the result line');
    assert(H.storage[PASSWORD_KEY] === SECRET,
      `LOGIN_OK must save under RPTR Manage's exact key ${PASSWORD_KEY}`);
    const html = H.els['mc-statusreq-body'].innerHTML;
    assert(!html.includes(SECRET), 'response/render must never echo the password');
    assert(textOf(html).includes('typed login · guest · password: typed'),
      'result line must name role + password: typed');
    assert(html.includes('<details class="mc-ping-password"'), 'after LOGIN_OK the control goes back to small link');
  }

  // ── 4. LOGIN_OK but Remember unchecked -> not saved ───────────────────────
  {
    const H = buildHarness();
    elsPassword(H, SECRET, false);
    H.state.nextResponse = pingResult({ login: { ok: true, source: 'typed', password_source: 'typed', is_admin: true, acl_permissions: 3 } });
    await H.api.doPingWithPassword(KEY, RADIO, 'Krim RPTR', false);
    assert(!(PASSWORD_KEY in H.storage), 'with Remember unchecked a successful typed login must not be saved');
    assert(H.els['mc-statusreq-body'].innerHTML.includes('typed login · admin · password: typed'),
      'typed admin result must name the admin role and password: typed');
  }

  // ── 5. Typed password with NO answer: used for this Ping only, not saved ──
  {
    const H = buildHarness();
    elsPassword(H, 'wrong-secret', true);
    H.state.nextResponse = pingResult({
      reachable: false, status_state: 'saved_login_no_answer', status: null,
      login: { ok: false, source: 'typed', password_source: 'typed' },
      status_message: 'Not saved: no answer to this password.',
    });
    await H.api.doPingWithPassword(KEY, RADIO, 'Krim RPTR', false);
    assert(!(PASSWORD_KEY in H.storage), 'a password that got no answer must NOT be saved');
    const html = H.els['mc-statusreq-body'].innerHTML;
    assert(html.includes('Not saved: no answer to this password.'),
      'panel must say "Not saved: no answer to this password."');
    assert(html.includes('mc-ping-password-prominent'), 'typed no-answer must still show the prominent control');
    assert(!html.includes('wrong-secret'), 'the typed password must never be echoed');
    assert(JSON.parse(H.state.fetched[0].options.body).password === 'wrong-secret',
      'the typed password was still used for that one Ping');
  }

  // ── 6. Empty entry clears the saved password -> blank guest body ──────────
  {
    const H = buildHarness({ [PASSWORD_KEY]: 'old-secret' });
    elsPassword(H, '', true);
    H.state.nextResponse = pingResult({ login: { ok: true, source: 'guest', password_source: 'blank', is_admin: false, acl_permissions: 0 } });
    await H.api.doPingWithPassword(KEY, RADIO, 'Krim RPTR', false);
    assert(!(PASSWORD_KEY in H.storage), 'an empty entry must clear the saved password');
    assert(H.state.fetched[0].options.body === '{}',
      'an empty entry must Ping again with the blank guest login (no password body)');
    const html = H.els['mc-statusreq-body'].innerHTML;
    assert(!html.includes('old-secret'), 'the cleared password must not be echoed');
    assert(textOf(html).includes('blank login · guest · password: blank'),
      'blank result must name guest role + password: blank');
  }

  // ── 7. Result line: saved password + role ─────────────────────────────────
  {
    const H = buildHarness();
    const d = pingResult({
      login: { ok: true, source: 'saved', password_source: 'saved', is_admin: true, acl_permissions: 3 },
      status_state: 'ok', status: { bat: 3900, uptime: 3600 },
    });
    H.api.render(d, KEY, RADIO, 'Krim RPTR', H.api.state.contacts[KEY], false);
    const text = textOf(H.els['mc-statusreq-body'].innerHTML);
    assert(text.includes('saved login · admin · password: saved'),
      'saved login result must name admin role + password: saved');
  }

  // ── 8. RPTR Manage Read status wording tells the truth ────────────────────
  assert(!src.includes('works without a password'),
    'RPTR Manage must not claim Read status works without a password');
  assert(!src.includes('(no login needed)'),
    'RPTR Manage must not claim Read status needs no login');
  assert(src.includes('no login; a repeater that requires one will not answer'),
    'RPTR Manage must say Read status is no-login and a repeater that requires a login will not answer');
  const doPingSrc = extractFunction(src, 'doMcPing');
  assert(doPingSrc.includes('_mcRemotePasswordKey(pubkeyPrefix, radioId)'),
    'Ping must use RPTR Manage\'s exact localStorage key helper');

  console.log('ok: S556-U Ping password panel (prominent/small control, typed body, save after LOGIN_OK, empty clears, role+mode line, honest Read status text)');
})().catch(e => {
  console.error('FAIL:', e && e.stack || e);
  process.exit(1);
});

function elsPassword(H, value, remember) {
  H.els['mc-ping-password'] = {
    id: 'mc-ping-password', value,
  };
  H.els['mc-ping-password-remember'] = {
    id: 'mc-ping-password-remember', checked: !!remember,
  };
}
