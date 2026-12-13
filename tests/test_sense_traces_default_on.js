// Map/Sense Traces are on by default (S541, Filip 2026-12-13: "make the Traces on Map/Sense enabled
// by default"). The choice is remembered and only the Traces button writes it: never switched off =
// on; switched off = stays off. Traces come on when Sense shows the MC side with a connected radio.
// The real functions run here against fake browser state.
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

function extract(name) {
  const start = src.indexOf(`function ${name}(`);
  assert(start >= 0, `${name}() not found in app.js`);
  let depth = 0;
  for (let i = start; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error('unbalanced ' + name);
}

function world(opts = {}) {
  const store = Object.assign({}, opts.store || {});
  const w = {
    store,
    panelShown: opts.panelShown !== false,
    senseNet: opts.senseNet || 'mc',
    connected: opts.connected !== false,
    radio: opts.radio === undefined ? 'mc1' : opts.radio,
    on: !!opts.on,
    calls: [],
  };
  const code = [
    'let _mcRxTracesOn = w.on;',
    'const localStorage = { getItem: k => (k in w.store ? w.store[k] : null), setItem: (k, v) => { w.store[k] = String(v); } };',
    'const document = { getElementById: id => id === "sense-panel" ? { style: { display: w.panelShown ? "flex" : "none" } } : null };',
    'const mcLastStatus = { mc1: { status: w.connected ? "connected" : "disconnected" } };',
    'const _senseNet = w.senseNet;',
    'const activeMcRadioId = w.radio;',
    'function setMcTraces(on) { _mcRxTracesOn = !!on; w.calls.push(!!on); }',
    extract('_mcTracesWanted'),
    extract('_mcTracesRestore'),
    extract('toggleMcTraces'),
    'return { restore: _mcTracesRestore, toggle: toggleMcTraces, isOn: () => _mcRxTracesOn };',
  ].join('\n');
  w.api = new Function('w', code)(w);
  return w;
}

// 1. Never chosen: Sense on MC with a radio -> Traces come on.
let w = world();
w.api.restore();
assert(w.api.isOn() && w.calls.join() === 'true', 'default: on');
w.api.restore();
assert(w.calls.length === 1, 'already on: no second start');

// 2. Switched off with the button: remembered, a restore leaves them off.
w = world();
w.api.restore();
w.api.toggle();
assert(!w.api.isOn() && w.store.senseMcTraces === '0', 'button off is remembered');
w.api.restore();
assert(!w.api.isOn(), 'switched off stays off');
w.api.toggle();
assert(w.api.isOn() && w.store.senseMcTraces === '1', 'button on is remembered');

// 3. Not when the conditions are missing.
for (const [label, opts] of [
  ['Sense closed', { panelShown: false }],
  ['Sense on MT', { senseNet: 'mt' }],
  ['no MC radio connected', { connected: false }],
  ['no active MC radio', { radio: null }],
  ['MC hidden', { store: { mcHide: '1' } }],
]) {
  w = world(opts);
  w.api.restore();
  assert(!w.api.isOn() && w.calls.length === 0, label + ': stays off');
}

// 4. A stored "1" (switched on once) is on too.
w = world({ store: { senseMcTraces: '1' } });
w.api.restore();
assert(w.api.isOn(), 'stored on: on');

// 5. Wired where Sense shows MC and where the radio state is refreshed (covers a reconnect).
const vis = extract('_updateScanBtnVisibility');
assert(vis.indexOf('_mcTracesRestore()') > vis.indexOf('setMcTraces(false)'), 'restore after the disconnect stop');
// (sliced, not extract(): a brace inside a string in switchSenseNet throws the brace count off)
const sw = src.slice(src.indexOf('function switchSenseNet('), src.indexOf('function switchSenseNet(') + 4000);
const mcBranch = sw.slice(sw.indexOf("if (net === 'mc') {"), sw.indexOf('} else {', sw.indexOf("if (net === 'mc') {")));
assert(mcBranch.includes('_mcTracesRestore()'), 'restore when Sense switches to MC');
// Only the button writes the choice: closing Sense / a disconnect must not turn the default off.
assert((src.match(/setItem\('senseMcTraces'/g) || []).length === 1, 'one writer of the choice');
assert(extract('toggleMcTraces').includes("setItem('senseMcTraces'"), 'the writer is the button');

console.log('S541 Sense Traces on by default: all checks passed');
