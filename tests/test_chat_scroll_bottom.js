// S529: a chat always OPENS at the bottom (newest), while a reader who is
// scrolled up in the SAME visible chat stays put when a live message arrives.
//
// Real functions from app.js against fake message lists: the shared scroll
// helper, renderMcMessages, renderMessages, appendMessage, renderMapDM and
// jumpToMcChat. The old code had no helper and measured the PREVIOUS chat's
// scroll before replacing the content, so this file fails on it.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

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

const HELPERS = ['_chatListVisible', '_chatScrollBottomNow', '_chatScrollPlan', '_chatScrollApply'];

// A fake scrollable message list. Visible lists have height and client rects;
// a hidden list (another page, hidden MT/MC pane) has neither, exactly what
// makes scrollTop do nothing in a real browser.
function makeList(id, opts = {}) {
  const contentHeight = opts.contentHeight || 1000;
  const el = {
    id,
    visible: opts.visible !== false,
    scrollTop: opts.scrollTop || 0,
    _scrollHeight: contentHeight,
    _html: '',
    children: [],
    get clientHeight() { return this.visible ? (opts.clientHeight || 100) : 0; },
    get scrollHeight() { return this._scrollHeight; },
    set scrollHeight(v) { this._scrollHeight = v; },
    get innerHTML() { return this._html; },
    set innerHTML(v) {
      this._html = v;
      // Real innerHTML creates children; the old code used children.length to
      // decide "first render", so keep that observable in the fake too.
      this.children = v ? [{}, {}] : [];
      this._scrollHeight = v ? contentHeight : 0;
    },
    getClientRects() { return this.visible ? [{}] : []; },
    appendChild(node) {
      this.children.push(node);
      this._scrollHeight += (node && node.height) || 0;
      return node;
    },
    querySelector() { return null; },
  };
  return el;
}

// ── the shared helper, driven directly ─────────────────────────────────────
function makeScroll() {
  const raf = [];
  const code = [
    'const _chatScrollState = Object.create(null);',
    ...HELPERS.map(n => extract(n)),
    'return { plan: _chatScrollPlan, apply: _chatScrollApply };',
  ].join('\n');
  const api = new Function('requestAnimationFrame', code)(fn => raf.push(fn));
  return { ...api, raf };
}

{
  const s = makeScroll();
  const el = makeList('list');

  // First render: bottom.
  assert(s.plan(el, 'A') === true, 'the first render must plan a bottom landing');
  s.apply(el, 'A');
  assert(el.scrollTop === 1000, 'the first render must land at the bottom');

  // A different chat key (tab/channel/DM/radio): bottom even when the PREVIOUS
  // chat was scrolled up. This is the bug the old code had.
  el.scrollTop = 0;
  el.scrollHeight = 1200;
  assert(s.plan(el, 'B') === true, 'a changed chat key must plan a bottom landing');
  s.apply(el, 'B');
  assert(el.scrollTop === 1200, 'a changed chat key must land at the bottom, not inherit the old scroll');

  // Same visible chat, reader scrolled up: a live message must not yank them down.
  el.scrollTop = 200;
  el.scrollHeight = 1200;
  assert(s.plan(el, 'B') === false, 'a scrolled-up reader in the same chat must keep their place');
  s.apply(el, 'B');
  assert(el.scrollTop === 200, 'a scrolled-up reader must stay put');

  // Same visible chat, already at the bottom: follow the live message.
  el.scrollTop = 1100;
  assert(s.plan(el, 'B') === true, 'a reader already at the bottom must follow the newest message');
  s.apply(el, 'B');
  assert(el.scrollTop === 1200, 'an at-bottom reader must follow the newest message');

  // Showing the same chat again (page show / network switch) forces bottom.
  el.scrollTop = 0;
  s.apply(el, 'B', { force: true });
  assert(el.scrollTop === 1200, 'showing the chat again must land at the bottom');

  // A render while hidden: the landing is remembered, not lost on a 0-height
  // element, and is applied once the list has layout.
  const hidden = makeList('hidden', { visible: false });
  assert(s.plan(hidden, 'C') === true, 'a hidden first render must plan a bottom landing');
  s.apply(hidden, 'C');
  assert(hidden.scrollTop === 0, 'a hidden list cannot scroll yet');
  hidden.visible = true;
  s.apply(hidden, 'C');
  assert(hidden.scrollTop === hidden.scrollHeight,
    'the pending landing must be applied when the list becomes visible');

  // The deferred rAF also re-pins after later layout changes.
  const rafList = makeList('raf');
  s.plan(rafList, 'D');
  s.apply(rafList, 'D');
  rafList.scrollHeight = 1500;
  s.raf.splice(0).forEach(fn => fn());
  assert(rafList.scrollTop === 1500, 'the deferred rAF must re-pin after a layout adjustment');
}

// ── real renderMcMessages against fake state ───────────────────────────────
function makeMc() {
  const list = makeList('mc-chat-messages', { contentHeight: 1000 });
  const document = { getElementById: id => (id === 'mc-chat-messages' ? list : null) };
  const code = [
    'const _chatScrollState = Object.create(null);',
    'let mcMessages = [], activeMcRadioId = "r1", mcChatTab = "chan:0";',
    'let _mcChatRouteByKey = {}; const mcLastStatus = {};',
    'function renderMcChatTabs() {} function _updateMcInput() {}',
    'function escHtml(s) { return String(s); } function jsSafe(s) { return String(s); }',
    'function _formatAppDayDivider() { return "day"; }',
    'function _formatAppDate() { return "date"; } function _formatAppTime() { return "time"; }',
    'function _omLogShareDisplay() { return null; } function _mcFormatMessageBody(s) { return String(s); }',
    'function _mcChatRouteKey() { return ""; }',
    'function _mcSenderInfo() { return { name: "sender", contact: null }; }',
    'function mcContactNameHtml(c, n) { return n; } function _mcMsgText(m) { return m.text; }',
    'function replyToMc() {} function _mcChatRouteMeta() { return null; }',
    'function _mcChatHopModel() {} function _hopHoverTitle() { return ""; } function openMcHopPopover() {}',
    'function _mcMessageHashByteMeta() { return null; } function _mcAltPathMeta() { return null; }',
    'function _mcRxConfidenceMeta() { return null; }',
    ...HELPERS.map(n => extract(n)),
    extract('_mcMessagesForChatTab'),
    extract('renderMcMessages'),
    'return { render: renderMcMessages,',
    '  show: key => _chatScrollApply(document.getElementById("mc-chat-messages"), key, { force: true }),',
    '  setMsgs: v => { mcMessages = v; }, setTab: v => { mcChatTab = v; }, setRadio: v => { activeMcRadioId = v; } };',
  ].join('\n');
  const api = new Function('document', 'requestAnimationFrame', code)(document, () => {});
  return { list, api };
}

// The stored bot-reply shape S529 made the one truth: a normal channel row
// with an id, not the old client-made subtype:'system' twin.
const mcMsg = (radio, channel, text, ts) => ({
  id: `mc-${radio}-${channel}-${ts}`, ts, radio_id: radio, subtype: 'channel',
  from_id: 'bot', from_name: 'Bot', channel, text, sent: true,
});

{
  const t = makeMc();
  t.api.setMsgs([mcMsg('r1', 0, 'one', 1), mcMsg('r1', 0, 'two', 2)]);
  t.api.render();
  assert(t.list.scrollTop === t.list.scrollHeight, 'MC: first render lands at the bottom');

  // Same visible chat, reader scrolled up: a full re-render stays put.
  t.list.scrollTop = 0;
  t.api.render();
  assert(t.list.scrollTop === 0, 'MC: a scrolled-up reader in the same chat stays put');

  // Tab switch: the new chat lands at the bottom even though the previous one
  // was scrolled up. The old code measured the previous chat's scroll here.
  t.list.scrollTop = 0;
  t.api.setTab('chan:1');
  t.api.setMsgs([mcMsg('r1', 1, 'other tab', 3)]);
  t.api.render();
  assert(t.list.scrollTop === t.list.scrollHeight,
    'MC: a tab/channel switch lands at the bottom, not the previous chat top');

  // Radio switch is another new chat key.
  t.list.scrollTop = 0;
  t.api.setRadio('r2');
  t.api.setMsgs([mcMsg('r2', 1, 'other radio', 4)]);
  t.api.render();
  assert(t.list.scrollTop === t.list.scrollHeight, 'MC: a radio switch lands at the bottom');

  // A render while the Chat page is hidden must not lose the landing.
  t.list.visible = false;
  t.list.scrollTop = 0;
  t.api.setTab('chan:2');
  t.api.setMsgs([mcMsg('r2', 2, 'arrived while another page was open', 5)]);
  t.api.render();
  assert(t.list.scrollTop === 0, 'MC: a hidden render cannot scroll yet');
  t.list.visible = true;
  t.api.show('mc|r2|chan:2');
  assert(t.list.scrollTop === t.list.scrollHeight,
    'MC: showing the Chat page applies the pending bottom landing');
}

// ── real MT renderMessages + appendMessage ─────────────────────────────────
function makeMt() {
  const list = makeList('chat-messages', { contentHeight: 1000 });
  const document = {
    getElementById: id => (id === 'chat-messages' ? list : null),
    createElement: () => ({ className: '', innerHTML: '', children: [], appendChild(n) { this.children.push(n); } }),
  };
  const code = [
    'const _chatScrollState = Object.create(null);',
    'let chatMsgs = [], activeRadioId = "r1", chatChannel = 0;',
    'function getActiveChatMsgs() { return chatMsgs; }',
    'function buildMsgEl(m) { return { height: 100, m }; }',
    'function _formatAppDayDivider() { return "day"; }',
    ...HELPERS.map(n => extract(n)),
    extract('renderMessages'), extract('appendMessage'),
    'return { render: renderMessages, append: appendMessage,',
    '  show: key => _chatScrollApply(document.getElementById("chat-messages"), key, { force: true }),',
    '  setMsgs: v => { chatMsgs = v; }, setChannel: v => { chatChannel = v; }, setRadio: v => { activeRadioId = v; } };',
  ].join('\n');
  const api = new Function('document', 'requestAnimationFrame', code)(document, () => {});
  return { list, api };
}

const mtMsg = (channel, text, ts) => ({ channel, text, ts, id: text, from_name: 'A' });

{
  const t = makeMt();
  t.api.setMsgs([1, 2, 3, 4, 5].map((n, i) => mtMsg(0, 'm' + n, i + 1)));
  t.api.render();
  assert(t.list.scrollTop === t.list.scrollHeight, 'MT: first render lands at the bottom');

  t.list.scrollTop = 0;
  t.api.render();
  assert(t.list.scrollTop === 0, 'MT: a scrolled-up reader in the same chat stays put');

  t.list.scrollTop = 0;
  t.api.setChannel(1);
  t.api.setMsgs([6, 7, 8, 9, 10].map((n, i) => mtMsg(1, 'n' + n, i + 6)));
  t.api.render();
  assert(t.list.scrollTop === t.list.scrollHeight, 'MT: a channel/DM switch lands at the bottom');

  // Live append: scrolled-up reader stays put, at-bottom reader follows.
  t.list.scrollTop = 0;
  t.api.append(mtMsg(1, 'live-up', 20));
  assert(t.list.scrollTop === 0, 'MT append: a scrolled-up reader stays put');

  t.list.scrollTop = t.list.scrollHeight - t.list.clientHeight;
  t.api.append(mtMsg(1, 'live-bottom', 21));
  assert(t.list.scrollTop === t.list.scrollHeight, 'MT append: an at-bottom reader follows the newest');

  // Hidden append marks a pending landing for the page show.
  t.list.visible = false;
  t.list.scrollTop = 0;
  t.api.append(mtMsg(1, 'while-hidden', 22));
  t.list.visible = true;
  t.api.show('mt|r1|1');
  assert(t.list.scrollTop === t.list.scrollHeight, 'MT: a hidden append lands at the bottom when shown');
}

// ── real map DM renderer ───────────────────────────────────────────────────
function makeMapDm() {
  const list = makeList('map-dm-msgs', { contentHeight: 900 });
  const document = { getElementById: id => (id === 'map-dm-msgs' ? list : null) };
  const code = [
    'const _chatScrollState = Object.create(null);',
    'let mapDmContactId = "a", chatMsgs = [];',
    'function getActiveChatMsgs() { return chatMsgs; }',
    'function _formatAppTime() { return "time"; }',
    'function escHtml(s) { return String(s); } function jsSafe(s) { return String(s); }',
    'function renderChatText(text) { return escHtml(text); }',
    ...HELPERS.map(n => extract(n)),
    extract('renderMapDM'),
    'return { render: renderMapDM,',
    '  show: key => _chatScrollApply(document.getElementById("map-dm-msgs"), key, { force: true }),',
    '  setContact: v => { mapDmContactId = v; }, setMsgs: v => { chatMsgs = v; } };',
  ].join('\n');
  const api = new Function('document', 'requestAnimationFrame', code)(document, () => {});
  return { list, api };
}

const dm = (from, text, ts) => ({ is_dm: true, sent: false, from_id: from, from_name: from, text, ts });

{
  const t = makeMapDm();
  t.api.setMsgs([dm('a', 'one', 1), dm('a', 'two', 2)]);
  t.api.render();
  assert(t.list.scrollTop === t.list.scrollHeight, 'map DM: first render lands at the bottom');

  t.list.scrollTop = 0;
  t.api.render();
  assert(t.list.scrollTop === 0, 'map DM: a scrolled-up reader stays put');

  t.list.scrollTop = 0;
  t.api.setContact('b');
  t.api.setMsgs([dm('b', 'other contact', 3)]);
  t.api.render();
  assert(t.list.scrollTop === t.list.scrollHeight, 'map DM: a contact switch lands at the bottom');

  t.list.visible = false;
  t.list.scrollTop = 0;
  t.api.setContact('c');
  t.api.setMsgs([dm('c', 'while map hidden', 4)]);
  t.api.render();
  t.list.visible = true;
  t.api.show('mapdm|c');
  assert(t.list.scrollTop === t.list.scrollHeight, 'map DM: showing the map applies the pending landing');
}

// ── jumpToMcChat keeps the named message, not the bottom ───────────────────
{
  const row = {
    offsetTop: 400, offsetHeight: 40,
    getAttribute: name => (name === 'data-msg-ts' ? '123' : 'a'),
  };
  const c = {
    scrollHeight: 1000, clientHeight: 100, offsetTop: 0, scrollTop: 999,
    querySelectorAll: () => [row],
  };
  const document = { getElementById: () => c };
  const jump = new Function(
    'setChatNetwork', 'switchTab', 'switchMcTab', 'document', 'setTimeout',
    extract('jumpToMcChat') + '\nreturn jumpToMcChat;'
  )(() => {}, () => {}, () => {}, document, fn => fn());
  jump(123, 'r1', 0, 'a');
  assert(c.scrollTop === 370,
    'jumpToMcChat must scroll to the named row, not blindly to the bottom (got ' + c.scrollTop + ')');

  const missing = {
    scrollHeight: 1000, clientHeight: 100, offsetTop: 0, scrollTop: 0,
    querySelectorAll: () => [],
  };
  const jump2 = new Function(
    'setChatNetwork', 'switchTab', 'switchMcTab', 'document', 'setTimeout',
    extract('jumpToMcChat') + '\nreturn jumpToMcChat;'
  )(() => {}, () => {}, () => {}, { getElementById: () => missing }, fn => fn());
  jump2(123, 'r1', 0, 'a');
  assert(missing.scrollTop === 1000,
    'jumpToMcChat falls back to the newest only when the named row is not stored');
}

// The renderer must expose the jump targets and the page-show path must flush
// the pending landing. These source checks catch a later refactor that drops
// either half of the wiring.
assert(/const rowMeta = `data-msg-ts=/.test(extract('renderMcMessages')),
  'MC message rows must carry data-msg-ts/data-from-id for an exact jump');
assert(/if \(name === 'chat'\)[\s\S]{0,600}_chatScrollApply\(document\.getElementById\('chat-messages'\)/
  .test(extract('switchTab')), 'switchTab(chat) must flush the pending bottom landing');
assert(/_chatScrollApply\(document\.getElementById\('mc-chat-messages'\)/
  .test(extract('setChatNetwork')), 'showing the MC pane must land at the bottom');

console.log('ok: every chat opens at the bottom; a scrolled-up reader stays put; jump keeps its row');
