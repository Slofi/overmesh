// MC Traces: a MESSAGE row waits for its decoded message (S541 round P).
//
// The radio's RX log line is pushed live a moment BEFORE the decoded message, and
// only the message names the sender (the sender -> first repeater leg Filip found
// missing when testing from EDA1). Before this round a TEXT_MSG / GRP_TXT row was
// launched on the SSE line at once, so the trace started at the first repeater;
// the 5 s poll used to save it only by accident, because it always came after the
// message. Now the row waits for its activity-log entry (or 1500 ms, then it is
// drawn as heard), per view, bounded.
//
// The REAL functions from app.js run against fakes (not grepped), with a fake
// clock, so the arming mutations fail here:
//   * launch message rows at once -> "nothing launched before the message" FAILS,
//     and the first-point test fails too;
//   * no timeout -> "the unmatched row launches at 1500 ms" FAILS.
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

const keyLine = src.match(/^  const _mcRxKey = r => .*$/m);
assert(keyLine, '_mcRxKey not found in app.js');

const RADIO = [45.60, 13.80];   // ERA-3
const EDA1 = [45.70, 13.70];
const HOPS = { ead8: [45.65, 13.75], c1e9: [45.62, 13.90] };
const T = 1797106271;           // the message's server ts (real EDA1 row, S541)

function msg(over = {}) {
  return {
    kind: 'message', name: 'EDA1', radioId: 'R1', fromId: '?', hopLen: 1,
    lat: EDA1[0], lon: EDA1[1], msgTs: T, ts_epoch: T + 1,
    path: 'ead8', rx_rssi: -101, rx_snr: 9.25, snr: 9.25,
    rx_copies: [{ path: 'ead8', rx_rssi: -101, rx_snr: 9.25 }],
    ...over,
  };
}

function row(over = {}) {
  return {
    ts: T, path: 'ead8', path_len: 1, path_hash_size: 2, payload_type: 'GRP_TXT',
    route_type: 'TC_FLOOD', rssi: -101.0, snr: 9.25, radio_id: 'R1', ...over,
  };
}

function makeEnv() {
  const launched = [];
  const timers = [];
  const entries = [];
  const env = new Function('entries', 'launched', 'timers', 'RADIO', 'HOPS', [
    'const MC_RX_FETCH_LIMIT = 200;',
    'const MC_RX_SEED_COUNT = 12; const MC_RX_SEED_STAGGER_MS = 260;',
    'const MC_RX_MSG_WAIT_MS = 1500;',
    'const MC_RX_PENDING_MAX = 50;',
    'const MC_RX_DIRECT_MATCH_S = 20;',
    'let leafletMap = "MAIN", pipMap = "MINI";',
    'let _mcRxTracesOn = true, _senseNet = "mc", activeMcRadioId = "R1";',
    'let _mcRxRows = [], _mcRxSeen = new Set(), _pipRxRows = [], _pipRxSeen = new Set();',
    'let _mcRxHidden = new Set();',
    'let _mcRxPending = [];',
    'let _mcRxAnims = [], _mcRxRaf = null;',
    'let pipActive = false;',
    'let _mcSenseLogEntries = entries;',
    'function _pipRxActive() { return pipActive; }',
    'function _renderMcTraceLegend() {}',
    'function _mcRxUpdateCount() {}',
    'function _mcRxLaunch(res, map) { launched.push({res, map}); }',
    'function _mcRxRemoveAnim() {}',
    'function cancelAnimationFrame() {}',
    'function _mcSenseRadioPos() { return [RADIO[0], RADIO[1]]; }',
    'function _mcPickPathHopResolution(hash) {',
    '  const p = HOPS[hash];',
    '  return p ? { contact: { latitude: p[0], longitude: p[1], adv_name: "R-" + hash } } : null;',
    '}',
    'function setTimeout(fn, ms) { const t = {fn, ms, cleared: false, ran: false}; timers.push(t); return t; }',
    'function clearTimeout(t) { if (t) t.cleared = true; }',
    keyLine[0],
    extract('_mcRxHops'),
    extract('_mcRxDirectSender'),
    extract('_mcRxHexPath'),
    extract('_mcRxRelayedSender'),
    extract('_mcRxPathResult'),
    extract('_mcRxPlay'),
    extract('_mcRxWaitsForMessage'),
    extract('_mcRxPendingSeenSet'),
    extract('_mcRxPendingStillLive'),
    extract('_mcRxPendingDrop'),
    extract('_mcRxPendingMatches'),
    extract('_mcRxPendingLaunch'),
    extract('_mcRxPendingAdd'),
    extract('_mcRxPendingAfterMessage'),
    extract('_mcRxPendingClear'),
    extract('_clearMcRxLines'),
    extract('_mcRxObsLive'),
    'return {',
    '  live: _mcRxObsLive,',
    '  pollMain: () => { _mcRxSeen = _mcRxPlay(_mcRxRows, _mcRxSeen, false, leafletMap, () => _mcRxTracesOn); },',
    '  pollPip: () => { _pipRxSeen = _mcRxPlay(_pipRxRows, _pipRxSeen, false, pipMap, _pipRxActive); },',
    '  addEntry: e => { _mcSenseLogEntries.unshift(e); _mcRxPendingAfterMessage(); },',
    '  pending: () => _mcRxPending, timers, launched,',
    '  mainSeen: () => _mcRxSeen, pipSeen: () => _pipRxSeen, key: _mcRxKey,',
    '  setTraces: v => { _mcRxTracesOn = v; }, setNet: v => { _senseNet = v; },',
    '  setRid: v => { activeMcRadioId = v; }, setPip: v => { pipActive = v; },',
    '  hide: t => _mcRxHidden.add(t),',
    '  clearView: _clearMcRxLines,',
    '  runTimers: () => timers.filter(t => !t.cleared && !t.ran).forEach(t => { t.ran = true; t.fn(); }),',
    '};',
  ].join('\n'))(entries, launched, timers, RADIO, HOPS);
  return env;
}

const same = (a, b) => a && b && a[0] === b[0] && a[1] === b[1];

// ── 1. The matching message entry launches ONE trace from the sender ────────
// (First, because the launch-at-once arming mutation must fail HERE: the trace
// would already have been drawn without the sender, so the first point is ead8.)
{
  const env = makeEnv();
  env.live('R1', row());
  env.addEntry(msg());
  assert(env.launched.length === 1, 'the message entry launches exactly one trace, got ' + env.launched.length);
  const { res, map } = env.launched[0];
  assert(map === 'MAIN', 'on the view that was waiting (main map), got ' + map);
  assert(same(res.points[0], EDA1), 'the first point is the sender, got ' + JSON.stringify(res.points[0]));
  assert(same(res.points[1], HOPS.ead8), 'then the first repeater');
  assert(same(res.points[res.points.length - 1], RADIO), 'and it ends at our radio');
  assert(res.relayedSender === 'EDA1', 'the tooltip can name the sender');
  assert(env.pending().length === 0, 'a launched row leaves the pending list');
  assert(env.timers[0].cleared === true, 'its timeout is cancelled');
  env.runTimers();
  assert(env.launched.length === 1, 'the timeout cannot launch the same row twice');
}

// ── 2. A message row does NOT launch before its decoded message ─────────────
{
  const env = makeEnv();
  env.live('R1', row());
  assert(env.launched.length === 0, 'a GRP_TXT row launches nothing before its message');
  assert(env.pending().length === 1, 'it waits in the pending list');
  assert(env.mainSeen().has(env.key(row())), 'pending marks it seen so the poll cannot launch it');
  assert(env.timers.length === 1 && env.timers[0].ms === 1500, 'one 1500 ms timer per pending row');

  // The 5 s poll must not launch a pending row meanwhile.
  env.pollMain();
  assert(env.launched.length === 0, 'the 5 s poll does not launch a pending row');
}

// ── 3. Unmatched: launches at 1500 ms as before, sender unknown ─────────────
{
  const env = makeEnv();
  env.live('R1', row());
  assert(env.launched.length === 0, 'nothing at arrival');
  env.runTimers();
  assert(env.launched.length === 1, 'the unmatched row launches when the wait ends');
  const { res } = env.launched[0];
  assert(!res.relayedSender && !res.sender, 'without a sender, exactly as today');
  assert(same(res.points[0], HOPS.ead8), 'it starts at the first repeater as before');
  assert(env.pending().length === 0, 'and is dropped from pending');
}

// ── 4. Every other payload type stays instant ──────────────────────────────
{
  const env = makeEnv();
  env.live('R1', row({ payload_type: 'ADVERT', rssi: -80, snr: 5 }));
  assert(env.launched.length === 1, 'an ADVERT row launches at once');
  assert(env.pending().length === 0, 'and never enters pending');
  assert(env.launched[0].map === 'MAIN', 'on the main map');
}

// ── 5. Direct (0-hop) messages wait too, then start at the sender ───────────
{
  const env = makeEnv();
  const r = row({ path: '', path_len: 0, rssi: -60, snr: 11 });
  env.live('R1', r);
  assert(env.launched.length === 0, 'a direct TEXT_MSG/GRP_TXT row also waits');
  env.addEntry(msg({ hopLen: 0, path: '', rx_rssi: -60, rx_snr: 11, rx_copies: [] }));
  assert(env.launched.length === 1, 'its message launches it');
  const { res } = env.launched[0];
  assert(res.sender === 'EDA1', 'the direct line names the sender');
  assert(same(res.points[0], EDA1) && same(res.points[1], RADIO), 'sender → us');
}

// ── 6. Guards re-checked when the wait ends: nothing is launched ────────────
{
  const env = makeEnv();
  env.live('R1', row());
  env.setTraces(false);            // traces switched off during the wait
  env.runTimers();
  assert(env.launched.length === 0, 'traces off during the wait: nothing launched');
  assert(env.pending().length === 0, 'and the row is dropped');
}
{
  const env = makeEnv();
  env.live('R1', row());
  env.setRid('R2');                // another radio selected during the wait
  env.runTimers();
  assert(env.launched.length === 0, 'another radio selected during the wait: nothing launched');
}
{
  const env = makeEnv();
  env.live('R1', row());
  env.setNet('mt');                // the MT side shown during the wait
  env.runTimers();
  assert(env.launched.length === 0, 'MT side shown during the wait: nothing launched');
}

// ── 7. The pending list is bounded per view; the oldest launches as-is ──────
{
  const env = makeEnv();
  env.setPip(false);               // main view only, so the bound is per view
  for (let i = 0; i < 51; i++) env.live('R1', row({ ts: T + i }));
  assert(env.pending().length === 50, 'pending is capped at 50 per view, got ' + env.pending().length);
  assert(env.launched.length === 1, 'the 51st packet launches the oldest as-is');
  assert(env.launched[0].res.row.ts === T, 'the OLDEST row is the one launched');
  env.runTimers();
  assert(env.pending().length === 0, 'the rest still time out normally');
  assert(env.launched.length === 51, 'every packet is drawn exactly once, got ' + env.launched.length);

  // A second view has its own budget: one row there is not affected by 50 here.
  const env2 = makeEnv();
  env2.setPip(false);
  for (let i = 0; i < 50; i++) env2.live('R1', row({ ts: T + i }));
  env2.setPip(true);
  env2.live('R1', row({ ts: T + 100 }));
  assert(env2.pending().length === 51, 'one more row: 50 main + 1 minimap');
  assert(env2.pending().filter(p => p.map === 'MINI').length === 1, 'the minimap keeps its own entry');
}

// ── 8. Clearing a view clears its pending rows and their timers ─────────────
{
  const env = makeEnv();
  env.setPip(false);
  env.live('R1', row());
  const timer = env.timers[0];
  env.clearView('MAIN');
  assert(env.pending().length === 0, 'clearing the main view drops its waiting rows');
  assert(timer.cleared === true, 'and cancels their timers');
  env.runTimers();
  assert(env.launched.length === 0, 'a cleared row launches nothing');

  // A pending row of the OTHER view survives that clear.
  const env2 = makeEnv();
  env2.setTraces(false);           // Sense off, maps closed -> minimap only
  env2.setPip(true);
  env2.live('R1', row());
  env2.clearView('MAIN');
  assert(env2.pending().length === 1 && env2.pending()[0].map === 'MINI',
    'clearing the main map does not touch the minimap pending row');
}

// ── 9. Minimap: its pending row matches the same activity entry ─────────────
// P2 finding: addMcSenseMessageEntry is NOT gated on the Sense panel in this
// tree — the mc_message branch keeps every heard message in the activity log
// even when Sense is closed (comment: "Retain all heard MC activity, even if
// the Sense panel is not currently visible"). The minimap therefore gets its
// sender from the same _mcSenseLogEntries, so no separate wait-skip or chat-store
// matching is needed.
{
  const env = makeEnv();
  env.setTraces(false);            // Sense traces off, Sense panel closed
  env.setPip(true);
  env.live('R1', row());
  assert(env.launched.length === 0, 'the minimap message row waits too');
  assert(env.pending().length === 1 && env.pending()[0].map === 'MINI', 'on the minimap');
  assert(env.pipSeen().has(env.key(row())), 'the minimap seen-set owns it');
  env.pollPip();
  assert(env.launched.length === 0, 'the minimap poll does not launch it');
  env.addEntry(msg());
  assert(env.launched.length === 1 && env.launched[0].map === 'MINI',
    'the message launches it on the minimap');
  assert(same(env.launched[0].res.points[0], EDA1), 'with the sender as its first point');
}

// ── 10. Replayed SSE row: one pending entry, one launch ─────────────────────
{
  const env = makeEnv();
  env.live('R1', row());
  env.live('R1', row());
  assert(env.pending().length === 1, 'the same row pushed twice waits once');
  env.addEntry(msg());
  assert(env.launched.length === 1, 'and launches once');
}

// ── 11. The activity-log hooks really call the flush ────────────────────────
{
  const add = extract('addMcSenseMessageEntry');
  const hooks = (add.match(/_mcRxPendingAfterMessage\(\)/g) || []).length;
  assert(hooks === 2, 'addMcSenseMessageEntry flushes on insert AND on enrichment, got ' + hooks);
  const route = extract('showMcChatMessageRoute');
  assert(/_mcRxPendingAfterMessage\(\)/.test(route),
    'the chat-row insertion of a message entry flushes too');
}

// ── 12. P2: the mc_message branch retains the entry with Sense closed ───────
{
  const bStart = src.indexOf("if (data.type === 'mc_message') {");
  const bEnd = src.indexOf("if (data.type === 'mc_status_response')", bStart);
  assert(bStart > 0 && bEnd > bStart, 'mc_message branch found');
  const branch = src.slice(bStart, bEnd);
  assert(/addMcSenseMessageEntry\(data\)/.test(branch), 'the SSE branch adds the activity entry');
  assert(!/sense-panel|toggleSensePanel/.test(branch),
    'the entry is not gated on the Sense panel being visible');
  assert(/Retain all heard MC activity/.test(branch),
    'the branch says it retains entries regardless of Sense visibility');
}

console.log('ok: message RX rows wait for their decoded message, then start at the sender — '
  + '1500 ms fallback, per view, bounded, poll/clear/guards honoured');
