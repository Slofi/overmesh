// S543 round OM-F — import an MC contact from a "<public_key:type:name>" text.
//
// Runs the REAL importMcContact() and setStatus() from static/js/app.js against
// a fake DOM/fetch, and reads the REAL template:
//  - the field placeholder and the hint show both forms, meshcore://... and
//    <key:type:name> (the angle-bracket name is rendered as literal text, X2);
//  - the empty-field message names both forms;
//  - a pasted bracket token (with spaces / inside a sentence) POSTs to the same
//    /api/mc/<rid>/import_contact route as a meshcore:// link, clears the field
//    on success and schedules the same contact refresh;
//  - server/parser errors are shown verbatim as text (no HTML injection from a
//    name in the error), and the field keeps the input.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

function extract(name, endMarker = '\n  }') {
  const start = src.indexOf(`function ${name}(`);
  assert(start >= 0, `${name}() not found in app.js`);
  const end = src.indexOf(endMarker, start);
  assert(end > start, `${name}() has no end marker`);
  return src.slice(start, end + endMarker.length);
}

function decodeHtml(s) {
  return String(s)
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, '&');
}

// ── template: placeholder + hint show both forms, <key:type:name> as text ────
const sectionStart = tpl.indexOf('id="mc-import-contact-section"');
const sectionEnd = tpl.indexOf('/mc-import-contact-section', sectionStart);
assert(sectionStart >= 0 && sectionEnd > sectionStart, 'mc-import-contact-section not found');
const section = tpl.slice(sectionStart, sectionEnd);

const placeholderMatch = /id="mc-import-link"[^>]*placeholder="([^"]*)"/.exec(section);
assert(placeholderMatch, 'mc-import-link placeholder not found');
const placeholder = decodeHtml(placeholderMatch[1]);
assert(placeholder === 'meshcore://... or <key:type:name>',
  `placeholder must show both forms, got ${JSON.stringify(placeholder)}`);

const hintMatch = /<p class="st-hint"[^>]*>([\s\S]*?)<\/p>/.exec(section);
assert(hintMatch, 'import hint paragraph not found');
const hintRaw = hintMatch[1];
assert(hintRaw.includes('&lt;key:type:name&gt;'),
  `hint must escape <key:type:name> so it renders as text (X2); got ${JSON.stringify(hintRaw)}`);
assert(!/<key:/.test(hintRaw),
  'hint contains an unescaped <key:...> tag; the browser would swallow the name');
const hintText = decodeHtml(hintRaw.replace(/<[^>]*>/g, ' '));
assert(hintText.includes('meshcore://') && hintText.includes('<key:type:name>'),
  `hint text must show both forms, got ${JSON.stringify(hintText)}`);

// ── runtime: real importMcContact + setStatus ────────────────────────────────
function make({ radioId = 'era3', value = '', fetchImpl } = {}) {
  const state = {
    value,
    statusText: '',
    fetchCalls: [],
    refreshCalls: [],
    timers: [],
    innerHtmlWrites: [],
  };
  const linkEl = {
    id: 'mc-import-link',
    get value() { return state.value; },
    set value(v) { state.value = String(v); },
  };
  const statusEl = {
    id: 'mc-import-status',
    style: {},
    get textContent() { return state.statusText; },
    set textContent(v) { state.statusText = String(v); },
    get innerHTML() { return ''; },
    set innerHTML(v) { state.innerHtmlWrites.push(String(v)); },
  };
  state.statusEl = statusEl;
  const els = { 'mc-import-link': linkEl, 'mc-import-status': statusEl };

  const fn = new Function([
    `let mcSettingsRadioId = ${JSON.stringify(radioId)};`,
    'let activeMcRadioId = "fallback-radio";',
    'const BASE_PATH = "";',
    'const _statusTimers = new WeakMap();',
    'const state = arguments[0];',
    'const document = { getElementById: id => state.els[id] || null };',
    'const setTimeout = (fn, ms) => { state.timers.push({fn, ms}); return state.timers.length; };',
    'const clearTimeout = () => {};',
    'function fetch(url, opts) {',
    '  state.fetchCalls.push({url, opts: opts || {}});',
    '  return state.fetchImpl(url, opts || {});',
    '}',
    'function _refreshMcContactsForNotification(rid) { state.refreshCalls.push(rid); }',
    extract('setStatus'),
    extract('importMcContact'),
    'return { importMcContact, setStatus: setStatus };',
  ].join('\n'));
  state.els = els;
  state.fetchImpl = fetchImpl || (() => Promise.resolve({
    ok: true, status: 200, json: () => Promise.resolve({ok: true}),
  }));
  const api = fn(state);
  return { api, state };
}

async function flush() {
  for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r));
}

(async () => {
  const KEY = '0a1b2c3d4e5f6071'.repeat(4); // invented, 64 hex

  // 1. empty field: both forms named, nothing sent
  {
    const { api, state } = make({ value: '   ' });
    api.importMcContact(null);
    await flush();
    assert(state.statusText === 'Paste a meshcore:// link or <key:type:name>.',
      `empty-field message must name both forms, got ${JSON.stringify(state.statusText)}`);
    assert(state.statusEl.style.color === 'var(--red)', 'empty-field error must be red');
    assert(state.fetchCalls.length === 0, 'empty field must not POST');
  }

  // 2. bracket form (pasted with spaces) -> POST trimmed to the same route
  {
    const { api, state } = make({ value: `   <${KEY}:1:XX-TEST-NODE>   ` });
    api.importMcContact(null);
    await flush();
    assert(state.fetchCalls.length === 1, 'bracket form must make exactly one POST');
    const c = state.fetchCalls[0];
    assert(c.url === '/api/mc/era3/import_contact', `bracket form URL, got ${c.url}`);
    assert(c.opts.method === 'POST', 'must POST');
    assert(JSON.parse(c.opts.body).link === `<${KEY}:1:XX-TEST-NODE>`,
      `POST body must carry the trimmed bracket text, got ${c.opts.body}`);
    assert(state.statusText === 'Contact imported.', `success status, got ${JSON.stringify(state.statusText)}`);
    assert(state.value === '', 'success must clear the field');
    const refreshTimer = state.timers.find(t => t.ms === 1500);
    assert(refreshTimer, 'success must schedule the contact refresh (1500 ms)');
    refreshTimer.fn();
    assert(state.refreshCalls.length === 1 && state.refreshCalls[0] === 'era3',
      `contact refresh must run for the radio, got ${JSON.stringify(state.refreshCalls)}`);
  }

  // 3. bracket form embedded in a sentence reaches the same route unchanged
  {
    const { api, state } = make({ value: `please add <${KEY}:2:RPTR: north> from the list` });
    api.importMcContact(null);
    await flush();
    assert(state.fetchCalls.length === 1, 'embedded bracket form must POST once');
    assert(JSON.parse(state.fetchCalls[0].opts.body).link === `please add <${KEY}:2:RPTR: north> from the list`,
      'the full pasted line goes to the same parser on the server');
  }

  // 4. meshcore:// link still goes to the same endpoint with the same body
  {
    const link = `meshcore://contact/add?name=XX-TEST-NODE&public_key=${KEY}&type=1`;
    const { api, state } = make({ value: link });
    api.importMcContact(null);
    await flush();
    assert(state.fetchCalls.length === 1, 'link must POST once');
    assert(state.fetchCalls[0].url === '/api/mc/era3/import_contact', 'link must use the same route');
    assert(JSON.parse(state.fetchCalls[0].opts.body).link === link, 'link body unchanged');
  }

  // 5. parser error is shown verbatim as TEXT (X2), field keeps the input
  {
    const evil = 'The key must be 64 hex characters. <img src=x onerror=alert(1)>';
    const { api, state } = make({
      value: `<${KEY.slice(0, 62)}:1:Name>`,
      fetchImpl: () => Promise.resolve({
        ok: false, status: 400,
        json: () => Promise.resolve({error: evil}),
      }),
    });
    api.importMcContact(null);
    await flush();
    assert(state.innerHtmlWrites.length === 0, 'status must never be written as HTML (X2 rule)');
    assert(state.statusText.includes(evil), `error text must be shown verbatim, got ${JSON.stringify(state.statusText)}`);
    assert(state.value === `<${KEY.slice(0, 62)}:1:Name>`, 'failed import keeps the field text');
    assert(!state.timers.some(t => t.ms === 1500), 'failed import must not schedule a refresh');
  }

  // 6. plain success path still works through the real setStatus timer
  {
    const { api, state } = make({ value: `<${KEY}:1:OK>` });
    api.importMcContact(null);
    await flush();
    assert(state.statusText === 'Contact imported.', 'success feedback intact');
    const clearTimer = state.timers.filter(t => t.ms === 4000).pop();
    assert(clearTimer, 'success feedback clears after 4 s');
    clearTimer.fn();
    assert(state.statusText === '', 'success feedback clears after the 4 s timer');
  }

  console.log('ok: S543 OM-F import contact UI (both forms shown as text, shared route, X2-safe errors)');
})().catch(e => { console.error('FAIL: ' + (e && e.stack || e)); process.exit(1); });
