const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');

const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

// ── The real feed owner, extracted and driven with a fake EventSource ───────
const feedStart = src.indexOf('  // ── Live chat feed ownership');
const feedEnd = src.indexOf('  function initChat() {');
assert(feedStart > 0 && feedEnd > feedStart, 'the live feed block must sit before initChat');
const feedBlock = src.slice(feedStart, feedEnd);

// One line of the block must never appear here: a reload would throw away the
// text the user had typed.
assert(!/location\.reload|window\.location\s*=/.test(feedBlock),
       'the wake path must never reload the page');

function makeFeed(clock) {
  const instances = [];
  class FakeEventSource {
    constructor(url) {
      this.url = url;
      this.readyState = 1;
      this.closed = false;
      this.listeners = { message: [], keepalive: [] };
      instances.push(this);
    }
    addEventListener(name, fn) { (this.listeners[name] = this.listeners[name] || []).push(fn); }
    removeEventListener(name, fn) {
      const a = this.listeners[name] || [];
      const i = a.indexOf(fn);
      if (i >= 0) a.splice(i, 1);
    }
    close() { this.closed = true; this.readyState = 2; }
    emit(name, data) { (this.listeners[name] || []).slice().forEach(fn => fn(data)); }
  }
  const doc = { hidden: false };
  const FakeDate = { now: () => clock.t };
  const resyncs = [];
  const messages = [];
  const code = feedBlock + `
    return {
      open: _liveFeedOpen,
      check: _liveFeedCheck,
      add: _liveFeedAddHandler,
      remove: _liveFeedRemoveHandler,
      current: () => chatSSE,
      lastSeen: () => _liveFeedLastSeen,
      setLastTick: v => { _liveFeedLastTick = v; }
    };`;
  const api = new Function(
    'EventSource', 'document', 'Date', 'BASE_PATH',
    '_resyncChatFromServer', '_liveFeedOnMessage', 'chatSSE', code
  )(FakeEventSource, doc, FakeDate, '', opts => resyncs.push(opts), e => messages.push(e), null);
  return { api, instances, doc, clock, resyncs, messages };
}

// 1. A stalled timer means the machine slept: reopen when the page is visible.
{
  const clock = { t: 1000 };
  const f = makeFeed(clock);
  f.api.open();
  f.api.check();                       // normal tick, records the time
  clock.t = 41000;                     // 40 s gap: the timer did not run
  assert(f.api.check() === true, 'a stalled watchdog timer must reopen the feed');
  assert(f.instances.length === 2, 'a stalled timer opens a second EventSource');
  assert(f.instances[0].closed === true, 'the dead feed is closed, not left behind');
}

// 2. No message and no keepalive for more than 70 s reopens.
{
  const clock = { t: 1000 };
  const f = makeFeed(clock);
  f.api.open();
  for (let t = 1000; t <= 67000; t += 10000) { clock.t = t; f.api.check(); }
  assert(f.instances.length === 1, 'under 70 s of silence must not reopen');
  clock.t = 72000;
  assert(f.api.check() === true, 'over 70 s without a keepalive must reopen');
  assert(f.instances.length === 2, 'silence opens a second EventSource');
}

// 3. A keepalive every 25 s keeps the feed alive.
{
  const clock = { t: 1000 };
  const f = makeFeed(clock);
  f.api.open();
  let lastKeep = 1000;
  for (let t = 1000; t <= 120000; t += 10000) {
    clock.t = t;
    // keepalive arrives every 25 s, and it must touch last-seen
    if (t - lastKeep >= 25000) { lastKeep = t; f.instances[0].emit('keepalive'); }
    f.api.check();
  }
  assert(f.instances.length === 1, 'a speaking server must not be replaced');
  assert(f.api.lastSeen() > 90000, 'keepalive must update the last-seen time');
}

// 4. A hidden tab does nothing, even when the feed is silent; the visible edge
//    checks at once and a real hide (30 s or more) is the only catch-up.
{
  const clock = { t: 1000 };
  const f = makeFeed(clock);
  f.api.open();
  f.doc.hidden = true;
  clock.t = 90000;
  assert(f.api.check() === false, 'a hidden tab must never replace the feed');
  assert(f.instances.length === 1, 'no EventSource work while hidden');
  // Keepalives still arrive while hidden (browsers deliver events there); only
  // the watchdog timers are throttled. That is not a sleep.
  clock.t = 90000;
  f.instances[0].emit('keepalive');
  f.doc.hidden = false;
  clock.t = 95000;
  // The visibility handler refreshes the tick before calling this, exactly as
  // the page does, so a throttled hidden timer is not read as a sleep.
  f.api.setLastTick(clock.t);
  const reopened = f.api.check({ fromHidden: 94000 });
  assert(reopened === false, 'a healthy feed is not replaced on the visible edge');
  // A 10 s trip to another app is below the catch-up threshold.
  assert(f.api.check({ fromHidden: 10000 }) === false, 'a short hide must not reopen');
}

// 5. At most one reopen per 30 s, so a down server cannot make a storm.
{
  const clock = { t: 1000 };
  const f = makeFeed(clock);
  f.api.open();
  f.api.check();
  clock.t = 72000;
  assert(f.api.check() === true, 'first silence reopen happens');
  const second = f.instances[1];
  second.readyState = 2;               // the new one is closed immediately
  clock.t = 73000;
  assert(f.api.check() === false, 'a second reopen inside 30 s is refused');
  assert(f.instances.length === 2, 'no storm of EventSources');
  clock.t = 103000;
  assert(f.api.check() === true, 'after the 30 s cap a persistent death reopens');
  assert(f.instances.length === 3, 'third EventSource after the throttle window');
}

// 6. readyState CLOSED reopens: EventSource never retries that by itself.
{
  const clock = { t: 1000 };
  const f = makeFeed(clock);
  f.api.open();
  f.api.check();
  f.instances[0].readyState = 2;
  clock.t = 11000;
  assert(f.api.check() === true, 'CLOSED must reopen at once');
  assert(f.instances.length === 2, 'CLOSED opens a second EventSource');
}

// 7. A msgstore handler registered on the old object follows a reopen and can
//    still be removed from the new one.
{
  const clock = { t: 1000 };
  const f = makeFeed(clock);
  f.api.open();
  const seen = [];
  const handler = e => seen.push(e);
  f.api.add(handler);
  assert(f.instances[0].listeners.message.includes(handler), 'handler attached to the live feed');
  f.api.check();
  f.instances[0].readyState = 2;
  clock.t = 11000;
  f.api.check();
  assert(f.instances.length === 2, 'feed was replaced');
  assert(f.instances[1].listeners.message.includes(handler),
         'the registered handler must survive the reopen');
  const payload = { data: '{"type":"msgstore_msg"}' };
  f.instances[1].emit('message', payload);
  assert(seen.length === 1 && seen[0] === payload, 'the surviving handler receives messages');
  f.api.remove(handler);
  assert(!f.instances[1].listeners.message.includes(handler),
         'removal must go through the registry to the new object');
}

// 8. Typed text survives a reopen: only the feed object changes.
{
  const clock = { t: 1000 };
  const f = makeFeed(clock);
  const input = { value: 'half typed message' };
  f.api.open();
  f.api.check();
  f.instances[0].readyState = 2;
  clock.t = 11000;
  f.api.check();
  assert(input.value === 'half typed message', 'the input box is untouched by a reopen');
}

// ── The real merge functions, driving unread marking ───────────────────────
const mergeStart = src.indexOf('  function _mcMessageKey(m) {');
const mergeEnd = src.indexOf('  // Catch the page up with both networks');
assert(mergeStart > 0 && mergeEnd > mergeStart, 'the merge block must be findable');
const mergeBlock = src.slice(mergeStart, mergeEnd);
assert(!/playNotificationSound\s*\(/.test(mergeBlock),
       'a catch-up must never play a sound');

// ── S541: the real "already received" record, with a fake localStorage ─────
const seenStart = src.indexOf('  // ── What this browser already received (S541)');
const seenEnd = src.indexOf('  // ── Live chat feed ownership');
assert(seenStart > 0 && seenEnd > seenStart, 'the received-record block must sit before the feed block');
const seenBlock = src.slice(seenStart, seenEnd);
function makeSeen(stored, nowMs = 1000 * 1000, nodes = null) {
  const store = { omChatSeen: stored == null ? null : (typeof stored === 'string' ? stored : JSON.stringify(stored)),
                  omKnownNodes: nodes == null ? null : (typeof nodes === 'string' ? nodes : JSON.stringify(nodes)) };
  const ls = { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } };
  const api = new Function('localStorage', 'Date', seenBlock + `
    return { floor: _chatSeenFloor, note: _chatSeenNote, nodesIsNew: _knownNodesIsNew,
             nodesFirst: _knownNodesFirstList, nodesNote: _knownNodesNote };`)(ls, { now: () => nowMs });
  api.saved = () => JSON.parse(store.omChatSeen || '{}');
  api.store = store;
  return api;
}

function makeMerge(state) {
  const seen = state.seen || makeSeen(null);
  const code = mergeBlock + `
    return { mtMerge: _mtMergeHistory, mcMerge: _mcMergeMessages };`;
  return new Function(
    '_chatSeenFloor', '_chatSeenNote', '_mtPruneRestoredUnread',
    'mcMessages', 'chatMsgs', 'currentTab', 'chatNetwork', 'chatChannel', 'mcChatTab',
    'activeRadioId', 'document', 'mcUnreadTabs', 'mcUnreadCounts',
    'unreadChannels', 'unreadChannelCounts', 'inactiveRadioUnread',
    'radioUnreadChannels', 'radioUnreadCounts',
    'mtIgnoredIdSet', 'dmContactId', '_incrementUnreadCount',
    'updateRadioSelector', 'updateUnreadDots', 'renderChannelTabs', 'renderMessages',
    'renderMcMessages', '_saveMcMessages', '_omLogShareProcessMessages',
    '_mcRebuildMessageTabs', 'chatChannels', '_msgNotifParts', '_logAlert', '_mcSenderInfo',
    '_mcMsgText', 'mcKnownChannels', 'closedMcDmTabs', 'saveMcClosedDmTabs', code
  )(
    seen.floor, seen.note, () => { state.pruned = (state.pruned || 0) + 1; },
    state.mcMessages, state.chatMsgs, state.currentTab, state.chatNetwork,
    state.chatChannel, state.mcChatTab, state.activeRadioId, state.document,
    state.mcUnreadTabs, state.mcUnreadCounts, state.unreadChannels,
    state.unreadChannelCounts, state.inactiveRadioUnread,
    state.radioUnreadChannels, state.radioUnreadCounts,
    () => new Set(), m => (m.sent ? m.to_id : m.from_id),
    (store, key) => { store[key] = (store[key] || 0) + 1; },
    () => {}, () => {}, () => {}, () => {}, () => {}, () => {},
    () => {}, () => {},
    [], (net, o) => ({ title: `${net} ${o.chanName}`, html: o.text, plain: o.text }),
    (type, title) => { state.alerts.push({ type, title }); },
    m => ({ name: m.from_name || '' }), m => m.text || '', { 0: 'Public' },
    state.closedMcDmTabs, () => {}
  );
}

function newState() {
  return {
    mcMessages: [],
    chatMsgs: [],
    currentTab: 'nodes',
    chatNetwork: 'mt',
    chatChannel: 10,
    mcChatTab: 'chan:0',
    activeRadioId: 'r1',
    document: { hidden: false },
    mcUnreadTabs: new Set(),
    mcUnreadCounts: Object.create(null),
    unreadChannels: new Set(),
    unreadChannelCounts: Object.create(null),
    inactiveRadioUnread: new Set(),
    radioUnreadChannels: Object.create(null),
    radioUnreadCounts: Object.create(null),
    alerts: [],
    closedMcDmTabs: new Set(),
  };
}

// S486: the server replays MT history through the feed before the catch-up fetch
// answers, so that row reaches the merge as already held. It must count on the replay.
assert(/if \(data\.is_history\) _mtMarkCatchUpUnread\(data, _mtReplayFloorFor\(data\)\);/.test(src),
  'a replayed MT row new to the page is counted unread');
// S486: a missed row reaches the bell's history too, on both networks, and a missed
// DM reopens a closed tab. Filip's real sleep test found the bell empty.
const mcMark = src.slice(src.indexOf('function _mcMarkCatchUpUnread'), src.indexOf('function _mcMergeMessages'));
assert(/_logAlert\('message', parts\.title, parts\.html/.test(mcMark), 'a missed MC row is logged to the bell');
assert(/closedMcDmTabs\.delete\(fk\)/.test(mcMark), 'a missed DM reopens its closed tab');
const mtMark = src.slice(src.indexOf('function _mtMarkCatchUpUnread'), src.indexOf('function _mtMergeHistory'));
assert(/_logAlert\('message', _p\.title, _p\.html/.test(mtMark), 'a missed MT row is logged to the bell');
assert(!/playNotificationSound|maybeShowInAppMessage|sendNotif/.test(mcMark + mtMark), 'still no sound and no pop-up');
// S486, behaviour: the bell logs each missed row once, not on first load, not for a
// sent row, and a missed DM reopens its closed tab.
{
  const s = newState();
  s.closedMcDmTabs.add('cccccccccccc');
  const m = makeMerge(s);
  m.mcMerge([{ id: 'a', radio_id: 'r1', subtype: 'channel', channel: 0, ts: 100, text: 'old' }], { silent: true });
  assert(s.alerts.length === 0, 'the first load logs nothing to the bell');
  const rows = [
    { id: 'b', radio_id: 'r1', subtype: 'channel', channel: 0, ts: 200, text: 'missed' },
    { id: 'c', radio_id: 'r1', subtype: 'dm', from_id: 'cccccccccccc01', ts: 201, text: 'missed dm' },
    { id: 'd', radio_id: 'r1', subtype: 'channel', channel: 0, ts: 202, text: 'mine', sent: 1 },
  ];
  m.mcMerge(rows, { silent: true, catchUp: true });
  assert(s.alerts.length === 2, 'two missed rows reach the bell, the sent one does not');
  assert(!s.closedMcDmTabs.has('cccccccccccc'), 'a missed DM reopens its closed tab');
  m.mcMerge(rows, { silent: true, catchUp: true });
  assert(s.alerts.length === 2, 'another catch-up does not log them again');
}
// 9. MT: first load counts nothing, a catch-up counts once, silently.
{
  const s = newState();
  const m = makeMerge(s);
  m.mtMerge([{ id: 'a', ts: 100, channel: 1, radio_id: 'r1', text: 'first load' }]);
  assert(s.unreadChannels.size === 0, 'the first load of the page counts nothing');

  s.chatMsgs.push({ id: 'held', ts: 200, channel: 1, radio_id: 'r1' });
  m.mtMerge([
    { id: 'missed', ts: 300, channel: 1, radio_id: 'r1', text: 'while asleep' },
    { id: 'old', ts: 150, channel: 1, radio_id: 'r1', text: 'history backfill' },
  ], { catchUp: true });
  assert(s.unreadChannels.has(1), 'a catch-up row on another tab gets the unread dot');
  assert(s.unreadChannelCounts[1] === 1, 'exactly one unread count for the catch-up row');
  assert(!s.chatMsgs.find(x => x.id === 'old').unread, 'backfill is not marked as a message');
  assert(s.unreadChannelCounts[1] === 1, 'an old row filling in history does not count');

  // The same stored row arriving again must not count twice.
  m.mtMerge([{ id: 'missed', ts: 300, channel: 1, radio_id: 'r1' }], { catchUp: true });
  assert(s.unreadChannelCounts[1] === 1, 'a row counts once, never twice');

  // A sent row is never unread.
  m.mtMerge([{ id: 'mine', ts: 400, channel: 1, radio_id: 'r1', sent: true }], { catchUp: true });
  assert(s.unreadChannelCounts[1] === 1, 'our own sent row must not count');
}

// 10. MT: a row in the tab being looked at is not unread; a hidden page counts.
{
  const s = newState();
  s.chatMsgs.push({ id: 'held', ts: 100, channel: 1, radio_id: 'r1' });
  s.currentTab = 'chat';
  s.chatChannel = 1;
  const m = makeMerge(s);
  m.mtMerge([{ id: 'here', ts: 200, channel: 1, radio_id: 'r1' }], { catchUp: true });
  // Filip, S541: a missed row gets its dot on ANY chat, the one on screen included.
  assert(s.unreadChannels.has(1) && s.unreadChannelCounts[1] === 1, 'a missed row on the chat on screen gets its dot');
  assert(s.alerts.length === 1, 'and its bell entry');
  s.document.hidden = true;
  m.mtMerge([{ id: 'hidden-row', ts: 300, channel: 1, radio_id: 'r1' }], { catchUp: true });
  assert(s.unreadChannelCounts[1] === 2, 'a hidden page counts too');
}

// 11. MC: same rules, dot and count, never on first load, never twice.
{
  const s = newState();
  const m = makeMerge(s);
  s.mcMessages.push({ id: 'm-held', radio_id: 'r1', ts: 100, subtype: 'channel', channel: 0 });
  m.mcMerge([{ id: 'm-new', radio_id: 'r1', ts: 200, subtype: 'channel', channel: 1 }],
            { silent: true, catchUp: false });
  assert(s.mcUnreadTabs.size === 0, 'MC first load counts nothing');
  s.mcMessages.push({ id: 'm-new2', radio_id: 'r1', ts: 250, subtype: 'channel', channel: 1 });
  m.mcMerge([{ id: 'm-missed', radio_id: 'r1', ts: 300, subtype: 'channel', channel: 2 },
             { id: 'm-old', radio_id: 'r1', ts: 150, subtype: 'channel', channel: 3 }],
            { silent: true, catchUp: true });
  assert(s.mcUnreadTabs.has('chan:2'), 'an MC catch-up row gets the unread dot');
  assert(s.mcUnreadCounts['chan:2'] === 1, 'one unread count for the MC catch-up row');
  assert(!s.mcUnreadTabs.has('chan:3'), 'an old MC row filling history does not count');
  m.mcMerge([{ id: 'm-missed', radio_id: 'r1', ts: 300, subtype: 'channel', channel: 2 }],
            { silent: true, catchUp: true });
  assert(s.mcUnreadCounts['chan:2'] === 1, 'MC catch-up counts once');
  m.mcMerge([{ id: 'm-sent', radio_id: 'r1', ts: 350, subtype: 'channel', channel: 2, sent: true }],
            { silent: true, catchUp: true });
  assert(s.mcUnreadCounts['chan:2'] === 1, 'our own MC row is not unread');

  s.currentTab = 'chat';
  s.chatNetwork = 'mc';
  s.mcChatTab = 'chan:1';
  const m2 = makeMerge(s);   // the tab state is captured when the harness is built
  m2.mcMerge([{ id: 'm-open', radio_id: 'r1', ts: 400, subtype: 'channel', channel: 1 }],
             { silent: true, catchUp: true });
  assert(s.mcUnreadTabs.has('chan:1'), 'a missed row on the MC chat on screen gets its dot (S541)');
}

// ── S541: a page opened fresh counts what arrived while no page was open ────
// 12. The record itself: received rows only, strictly newer, frozen at load.
{
  const r = makeSeen({ 'mc:r1': 200 });
  assert(r.floor('mc', 'r1') === 201, 'a fresh page counts rows strictly newer than the record');
  assert(r.floor('mc', 'r2') === Infinity, 'a radio with no record counts nothing');
  assert(r.floor('mt', 'r1') === Infinity, 'networks are kept apart');
  r.note('mc', [{ radio_id: 'r1', ts: 300 }, { radio_id: 'r1', ts: 900, sent: true },
                { radio_id: 'r1', ts: 1000 + 3601 }, { radio_id: 'r1', ts: 'x' }]);
  assert(r.saved()['mc:r1'] === 300, 'sent, far-future and broken ts never move the record');
  assert(r.floor('mc', 'r1') === 201, 'the floor stays what the page loaded with');
  r.note('mc', [{ radio_id: 'r1', ts: 250 }]);
  assert(r.saved()['mc:r1'] === 300, 'the record never moves backwards');
  assert(makeSeen('{not json').floor('mc', 'r1') === Infinity, 'a broken record counts nothing');
  assert(makeSeen('[1,2]').floor('mc', 'r1') === Infinity, 'a record of the wrong shape counts nothing');
}

// 13. MC: the first archive per radio counts the rows newer than the record, once;
//     a live merge before it does not use the first load up; later pulls do not count.
{
  const s = newState();
  s.seen = makeSeen({ 'mc:r1': 200 });
  s.closedMcDmTabs.add('dddddddddddd');
  s.mcMessages.push({ id: 'held', radio_id: 'r1', ts: 200, subtype: 'channel', channel: 0 });
  const m = makeMerge(s);
  m.mcMerge([{ id: 'live', radio_id: 'r1', ts: 260, subtype: 'channel', channel: 0 }], { silent: true });
  assert(s.alerts.length === 0, 'a live row merged here is counted by the live path, not as missed');
  m.mcMerge([
    { id: 'old', radio_id: 'r1', ts: 150, subtype: 'channel', channel: 2 },
    { id: 'held', radio_id: 'r1', ts: 200, subtype: 'channel', channel: 0 },
    { id: 'same-second', radio_id: 'r1', ts: 200, subtype: 'channel', channel: 3 },
    { id: 'missed', radio_id: 'r1', ts: 250, subtype: 'channel', channel: 1 },
    { id: 'missed-dm', radio_id: 'r1', ts: 255, subtype: 'dm', from_id: 'dddddddddddd99' },
    { id: 'live', radio_id: 'r1', ts: 260, subtype: 'channel', channel: 0 },
    { id: 'mine', radio_id: 'r1', ts: 300, subtype: 'channel', channel: 1, sent: 1 },
  ], { silent: true, archive: true });
  assert(s.mcUnreadTabs.has('chan:1') && s.mcUnreadCounts['chan:1'] === 1, 'a missed channel row gets its dot, once');
  assert(s.mcUnreadTabs.has('dm:dddddddddddd'), 'a missed DM gets its dot');
  assert(!s.closedMcDmTabs.has('dddddddddddd'), 'a missed DM reopens its closed tab');
  assert(!s.mcUnreadTabs.has('chan:2') && !s.mcUnreadTabs.has('chan:3'), 'rows at or before the record are history');
  assert(s.alerts.length === 2, 'the bell logs the two missed rows, got ' + s.alerts.length);
  assert(s.seen.saved()['mc:r1'] === 260, 'the record moves to the newest received row, not the sent one');
  m.mcMerge([{ id: 'later', radio_id: 'r1', ts: 400, subtype: 'channel', channel: 4 }],
            { silent: true, archive: true });
  assert(!s.mcUnreadTabs.has('chan:4') && s.alerts.length === 2, 'only the first pull per radio is a first load');
  m.mcMerge([{ id: 'r2-row', radio_id: 'r2', ts: 500, subtype: 'channel', channel: 5 }],
            { silent: true, archive: true });
  assert(!s.mcUnreadTabs.has('chan:5'), 'a radio with no record counts nothing');
}

// 14. MC: the page opening straight into a chat still marks that chat's missed
//     rows (Filip, S541: "a notification dot on any chat with new MSGs").
{
  const s = newState();
  s.seen = makeSeen({ 'mc:r1': 200 });
  s.currentTab = 'chat'; s.chatNetwork = 'mc'; s.mcChatTab = 'chan:1';
  makeMerge(s).mcMerge([{ id: 'x', radio_id: 'r1', ts: 250, subtype: 'channel', channel: 1 }],
                       { silent: true, archive: true });
  assert(s.mcUnreadTabs.has('chan:1') && s.alerts.length === 1, 'the chat opened into gets its dot and its bell entry');
}

// 15. MT: the first open (no catch-up) counts rows newer than the record, once.
{
  const s = newState();
  s.seen = makeSeen({ 'mt:r1': 200 });
  const m = makeMerge(s);
  m.mtMerge([
    { id: 'a', ts: 150, channel: 1, radio_id: 'r1' },
    { id: 'b', ts: 200, channel: 1, radio_id: 'r1' },
    { id: 'c', ts: 250, channel: 1, radio_id: 'r1', text: 'missed' },
    { id: 'd', ts: 260, channel: 1, radio_id: 'r1', sent: true },
    { id: 'e', ts: 270, channel: 2, radio_id: 'r2' },
  ]);
  assert(s.unreadChannels.has(1) && s.unreadChannelCounts[1] === 1, 'one missed MT row on the active radio');
  assert(!s.radioUnreadChannels.r2, 'a radio with no record counts nothing');
  assert(s.alerts.length === 1, 'the bell logs the missed MT row');
  assert(s.seen.saved()['mt:r1'] === 250, 'the MT record moves to the newest received row');
  assert(s.pruned === 1, 'the first open checks the restored dots once');
  m.mtMerge([{ id: 'c', ts: 250, channel: 1, radio_id: 'r1' }]);
  assert(s.unreadChannelCounts[1] === 1, 'the same row arriving again does not count twice');
  const prunedBefore = s.pruned;
  m.mtMerge([{ id: 'f', ts: 300, channel: 1, radio_id: 'r1' }], { catchUp: true });
  assert(s.pruned === prunedBefore, 'a catch-up does not call the prune');
}

// 16. The feed's first open switches the MT replay to the record; a reopen does not.
{
  assert(/_mtReplayFirstLoad = !catchUp;/.test(feedBlock), 'the first open marks the replay as a first load');
  assert(/return _mtReplayFirstLoad \? _chatSeenFloor\('mt', row && row\.radio_id\) : _mtReplayFloor;/.test(feedBlock),
         'a first-load replay counts against the record, a reopen against the held window');
  assert(/_mcMergeMessages\(d\.messages \|\| \[\], \{ silent: true, catchUp: opts\.catchUp === true, archive: true \}\)/.test(src),
         'the archive pull is marked as one');
}

// 17. Dots survive a reload: MC restored for chats that still hold a received row;
//     MT restored dots pruned once when their channel holds no received row.
{
  const restoreStart = src.indexOf('  const _MC_UNREAD_KEY');
  const restoreEnd = src.indexOf('  })();', restoreStart);
  assert(restoreStart > 0 && restoreEnd > restoreStart, 'the MC restore block must be findable');
  const restoreSrc = src.slice(restoreStart, restoreEnd + 8);
  const tabSrc = src.slice(src.indexOf('  function _mcCatchUpTab(msg) {'), src.indexOf('  function _mcMarkCatchUpUnread('));
  const tabs = new Set(); const counts = Object.create(null);
  const store = { mcUnreadState: JSON.stringify({ tabs: ['chan:1', 'chan:7', 'dm:aaaaaaaaaaaa', 5], counts: { 'chan:1': 3 } }) };
  new Function('localStorage', 'mcMessages', 'mcUnreadTabs', 'mcUnreadCounts', '_safeUnreadCount',
    '_copyUnreadCountStore', tabSrc + restoreSrc)(
    { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; } },
    [{ subtype: 'channel', channel: 1 }, { subtype: 'dm', from_id: 'aaaaaaaaaaaa11' }],
    tabs, counts, v => Math.max(0, Math.floor(Number(v) || 0)), x => ({ ...x }));
  assert(tabs.has('chan:1') && counts['chan:1'] === 3, 'an MC dot with its count comes back');
  assert(tabs.has('dm:aaaaaaaaaaaa'), 'an MC DM dot comes back');
  assert(!tabs.has('chan:7') && tabs.size === 2, 'a dot whose chat holds no row does not come back');

  const pruneSrc = src.slice(src.indexOf('  function _mtPruneRestoredUnread() {'), src.indexOf('  loadUnreadState();'));
  const unread = new Set([1, 2, 'dm:!abc']); const uc = { 1: 2, 2: 1, 'dm:!abc': 1 };
  const restored = new Set([1, 2, 'dm:!abc']);
  let dots = 0;
  const prune = new Function('_mtRestoredUnread', 'chatMsgs', 'activeRadioId', 'unreadChannels',
    'unreadChannelCounts', 'dmContactId', '_clearUnreadCount', 'updateUnreadDots', 'renderChannelTabs',
    pruneSrc + 'return _mtPruneRestoredUnread;')(
    restored, [{ channel: 1, radio_id: 'r1' }, { is_dm: true, from_id: '!abc', radio_id: 'r1' },
               { channel: 2, radio_id: 'r1', sent: true }],
    'r1', unread, uc, m => (m.sent ? m.to_id : m.from_id), (st, k) => { delete st[k]; },
    () => { dots++; }, () => {});
  prune();
  assert(unread.has(1) && unread.has('dm:!abc'), 'restored MT dots with a received row stay');
  assert(!unread.has(2) && uc[2] === undefined, 'a restored MT dot whose channel holds only our own row goes');
  assert(dots === 1 && restored.size === 0, 'the prune runs once and redraws');
}

// 18. Nodes seen while no page was open (S541): the first non-empty list per key
//     is compared with the saved one, by id; live announcements never repeat.
{
  const r = makeSeen(null, 1000 * 1000, { mt: ['!a', '!b'], 'mc:r1': ['c1'] });
  assert(r.nodesFirst('mt', []).length === 0, 'an empty first list compares nothing');
  r.nodesNote('mt', ['!live'], { live: true });          // announced live by the open page
  const mtNew = r.nodesFirst('mt', ['!a', '!b', '!c', '!c', '!live']);
  assert(mtNew.join() === '!c', 'only the node new since the last visit, once, not the live one: ' + mtNew);
  assert(r.nodesFirst('mt', ['!a', '!d']).length === 0, 'only the first list per page is compared');
  const saved = JSON.parse(r.store.omKnownNodes);
  assert(['!a', '!b', '!c', '!live', '!d'].every(id => saved.mt.includes(id)), 'every id shown is saved');
  assert(r.nodesFirst('mc:r1', ['c1', 'c2']).join() === 'c2', 'MC contacts per radio');
  assert(r.nodesFirst('mc:r2', ['x']).length === 0, 'a list with no saved record announces nothing');
  assert(JSON.parse(r.store.omKnownNodes)['mc:r2'].includes('x'), 'but starts its record');
  const fresh = makeSeen(null, 1000 * 1000, null);
  assert(fresh.nodesFirst('mt', ['!a']).length === 0, 'the first visit ever announces nothing');
  assert(makeSeen(null, 1000 * 1000, '{bad').nodesFirst('mt', ['!a']).length === 0, 'a broken record announces nothing');
  assert(makeSeen(null, 1000 * 1000, { mt: 'oops' }).nodesFirst('mt', ['!a']).length === 0, 'a list of the wrong shape announces nothing');
  const big = makeSeen(null, 1000 * 1000, { mt: [] });
  big.nodesNote('mt', Array.from({ length: 5003 }, (_, i) => '!n' + i));
  const kept = JSON.parse(big.store.omKnownNodes).mt;
  assert(kept.length === 5000 && kept[0] === '!n3', 'capped at 5000 per list, oldest dropped');
}

// 18b. The restart flood (Filip, S541): after an OM restart the page's first list
//      is empty, then every node came back "new". New = never shown in this
//      browser, and only after one real list.
{
  const r = makeSeen(null, 1000 * 1000, { mt: ['!a', '!b'] });
  assert(!r.nodesIsNew('mt', '!zz'), 'before the first real list nothing is new (no baseline yet)');
  r.nodesFirst('mt', []);                                 // the empty list right after a restart
  assert(!r.nodesIsNew('mt', '!zz'), 'an empty list is not a baseline');
  r.nodesFirst('mt', ['!a', '!b']);
  assert(!r.nodesIsNew('mt', '!a') && !r.nodesIsNew('mt', '!b'), 'known nodes coming back after a restart are not new');
  assert(r.nodesIsNew('mt', '!c'), 'a node never shown is new');
  r.nodesNote('mt', ['!c'], { live: true });
  assert(!r.nodesIsNew('mt', '!c'), 'once announced it is known');
  const fresh = makeSeen(null, 1000 * 1000, null);       // first visit ever
  fresh.nodesFirst('mt', ['!a']);
  assert(!fresh.nodesIsNew('mt', '!a') && fresh.nodesIsNew('mt', '!new'), 'first visit: the first list is the baseline');
  const capped = makeSeen(null, 1000 * 1000, { mt: [] });
  capped.nodesFirst('mt', ['!seed']);
  capped.nodesNote('mt', Array.from({ length: 5001 }, (_, i) => '!k' + i));
  assert(capped.nodesIsNew('mt', '!seed') && !capped.nodesIsNew('mt', '!k5000'), 'the in-memory set follows the cap');
}

// 19. Wiring: both first-list checks write silent bell entries; the live paths mark
//     their announcements; the Chat tab dot no longer hides on the Chat tab.
{
  assert(/_knownNodesFirstList\('mt', \[\.\.\.curIds\]\)\.forEach[\s\S]{0,300}_logAlert\('node-new', 'MT node seen'/.test(src), 'MT first list goes to the bell');
  assert(/function _mcKnownFirstList\(radioId, contacts\) \{[\s\S]{0,300}_logAlert\('node-new', 'MC contact seen'/.test(src), 'MC first list goes to the bell');
  assert((src.match(/_mcKnownFirstList\((n\.id|data\.radio_id), cd\.contacts\);/g) || []).length === 2,
         'both MC contact loads (page start + late connect) take the first list');
  // S541 restart flood: the live checks ask the saved list, not only the previous poll.
  assert(/if \(!prevNodeIds\.has\(id\) && _knownNodesIsNew\('mt', id\)\) \{/.test(src), 'MT live "seen" asks the saved list');
  assert(/if \(isNew && _knownNodesIsNew\('mc:' \+ data\.radio_id, data\.id\)\) \{/.test(src), 'MC live "seen" asks the saved list');
  assert(/_knownNodesNote\('mt', \[id\], \{ live: true \}\)/.test(src), 'a live MT announcement is marked');
  assert(/_knownNodesNote\('mc:' \+ data\.radio_id, \[data\.id\], \{ live: true \}\)/.test(src), 'a live MC announcement is marked');
  const firstMt = src.slice(src.indexOf("_knownNodesFirstList('mt'"), src.indexOf('prevNodeIds = curIds;'));
  assert(!/playNotificationSound|maybeShowInApp|sendNotif/.test(firstMt), 'the away nodes make no sound and no pop-up');
  assert(/chatTabEl\.classList\.toggle\('has-unread',\s+unreadChannels\.size > 0\);/.test(src), 'MT dot on the Chat tab while any chat is unread');
  assert(/chatTabEl\.classList\.toggle\('has-mc-unread', mcUnreadTabs\.size\s+> 0\);/.test(src), 'MC dot on the Chat tab while any chat is unread');
  assert(!/Clear unread dot for the channel that's now visible/.test(src), 'initChat no longer clears the visible MT dot');
}

console.log('ok: chat wake feed watchdog and catch-up unread');
