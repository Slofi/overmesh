// S556-U (Filip): OM Lite (/lite) Ping can enter the repeater password too.
//
// Runs the REAL lite.js nodeAction() and the new password helpers against a
// fake DOM/fetch:
//  - the Password… control is prominent (with "This repeater may have a guest
//    password. Enter it to read battery and status.") in the three no-answer
//    states, otherwise a small collapsible link;
//  - the input is type=password, autocomplete=off, Enter/button pings again;
//  - the typed password is only in the POST body, never in the URL/render;
//  - it is saved under the SAME key RPTR Manage / full app use, only after
//    LOGIN_OK and only when Remember allows;
//  - no answer -> not saved, line says "Not saved: no answer to this password.";
//  - empty entry clears the saved password and sends the blank guest body;
//  - the result line names role + password mode (typed/saved/blank).
//
// Armed: on pre-S556-U lite.js the control/save/clear/typed-label checks FAIL.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const liteSrc = fs.readFileSync(path.join(REPO, 'static/js/lite.js'), 'utf8');

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}

function extractFunction(text, name) {
  const re = new RegExp(String.raw`(?:async\s+)?function\s+${name}\s*\(`);
  const m = re.exec(text);
  assert(m, `${name}() not found in lite.js`);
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

const KEY = 'aabbccddeeff';
const RADIO = 'r1';
const PASSWORD_KEY = 'mcRemotePassword:r1:aabbccddeeff';
const SECRET = 'Lite-Guest-Pass!';
const PROMINENT_LINE = 'This repeater may have a guest password. Enter it to read battery and status.';

const fnNames = [
  '_mcLitePingLine', '_mcLiteRemotePasswordKey',
  '_mcLitePingPasswordControlHtml', '_mcLitePingRenderHtml',
  '_mcLitePingWithPassword', 'nodeAction',
];
const fnSource = fnNames.map(n => extractFunction(liteSrc, n)).join('\n\n');

function buildHarness(storageInit = {}) {
  const els = {
    'ns-result': { id: 'ns-result', textContent: '', innerHTML: '' },
    'ns-ping-password': { id: 'ns-ping-password', value: '' },
    'ns-ping-password-remember': { id: 'ns-ping-password-remember', checked: true },
  };
  const document = { getElementById: id => els[id] || null };
  const storageData = Object.assign({}, storageInit);
  const localStorage = {
    getItem: k => (k in storageData ? storageData[k] : null),
    setItem: (k, v) => { storageData[k] = String(v); },
    removeItem: k => { delete storageData[k]; },
  };
  const calls = { activity: [], fetched: [], nextResponse: null };
  const code = [
    'const S = { selectedNode: { id: KEY, type: "mc", radioId: RADIO }, favNodes: new Set(), activeDms: new Set() };',
    'let _mcLitePingAttempt = null;',
    'function esc(s) { return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }',
    'function addActivity(...args) { calls.activity.push(args); }',
    'function renderNodes() {}',
    'function closeAllSheets() {}',
    'function switchTab() {}',
    'function renderChatSidebar() {}',
    'function renderMessages() {}',
    'function renderActiveDms() {}',
    'function openSheet() {}',
    'function toast() {}',
    'const map = {};',
    'function fetch(url, options) {',
    '  calls.fetched.push({ url, options });',
    '  const body = calls.nextResponse || { ok: true, status: 200 };',
    '  return Promise.resolve({',
    '    ok: body.ok !== false, status: body.status || 200,',
    '    json: async () => body.json || {},',
    '  });',
    '}',
    fnSource,
    'return { _mcLitePingLine, _mcLiteRemotePasswordKey, _mcLitePingPasswordControlHtml, _mcLitePingRenderHtml, _mcLitePingWithPassword, nodeAction };',
  ].join('\n');
  const api = new Function('document', 'localStorage', 'calls', 'KEY', 'RADIO', code)(
    document, localStorage, calls, KEY, RADIO
  );
  return { api, els, storage: storageData, calls };
}

function textOf(html) {
  return String(html || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
}

function pingResult(over = {}) {
  return Object.assign({
    ok: true, radio_id: RADIO, pubkey_pre: KEY, reachable: true, rate_limited: false,
    login: { ok: true, source: 'typed', password_source: 'typed', is_admin: false, acl_permissions: 0 },
    status_state: 'ok', status: { bat: 3900, uptime: 3600 },
  }, over);
}

async function settle() {
  await new Promise(resolve => setTimeout(resolve, 0));
  await new Promise(resolve => setTimeout(resolve, 0));
}

(async () => {
  // 1. No-answer states -> prominent control with the exact line.
  for (const ss of ['login_no_answer_reachable', 'login_no_answer_unreachable', 'saved_login_no_answer']) {
    const H = buildHarness();
    const d = pingResult({
      reachable: ss !== 'login_no_answer_unreachable', status_state: ss,
      login: { ok: false, source: ss === 'saved_login_no_answer' ? 'saved' : 'guest' },
    });
    const line = H.api._mcLitePingLine(d);
    const html = H.api._mcLitePingRenderHtml(line, d, RADIO, KEY);
    assert(html.includes('mc-ping-password-prominent'), `${ss}: Lite password control must be prominent`);
    assert(html.includes(PROMINENT_LINE), `${ss}: exact plain line missing`);
    assert(html.includes('id="ns-ping-password"'), `${ss}: input missing`);
    assert(html.includes('type="password"'), `${ss}: input must be type=password`);
    assert(html.includes('autocomplete="off"'), `${ss}: autocomplete=off missing`);
    assert(html.includes('_mcLitePingWithPassword()'), `${ss}: Enter/button must re-Ping with the password`);
  }

  // 2. Normal result -> small collapsible Password… link.
  {
    const H = buildHarness();
    const d = pingResult({ login: { ok: true, source: 'guest', password_source: 'blank', is_admin: false } });
    const line = H.api._mcLitePingLine(d);
    const html = H.api._mcLitePingRenderHtml(line, d, RADIO, KEY);
    assert(html.includes('<details class="mc-ping-password"'), 'normal Lite result must show the small Password… link');
    assert(html.includes('>Password…</summary>'), 'summary text must be Password…');
    assert(!html.includes(PROMINENT_LINE), 'successful login must not show the prominent line');
    assert(textOf(html).includes('blank login') || textOf(html).includes('guest'),
      'result line should still carry the role');
    assert(textOf(html).includes('password: blank'), 'blank login result must say password: blank');
  }

  // 3. Typed password -> POST body only; saved under RPTR Manage's key after LOGIN_OK.
  {
    const H = buildHarness();
    H.els['ns-ping-password'].value = SECRET;
    H.els['ns-ping-password-remember'].checked = true;
    H.calls.nextResponse = { ok: true, status: 200, json: pingResult() };
    H.api._mcLitePingWithPassword();
    await settle();
    const req = H.calls.fetched[0];
    assert(req && req.options.method === 'POST', 'Lite typed Ping must POST');
    assert(!req.url.includes(SECRET), 'Lite must never put the password in the URL');
    const body = JSON.parse(req.options.body);
    assert(body.password === SECRET, 'typed password must be in the POST body');
    assert(body.password_source === 'typed', 'typed password must be marked typed');
    assert(H.storage[PASSWORD_KEY] === SECRET,
      `Lite must save under RPTR Manage's exact key ${PASSWORD_KEY}`);
    const rendered = H.els['ns-result'].innerHTML;
    assert(!rendered.includes(SECRET), 'Lite render must never echo the password');
    const text = textOf(rendered);
    assert(text.includes('guest') && text.includes('password: typed'),
      'Lite result line must name role + password: typed: ' + text);
  }

  // 4. LOGIN_OK with Remember unchecked -> not saved.
  {
    const H = buildHarness();
    H.els['ns-ping-password'].value = SECRET;
    H.els['ns-ping-password-remember'].checked = false;
    H.calls.nextResponse = { ok: true, status: 200, json: pingResult() };
    H.api._mcLitePingWithPassword();
    await settle();
    assert(!(PASSWORD_KEY in H.storage), 'Remember unchecked must not save a successful Lite typed password');
  }

  // 5. Typed password with no answer -> not saved + exact "Not saved" line.
  {
    const H = buildHarness();
    H.els['ns-ping-password'].value = 'wrong-secret';
    H.els['ns-ping-password-remember'].checked = true;
    H.calls.nextResponse = {
      ok: true, status: 200,
      json: pingResult({
        reachable: false, status_state: 'saved_login_no_answer',
        login: { ok: false, source: 'typed', password_source: 'typed' },
        status: null,
        status_message: 'Not saved: no answer to this password.',
      }),
    };
    H.api._mcLitePingWithPassword();
    await settle();
    assert(!(PASSWORD_KEY in H.storage), 'no-answer typed password must NOT be saved');
    const rendered = H.els['ns-result'].innerHTML;
    assert(textOf(rendered).includes('Not saved: no answer to this password.'),
      'Lite must say "Not saved: no answer to this password."');
    assert(rendered.includes('mc-ping-password-prominent'), 'no-answer must keep the prominent control');
    assert(!rendered.includes('wrong-secret'), 'Lite must never echo the password');
    assert(JSON.parse(H.calls.fetched[0].options.body).password === 'wrong-secret',
      'the typed password is still used for that one Ping');
  }

  // 6. Empty entry clears the saved password and sends the blank guest body.
  {
    const H = buildHarness({ [PASSWORD_KEY]: 'old-secret' });
    H.els['ns-ping-password'].value = '';
    H.els['ns-ping-password-remember'].checked = true;
    H.calls.nextResponse = {
      ok: true, status: 200,
      json: pingResult({ login: { ok: true, source: 'guest', password_source: 'blank', is_admin: false, acl_permissions: 0 } }),
    };
    H.api._mcLitePingWithPassword();
    await settle();
    assert(!(PASSWORD_KEY in H.storage), 'Lite empty entry must clear the saved password');
    assert(H.calls.fetched[0].options.body === '{}',
      'Lite empty entry must Ping the blank guest (no password body)');
    assert(!H.els['ns-result'].innerHTML.includes('old-secret'),
      'the cleared password must not be echoed');
  }

  // 7. Result line modes: saved + role, and the same key as the full app.
  {
    const H = buildHarness();
    assert(H.api._mcLiteRemotePasswordKey(RADIO, KEY) === PASSWORD_KEY,
      'Lite key must equal RPTR Manage / full app key');
    const savedLine = H.api._mcLitePingLine(pingResult({
      login: { ok: true, source: 'saved', password_source: 'saved', is_admin: true, acl_permissions: 3 },
    }));
    assert(savedLine.includes('admin') && savedLine.includes('password: saved'),
      'saved admin result line must name admin + password: saved: ' + savedLine);
    const typedLine = H.api._mcLitePingLine(pingResult({
      login: { ok: true, source: 'typed', password_source: 'typed', is_admin: true, acl_permissions: 3 },
    }));
    assert(typedLine.includes('admin') && typedLine.includes('password: typed'),
      'typed admin result line must name admin + password: typed: ' + typedLine);
  }

  console.log('ok: S556-U OM Lite Ping password (prominent/small control, typed body, save after LOGIN_OK, empty clears, same key, role+mode line)');
})().catch(e => {
  console.error('FAIL:', e && e.stack || e);
  process.exit(1);
});
