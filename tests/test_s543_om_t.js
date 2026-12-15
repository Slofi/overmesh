// S543 round OM-T — "Trace there and back" in the MC route editor.
//
// Drives the REAL functions from static/js/app.js in a fake DOM and pins:
//  - the button "Trace there and back" with the transmit tooltip;
//  - disabled with a hint when there are no hops, the radio is disconnected,
//    Silent Running is on, or a trace is already waiting;
//  - nothing is saved by tracing (posts only to /trace_path);
//  - a matching TRACE_DATA maps path hashes to names and shows every link
//    "us -> A", "A -> B", ... "A -> us" with the SNR and snrClass colours;
//  - TRACE_DATA for another tag (or radio) is ignored and the trace stays busy;
//  - timeout shows "No trace came back: the route broke somewhere";
//  - ARMED: removing the tag check accepts a foreign tag and FAILS
//    "accept a foreign tag".
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

// Brace-matching extractor that understands template literals with nested
// `${ ... }` interpolations (needed by _mcRouteRenderTrace).
function extract(source, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(source);
  assert(m, `${name}() not found`);
  let i = m.index;
  // find parameter list end
  let paren = source.indexOf('(', m.index + m[0].length - 1);
  let pd = 0, closeParen = -1, q = null, esc = false;
  for (let k = paren; k < source.length; k++) {
    const c = source[k];
    if (q) {
      if (esc) esc = false;
      else if (c === '\\') esc = true;
      else if (c === q) q = null;
      continue;
    }
    if (c === "'" || c === '"') { q = c; continue; }
    if (c === '(') pd++;
    else if (c === ')') { pd--; if (pd === 0) { closeParen = k; break; } }
  }
  assert(closeParen > paren, `${name}() parameter list not closed`);
  let brace = source.indexOf('{', closeParen + 1);
  assert(brace >= 0, `${name}() body not found`);

  let depth = 0;
  // modes: 'code' | 'sq' | 'dq' | 'tpl' | 'tpl-expr' (with brace depth saved)
  const stack = [{ mode: 'code' }];
  let line = false, block = false;
  for (let j = brace; j < source.length; j++) {
    const c = source[j], n = source[j + 1];
    const top = stack[stack.length - 1];
    if (line) { if (c === '\n') line = false; continue; }
    if (block) { if (c === '*' && n === '/') { block = false; j++; } continue; }
    if (top.mode === 'sq' || top.mode === 'dq') {
      if (top.esc) top.esc = false;
      else if (c === '\\') top.esc = true;
      else if ((top.mode === 'sq' && c === "'") || (top.mode === 'dq' && c === '"')) stack.pop();
      continue;
    }
    if (top.mode === 'tpl') {
      if (top.esc) { top.esc = false; continue; }
      if (c === '\\') { top.esc = true; continue; }
      if (c === '`') { stack.pop(); continue; }
      if (c === '$' && n === '{') {
        stack.push({ mode: 'tpl-expr', depth: 0 });
        j++;
        continue;
      }
      continue;
    }
    // code or tpl-expr
    if (c === '/' && n === '/') { line = true; j++; continue; }
    if (c === '/' && n === '*') { block = true; j++; continue; }
    if (c === "'" ) { stack.push({ mode: 'sq' }); continue; }
    if (c === '"' ) { stack.push({ mode: 'dq' }); continue; }
    if (c === '`') { stack.push({ mode: 'tpl' }); continue; }
    if (c === '{') {
      if (top.mode === 'tpl-expr') top.depth++;
      else depth++;
      continue;
    }
    if (c === '}') {
      if (top.mode === 'tpl-expr') {
        if (top.depth > 0) top.depth--;
        else stack.pop(); // back to template literal
        continue;
      }
      depth--;
      if (depth === 0) return source.slice(m.index, j + 1);
    }
  }
  assert(false, `${name}() body not closed`);
}

const A_FULL = 'aa00' + '01'.repeat(30);
const B_FULL = 'bb00' + '02'.repeat(30);
const C_FULL = 'cc00' + '03'.repeat(30);
const CONTACTS = {
  [A_FULL]: { id: 'aa00', full_key: A_FULL, long_name: 'Alpha', type: 2 },
  [B_FULL]: { id: 'bb00', full_key: B_FULL, long_name: 'Bravo', type: 2 },
  [C_FULL]: { id: 'cc00', full_key: C_FULL, long_name: 'Charlie', type: 2 },
};

function decodeHtml(s) {
  return String(s || '')
    .replace(/&gt;/g, '>')
    .replace(/&lt;/g, '<')
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, '&');
}

function buildEnv(opts = {}) {
  const els = {
    'mc-route-actions-slot': { innerHTML: '' },
    'mc-route-trace-slot': { innerHTML: '' },
  };
  const doc = { getElementById: id => els[id] || null };
  const timers = [];
  const cleared = [];
  const fetchCalls = [];
  let nextTimerId = 0;
  const fakeSetTimeout = (fn, ms) => {
    const id = ++nextTimerId;
    timers.push({ id, fn, ms });
    return id;
  };
  const fakeClearTimeout = id => { cleared.push(id); };
  const fetchImpl = opts.fetchImpl || (async (url, init) => {
    fetchCalls.push({ url, init });
    return { ok: false, status: 500, json: async () => ({ error: 'no fetch stub' }) };
  });
  const fnSrc = name => (opts.overrides && opts.overrides[name]) || extract(src, name);
  const code = `
    const mcContacts = __contactsArg;
    const mcLastStatus = __statusArg;
    let _silentMode = __silentArg;
    const document = __doc;
    const BASE_PATH = __basePath;
    const fetch = __fetchImpl;
    const setTimeout = __setTimeout;
    const clearTimeout = __clearTimeout;
    const console = { warn: () => {}, log: () => {} };
    let _mcRouteEditor = null;
    let __refreshes = 0;
    function escHtml(s) {
      if (s == null) return '';
      return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
    }
    ${extract(src, 'snrClass')}
    ${extract(src, 'findMcContactByKeyPrefix')}
    ${fnSrc('_mcRouteTraceBlockReason')}
    ${fnSrc('_mcRouteTraceHopLabel')}
    ${fnSrc('_mcRouteTraceOutAndBackLabels')}
    ${fnSrc('_mcRouteSnrText')}
    ${fnSrc('_mcRouteTraceSplitPath')}
    ${fnSrc('_mcRouteTraceRows')}
    ${fnSrc('_mcRouteTraceClearTimer')}
    ${fnSrc('_mcRouteRenderTrace')}
    ${fnSrc('mcRouteTracePath')}
    ${fnSrc('_mcRouteTraceOnData')}
    ${fnSrc('_mcRouteRenderActions')}
    function _mcRouteRefresh() {
      __refreshes++;
      if (typeof _mcRouteRenderActions === 'function') _mcRouteRenderActions();
      if (typeof _mcRouteRenderTrace === 'function') _mcRouteRenderTrace();
    }
    return {
      els: __elsArg, timers: __timersArg, cleared: __clearedArg, fetchCalls: __fetchCallsArg,
      setState: v => { _mcRouteEditor = v; },
      state: () => _mcRouteEditor,
      renderActions: () => _mcRouteRenderActions(),
      renderTrace: () => _mcRouteRenderTrace(),
      tracePath: () => mcRouteTracePath(),
      onData: d => _mcRouteTraceOnData(d),
      rows: (d, t, rid) => _mcRouteTraceRows(d, t, rid),
      outAndBack: (hops, rid) => _mcRouteTraceOutAndBackLabels(hops, rid),
      blockReason: st => _mcRouteTraceBlockReason(st),
      split: (hex, size) => _mcRouteTraceSplitPath(hex, size),
      refreshes: () => __refreshes,
      setSilent: v => { _silentMode = v; },
      setStatus: v => {
        Object.keys(mcLastStatus).forEach(k => delete mcLastStatus[k]);
        Object.assign(mcLastStatus, v);
      },
    };
  `;
  return new Function(
    '__contactsArg', '__statusArg', '__silentArg', '__doc', '__basePath',
    '__fetchImpl', '__setTimeout', '__clearTimeout',
    '__elsArg', '__timersArg', '__clearedArg', '__fetchCallsArg', code,
  )(
    opts.contacts || { r1: CONTACTS },
    opts.status || { r1: { status: 'connected' } },
    !!opts.silent,
    doc,
    '',
    fetchImpl,
    fakeSetTimeout,
    fakeClearTimeout,
    els, timers, cleared, fetchCalls,
  );
}

function baseState(extra = {}) {
  return {
    radioId: 'r1', contactId: 'c1', contactName: 'Target',
    selected: ['aa00', 'bb00', 'cc00'], pathHashMode: 2,
    alwaysFlood: false, query: '', saving: false,
    statusMessage: '', statusKind: '', picker: false, pickTarget: null,
    trace: null,
    ...extra,
  };
}

function traceButtonTag(html) {
  return (html.match(/<button[^>]*id="mc-route-trace-btn"[^>]*>/) || [''])[0];
}

function foreignTagErrors(env, state, data) {
  env.setState(state);
  const accepted = env.onData(data);
  if (accepted) {
    return [`accept a foreign tag: editor took TRACE_DATA tag ${data.tag} while waiting for ${state.trace.tag}`];
  }
  if (state.trace.status !== 'busy') {
    return [`foreign tag changed the trace state to ${state.trace.status}`];
  }
  return [];
}

const SAMPLE_DATA = {
  type: 'mc_trace_data', radio_id: 'r1', tag: 1234, path_len: 5, flags: 1,
  path: [
    { hash: 'aa00', snr: 7.5 },
    { hash: 'bb00', snr: -2.5 },
    { hash: 'cc00', snr: 10.25 },
    { hash: 'bb00', snr: -3 },
    { hash: 'aa00', snr: 4.5 },
    { snr: 6 },
  ],
};

// ── 1. UI button states ────────────────────────────────────────────────────
{
  const env = buildEnv({ contacts: { r1: CONTACTS }, status: { r1: { status: 'connected' } }, silent: false });
  env.setState(baseState());
  env.renderActions();
  const html = env.els['mc-route-actions-slot'].innerHTML;
  const btn = traceButtonTag(html);
  assert(btn, 'the route editor has a Trace there and back button');
  assert(html.includes('>Trace there and back</button>'), 'button label is exactly "Trace there and back"');
  assert(!/\bdisabled\b/.test(btn), 'button is enabled with hops, connected radio, Silent off');
  assert(btn.includes('Sends a trace along this route and back'), 'tooltip says it transmits');
  assert(html.includes('Nothing is saved'), 'the caption says tracing saves nothing');

  // no hops
  env.setState(baseState({ selected: [] }));
  env.renderActions();
  env.renderTrace();
  assert(/\bdisabled\b/.test(traceButtonTag(env.els['mc-route-actions-slot'].innerHTML)),
    'button disabled with no hops');
  assert(env.els['mc-route-actions-slot'].innerHTML.includes('Add at least one hop to trace.'),
    'hint says no hops when disabled');
  assert(env.els['mc-route-trace-slot'].innerHTML.includes('Add at least one hop to trace.'),
    'trace slot shows the no-hops hint');

  // radio disconnected
  env.setStatus({ r1: { status: 'disconnected' } });
  env.setState(baseState());
  env.renderActions();
  env.renderTrace();
  const discHtml = env.els['mc-route-actions-slot'].innerHTML;
  assert(/\bdisabled\b/.test(traceButtonTag(discHtml)), 'button disabled when radio disconnected');
  assert(discHtml.includes('Radio not connected'), 'hint says the radio is disconnected');
  assert(env.els['mc-route-trace-slot'].innerHTML.includes('Radio not connected'),
    'trace slot shows the disconnected hint');

  // Silent Running
  env.setStatus({ r1: { status: 'connected' } });
  env.setSilent(true);
  env.setState(baseState());
  env.renderActions();
  env.renderTrace();
  const silentHtml = env.els['mc-route-actions-slot'].innerHTML;
  assert(/\bdisabled\b/.test(traceButtonTag(silentHtml)), 'button disabled while Silent Running is on');
  assert(silentHtml.includes('Silent Running is on'), 'hint says Silent Running blocks it');
  assert(env.els['mc-route-trace-slot'].innerHTML.includes('Silent Running is on'),
    'trace slot shows the Silent Running hint');

  // busy
  env.setSilent(false);
  env.setState(baseState({ trace: { status: 'busy', tag: 1, radioId: 'r1', rows: [], timeoutS: 12 } }));
  env.renderActions();
  const busyHtml = env.els['mc-route-actions-slot'].innerHTML;
  assert(/\bdisabled\b/.test(traceButtonTag(busyHtml)), 'button disabled while a trace waits');
  assert(busyHtml.includes('already waiting'), 'hint says a trace is in flight');

  // source wiring: slot in the editor, refresh renders it, trace_path is the only POST
  assert(/function renderMcRouteEditor[\s\S]*id="mc-route-trace-slot"/.test(src),
    'the editor template has the trace result slot');
  assert(/function _mcRouteRefresh[\s\S]*_mcRouteRenderTrace\(\)/.test(src),
    'the editor refresh renders the trace panel');
  const tracePathSrc = extract(src, 'mcRouteTracePath');
  assert(tracePathSrc.includes('/api/mc/${encodeURIComponent(st.radioId)}/trace_path'),
    'tracing posts to the trace_path endpoint');
  assert(!tracePathSrc.includes('saveMcRouteEditor') && !tracePathSrc.includes('/route`'),
    'tracing never saves the route');
  assert(!tracePathSrc.includes('showAlert(') && !tracePathSrc.includes('showToast('),
    'tracing gives one inline feedback, no alert/toast');
  assert(/_mcHandleTraceData[\s\S]{0,400}_mcRouteTraceOnData\(data\)/.test(src),
    'mc_trace_data is routed to the editor handler');
  assert(extract(src, 'mcRouteTracePath').includes('path_hash_mode: mode'),
    'tracing sends the editor path_hash_mode');
}

// ── 2. out-and-back labels and path splitting ──────────────────────────────
{
  const env = buildEnv();
  assert(JSON.stringify(env.outAndBack(['aa00', 'bb00', 'cc00'], 'r1'))
    === JSON.stringify(['Alpha', 'Bravo', 'Charlie', 'Bravo', 'Alpha']),
  'out-and-back labels for [A,B,C] are A B C B A');
  assert(JSON.stringify(env.outAndBack(['aa00'], 'r1')) === JSON.stringify(['Alpha']),
    'single hop label appears once');
  assert(JSON.stringify(env.split('aa00bb00', 2)) === JSON.stringify(['aa00', 'bb00']),
    'path splitting uses the chosen hash size');
}

// ── 3. TRACE_DATA maps hashes to names + per-link SNRs ─────────────────────
{
  const env = buildEnv({ contacts: { r1: CONTACTS }, status: { r1: { status: 'connected' } }, silent: false });
  const st = baseState({
    trace: {
      status: 'busy', tag: 1234, radioId: 'r1',
      hops: ['aa00', 'bb00', 'cc00'],
      pathNames: ['Alpha', 'Bravo', 'Charlie', 'Bravo', 'Alpha'],
      rows: [], timeoutS: 20, timer: 77, message: '',
    },
  });
  env.setState(st);
  env.renderTrace();
  const busy = env.els['mc-route-trace-slot'].innerHTML;
  assert(busy.includes('Tracing route and back'), 'busy state is shown while waiting');
  assert(busy.includes('TRACE_DATA') && busy.includes('20 s'), 'busy state names the wait and timeout');

  assert(env.onData(SAMPLE_DATA) === true, 'matching tag is accepted');
  assert(env.cleared.includes(77), 'the timeout timer is cleared when data arrives');
  assert(st.trace.status === 'done', 'matching tag marks the trace done');
  env.renderTrace();
  const html = env.els['mc-route-trace-slot'].innerHTML;
  const text = decodeHtml(html);
  for (const s of ['Trace result', 'Out', 'us -> Alpha', 'Alpha -> Bravo',
    'Bravo -> Charlie', 'Charlie -> Bravo', 'Bravo -> Alpha',
    'Back to us', 'Alpha -> us']) {
    assert(text.includes(s), `result table missing "${s}"`);
  }
  for (const s of ['7.5 dB', '-2.5 dB', '10.25 dB', '-3 dB', '4.5 dB', '6 dB']) {
    assert(text.includes(s), `result table missing SNR "${s}"`);
  }
  assert(html.includes('class="snr-good">7.5 dB</td>'), '7.5 dB uses the app good SNR colour');
  assert(html.includes('class="snr-ok">-2.5 dB</td>'), '-2.5 dB uses the app ok SNR colour');
  assert(html.includes('class="snr-good">10.25 dB</td>'), '10.25 dB uses the app good SNR colour');

  // No final SNR in the data -> no "-> us" row.
  const withoutFinal = env.rows(
    { path: [{ hash: 'aa00', snr: 1 }, { hash: 'bb00', snr: 2 }] },
    { hops: ['aa00', 'bb00'] }, 'r1',
  );
  assert(withoutFinal.rows.length === 2, 'rows without final SNR are just the path entries');
  assert(!withoutFinal.rows.some(r => r.link.endsWith('-> us')),
    'no "-> us" row when the data has no final SNR');
}

// ── 4. foreign tag / foreign radio ignored ─────────────────────────────────
{
  const env = buildEnv();
  const st = baseState({
    trace: {
      status: 'busy', tag: 1234, radioId: 'r1',
      hops: ['aa00', 'bb00', 'cc00'],
      pathNames: ['Alpha', 'Bravo', 'Charlie', 'Bravo', 'Alpha'],
      rows: [], timeoutS: 20, timer: 88, message: '',
    },
  });
  const errs = foreignTagErrors(env, st, { ...SAMPLE_DATA, tag: 9999 });
  assert(errs.length === 0, errs.join('; '));
  assert(st.trace.status === 'busy' && st.trace.rows.length === 0,
    'a foreign tag leaves the editor busy with no rows');
  assert(env.cleared.length === 0, 'a foreign tag does not clear the timeout timer');
  env.renderTrace();
  const html = env.els['mc-route-trace-slot'].innerHTML;
  assert(html.includes('Tracing route and back') && !html.includes('Trace result'),
    'the panel stays in the busy state after a foreign tag');
  assert(env.onData({ ...SAMPLE_DATA, tag: 1234, radio_id: 'other' }) === false,
    'a tag from another radio is ignored');
}

// ── 5. timeout -> no-data message ──────────────────────────────────────────
(async () => {
  const fetchCalls = [];
  const fetchImpl = async (url, init) => {
    fetchCalls.push({ url, init });
    return {
      ok: true, status: 200,
      json: async () => ({
        ok: true, tag: 4321,
        path: 'aa00bb00cc00bb00aa00',
        path_hashes: ['aa00', 'bb00', 'cc00', 'bb00', 'aa00'],
        hash_size: 2, flags: 1, path_len: 5, timeout_s: 20,
        route_hops: [],
      }),
    };
  };
  const env = buildEnv({
    contacts: { r1: CONTACTS }, status: { r1: { status: 'connected' } },
    silent: false, fetchImpl,
  });
  env.setState(baseState());
  await env.tracePath();
  assert(fetchCalls.length === 1, 'tracing sends exactly one POST');
  assert(fetchCalls[0].url.endsWith('/api/mc/r1/trace_path'), 'POST goes to trace_path');
  assert(fetchCalls[0].init.method === 'POST', 'trace_path uses POST');
  const body = JSON.parse(fetchCalls[0].init.body);
  assert(JSON.stringify(body.hops) === JSON.stringify(['aa00', 'bb00', 'cc00']),
    'tracing sends the hops currently in the editor');
  assert(body.path_hash_mode === 2, 'tracing sends the chosen path_hash_mode');
  const st = env.state();
  assert(st.trace.status === 'busy' && st.trace.tag === 4321, 'trace waits for the returned tag');
  assert(st.trace.timeoutS === 20, 'timeout comes from the server (10 s + 2 s per hop)');
  assert(env.timers.length === 1 && env.timers[0].ms === 20000, 'UI timer uses the same timeout');
  env.renderTrace();
  assert(env.els['mc-route-trace-slot'].innerHTML.includes('TRACE_DATA'),
    'busy panel is shown after the POST returns');
  env.timers[0].fn();
  assert(st.trace.status === 'nodata', 'timeout switches the trace to nodata');
  env.renderTrace();
  const html = env.els['mc-route-trace-slot'].innerHTML;
  assert(html.includes('No trace came back: the route broke somewhere'),
    'timeout shows the exact no-data message');
  assert(html.includes('no partial result'), 'the no-data panel says there is no partial report');

  // Data before the timeout wins and the later timer does nothing.
  const env2 = buildEnv({
    contacts: { r1: CONTACTS }, status: { r1: { status: 'connected' } },
    silent: false, fetchImpl,
  });
  env2.setState(baseState());
  await env2.tracePath();
  assert(env2.timers.length === 1, 'second env has one timeout timer');
  assert(env2.onData({ ...SAMPLE_DATA, tag: 4321 }) === true, 'matching data arrives before timeout');
  assert(env2.state().trace.status === 'done', 'trace is done before the timeout fires');
  env2.timers[0].fn();
  assert(env2.state().trace.status === 'done', 'the stale timeout does not overwrite the result');

  // ── 6. ARMED: accept a foreign tag must FAIL ─────────────────────────────
  const original = extract(src, '_mcRouteTraceOnData');
  const needle = 'if (String(data.tag) !== String(tr.tag)) return false;';
  assert(original.includes(needle), 'ARM setup: tag check not found');
  const mutated = original.replace(needle,
    'if (false && String(data.tag) !== String(tr.tag)) return false;');
  assert(mutated !== original, 'ARM setup: mutation did not change the function');
  const armedEnv = buildEnv({ overrides: { _mcRouteTraceOnData: mutated } });
  const armedState = baseState({
    trace: {
      status: 'busy', tag: 1234, radioId: 'r1', hops: ['aa00'],
      pathNames: ['Alpha'], rows: [], timeoutS: 12, timer: null, message: '',
    },
  });
  const armedErrs = foreignTagErrors(armedEnv, armedState, { ...SAMPLE_DATA, tag: 9999 });
  assert(armedErrs.length > 0 && /accept a foreign tag/.test(armedErrs[0]),
    'ARM: accepting a foreign tag must FAIL with "accept a foreign tag"');

  console.log('test_s543_om_t: all checks passed');
})().catch(err => {
  console.error('FAIL: ' + (err && err.stack || err));
  process.exit(1);
});
