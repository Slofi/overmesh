// S543 round OM-Q — MC DM ticks tell the truth: ✓ sent, "✓ heard N×",
// ✓✓ delivered only on the recipient's ACK, "not confirmed" after the timeout.
//
// Drives the REAL _mcMergeMessages, the live mc_message branch and
// renderMcMessages in a fake DOM and pins:
//  - sent DM -> "✓" (class sent, tooltip names the ACK wait);
//  - sent + heard_count 2 -> "✓ heard 2×" (existing tooltip);
//  - ACK-confirmed delivered -> "✓✓" (class delivered, accent);
//  - not_confirmed -> "not confirmed" (class not_confirmed, muted) with the
//    exact tooltip "No acknowledgement from the recipient within 12 s; it may
//    still have arrived";
//  - failed -> "✗";
//  - legacy "delivered" row (no ACK marker) keeps the single ✓ (sent), never ✓✓;
//  - a live SSE update of the sent row redraws ✓✓ delivered / not confirmed;
//  - the client never forces DM sends to "delivered";
//  - CSS: delivered accent, sent plain, not_confirmed muted;
//  - ARMED: collapsing delivered to a single ✓ FAILS "delivered row: got '✓', want '✓✓'".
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

function makeEnv(source, seed, tab = 'dm:ddeeff00') {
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

const dmRows = [
  { type: 'mc_message', network: 'mc', id: 'q-sent', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'me', to_id: 'ddeeff00', to_name: 'Peer',
    text: 'sent dm', ts: 1001, sent: true, status: 'sent', ack_timeout_s: 12 },
  { type: 'mc_message', network: 'mc', id: 'q-heard', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'me', to_id: 'ddeeff00', to_name: 'Peer',
    text: 'heard dm', ts: 1002, sent: true, status: 'sent', ack_timeout_s: 12,
    heard_count: 2, rx_copies: [{ path: 'aa', path_len: 1, path_hash_size: 1 },
                                { path: 'bb', path_len: 1, path_hash_size: 1 }] },
  { type: 'mc_message', network: 'mc', id: 'q-delivered', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'me', to_id: 'ddeeff00', to_name: 'Peer',
    text: 'delivered dm', ts: 1003, sent: true, status: 'delivered', ack_timeout_s: 12 },
  { type: 'mc_message', network: 'mc', id: 'q-notconfirmed', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'me', to_id: 'ddeeff00', to_name: 'Peer',
    text: 'unconfirmed dm', ts: 1004, sent: true, status: 'not_confirmed', ack_timeout_s: 12 },
  { type: 'mc_message', network: 'mc', id: 'q-failed', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'me', to_id: 'ddeeff00', to_name: 'Peer',
    text: 'failed dm', ts: 1005, sent: true, status: 'failed' },
  { type: 'mc_message', network: 'mc', id: 'q-legacy', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'me', to_id: 'ddeeff00', to_name: 'Peer',
    text: 'old delivered dm', ts: 1006, sent: true, status: 'delivered',
    legacy_delivered: true },
  { type: 'mc_message', network: 'mc', id: 'q-rx', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'ddeeff00', from_name: 'Peer',
    text: 'Peer: received row', ts: 1007, sent: false },
];

const channelRows = [
  { type: 'mc_message', network: 'mc', id: 'q-chan-heard', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'channel', channel: 0, from_id: 'me', from_name: 'Me', text: 'channel row',
    ts: 1001, sent: true, status: 'sent', heard_count: 1,
    rx_copies: [{ path: 'aa', path_len: 1, path_hash_size: 1 }] },
];

function statusErrors(source) {
  const env = makeEnv(source, dmRows);
  env.render();
  const html = env.container.innerHTML;
  const errs = [];
  const sent = statusFor(html, 'q-sent');
  if (!sent) errs.push("sent row: got no status div, want '✓'");
  else {
    if (sent.cls !== 'sent') errs.push(`sent row: got class ${sent.cls}, want 'sent'`);
    if (sent.text !== '✓') errs.push(`sent row: got '${sent.text}', want '✓'`);
    if (!sent.attrs.includes('title="Sent by the radio; waiting for the recipient\'s acknowledgement"')) {
      errs.push(`sent row: got attrs ${sent.attrs}, want tooltip naming the ACK wait`);
    }
  }

  const heard = statusFor(html, 'q-heard');
  if (!heard) errs.push("heard row: got no status div, want '✓ heard 2×'");
  else {
    if (heard.cls !== 'sent') errs.push(`heard row: got class ${heard.cls}, want 'sent'`);
    if (heard.text !== '✓ heard 2×') errs.push(`heard row: got '${heard.text}', want '✓ heard 2×'`);
    if (!heard.attrs.includes('title="Sent by the radio; heard repeated 2 times"')) {
      errs.push(`heard row: got attrs ${heard.attrs}, want repeated-2-times tooltip`);
    }
  }

  const delivered = statusFor(html, 'q-delivered');
  if (!delivered) errs.push("delivered row: got no status div, want '✓✓'");
  else {
    if (delivered.cls !== 'delivered') errs.push(`delivered row: got class ${delivered.cls}, want 'delivered'`);
    if (delivered.text !== '✓✓') errs.push(`delivered row: got '${delivered.text}', want '✓✓'`);
    if (!delivered.attrs.includes('title="Delivered: the recipient acknowledged this message"')) {
      errs.push(`delivered row: got attrs ${delivered.attrs}, want delivered tooltip`);
    }
  }

  const nc = statusFor(html, 'q-notconfirmed');
  if (!nc) errs.push("not confirmed row: got no status div, want 'not confirmed'");
  else {
    if (nc.cls !== 'not_confirmed') errs.push(`not confirmed row: got class ${nc.cls}, want 'not_confirmed'`);
    if (nc.text !== 'not confirmed') errs.push(`not confirmed row: got '${nc.text}', want 'not confirmed'`);
    if (!nc.attrs.includes('title="No acknowledgement from the recipient within 12 s; it may still have arrived"')) {
      errs.push(`not confirmed row: got attrs ${nc.attrs}, want exact timeout tooltip`);
    }
  }

  const failed = statusFor(html, 'q-failed');
  if (!failed) errs.push("failed row: got no status div, want '✗'");
  else {
    if (failed.cls !== 'failed') errs.push(`failed row: got class ${failed.cls}, want 'failed'`);
    if (failed.text !== '✗') errs.push(`failed row: got '${failed.text}', want '✗'`);
    if (!failed.attrs.includes('title="Send failed: the radio did not accept the message"')) {
      errs.push(`failed row: got attrs ${failed.attrs}, want failed tooltip`);
    }
  }

  const legacy = statusFor(html, 'q-legacy');
  if (!legacy) errs.push("legacy row: got no status div, want '✓'");
  else {
    if (legacy.text !== '✓') errs.push(`legacy row: got '${legacy.text}', want '✓' (never ✓✓)`);
    if (legacy.cls !== 'sent') errs.push(`legacy row: got class ${legacy.cls}, want 'sent'`);
    if (!legacy.attrs.includes('older row')) {
      errs.push(`legacy row: got attrs ${legacy.attrs}, want older-row tooltip`);
    }
  }

  if (statusFor(html, 'q-rx') !== null) errs.push('received row: got a status div, want none');

  const chEnv = makeEnv(source, channelRows, 'chan:0');
  chEnv.render();
  const ch = statusFor(chEnv.container.innerHTML, 'q-chan-heard');
  if (!ch) errs.push("channel heard row: got no status div, want '✓ heard 1×'");
  else if (ch.cls !== 'sent' || ch.text !== '✓ heard 1×') {
    errs.push(`channel heard row: got class ${ch.cls} text '${ch.text}', want sent / '✓ heard 1×'`);
  }
  return errs;
}

// ── 1. Every DM status renders right ────────────────────────────────────────
{
  const errs = statusErrors(src);
  assert(errs.length === 0, errs.join('; '));
  console.log('ok: DM sent ✓, heard 2×, delivered ✓✓, not confirmed + tooltip, failed ✗, legacy ✓');
}

// ── 2. Live SSE updates redraw delivered and not confirmed ─────────────────
{
  const env = makeEnv(src, dmRows);
  env.render();
  assert((statusFor(env.container.innerHTML, 'q-sent') || {}).text === '✓',
    'setup: sent row starts at ✓');
  env.live({
    type: 'mc_message', network: 'mc', id: 'q-sent', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'me', to_id: 'ddeeff00', to_name: 'Peer',
    text: 'sent dm', ts: 1001, sent: true, status: 'delivered', ack_timeout_s: 12,
  });
  const delivered = statusFor(env.container.innerHTML, 'q-sent');
  assert(delivered && delivered.cls === 'delivered' && delivered.text === '✓✓',
    `live ACK update: got class ${delivered && delivered.cls} text '${delivered && delivered.text}', want delivered / '✓✓'`);

  const env2 = makeEnv(src, dmRows);
  env2.render();
  env2.live({
    type: 'mc_message', network: 'mc', id: 'q-sent', radio_id: 'mc1', radio_name: 'MC1',
    subtype: 'dm', channel: 0, from_id: 'me', to_id: 'ddeeff00', to_name: 'Peer',
    text: 'sent dm', ts: 1001, sent: true, status: 'not_confirmed', ack_timeout_s: 12,
  });
  const nc = statusFor(env2.container.innerHTML, 'q-sent');
  assert(nc && nc.cls === 'not_confirmed' && nc.text === 'not confirmed',
    `live timeout update: got class ${nc && nc.cls} text '${nc && nc.text}', want not_confirmed / 'not confirmed'`);
  console.log('ok: live updates redraw ✓✓ delivered and not confirmed');
}

// ── 3. The client never forces a DM send to delivered ───────────────────────
{
  assert(!/const okStatus = kind === 'dm' \? 'delivered'/.test(src),
    'MC DM sends must not be forced to delivered in the client');
  assert(src.includes('const okStatus = \'sent\';'),
    'MC send fallback status must be sent (the server is the truth)');
  console.log('ok: client DM send falls back to sent');
}

// ── 4. CSS: delivered accent, not_confirmed muted, sent plain ───────────────
{
  const css = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8');
  assert(/\.msg-status\.delivered\s*\{\s*color:\s*var\(--accent\);\s*\}/.test(css),
    'CSS must accent .msg-status.delivered');
  assert(/\.msg-status\.not_confirmed\s*\{\s*color:\s*var\(--muted\);\s*\}/.test(css),
    'CSS must mute .msg-status.not_confirmed');
  assert(/\.msg-status\.sent\s*\{\s*color:\s*var\(--text\);\s*\}/.test(css),
    'CSS must keep .msg-status.sent plain');
  console.log('ok: CSS accents delivered, mutes not confirmed, keeps sent plain');
}

// ── ARM: collapsing delivered to a single tick must FAIL ────────────────────
{
  const needle = "          statusSymbol = '✓✓';";
  assert(src.includes(needle), 'ARM setup: delivered symbol line not found');
  const badSrc = src.replace(needle, "          statusSymbol = '✓';");
  const badErrs = statusErrors(badSrc);
  const err = badErrs.find(e => /delivered row: got '✓', want '✓✓'/.test(e)) || '';
  assert(err === "delivered row: got '✓', want '✓✓'",
    'ARM: single-tick delivered must FAIL "delivered row: got \'✓\', want \'✓✓\'", got ' + JSON.stringify(badErrs));
  console.log('ok: ARM — single-tick delivered FAILS: ' + err);
}

console.log('ok: S543 OM-Q — MC DM ticks tell the truth');
