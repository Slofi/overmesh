// S529: one MC bot reply must be ONE chat row.
//
// The server's stored row is the truth. A live browser receives it as a normal
// 'mc_message' with its archive id, and _mcAddBotReplyLogEntry only feeds the
// Sense/activity log. This drives the real loader, merge and tab-filter code
// against a live event and an archive fetch in both orders.
//
// Armed against main 1c789f4: save_mc_message returned no id, the browser made
// its own subtype:'system' bot row, and that row matched the chat filters.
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

// ── The real localStorage loader, including the S529 stale-row drop ─────────
const loadMatch = src.match(/let mcMessages = \(\(\) => \{[\s\S]*?\n  \}\)\(\);/);
assert(loadMatch, 'the mcMessages localStorage loader must exist');
const loadMcMessages = new Function('localStorage', `${loadMatch[0]}\nreturn mcMessages;`);

function loadFrom(saved) {
  return loadMcMessages({ getItem: () => JSON.stringify(saved) });
}

const oldClientRow = {
  network: 'mc', subtype: 'system', from_id: 'bot', radio_id: 'mc1',
  channel: 2, to_id: null, to_name: '?', text: '[OM Bot] PONG', ts: 999, sent: true,
};
const storedChannel = {
  type: 'mc_message', network: 'mc', id: 'mc-chan-1', radio_id: 'mc1', radio_name: 'MC1',
  subtype: 'channel', channel: 2, from_id: 'bot', from_name: 'Bot',
  text: '[OM Bot] PONG', ts: 1000, sent: true, status: 'delivered',
};
const noteRow = {
  network: 'mc', subtype: 'system', from_id: 'node', radio_id: 'mc1',
  channel: 2, text: 'node joined', ts: 998,
};

{
  const got = loadFrom([oldClientRow, storedChannel, noteRow]);
  assert(got.length === 2, `localStorage load got ${got.length} rows, want 2 (stale bot system row dropped)`);
  assert(!got.some(m => m.subtype === 'system' && m.from_id === 'bot'),
         'the old client-made system/bot row must not be loaded');
  assert(got.some(m => m.id === storedChannel.id), 'the stored bot reply must survive the load');
}

// ── The real merge and tab filter ───────────────────────────────────────────
const keySrc = extract('_mcMessageKey');
const keyFn = new Function(`${keySrc}\nreturn _mcMessageKey;`)();
const mergeSrc = extract('_mcMergeMessages');
const tabSrc = extract('_mcMessagesForChatTab');
const forChatTab = new Function(`${tabSrc}\nreturn _mcMessagesForChatTab;`)();

function makeMerge(initial) {
  const code = [
    'let mcMessages = initial.slice();',
    'const _mcNotifiedMsgKeys = new Set();',
    'function _mcMarkCatchUpUnread() {}',
    'function updateUnreadDots() {}',
    'function _mcRebuildMessageTabs() {}',
    'function _saveMcMessages() {}',
    'function _omLogShareProcessMessages() {}',
    'function renderMcMessages() {}',
    // S541: the first-load record. None here, so it counts nothing, as before.
    'const _mcArchiveMerged = new Set();',
    'function _chatSeenFloor() { return Infinity; }',
    'function _chatSeenNote() {}',
    "const currentTab = 'nodes'; const chatNetwork = 'mt';",
    mergeSrc,
    'return { merge: _mcMergeMessages, list: () => mcMessages };',
  ].join('\n');
  return new Function('initial', '_mcMessageKey', code)(initial, keyFn);
}

function countAfter(order, liveRow, archiveRow, tab) {
  const m = makeMerge([]);
  for (const kind of order) m.merge([kind === 'live' ? liveRow : archiveRow], { silent: true });
  return forChatTab(m.list(), tab).length;
}

for (const order of [['live', 'archive'], ['archive', 'live']]) {
  const got = countAfter(order, storedChannel, { ...storedChannel }, 'chan:2');
  assert(got === 1, `channel ${order.join(' then ')}: got ${got} chat rows, want 1`);
}

const storedDm = {
  type: 'mc_message', network: 'mc', id: 'mc-dm-1', radio_id: 'mc1', radio_name: 'MC1',
  subtype: 'dm', channel: 0, from_id: 'bot', from_name: 'Bot',
  to_id: 'abcd1234', to_name: 'EDC-3', text: 'ack', ts: 1001, sent: true, status: 'delivered',
};
for (const order of [['live', 'archive'], ['archive', 'live']]) {
  const got = countAfter(order, storedDm, { ...storedDm }, 'dm:abcd1234');
  assert(got === 1, `DM ${order.join(' then ')}: got ${got} chat rows, want 1`);
}

// The old system/bot row can never be selected, even if some other path put it
// back into memory: only stored channel/dm rows and non-bot system notes match.
{
  const got = forChatTab([storedChannel, oldClientRow], 'chan:2').length;
  assert(got === 1, `chan filter got ${got} rows with a stale system/bot row, want 1`);
  const gotDm = forChatTab([storedDm, { ...oldClientRow, to_id: 'abcd1234', to_name: 'EDC-3' }], 'dm:abcd1234').length;
  assert(gotDm === 1, `dm filter got ${gotDm} rows with a stale system/bot row, want 1`);
}

// ── The activity event no longer makes its own chat row ─────────────────────
const addSrc = extract('_mcAddBotReplyLogEntry');
assert(!/mcMessages\.push/.test(addSrc),
       'the mc_bot_reply activity event must not push a chat row');
assert(!/renderMcMessages\(\)/.test(addSrc) && !/_saveMcMessages\(\)/.test(addSrc),
       'the mc_bot_reply activity event must not save/render chat rows');

const makeBotLog = new Function('initial', [
  'let mcMessages = initial.slice();',
  'const _mcSenseLogEntries = [];',
  'let _mcLogPinnedIdx = null;',
  'const localStorage = { setItem() {} };',
  'function renderMcSenseLog() {}',
  "function _formatAppTime() { return 't'; }",
  "function _saveMcMessages() { throw new Error('chat save from activity event'); }",
  "function renderMcMessages() { throw new Error('chat render from activity event'); }",
  addSrc,
  'return { add: _mcAddBotReplyLogEntry, list: () => mcMessages, log: () => _mcSenseLogEntries };',
].join('\n'));

{
  const api = makeBotLog([storedChannel]);
  let threw = null;
  try {
    api.add({ radio_id: 'mc1', channel: 2, to_id: null, to_name: 'EDC-3', cmd: 'ping', text: '[OM Bot] PONG' });
  } catch (e) { threw = e; }
  assert(!threw, `mc_bot_reply activity event threw ${threw && threw.message}, want chat untouched`);
  assert(api.list().length === 1, `chat rows got ${api.list().length}, want 1 (the stored row only)`);
  assert(api.log().length === 1 && api.log()[0].kind === 'bot_reply',
         `activity log got ${api.log().length}, want 1 bot_reply entry`);
}

console.log('ok: one MC bot reply -> one chat row (live + archive, channel + DM)');
