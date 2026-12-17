// S543 round OM-G — MT chat history appears after a restart even when the page
// was faster than the MT radio.
//
// Filip, 2026-12-15: "MT history is gone on open LongFast channel?"
// Evidence: the page reloads on the version handshake right after a restart, so
// its SSE history and its onopen /api/chat/messages fetch both ran BEFORE the
// radio connected. mesh.py pushes node_status "connected" BEFORE load_messages
// fills chat_messages, and pushes nothing after loading; nothing asked again.
//
// Root fix (option b): after loading the rows on connect, the server pushes a
// tiny "mt_history_ready" wake-up (never the 500 rows: SSE queue maxsize 100).
// The page answers with the same MT fetch (_resyncChatFromServer, mtOnly) which
// bypasses the 2 s throttle and merges with catchUp false — history, not new.
//
// This drives the REAL feed open/onmessage, _resyncChatFromServer,
// _mtMergeHistory, _mtMarkCatchUpUnread, renderChannelTabs and renderMessages
// in a fake DOM and pins:
//  - page opens with empty server MT history (fetch []) -> 0 rows;
//  - MT-connected wake-up arrives <2 s later -> fetch runs anyway, 3 rows for
//    channel 0 (LongFast) render as 3 rows, no unread dots and no bell entries;
//  - a second wake-up does not duplicate them;
//  - a wake-up for another radio merges its rows without dropping the first's;
//  - the ordinary 2 s resync throttle still drops a plain duplicate resync;
//  - server-side order: mt_history_ready is pushed AFTER load_messages;
//  - ARMED: removing the re-fetch FAILS "after MT connect: 0 MT rows, want 3".
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const meshSrc = fs.readFileSync(path.join(REPO, 'mesh.py'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

function extract(source, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(source);
  assert(m, `${name}() not found`);
  let paren = source.indexOf('(', m.index + m[0].length - 1);
  let pd = 0, pq = null, pesc = false, closeParen = -1;
  for (let i = paren; i < source.length; i++) {
    const c = source[i];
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
  let brace = source.indexOf('{', closeParen + 1);
  assert(brace >= 0, `${name}() has no body`);
  let d = 0, q = null, esc = false, line = false, block = false;
  for (let j = brace; j < source.length; j++) {
    const c = source[j], n = source[j + 1];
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
    else if (c === '}') { d--; if (d === 0) return source.slice(m.index, j + 1); }
  }
  assert(false, `${name}() has no closing brace`);
  return '';
}

function makeEl(tag) {
  let html = '';
  const el = {
    tagName: String(tag).toUpperCase(),
    className: '', textContent: '', style: {}, dataset: {}, children: [],
    appendChild(child) { el.children.push(child); return child; },
    remove() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  };
  Object.defineProperty(el, 'innerHTML', {
    get() { return html; },
    set(v) { html = String(v); if (html === '') el.children.length = 0; },
  });
  return el;
}

function makeDoc() {
  const els = {},
        mk = id => (els[id] = els[id] || makeEl('div'));
  return {
    hidden: false,
    getElementById: id => mk(id),
    createElement: tag => makeEl(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}

function makeFetch() {
  const calls = [];
  function fetch(url) {
    let resolveFn;
    calls.push({
      url, resolved: false,
      resolve(data) {
        if (this.resolved) return;
        this.resolved = true;
        resolveFn({ ok: true, status: 200, json: () => Promise.resolve(data) });
      },
    });
    return new Promise(res => { resolveFn = res; });
  }
  fetch.calls = calls;
  return fetch;
}

const flush = () => new Promise(r => setTimeout(r, 0));

function makeApp(source, opts = {}) {
  const seenStart = source.indexOf('  // ── What this browser already received (S541)');
  const seenEnd = source.indexOf('  // ── Nodes this browser has already been shown (S541)', seenStart);
  assert(seenStart > 0 && seenEnd > seenStart, 'the S541 seen-record block must be findable');
  const seenBlock = source.slice(seenStart, seenEnd);

  const feedStart = source.indexOf('  // ── Live chat feed ownership');
  const feedEnd = source.indexOf('  function initChat() {', feedStart);
  assert(feedStart > 0 && feedEnd > feedStart, 'the live feed block must be findable');
  const feedBlock = source.slice(feedStart, feedEnd);

  const doc = makeDoc();
  const store = {
    omChatSeen: JSON.stringify(opts.seen || { 'mt:r1': 500, 'mt:r2': 500 }),
  };
  const ls = {
    getItem: k => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: k => { delete store[k]; },
  };
  const state = { initMcCalls: 0, alerts: [], pruned: 0 };
  const fetchMock = makeFetch();

  const code = [
    'const __state = __stateArg; const document = __doc; const localStorage = __ls;',
    'const BASE_PATH = ""; const fetch = __fetch; const console = __console;',
    'let chatSSE = null;',
    'let chatMsgs = [];',
    "let currentTab = 'chat'; let chatNetwork = 'mt'; let chatChannel = 0;",
    "let chatChannels = [{ index: 0, name: 'LongFast' }];",
    "let activeRadioId = 'r1';",
    'const selectedRadioIds = new Set();',
    'const closedDmTabs = new Set();',
    'const lastStatus = {};',
    'const unreadChannels = new Set(); const unreadChannelCounts = Object.create(null);',
    'const inactiveRadioUnread = new Set(); const radioUnreadChannels = {}; const radioUnreadCounts = {};',
    'function initMc() { __state.initMcCalls++; }',
    'function mtIgnoredIdSet() { return new Set(); }',
    'function _incrementUnreadCount(store, key, amount = 1) {',
    '  const k = String(key); const n = parseInt(amount, 10);',
    '  store[k] = (parseInt(store[k], 10) || 0) + (Number.isFinite(n) && n > 0 ? n : 1);',
    '}',
    'function updateRadioSelector() {}',
    'function updateUnreadDots() {}',
    'function _mtPruneRestoredUnread() { __state.pruned++; }',
    'function _msgNotifParts(system, o = {}) {',
    '  return { title: system + " " + (o.chanName || ""), html: String(o.text || ""), plain: String(o.text || "") };',
    '}',
    'function _logAlert(...args) { __state.alerts.push(args); }',
    'function escHtml(s) {',
    '  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");',
    '}',
    'function jsSafe(s) { return String(s == null ? "" : s); }',
    'function renderChatText(text) { return escHtml(text); }',
    'function _formatAppTime() { return "12:00"; }',
    'function _formatAppDayDivider() { return "Today"; }',
    'function _chatScrollPlan() {} function _chatScrollApply() {}',
    'function mtRadioLabel(m) { return m.radio_name || m.radio_id || ""; }',
    'function dmContactId(m) { return (m.sent || m.from_id === "bot") ? m.to_id : m.from_id; }',
    'function dmContactName(m) { return (m.sent || m.from_id === "bot") ? (m.to_name || m.to_id) : m.from_name; }',
    'function _mtMessageRouteMeta() { return null; }',
    'function _mtMessageHopModel() { return null; }',
    'function _mtRelayVia() { return null; }',
    'function _hopHoverTitle() { return ""; }',
    seenBlock,
    extract(source, '_mtMarkCatchUpUnread'),
    extract(source, '_mtMergeHistory'),
    'let _lastChatResync = 0;',
    extract(source, '_resyncChatFromServer'),
    extract(source, '_liveFeedOnMessage'),
    feedBlock,
    extract(source, 'getActiveChatMsgs'),
    extract(source, 'renderChannelTabs'),
    extract(source, 'buildMsgEl'),
    extract(source, 'renderMessages'),
    `return {
      open: _liveFeedOpen,
      feed: () => chatSSE,
      getChatMsgs: () => chatMsgs,
      resyncPlain: () => _resyncChatFromServer({ catchUp: false }),
      onSse: data => { if (chatSSE && chatSSE.onmessage) chatSSE.onmessage({ data: JSON.stringify(data) }); },
      renderedRows: () => document.getElementById('chat-messages').children
        .filter(c => /(^|\\s)chat-msg(\\s|$)/.test(c.className || '')),
      tabsHtml: () => document.getElementById('chat-channels').innerHTML,
      unreadSize: () => unreadChannels.size,
      unreadCounts: () => ({ ...unreadChannelCounts }),
      alerts: () => __state.alerts,
    };`,
  ].join('\n');

  const api = new Function(
    '__stateArg', '__doc', '__ls', '__fetch', '__console', code
  )(state, doc, ls, fetchMock, console);
  return { api, doc, ls, state, fetch: fetchMock };
}

class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.readyState = 1;
    this.onopen = null;
    this.onmessage = null;
    this.listeners = { message: [], keepalive: [] };
  }
  addEventListener(name, fn) { (this.listeners[name] = this.listeners[name] || []).push(fn); }
  removeEventListener(name, fn) {
    const a = this.listeners[name] || [];
    const i = a.indexOf(fn);
    if (i >= 0) a.splice(i, 1);
  }
  close() { this.readyState = 2; }
}

function historyRows(radioId, count, baseTs) {
  return Array.from({ length: count }, (_, i) => ({
    id: `${radioId}-hist-${i + 1}`,
    radio_id: radioId,
    radio_name: radioId === 'r1' ? 'MT One' : 'MT Two',
    channel: 0,
    from_id: `node${i + 1}`,
    from_name: `Peer ${i + 1}`,
    text: `${radioId} message ${i + 1}`,
    ts: baseTs + i,
    sent: false,
    is_dm: false,
  }));
}

const R1_ROWS = historyRows('r1', 3, 100);
const R2_ROWS = historyRows('r2', 3, 200);

// The fake app is built with `new Function`, so EventSource is resolved when
// _liveFeedOpen runs. We swap the global around the call and restore it after.
function openFeed(t) {
  const Real = global.EventSource;
  global.EventSource = FakeEventSource;
  try {
    t.api.open();
  } finally {
    global.EventSource = Real;
  }
  const feed = t.api.feed();
  assert(feed, 'feed object must exist after _liveFeedOpen');
  assert(feed.url === '/api/chat/stream', 'feed must open /api/chat/stream');
  return feed;
}

async function armedRun(source) {
  const t = makeApp(source);
  const feed = openFeed(t);
  feed.onopen();                                   // page connects first
  if (t.fetch.calls[0]) t.fetch.calls[0].resolve({ messages: [] });
  await flush();
  t.api.onSse({ type: 'mt_history_ready', radio_id: 'r1' });   // radio rows loaded
  if (t.fetch.calls[1]) t.fetch.calls[1].resolve({ messages: R1_ROWS });
  await flush();
  return t.api.getChatMsgs().length;
}

(async () => {
  // Server side: the wake-up is pushed AFTER load_messages, and it is the tiny
  // event, not the loaded rows.
  const loadAt = meshSrc.indexOf('loaded = load_messages(node_id)');
  const pushAt = meshSrc.indexOf('"type": "mt_history_ready"');
  assert(loadAt > 0 && pushAt > loadAt,
    'server must push mt_history_ready AFTER load_messages fills chat_messages');
  assert(/push_to_sse\(json\.dumps\(\{"type": "mt_history_ready", "radio_id": node_id\}\)\)/.test(meshSrc),
    'server must push the small mt_history_ready event, not 500 rows');
  console.log('ok: server pushes mt_history_ready after loading the rows');

  // 1. Page connects empty, then the MT-connected wake-up brings 3 LongFast rows.
  {
    const t = makeApp(src);
    const feed = openFeed(t);
    feed.onopen();                                         // onopen resync (<2 s clock starts)
    assert(t.fetch.calls.length === 1, `onopen must fetch MT history once, got ${t.fetch.calls.length}`);
    assert(t.fetch.calls[0].url === '/api/chat/messages?limit=500',
      `onopen fetch URL must be the MT history endpoint, got ${t.fetch.calls[0].url}`);
    t.fetch.calls[0].resolve({ messages: [] });            // server history still empty
    await flush();
    assert(t.api.getChatMsgs().length === 0, 'setup: page connects with empty server MT history');

    // A plain resync this soon must still be swallowed by the 2 s throttle.
    t.api.resyncPlain();
    assert(t.fetch.calls.length === 1,
      `the 2 s throttle must still drop a plain duplicate resync (got ${t.fetch.calls.length} calls)`);

    // The radio finishes loading its rows; server pushes mt_history_ready.
    t.api.onSse({ type: 'mt_history_ready', radio_id: 'r1' });
    assert(t.fetch.calls.length === 2,
      'MT connect wake-up must bypass the 2 s throttle and fetch (got ' +
      (t.fetch.calls.length - 1) + ' extra call(s))');
    t.fetch.calls[1].resolve({ messages: R1_ROWS });
    await flush();

    const rows = t.api.getChatMsgs();
    assert(rows.length === 3, `after MT connect: ${rows.length} MT rows, want 3`);
    assert(rows.every(r => r.channel === 0 && r.radio_id === 'r1'),
      'fetched rows must belong to channel 0 on radio r1');
    assert(/LongFast/.test(t.api.tabsHtml()), 'LongFast tab must be rendered');
    const rendered = t.api.renderedRows();
    assert(rendered.length === 3, `LongFast renders ${rendered.length} rows, want 3`);
    const html = rendered.map(el => el.innerHTML).join('\n');
    assert(html.includes('r1 message 1') && html.includes('r1 message 2') && html.includes('r1 message 3'),
      'the three fetched rows must be the ones drawn in LongFast');
    assert(t.api.unreadSize() === 0 &&
      Object.keys(t.api.unreadCounts()).length === 0,
      'history rows after MT connect must not create unread dots');
    assert(t.api.alerts().length === 0,
      `history rows after MT connect must not reach the bell (got ${t.api.alerts().length})`);
    assert(t.state.initMcCalls === 1,
      `mtOnly resync must not re-init MC (initMc called ${t.state.initMcCalls} times)`);
    console.log('ok: MT-connected wake-up fills LongFast with 3 rows, no dots/bell, throttle bypassed');

    // 2. A second wake-up (reconnect / repeated push) must not duplicate rows.
    t.api.onSse({ type: 'mt_history_ready', radio_id: 'r1' });
    assert(t.fetch.calls.length === 3, 'a second wake-up re-fetches the MT history');
    t.fetch.calls[2].resolve({ messages: R1_ROWS });
    await flush();
    assert(t.api.getChatMsgs().length === 3,
      `a second MT-connected wake-up duplicated rows (got ${t.api.getChatMsgs().length}, want 3)`);
    assert(t.api.renderedRows().length === 3,
      `a second wake-up rendered ${t.api.renderedRows().length} rows, want 3`);
    assert(t.api.unreadSize() === 0 && t.api.alerts().length === 0,
      'a second wake-up must not add dots or bell entries');
    console.log('ok: a second MT-connected event does not duplicate rows');

    // 3. A connect event for another radio merges its rows, keeping r1's.
    t.api.onSse({ type: 'mt_history_ready', radio_id: 'r2' });
    assert(t.fetch.calls.length === 4, 'a second radio connect must fetch the MT history');
    // The server's /api/chat/messages returns all radios' stored rows (up to 500).
    t.fetch.calls[3].resolve({ messages: R1_ROWS.concat(R2_ROWS) });
    await flush();
    const merged = t.api.getChatMsgs();
    assert(merged.length === 6,
      `another radio's connect merged to ${merged.length} rows, want 6`);
    assert(merged.some(r => r.radio_id === 'r1'), 'the first radio\'s rows were dropped');
    assert(merged.filter(r => r.radio_id === 'r2').length === 3,
      'the second radio\'s 3 rows must be merged');
    assert(t.api.renderedRows().length === 6,
      `all merged rows must render (got ${t.api.renderedRows().length}, want 6)`);
    assert(t.api.unreadSize() === 0 && t.api.alerts().length === 0,
      'the second radio\'s old history rows must not add dots or bell entries');
    console.log('ok: another radio connect merges without dropping the first radio\'s rows');
  }

  // 4. ARM: removing the re-fetch must FAIL "after MT connect: 0 MT rows, want 3".
  {
    const callLine = '        _resyncChatFromServer({ catchUp: false, mtOnly: true });\n';
    assert(src.includes(callLine), 'ARM setup: mt_history_ready re-fetch call not found');
    const badSrc = src.replace(callLine, '\n');
    assert(badSrc !== src, 'ARM setup: could not remove the re-fetch call');
    const good = await armedRun(src);
    assert(good === 3, `setup: clean source must hold 3 rows after MT connect (got ${good})`);
    const bad = await armedRun(badSrc);
    const err = bad === 3 ? '' : `after MT connect: ${bad} MT rows, want 3`;
    assert(/after MT connect: 0 MT rows, want 3/.test(err),
      'ARM: removing the re-fetch must FAIL "after MT connect: 0 MT rows, want 3", got ' + JSON.stringify(err));
    console.log('ok: ARM — removing the re-fetch FAILS: ' + err);
  }

  console.log('ok: S543 OM-G — MT history reappears after connect, no duplicates, no false unread');
})().catch(e => {
  console.error('FAIL: ' + (e && e.stack ? e.stack : e));
  process.exit(1);
});
