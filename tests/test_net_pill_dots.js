// S552-J: the MT / MC chat-network pills must refresh their unread dots when the
// chat network changes.
//
// Filip, S552: with new messages on both MT and MC, switching to the MT side left
// the MC dot invisible; it only came back after the MT dot was cleared. Cause:
// updateUnreadDots() hides the CURRENT network's dot, but setChatNetwork() only
// swapped the panes and the pills' .active class — it never called
// updateUnreadDots(), so both dots kept the state computed for the other side.
//
// This extracts and runs the REAL setChatNetwork(), normalizeChatNetwork() and
// updateUnreadDots() from app.js against a stub DOM/storage, and pins:
//   both unread, on MC side -> MT dot on, MC dot off;
//   switch to MT            -> MT dot off, MC dot on;
//   switch back to MC       -> MT dot on, MC dot off.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

function extract(startMarker, endMarker) {
  const start = src.indexOf(startMarker);
  assert(start >= 0, `${startMarker} not found`);
  const end = src.indexOf(endMarker, start + startMarker.length);
  assert(end > start, `${startMarker} has no end`);
  return src.slice(start, end + endMarker.length);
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
      toggle: (c, on) => {
        if (on === undefined) { cls.has(c) ? cls.delete(c) : cls.add(c); }
        else if (on) { cls.add(c); } else { cls.delete(c); }
      },
      has: c => cls.has(c),
    },
    _cls: cls,
  };
}

const STUBS = [
  // setChatNetwork() collaborators that are not the subject of this test.
  'function _closeHopPopover(){}',
  'function _loadMtChatChannels(){}',
  'function _updateMcChatRadioLabel(){}',
  'function renderMcMessages(){}',
  'function _chatScrollApply(){}',
  'function _updateMcInput(){}',
  'function _updateMtInput(){}',
  'function _isSensePanelOpen(){ return false; }',
  'function switchSenseNet(){}',
  // updateUnreadDots() collaborators (badge/persistence side effects).
  'function saveUnreadState(){}',
  'function _saveMcUnreadState(){}',
  'function _updateDocumentUnreadBadge(){}',
  // Connectivity is not under test: both networks are available.
  'let _mtStatusReceived = true, _mcStatusReceived = true;',
  'function hasConnectedMtRadios(){ return true; }',
  'function hasConnectedMcRadios(){ return true; }',
];

function makeApi(store) {
  const els = {};
  const tab0 = el(), chatTab = el();
  const doc = {
    getElementById: id => (els[id] = els[id] || el()),
    querySelectorAll: sel => (sel === '.tab' ? [tab0, chatTab] : []),
  };
  const code = [
    "let chatNetwork = localStorage.getItem('chatNetwork') || 'mt';",
    "let _netChoice = localStorage.getItem('chatNetwork') || 'mt';",
    "let _senseNet = localStorage.getItem('senseNet') || _netChoice;",
    'let unreadChannels = new Set();',
    'const mcUnreadTabs = new Set();',
    'let activeRadioId = "r1", activeMcRadioId = "mc1", chatChannel = 0, mcChatTab = "chan:0";',
    ...STUBS,
    extract('function normalizeChatNetwork(', '\n  }'),
    extract('function setChatNetwork(', '\n  }'),
    extract('function updateUnreadDots(', '\n  }'),
    `return {
       get chatNetwork() { return chatNetwork; },
       setChatNetwork, updateUnreadDots,
       setMtUnread(on) { on ? unreadChannels.add(0) : unreadChannels.clear(); },
       setMcUnread(on) { on ? mcUnreadTabs.add('chan:1') : mcUnreadTabs.clear(); },
     };`,
  ].join('\n');
  const api = new Function('document', 'localStorage', code)(doc, store);
  return { api, els, chatTab };
}

const store = freshStore({ chatNetwork: 'mc' });
const { api, els, chatTab } = makeApi(store);

api.setMtUnread(true);
api.setMcUnread(true);

const mtDot = () => els['chat-net-mt'] && els['chat-net-mt']._cls.has('has-unread');
const mcDot = () => els['chat-net-mc'] && els['chat-net-mc']._cls.has('has-mc-unread');

// Dots as they stand while sitting on the MC side.
api.updateUnreadDots();
assert(api.chatNetwork === 'mc', 'test starts on the MC side');
assert(mtDot() === true, 'on the MC side the MT pill must show its unread dot');
assert(mcDot() === false, 'on the MC side the MC pill must hide its own unread dot');

// Switch to MT: the pills must recompute for the new side.
api.setChatNetwork('mt');
assert(api.chatNetwork === 'mt', 'switched to the MT side');
assert(mtDot() === false, 'on the MT side the MT pill must hide its unread dot');
assert(mcDot() === true, 'on the MT side the MC pill must show its unread dot');

// Switch back to MC: what was showing on MT must flip back.
api.setChatNetwork('mc');
assert(api.chatNetwork === 'mc', 'switched back to the MC side');
assert(mtDot() === true, 'back on MC the MT dot must be on again');
assert(mcDot() === false, 'back on MC the MC dot must be off again');

// The Chat tab keeps both dots regardless of side.
assert(chatTab._cls.has('has-unread') && chatTab._cls.has('has-mc-unread'),
  'the Chat tab still shows both unread indicators');

console.log('ok: MT/MC chat-pill unread dots refresh on every chat-network switch');
