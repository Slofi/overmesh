// S529: the two OM Position share buttons open a question, not a send.
//
// Run the REAL functions from app.js against stubs (same harness style as
// test_waypoint_dialog.js / test_om_position_source.js). What must hold:
//  - the title names the network AND the point (hand-picked or live fix);
//  - Cancel is focused and nothing is sent; Escape is Cancel;
//  - Radio only / Advert local / Advert flood POST the chosen mode;
//  - MC advert-location OFF is stated in the question, and only the explicit
//    "Turn it on" click calls the existing loc_policy route.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

function extract(name, endMarker = '\n  }') {
  const start = src.indexOf(`function ${name}(`);
  assert(start >= 0, `${name}() not found in app.js`);
  const end = src.indexOf(endMarker, start);
  assert(end > start, `${name}() has no end marker`);
  return src.slice(start, end + endMarker.length);
}

const names = [
  '_gpsSharePosition', '_gpsShareTitle', '_gpsShareNetworkName', '_gpsShareOffMcRadios',
  '_gpsSharePolicyWarning', '_gpsShareBody', '_gpsShareRender', '_gpsShareCleanup',
  'gpsShareCancel', 'gpsPushToNode', 'gpsShareSend', 'gpsShareTurnOnPolicy',
];

function make() {
  const fn = new Function([
    'let _omPosSource = "manual", _omManualPos = null, _localGpsPos = null;',
    'let _gpsShareNetwork = null, _gpsShareEsc = null;',
    'let mcLastStatus = {};',
    'const BASE_PATH = "";',
    'const calls = [], listeners = {};',
    'let modal = {title: "", body: "", open: false}; let focused = "";',
    'function escHtml(s) { return String(s); }',
    'function openModal(title, body) { modal = {title, body, open: true}; }',
    'function closeModal() { modal.open = false; _gpsShareCleanup(); }',
    'function setStatus() {}',
    'const document = {',
    '  addEventListener: (ev, f) => { listeners[ev] = f; },',
    '  removeEventListener: (ev, f) => { if (listeners[ev] === f) delete listeners[ev]; },',
    '  getElementById: id => ({id, style: {}, textContent: "", focus() { focused = id; }}),',
    '};',
    'const setTimeout = fn => { try { fn(); } catch (_) {} return 0; };',
    'function fetch(url, opts) {',
    '  calls.push({url, body: opts && opts.body ? JSON.parse(opts.body) : null});',
    '  return Promise.resolve({ok: true, json: () => Promise.resolve({ok: true})});',
    '}',
    ...names.map(n => extract(n)),
    'return { gpsPushToNode, gpsShareSend, gpsShareCancel, gpsShareTurnOnPolicy,',
    '  modal: () => modal, calls, listeners, focused: () => focused, mc: () => mcLastStatus,',
    '  set: (k, v) => { eval(k + " = v"); } };',
  ].join('\n'));
  return fn();
}

const PICK = {lat: 46.05123, lon: 14.50567};
const FIX = {lat: 46.10001, lon: 14.60002};

(async () => {
  // --- hand-picked title, exact buttons, Cancel focused, nothing sent ----------
  let t = make();
  t.set('_omPosSource', 'manual');
  t.set('_omManualPos', PICK);
  t.gpsPushToNode('mt');
  let m = t.modal();
  assert(m.open, 'the button must open the question');
  assert(m.title === 'Share with MT: Hand-picked 46.05123, 14.50567',
    'title must name the network and the hand-picked point, got: ' + m.title);
  ['Cancel', 'Radio only', 'Advert local', 'Advert flood'].forEach(label => {
    assert(m.body.includes('>' + label + '<'), `the question must offer ${label}`);
  });
  assert(t.focused() === 'gps-share-cancel', 'Cancel must be focused (the default)');
  assert(t.calls.length === 0, 'opening the question must send nothing');

  t.gpsShareCancel();
  assert(t.modal().open === false, 'Cancel must close the question');
  assert(t.calls.length === 0, 'Cancel must send nothing');

  // --- closing without choosing sends nothing ----------------------------------
  // Escape is handled by the ONE global overlay manager (S542 OM-X3): the
  // action-modal is a registered overlay and closes via closeModal(), which runs
  // _gpsShareCleanup(); test_om_x3.js proves that path for every overlay.
  t = make();
  t.set('_omPosSource', 'manual');
  t.set('_omManualPos', PICK);
  t.gpsPushToNode('mc');
  t.gpsShareCancel();
  assert(t.modal().open === false, 'closing the question leaves nothing open');
  assert(t.calls.length === 0, 'closing without choosing must send nothing');

  // --- a GPS source titles the live fix, not the hand-picked point -------------
  t = make();
  t.set('_omPosSource', 'usb');
  t.set('_omManualPos', PICK);
  t.set('_localGpsPos', FIX);
  t.gpsPushToNode('mc');
  assert(t.modal().title === 'Share with MC: Live GPS fix 46.10001, 14.60002',
    'title must name the live fix, got: ' + t.modal().title);

  // --- the chosen mode is what is POSTed --------------------------------------
  for (const mode of ['radio', 'local', 'flood']) {
    t = make();
    t.set('_omPosSource', 'manual');
    t.set('_omManualPos', PICK);
    t.gpsPushToNode('mc');
    t.gpsShareSend(mode);
    await new Promise(r => setImmediate(r));
    assert(t.calls.length === 1, `${mode}: exactly one POST`);
    assert(t.calls[0].url === '/api/gps/push', `${mode}: must use /api/gps/push`);
    assert(t.calls[0].body.network === 'mc' && t.calls[0].body.mode === mode,
      `${mode}: must post the network and mode, got ${JSON.stringify(t.calls[0].body)}`);
  }

  // --- MC advert location OFF: stated, and only the click changes it -----------
  t = make();
  t.set('mcLastStatus', {
    mc1: {status: 'connected', name: 'CD-MC', adv_loc_policy: 0},
    mc2: {status: 'connected', name: 'CD-MC2', adv_loc_policy: 1},
  });
  t.set('_omPosSource', 'manual');
  t.set('_omManualPos', PICK);
  t.gpsPushToNode('mc');
  m = t.modal();
  assert(m.body.includes('Location in adverts is OFF on <b>CD-MC</b>: the advert would go out without a position.'),
    'the question must say the MC advert would go out without a position');
  assert(m.body.includes('>Turn it on<'), 'the question must offer "Turn it on"');
  assert(t.calls.length === 0, 'opening the question must not change the radio setting');

  const turnedOn = t.gpsShareTurnOnPolicy();
  await new Promise(r => setImmediate(r));
  await turnedOn;
  assert(t.calls.length === 1, 'Turn it on must make exactly one loc_policy call');
  assert(t.calls[0].url === '/api/mc/mc1/loc_policy', 'Turn it on must use the existing loc_policy route');
  assert(t.calls[0].body.policy === 1, 'Turn it on must send policy 1');
  assert(!t.calls.some(c => c.url === '/api/gps/push'), 'Turn it on must not send a position');
  assert(t.mc().mc1.adv_loc_policy === 1, 'the local MC status must show the policy on');
  assert(!t.modal().body.includes('Location in adverts is OFF'), 'the warning must clear after it is on');

  // --- MT has no advert-location policy: never show that MC-only warning ------
  t = make();
  t.set('mcLastStatus', {mc1: {status: 'connected', name: 'CD-MC', adv_loc_policy: 0}});
  t.set('_omPosSource', 'manual');
  t.set('_omManualPos', PICK);
  t.gpsPushToNode('mt');
  assert(!t.modal().body.includes('Location in adverts is OFF'),
    'the MC advert-location warning must not appear for Meshtastic');

  console.log('ok: share question names the point, defaults to Cancel, and sends only the chosen mode');
})().catch(e => { console.error('FAIL: ' + (e && e.message || e)); process.exit(1); });
