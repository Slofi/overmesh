// S543 round OM-Z — bell message alerts follow what was read in Chat, the bell's
// Clear all stays instant, and closing a DM tab never loses its history.
//
// Filip, 2026-12-15: "once I read the new MSG on the Chat page, the bell
// notification should go away.. and also, if I am on the same chat where the new
// MSG appeared, the bell notification is also not needed.."
//
// This drives the REAL functions in a fake DOM and pins:
//  - clearAllAlerts clears at once and opens NO dialog;
//  - opening an MT channel / MC DM marks only that chat's unread message alerts
//    read and updates the badge; another chat's, an old meta-less alert and a
//    non-message alert stay unread;
//  - a live message on the visible chat is logged read with badge 0; the same
//    message on a hidden chat (or hidden page) counts 1;
//  - the live dot and the bell read flag share one _chatOnScreen predicate;
//  - closing an MC DM tab keeps mcMessages, and reopening it on a new message
//    shows the whole earlier conversation (including full-key sent rows);
//  - ARMED: dropping the mark-read call FAILS "read the chat, bell still 1";
//    putting the confirm back on Clear all FAILS.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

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

function makeAlertEnv(source, opts = {}) {
  const seed = opts.alerts || [];
  const st = {
    currentTab: 'nodes', chatNetwork: 'mt', activeRadioId: 'r1', activeMcRadioId: 'mc1',
    chatChannel: 0, mcChatTab: 'chan:0', renderListCalls: 0, ...(opts.state || {}),
  };
  const store = { om_alerts: JSON.stringify(seed) };
  const ls = {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); },
    removeItem(k) { delete store[k]; },
  };
  const badge = { textContent: '', style: { display: '' } };
  const doc = {
    hidden: !!opts.hidden,
    getElementById(id) {
      if (id === 'alerts-badge') return badge;
      if (id === 'alerts-panel') return { innerHTML: '' };
      return null;
    },
  };
  const confirmCalls = [];
  const showConfirm = (...args) => { confirmCalls.push(args); };
  const code = [
    'const localStorage = __ls; const document = __doc; const showConfirm = __showConfirm; const __state = __st;',
    "const _ALERTS_KEY = 'om_alerts'; const _ALERTS_MAX = 150;",
    'function _appPrefBool() { return true; }',
    'function _clearUnreadCount(store, k) { delete store[k]; }',
    'function updateUnreadDots() {} function renderChannelTabs() {} function renderMessages() {} function _updateMtInput() {}',
    'function renderMcChatTabs() {} function renderMcMessages() {} function _updateMcInput() {}',
    'function _renderAlertsList() { __state.renderListCalls++; }',
    'let currentTab = __state.currentTab, chatNetwork = __state.chatNetwork;',
    'let activeRadioId = __state.activeRadioId, activeMcRadioId = __state.activeMcRadioId;',
    'let chatChannel = __state.chatChannel, mcChatTab = __state.mcChatTab;',
    'const unreadChannels = new Set(); const unreadChannelCounts = {};',
    'const mcUnreadTabs = new Set(); const mcUnreadCounts = {};',
    extract(source, '_alertsLoad'),
    extract(source, '_alertsSave'),
    extract(source, '_logAlert'),
    extract(source, '_alertMetaMatchesChat'),
    extract(source, '_markChatAlertsRead'),
    extract(source, '_chatOnScreen'),
    extract(source, '_alertsBadgeUpdate'),
    extract(source, 'clearAllAlerts'),
    extract(source, 'switchChatChannel'),
    extract(source, 'switchMcTab'),
    '_alertsBadgeUpdate();',
    `return {
      logAlert: _logAlert, markRead: _markChatAlertsRead, chatOnScreen: _chatOnScreen,
      clearAllAlerts, switchChatChannel, switchMcTab,
      alerts: () => JSON.parse(localStorage.getItem('om_alerts') || '[]'),
      setState(k, v) {
        if (k === 'chatChannel') chatChannel = v;
        else if (k === 'mcChatTab') mcChatTab = v;
        else if (k === 'currentTab') currentTab = v;
        else if (k === 'chatNetwork') chatNetwork = v;
        else if (k === 'activeRadioId') activeRadioId = v;
        else if (k === 'activeMcRadioId') activeMcRadioId = v;
      },
      hasUnread: k => unreadChannels.has(k),
      hasMcUnread: k => mcUnreadTabs.has(k),
    };`,
  ].join('\n');
  const api = new Function('__ls', '__doc', '__showConfirm', '__st', code)(ls, doc, showConfirm, st);
  return { api, badge, doc, st, confirmCalls };
}

// ── 1. Bell Clear all is instant and opens no dialog ─────────────────────────
{
  const env = makeAlertEnv(src, {
    alerts: [
      { id: 'a1', type: 'message', title: 'MT Public', body: 'x', ts: 1, read: false, meta: { network: 'mt', radioId: 'r1', channel: 0, fromId: null } },
      { id: 'a2', type: 'radio', title: 'MT radio connected', body: 'y', ts: 2, read: false },
    ],
  });
  assert(env.badge.textContent === '2', 'setup: two unread alerts before Clear all');
  env.api.clearAllAlerts();
  assert(env.confirmCalls.length === 0, 'clearAllAlerts must open NO confirmation dialog');
  assert(env.api.alerts().length === 0, 'clearAllAlerts clears the list at once');
  assert(env.badge.textContent === '0' && env.badge.style.display === 'none', 'clearAllAlerts clears the badge at once');
  assert(env.st.renderListCalls === 1, 'clearAllAlerts repaints the alerts list once');
}

// ARMED: putting a confirmation back on Clear all must FAIL.
function clearAllRun(source) {
  const env = makeAlertEnv(source, {
    alerts: [
      { id: 'a1', type: 'message', title: 'MT Public', body: 'x', ts: 1, read: false, meta: { network: 'mt', radioId: 'r1', channel: 0, fromId: null } },
      { id: 'a2', type: 'radio', title: 'MT radio connected', body: 'y', ts: 2, read: false },
    ],
  });
  env.api.clearAllAlerts();
  return { confirmCalls: env.confirmCalls.length, count: env.api.alerts().length, badge: env.badge.textContent };
}
{
  const good = clearAllRun(src);
  assert(good.confirmCalls === 0 && good.count === 0 && good.badge === '0', 'Clear all runs with no dialog on clean source');
  const badFn = "function clearAllAlerts() { showConfirm('Clear all alerts?', () => { _alertsSave([]); _alertsBadgeUpdate(); _renderAlertsList(); }, { title: 'Clear all alerts', verb: 'Clear', danger: true }); }";
  const badSrc = src.replace(extract(src, 'clearAllAlerts'), badFn);
  assert(badSrc !== src, 'ARM setup: clearAllAlerts not found');
  const bad = clearAllRun(badSrc);
  const err = bad.confirmCalls > 0
    ? `clear all alerts: opened a confirmation dialog (${bad.confirmCalls} call(s), ${bad.count} left)`
    : '';
  assert(/clear all alerts: opened a confirmation dialog/.test(err),
    'ARM: putting the confirm back on Clear all must FAIL (got ' + JSON.stringify(bad) + ')');
  console.log('ok: ARM — a confirm on bell Clear all FAILS');
}

// ── 2. Opening a chat marks only that chat's unread message alerts read ──────
{
  // MT channel: channel 1 on the active radio is read; another channel, the
  // same channel on another radio, an old meta-less alert and a non-message
  // alert stay unread.
  const env = makeAlertEnv(src, {
    alerts: [
      { id: 'mt-ch1', type: 'message', title: 'MT Ops', body: 'Bob<br>hi', ts: 1, read: false, meta: { network: 'mt', radioId: 'r1', channel: 1, fromId: null } },
      { id: 'mt-ch2', type: 'message', title: 'MT Local', body: 'Bob<br>yo', ts: 2, read: false, meta: { network: 'mt', radioId: 'r1', channel: 2, fromId: null } },
      { id: 'mt-r2', type: 'message', title: 'MT Ops', body: 'Bob<br>other radio', ts: 3, read: false, meta: { network: 'mt', radioId: 'r2', channel: 1, fromId: null } },
      { id: 'old', type: 'message', title: 'MT old', body: 'no meta', ts: 4, read: false },
      { id: 'node-new', type: 'node-new', title: 'MT node seen', body: 'n', ts: 5, read: false, meta: { network: 'mt', radioId: 'r1', channel: 1, nodeType: 'mt' } },
    ],
    state: { currentTab: 'chat', chatNetwork: 'mt', activeRadioId: 'r1', chatChannel: 0 },
  });
  env.api.switchChatChannel(1);
  const byId = Object.fromEntries(env.api.alerts().map(a => [a.id, a]));
  assert(byId['mt-ch1'].read === true, 'opening MT channel 1 reads its message alert');
  assert(byId['mt-ch2'].read === false, 'a different MT channel alert stays unread');
  assert(byId['mt-r2'].read === false, 'the same channel on another radio stays unread');
  assert(byId['old'].read === false, 'an old alert without meta stays as it was');
  assert(byId['node-new'].read === false, 'a non-message alert is untouched');
  assert(env.badge.textContent === '4' && env.badge.style.display === 'inline-flex',
    'badge counts the 4 remaining unread alerts (got ' + env.badge.textContent + ')');
  console.log('ok: opening an MT channel reads that channel\'s message alerts only');
}
{
  // MC DM: opening the DM tab reads its DM alert; another channel and another
  // DM stay unread.
  const env = makeAlertEnv(src, {
    alerts: [
      { id: 'mc-dm-target', type: 'message', title: 'MC DM', body: 'Bob<br>hi', ts: 1, read: false, meta: { network: 'mc', radioId: 'mc1', fromId: 'abcdef1234567890', channel: 0, subtype: 'dm' } },
      { id: 'mc-chan-0', type: 'message', title: 'MC Public', body: 'Chan<br>hello', ts: 2, read: false, meta: { network: 'mc', radioId: 'mc1', fromId: null, channel: 0, subtype: 'channel' } },
      { id: 'mc-dm-other', type: 'message', title: 'MC DM', body: 'Eve<br>hey', ts: 3, read: false, meta: { network: 'mc', radioId: 'mc1', fromId: '9999999999999999', channel: 0, subtype: 'dm' } },
    ],
    state: { currentTab: 'chat', chatNetwork: 'mc', activeMcRadioId: 'mc1', mcChatTab: 'chan:0' },
  });
  env.api.switchMcTab('dm:abcdef123456');
  const byId = Object.fromEntries(env.api.alerts().map(a => [a.id, a]));
  assert(byId['mc-dm-target'].read === true, 'opening an MC DM reads its DM alert');
  assert(byId['mc-chan-0'].read === false, 'another MC chat alert stays unread');
  assert(byId['mc-dm-other'].read === false, 'another MC DM alert stays unread');
  assert(env.badge.textContent === '2', 'badge counts the 2 remaining MC alerts (got ' + env.badge.textContent + ')');
  console.log('ok: opening an MC DM reads that DM\'s message alerts only');
}
{
  // MC channel: same identity rule for `chan:N`.
  const env = makeAlertEnv(src, {
    alerts: [
      { id: 'mc-ch1', type: 'message', title: 'MC Ops', body: 'x', ts: 1, read: false, meta: { network: 'mc', radioId: 'mc1', fromId: null, channel: 1, subtype: 'channel' } },
      { id: 'mc-ch2', type: 'message', title: 'MC Local', body: 'y', ts: 2, read: false, meta: { network: 'mc', radioId: 'mc1', fromId: null, channel: 2, subtype: 'channel' } },
    ],
    state: { currentTab: 'chat', chatNetwork: 'mc', activeMcRadioId: 'mc1', mcChatTab: 'chan:0' },
  });
  env.api.switchMcTab('chan:1');
  const byId = Object.fromEntries(env.api.alerts().map(a => [a.id, a]));
  assert(byId['mc-ch1'].read === true && byId['mc-ch2'].read === false,
    'opening MC channel 1 reads only channel 1 alerts; channel 2 stays unread');
}

// ARMED: dropping the mark-read call from switchChatChannel must FAIL with
// "read the chat, bell still 1".
function markReadRun(source) {
  const env = makeAlertEnv(source, {
    alerts: [
      { id: 'mt-ch1', type: 'message', title: 'MT Ops', body: 'Bob<br>hi', ts: 1, read: false, meta: { network: 'mt', radioId: 'r1', channel: 1, fromId: null } },
    ],
    state: { currentTab: 'chat', chatNetwork: 'mt', activeRadioId: 'r1', chatChannel: 0 },
  });
  env.api.switchChatChannel(1);
  const a = env.api.alerts()[0];
  return { read: !!(a && a.read), badge: env.badge.textContent, count: env.api.alerts().filter(x => !x.read).length };
}
{
  const good = markReadRun(src);
  assert(good.read && good.badge === '0' && good.count === 0,
    'reading the chat clears its alert and badge' + (good.badge !== '0' ? ` — read the chat, bell still ${good.count || good.badge}` : ''));
  const fn = extract(src, 'switchChatChannel');
  const badFn = fn.replace("    _markChatAlertsRead('mt', activeRadioId, idx);\n", '');
  assert(badFn !== fn, 'ARM setup: mark-read call not found in switchChatChannel');
  const badSrc = src.replace(fn, badFn);
  let failed = '';
  try {
    const bad = markReadRun(badSrc);
    if (!(bad.read && bad.badge === '0')) failed = `read the chat, bell still ${bad.count || bad.badge}`;
  } catch (e) { failed = e.message; }
  assert(/read the chat, bell still 1/.test(failed),
    'ARM: dropping the mark-read call must FAIL "read the chat, bell still 1", got: ' + JSON.stringify(failed));
  console.log('ok: ARM — dropping the mark-read call FAILS: ' + failed);
}

// ── 3. A live message on the visible chat is logged read (badge 0) ───────────
{
  const meta = { network: 'mt', radioId: 'r1', channel: 1, fromId: null };
  const env = makeAlertEnv(src, {
    state: { currentTab: 'chat', chatNetwork: 'mt', activeRadioId: 'r1', chatChannel: 1 },
  });
  const shown = env.api.chatOnScreen('mt', 'r1', 1);
  assert(shown === true, 'the visible MT chat reports on screen');
  env.api.logAlert('message', 'MT Ops', 'Bob<br>hi', meta, shown);
  const a = env.api.alerts()[0];
  assert(a && a.read === true, 'a message on the visible chat is logged read:true (kept in history)');
  assert(env.badge.textContent === '0' && env.badge.style.display === 'none',
    'the badge stays 0 for a visible-chat message (got ' + env.badge.textContent + ')');

  // Same message, another chat -> unread and counted.
  env.api.setState('chatChannel', 2);
  const hidden = env.api.chatOnScreen('mt', 'r1', 1);
  assert(hidden === false, 'a different channel is not the visible chat');
  env.api.logAlert('message', 'MT Ops', 'Bob<br>hi', meta, hidden);
  const list = env.api.alerts();
  assert(list[0].read === false, 'the same message on a hidden chat is logged unread');
  assert(env.badge.textContent === '1' && env.badge.style.display === 'inline-flex',
    'the same message on a hidden chat counts 1 (got ' + env.badge.textContent + ')');

  // Hidden page on the same chat -> still counted (not visible to the reader).
  const env2 = makeAlertEnv(src, {
    state: { currentTab: 'chat', chatNetwork: 'mt', activeRadioId: 'r1', chatChannel: 1 },
    hidden: true,
  });
  const onHiddenPage = env2.api.chatOnScreen('mt', 'r1', 1);
  assert(onHiddenPage === false, 'a hidden page does not count as shown');
  env2.api.logAlert('message', 'MT Ops', 'Bob<br>hi', meta, onHiddenPage);
  const a2 = env2.api.alerts()[0];
  assert(a2.read === false && env2.badge.textContent === '1',
    'a message arriving while the page is hidden counts 1');

  // MC equivalents: network + radio + tab all take part in the identity.
  const env3 = makeAlertEnv(src, {
    state: { currentTab: 'chat', chatNetwork: 'mc', activeMcRadioId: 'mc1', mcChatTab: 'chan:1' },
  });
  assert(env3.api.chatOnScreen('mc', 'mc1', 'chan:1') === true, 'visible MC channel on screen');
  assert(env3.api.chatOnScreen('mc', 'mc2', 'chan:1') === false, 'another MC radio is not on screen');
  assert(env3.api.chatOnScreen('mc', 'mc1', 'chan:2') === false, 'another MC tab is not on screen');
  assert(env3.api.chatOnScreen('mt', 'mc1', 'chan:1') === false, 'the other network is not on screen');
}

// Live handlers must use the same shared predicate for the dot and the bell.
{
  const mtStart = src.indexOf("if (data.type === 'mt_channel_history_cleared')");
  const mtEnd = src.indexOf('function saveClosedDmTabs()', mtStart);
  assert(mtStart > 0 && mtEnd > mtStart, 'MT live message handler block found');
  const mtLive = src.slice(mtStart, mtEnd);
  assert(/if \(!_chatOnScreen\('mt', data\.radio_id, msgCh\)\)/.test(mtLive),
    'MT live unread dot uses the shared _chatOnScreen predicate');
  assert(/const _mtShown = _chatOnScreen\('mt', data\.radio_id, msgCh\);/.test(mtLive),
    'MT live bell read flag uses the shared _chatOnScreen predicate');
  assert(/_logAlert\('message', title, _p\.html, \{[\s\S]*?\}, _mtShown\);/.test(mtLive),
    'MT live message alert is logged with the shown read flag');

  const mcStart = src.indexOf("if (data.type === 'mc_message')");
  const mcEnd = src.indexOf("if (data.type === 'mc_status_response')", mcStart);
  assert(mcStart > 0 && mcEnd > mcStart, 'MC live message handler block found');
  const mcLive = src.slice(mcStart, mcEnd);
  assert(/const _mcShown = _chatOnScreen\('mc', data\.radio_id, msgTab\);/.test(mcLive),
    'MC live bell read flag uses the shared _chatOnScreen predicate');
  assert(/if \(msgTab && !_mcShown\)/.test(mcLive),
    'MC live unread dot uses the same shown decision');
  assert(/_logAlert\('message', title, _p\.html, \{[^\n]*\}, _mcShown\);/.test(mcLive),
    'MC live message alert is logged with the shown read flag');

  assert(/_markChatAlertsRead\('mt', activeRadioId, idx\);/.test(extract(src, 'switchChatChannel')),
    'switchChatChannel marks that chat\'s message alerts read');
  assert(/_markChatAlertsRead\('mc', activeMcRadioId, tab\);/.test(extract(src, 'switchMcTab')),
    'switchMcTab marks that chat\'s message alerts read');
}

// ── 4. Closed MC DM keeps its history and shows it again when reopened ───────
{
  const container = { innerHTML: '' };
  const doc = { hidden: false, getElementById: id => (id === 'mc-chat-messages' ? container : null) };
  const store = { mcChatTab: 'dm:abcdef123456' };
  const ls = {
    getItem: k => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
  };
  const confirmCalls = [];
  const showConfirm = (...args) => { confirmCalls.push(args); };
  const code = [
    'const document = __doc; const localStorage = __ls; const showConfirm = __showConfirm;',
    'let mcMessages = [',
    "  { id: 'old1', radio_id: 'mc1', subtype: 'dm', from_id: 'abcdef123456', channel: 0, text: 'earlier one', ts: 100 },",
    "  { id: 'old2', radio_id: 'mc1', subtype: 'dm', from_id: 'me', to_id: 'abcdef1234567890', channel: 0, text: 'earlier mine', ts: 110, sent: true },",
    "  { id: 'other', radio_id: 'mc1', subtype: 'dm', from_id: 'ffffffffffff', channel: 0, text: 'other contact', ts: 105 }",
    '];',
    "const mcDmContacts = { abcdef123456: 'Bob' };",
    'let closedMcDmTabs = new Set();',
    "const mcUnreadTabs = new Set(['dm:abcdef123456']); const mcUnreadCounts = { 'dm:abcdef123456': 1 };",
    "let mcChatTab = 'dm:abcdef123456'; const activeMcRadioId = 'mc1';",
    "let currentTab = 'chat'; let chatNetwork = 'mc';",
    "const mcKnownChannels = { 0: 'Public' }; const mcLastStatus = {}; let _mcChatRouteByKey = {};",
    'function saveMcClosedDmTabs() {} function _clearUnreadCount(s, k) { delete s[k]; }',
    'function updateUnreadDots() {} function renderMcChatTabs() {} function _updateMcInput() {}',
    'function _markChatAlertsRead() {} function _chatScrollPlan() {} function _chatScrollApply() {}',
    'function _mcSenderInfo(m) { return { name: m.from_id === "me" ? "Me" : "Bob", contact: null }; }',
    'function mcContactNameHtml(c, n) { return String(n); } function _mcFormatMessageBody(s) { return String(s); }',
    'function _formatAppDayDivider() { return "day"; } function _formatAppDate() { return "date"; } function _formatAppTime() { return "time"; }',
    'function _omLogShareDisplay() { return null; } function _mcChatRouteMeta() { return null; }',
    'function _mcMessageHashByteMeta() { return null; } function _mcAltPathMeta() { return null; } function _mcRxConfidenceMeta() { return null; }',
    'function _mcChatRouteKey() { return "k"; } function _hopHoverTitle() { return ""; }',
    'function _mcMsgText(m) { return m.text; }',
    'function escHtml(s) { return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }',
    'function jsSafe(s) { return String(s == null ? "" : s); }',
    extract(src, '_mcMessagesForChatTab'),
    extract(src, 'renderMcMessages'),
    extract(src, 'closeMcDmTab'),
    extract(src, 'switchMcTab'),
    `return {
      closeMcDmTab, switchMcTab, renderMcMessages,
      msgs: () => mcMessages,
      closed: () => [...closedMcDmTabs],
      contacts: () => mcDmContacts,
      newMessageAndReopen() {
        closedMcDmTabs.delete('abcdef123456');
        mcDmContacts['abcdef123456'] = 'Bob';
        mcMessages.push({ id: 'new1', radio_id: 'mc1', subtype: 'dm', from_id: 'abcdef123456', channel: 0, text: 'the new message', ts: 200 });
      },
    };`,
  ].join('\n');
  const api = new Function('__doc', '__ls', '__showConfirm', code)(doc, ls, showConfirm);

  // Before closing, the whole DM conversation renders (old prefix row + old
  // full-key sent row), and no other contact leaks into the tab.
  api.renderMcMessages();
  assert(/earlier one/.test(container.innerHTML), 'setup: old received DM row renders');
  assert(/earlier mine/.test(container.innerHTML), 'setup: old full-key sent DM row renders in the same tab');
  assert(!/other contact/.test(container.innerHTML), 'setup: another contact\'s DM is not in this tab');

  api.closeMcDmTab('abcdef123456', { stopPropagation() {} });
  assert(confirmCalls.length === 1, 'MC DM close asks THE dialog once');
  assert(confirmCalls[0][2] && confirmCalls[0][2].title === 'Close DM', 'MC DM close dialog title');
  confirmCalls[0][1]();   // OK
  assert(api.closed().includes('abcdef123456'), 'OK records the closed MC DM tab');
  assert(!Object.prototype.hasOwnProperty.call(api.contacts(), 'abcdef123456'), 'OK removes the MC tab entry');
  assert(api.msgs().length === 3, 'closing the MC DM tab deletes no messages from mcMessages');

  // The contact writes again: the tab reopens and must show the WHOLE history.
  api.newMessageAndReopen();
  api.switchMcTab('dm:abcdef123456');
  assert(/earlier one/.test(container.innerHTML), 'reopened MC DM shows the earlier received message');
  assert(/earlier mine/.test(container.innerHTML), 'reopened MC DM shows the earlier sent message');
  assert(/the new message/.test(container.innerHTML), 'reopened MC DM shows the new message');
  assert(!/other contact/.test(container.innerHTML), 'reopened MC DM still shows only this conversation');
  assert(api.msgs().length === 4, 'all messages (old + other + new) stayed in state through close/reopen');
  console.log('ok: closed MC DM keeps its messages and shows the whole conversation when reopened');
}

console.log('ok: S543 OM-Z — bell follows Chat read state, Clear all instant, DM close keeps messages, arms');
