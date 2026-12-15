// S543 round OM-D — Settings -> MeshCore "Share my node".
//
// What this pins against the REAL static/js/app.js:
//  - every MC radio row in Settings -> MeshCore has a "Share my node" button;
//    it is enabled + tooltip only when that radio is connected, and disabled
//    with a tooltip when it is not;
//  - the button calls openMcSelfShare(radio id), which fetches
//    GET /api/mc/<radio_id>/self/share;
//  - the dialog uses the SAME share block as a contact (QR + link + ONE
//    "Copy share link" button -> copyTextById one "Copied." feedback) and its
//    title becomes "Share <name>";
//  - a radio self-name containing <img onerror> renders as TEXT (escaped in
//    the body, textContent in the modal title) and creates no img element;
//  - other contacts' share is unchanged and uses the same block;
//  - ARMED: removing escHtml from the share block FAILS the <img> check;
//    marking a disconnected radio's button enabled FAILS the disabled check.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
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

const flush = () => new Promise(r => setImmediate(r));
const flushAll = async () => { for (let i = 0; i < 6; i++) await flush(); };

function decodeHtml(s) {
  return String(s).replace(/&lt;/g, '<').replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
}

function fakeEl(id) {
  const cls = new Set();
  let text = '', html = '';
  return {
    id, _created: 0, style: {}, value: '', checked: false, disabled: false, dataset: {},
    className: '',
    classList: {
      add: c => cls.add(c), remove: c => cls.delete(c),
      toggle: (c, on) => { if (on === undefined) cls.has(c) ? cls.delete(c) : cls.add(c); else if (on) cls.add(c); else cls.delete(c); },
      contains: c => cls.has(c),
    },
    setAttribute() {},
    removeAttribute() {},
    get textContent() { return text; },
    set textContent(v) { text = String(v); html = ''; },
    get innerHTML() { return html; },
    set innerHTML(v) {
      const s = String(v);
      const tags = s.match(/<[a-zA-Z][^>]*>/g) || [];
      this._created += tags.length;
      html = s;
      text = decodeHtml(s.replace(/<br\s*\/?>/gi, '\n').replace(/<[^>]+>/g, ''));
    },
  };
}

function makeDom() {
  const els = new Proxy({}, {
    get(t, p) { if (typeof p !== 'string') return t[p]; return t[p] || (t[p] = fakeEl(p)); },
    set(t, p, v) { t[p] = v; return true; },
  });
  return {
    document: {
      getElementById: id => els[id],
      querySelector: () => null,
      querySelectorAll: () => [],
      createElement: () => fakeEl('created'),
      body: { appendChild() {}, removeChild() {} },
    },
    els,
  };
}

// Same two helpers as app.js (not extracted: their regex literals contain quotes,
// which the brace-based function extractor is not meant to parse).
const escHtml = s => {
  if (s == null) return '';
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
};
const jsSafe = s => String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/"/g, '&quot;');

const FULL_KEY = '0123456789abcdef'.repeat(4);
const SELF_NAME = 'ERA-3 Škocjan';
const EXPECTED_URI = `meshcore://contact/add?name=ERA-3+%C5%A0kocjan&public_key=${FULL_KEY}&type=1`;

function makeShareBlock(blockSrc) {
  return new Function('escHtml', [
    blockSrc,
    'return _mcShareBlockHtml;',
  ].join('\n'))(escHtml);
}

function makeSelfShareApi(opts = {}) {
  const { document, els } = opts.dom || makeDom();
  const fetchCalls = [];
  let modal = null;
  const openModal = (title, bodyHtml) => {
    modal = { title, bodyHtml };
    els['modal-title'].textContent = title;
    els['modal-body'].innerHTML = bodyHtml;
  };
  const fetch = url => {
    fetchCalls.push(url);
    return Promise.resolve({
      ok: opts.ok !== false,
      json: async () => opts.payload || {
        ok: true,
        name: SELF_NAME,
        public_key: FULL_KEY,
        uri: EXPECTED_URI,
        qr_svg: '<svg></svg>',
        type: 1,
      },
    });
  };
  const shareBlock = makeShareBlock(opts.blockSrc || extractFunction(src, '_mcShareBlockHtml'));
  const openMcSelfShare = new Function(
    'document', 'fetch', 'BASE_PATH', 'openModal', 'escHtml', '_mcShareBlockHtml',
    [
      extractFunction(src, 'openMcSelfShare'),
      'return openMcSelfShare;',
    ].join('\n')
  )(document, fetch, '', openModal, escHtml, shareBlock);
  return { document, els, fetchCalls, openMcSelfShare, modal: () => modal };
}

(async () => {
  // ── 1. Settings -> MeshCore row button per radio ─────────────────────────
  {
    const { document, els } = makeDom();
    const nodes = [
      { id: 'era3', name: 'ERA-3', type: 'serial', port: '/dev/ttyACM0', enabled: true, status: 'connected', path_hash_mode: 2 },
      { id: 't114', name: 'T114', type: 'serial', port: '/dev/ttyACM1', enabled: true, status: 'disconnected', path_hash_mode: 2 },
      { id: 'off1', name: 'Off', type: 'tcp', host: '1.2.3.4', tcp_port: 4403, enabled: false, status: 'disconnected', path_hash_mode: 2 },
    ];
    const fetch = () => Promise.resolve({ ok: true, json: async () => ({ mc_nodes: nodes }) });
    const mcLastStatus = {};
    const loadMcSettingsNodes = new Function(
      'document', 'fetch', 'BASE_PATH', 'escHtml', 'jsSafe', '_mcPathHashModeLabel', 'mcLastStatus', 'console',
      [
        extractFunction(src, 'loadMcSettingsNodes'),
        'return loadMcSettingsNodes;',
      ].join('\n')
    )(document, fetch, '', escHtml, jsSafe, () => '2B/hop', mcLastStatus, console);
    loadMcSettingsNodes();
    await flushAll();
    const html = els['settings-mc-nodes-list'].innerHTML;
    assert((html.match(/>Share my node<\/button>/g) || []).length === 3,
      `one "Share my node" button per MC radio; got ${(html.match(/>Share my node<\/button>/g) || []).length}, want 3`);
    const rows = html.split('<div class="radio-row">').slice(1);
    const rowFor = id => rows.find(r => r.includes(`openMcSelfShare('${id}')`));

    const eraRow = rowFor('era3');
    assert(eraRow, 'connected radio ERA-3 must have Share my node calling openMcSelfShare(era3)');
    const eraBtn = eraRow.match(/<button[^>]*openMcSelfShare\('era3'\)[^>]*>Share my node<\/button>/);
    assert(eraBtn, 'ERA-3 share button tag not found');
    assert(!/\sdisabled\b/.test(eraBtn[0]), `connected radio button must be enabled; got ${eraBtn[0]}`);
    assert(/title="Share this radio/.test(eraBtn[0]), 'connected radio button needs the share tooltip');

    const t114Row = rowFor('t114');
    assert(t114Row, 'disconnected radio T114 must have the Share my node button');
    const t114Btn = t114Row.match(/<button[^>]*openMcSelfShare\('t114'\)[^>]*>Share my node<\/button>/);
    assert(t114Btn, 'T114 share button tag not found');
    assert(/\sdisabled\b/.test(t114Btn[0]), `disconnected radio button must be disabled; got ${t114Btn[0]}`);
    assert(/title="Connect this radio first/.test(t114Btn[0]),
      'disabled share button needs a tooltip saying to connect first');
    const offRow = rowFor('off1');
    const offBtn = offRow && offRow.match(/<button[^>]*openMcSelfShare\('off1'\)[^>]*>Share my node<\/button>/);
    assert(offBtn && /\sdisabled\b/.test(offBtn[0]), 'disabled (off) radio button must be disabled');
    assert(/title="Enable and connect this radio first/.test(offBtn[0]),
      'off radio button tooltip should say to enable and connect first');

    // The button's onclick calls openMcSelfShare with that radio's id.
    const onclick = eraBtn[0].match(/onclick="([^"]+)"/)[1];
    const invoked = [];
    new Function('openMcSelfShare', onclick)(id => invoked.push(id));
    assert(invoked.length === 1 && invoked[0] === 'era3',
      `onclick must call openMcSelfShare('era3'); got ${JSON.stringify(invoked)}`);
    assert(/function\s+openMcSelfShare\s*\(/.test(src), 'openMcSelfShare must be defined');

    // ARMED (UI): if the disabled decision ignored status, the check fails.
    const badLoad = extractFunction(src, 'loadMcSettingsNodes').replace(
      'const shareConnected = !!(n.enabled && n.status === \'connected\');',
      'const shareConnected = !!n.enabled;');
    assert(badLoad !== extractFunction(src, 'loadMcSettingsNodes'), 'ARM setup: shareConnected line not found');
    const { document: d2, els: e2 } = makeDom();
    const badFn = new Function(
      'document', 'fetch', 'BASE_PATH', 'escHtml', 'jsSafe', '_mcPathHashModeLabel', 'mcLastStatus', 'console',
      [badLoad, 'return loadMcSettingsNodes;'].join('\n')
    )(d2, fetch, '', escHtml, jsSafe, () => '2B/hop', {}, console);
    badFn();
    await flushAll();
    const badRow = e2['settings-mc-nodes-list'].innerHTML.split('<div class="radio-row">').slice(1)
      .find(r => r.includes("openMcSelfShare('t114')"));
    const badBtn = badRow && badRow.match(/<button[^>]*openMcSelfShare\('t114'\)[^>]*>Share my node<\/button>/);
    assert(badBtn && !/\sdisabled\b/.test(badBtn[0]),
      'ARM: ignoring connection status leaves the disconnected button enabled and must be detected');
  }
  console.log('ok: Settings -> MeshCore has one Share my node button per radio (disabled + tooltip when offline)');

  // ── 2. Dialog: fetches self share, same block, title "Share <name>" ──────
  {
    const api = makeSelfShareApi();
    api.openMcSelfShare('era3');
    await flushAll();
    assert(api.fetchCalls.length === 1 && api.fetchCalls[0] === '/api/mc/era3/self/share',
      `must fetch /api/mc/era3/self/share; got ${JSON.stringify(api.fetchCalls)}`);
    const title = api.els['modal-title'].textContent;
    assert(title === `Share ${SELF_NAME}`, `modal title must be "Share <name>"; got ${JSON.stringify(title)}`);
    const area = api.els['mc-self-share-area'];
    const html = area.innerHTML;
    assert(html.includes('mc-share-link'), 'dialog must show the share link box');
    assert(html.includes('<svg'), 'dialog must show the QR SVG');
    assert(html.includes("onclick=\"copyTextById('mc-share-link',this)\""),
      'dialog must have the Copy link button wired to copyTextById');
    assert((html.match(/Copy share link/g) || []).length === 1,
      'exactly one Copy link button / one feedback path');
    assert(area.textContent.includes(EXPECTED_URI), 'the full meshcore://contact/add link must be shown as text');
    assert(area.textContent.includes(SELF_NAME) && html.includes(escHtml(SELF_NAME)),
      'the self name must be shown as text');
    assert(!html.includes('<img'), 'ordinary name must not produce an img element');
  }
  console.log('ok: Share my node dialog fetches /api/mc/<id>/self/share and shows QR + link + one Copy button');

  // ── 3. Self name with <img onerror> stays literal text ───────────────────
  {
    const evil = '<img src=x onerror=alert(1)>';
    const api = makeSelfShareApi({
      payload: {
        ok: true,
        name: evil,
        public_key: FULL_KEY,
        uri: EXPECTED_URI,
        qr_svg: '',
        type: 1,
      },
    });
    api.openMcSelfShare('era3');
    await flushAll();
    const area = api.els['mc-self-share-area'];
    const html = area.innerHTML;
    assert(!/<img\b/i.test(html), `evil name must not become an <img> element; html=${html}`);
    assert(html.includes('&lt;img'), 'evil name must be escaped as text in the dialog body');
    assert(api.els['modal-title'].textContent === `Share ${evil}`,
      'modal title is set via textContent and must carry the literal name');
    assert(area.textContent.includes(evil), 'the literal name text must still be visible');

    // ARMED (XSS): dropping escHtml from the share block creates the raw tag.
    const badBlock = extractFunction(src, '_mcShareBlockHtml').replace(
      "const name = escHtml(d.name || 'Unknown');",
      "const name = d.name || 'Unknown';");
    assert(badBlock !== extractFunction(src, '_mcShareBlockHtml'), 'ARM setup: escaped name line not found');
    const badHtml = makeShareBlock(badBlock)({ name: evil, public_key: FULL_KEY, uri: EXPECTED_URI, qr_svg: '' });
    assert(/<img\b/i.test(badHtml), 'ARM: unescaped share-block name must be detected as raw HTML');
  }
  console.log('ok: a radio name containing <img onerror> renders as text, never as an element');

  // ── 4. Copy link helper: one "Copied." feedback, then restored ───────────
  {
    const timers = [];
    const fakeSetTimeout = (fn, ms) => { timers.push({ fn, ms }); return timers.length; };
    const linkEl = { textContent: EXPECTED_URI, value: '' };
    const btn = {
      innerHTML: 'Copy share link', disabled: false,
      classList: { add() {}, remove() {} }, setAttribute() {}, removeAttribute() {},
    };
    let copied = null;
    const navigator = { clipboard: { writeText: t => { copied = t; return Promise.resolve(); } } };
    const document = { getElementById: id => (id === 'mc-share-link' ? linkEl : null) };
    const copyTextById = new Function(
      'document', 'navigator', 'btnBusy', 'escHtml', 'setTimeout', 'showAlert', '_copyFallback',
      [
        extractFunction(src, 'copyTextById'),
        extractFunction(src, 'btnBusy'),
        'return copyTextById;',
      ].join('\n')
    )(document, navigator,
      new Function('escHtml', [extractFunction(src, 'btnBusy'), 'return btnBusy;'].join('\n'))(escHtml),
      escHtml, fakeSetTimeout, () => { throw new Error('unexpected alert'); }, () => false);
    copyTextById('mc-share-link', btn);
    await flushAll();
    assert(copied === EXPECTED_URI, 'Copy link must copy the exact share URI');
    assert(btn.innerHTML === 'Copied.', `Copy link must show one "Copied." feedback; got ${btn.innerHTML}`);
    assert(timers.length === 1 && timers[0].ms === 1500, 'one feedback timer');
    timers[0].fn();
    assert(btn.innerHTML === 'Copy share link' && btn.disabled === false,
      'button label must be restored after the feedback');
  }
  console.log('ok: Copy share link gives exactly one "Copied." feedback (copyTextById)');

  // ── 5. Other contacts' share stays as is and uses the same block ─────────
  {
    const contactShare = extractFunction(src, 'openMcContactShare');
    assert(contactShare.includes('/contacts/${encodeURIComponent(fullKey)}/share'),
      'contact share endpoint must be unchanged');
    assert(contactShare.includes('_mcShareBlockHtml('),
      'contact share must use the one shared share block too');
    assert(extractFunction(src, 'openMcSelfShare').includes('/self/share'),
      'self share must use the self endpoint');
  }
  console.log('ok: contact share unchanged in behaviour and shares the same dialog block');

  console.log('ok: S543 OM-D — share my own MC node (route, Settings button, same dialog, XSS-safe, armed)');
})().catch(e => { console.error('FAIL: ' + (e && e.stack || e)); process.exit(1); });
