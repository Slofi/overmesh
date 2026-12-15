// S543 round OM-C — a live MC row at the 500-row cap is still drawn.
//
// Filip, 2026-12-15: an MC bot reply appears in Chat only when the next message
// arrives or is sent. His live page: the row IS in mcMessages, the stream is
// open, mcMessages.length = 500, the chat shows 304 rows. Root cause:
// _mcMergeMessages returned mcMessages.length - before, which is 500 - 500 = 0
// at the cap, so the live handler thought the new row was "not added" and
// skipped renderMcMessages().
//
// This drives the REAL _mcMergeMessages, the REAL mc_message live branch and
// the REAL renderMcMessages in a fake DOM and pins:
//  - at exactly 500 rows of the open channel, a live bot row (sent:true,
//    from:'bot', newest ts) is rendered in #mc-chat-messages;
//  - the same for a received row;
//  - the return value is 1 at the cap and below it;
//  - a row older than the 500 newest returns 0 and is not rendered;
//  - an update of an existing id returns 0 and still redraws as before;
//  - isArchiveReplay is false for a fresh row at the cap (and a new aged row is
//    not misjudged as an archive replay either);
//  - MT _mtMergeHistory counts only new rows still present after the trim;
//  - ARMED: restoring `return mcMessages.length - before` FAILS
//    "at 500 rows the bot reply is not drawn".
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

function seedRows(n, radioId = 'mc1') {
  const rows = [];
  for (let i = 1; i <= n; i++) {
    rows.push({
      type: 'mc_message', network: 'mc', id: `mc-seed-${i}`, radio_id: radioId,
      radio_name: 'MC1', subtype: 'channel', channel: 0, from_id: 'aabbccdd',
      from_name: 'Peer', text: `stored row ${i}`, ts: 1000 + i, sent: false,
    });
  }
  return rows;
}

function makeMcEnv(source, opts = {}) {
  const keySrc = extract(source, '_mcMessageKey');
  const mergeSrc = extract(source, '_mcMergeMessages');
  const tabSrc = extract(source, '_mcMessagesForChatTab');
  const renderSrc = extract(source, 'renderMcMessages').replace(
    'function renderMcMessages()', 'function __realRenderMcMessages()'
  );
  const liveStart = source.indexOf("    if (data.type === 'mc_message') {");
  const liveEnd = source.indexOf("    if (data.type === 'mc_status_response')", liveStart);
  assert(liveStart > 0 && liveEnd > liveStart, 'mc_message live branch must be findable');
  let liveSrc = source.slice(liveStart, liveEnd);
  const addedNeedle = 'const addedMcMessage = _mcMergeMessages([data], { silent: true });';
  const replayNeedle = 'const isArchiveReplay = !addedMcMessage && (Date.now() - _mcLastReconnectTs) < 30000 && _msgAgeSec > 120;';
  assert(liveSrc.includes(addedNeedle), 'live branch must call _mcMergeMessages');
  assert(liveSrc.includes(replayNeedle), 'live branch must compute isArchiveReplay');
  liveSrc = liveSrc
    .replace(addedNeedle, addedNeedle + ' __state.lastAdded = addedMcMessage;')
    .replace(replayNeedle, replayNeedle + ' __state.lastIsArchiveReplay = isArchiveReplay;');

  const container = { innerHTML: '' };
  const doc = { hidden: false, getElementById: id => (id === 'mc-chat-messages' ? container : null) };
  const state = {
    renders: 0, lastAdded: null, lastIsArchiveReplay: null, alerts: [],
    lastReconnect: opts.lastReconnect || 0,
  };
  const code = [
    'const __state = __stateArg; const document = __doc;',
    'let mcMessages = __seed.map(m => ({ ...m }));',
    "let currentTab = 'chat'; let chatNetwork = 'mc';",
    "let activeMcRadioId = 'mc1'; let mcChatTab = 'chan:0';",
    'let _mcLastReconnectTs = __state.lastReconnect;',
    'const mcLastStatus = { mc1: { name: "MC1", status: "connected" } };',
    'const mcKnownChannels = { 0: "Public" }; const mcContacts = {}; const mcDmContacts = {};',
    'let closedMcDmTabs = new Set();',
    'const mcUnreadTabs = new Set(); const mcUnreadCounts = {};',
    'const _mcNotifiedMsgKeys = new Set();',
    'const _mcArchiveMerged = new Set();',
    'let _mcChatRouteByKey = {};',
    'function _mcMarkNotified(k) { _mcNotifiedMsgKeys.add(k); }',
    'function _mcFindContact() { return null; }',
    'function _mcTouchContactActivity() {}',
    'function _mcNoteReceivedMessageOnContact() {}',
    'function _mcRefreshDmContactNames() {}',
    'function _chatSeenFloor() { return Infinity; }',
    'function _chatSeenNote() {}',
    'function _mcMarkCatchUpUnread() {}',
    'function updateUnreadDots() {}',
    'function _mcRebuildMessageTabs() {}',
    'function _saveMcMessages() {}',
    'function _omLogShareProcessMessages() {}',
    'function saveMcClosedDmTabs() {}',
    'function _incrementUnreadCount() {}',
    'function playNotificationSound() {}',
    'function maybeShowInAppMessage() {}',
    'function sendNotif() {}',
    'function _logAlert(type, title, html) { __state.alerts.push({ type, title, html }); }',
    'function addMcSenseMessageEntry() {}',
    'function _chatOnScreen() { return false; }',
    'function _mcSenderInfo(m) { return { name: m.from_id || "?", contact: null }; }',
    'function _mcMsgText(m) { return m.text || ""; }',
    'function _msgNotifParts(net, o) { return { title: net, html: o.text || "", plain: o.text || "" }; }',
    'function renderMcChatTabs() {} function _updateMcInput() {}',
    'function _chatScrollPlan() {} function _chatScrollApply() {}',
    'function _formatAppDayDivider() { return "day"; } function _formatAppDate() { return "date"; } function _formatAppTime() { return "time"; }',
    'function _omLogShareDisplay() { return null; } function _mcFormatMessageBody(s) { return String(s); }',
    'function escHtml(s) { return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }',
    'function jsSafe(s) { return String(s == null ? "" : s); }',
    'function mcContactNameHtml(c, n) { return escHtml(n); }',
    'function _mcChatRouteKey() { return ""; }',
    'function _mcChatRouteMeta() { return null; }',
    'function _hopHoverTitle() { return ""; } function _mcChatHopModel() { return {}; }',
    'function _mcMessageHashByteMeta() { return null; } function _mcAltPathMeta() { return null; } function _mcRxConfidenceMeta() { return null; }',
    keySrc,
    tabSrc,
    mergeSrc,
    renderSrc,
    'function renderMcMessages() { __state.renders++; __realRenderMcMessages(); }',
    `function __liveOnMessage(data) {\n${liveSrc}\n}`,
    `return {
      live(data) { __liveOnMessage(data); },
      merge(rows, mergeOpts) { return _mcMergeMessages(rows, mergeOpts); },
      render() { renderMcMessages(); },
      list: () => mcMessages,
      state: __state, container: __container,
    };`,
  ].join('\n');
  const api = new Function('__stateArg', '__doc', '__seed', '__container', code)(
    state, doc, opts.seed || [], container
  );
  return api;
}

const nowSec = () => Math.floor(Date.now() / 1000);

function botAtCapRow(text = 'BOT REPLY AT CAP') {
  return {
    type: 'mc_message', network: 'mc', id: 'mc-bot-cap', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'bot', from_name: 'Bot',
    to_id: null, to_name: 'CH0', text, ts: nowSec(), sent: true, status: 'delivered',
  };
}

function capBotRun(source) {
  const env = makeMcEnv(source, { seed: seedRows(500), lastReconnect: Date.now() - 1000 });
  env.render();
  assert(env.list().length === 500, 'setup: exactly 500 rows before the live push');
  env.live(botAtCapRow());
  return {
    drawn: env.container.innerHTML.includes('BOT REPLY AT CAP'),
    added: env.state.lastAdded,
    replay: env.state.lastIsArchiveReplay,
    len: env.list().length,
    htmlLen: env.container.innerHTML.length,
  };
}

// ── 1. The live bot reply at exactly 500 rows is drawn ──────────────────────
{
  const env = makeMcEnv(src, { seed: seedRows(500), lastReconnect: Date.now() - 1000 });
  env.render();
  assert(env.list().length === 500, 'setup: exactly 500 stored MC rows');
  env.live(botAtCapRow());
  if (!env.container.innerHTML.includes('BOT REPLY AT CAP')) {
    assert(false, 'at 500 rows the bot reply is not drawn');
  }
  assert(env.state.lastAdded === 1, 'the merge reports 1 added row at the cap (got ' + env.state.lastAdded + ')');
  assert(env.state.lastIsArchiveReplay === false, 'a fresh row at the cap is not an archive replay');
  assert(env.list().length === 500, 'the cap stays 500 (got ' + env.list().length + ')');
  assert(env.list().some(m => m.id === 'mc-bot-cap'), 'the bot row is in the store');
  assert(!env.list().some(m => m.id === 'mc-seed-1'), 'the oldest stored row was trimmed');
  console.log('ok: at 500 rows a live bot reply is drawn');
}

// ── 2. The same for a received row at the cap ───────────────────────────────
{
  const env = makeMcEnv(src, { seed: seedRows(500), lastReconnect: Date.now() - 1000 });
  env.render();
  const rx = {
    type: 'mc_message', network: 'mc', id: 'mc-rx-cap', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'ddeeff00', from_name: 'Peer2',
    text: 'RECEIVED AT CAP', ts: nowSec() + 1, sent: false,
  };
  env.live(rx);
  assert(env.container.innerHTML.includes('RECEIVED AT CAP'),
    'at 500 rows a live received row is not drawn');
  assert(env.state.lastAdded === 1, 'received row at the cap reports 1 added (got ' + env.state.lastAdded + ')');
  assert(env.state.lastIsArchiveReplay === false, 'a fresh received row at the cap is not an archive replay');
  console.log('ok: at 500 rows a live received row is drawn');
}

// ── 3. Return value 1 below the cap and at the cap ──────────────────────────
{
  const below = makeMcEnv(src, { seed: seedRows(10) });
  const r1 = below.merge([{
    type: 'mc_message', network: 'mc', id: 'mc-below', radio_id: 'mc1',
    subtype: 'channel', channel: 0, from_id: 'aabbccdd', text: 'below cap', ts: 5000, sent: false,
  }], { silent: true });
  assert(r1 === 1, 'below the cap a new row returns 1 (got ' + r1 + ')');

  const atCap = makeMcEnv(src, { seed: seedRows(500) });
  const r2 = atCap.merge([{
    type: 'mc_message', network: 'mc', id: 'mc-at-cap', radio_id: 'mc1',
    subtype: 'channel', channel: 0, from_id: 'aabbccdd', text: 'at cap', ts: nowSec(), sent: false,
  }], { silent: true });
  assert(r2 === 1, 'at the cap a new row returns 1 (got ' + r2 + ')');
  assert(atCap.list().length === 500, 'at the cap the store stays at 500 rows');
  console.log('ok: _mcMergeMessages returns 1 below the cap and at the cap');
}

// ── 4. A row older than the 500 newest returns 0 and is not rendered ────────
{
  const env = makeMcEnv(src, { seed: seedRows(500), lastReconnect: 0 });
  env.render();
  const old = {
    type: 'mc_message', network: 'mc', id: 'mc-too-old', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'ddeeff00', from_name: 'Peer2',
    text: 'TOO OLD TO KEEP', ts: 1, sent: false,
  };
  env.live(old);
  assert(env.state.lastAdded === 0, 'a trimmed old row reports 0 added (got ' + env.state.lastAdded + ')');
  assert(!env.list().some(m => m.id === 'mc-too-old'), 'the old row was trimmed from the store');
  assert(!env.container.innerHTML.includes('TOO OLD TO KEEP'), 'the trimmed old row is not rendered');
  assert(env.list().length === 500, 'the store stays at 500 rows');

  const env2 = makeMcEnv(src, { seed: seedRows(500) });
  const direct = env2.merge([old], { silent: true });
  assert(direct === 0, 'direct merge of an older-than-500 row returns 0 (got ' + direct + ')');
  console.log('ok: a row older than the 500 newest returns 0 and is not rendered');
}

// ── 5. Updating an existing id returns 0 and still redraws as before ────────
{
  const env = makeMcEnv(src, { seed: seedRows(10) });
  env.render();
  const beforeRenders = env.state.renders;
  const updated = {
    type: 'mc_message', network: 'mc', id: 'mc-seed-5', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'aabbccdd', from_name: 'Peer',
    text: 'UPDATED ROW TEXT', ts: 1005, sent: false,
  };
  const ret = env.merge([updated], {});
  assert(ret === 0, 'updating an existing id returns 0 (got ' + ret + ')');
  assert(env.state.renders === beforeRenders + 1, 'the existing-id update still triggers the redraw');
  assert(env.container.innerHTML.includes('UPDATED ROW TEXT'), 'the updated row is redrawn with its new text');

  const env2 = makeMcEnv(src, { seed: seedRows(500), lastReconnect: 0 });
  env2.render();
  const rendersAtCap = env2.state.renders;
  env2.live({ ...updated, text: 'UPDATED AT CAP' });
  assert(env2.state.lastAdded === 0, 'live update of an existing id at the cap is 0 added');
  assert(env2.state.renders > rendersAtCap, 'live update of an existing id still redraws as before');
  assert(env2.container.innerHTML.includes('UPDATED AT CAP'), 'the live update is drawn');
  console.log('ok: an update of an existing id returns 0 and still redraws');
}

// ── 6. A newly arrived aged row at the cap is NOT an archive replay ─────────
{
  const env = makeMcEnv(src, { seed: seedRows(500), lastReconnect: Date.now() - 1000 });
  env.render();
  const agedNew = {
    type: 'mc_message', network: 'mc', id: 'mc-aged-new', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'ddeeff00', from_name: 'Peer2',
    text: 'AGED BUT NEW', ts: nowSec() - 200, sent: false,
  };
  env.live(agedNew);
  assert(env.state.lastAdded === 1, 'the new aged row is still new and kept at the cap');
  assert(env.state.lastIsArchiveReplay === false,
    'a new row at the cap (even >2 min old) must not be classified as an archive replay');
  assert(env.state.alerts.length === 1, 'its notification is not suppressed (got ' + env.state.alerts.length + ' alert(s))');
  console.log('ok: a newly arrived aged row at the cap is not misjudged as an archive replay');
}

// ── 7. MT merge has the same count-after-trim rule ──────────────────────────
{
  const mtSrc = extract(src, '_mtMergeHistory');
  const mtSeed = seedRows(500).map(m => ({ ...m, is_dm: false }));
  const chatMsgs = mtSeed.slice();
  const mtMerge = new Function(
    'chatMsgs', 'currentTab', 'chatNetwork', 'renderChannelTabs', 'renderMessages',
    '_mtMarkCatchUpUnread', '_chatSeenFloor', '_chatSeenNote', '_mtPruneRestoredUnread',
    'return ' + mtSrc
  )(chatMsgs, 'nodes', 'mt', () => {}, () => {}, () => {}, () => Infinity, () => {}, () => {});
  const oldAdded = mtMerge([{
    id: 'mt-too-old', radio_id: 'mc1', channel: 0, text: 'too old', ts: 1,
  }]);
  assert(oldAdded === 0, 'MT merge: an older-than-500 row returns 0 (got ' + oldAdded + ')');
  assert(!chatMsgs.some(m => m.id === 'mt-too-old'), 'MT merge: the old row was trimmed');
  const newAdded = mtMerge([{
    id: 'mt-at-cap', radio_id: 'mc1', channel: 0, text: 'at cap', ts: nowSec(),
  }]);
  assert(newAdded === 1, 'MT merge: a new newest row at the cap returns 1 (got ' + newAdded + ')');
  assert(chatMsgs.length === 500 && chatMsgs.some(m => m.id === 'mt-at-cap'),
    'MT merge: the cap stays 500 and keeps the new row');
  console.log('ok: MT _mtMergeHistory counts only new rows still present after the trim');
}

// ── ARM: restoring the old return must FAIL the bot-at-cap check ────────────
{
  const good = capBotRun(src);
  assert(good.drawn === true, 'setup: clean source draws the bot reply at the cap');
  const mergeSrc = extract(src, '_mcMergeMessages');
  assert(mergeSrc.includes('return addedCount;'),
    'setup: _mcMergeMessages must return the surviving-new count');
  const badSrc = src.replace(
    mergeSrc,
    mergeSrc.replace('return addedCount;', 'return mcMessages.length - before;')
  );
  assert(badSrc !== src, 'ARM setup: could not restore the old return');
  const bad = capBotRun(badSrc);
  const err = bad.drawn ? '' : 'at 500 rows the bot reply is not drawn';
  assert(/at 500 rows the bot reply is not drawn/.test(err),
    'ARM: restoring return mcMessages.length - before must FAIL (got ' + JSON.stringify(bad) + ')');
  console.log('ok: ARM — restoring return mcMessages.length - before FAILS "at 500 rows the bot reply is not drawn"');
}

console.log('ok: S543 OM-C — live MC/MT rows are drawn at the 500-row cap');
