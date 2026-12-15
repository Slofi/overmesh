// S543 round OM-K — MC channel rows show ✓ sent and "✓ heard N×" repeats.
//
// Filip (2026-12-15): "Why is there no checkmarks under my MSGs, but they did
// get out, I received them on L2.." MeshCore channels have no receipt; the
// radio confirms the send -> status "sent"; a heard repeat bumps heard_count
// on the same row id. Old "queued" rows keep showing "·".
//
// This drives the REAL _mcMergeMessages, live mc_message branch and
// renderMcMessages in a fake DOM and pins:
//  - status "sent" renders "✓" with class msg-status sent;
//  - heard_count 2 renders "✓ heard 2×" with the tooltip
//    "Sent by the radio; heard repeated 2 times";
//  - status "queued" renders "·" (old history untouched);
//  - status "failed" renders "✗"; a DM delivered row renders "✓✓" (OM-Q);
//  - received rows are unchanged (no status line);
//  - a live SSE update of the sent row (same id, heard_count 2) redraws it;
//  - ARMED: old symbol logic FAILS "sent row: got '·', want '✓'".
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
  const paren = source.indexOf('(', m.index + m[0].length - 1);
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
  const brace = source.indexOf('{', closeParen + 1);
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

function makeEnv(source, seed, tab = 'chan:0') {
  const container = { innerHTML: '' };
  const doc = { hidden: false, getElementById: id => (id === 'mc-chat-messages' ? container : null) };
  const state = { renders: 0, alerts: [] };
  const renderSrc = extract(source, 'renderMcMessages').replace(
    'function renderMcMessages()', 'function __realRenderMcMessages()'
  );
  const liveStart = source.indexOf("    if (data.type === 'mc_message') {");
  const liveEnd = source.indexOf("    if (data.type === 'mc_status_response')", liveStart);
  assert(liveStart > 0 && liveEnd > liveStart, 'mc_message live branch must be findable');
  const liveSrc = source.slice(liveStart, liveEnd);

  const code = [
    'const __state = __stateArg; const document = __doc;',
    'let mcMessages = __seed.map(m => ({ ...m }));',
    "let currentTab = 'chat'; let chatNetwork = 'mc';",
    "let activeMcRadioId = 'mc1'; let mcChatTab = __tab;",
    'let _mcLastReconnectTs = 0;',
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
    'function _chatOnScreen() { return true; }',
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
    extract(source, '_mcMessageKey'),
    extract(source, '_mcMessagesForChatTab'),
    extract(source, '_mcMergeMessages'),
    renderSrc,
    'function renderMcMessages() { __state.renders++; __realRenderMcMessages(); }',
    `function __liveOnMessage(data) {\n${liveSrc}\n}`,
    `return {
      render() { renderMcMessages(); },
      live(data) { __liveOnMessage(data); },
      list: () => mcMessages,
      state: __state, container: __container,
    };`,
  ].join('\n');
  return new Function('__stateArg', '__doc', '__seed', '__container', '__tab', code)(
    state, doc, seed, container, tab
  );
}

function statusFor(html, id) {
  const esc = String(id).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp(`<div class="msg-status ([^"]*)" data-msgid="${esc}"([^>]*)>([^<]*)</div>`);
  const m = re.exec(html);
  if (!m) return null;
  return { cls: m[1], attrs: m[2], text: m[3] };
}

const rows = [
  { type: 'mc_message', network: 'mc', id: 'k-sent', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'me', from_name: 'Me', text: 'sent row',
    ts: 1001, sent: true, status: 'sent' },
  { type: 'mc_message', network: 'mc', id: 'k-heard', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'me', from_name: 'Me', text: 'heard row',
    ts: 1002, sent: true, status: 'sent', heard_count: 2,
    rx_copies: [{ path: 'aa', path_len: 1, path_hash_size: 1 },
                { path: 'bb', path_len: 1, path_hash_size: 1 }] },
  { type: 'mc_message', network: 'mc', id: 'k-queued', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'me', from_name: 'Me', text: 'old queued row',
    ts: 1003, sent: true, status: 'queued' },
  { type: 'mc_message', network: 'mc', id: 'k-failed', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'me', from_name: 'Me', text: 'failed row',
    ts: 1004, sent: true, status: 'failed' },
  { type: 'mc_message', network: 'mc', id: 'k-dm', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'me', to_id: 'ddeeff00', to_name: 'Peer',
    text: 'dm row', ts: 1005, sent: true, status: 'delivered', ack_timeout_s: 12 },
  { type: 'mc_message', network: 'mc', id: 'k-rx', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'aabbccdd', from_name: 'Peer',
    text: 'Peer: received row', ts: 1006, sent: false },
];

function statusErrors(source) {
  const env = makeEnv(source, rows);
  env.render();
  const html = env.container.innerHTML;
  const errs = [];
  const sent = statusFor(html, 'k-sent');
  if (!sent) errs.push("sent row: got no status div, want '✓'");
  else if (sent.cls !== 'sent') errs.push(`sent row: got class ${sent.cls}, want 'sent'`);
  else if (sent.text !== '✓') errs.push(`sent row: got '${sent.text}', want '✓'`);

  const heard = statusFor(html, 'k-heard');
  if (!heard) errs.push("heard row: got no status div, want '✓ heard 2×'");
  else {
    if (heard.cls !== 'sent') errs.push(`heard row: got class ${heard.cls}, want 'sent'`);
    if (heard.text !== '✓ heard 2×') errs.push(`heard row: got '${heard.text}', want '✓ heard 2×'`);
    if (!heard.attrs.includes('title="Sent by the radio; heard repeated 2 times"')) {
      errs.push(`heard row: got attrs ${heard.attrs}, want tooltip "Sent by the radio; heard repeated 2 times"`);
    }
  }

  const queued = statusFor(html, 'k-queued');
  if (!queued) errs.push("queued row: got no status div, want '·'");
  else if (queued.cls !== 'queued') errs.push(`queued row: got class ${queued.cls}, want 'queued'`);
  else if (queued.text !== '·') errs.push(`queued row: got '${queued.text}', want '·'`);

  const failed = statusFor(html, 'k-failed');
  if (!failed) errs.push("failed row: got no status div, want '✗'");
  else if (failed.text !== '✗') errs.push(`failed row: got '${failed.text}', want '✗'`);

  const dmEnv = makeEnv(source, rows.filter(r => r.subtype === 'dm'), 'dm:ddeeff00');
  dmEnv.render();
  const dm = statusFor(dmEnv.container.innerHTML, 'k-dm');
  if (!dm) errs.push("DM delivered row: got no status div, want '✓✓'");
  else if (dm.cls !== 'delivered' || dm.text !== '✓✓') {
    errs.push(`DM delivered row: got class ${dm.cls} text '${dm.text}', want delivered / '✓✓'`);
  }

  if (statusFor(html, 'k-rx') !== null) errs.push('received row: got a status div, want none (unchanged)');
  return errs;
}

// ── 1. Static rendering of every status ────────────────────────────────────
{
  const errs = statusErrors(src);
  assert(errs.length === 0, errs.join('; '));
  console.log('ok: sent ✓, heard 2× + tooltip, queued ·, failed ✗, DM delivered ✓✓, received unchanged');
}

// ── 2. A live SSE update of the sent row redraws "✓ heard 2×" ───────────────
{
  const env = makeEnv(src, rows);
  env.render();
  assert((statusFor(env.container.innerHTML, 'k-heard') || {}).text === '✓ heard 2×',
    'setup: heard row starts at 2×');
  const before = env.state.renders;
  env.live({
    type: 'mc_message', network: 'mc', id: 'k-sent', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'me', from_name: 'Me', text: 'sent row',
    ts: 1001, sent: true, status: 'sent', heard_count: 1,
    rx_copies: [{ path: 'aa', path_len: 1, path_hash_size: 1 }],
  });
  assert(env.state.renders > before, 'a sent-row SSE update must redraw the chat');
  const sent = statusFor(env.container.innerHTML, 'k-sent');
  assert(sent && sent.text === '✓ heard 1×',
    `live update: got '${sent && sent.text}', want '✓ heard 1×'`);
  assert(env.state.alerts.length === 0, `sent update must not reach the bell (got ${env.state.alerts.length})`);
  console.log('ok: live sent-row update redraws the new heard count');
}

// ── 3. CSS: delivered accent, sent not accented (OM-Q) ─────────────────────
{
  const css = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8');
  assert(/\.msg-status\.delivered\s*\{\s*color:\s*var\(--accent\);\s*\}/.test(css),
    'CSS must keep .msg-status.delivered accented');
  assert(/\.msg-status\.sent\s*\{\s*color:\s*var\(--text\);\s*\}/.test(css),
    'CSS must render .msg-status.sent in normal text, not the delivered accent');
  console.log('ok: delivered is accented, sent is plain');
}

// ── ARM: old status logic must FAIL sent/queued got-want ────────────────────
{
  const startMarker = '        const rawTimeout = Number(m.ack_timeout_s);';
  const endMarker = '        const statusHtml = ';
  const start = src.indexOf(startMarker);
  const end = src.indexOf(endMarker, start);
  assert(start > 0 && end > start, 'ARM setup: status block not found');
  const oldBlock = [
    "        const statusSymbol = m.status === 'delivered' ? '✓' : m.status === 'failed' ? '✗' : '·';",
    "        const statusClass = m.status || 'pending';",
    "        const statusTitle = '';",
  ].join('\n') + '\n';
  const badSrc = src.slice(0, start) + oldBlock + src.slice(end);
  assert(badSrc !== src, 'ARM setup: could not restore the old symbol logic');
  const badErrs = statusErrors(badSrc);
  const sentErr = badErrs.find(e => /sent row: got '·', want '✓'/.test(e)) || '';
  assert(sentErr === "sent row: got '·', want '✓'",
    'ARM: old status logic must FAIL "sent row: got \'·\', want \'✓\'", got ' + JSON.stringify(badErrs));
  console.log("ok: ARM — old status logic FAILS: " + sentErr);
}

console.log('ok: S543 OM-K — MC channel sent tick and heard repeats render right');
