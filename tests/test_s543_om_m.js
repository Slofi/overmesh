// S543 round OM-M — per-contact "Always flood" in the MC route editor pop-up.
//
// What must hold:
//  - the editor has the Always flood switch with the exact hint;
//  - when on, the map picker, path hash select, search, Add buttons, Clear
//    path and Save are disabled, with the "Always flood is on" hint;
//  - the switch itself stays usable so the user can turn it off again;
//  - the DM path bar reads "Always flood" instead of the hop label and offers
//    no Clear path (no stored path is used);
//  - toggling saves immediately (fetch to the always_flood endpoint, no confirm
//    dialog) and paints one status line;
//  - the Nodes row path column can show "flood (forced)".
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

// ---- route editor render: switch, hint, disabled controls ----
const els = {
  'modal-body': { innerHTML: '' },
  'mc-route-actions-slot': { innerHTML: '' },
  'mc-route-hops-slot': { innerHTML: '' },
};
const documentStub = { getElementById: id => els[id] || null };
const mountCalls = [];
const dropCalls = [];
const editorEnv = new Function('mcLastStatus', 'mcContacts', 'document', 'mountCalls', 'dropCalls', `
  let _mcRouteEditor = null;
  ${extract('escHtml')}
  ${extract('_mcPathHashModeLabel')}
  ${extract('_mcRouteEditorRadioLabel')}
  function _mcRouteRefresh() {}
  function _mcRouteDropMap() { dropCalls.push(true); }
  function _mcRouteMountMap() { mountCalls.push(_mcRouteEditor ? _mcRouteEditor.alwaysFlood : null); }
  ${extract('renderMcRouteEditor')}
  ${extract('_mcRouteRenderActions')}
  ${extract('_mcRouteRenderHops')}
  return {
    render: renderMcRouteEditor,
    actions: _mcRouteRenderActions,
    hops: _mcRouteRenderHops,
    setState: v => { _mcRouteEditor = v; },
  };
`)({}, {}, documentStub, mountCalls, dropCalls);

const baseState = {
  radioId: 'r1', contactId: 'c1', contactName: 'Krvavec',
  selected: [], pathHashMode: 2, query: '',
  saving: false, statusMessage: '', statusKind: '',
  picker: true, pickTarget: null, alwaysFlood: false,
};

editorEnv.setState({ ...baseState, alwaysFlood: true });
editorEnv.render();
const htmlOn = els['modal-body'].innerHTML;
assert(htmlOn.includes('id="mc-route-always-flood"'), 'Always flood switch is present in the route editor');
assert(htmlOn.includes('Always flood'), 'switch is labelled Always flood');
assert(htmlOn.includes('Messages to this contact always flood; no stored path is used.'),
  'the exact Always flood hint is shown');
assert(htmlOn.includes('Always flood is on'), 'pick/route controls show the Always flood is on hint');
assert(/id="mc-route-picker-toggle"[^>]*disabled/.test(htmlOn),
  'hop picker toggle is disabled when Always flood is on');
assert(/id="mc-route-hashmode"[^>]*disabled/.test(htmlOn),
  'path hash select is disabled when Always flood is on');
assert(/id="mc-route-search"[^>]*disabled/.test(htmlOn),
  'repeater search is disabled when Always flood is on');
assert(!/id="mc-route-always-flood"[^>]*disabled/.test(htmlOn),
  'the Always flood switch itself stays enabled so it can be turned off');
assert(mountCalls.length === 0, 'the map picker is not mounted while Always flood is on');

editorEnv.actions();
const actionsOn = els['mc-route-actions-slot'].innerHTML;
assert(/<button[^>]*disabled[^>]*onclick="saveMcRouteEditor\(false\)"/.test(actionsOn),
  'Save is disabled when Always flood is on');
assert(/<button[^>]*disabled[^>]*onclick="mcRouteClearPath\(\)"/.test(actionsOn),
  'Clear path is disabled when Always flood is on');

editorEnv.hops();
assert(els['mc-route-hops-slot'].innerHTML.includes('Always flood'),
  'the hops slot explains that Always flood is on');

editorEnv.setState({ ...baseState, alwaysFlood: false });
editorEnv.render();
const htmlOff = els['modal-body'].innerHTML;
assert(htmlOff.includes('id="mc-route-always-flood"'), 'switch stays in the editor when off');
assert(!/id="mc-route-picker-toggle"[^>]*disabled/.test(htmlOff),
  'hop picker re-enables when Always flood is off');
assert(!/id="mc-route-search"[^>]*disabled/.test(htmlOff),
  'search re-enables when Always flood is off');
assert(!htmlOff.includes('Always flood is on'), 'the on-hint is gone when Always flood is off');
editorEnv.actions();
assert(!/disabled[^>]*onclick="saveMcRouteEditor\(false\)"/.test(els['mc-route-actions-slot'].innerHTML),
  'Save re-enables when Always flood is off');
assert(mountCalls.length === 1 && mountCalls[0] === false,
  'the map picker mounts again when Always flood is off');

// ---- editor opens from the contact's flag; toggle saves on change ----
const openFn = extract('openMcRouteEditor');
assert(openFn.includes('alwaysFlood: !!contact.always_flood'),
  'openMcRouteEditor initializes alwaysFlood from the contact');
const toggleFn = extract('mcRouteSetAlwaysFlood', '\n  }\n');
assert(toggleFn.includes('/contacts/${encodeURIComponent(st.contactId)}/always_flood'),
  'toggle posts to the contact always_flood endpoint');
assert(toggleFn.includes('always_flood: target'), 'toggle sends the always_flood boolean');
assert(!toggleFn.includes('showConfirm('), 'toggle saves immediately, with no extra confirmation');
assert(toggleFn.includes('Always flood is on: messages to this contact always flood.'),
  'toggle paints one status line when switched on');
assert(toggleFn.includes('Always flood is off: the radio learns a path again or you can set one.'),
  'toggle paints one status line when switched off');
assert(toggleFn.includes('_mcApplyRouteContact('), 'toggle updates the shared contact cache');

// ---- DM path bar ----
const barEnv = new Function([
  extract('escHtml'),
  extract('jsSafe'),
  extract('mcPathHopLabel'),
  extract('_mcDmPathBarHtml'),
  'return {_mcDmPathBarHtml};',
].join('\n'))();
const bar = barEnv._mcDmPathBarHtml;
let h = bar('aabbccddeeff', { always_flood: true, out_path_len: -1, out_path: '' }, 'r1', true);
assert(h.includes('>Always flood</span>'), 'DM path bar shows Always flood instead of the hop label');
assert(!h.includes('No stored path (flood)'), 'DM path bar does not show the flood placeholder when forced');
assert(!h.includes('clearMcDmPath'), 'no Clear path when Always flood is on');
assert(h.includes("openMcRouteEditor('aabbccddeeff','r1')"), 'Edit still opens the editor to turn it off');
h = bar('x', { always_flood: true, out_path_len: 2, out_path: 'aabb' }, 'r1', true);
assert(h.includes('>Always flood</span>') && !h.includes('clearMcDmPath'),
  'Always flood wins over any stale hop label and never offers Clear path');
h = bar('aabbccddeeff', { out_path_len: -1, out_path: '' }, 'r1', true);
assert(h.includes('No stored path (flood)'), 'unflagged flood-only contacts keep the old label');

// ---- Nodes row path column ----
assert((src.match(/c\.always_flood \? 'flood \(forced\)'/g) || []).length >= 2,
  'Nodes/History path column shows flood (forced)');

console.log('test_s543_om_m: all checks passed');
