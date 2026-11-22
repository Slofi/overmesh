// DM path bar: Edit + Clear path in the MC DM tab (S517) — the real helper
// extracted from app.js and run, plus source checks for the wiring.
//
// What must hold:
//  - a known contact always gets the bar, a flood-only one included, so a
//    route can be added from the DM, not only from the Nodes tab;
//  - Clear path appears only when a path is stored (0 hops, N hops, 255 = Route);
//  - both buttons open/clear THIS contact on THIS radio, and are disabled
//    while the radio is disconnected;
//  - an unknown contact or no radio = no bar;
//  - Clear path posts clear:true to the same route API the editor uses, and the
//    editor's save repaints the DM bar through the same merge.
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

const env = new Function([
  extract('escHtml'),
  extract('jsSafe'),
  extract('mcPathHopLabel'),
  extract('_mcDmPathBarHtml'),
  'return {_mcDmPathBarHtml};',
].join('\n'))();
const bar = env._mcDmPathBarHtml;

// 1. no bar without something to edit
assert(bar('aabbccddeeff', null, 'r1', true) === '', 'unknown contact = no bar');
assert(bar('aabbccddeeff', {out_path_len: 2}, '', true) === '', 'no radio = no bar');

// 2. flood-only contact: label + Route, no Reset
let h = bar('aabbccddeeff', {out_path_len: -1, out_path: ''}, 'r1', true);
assert(h.includes('No stored path (flood)'), 'flood contact says so');
assert(h.includes(`openMcRouteEditor('aabbccddeeff','r1')`), 'Edit opens the editor pop-up for this contact + radio');
assert(!h.includes('clearMcDmPath'), 'nothing stored = no Clear path');
h = bar('aabbccddeeff', {}, 'r1', true);
assert(h.includes('No stored path (flood)') && !h.includes('clearMcDmPath'), 'missing out_path_len counts as flood');

// 3. stored paths: label, path text, Reset
h = bar('aabbccddeeff', {out_path_len: 2, out_path: 'a1b2c3d4'}, 'r1', true);
assert(h.includes('2 hops') && h.includes('a1b2c3d4'), 'hop count + path shown');
assert(h.includes(`clearMcDmPath('aabbccddeeff','r1')`), 'stored path = Clear path for this contact + radio');
assert(bar('x', {out_path_len: 0}, 'r1', true).includes('clearMcDmPath'), 'direct (0 hops) is a stored path');
h = bar('x', {out_path_len: 255}, 'r1', true);
assert(h.includes('>Route</span>') && h.includes('clearMcDmPath'), '255 shows as Route and can be cleared');

// 4. disconnected radio: both buttons disabled
h = bar('x', {out_path_len: 3, out_path: 'aa'}, 'r1', false);
assert((h.match(/ disabled /g) || []).length === 2, 'disconnected = Edit and Clear path disabled');
assert(h.includes('MC radio disconnected'), 'and the tooltip says why');
assert(!bar('x', {out_path_len: 3}, 'r1', true).includes(' disabled '), 'connected = enabled');

// 4b. the row Filip described: "1 hop · c2aa", Edit + Clear path on the right
h = bar('x', {out_path_len: 1, out_path: 'c2aa'}, 'r1', true);
assert(h.includes('>1 hop</span>') && h.includes('· c2aa'), 'row reads "1 hop · c2aa"');
assert(h.includes('>Edit</button>') && h.includes('>Clear path</button>'), 'buttons are Edit and Clear path');
assert(h.indexOf('margin-left:auto') < h.indexOf('>Edit<'), 'buttons sit in the right-aligned group');

// 5. escaping
h = bar(`a'b`, {out_path_len: 1, out_path: '<img>'}, `r'1`, true);
assert(!h.includes('<img>') && h.includes('&lt;img&gt;'), 'path text is escaped');
assert(h.includes(`openMcRouteEditor('a\\'b','r\\'1')`), 'ids are JS-escaped in onclick');

// 6. wiring
const upd = extract('_updateMcInput');
assert(upd.includes('_mcDmPathBarHtml(') && upd.includes(`'flex'`), '_updateMcInput renders the bar as a flex row');
const reset = extract('clearMcDmPath', '\n  }\n');
assert(/\/contacts\/\$\{encodeURIComponent\(contactId\)\}\/route/.test(reset), 'clear uses the route API');
assert(reset.includes('clear: true'), 'clear posts clear:true');
assert(reset.includes('showConfirm(') && reset.includes('escHtml(name)'), 'clear asks first, name escaped');
assert(reset.includes('_mcApplyRouteContact('), 'clear stores the answer through the shared merge');
const apply = extract('_mcApplyRouteContact');
assert(apply.includes(`mcChatTab.startsWith('dm:')`) && apply.includes('_updateMcInput()'), 'the merge repaints the DM bar');
assert(extract('saveMcRouteEditor', '\n  }\n').includes('_mcApplyRouteContact('), 'the editor save uses the same merge');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');
assert(/id="mc-dm-path-bar" style="display:none;align-items:center/.test(tpl), 'the bar centres its buttons');
const run = fs.readFileSync(path.join(REPO, 'tests/run.sh'), 'utf8');
assert(run.includes('node tests/test_mc_dm_path_bar.js'), 'registered in tests/run.sh');

console.log('test_mc_dm_path_bar: all checks passed');
