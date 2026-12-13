// S504: a clicked alternate copy must draw SOMETHING whenever the data allows it.
//
// Filip: "now alternative paths are not drawn on the map at all, when clicked
// on. I am looking at a MSG with 4 alt paths, and the main one is drawn, but the
// alt paths, even when I click on them, are not drawn."
//
// Cause: the main path comes from the entry's stored result and needs no
// endpoints, while a copy refused to draw unless BOTH the sender position and
// our own radio position were known. A copy now falls back to the relay chain
// it does know, labelled as such, and a click that can draw nothing no longer
// leaves a silent pin behind.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}

function extract(name, endMarker = '\n  }') {
  const start = src.indexOf(`function ${name}(`);
  assert(start >= 0, `${name}() not found in app.js`);
  const end = src.indexOf(endMarker, start);
  assert(end > start, `${name}() has no end marker`);
  return src.slice(start, end + endMarker.length);
}

// Contacts the fake resolver knows, keyed by 4-char hop hash.
const KNOWN = {
  ead8: { id: 'ead8', long_name: 'SI-LJ Askerceva', latitude: 46.05, longitude: 14.51 },
  c2aa: { id: 'c2aa', long_name: 'SI-LJ-Dunajska5-RPT', latitude: 46.06, longitude: 14.52 },
  '9da4': { id: '9da4', long_name: 'SI-Lavrica', latitude: 46.00, longitude: 14.60 },
};

function build(opts) {
  const body = [
    'const KNOWN = ' + JSON.stringify(KNOWN) + ';',
    'function _mcSenseRadioPos() { return ' + JSON.stringify(opts.radioPos || [46.04, 14.50]) + '; }',
    'function decodeMcEventPath() { return ' + JSON.stringify(opts.decode || null) + '; }',
    'function _mcReversePathResult(p) { return p; }',
    'function findMcContactByKeyPrefix(hash) { return KNOWN[hash] || null; }',
    'function _mcPickPathHopResolution(hash) { return { contact: KNOWN[hash] || null }; }',
    extract('_mcAltCopyRelayChain'),
    extract('_mcAltCopyPathResult'),
    'return { copyPath: _mcAltCopyPathResult };',
  ].join('\n');
  return new Function(body)();
}

const COPY = { path: 'ead8c2aa9da4', path_len: 3, path_hash_size: 2, path_hash_mode: 1 };

// 1. Sender position unknown, our radio known: repeaters in packet order, then US.
//    S541 (Filip): the fallback dropped ERA-3 although its position was known, and
//    put the "!" on the last repeater with "the sender or our own position is
//    unknown". The receiver ends the line; the "!" marks the unknown SENDER end.
const RADIO = [46.04, 14.50];
const noSender = build({ radioPos: RADIO });
const chain = noSender.copyPath({ radioId: 'r1', lat: null, lon: null }, COPY);
assert(chain, 'a copy with no sender position must still draw its relay chain');
assert(chain.relayChainOnly === true, 'the relay-chain result must say so');
assert(chain.points.length === 4, `expected 3 relays + our radio, got ${chain.points.length}`);
assert(JSON.stringify(chain.points[0]) === JSON.stringify([46.05, 14.51]), 'the line starts at the first repeater (ead8)');
assert(JSON.stringify(chain.points[3]) === JSON.stringify(RADIO), 'the line ends at our own radio');
assert(chain.warnPointIndex === 0, 'the "!" marks the unknown sender end, not the last repeater');
assert(/sender position unknown/i.test(chain.warningText) && !/own position/i.test(chain.warningText),
  'the warning names only what is unknown: ' + chain.warningText);

// 1b. Our radio unknown, sender known: sender first, "!" at our end.
const noRadio = build({ radioPos: [null, null] });
const fromSender = noRadio.copyPath({ radioId: 'r1', lat: 46.1, lon: 14.6 }, COPY);
assert(fromSender && fromSender.points.length === 4, 'sender + 3 relays');
assert(JSON.stringify(fromSender.points[0]) === JSON.stringify([46.1, 14.6]), 'the line starts at the sender');
assert(fromSender.warnPointIndex === 3, 'the "!" marks our unknown end');
assert(/own position unknown/i.test(fromSender.warningText), 'the warning names our position');

// 1c. Both unknown: repeaters only, said so.
const neither = noRadio.copyPath({ radioId: 'r1', lat: null, lon: null }, COPY);
assert(neither && neither.points.length === 3 && neither.warnPointIndex === 0, 'repeaters only');
assert(/sender and our own position unknown/i.test(neither.warningText), 'both named');

// 1d. S541: a hop with no position INSIDE the fallback line breaks it there, and
//     both ends known with nothing missing means no "!" at all.
{
  const both = build({ radioPos: RADIO });   // decode fails (null) -> fallback with both ends
  const gapCopy = { path: 'ead8ffffc2aa', path_len: 3, path_hash_size: 2 };
  const g = both.copyPath({ radioId: 'r1', lat: 46.1, lon: 14.6 }, gapCopy);
  assert(g && g.points.length === 4, 'sender, ead8, c2aa, us: ' + (g && g.points.length));
  assert(JSON.stringify(g.gapAfterPoints) === '[1]', 'no line across the unknown hop between ead8 and c2aa: ' + JSON.stringify(g && g.gapAfterPoints));
  assert(g.unresolvedHops === 1, 'one hop counted unknown');
  const clean = both.copyPath({ radioId: 'r1', lat: 46.1, lon: 14.6 }, COPY);
  assert(clean && clean.points.length === 5 && !clean.warningText && clean.gapAfterPoints.length === 0,
    'both ends known, all hops known: no warning to show');
  const lead = noSender.copyPath({ radioId: 'r1', lat: null, lon: null }, { path: 'ffffead8c2aa', path_len: 3, path_hash_size: 2 });
  assert(lead && lead.gapAfterPoints.length === 0 && lead.warnPointIndex === 0,
    'an unknown hop before the first drawn point cuts nothing; "!" stays on the sender end');
}

// 2. Every endpoint known: the normal decoded path is used, not the chain.
const full = build({
  radioPos: [46.04, 14.50],
  decode: { points: [[46.1, 14.6], [46.05, 14.51], [46.04, 14.50]], hops: [], gapAfterPoints: [] },
});
const decoded = full.copyPath({ radioId: 'r1', lat: 46.1, lon: 14.6 }, COPY);
assert(decoded && decoded.points.length === 3, 'a fully known copy uses the decoded path');
assert(!decoded.relayChainOnly, 'a decoded path must not be marked as a relay chain');

// 3. Nothing positioned at all: still null, and the caller must say why.
const nothing = build({ radioPos: [46.04, 14.50] });
const none = nothing.copyPath({ radioId: 'r1', lat: null, lon: null }, { path: 'ffff', path_len: 1, path_hash_size: 2 });
assert(none === null, 'a copy with no positioned hop and no endpoints stays undrawable');

// 4. A single positioned hop: with our radio known it is the last leg (hop -> us),
//    as on the main path; with no end known it is no line.
const oneHop = nothing.copyPath({ radioId: 'r1', lat: null, lon: null }, { path: 'ead8', path_len: 1, path_hash_size: 2 });
assert(oneHop && oneHop.points.length === 2, 'one repeater + our radio is a line');
const oneHopNoEnds = noRadio.copyPath({ radioId: 'r1', lat: null, lon: null }, { path: 'ead8', path_len: 1, path_hash_size: 2 });
assert(oneHopNoEnds === null, 'one point and no known end is not a path');

// 5. A click that cannot draw must not leave a silent pin behind.
const click = extract('_mcAltCopyClick');
assert(click.includes('if (!pathResult) {'), 'the click must handle "nothing drawn"');
assert(click.includes('_mcAltPathPinned = null;'), 'a failed draw must clear the pin');
assert(click.includes("_mcSetAltCopyActive(here.domIdx, -1)"),
  'a failed draw must leave the main path marked as the selection');

// 6. The status line says which kind of line is on the map.
const status = extract('_mcAltCopyStatusText');
assert(status.includes('relayChainOnly') && status.includes('statusNote'), 'the status text must mention the relay-chain case');
const statusFn = new Function(status + '\nreturn _mcAltCopyStatusText;')();
const st = statusFn(chain);
assert(/\. Sender position unknown/.test(st) && !/own position/i.test(st), 'the status line names only what is unknown, as a sentence: ' + st);
const noPath = extract('_mcAltCopyNoPathText');
assert(noPath.includes('repeaters'), 'the no-path text must explain what was missing');

// 7. Hovering a repeater row RAISES the hop label the drawn path already shows
//    (Filip, 2026-12-13: an extra label was stacked on the existing one). No new
//    label is created; one at a time; the raise is gone on leave and whenever
//    the path changes.
{
  let made = 0;
  const L = { divIcon: o => o, marker: () => { made++; return {}; } };
  function mkEl() {
    const classes = new Set();
    return { classes, classList: { add: c => classes.add(c), remove: c => classes.delete(c) } };
  }
  const els = [mkEl(), mkEl()];
  const labels = [
    { lat: 46.05, lon: 14.51, marker: { getTooltip: () => ({ getElement: () => els[0] }) } },
    { lat: 46.06, lon: 14.52, marker: { getTooltip: () => ({ getElement: () => els[1] }) } },
  ];
  const contact = { long_name: 'SI-LJ <Askerceva>', latitude: 46.05, longitude: 14.51 };
  const contact2 = { long_name: 'Dunajska', latitude: 46.06, longitude: 14.52 };
  const body = [
    'let _mcHoverHopLabels = LABELS;',
    'function _mcAltEntryArg() { return { entry: { radioId: "r1" }, idx: 0 }; }',
    'function _mcAltPathCopies() { return [{ path: "ead8" }]; }',
    'function _mcAltCopyHopContact(e, c, i) { return i === 0 ? CONTACT : (i === 1 ? CONTACT2 : { long_name: "nogps" }); }',
    extract('_mcAltHopLabelClear'),
    extract('_mcAltHopLabel'),
    'return { hover: _mcAltHopLabel };',
  ].join('\n');
  const api = new Function('L', 'leafletMap', 'LABELS', 'CONTACT', 'CONTACT2', body)(L, {}, labels, contact, contact2);
  api.hover(null, 0, 0, 0, true);
  assert(made === 0, 'no second label is created');
  assert(els[0].classes.has('mc-hop-label-hl'), 'the existing hop label is raised');
  api.hover(null, 0, 0, 1, true);
  assert(!els[0].classes.has('mc-hop-label-hl') && els[1].classes.has('mc-hop-label-hl'), 'one at a time');
  api.hover(null, 0, 0, 2, true);
  assert(!els[0].classes.has('mc-hop-label-hl') && !els[1].classes.has('mc-hop-label-hl'), 'a hop with no position raises nothing');
  api.hover(null, 0, 0, 1, true);
  api.hover(null, 0, 0, 1, false);
  assert(!els[1].classes.has('mc-hop-label-hl'), 'gone when the mouse leaves');
  assert(/function showMcHoverPath\(pathResult, on\) \{\s*_mcAltHopLabelClear\(\);/.test(src), 'a path change clears the raise');
  assert(src.indexOf('let _mcHoverHopLabels') < src.indexOf('function showMcHoverPath'), 'declared before its first possible use');
  assert(/onmouseenter="_mcAltHopLabel\(event,\$\{entryIdx\},\$\{copyIdx\},\$\{i\},true\)"/.test(src), 'the hop rows call it');
  assert(!/bindTooltip\(escHtml\(name\)/.test(src), 'the hover no longer binds a label of its own');
  assert(/className: 'map-label mc-hop-label'/.test(src) && /mc-hop-label-hl/.test(src), 'labels already drawn + the raise class');
}

console.log('ok: alternate copies draw what is known, and a failed click says so');
