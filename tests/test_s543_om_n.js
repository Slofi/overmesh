// S543 round OM-N — a RECEIVED path must never become the contact's stored
// OUTGOING route.
//
// Filip (2026-12-15): the MC path editor for SI-STA-PRO showed "Current stored
// route: Via SI-Donačka gora -> ... -> SI-LJ-Dunajska5-RPT" (hop 1 near the
// contact, hop 5 near us), while the radio had NO stored route (-1 = flood).
// The path shown was a RECEIVED DM's path (sender -> us), written into the
// contact's out_path* fields by the live mc_message handler. Pressing Save
// would have stored the reversed path on the radio.
//
// What this test drives with the REAL functions from app.js:
//  - a live received DM with a 5-hop path leaves out_path* unchanged (-1) and
//    fills last_rx_* (both the from_id path and the embedded-name fallback);
//  - _mcTouchContactActivity can never write out_path* from an extra packet;
//  - the route editor for that contact starts with NO hops and "Automatic /
//    flood routing", and its Save (if pressed) would send hops: [] — never the
//    reversed received path;
//  - a server contact update with a real stored route still shows it in the
//    editor in stored order (hop 1 = nearest us), not reversed;
//  - a server contacts load repairs a polluted in-memory copy (server out_path*
//    wins, last_rx_* survives);
//  - the Nodes/History hops column shows the last-heard hop count (from
//    last_rx_path_len), not the stored route;
//  - the optional "Use last heard path (reversed)" button reverses the received
//    hops (sender->us becomes us->sender) and only fills the editor.
//
// ARMED: restoring `fc.out_path = data.path` FAILS "received path became the
// stored route"; dropping the reversal in mcRouteUseLastHeardPath FAILS "use
// last heard path must reverse sender->us to us->sender".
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

const KEY = 'aabbccddeeff';
const FULL = KEY + '00'.repeat(26);
const RX_PATH = 'fb29bc2968c7e04ac2aa';   // 5 hops x 2B, sender -> us
const RX_REVERSED = ['c2aa', 'e04a', '68c7', 'bc29', 'fb29']; // us -> sender

function floodContact(extra = {}) {
  return {
    id: KEY, full_key: FULL, long_name: 'SI-STA-PRO', type: 1,
    out_path_len: -1, out_path: '', out_path_hash_mode: -1, out_path_hash_size: null,
    ...extra,
  };
}

function buildContactEnv(contacts) {
  const doc = { getElementById: () => null };
  return new Function('__contacts', '__doc', `
    const mcContacts = __contacts;
    const mcLastStatus = {};
    let currentTab = 'nodes';
    let _senseNet = 'mt';
    const document = __doc;
    function _mcFindContact(radioId, fromId, fallbackName) {
      const dict = mcContacts[radioId] || {};
      if (fromId && fromId !== '?' && dict[fromId]) return dict[fromId];
      const nl = (fallbackName || '').toLowerCase();
      if (nl) return Object.values(dict).find(c => (c.long_name || '').toLowerCase() === nl) || null;
      return null;
    }
    function renderMcMapMarkers() {}
    function renderLive() {}
    function renderMcSensePanel() {}
    ${extract(src, '_mcNoteReceivedMessageOnContact')}
    ${extract(src, '_mcTouchContactActivity')}
    return { note: _mcNoteReceivedMessageOnContact, touch: _mcTouchContactActivity, contacts: mcContacts };
  `)(contacts, doc);
}

// ── 1. a live received DM fills last_rx_*, never out_path* ──────────────────
{
  const contact = floodContact();
  const contacts = { r1: { [KEY]: contact } };
  const env = buildContactEnv(contacts);
  const dm = {
    type: 'mc_message', radio_id: 'r1', subtype: 'dm', from_id: KEY, sent: false,
    text: 'hello', path: RX_PATH, path_len: 5, path_hash_mode: 1, path_hash_size: 2,
    rx_snr: 5.0, rx_rssi: -90,
  };
  env.note(dm);
  assert(contact.out_path_len === -1 && contact.out_path === ''
         && contact.out_path_hash_mode === -1 && contact.out_path_hash_size === null,
    'received path became the stored route: '
    + JSON.stringify({ len: contact.out_path_len, path: contact.out_path, mode: contact.out_path_hash_mode, size: contact.out_path_hash_size }));
  assert(contact.last_rx_path_len === 5 && contact.last_rx_path === RX_PATH
         && contact.last_rx_path_hash_mode === 1 && contact.last_rx_path_hash_size === 2,
    'the received path must fill last_rx_*');
  assert(contact.snr === 5 && contact.rssi === -90, 'signal still recorded from the received DM');

  // Embedded "Name: text" fallback (from_id missing): the same rule.
  const contact2 = floodContact();
  const env2 = buildContactEnv({ r1: { [KEY]: contact2 } });
  env2.note({
    type: 'mc_message', radio_id: 'r1', subtype: 'channel', from_id: '?', sent: false,
    text: 'SI-STA-PRO: hello', path: RX_PATH, path_len: 5, path_hash_mode: 1, path_hash_size: 2,
  });
  assert(contact2.out_path_len === -1 && contact2.out_path === '',
    'received path became the stored route: embedded-name fallback wrote out_path=' + contact2.out_path);
  assert(contact2.last_rx_path_len === 5 && contact2.last_rx_path === RX_PATH,
    'embedded-name fallback must fill last_rx_* instead of out_path*');

  // The activity sink itself must refuse outgoing-route fields.
  const contact3 = floodContact();
  const env3 = buildContactEnv({ r1: { [KEY]: contact3 } });
  env3.touch('r1', KEY, {
    out_path_len: 5, out_path: RX_PATH, out_path_hash_mode: 1, out_path_hash_size: 2,
    last_rx_path_len: 5, last_rx_path: RX_PATH, last_rx_path_hash_size: 2, last_rx_path_hash_mode: 1,
  });
  assert(contact3.out_path_len === -1 && contact3.out_path === '',
    'received path became the stored route: _mcTouchContactActivity wrote out_path*');
  assert(contact3.last_rx_path_len === 5 && contact3.last_rx_path === RX_PATH,
    '_mcTouchContactActivity must fill last_rx_*');

  // A sent row is our own outgoing message: no path is written either way.
  env.note({ ...dm, sent: true, from_id: 'me' });
  assert(contact.out_path_len === -1 && contact.out_path === '' && contact.last_rx_path_len === 5,
    'a sent row must not change the contact route or last_rx');
}

// ── 2. route editor reads the STORED route only; convenience reverses ───────
function buildRouteEnv(mcContacts, mcLastStatus = { r1: { name: 'R1', path_hash_mode: 2 } }) {
  const els = {
    'mc-route-actions-slot': { innerHTML: '' },
    'mc-route-summary-slot': { innerHTML: '' },
    'mc-route-hops-slot': { innerHTML: '' },
  };
  const doc = { getElementById: id => els[id] || null };
  const state = { opened: [], refreshes: 0 };
  const api = new Function('__contacts', '__status', '__doc', '__stateArg', '__els', `
    const __state = __stateArg;
    const els = __els;
    const mcContacts = __contacts;
    const mcLastStatus = __status;
    const document = __doc;
    let _mcRouteEditor = null;
    let _mcRouteDraftBaseline = null;
    function _mcRouteEditorDirty() { return false; }
    function _mcIsOwnContact() { return false; }
    function openModal(title) { __state.opened.push(title); }
    function renderMcRouteEditor() {}
    function _mcRouteDropMap() {}
    function _mcRouteRefresh() { __state.refreshes++; }
    function _resetActionModalDraft() {}
    function findMcContactByKeyPrefix(prefix, radioId) {
      const p = String(prefix || '').toLowerCase();
      return Object.values(mcContacts[radioId] || {}).find(c => String(c.full_key || c.id || '').toLowerCase().startsWith(p)) || null;
    }
    function escHtml(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
    ${extract(src, '_mcPathHashSize')}
    ${extract(src, '_mcPathHashChars')}
    ${extract(src, '_mcLastHeardPathLen')}
    ${extract(src, '_mcLastHeardHashChars')}
    ${extract(src, '_mcLastHeardRouteHopPrefixes')}
    ${extract(src, '_mcPreferredPathHashMode')}
    ${extract(src, '_mcStoredRouteHopPrefixes')}
    ${extract(src, '_mcStoredRouteSummary')}
    ${extract(src, 'openMcRouteEditor')}
    ${extract(src, 'mcRouteUseLastHeardPath')}
    ${extract(src, '_mcStoredRouteFieldsFromServer')}
    ${extract(src, '_mergeMcContactRecord')}
    ${extract(src, '_mcRouteRenderActions')}
    return {
      open: openMcRouteEditor,
      useLast: mcRouteUseLastHeardPath,
      merge: _mergeMcContactRecord,
      summary: _mcStoredRouteSummary,
      storedHops: _mcStoredRouteHopPrefixes,
      lastHeardHops: _mcLastHeardRouteHopPrefixes,
      actions: _mcRouteRenderActions,
      editor: () => _mcRouteEditor,
      state: __state,
      actionsHtml: () => els['mc-route-actions-slot'].innerHTML,
    };
  `)(mcContacts, mcLastStatus, doc, state, els);
  return api;
}

{
  // SI-STA-PRO after the fix: radio stores no route, page has only last_rx_*.
  const flood = floodContact({
    last_rx_path_len: 5, last_rx_path: RX_PATH,
    last_rx_path_hash_size: 2, last_rx_path_hash_mode: 1,
  });
  const env = buildRouteEnv({ r1: { [KEY]: flood } });
  env.open(KEY, 'r1');
  const st = env.editor();
  assert(st && Array.isArray(st.selected) && st.selected.length === 0,
    'the stored-route editor must start with no hops, got ' + JSON.stringify(st && st.selected));
  assert(env.summary(flood) === 'Automatic / flood routing',
    'the summary must say "Automatic / flood routing", got ' + env.summary(flood));
  env.actions();
  const html = env.actionsHtml();
  assert(html.includes('Set Direct Only'),
    'with no stored route, Save offers Set Direct Only (hops: []), got: ' + html);
  assert(!html.includes('Save route'),
    'Save must not offer the received path as a route to save, got: ' + html);
  assert(!html.includes('c2aa') && !html.includes('fb29'),
    'Save/hop buttons must not carry the received (reversed) path');

  // Convenience button reverses the last-heard path and fills the editor only.
  assert(html.includes('Use last heard path (reversed)'),
    'the convenience button is offered when a last-heard path exists');
  const refreshesBefore = env.state.refreshes;
  env.useLast();
  assert(JSON.stringify(st.selected) === JSON.stringify(RX_REVERSED),
    'use last heard path must reverse sender->us to us->sender: got ' + JSON.stringify(st.selected));
  assert(env.state.refreshes > refreshesBefore, 'filling the editor repaints it');
  assert(/Press Save/.test(st.statusMessage || ''), 'the button only fills the editor, it does not save');
  env.actions();
  assert(env.actionsHtml().includes('Save route'),
    'after filling, the user still presses Save');
}

{
  // A server contact with a real stored route: stored order, hop 1 nearest us.
  const near = { id: 'aabbccddeeff', full_key: 'aabbccddeeff' + '11'.repeat(26), long_name: 'HopNear', type: 2 };
  const far = { id: 'ccddeeff0011', full_key: 'ccddeeff0011' + '22'.repeat(26), long_name: 'HopFar', type: 2 };
  const target = {
    id: '1234567890ab', full_key: '1234567890ab' + '33'.repeat(26), long_name: 'Target', type: 1,
    out_path_len: 2, out_path: 'aabbccdd', out_path_hash_mode: 1, out_path_hash_size: 2,
  };
  const env = buildRouteEnv({ r1: { [near.id]: near, [far.id]: far, [target.id]: target } });
  env.open(target.id, 'r1');
  const st = env.editor();
  assert(JSON.stringify(st.selected) === JSON.stringify(['aabb', 'ccdd']),
    'the editor must keep the stored order (hop 1 nearest us): got ' + JSON.stringify(st.selected));
  assert(env.summary(target, 'r1') === 'Via HopNear → HopFar',
    'the summary must read our route in stored order, got ' + env.summary(target, 'r1'));
}

{
  // Repair: a polluted in-memory copy is replaced by the server stored route.
  const polluted = floodContact({
    out_path_len: 5, out_path: RX_PATH, out_path_hash_mode: 1, out_path_hash_size: 2,
    last_rx_path_len: 5, last_rx_path: RX_PATH, last_rx_path_hash_size: 2, last_rx_path_hash_mode: 1,
    last_heard_ts: 123,
  });
  const server = {
    id: KEY, full_key: FULL, long_name: 'SI-STA-PRO', type: 1, last_seen_ts: 100,
    out_path_len: -1, out_path: '', out_path_hash_mode: null, out_path_hash_size: null,
  };
  const env = buildRouteEnv({ r1: { [KEY]: polluted } });
  const merged = env.merge(polluted, server);
  assert(merged.out_path_len === -1 && merged.out_path === ''
         && merged.out_path_hash_mode === null && merged.out_path_hash_size === null,
    'stale client-made route survived the server load: '
    + JSON.stringify({ len: merged.out_path_len, path: merged.out_path }));
  assert(merged.last_rx_path_len === 5 && merged.last_rx_path === RX_PATH,
    'the server load must keep the separate last_rx_* fields');
}

// ── 3. the Nodes/History hops column shows the LAST-HEARD hop count ─────────
{
  const rows = [...src.matchAll(/const lastRxHops = _mcLastHeardPathLen\(c\);\n\s*const path\s*=\s*(.*?);/g)];
  assert(rows.length >= 2,
    'Nodes and History hops columns must read last_rx_path_len (found ' + rows.length + ')');
  assert(!/const path\s*=\s*c\.always_flood \? 'flood \(forced\)' : \(c\.out_path_len/.test(src),
    'a hops column still reads the stored route out_path_len');
  const evalRow = new Function('c', `
    ${extract(src, '_mcLastHeardPathLen')}
    function mcPathHopLabel(hopLen, compact = false) {
      if (hopLen === 255) return compact ? 'route' : 'Route';
      if (hopLen === 0) return compact ? 'direct' : 'Direct (0 hops)';
      if (hopLen > 0) return hopLen + ' hop' + (hopLen !== 1 ? 's' : '');
      return compact ? 'flood' : 'Flood';
    }
    const lastRxHops = _mcLastHeardPathLen(c);
    const path = ${rows[0][1]};
    return path;
  `);
  assert(evalRow({ out_path_len: -1, out_path: '', last_rx_path_len: 5 }) === '5 hops',
    'the Nodes hops column must show the last-heard hop count (5 hops), got '
    + evalRow({ out_path_len: -1, out_path: '', last_rx_path_len: 5 }));
  assert(evalRow({ out_path_len: 2, out_path: 'aabb', last_rx_path_len: null }) === '-',
    'a stored route must not masquerade as last-heard hops');
  assert(evalRow({ always_flood: true, out_path_len: -1, last_rx_path_len: 5 }) === 'flood (forced)',
    'Always flood still shows flood (forced)');
  assert(evalRow({ out_path_len: -1, out_path: '', last_rx_path_len: 0 }) === 'direct',
    'a direct reception shows direct');
}

console.log('S543 OM-N — received path never becomes the stored route: all checks passed');
