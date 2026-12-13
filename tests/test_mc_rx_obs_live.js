// Live MC traces (S541 round O): a heard packet is PUSHED (SSE 'mc_rx_obs') and its
// trace starts at once, instead of waiting for the 5 s passive_obs flush plus the
// 5 s poll — up to ~10 s, which is exactly Filip's "traces take really long time to
// be drawn after the MSG is received".
//
// The real functions from app.js run against fakes (not grepped), pinning:
//  - the SSE row and the polled row of the same packet build the SAME _mcRxKey in
//    every shape the backend can return (int ts, rssi int vs float, null/empty path,
//    null payload type) — so the poll cannot replay what the SSE already drew;
//  - 'mc_rx_obs' launches exactly ONE animation when the row's radio is the active
//    MC radio with Sense Traces on, and none when they are off / another radio /
//    the MT side / a hidden payload type;
//  - a later poll containing that row launches nothing more (backfill only);
//  - the minimap gets its own one, on its own map and seen-set;
//  - the guide lead is 200 ms and the SSE branch really calls _mcRxObsLive.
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

// The real key line from app.js, so a change there breaks this test rather than
// silently drifting from a copy.
const keyLine = src.match(/^  const _mcRxKey = r => .*$/m);
assert(keyLine, '_mcRxKey not found in app.js');

// ── 1. the same key for the SSE row and the polled row ──────────────────────
{
  const env = new Function([keyLine[0], 'return _mcRxKey;'].join('\n'))();
  const sse = { ts: 1797159854, path: 'eada7c3f', payload_type: 'TEXT_MSG', rssi: -97 };
  // What the /passive_obs route returns for the SAME packet: sqlite's REAL affinity
  // turns rssi into a float, ts stays an INTEGER, an absent path comes back null.
  const polled = { ts: 1797159854, path: 'eada7c3f', payload_type: 'TEXT_MSG', rssi: -97.0 };
  assert(env(sse) === env(polled), `SSE and polled keys differ: ${env(sse)} vs ${env(polled)}`);
  assert(env({ ...sse, rssi: -97.5 }) === env({ ...sse, rssi: -97.5 }),
    'a fractional rssi keys the same on both sides');
  assert(env({ ...sse, path: null }) === env({ ...sse, path: null }),
    'a NULL path keys the same on both sides');
  assert(env({ ...sse, payload_type: null }) === env({ ...sse, payload_type: null }),
    'a NULL payload type keys the same on both sides');
  assert(env(sse) === '1797159854|eada7c3f|TEXT_MSG|-97', 'key format: ' + env(sse));
  assert(env({ ...sse, rssi: -97.0 }) === '1797159854|eada7c3f|TEXT_MSG|-97',
    'an int-valued float rssi prints without the .0, exactly like the int');
}

// ── 2. _mcRxObsLive: one launch, right view, right radio, no replay ─────────
{
  const env = new Function([
    'const MC_RX_FETCH_LIMIT = 200;',
    'const MC_RX_SEED_COUNT = 12; const MC_RX_SEED_STAGGER_MS = 10;',
    'let MC_RX_MAX_ANIM = 40;',
    'let leafletMap = "MAIN", pipMap = "MINI";',
    'let _mcRxTracesOn = true, _senseNet = "mc", activeMcRadioId = "r1";',
    'let _mcRxRows = [], _mcRxSeen = new Set(), _pipRxRows = [], _pipRxSeen = new Set();',
    'let _mcRxHidden = new Set();',
    'let _mcRxPending = [];',
    'function _mcRxWaitsForMessage(r) { return r.payload_type === "TEXT_MSG" || r.payload_type === "GRP_TXT"; }',
    'function _mcRxPendingAdd() { _mcRxPending.push(1); }',
    'function _mcRxPendingAfterMessage() {}',
    'let pipActive = false;',
    'function _pipRxActive() { return pipActive; }',
    'const launched = [];',
    'function _mcRxPathResult(row) { return row.unresolvable ? null : { row }; }',
    'function _mcRxLaunch(res, map) { launched.push([res.row.ts, map]); }',
    'function _renderMcTraceLegend() {}',
    'function _mcRxUpdateCount() {}',
    'function setTimeout(fn) { fn(); }',
    keyLine[0],
    extract('_mcRxPlay'),
    extract('_mcRxObsLive'),
    // what the 5 s poll does (mirrors _mcRxAnimateNew / _pipRxRefresh)
    'function pollMain() { _mcRxSeen = _mcRxPlay(_mcRxRows, _mcRxSeen, false, leafletMap, () => _mcRxTracesOn); }',
    'function pollPip() { _pipRxSeen = _mcRxPlay(_pipRxRows, _pipRxSeen, false, pipMap, () => pipActive); }',
    'return {',
    '  live: _mcRxObsLive, pollMain, pollPip, launched,',
    '  set: (k, v) => ({ traces: () => _mcRxTracesOn = v, net: () => _senseNet = v,',
    '                    rid: () => activeMcRadioId = v, pip: () => pipActive = v }[k])(),',
    '  hide: t => _mcRxHidden.add(t),',
    '  rows: () => _mcRxRows, pipRows: () => _pipRxRows, gone: _mcRxKey,',
    '};',
  ].join('\n'))();

  const row = { ts: 100, path: 'eada', payload_type: 'ADVERT', rssi: -97 };

  // Traces on, MC side, this radio: exactly one launch, on the main map.
  env.live('r1', row);
  assert(env.launched.length === 1 && env.launched[0][1] === 'MAIN',
    'one launch on the main map: ' + JSON.stringify(env.launched));
  assert(env.rows().length === 1 && env.rows()[0] === row, 'the live row is kept in _mcRxRows');

  // ...and the later poll of the same row is backfill: it launches nothing.
  env.pollMain();
  assert(env.launched.length === 1, 'a later poll with the same row launches nothing more');
  // A second live copy of the same packet (a reconnect replay) does not double it.
  env.live('r1', row);
  assert(env.launched.length === 1, 'the same row pushed twice animates once');

  // Newest first, and the same cap the poll keeps.
  const many = [];
  for (let i = 0; i < 260; i++) {
    const r = { ts: 1000 + i, path: 'aa', payload_type: 'ADVERT', rssi: -80 };
    many.push(r);
    env.live('r1', r);
  }
  assert(env.rows().length === 200, 'the live list keeps the poll cap (200), got ' + env.rows().length);
  assert(env.rows()[0] === many[259], 'newest first');

  // Hidden payload type: nothing launched (and the poll would not either).
  env.launched.length = 0;
  env.hide('GRP_TXT');
  env.live('r1', { ts: 2000, path: 'bb', payload_type: 'GRP_TXT', rssi: -70 });
  assert(env.launched.length === 0, 'a hidden payload type is not animated');
  env.pollMain();
  assert(env.launched.length === 0, 'the poll does not animate the hidden type either');

  // Traces off / another radio / the MT side: nothing.
  env.launched.length = 0;
  env.set('traces', false);
  env.live('r1', { ts: 2001, path: 'cc', payload_type: 'ADVERT', rssi: -70 });
  assert(env.launched.length === 0, 'Sense Traces off: nothing');
  env.set('traces', true); env.set('rid', 'r2');
  env.live('r1', { ts: 2002, path: 'cc', payload_type: 'ADVERT', rssi: -70 });
  assert(env.launched.length === 0, 'another radio: nothing');
  env.set('rid', 'r1'); env.set('net', 'mt');
  env.live('r1', { ts: 2003, path: 'cc', payload_type: 'ADVERT', rssi: -70 });
  assert(env.launched.length === 0, 'the MT side shown: nothing');
  env.set('net', 'mc');

  // The minimap gets its OWN one, on its own map and seen-set, while Sense is off.
  env.launched.length = 0;
  const pipRow = { ts: 3000, path: 'dd', payload_type: 'ADVERT', rssi: -75 };
  env.set('traces', false); env.set('pip', true);
  env.live('r1', pipRow);
  assert(env.launched.length === 1 && env.launched[0][1] === 'MINI',
    'the minimap animates its own copy: ' + JSON.stringify(env.launched));
  assert(env.pipRows().length === 1 && env.pipRows()[0] === pipRow, 'the minimap keeps the row');
  env.pollPip();
  assert(env.launched.length === 1, 'a later minimap poll with the same row launches nothing more');

  // Both on at once: one animation per view, never two on one map.
  env.launched.length = 0;
  env.set('traces', true);
  const both = { ts: 4000, path: 'ee', payload_type: 'ACK', rssi: -60 };
  env.live('r1', both);
  const maps = env.launched.map(l => l[1]).sort().join(',');
  assert(maps === 'MAIN,MINI', 'one launch per view when both are on: ' + maps);
  env.pollMain(); env.pollPip();
  assert(env.launched.length === 2, 'both polls backfill without replaying');

  // A row of a radio that is not the active one never reaches either view.
  env.launched.length = 0;
  env.live('r9', { ts: 5000, path: 'ff', payload_type: 'ACK', rssi: -60 });
  assert(env.launched.length === 0, 'a non-active radio reaches no view');
}

// ── 3. wiring + the shortened lead ───────────────────────────────────────────
assert(/if \(data\.type === 'mc_rx_obs'\) \{[\s\S]{0,400}?_mcRxObsLive\(data\.radio_id, data\.row\);/
  .test(src), "the SSE handler handles 'mc_rx_obs' and calls _mcRxObsLive(radio_id, row)");
assert(/const MC_RX_GUIDE_LEAD_MS = 200;/.test(src), 'MC_RX_GUIDE_LEAD_MS is 200 (packet -> motion faster)');
assert(/setInterval\(_mcRxTracesRefresh, MC_RX_REFRESH_MS\)/.test(src),
  'the 5 s poll stays as the backfill');
assert(/setInterval\(_pipRxRefresh, MC_RX_REFRESH_MS\)/.test(src),
  'the minimap poll stays as the backfill');
assert(!/data\.type === 'mc_rx_obs'[\s\S]{0,200}?_mcRxLaunch\(/.test(src),
  'the SSE path goes through _mcRxPlay (seen-set), never straight to _mcRxLaunch');

console.log('ok: live MC traces — SSE row keys like the polled row, one launch per view, '
  + 'poll is backfill only, 200 ms lead');
