// S543 round OM-Y — the MT chat shows its channels as soon as Chat switches to MT.
//
// Filip, 2026-12-15: "when switching to MT side ... the channels arent shown, and
// I have to press the refresh button in the header (next to the Silent button).
// Than all channels show up."
//
// Root cause: the MT channel fetch + #chat-radio label fetch lived inside
// initChat() and only ran when chatNetwork was already MT at initChat time.
// setChatNetwork() (and the Sense pill, via _setNetChoice/switchSenseNet) only
// showed the MT pane and never loaded the channels.
//
// This drives the REAL functions in a fake DOM and pins:
//  - page starts on MC (chatChannels empty) -> setChatNetwork('mt') fetches
//    once and renders the returned channel tabs;
//  - the Sense-pill path switchSenseNet('mt') does the same;
//  - a second switch while a fetch is in flight does not fetch twice;
//  - a stale response for another radio is discarded;
//  - switching while on the Map tab still fills chatChannels and renders tabs,
//    without renderMessages running until Chat is visible;
//  - a DM tab and the visible channel's unread dot survive the load (S541).
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

function extractFunction(name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(src);
  assert(m, `${name}() not found`);
  let paren = src.indexOf('(', m.index + m[0].length - 1);
  let pd = 0, pq = null, pesc = false, closeParen = -1;
  for (let i = paren; i < src.length; i++) {
    const c = src[i];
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
  let brace = src.indexOf('{', closeParen + 1);
  assert(brace >= 0, `${name}() has no body`);
  let d = 0, q = null, esc = false, line = false, block = false;
  for (let j = brace; j < src.length; j++) {
    const c = src[j], n = src[j + 1];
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
    else if (c === '}') { d--; if (d === 0) return src.slice(m.index, j + 1); }
  }
  assert(false, `${name}() has no closing brace`);
}

function freshStore(seed = {}) {
  const v = { ...seed };
  return {
    _v: v,
    getItem(k) { return Object.prototype.hasOwnProperty.call(v, k) ? v[k] : null; },
    setItem(k, val) { v[k] = String(val); },
    removeItem(k) { delete v[k]; },
  };
}

function el() {
  const cls = new Set();
  return {
    style: {}, dataset: {}, textContent: '', innerHTML: '',
    classList: {
      add: c => cls.add(c),
      remove: c => cls.delete(c),
      contains: c => cls.has(c),
      toggle: (c, on) => { if (on === undefined) { cls.has(c) ? cls.delete(c) : cls.add(c); } else if (on) { cls.add(c); } else { cls.delete(c); } },
      has: c => cls.has(c),
    },
    _cls: cls,
  };
}

function makeFetch() {
  const calls = [];
  function fetch(url) {
    let resolve, reject;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    calls.push({ url, resolve, reject });
    return promise;
  }
  return { fetch, calls };
}

const flush = () => new Promise(r => setTimeout(r, 0));

function makeApp(seed = {}) {
  const store = freshStore({ chatNetwork: 'mc', activeRadioId: 'r1', ...seed });
  const els = {};
  const doc = { getElementById: id => (els[id] = els[id] || el()) };
  const f = makeFetch();
  const code = [
    'let chatChannel = 0;',
    'let chatChannels = [];',
    'let _mtChannelsFetch = null;',
    'let chatSSE = null;',
    'let unreadChannels = new Set();',
    "let currentTab = 'map';",
    "let chatNetwork = localStorage.getItem('chatNetwork') || 'mt';",
    "let _netChoice = localStorage.getItem('chatNetwork') || localStorage.getItem('senseNet') || 'mt';",
    'let _senseNet = _netChoice;',
    "let activeRadioId = localStorage.getItem('activeRadioId') || null;",
    'let activeMcRadioId = null;',
    "let mcChatTab = 'chan:0';",
    'let closedDmTabs = new Set();',
    'let renderMessagesCalls = 0;',
    'let renderMcMessagesCalls = 0;',
    'function normalizeChatNetwork(n){ return n === "mc" ? "mc" : "mt"; }',
    'function _closeHopPopover(){}',
    'function _isSensePanelOpen(){ return false; }',
    'function _updateNetworkPillVisibility(){}',
    'function _updateMcChatRadioLabel(){}',
    'function renderMcMessages(){ renderMcMessagesCalls++; }',
    'function renderMessages(){ renderMessagesCalls++; }',
    'function _updateMcInput(){}',
    'function _updateMtInput(){}',
    'function _chatScrollApply(){}',
    'function _updateMapLegend(){}',
    'function _clearTraceLines(){}',
    'function _mtRefreshSenseRouteSelection(){}',
    'function _mcTracesRestore(){}',
    'function _mcRxTracesRefresh(){}',
    'function renderMcSensePanel(){}',
    'function clearMcPathLines(){}',
    'function _clearMcRxLines(){}',
    'function _syncSenseMapFocus(){}',
    'function renderMtNeighborLinks(){}',
    'function _scheduleSignalHeatmapRefresh(){}',
    'let _mcRxTracesOn = false;',
    'let _mcHoverLines = [];',
    'let leafletMap = null;',
    'let _activeMtRouteKey = null;',
    'let _activeMtRouteEntryKey = null;',
    'let _mcRxStamp = null;',
    'function _liveFeedOpen(){}',
    'function updateUnreadDots(){}',
    extractFunction('setChatNetwork'),
    extractFunction('_setNetChoice'),
    extractFunction('switchSenseNet'),
    extractFunction('initChat'),
    extractFunction('_loadMtChatChannels'),
    extractFunction('renderChannelTabs'),
    `return {
      get chatChannels() { return chatChannels; },
      get chatChannel() { return chatChannel; },
      set chatChannel(v) { chatChannel = v; },
      get chatNetwork() { return chatNetwork; },
      get currentTab() { return currentTab; },
      set currentTab(v) { currentTab = v; },
      get activeRadioId() { return activeRadioId; },
      set activeRadioId(v) { activeRadioId = v; },
      get renderMessagesCalls() { return renderMessagesCalls; },
      get inFlight() { return _mtChannelsFetch; },
      setChatNetwork, switchSenseNet, initChat,
      seedUnread(idx) { unreadChannels.add(idx); },
      hasUnread(idx) { return unreadChannels.has(idx); },
    };`,
  ].join('\n');
  const api = new Function(
    'fetch', 'document', 'localStorage', 'console', 'BASE_PATH',
    'escHtml', 'jsSafe', 'getActiveChatMsgs', 'dmContactId', 'dmContactName',
    code
  )(
    f.fetch, doc, store, console, '',
    s => String(s), s => String(s), () => [], m => m.from_id, m => m.from_name
  );
  return { api, els, calls: f.calls, store };
}

const CHANNELS = [
  { index: 0, name: 'Primary' },
  { index: 1, name: 'Ops' },
  { index: 2, name: 'Local' },
];
const STATUS = { r1: { name: 'MT One' }, r2: { name: 'MT Two' } };

function channelCalls(t) {
  return t.calls.filter(c => c.url.startsWith('/api/chat/channels'));
}

function tabCount(t) {
  const html = t.els['chat-channels']?.innerHTML || '';
  return (html.match(/class="channel-tab\b/g) || []).length;
}

function resolveCall(call, data) {
  call.resolve({ ok: true, status: 200, json: () => Promise.resolve(data) });
}

async function resolveAll(t, channels = CHANNELS, status = STATUS) {
  t.calls.forEach(c => {
    if (c.url.startsWith('/api/chat/channels')) resolveCall(c, channels);
    else if (c.url === '/api/status') resolveCall(c, status);
  });
  await flush();
}

(async () => {
  // 1. Page starts on MC (chatChannels empty) -> setChatNetwork('mt') fetches
  //    the channels once and renders the tabs.
  {
    const t = makeApp({ seed: { chatNetwork: 'mc', activeRadioId: 'r1' } });
    t.api.currentTab = 'map';
    t.api.initChat();
    await flush();
    assert(t.api.chatNetwork === 'mc', 'test setup: page must start on MC');
    assert(t.api.chatChannels.length === 0, 'test setup: chatChannels must start empty');
    assert(channelCalls(t).length === 0, 'starting on MC must not fetch MT channels');

    t.api.setChatNetwork('mt');
    await resolveAll(t);
    const n = tabCount(t);
    assert(n === CHANNELS.length,
      `page started on MC, switched to MT: ${n} channel tabs, want ${CHANNELS.length}`);
    assert(channelCalls(t).length === 1,
      `switching to MT must fetch the channels once, got ${channelCalls(t).length}`);
    assert(t.api.chatChannels.length === CHANNELS.length, 'chatChannels must hold the returned channels');
    assert(t.els['chat-channels'].innerHTML.includes('Primary')
      && t.els['chat-channels'].innerHTML.includes('Ops')
      && t.els['chat-channels'].innerHTML.includes('Local'),
      'the rendered tabs must be the returned channels');
    assert(t.api.renderMessagesCalls === 0,
      'renderMessages must not run while the Map tab is showing');
    assert(t.els['chat-radio'].textContent === '📡 MT One',
      `the MT radio label must be loaded too, got "${t.els['chat-radio'].textContent}"`);
  }

  // 2. The Sense pill follows the same path (switchSenseNet('mt')).
  {
    const t = makeApp({ seed: { chatNetwork: 'mc', activeRadioId: 'r1' } });
    t.api.currentTab = 'chat';
    t.api.initChat();
    await flush();
    t.api.switchSenseNet('mt');
    await resolveAll(t);
    const n = tabCount(t);
    assert(n === CHANNELS.length,
      `Sense pill switched to MT: ${n} channel tabs, want ${CHANNELS.length}`);
    assert(channelCalls(t).length === 1,
      `the Sense pill path must fetch the channels once, got ${channelCalls(t).length}`);
    assert(t.api.chatNetwork === 'mt', 'the Sense pill must also make Chat MT');
    assert(t.api.renderMessagesCalls === 1,
      `with Chat visible, renderMessages must run once after the channels arrive, got ${t.api.renderMessagesCalls}`);
  }

  // 3. A second switch while a fetch is in flight does not fetch twice.
  {
    const t = makeApp({ seed: { chatNetwork: 'mc', activeRadioId: 'r1' } });
    t.api.initChat();
    await flush();
    t.api.setChatNetwork('mt');      // starts the one fetch
    t.api.setChatNetwork('mt');      // same switch again
    t.api.switchSenseNet('mc');      // away
    t.api.switchSenseNet('mt');      // and back, still before the response
    assert(channelCalls(t).length === 1,
      `a second switch while in flight must not fetch twice, got ${channelCalls(t).length}`);
    await resolveAll(t);
    assert(tabCount(t) === CHANNELS.length, 'the in-flight response must still render the tabs');
  }

  // 4. A stale response for another radio is discarded; the new radio's wins.
  {
    const t = makeApp({ seed: { chatNetwork: 'mc', activeRadioId: 'r1' } });
    t.api.currentTab = 'chat';
    t.api.initChat();
    await flush();
    t.api.setChatNetwork('mt');
    const first = channelCalls(t);
    assert(first.length === 1 && first[0].url.includes('radio_id=r1'),
      'the first fetch must ask for radio r1');

    t.api.activeRadioId = 'r2';       // a radio change while r1 is in flight
    t.api.initChat();                 // what toggleRadioSelection does on the Chat tab
    const both = channelCalls(t);
    assert(both.length === 2 && both[1].url.includes('radio_id=r2'),
      'a radio change must fetch the new radio, not reuse the old list');

    resolveCall(first[0], [{ index: 0, name: 'Stale' }]);
    await flush();
    assert(t.api.chatChannels.length === 0,
      'a response for a radio that is no longer active must be discarded');
    assert(tabCount(t) === 0, 'a stale response must not render its tabs');

    resolveCall(both[1], [{ index: 0, name: 'Fresh' }]);
    await flush();
    assert(t.api.chatChannels.length === 1 && t.api.chatChannels[0].name === 'Fresh',
      'the active radio response must be applied');
    assert(tabCount(t) === 1 && t.els['chat-channels'].innerHTML.includes('Fresh'),
      'the active radio channels must render');
  }

  // 5. Switching from the Map/Sense pill while the Chat tab is hidden still
  //    fills chatChannels and renders the tabs.
  {
    const t = makeApp({ seed: { chatNetwork: 'mc', activeRadioId: 'r1' } });
    t.api.currentTab = 'map';
    t.api.initChat();
    await flush();
    t.api.switchSenseNet('mt');
    await resolveAll(t);
    assert(t.api.chatChannels.length === CHANNELS.length,
      'switching to MT on the Map tab must still fill chatChannels');
    assert(tabCount(t) === CHANNELS.length,
      `switching to MT on the Map tab: ${tabCount(t)} channel tabs, want ${CHANNELS.length}`);
    assert(t.api.renderMessagesCalls === 0,
      'renderMessages must wait until the Chat tab is visible');
  }

  // 6. The kept guards: a DM tab and the visible channel's unread dot survive.
  {
    const t = makeApp({ seed: { chatNetwork: 'mc', activeRadioId: 'r1' } });
    t.api.currentTab = 'chat';
    t.api.initChat();
    await flush();
    t.api.chatChannel = 'dm:!abc';
    t.api.seedUnread(0);
    t.api.setChatNetwork('mt');
    await resolveAll(t);
    assert(t.api.chatChannel === 'dm:!abc', 'a valid DM tab must be kept when the channels load');
    assert(t.api.hasUnread(0), 'loading channels must not clear the visible channel unread dot (S541)');
  }

  console.log('ok: MT chat channels load on switch to MT (Chat pill, Sense pill, Map tab), one fetch in flight, stale radio discarded');
})().catch(e => {
  console.error('FAIL: ' + (e && e.stack ? e.stack : e));
  process.exit(1);
});
