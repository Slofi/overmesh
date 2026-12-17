// S546 OM-LOC: position shares in chat become clickable controls and the OM
// control shows the point on OM's Map.
//
// Runs the REAL static/js/chat-text.js helper, the REAL map-marker functions
// extracted from static/js/app.js, and source-level wiring checks for every
// chat/feed text site (MT + MC, channel + DM, activity/log views, lite views).
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const chatSrc = fs.readFileSync(path.join(REPO, 'static/js/chat-text.js'), 'utf8');
const appSrc = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const liteSrc = fs.readFileSync(path.join(REPO, 'static/js/lite.js'), 'utf8');
const appCss = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8');
const indexTpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');
const liteTpl = fs.readFileSync(path.join(REPO, 'templates/lite.html'), 'utf8');

require(path.join(REPO, 'static/js/chat-text.js'));
const renderChatText = globalThis.OMChatText.renderChatText;

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}
function eq(got, want, what) {
  assert(got === want, `${what} (got ${JSON.stringify(got)}, want ${JSON.stringify(want)})`);
}
function decodeAttr(s) {
  return String(s || '').replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
}
function attr(tag, name) {
  const m = tag.match(new RegExp(`\\b${name}="([^"]*)"`));
  return m ? m[1] : null;
}
function tags(html) { return (html.match(/<[^>]*>/g) || []).filter(t => !/^<\//.test(t)); }
function attrNames(tag) {
  return [...tag.matchAll(/\s([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*"/g)].map(m => m[1].toLowerCase());
}
function stripTags(html) {
  return String(html).replace(/<[^>]*>/g, '')
    .replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
}
function extractApp(name) {
  const start = appSrc.indexOf(`function ${name}(`);
  assert(start >= 0, `${name}() not found in app.js`);
  const end = appSrc.indexOf('\n  }', start);
  assert(end > start, `${name}() has no end marker`);
  return appSrc.slice(start, end + 4);
}
function extractLite(name) {
  const start = liteSrc.indexOf(`function ${name}(`);
  assert(start >= 0, `${name}() not found in lite.js`);
  const end = liteSrc.indexOf('\n}', start);
  assert(end > start, `${name}() has no end marker`);
  return liteSrc.slice(start, end + 2);
}
function cssRule(src, re, what) {
  const m = re.exec(src);
  assert(m, `${what}: CSS rule not found`);
  const end = src.indexOf('}', m.index);
  assert(end > m.index, `${what}: CSS rule not closed`);
  return src.slice(m.index, end + 1);
}

// ── 1. New form: OSM link + OM control with the right coordinates ──────────
const OM_CALL = 'showSharedPosition(46.04201,14.50451,this.dataset.omLabel,this.dataset.omSender,this.dataset.omTs,this.dataset.omFix)';
const NEW_FORM = '📍 https://osm.org/?mlat=46.04201&mlon=14.50451&zoom=17 geo:46.04201,14.50451';
const out = renderChatText(NEW_FORM, { label: 'Alice · 14:32' });
const anchors = out.match(/<a\b[^>]*>/g) || [];
const buttons = out.match(/<button\b[^>]*>/g) || [];
eq(anchors.length, 1, 'OSM anchor count');
eq(buttons.length, 1, 'OM control count');
eq(decodeAttr(attr(anchors[0], 'href')), 'https://osm.org/?mlat=46.04201&mlon=14.50451&zoom=17', 'OSM href');
eq(attr(anchors[0], 'target'), '_blank', 'OSM target');
eq(attr(anchors[0], 'rel'), 'noopener noreferrer', 'OSM rel');
assert(/>OSM<\/a>/.test(out), 'OSM link must be labelled OSM');
assert(!/\bhref=/.test(buttons[0]), 'OM control must not be a navigating link');
assert(/onclick="[^"]*event\.preventDefault\(\)/.test(buttons[0]), 'OM control must preventDefault');
assert(buttons[0].includes(OM_CALL),
  'OM control must call showSharedPosition with the parsed numbers + dataset values: ' + buttons[0]);
eq(attr(buttons[0], 'data-om-label'), 'Alice · 14:32', 'OM control label');
assert(/>Show on OM map<\/button>/.test(out), 'OM control must be labelled Show on OM map');
const text = stripTags(out);
assert(text.includes('📍'), 'bubble keeps the 📍 marker');
assert(!text.includes('https://osm.org'), 'raw OSM URL text must be replaced by the OSM control');
assert(!text.includes('geo:'), 'raw geo: text must be replaced by the OM control');

// The fix-age suffix stays as plain text after the controls.
const withFix = '📍 https://osm.org/?mlat=46.04201&mlon=14.50451&zoom=17 geo:46.04201,14.50451 (fix 6 min old)';
const fixOut = renderChatText(withFix, { label: 'Alice · 14:32' });
assert(fixOut.includes('>OSM</a>') && fixOut.includes('>Show on OM map</button>'), 'fix-age form keeps both controls');
assert(stripTags(fixOut).endsWith(' (fix 6 min old)'), 'fix-age suffix must stay text after the controls');

// www.openstreetmap.org with #map fragment.
const wwwOut = renderChatText('https://www.openstreetmap.org/?mlat=46.04201&mlon=14.50451&zoom=17#map=17/46.04201/14.50451', { label: 'x' });
const wwwA = (wwwOut.match(/<a\b[^>]*>/g) || [])[0] || '';
eq(decodeAttr(attr(wwwA, 'href')),
  'https://www.openstreetmap.org/?mlat=46.04201&mlon=14.50451&zoom=17#map=17/46.04201/14.50451',
  'www.openstreetmap.org href with #map');

// geo: RFC 5870 with ;u= ignored.
const geoOut = renderChatText('geo:46.04201,14.50451;u=10', { label: 'Bob · 09:00' });
eq((geoOut.match(/<a\b/g) || []).length, 0, 'geo form must not render an anchor');
eq((geoOut.match(/<button\b/g) || []).length, 1, 'geo form button count');
assert(geoOut.includes(OM_CALL), 'geo form coordinates');
assert(!/href\s*=\s*["']geo:/i.test(geoOut), 'geo form must never produce href="geo:"');

// ── 2. Old form: keep the text, add the OM control ─────────────────────────
const oldOut = renderChatText('📍 46.04201, 14.50451 (fix 6 min old)', { label: 'Alice · 14:32' });
assert(stripTags(oldOut).includes('📍 46.04201, 14.50451'), 'old form keeps its coordinate text');
assert(oldOut.includes('>Show on OM map</button>'), 'old form gets the OM control');
assert(oldOut.includes(OM_CALL), 'old form control coordinates');
assert(stripTags(oldOut).endsWith(' (fix 6 min old)'), 'old form keeps the fix-age suffix as text');
const oldBare = renderChatText('📍 46.04201, 14.50451', { label: 'Alice · 14:32' });
eq((oldBare.match(/<button\b/g) || []).length, 1, 'bare old form button count');
assert(stripTags(oldBare).includes('📍 46.04201, 14.50451'), 'bare old form keeps its text');

// ── 3. Range / malformed inputs stay plain text ────────────────────────────
const plainCases = [
  '📍 95, 14.50451',
  '📍 46.04201, 181',
  '📍 0, 0',
  '📍 46.04201,',
  'geo:95,14.50451',
  'geo:46.04201,181',
  'geo:0,0',
  'geo:46.04201',
  'geo:46.04201,14.50451;u=garbage',
  'https://osm.org/?mlat=95&mlon=14.50451&zoom=17',
  'https://osm.org/?mlat=46.04201&mlon=181&zoom=17',
  'https://osm.org/?mlat=0&mlon=0&zoom=17',
  'https://osm.org/?mlat=46.04201&mlon=14.50451&zoom=999',
  'https://www.openstreetmap.org/?mlat=46.04201&mlon=14.50451#map=bad',
  'https://osm.org/?mlat=46.04201&mlon=14.50451&zoom=17&evil=1',
  'https://osm.org/?mlat=46.04201&mlon=14.50451&zoom=17.5',
  'http://osm.org/?mlat=46.04201&mlon=14.50451&zoom=17',
  'https://example.com/?mlat=46.04201&mlon=14.50451',
];
for (const input of plainCases) {
  const html = renderChatText(input, { label: 'x' });
  assert(!/chat-pos-(?:link|btn)/.test(html), `out-of-range/malformed must stay plain: ${input} -> ${html}`);
}

// ── 4. XSS stays inert, only recognised forms become controls ──────────────
eq(renderChatText('<img src=x onerror=1>', { label: 'x' }), '&lt;img src=x onerror=1&gt;', 'raw HTML message escaped');
const jsOut = renderChatText('javascript:alert(1)', { label: 'x' });
eq(jsOut, 'javascript:alert(1)', 'javascript: URL stays plain');
assert(!/<a\b/i.test(jsOut), 'javascript: URL must not become a link');

const geoGarbage = renderChatText('geo:<img src=x onerror=1>', { label: 'x' });
assert(!/<img/i.test(geoGarbage) && geoGarbage.includes('&lt;img'), 'garbage geo: must be escaped text');
assert(!/chat-pos-btn/.test(geoGarbage), 'garbage geo: must not become a control');

const evilUrl = 'https://osm.org/?mlat=46.04201&mlon=14.50451&zoom=17"><img src=x onerror=1>';
const evilOut = renderChatText(evilUrl, { label: 'x' });
assert(!/<img/i.test(evilOut), 'osm URL carrying HTML must not create an img element');
assert(evilOut.includes('&lt;img src=x onerror=1&gt;'), 'extra HTML after an osm URL stays escaped');
assert(!/<a\b/i.test(evilOut), 'osm URL with trailing quote/HTML is malformed, not a control');

const mixed = renderChatText('📍 https://osm.org/?mlat=46.04201&mlon=14.50451&zoom=17 <img src=x onerror=1>', { label: 'x' });
assert(/<a\b/.test(mixed), 'recognised OSM URL still becomes a control');
assert(!/<img/i.test(mixed) && mixed.includes('&lt;img src=x onerror=1&gt;'), 'HTML after a valid URL stays escaped');
for (const tag of tags(mixed)) {
  const names = attrNames(tag);
  if (/^<a\b/i.test(tag)) {
    assert(names.every(n => ['class', 'href', 'target', 'rel'].includes(n)), 'unexpected anchor attribute: ' + tag);
    assert(/^https:\/\/(?:osm\.org|www\.openstreetmap\.org)\//.test(decodeAttr(attr(tag, 'href'))), 'anchor href must be an OSM URL: ' + tag);
  } else if (/^<button\b/i.test(tag)) {
    assert(names.every(n => ['type', 'class', 'data-om-label', 'data-om-sender', 'data-om-ts', 'data-om-fix', 'onclick', 'title'].includes(n)), 'unexpected button attribute: ' + tag);
    assert(!names.includes('href'), 'OM control button must not carry href: ' + tag);
  } else {
    assert(false, 'unexpected HTML element: ' + tag);
  }
  assert(!/\bonerror\s*=/i.test(tag), 'no onerror attribute may exist: ' + tag);
  assert(!/\bsrc\s*=/i.test(tag), 'no src attribute may exist: ' + tag);
  assert(!/javascript:/i.test(tag), 'no javascript: URL may exist: ' + tag);
}

const labelXss = renderChatText('geo:46.04201,14.50451', { label: 'Bob" onmouseover="alert(1)' });
assert(!/\sonmouseover\s*=\s*"/i.test(labelXss), 'label quotes must not break out of data-om-label');
assert(labelXss.includes('data-om-label="Bob&quot; onmouseover=&quot;alert(1)"'), 'label must be HTML-escaped in data-om-label');
for (const tag of tags(labelXss)) {
  const names = attrNames(tag);
  assert(names.every(n => ['type', 'class', 'data-om-label', 'data-om-sender', 'data-om-ts', 'data-om-fix', 'onclick', 'title'].includes(n)),
    'label must not inject attributes (got ' + JSON.stringify(names) + '): ' + tag);
  assert(!/\bonmouseover\s*=\s*"/i.test(tag), 'no injected onmouseover attribute: ' + tag);
  const click = attr(tag, 'onclick');
  if (click) {
    assert(/^event\.preventDefault\(\);event\.stopPropagation\(\);showSharedPosition\(-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,this\.dataset\.omLabel,this\.dataset\.omSender,this\.dataset\.omTs,this\.dataset\.omFix\)$/.test(click),
      'onclick must contain only parsed numbers + dataset values, got: ' + click);
  }
}

// ── 5. Bubble controls: gap >= 8 px, tap target >= 30 px, scripts wired ────
assert(indexTpl.indexOf('js/chat-text.js') >= 0 && indexTpl.indexOf('js/chat-text.js') < indexTpl.indexOf('js/app.js'),
  'index.html must load chat-text.js before app.js');
assert(liteTpl.indexOf('js/chat-text.js') >= 0 && liteTpl.indexOf('js/chat-text.js') < liteTpl.indexOf('js/lite.js'),
  'lite.html must load chat-text.js before lite.js');
for (const [name, src] of [['app.css', appCss], ['lite.html', liteTpl]]) {
  const base = cssRule(src, /\.chat-pos-link,\s*\.chat-pos-btn\s*\{/, `${name} control base`);
  const mh = Number((base.match(/min-height:\s*(\d+)px/) || [])[1]);
  assert(mh >= 30, `${name}: control tap target must be >= 30 px, got ${mh}`);
  const btn = cssRule(src, /\n\s*\.chat-pos-btn\s*\{/, `${name} button`);
  const ml = Number((btn.match(/margin-left:\s*(\d+)px/) || [])[1]);
  assert(ml >= 8, `${name}: gap between controls must be >= 8 px, got ${ml}`);
}

// ── 6. Every chat/feed text site uses the helper ────────────────────────────
const buildMsgEl = extractApp('buildMsgEl');
assert(buildMsgEl.includes('renderChatText(m.text'), 'MT buildMsgEl must use renderChatText');
assert(!/msg-bubble[^`]*\$\{escHtml\(m\.text\)/.test(buildMsgEl), 'MT bubble must not be escape-only');
const mapDm = extractApp('renderMapDM');
assert(mapDm.includes('renderChatText(m.text'), 'Map DM renderer must use renderChatText');
const mcFmt = extractApp('_mcFormatMessageBody');
assert(mcFmt.includes('renderChatText('), '_mcFormatMessageBody must use renderChatText');
const mcMsgs = extractApp('renderMcMessages');
assert(!mcMsgs.includes('escHtml(m.text)'), 'MC bubbles must not be escape-only');
assert((mcMsgs.match(/_mcFormatMessageBody\(/g) || []).length >= 4, 'all four MC bubble branches must use the shared formatter');
const mcLog = extractApp('renderMcSenseLog');
eq((mcLog.match(/renderChatText\(e\.text/g) || []).length, 3, 'MC activity message/bot/sent rows use renderChatText');
assert(extractApp('_showLogEntryDetail').includes('renderChatText(entry.text'), 'MC activity detail message uses renderChatText');
assert(extractApp('_showMtSenseEntryDetail').includes('renderChatText(entry.text'), 'MT activity detail message uses renderChatText');
assert(extractApp('fetchCollectorMessages').includes('renderChatText(m.text'), 'collector stored messages use renderChatText');
assert(extractApp('mcRemoteFetchMessages').includes('renderChatText(m.text'), 'RPTR stored messages use renderChatText');
assert(extractApp('_senseAddLogEntry').includes('renderChatText(String(n.text)'), 'MT Sense activity row uses renderChatText');
assert(extractLite('renderMessages').includes('renderChatText(m.text'), 'lite chat bubbles use renderChatText');
assert(extractLite('renderMapActivity').includes('renderChatText(m.text'), 'lite map message feed uses renderChatText');
assert(extractLite('renderActivity').includes('renderChatText(a.sub'), 'lite activity sheet uses renderChatText');
assert(liteSrc.includes('function showSharedPosition('), 'lite must define showSharedPosition');
assert(extractLite('showSharedPosition').includes('_liteSharedPosMarker') && extractLite('showSharedPosition').includes('popupclose'),
  'lite showSharedPosition must replace the previous marker and remove it on popup close');

// Copy/reply/long-press still use the ORIGINAL m.text: renderers never rewrite it.
for (const fn of ['buildMsgEl', 'renderMcMessages', 'renderMapDM']) {
  assert(!/m\.text\s*=/.test(extractApp(fn)), `${fn} must not rewrite m.text`);
}
assert(!/m\.text\s*=/.test(extractLite('renderMessages')), 'lite renderMessages must not rewrite m.text');
assert(extractLite('openMsgActions').includes("(m.text || m.message || '')"),
  'lite message action preview must still use the original m.text');

// ── 7. showSharedPosition: one marker, replaces the old, X removes it ───────
const posCode = [
  'let leafletMap = __map;',
  'let _sharedPosMarker = null;',
  'let _sharedPosTimer = null;',
  'let _sharedPosData = null;',
  'function escHtml(s) { if (s == null) return ""; return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }',
  extractApp('_waypointMarkerIcon'),
  extractApp('_extMapUrl'),
  extractApp('_clearSharedPosMarker'),
  extractApp('_sharedPosIcon'),
  extractApp('_sharedPosPopupHtml'),
  extractApp('_placeSharedPosMarker'),
  extractApp('showSharedPosition'),
  'return { show: showSharedPosition, state: () => ({ marker: _sharedPosMarker }) };',
].join('\n');

const created = [];
const removed = [];
const calls = [];
class FakeMarker {
  constructor(latlng, opts) {
    this.latlng = latlng; this.opts = opts || {}; this.handlers = {};
    this.added = false; this.opened = false; this.popup = ''; this.removed = false;
    created.push(this);
  }
  bindPopup(html) { this.popup = html; return this; }
  on(ev, fn) { this.handlers[ev] = fn; return this; }
  addTo() { this.added = true; return this; }
  openPopup() { this.opened = true; return this; }
}
const fakeMap = {
  zoom: 10,
  getZoom() { return this.zoom; },
  setView(ll, zoom) { calls.push(`setView:${ll[0]},${ll[1]}@${zoom}`); },
  removeLayer(m) { m.removed = true; removed.push(m); },
};
const fakeL = {
  divIcon: opts => opts,
  marker: (ll, opts) => new FakeMarker(ll, opts),
};
const fakeStorage = { getItem: () => null };
const posApi = new Function('__map', 'L', 'switchTab', 'localStorage', posCode)(
  fakeMap, fakeL, tab => calls.push('tab:' + tab), fakeStorage
);

eq(posApi.show(46.04201, 14.50451, 'Alice · 14:32'), true, 'showSharedPosition returns true for a valid point');
assert(calls.includes('tab:map'), 'showSharedPosition must switchTab("map")');
assert(calls.includes('setView:46.04201,14.50451@16'), 'showSharedPosition must zoom to 16: ' + JSON.stringify(calls));
eq(created.length, 1, 'one shared-position marker created');
const m1 = created[0];
assert(m1.added && m1.opened, 'shared-position marker must be added and its popup opened');
assert(m1.opts.icon && m1.opts.icon.className === '', 'shared-position pin must use the shared Mark pin (no own class)');
assert(m1.opts.icon.iconSize.join(',') === '24,24' && m1.opts.icon.iconAnchor.join(',') === '6,22',
  'shared-position pin must use the Mark pin geometry [24,24] / [6,22]');
assert(m1.opts.icon.html.includes('font-size:20px') && m1.opts.icon.html.includes('📍'),
  'shared-position pin must be the 20 px 📍 Mark marker');
assert(m1.popup.includes('Alice · 14:32'), 'popup must show the sender/time label');
assert(m1.popup.includes('46.04201, 14.50451'), 'popup must show 5-decimal coordinates');
const popupLink = (m1.popup.match(/<a\b[^>]*>/) || [''])[0];
assert(decodeAttr(attr(popupLink, 'href')).includes('https://www.openstreetmap.org/?mlat=46.04201&mlon=14.50451'),
  'popup must carry a small OSM link');
assert(/target="_blank"/.test(m1.popup) && /rel="noopener noreferrer"/.test(m1.popup), 'popup OSM link must be safe');

// A new shared position replaces the old marker and keeps a closer zoom.
fakeMap.zoom = 18;
eq(posApi.show(45.1, 13.2, 'Bob · 14:33'), true, 'second showSharedPosition succeeds');
eq(created.length, 2, 'second shared-position marker created');
assert(m1.removed, 'a new shared position must remove the previous marker');
assert(calls.includes('setView:45.1,13.2@18'), 'a closer current zoom (18) must be kept');
const m2 = created[1];
assert(posApi.state().marker === m2, 'internal state points at the new marker only');

// Closing the popup X removes the marker.
m2.handlers.popupclose();
assert(m2.removed, 'closing the shared-position popup must remove its marker');
eq(posApi.state().marker, null, 'shared-position state cleared after popup close');

// Invalid coordinates never create a marker.
const beforeBad = created.length;
eq(posApi.show(95, 14, 'bad'), false, 'out-of-range latitude rejected');
eq(posApi.show(0, 0, 'bad'), false, '(0,0) rejected');
eq(created.length, beforeBad, 'invalid coordinates must not create a marker');

// ── 8. Source guards ───────────────────────────────────────────────────────
assert(chatSrc.includes('window.OMChatText') || chatSrc.includes('OMChatText ='), 'helper must register on window.OMChatText');
assert(chatSrc.includes('escHtml(raw.slice') || chatSrc.includes('if (!matches.length) return escHtml(raw)'),
  'helper must escape text segments before inserting controls');

console.log('ok: S546 OM-LOC — position shares become OSM + OM controls, marker replaces cleanly (armed)');
