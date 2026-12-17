// S546 round OM-LOC2 — the shared-position pin becomes OM's own Mark pin and
// offers "Note / Mark…" (existing Add Mark / Self Note dialog, NOTE tab) and
// "Add to Log" (POSITION prefill, src/js/app.js _tocPrefill).
//
// Runs the REAL helpers extracted from static/js/app.js + chat-text.js, and
// ARMED negative checks: a raw sender name in an onclick, a non-POSITION Log
// category, and a separate icon HTML copy instead of the shared helper must
// each FAIL the matching detector.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const appSrc = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const cssSrc = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8');
const chatSrc = fs.readFileSync(path.join(REPO, 'static/js/chat-text.js'), 'utf8');
const liteSrc = fs.readFileSync(path.join(REPO, 'static/js/lite.js'), 'utf8');

require(path.join(REPO, 'static/js/chat-text.js'));
const renderChatText = globalThis.OMChatText.renderChatText;

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}
function eq(got, want, what) {
  assert(got === want, `${what} (got ${JSON.stringify(got)}, want ${JSON.stringify(want)})`);
}
function extractFn(src, name) {
  const start = src.indexOf(`function ${name}(`);
  assert(start >= 0, `${name}() not found`);
  const lineStart = src.lastIndexOf('\n', start) + 1;
  const indent = (src.slice(lineStart, start).match(/^\s*/) || [''])[0];
  const endMarker = `\n${indent}}`;
  const end = src.indexOf(endMarker, start);
  assert(end > start, `${name}() has no end marker at its indentation`);
  return src.slice(start, end + endMarker.length);
}
function extractApp(name) { return extractFn(appSrc, name); }
function extractLite(name) { return extractFn(liteSrc, name); }
function decodeAttr(s) {
  return String(s || '').replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
}
function attr(tag, name) {
  const m = tag.match(new RegExp(`\\b${name}="([^"]*)"`));
  return m ? m[1] : null;
}
function tags(html) { return (html.match(/<[^>]*>/g) || []).filter(t => !/^<\//.test(t)); }

const fakeStorage = { _v: { extMapProvider: null }, getItem(k) { return this._v[k]; } };
const fakeL = { divIcon: opts => opts };
const escHtmlStub = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const fmtStub = () => '2026-12-17 14:32';

// ── 1. One pin icon helper, shared with renderWaypointMarker ────────────────
const iconApi = new Function('L', 'escHtml', [
  extractApp('_waypointMarkerIcon'),
  extractApp('_sharedPosIcon'),
  'return { wp: _waypointMarkerIcon, shared: _sharedPosIcon };',
].join('\n'))(fakeL, escHtmlStub);
const wpIcon = iconApi.wp('📍');
const sharedIcon = iconApi.shared();
eq(JSON.stringify(sharedIcon), JSON.stringify(wpIcon), 'shared-position pin output must equal renderWaypointMarker icon');
eq(sharedIcon.iconSize.join(','), '24,24', 'shared-position iconSize');
eq(sharedIcon.iconAnchor.join(','), '6,22', 'shared-position iconAnchor');
eq(sharedIcon.className, '', 'shared-position icon className');
assert(sharedIcon.html === '<div style="font-size:20px;line-height:1;filter:drop-shadow(0 1px 3px rgba(0,0,0,0.6))">📍</div>',
  'shared-position pin must be the 20 px 📍 Mark marker, got ' + sharedIcon.html);

function iconShareErrors(wpSrc, sharedSrc, outputEqual) {
  const errs = [];
  if (!/_waypointMarkerIcon\s*\(/.test(wpSrc)) errs.push('renderWaypointMarker must call _waypointMarkerIcon()');
  if (/L\.divIcon\s*\(/.test(wpSrc)) errs.push('renderWaypointMarker must use the shared helper, not its own L.divIcon');
  if (!/_waypointMarkerIcon\s*\(\s*['"]📍['"]\s*\)/.test(sharedSrc)) errs.push('_sharedPosIcon must call _waypointMarkerIcon(\'📍\')');
  if (/L\.divIcon\s*\(/.test(sharedSrc) || /font-size\s*:\s*20px/.test(sharedSrc) || /<svg\b/i.test(sharedSrc)) {
    errs.push('separate icon HTML copy instead of the shared helper');
  }
  if (!outputEqual) errs.push('icon outputs differ');
  return errs;
}
const wpSrc = extractApp('renderWaypointMarker');
const sharedIconSrc = extractApp('_sharedPosIcon');
const realIconErrors = iconShareErrors(wpSrc, sharedIconSrc, JSON.stringify(sharedIcon) === JSON.stringify(wpIcon));
assert(realIconErrors.length === 0, 'icon sharing check: ' + realIconErrors.join('; '));
const badSharedIconSrc = sharedIconSrc.replace(/_waypointMarkerIcon\s*\(\s*['"]📍['"]\s*\)/,
  "L.divIcon({ html: '<div style=\"font-size:20px\">📍</div>', className: '', iconSize: [24, 24], iconAnchor: [6, 22] })");
const armIcon = iconShareErrors(wpSrc, badSharedIconSrc, true);
assert(armIcon.includes('separate icon HTML copy instead of the shared helper'),
  'ARM must catch a separate icon HTML copy, got: ' + JSON.stringify(armIcon));
console.log('ARMED ok: separate icon HTML copy -> FAIL ("separate icon HTML copy instead of the shared helper")');

// ── 2. Popup map link follows extMapProvider via the same helper ────────────
const mapApi = new Function('localStorage', 'escHtml', [
  extractApp('_extMapUrl'),
  extractApp('_sharedPosPopupHtml'),
  'return { url: _extMapUrl, popup: _sharedPosPopupHtml };',
].join('\n'))(fakeStorage, escHtmlStub);
assert(/_extMapUrl\s*\(/.test(wpSrc), 'renderWaypointMarker must use _extMapUrl()');
assert(/_extMapUrl\s*\(/.test(extractApp('_sharedPosPopupHtml')), '_sharedPosPopupHtml must use _extMapUrl()');
assert(!/maps\.google\.com/.test(wpSrc) && !/openstreetmap\.org/.test(wpSrc),
  'renderWaypointMarker must not construct map links itself');
fakeStorage._v.extMapProvider = null;
const osmUrl = mapApi.url(46.04201, 14.50451);
eq(osmUrl, 'https://www.openstreetmap.org/?mlat=46.04201&mlon=14.50451&zoom=15#map=15/46.04201/14.50451', 'OSM map link');
const osmPopup = mapApi.popup(46.04201, 14.50451, 'Alice · 14:32');
assert(decodeAttr(attr(tags(osmPopup).find(t => /^<a\b/.test(t)) || '', 'href')) === osmUrl,
  'popup map link must be the OSM link');
fakeStorage._v.extMapProvider = 'google';
const googleUrl = mapApi.url(46.04201, 14.50451);
eq(googleUrl, 'https://maps.google.com/?q=' + encodeURIComponent('46.04201,14.50451'), 'Google map link');
const googlePopup = mapApi.popup(46.04201, 14.50451, 'Alice · 14:32');
assert(googlePopup.includes(googleUrl.replace(/&/g, '&amp;')) || googlePopup.includes(googleUrl),
  'popup map link must follow extMapProvider=google');
fakeStorage._v.extMapProvider = null;

// ── 3. Popup actions: both buttons, OM style, >= 30 px, under coordinates ───
assert(osmPopup.includes('>Note / Mark…</button>'), 'popup must have the "Note / Mark…" action');
assert(osmPopup.includes('>Add to Log</button>'), 'popup must have the "Add to Log" action');
const actionButtons = tags(osmPopup).filter(t => /^<button\b/.test(t));
eq(actionButtons.length, 2, 'popup action button count');
for (const b of actionButtons) {
  assert((attr(b, 'class') || '').split(/\s+/).includes('map-popup-btn'), 'popup action must use OM popup button style: ' + b);
  assert(/^event\.stopPropagation\(\);_/.test(attr(b, 'onclick') || ''), 'popup action onclick must be a fixed call: ' + b);
}
const coordsAt = osmPopup.indexOf('46.04201, 14.50451');
const actionsAt = osmPopup.indexOf('om-shared-pos-actions');
assert(coordsAt > 0 && actionsAt > coordsAt, 'popup actions must sit under the coordinates');
const btnRule = (cssSrc.match(/\.om-shared-pos-actions\s+\.map-popup-btn\s*\{[^}]*\}/) || [''])[0];
assert(Number((btnRule.match(/min-height:\s*(\d+)px/) || [])[1]) >= 30,
  'popup action buttons must be >= 30 px tall: ' + btnRule);

// ── 4. chat-text.js carries sender + ts + fix age as escaped data-* ────────
const TS = 1797500000;
const parsed = renderChatText('geo:46.04201,14.50451 (fix 6 min old)', {
  label: 'Alice · 14:32', sender: 'Alice', ts: TS,
});
const chatBtn = (parsed.match(/<button\b[^>]*>/) || [''])[0];
eq(decodeAttr(attr(chatBtn, 'data-om-sender')), 'Alice', 'data-om-sender');
eq(attr(chatBtn, 'data-om-ts'), String(TS), 'data-om-ts');
eq(decodeAttr(attr(chatBtn, 'data-om-fix')), 'fix 6 min old', 'data-om-fix');
const noFix = renderChatText('geo:46.04201,14.50451', { label: 'Alice · 14:32', sender: 'Alice', ts: TS });
eq(attr((noFix.match(/<button\b[^>]*>/) || [''])[0], 'data-om-fix'), '', 'data-om-fix empty without suffix');
const badTs = renderChatText('geo:46.04201,14.50451', { label: 'x', sender: 'Alice', ts: 'not-a-ts' });
eq(attr((badTs.match(/<button\b[^>]*>/) || [''])[0], 'data-om-ts'), '', 'non-numeric ts is dropped');

// ── 5. Log body (POSITION) + Note prefill ───────────────────────────────────
const logHarness = new Function('mcContacts', 'formatDateTime', [
  'function _formatAppDateTime(v) { return formatDateTime(Number(v)); }',
  extractApp('_tocStructuredMarkdown'),
  extractApp('_tocMentionToken'),
  extractApp('_sharedPosTimeText'),
  extractApp('_sharedPosNoteName'),
  extractApp('_sharedPosNoteDesc'),
  extractApp('_sharedPosSenderMention'),
  extractApp('_sharedPosLogBody'),
  'return { body: _sharedPosLogBody, name: _sharedPosNoteName, desc: _sharedPosNoteDesc };',
].join('\n'));
const noContacts = logHarness({}, fmtStub);
const EXPECTED_BODY =
  '**Node / Asset:** Alice\n' +
  '**Coordinates / Place:** 46.04201, 14.50451\n' +
  '**Source:** Shared in chat\n' +
  '**Accuracy / Confidence:** GPS (sender)\n' +
  '**Last Heard / Seen:** 2026-12-17 14:32\n' +
  '**Notes:**';
eq(noContacts.body(46.04201, 14.50451, 'Alice', TS, ''), EXPECTED_BODY, 'POSITION Log body without fix age');
const EXPECTED_BODY_FIX =
  '**Node / Asset:** Alice\n' +
  '**Coordinates / Place:** 46.04201, 14.50451\n' +
  '**Source:** Shared in chat\n' +
  '**Accuracy / Confidence:** GPS, fix 6 min old\n' +
  '**Last Heard / Seen:** 2026-12-17 14:32\n' +
  '**Notes:**';
eq(noContacts.body(46.04201, 14.50451, 'Alice', TS, 'fix 6 min old'), EXPECTED_BODY_FIX, 'POSITION Log body with fix age');
const knownContact = logHarness({ r1: { ab12cd: { id: 'ab12cd', long_name: 'Alice' } } }, fmtStub);
assert(knownContact.body(46.04201, 14.50451, 'Alice', TS, '').startsWith('**Node / Asset:** #[Alice](mc:ab12cd:r1)\n'),
  'known MC contact must become a _tocMentionToken');

eq(noContacts.name('Alice'), 'Alice position', 'Note name prefill');
const longName = noContacts.name('A'.repeat(40));
eq(longName.length, 30, 'Note name prefill must be cut to 30 chars');
eq(longName, ('A'.repeat(40) + ' position').slice(0, 30), 'Note name cut keeps the first 30 chars');
eq(noContacts.desc(TS, ''), 'Shared 2026-12-17 14:32', 'Note description prefill');
eq(noContacts.desc(TS, 'fix 6 min old'), 'Shared 2026-12-17 14:32 (fix 6 min old)', 'Note description with fix age');

// The dialog reused is the EXISTING Add Mark / Self Note dialog.
const openNoteSrc = extractApp('_openSharedPosNote');
assert(openNoteSrc.includes('openWaypointModal(pos.lat, pos.lon)'), 'Note action must open the existing Add Mark / Self Note dialog');
assert(openNoteSrc.includes("wpSwitchTab('note')"), 'Note action must switch to the Self Note tab');
assert(openNoteSrc.includes('note-name-input') && openNoteSrc.includes('note-desc-input'), 'Note action must prefill the dialog fields');
assert(!/\.innerHTML\s*=/.test(openNoteSrc), 'Note action must set dialog fields via .value, never innerHTML');
assert(!/\bfetch\s*\(/.test(openNoteSrc) && !/saveMapNote\s*\(/.test(openNoteSrc) && !/sendWaypoint\s*\(/.test(openNoteSrc),
  'Note action must not save or send anything by itself');
const dialogSrc = extractApp('openWaypointModal');
assert(dialogSrc.includes('_wpLat = lat; _wpLon = lon;'), 'existing dialog still sets _wpLat/_wpLon');
assert(dialogSrc.includes('id="wptab-mark"') && dialogSrc.includes('id="wptab-note"'), 'existing dialog keeps both Mark and Self Note tabs');
assert(dialogSrc.includes('id="note-also-log"'), 'existing "also add to Log" checkbox is untouched');

// ── 6. Add to Log calls _tocPrefill('POSITION', body); category armed ───────
function runToLog(toLogSrc, state) {
  let seen = null;
  const fn = new Function('state', 'tocPrefill', [
    'let _sharedPosData = state;',
    'function _tocPrefill(cat, body) { tocPrefill(cat, body); }',
    extractApp('_tocStructuredMarkdown'),
    extractApp('_tocMentionToken'),
    extractApp('_sharedPosTimeText'),
    extractApp('_sharedPosSenderMention'),
    extractApp('_sharedPosLogBody'),
    'function _formatAppDateTime(v) { return "2026-12-17 14:32"; }',
    'let mcContacts = {};',
    toLogSrc,
    'return _sharedPosToLog();',
  ].join('\n'))(state, (cat, body) => { seen = { category: cat, body }; });
  return seen;
}
const posState = { lat: 46.04201, lon: 14.50451, sender: 'Alice', ts: TS, fixAge: '' };
const toLogSrc = extractApp('_sharedPosToLog');
function logEntryErrors(seen) {
  const errs = [];
  if (!seen) return ['_sharedPosToLog did not call _tocPrefill'];
  if (seen.category !== 'POSITION') errs.push(`category must be POSITION, got ${seen.category}`);
  if (seen.body !== EXPECTED_BODY) errs.push('body mismatch: ' + JSON.stringify(seen.body));
  return errs;
}
const seenPos = runToLog(toLogSrc, posState);
assert(logEntryErrors(seenPos).length === 0, 'Add to Log: ' + logEntryErrors(seenPos).join('; '));
const badToLogSrc = toLogSrc.replace("_tocPrefill('POSITION'", "_tocPrefill('NOTE'");
const seenBadCat = runToLog(badToLogSrc, posState);
assert(logEntryErrors(seenBadCat).includes('category must be POSITION, got NOTE'),
  'ARM must fail when the Log category is not POSITION, got ' + JSON.stringify(seenBadCat));
console.log('ARMED ok: category not POSITION -> FAIL ("category must be POSITION, got NOTE")');

// ── 7. XSS: sender with <img onerror> / quotes stays inert ──────────────────
const EVIL = '<img src=x onerror=alert(1)> "q" \'s';
const evilChat = renderChatText('geo:46.04201,14.50451', { label: EVIL + ' · 14:32', sender: EVIL, ts: TS });
const evilBtn = (evilChat.match(/<button\b[^>]*>/) || [''])[0];
assert(!/<img\b/i.test(evilChat), 'sender HTML must not become a tag in chat control');
assert(decodeAttr(attr(evilBtn, 'data-om-sender')) === EVIL, 'sender must round-trip escaped in data-om-sender');
const evilPopup = mapApi.popup(46.04201, 14.50451, EVIL + ' · 14:32');
assert(!/<img\b/i.test(evilPopup), 'sender HTML must not become a tag in the popup');
assert(evilPopup.includes('&lt;img src=x onerror=alert(1)&gt;'), 'sender must be escaped in the popup');

function onclickErrors(html, senderName) {
  const errs = [];
  for (const tag of tags(html)) {
    const click = attr(tag, 'onclick');
    if (!click) continue;
    if (senderName && click.includes(senderName)) errs.push('raw sender name in onclick: ' + click);
    if (click.includes('<') || click.includes('>') || click.includes('"')) errs.push('markup in onclick: ' + click);
    const isChat = /^event\.preventDefault\(\);event\.stopPropagation\(\);showSharedPosition\(-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,this\.dataset\.omLabel,this\.dataset\.omSender,this\.dataset\.omTs,this\.dataset\.omFix\)$/.test(click);
    const isAction = /^event\.stopPropagation\(\);(?:_openSharedPosNote|_sharedPosToLog)\(\)$/.test(click);
    if (!isChat && !isAction) errs.push('onclick is not a fixed data-* / action call: ' + click);
  }
  return errs;
}
assert(onclickErrors(evilChat, EVIL).length === 0, 'chat button onclick must stay data-* only: ' + onclickErrors(evilChat, EVIL).join('; '));
assert(onclickErrors(evilPopup, EVIL).length === 0, 'popup onclick must stay a fixed action call: ' + onclickErrors(evilPopup, EVIL).join('; '));
const rawOnclickHtml = evilChat.replace('this.dataset.omSender', `'${'Bob'}'`);
assert(onclickErrors(rawOnclickHtml, 'Bob').length > 0,
  'ARM must fail when a raw sender name is put into onclick, got none');
console.log('ARMED ok: raw sender name in an onclick -> FAIL ("raw sender name in onclick" / fixed call check)');

// Dialog fields: real _openSharedPosNote() with stubbed DOM + dialog opener.
const fields = { 'note-name-input': { value: '' }, 'note-desc-input': { value: '' } };
const noteCalls = [];
const notePromise = new Function('_sharedPosData', 'openWaypointModal', 'wpSwitchTab', 'document', '_markMarkerModalBaseline', 'escHtml', 'formatDateTime', [
  'function _formatAppDateTime(v) { return formatDateTime(Number(v)); }',
  extractApp('_sharedPosTimeText'),
  extractApp('_sharedPosNoteName'),
  extractApp('_sharedPosNoteDesc'),
  extractApp('_openSharedPosNote'),
  'return _openSharedPosNote();',
].join('\n'))(
  { lat: 46.04201, lon: 14.50451, sender: EVIL, ts: TS, fixAge: 'fix 6 min old' },
  (lat, lon) => { noteCalls.push([lat, lon]); return Promise.resolve(); },
  tab => noteCalls.push('tab:' + tab),
  { getElementById: id => fields[id] || null },
  () => noteCalls.push('baseline'),
  escHtmlStub,
  fmtStub
);
Promise.resolve(notePromise).then(() => {
  eq(fields['note-name-input'].value, (EVIL + ' position').slice(0, 30), 'dialog name field prefill is plain text, cut to 30');
  eq(fields['note-desc-input'].value, 'Shared 2026-12-17 14:32 (fix 6 min old)', 'dialog description field prefill');
  assert(fields['note-name-input'].value.includes('<img src=x onerror=alert(1)>'),
    'dialog field gets the literal sender text (assigned via .value, not parsed as HTML)');
  assert(noteCalls.some(c => Array.isArray(c) && c[0] === 46.04201 && c[1] === 14.50451),
    'Note action must open the dialog at the shared point');
  assert(noteCalls.includes('tab:note'), 'Note action must switch to the Note tab');

  // Log body carries the sender as plain markdown; the Log renderer escapes it.
  const evilBody = noContacts.body(46.04201, 14.50451, EVIL, TS, '');
  assert(evilBody.startsWith('**Node / Asset:** ' + EVIL + '\n'), 'Log body keeps sender text');
  const renderApi = new Function('_TOC_MT_COLOR', '_TOC_MC_COLOR', '_TOC_OVL_COLOR', [
    extractApp('_tocEscape'),
    extractApp('_tocRenderMentions'),
    'return { render: _tocRenderMentions };',
  ].join('\n'))('#4a9e6f', '#4a7cba', '#c2710c');
  const renderedBody = renderApi.render(evilBody);
  assert(!/<img\b/i.test(renderedBody), 'Log renderer must escape the sender HTML: ' + renderedBody);
  assert(renderedBody.includes('&lt;img src=x onerror=alert(1)>'), 'Log renderer escapes sender as text');

  // ── 8. OM Lite: marker change only (no notes dialog, so neither action) ──
  assert(liteSrc.includes('function _liteSharedPosIcon('), 'lite must define the shared pin icon helper');
  const liteIconSrc = extractLite('_liteSharedPosIcon');
  assert(liteIconSrc.includes('font-size:20px') && liteIconSrc.includes('📍')
    && liteIconSrc.includes('iconSize: [24, 24]') && liteIconSrc.includes('iconAnchor: [6, 22]'),
    'lite pin must match OM Mark pin geometry and emoji');
  const liteShowSrc = extractLite('showSharedPosition');
  assert(liteShowSrc.includes('_liteSharedPosIcon()'), 'lite showSharedPosition must use the pin helper');
  assert(!/<svg\b/i.test(liteShowSrc) && !/#f43f5e/i.test(liteShowSrc), 'lite must not draw the old red SVG teardrop');
  assert(liteSrc.includes('function openLogForm('), 'lite has a Log form');
  assert(!/function openWaypointModal\(/.test(liteSrc) && !/\/api\/notes/.test(liteSrc),
    'lite has no Mark / Self Note dialog (so the two popup actions stay out of lite)');
  assert(!liteShowSrc.includes('Note / Mark…') && !liteShowSrc.includes('_openSharedPosNote'),
    'lite must not show actions it cannot open');

  console.log('ok: S546 OM-LOC2 — Mark pin shared, Note/Mark + Add to Log actions, POSITION body, XSS inert (armed)');
}).catch(e => {
  if (e && e.exitCode !== undefined) process.exit(e.exitCode);
  console.error('FAIL: ' + (e && e.message || e));
  process.exit(1);
});
