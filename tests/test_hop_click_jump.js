// S542 round H (Filip, 2026-12-14): a click on a hop (RPTR name) jumps to it.
//
// The Map/Sense activity popup renders Via rows, a hop list and alternate-copy
// hop rows; the Chat hop-list popover renders the hop rows of a message badge.
// Clicking a hop name now focuses that repeater on the map (MC) or opens the
// repeater's chat pop-up (MT/MC), always using the exact contact the row showed
// (stamped on the row) instead of resolving again and possibly picking a
// different repeater. A hop without a position/contact is not clickable.
//
// Runs the REAL renderers and handlers extracted from static/js/app.js.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const css = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8');

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}
function eq(got, want, what) {
  assert(got === want, `${what}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`);
}
function extract(name, endMarker = '\n  }') {
  const start = src.indexOf(`function ${name}(`);
  assert(start >= 0, `${name}() not found in app.js`);
  const end = src.indexOf(endMarker, start);
  assert(end > start, `${name}() has no end marker`);
  return src.slice(start, end + endMarker.length);
}
function attr(html, name) {
  const m = html.match(new RegExp(`${name}="([^"]*)"`));
  return m ? m[1] : null;
}
function decodeAttr(s) {
  return String(s || '').replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
}

// ── 1. Sense: Via-row name control (H1a + H3) ──────────────────────────────
const senseCode = [
  'let _mcShownPathByEntry = new WeakMap();',
  'let _mcLogPinnedIdx = null;',
  'let _mcSenseLogEntries = [];',
  'const mapEvents = [];',
  'let lookupCalls = 0;',
  'let freshCalls = 0;',
  'const hlEvents = [];',
  'const timers = [];',
  'function escHtml(s) { if (s == null) return ""; return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }',
  'function findMcContactByKeyPrefix() { lookupCalls++; return null; }',
  'function _distanceLabel(km) { return km.toFixed(1) + " km"; }',
  'function _mcFreshPath() { freshCalls++; return null; }',
  'function showMcHoverPath(p, on) { mapEvents.push("path:" + (on ? "on" : "off") + ":" + (p && p.tag || "")); }',
  'function renderMcSenseLog() { mapEvents.push("render"); }',
  'function centerMcOnMap(lat, lon) { mapEvents.push("center:" + lat + "," + lon); }',
  extract('_mcRememberShownPath'),
  extract('_mcRawHopHashesForEntry'),
  extract('_mcSortedPathHops'),
  extract('_mcHopGpsPoint'),
  extract('_mcHopRowTarget'),
  extract('_mcCenterMapOnHop'),
  extract('_mcHopNameHtml'),
  extract('_mcFocusLogHop'),
  extract('_mcLogHopListHtml'),
  extract('_mcHopConfidenceLabel'),
  extract('_mcAltCopyHopsHtml'),
  `return {
     state: () => ({ pinned: _mcLogPinnedIdx, freshCalls, lookupCalls }),
     setEntries: list => { _mcSenseLogEntries = list; },
     remember: _mcRememberShownPath,
     nameHtml: _mcHopNameHtml,
     focus: _mcFocusLogHop,
     hopList: _mcLogHopListHtml,
     altHops: _mcAltCopyHopsHtml,
     rowTarget: _mcHopRowTarget,
     mapEvents, hlEvents, timers,
     resetCounters: () => { lookupCalls = 0; freshCalls = 0; mapEvents.length = 0; hlEvents.length = 0; },
   };`,
].join('\n');

const senseMarkers = {
  c1: { getLatLng: () => ({ lat: 46.06, lng: 14.49 }), openPopup: () => senseCodeMarkersEvents.mapEvents.push('popup:c1') },
  c2: { getLatLng: () => ({ lat: 46.07, lng: 14.51 }), openPopup: () => senseCodeMarkersEvents.mapEvents.push('popup:c2') },
};
const senseCodeMarkersEvents = {};
const senseLeaflet = { getZoom: () => 10, setView: (ll, z) => senseCodeMarkersEvents.mapEvents.push(`setView:${ll.lat},${ll.lng}@${z}`) };
function senseHighlight(id, on) { senseCodeMarkersEvents.hlEvents.push(`${on ? 'on' : 'off'}:${id}`); }
const sense = new Function(
  'mcMapMarkerById', 'leafletMap', 'highlightMcContact', 'setTimeout',
  senseCode
)(senseMarkers, senseLeaflet, senseHighlight, (fn, ms) => { sense.timers.push(ms); fn(); });
senseCodeMarkersEvents.mapEvents = sense.mapEvents;
senseCodeMarkersEvents.hlEvents = sense.hlEvents;

const contactWithPos = { contact: { id: 'c1', long_name: 'RPTR ONE', latitude: 46.06, longitude: 14.49 } };
const contactNoPos = { contact: { id: 'c9', long_name: 'RPTR NINE' } };

// Via row's name HTML: with a position -> button + link style + stamped contact.
const viaBtn = sense.nameHtml(
  { hash: 'aa11', contactId: 'c1', name: 'RPTR ONE', pointIndex: 1 },
  'RPTR ONE', 3, { radioId: 'r1' },
  { points: [[46.05, 14.48], [46.06, 14.49]], hops: [] }
);
assert(/^<button /.test(viaBtn), `a positioned Via hop must be a keyboard-focusable button, got: ${viaBtn}`);
assert(/class="[^"]*msg-sender-link[^"]*mc-hop-link/.test(viaBtn), `the button must carry the existing link style, got: ${viaBtn}`);
eq(attr(viaBtn, 'data-contact-id'), 'c1', 'Via button contact id (got/want)');
eq(attr(viaBtn, 'data-lat'), '46.06', 'Via button latitude (got/want)');
eq(attr(viaBtn, 'data-lon'), '14.49', 'Via button longitude (got/want)');
assert(viaBtn.includes('_mcFocusLogHop(3,-1,event)'), `Via button must call the focus path with the row entry, got: ${viaBtn}`);

// Via row with no position: plain text, no pointer cursor, tooltip.
const viaNoPos = sense.nameHtml(
  { hash: 'aa11', contactId: 'c9', name: 'RPTR NINE', pointIndex: 5 },
  'RPTR NINE', 3, { radioId: 'r1' },
  { points: [[46.05, 14.48]], hops: [] }
);
assert(!/<button|onclick=/.test(viaNoPos), `a Via hop with no position must not be clickable, got: ${viaNoPos}`);
assert(viaNoPos.includes('title="No known position"'), `a Via hop with no position must say so, got: ${viaNoPos}`);
assert(/class="mc-hop-nopos"/.test(viaNoPos), `a Via hop with no position must not use the pointer link style, got: ${viaNoPos}`);

// A hash that matches no contact is not clickable either.
const viaUnknown = sense.nameHtml(null, 'ffff', 3, { radioId: 'r1' }, { points: [[46.05, 14.48]], hops: [] });
assert(!/<button|onclick=/.test(viaUnknown), `an unmatched Via hash must not be clickable, got: ${viaUnknown}`);
assert(viaUnknown.includes('title="No known position"'), `an unmatched Via hash must say No known position, got: ${viaUnknown}`);

// ── 2. Sense: hop list rendering + click uses the row's own contact ────────
const entry = {
  kind: 'message', radioId: 'r1', hopLen: 2, rawPath: 'aa11bb22', pathHashSize: 2, _uid: 'e1',
  pathResult: {
    points: [[46.05, 14.48], [46.06, 14.49], [46.07, 14.51]],
    hops: [
      { hash: 'aa11', name: 'RPTR ONE', contactId: 'c1', pointIndex: 1 },
      { hash: 'bb22', name: 'RPTR TWO', contactId: 'c2', pointIndex: 2 },
    ],
  },
};
sense.setEntries([entry]);
const hopListHtml = sense.hopList(entry, entry.pathResult, 0);
const hopButtons = hopListHtml.match(/<button[^>]*>/g) || [];
eq(hopButtons.length, 2, 'hop list button count (got/want)');
assert(hopButtons[0].includes('data-contact-id="c1"'), `hop list row 1 must stamp its contact, got: ${hopButtons[0]}`);
assert(hopButtons[0].includes('data-lat="46.06"') && hopButtons[0].includes('data-lon="14.49"'), `hop list row 1 must stamp its point, got: ${hopButtons[0]}`);
assert(hopButtons[0].includes('_mcFocusLogHop(0,0,event)'), `hop list row 1 must pass the click event, got: ${hopButtons[0]}`);
assert(!hopButtons[0].includes('disabled'), 'a positioned hop list row must be enabled');

// A hop with no known position in the hop list is disabled with the tooltip.
const noPosPath = {
  points: [[46.05, 14.48], [46.07, 14.51]],
  hops: [{ hash: 'cc33', name: 'RPTR THREE', contactId: 'c9', pointIndex: 9 }],
};
const noPosHtml = sense.hopList({ kind: 'message', radioId: 'r1', hopLen: 1, rawPath: 'cc33', pathHashSize: 2 }, noPosPath, 0);
assert(!/<button[^>]*onclick=/.test(noPosHtml), `a position-less hop list row must not be clickable, got: ${noPosHtml}`);
assert(noPosHtml.includes('disabled title="No known position"'), `a position-less hop list row must be disabled with No known position, got: ${noPosHtml}`);

// A raw hash with no contact is disabled too (never clickable).
const unknownHtml = sense.hopList({ kind: 'message', radioId: 'r1', hopLen: 1, rawPath: 'ffff', pathHashSize: 2 }, null, 0);
assert(!/<button[^>]*onclick=/.test(unknownHtml), `an unmatched hop hash must not be clickable, got: ${unknownHtml}`);
assert(unknownHtml.includes('disabled title="No known position"'), `an unmatched hop hash must say No known position, got: ${unknownHtml}`);

// Clicking row 1: uses the stamped c1 (marker popup + highlight), draws the
// remembered path, and NEVER calls the resolver/fresh path again.
sense.remember(entry, entry.pathResult);
sense.resetCounters();
const clickEv = {
  stopPropagation() {},
  currentTarget: { dataset: { contactId: 'c1', lat: '46.06', lon: '14.49' } },
};
sense.focus(0, 0, clickEv);
eq(sense.state().lookupCalls, 0, 'hop-list click contact lookups (same resolution, no second lookup)');
eq(sense.state().freshCalls, 0, 'hop-list click _mcFreshPath calls (no second lookup)');
eq(sense.state().pinned, 0, 'hop-list click pins the entry');
assert(sense.mapEvents.includes('path:on:'), `hop-list click must show the remembered path, got ${JSON.stringify(sense.mapEvents)}`);
assert(sense.mapEvents.includes('setView:46.06,14.49@14'), `hop-list click must centre on the row contact, got ${JSON.stringify(sense.mapEvents)}`);
assert(sense.mapEvents.includes('popup:c1'), `hop-list click must open the row marker popup, got ${JSON.stringify(sense.mapEvents)}`);
eq(sense.hlEvents.join(','), 'on:c1,off:c1', 'hop-list click brief highlight of the row contact (got/want)');
assert(sense.timers.includes(1600), `highlight must be brief (1600 ms), got ${JSON.stringify(sense.timers)}`);

// The Via row's clicked button carries those same stamped values into focus.
sense.resetCounters();
const viaClickEv = {
  stopPropagation() {},
  currentTarget: { dataset: {
    contactId: decodeAttr(attr(viaBtn, 'data-contact-id')),
    lat: decodeAttr(attr(viaBtn, 'data-lat')),
    lon: decodeAttr(attr(viaBtn, 'data-lon')),
  } },
};
sense.focus(0, -1, viaClickEv);
eq(sense.state().lookupCalls, 0, 'Via row click contact lookups (same resolution, no second lookup)');
eq(sense.state().freshCalls, 0, 'Via row click _mcFreshPath calls (no second lookup)');
assert(sense.mapEvents.includes('setView:46.06,14.49@14'), `Via row click must centre on the row contact, got ${JSON.stringify(sense.mapEvents)}`);
assert(sense.mapEvents.includes('popup:c1'), `Via row click must open the row marker popup, got ${JSON.stringify(sense.mapEvents)}`);
eq(sense.hlEvents.join(','), 'on:c1,off:c1', 'Via row click brief highlight of the row contact (got/want)');

// ── 3. Sense: alternate-copy hop rows render stamped contacts + hover keep ──
const altCode = [
  'let lookupCalls = 0;',
  'function escHtml(s) { if (s == null) return ""; return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }',
  'function _mcSenseRadioPos() { return [46.04, 14.50]; }',
  'function _mcPickPathHopResolution(hash) { lookupCalls++; return hash === "86a8" ? { contact: { id: "c1", long_name: "RPTR ONE", latitude: 46.06, longitude: 14.49 } } : (hash === "ead8" ? { contact: { id: "c9", long_name: "RPTR NINE" } } : null); }',
  'function findMcContactByKeyPrefix(hash) { lookupCalls++; return null; }',
  extract('_mcHopConfidenceLabel'),
  extract('_mcAltCopyHopsHtml'),
  `return { html: _mcAltCopyHopsHtml, getLookups: () => lookupCalls };`,
].join('\n');
const alt = new Function(altCode)();
const altHtml = alt.html(
  { path: '86a8ead8', path_len: 2, path_hash_size: 2 },
  { kind: 'message', radioId: 'mc1', lat: 46.05, lon: 14.50 }, 4, 1
);
const altBtn = (altHtml.match(/<button[^>]*>/g) || [])[0] || '';
assert(altBtn, `the positioned alternate hop must be a button, got: ${altHtml}`);
assert(altBtn.includes('mc-hop-focus mc-alt-hop-btn'), `alternate hop must keep the hop-chip style, got: ${altBtn}`);
assert(altBtn.includes('data-contact-id="c1"'), `alternate hop must stamp its resolved contact, got: ${altBtn}`);
assert(altBtn.includes('data-lat="46.06"') && altBtn.includes('data-lon="14.49"'), `alternate hop must stamp its resolved point, got: ${altBtn}`);
assert(altBtn.includes('_mcFocusAltCopyHop(event,4,1,0)'), `alternate hop click must keep its handler signature, got: ${altBtn}`);
assert(altBtn.includes('onmouseenter="_mcAltHopLabel(') && altBtn.includes('onmouseleave="_mcAltHopLabel('),
  `alternate hop must keep the hover label raise, got: ${altBtn}`);
const altPlain = (altHtml.match(/<div class="mc-alt-hop"[^>]*>/g) || [])[0] || '';
assert(altPlain, `the position-less alternate hop must stay a plain div, got: ${altHtml}`);
assert(altPlain.includes('title="No known position"'), `position-less alternate hop must say No known position, got: ${altPlain}`);
assert(!/onclick="_mcFocusAltCopyHop/.test(altPlain), 'position-less alternate hop must not carry a focus click');
assert(/class="mc-alt-hop"[^>]*onclick="event\.stopPropagation\(\)"/.test(altPlain),
  `position-less alternate hop must swallow the click so it is not clickable, got: ${altPlain}`);

// CSS: non-clickable alt hop is not pointer, clickable controls are pointer.
assert(/\.mc-alt-hop\s*\{[^}]*cursor:default/.test(css), 'a non-clickable alternate hop row must not show a pointer cursor');
assert(/\.mc-hop-link\s*\{[^}]*cursor:pointer/.test(css), 'clickable Via hop names must show a pointer cursor');
assert(/\.hop-pop-row-link\s*\{[^}]*cursor:pointer/.test(css), 'clickable chat hop rows must show a pointer cursor');
assert(/\.mc-hop-focus:disabled\s*\{[^}]*cursor:default/.test(css), 'disabled hop-list rows must not show a pointer cursor');

// ── 4. Sense: alt-copy hop click pins the copy FIRST, then centres ─────────
const altClickCode = [
  'let _mcSenseLogEntries = [];',
  'let _mcLogPinnedIdx = null;',
  'let _mcAltPathPinned = null;',
  'let _mcEntryUidSeq = 0;',
  'const events = [];',
  'let contactLookups = 0;',
  'const entry = { kind: "message", radioId: "mc1", lat: 46.05, lon: 14.50, uid: "E", rx_copies: [{ path: "aa", path_len: 1, path_hash_size: 1 }, { path: "86a8", path_len: 1, path_hash_size: 2 }] };',
  '_mcSenseLogEntries = [entry];',
  'function _mcShowAltCopyPath(idx, copyIdx, domIdx) { events.push("pin-copy:" + copyIdx); return { points: [[1,2],[3,4]] }; }',
  'function _mcSetAltCopyActive(domIdx, copyIdx) { events.push("active:" + copyIdx); }',
  'function _mcAltCopyHopContact() { contactLookups++; return { id: "WRONG", long_name: "WRONG RPTR", latitude: 1, longitude: 2 }; }',
  'function centerMcOnMap(lat, lon) { events.push("center:" + lat + "," + lon); }',
  'function highlightMcContact(id, on) { events.push("hl:" + on + ":" + id); }',
  'const leafletMap = { getZoom: () => 10, setView: (ll, z) => events.push("setView:" + ll.lat + "," + ll.lng + "@" + z) };',
  'const mcMapMarkerById = { c1: { getLatLng: () => ({ lat: 46.06, lng: 14.49 }), openPopup: () => events.push("popup:c1") } };',
  'const document = { querySelectorAll: () => [] };',
  extract('_mcRxCopyKey'),
  extract('_mcAltPathCopies'),
  extract('_mcEntryUid'),
  extract('_mcEntryUidFromEvent'),
  extract('_mcAltEntryArg'),
  extract('_mcHopRowTarget'),
  extract('_mcCenterMapOnHop'),
  extract('_mcFocusAltCopyHop'),
  `return {
     entry,
     events,
     click: (ev, idx, copyIdx, hopIdx) => _mcFocusAltCopyHop(ev, idx, copyIdx, hopIdx),
     pin: () => _mcAltPathPinned,
     logPinned: () => _mcLogPinnedIdx,
     getContactLookups: () => contactLookups,
   };`,
].join('\n');
const altClick = new Function('setTimeout', altClickCode)((fn, ms) => fn());
const blockEl = { classList: { add() {}, remove() {} } };
const altEv = {
  stopPropagation() {},
  currentTarget: {
    dataset: { contactId: 'c1', lat: '46.06', lon: '14.49' },
    closest: sel => sel === '.mc-alt-copy' ? blockEl : null,
  },
};
altClick.click(altEv, 0, 0, 0);
const pinEventIdx = altClick.events.indexOf('pin-copy:0');
const setViewIdx = altClick.events.findIndex(e => e.startsWith('setView:'));
const popupIdx = altClick.events.indexOf('popup:c1');
assert(pinEventIdx >= 0, `alt-copy hop click must pin/draw the copy first, got ${JSON.stringify(altClick.events)}`);
assert(setViewIdx > pinEventIdx, `alt-copy hop click must pin the copy BEFORE centring on the hop, got ${JSON.stringify(altClick.events)}`);
assert(popupIdx > pinEventIdx, `alt-copy hop click must open the marker popup after pinning, got ${JSON.stringify(altClick.events)}`);
assert(altClick.pin() && altClick.pin().copyIdx === 0, `alt-copy hop click must leave copy 0 pinned, got ${JSON.stringify(altClick.pin())}`);
eq(altClick.logPinned(), 0, 'alt-copy hop click pinned log index (got/want)');
eq(altClick.getContactLookups(), 0, 'alt-copy hop click must reuse the row contact, not re-resolve (got/want)');
assert(altClick.events.includes('hl:true:c1') && altClick.events.includes('hl:false:c1'),
  `alt-copy hop click must briefly highlight the row contact, got ${JSON.stringify(altClick.events)}`);

// Hover raise uses the row's stamped point too, not a second lookup.
const hoverCode = [
  'let _mcHoverHopLabels = LABELS;',
  'let lookupCalls = 0;',
  'function _mcAltEntryArg() { return { entry: { radioId: "r1" }, idx: 0 }; }',
  'function _mcAltPathCopies() { return [{ path: "86a8" }]; }',
  'function _mcAltCopyHopContact() { lookupCalls++; return { id: "WRONG", latitude: 1, longitude: 2 }; }',
  extract('_mcAltHopLabelClear'),
  extract('_mcAltHopLabel'),
  'return { hover: _mcAltHopLabel, getLookups: () => lookupCalls };',
].join('\n');
const hoverEls = [(() => { const c = new Set(); return { c, classList: { add: x => c.add(x), remove: x => c.delete(x) } }; })()];
const hoverApi = new Function('LABELS', 'leafletMap', hoverCode)(
  [{ lat: 46.06, lon: 14.49, marker: { getTooltip: () => ({ getElement: () => hoverEls[0] }) } }],
  {}
);
hoverApi.hover({ currentTarget: { dataset: { lat: '46.06', lon: '14.49' } } }, 0, 0, 0, true);
assert(hoverEls[0].c.has('mc-hop-label-hl'), 'hover must raise the drawn hop label');
eq(hoverApi.getLookups(), 0, 'hover label raise must reuse the row point, not re-resolve (got/want)');

// ── 5. Chat hop-list popover rows: MT and MC (H2 + H3) ─────────────────────
const popoverCode = [
  'let lookupCalls = 0;',
  'function escHtml(s) { if (s == null) return ""; return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }',
  'function _mtNodeName(nodeId) { const n = allNodes.find(x => x.id === nodeId); return n ? n.long_name : nodeId; }',
  'function _mcRawHopHashesForEntry(e) { return e.rawHashes || []; }',
  'function _mcSortedPathHops(p) { return (p && p.hops) || []; }',
  extract('_mtHopListRows'),
  extract('_mcHopListRows'),
  extract('_hopPopoverRowsHtml'),
  'return { mtRows: _mtHopListRows, mcRows: _mcHopListRows, html: _hopPopoverRowsHtml };',
].join('\n');

const allNodes = [
  { id: '!a1', long_name: 'MT RPTR A', radio_id: 'r1' },
  { id: '!a2', long_name: 'MT RPTR B', radio_id: 'r1' },
];
const popApi = new Function('allNodes', popoverCode)(allNodes);
// The click handler runs in its own small environment so the close and pop-up
// calls are captured in order.
const popClickCode = [
  'let events = [];',
  'function _closeHopPopover() { events.push("close"); }',
  'function openChatNodeActions(id, name) { events.push("openChatNodeActions:" + id + ":" + name); }',
  'function showMcContactPopup(ev, id, radioId, name) { events.push("showMcContactPopup:" + id + ":" + radioId + ":" + name); }',
  extract('_mcHopPopoverRowClick'),
  'return { click: _mcHopPopoverRowClick, events };',
].join('\n');
const popClick = new Function(popClickCode)();

// MT rows: cached traceroute names resolve to node ids; unknown stays raw.
const mtMeta = {
  hops: 2,
  radioId: 'r1',
  cached: { data: { routeBackIds: ['!node', '!a1', '!a2', 'local'], routeIds: ['local', '!a2', '!a1', '!node'] } },
};
const mtRows = popApi.mtRows(mtMeta, false);
eq(mtRows.length, 2, 'MT hop row count (got/want)');
eq(mtRows[0].contactId, '!a1', 'MT row 1 contact id (got/want)');
eq(mtRows[0].contactName, 'MT RPTR A', 'MT row 1 contact name (got/want)');
const mtHtml = popApi.html(mtRows);
assert(/class="hop-pop-row hop-pop-row-link"[^>]*role="button" tabindex="0"/.test(mtHtml),
  `known MT hop rows must be keyboard-focusable buttons, got: ${mtHtml}`);
assert(mtHtml.includes('onkeydown="if(event.key===\'Enter\'||event.key===\' \')'), 'MT hop row must answer Enter/Space');
assert(mtHtml.includes('data-contact-id="!a1"') && mtHtml.includes('data-contact-name="MT RPTR A"'), `MT row must stamp its contact id+name, got: ${mtHtml}`);
assert(mtHtml.includes('data-hop-net="MT"'), `MT row must mark its network, got: ${mtHtml}`);
assert(/class="hop-pop-name msg-sender-link"/.test(mtHtml), `clickable MT hop name must use the link style, got: ${mtHtml}`);
const mtUnknown = popApi.mtRows({ hops: 1, radioId: 'r1', cached: { data: { routeBackIds: ['!node', '!zz', 'local'] } } }, false);
eq(mtUnknown[0].contactId, '', 'unknown MT row contact id (got/want)');
const mtUnknownHtml = popApi.html(mtUnknown);
assert(!mtUnknownHtml.includes('role="button"'), `unknown MT hop row must not be clickable, got: ${mtUnknownHtml}`);
assert(!mtUnknownHtml.includes('data-contact-id'), `unknown MT hop row must not carry a contact, got: ${mtUnknownHtml}`);

// MC rows: non-ambiguous resolved hops carry their contact id + name + radio.
const mcResolved = {
  hops: [
    { hash: 'aa11', name: 'MC RPTR A', contactId: 'mca1', pointIndex: 1 },
    { hash: 'bb22', name: 'MC RPTR B', contactId: 'mcb2', pointIndex: 2 },
  ],
};
const mcRows = popApi.mcRows(
  { kind: 'message', radioId: 'mc1', hopLen: 2, rawPath: 'aa11bb22', pathHashSize: 2 },
  mcResolved
);
eq(mcRows[0].contactId, 'mca1', 'MC row 1 contact id (got/want)');
eq(mcRows[0].contactName, 'MC RPTR A', 'MC row 1 contact name (got/want)');
eq(mcRows[0].radioId, 'mc1', 'MC row 1 radio id (got/want)');
eq(mcRows[0].net, 'MC', 'MC row 1 network (got/want)');
const mcHtml = popApi.html(mcRows);
assert(mcHtml.includes('data-contact-id="mca1"') && mcHtml.includes('data-contact-name="MC RPTR A"') && mcHtml.includes('data-radio-id="mc1"'),
  `MC row must stamp contact id, name and radio, got: ${mcHtml}`);
// Ambiguous and unresolved rows are not clickable.
const mcAmb = popApi.mcRows(
  { kind: 'message', radioId: 'mc1', hopLen: 1, rawPath: 'cc33', pathHashSize: 2 },
  { hops: [{ hash: 'cc33', name: 'Maybe', contactId: 'mcMaybe', pointIndex: 1, ambiguous: true }] }
);
eq(mcAmb[0].contactId || '', '', 'ambiguous MC row contact id (got/want)');
assert(!popApi.html(mcAmb).includes('role="button"'), 'ambiguous MC hop row must not be clickable');

// Click: MT row opens openChatNodeActions with that row's id+name, after close.
// Build a fake click on the first MT row's stamped data.
popClick.events.length = 0;
const mtRowEl = {
  dataset: { contactId: '!a1', contactName: 'MT RPTR A', radioId: 'r1', hopNet: 'MT' },
  closest: () => null,
};
popClick.click({ currentTarget: mtRowEl, stopPropagation() {} });
eq(popClick.events.join('|'), 'close|openChatNodeActions:!a1:MT RPTR A',
  'MT popover row click sequence (got/want)');

// Click: MC row opens the MC sender pop-up with that row's id/radio/name, after close.
popClick.events.length = 0;
const mcRowEl = {
  dataset: { contactId: 'mca1', contactName: 'MC RPTR A', radioId: 'mc1', hopNet: 'MC' },
  closest: () => null,
};
popClick.click({ currentTarget: mcRowEl, stopPropagation() {} });
eq(popClick.events.join('|'), 'close|showMcContactPopup:mca1:mc1:MC RPTR A',
  'MC popover row click sequence (got/want)');

// Unknown row (no contact id) does nothing.
popClick.events.length = 0;
popClick.click({ currentTarget: { dataset: {}, closest: () => null }, stopPropagation() {} });
eq(popClick.events.length, 0, 'unknown popover row click must do nothing (got/want)');

// The source renders openChatNodeActions as the MT row pop-up (the task's H2
// check: openChatNodeActions supports MT nodes, not MC pubkey contacts).
assert(src.includes("if (net === 'MT' && typeof openChatNodeActions === 'function')"),
  'MT hop popover rows must open openChatNodeActions');
assert(src.includes('showMcContactPopup(ev || { stopPropagation() {} }, id, radioId, name)'),
  'MC hop popover rows must open the MC chat sender pop-up');

// ── 6. Source wiring for the Sense Via / trace rows and popover keyboard ───
assert(src.includes("th('Via (as heard)')") && src.includes('_mcHopNameHtml(hop, name, entryIdx, entry, entryPath)'),
  'the Via (as heard) rows must render the hop name through the shared link control');
assert(src.includes('_mcHopNameHtml(hop, hop.name || node.hash'), 'trace hop rows must use the shared link control');
assert(src.includes("_mcLogHopListHtml(entry, msgMeta.path, entryIdx)"), 'message hop list must remain wired');

console.log('ok: hop click jumps to the row contact (Sense Via/hop list/alt copy) and opens the chat pop-up (MT/MC)');
