// MC Traces: a RELAYED packet starts its line at the sender when it is one of a
// received message's copies (S541, Filip testing from EDA1: the line began at
// the first repeater, the sender → first hop leg was missing). The real
// functions are extracted from app.js and run against fakes, not grepped.
//
// The rows below are gandalf's real values for EDA1's channel message of
// 2026-12-12 21:11:11 (ERA-3): the message's stored copies and the RX log rows
// of those seconds. Positions are made up; paths, RSSI, SNR and times are real.
//
// What must hold:
//  - an RX row whose path, RSSI and SNR equal the message's primary copy or any
//    of its rx_copies draws sender → hops → us, and the tooltip names the sender;
//  - the same path with a different signal (another packet) gets no sender;
//  - out of the time window, wrong radio, DM vs channel, no sender position,
//    two senders at different positions = no sender;
//  - every hop unresolved = no sender line (it would hide the relays);
//  - a 0-hop packet is still the direct matcher's case, unchanged.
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

const RADIO = [45.60, 13.80];   // ERA-3
const EDA1 = [45.70, 13.70];
const HOPS = {
  ead8: [45.65, 13.75],
  c1e9: [45.62, 13.90],
  c2aa: [45.61, 13.85],
  '9f84': [45.59, 13.82],
};
const T = 1797106271;           // 2026-12-12 21:11:11 CET, the message's server ts

function build(entries, resolvable = HOPS) {
  return new Function('entries', 'resolvable', [
    'let _mcSenseLogEntries = entries;',
    'const activeMcRadioId = "R1";',
    'const MC_RX_DIRECT_MATCH_S = 20;',
    `function _mcSenseRadioPos() { return [${RADIO[0]}, ${RADIO[1]}]; }`,
    'function _mcPickPathHopResolution(hash) {',
    '  const p = resolvable[hash];',
    '  return p ? { contact: { latitude: p[0], longitude: p[1], adv_name: "R-" + hash } } : null;',
    '}',
    extract('_mcRxHops'),
    extract('_mcRxDirectSender'),
    extract('_mcRxHexPath'),
    extract('_mcRxRelayedSender'),
    extract('_mcRxPathResult'),
    'return _mcRxPathResult;',
  ].join('\n'))(entries, resolvable);
}

function msg(over = {}) {
  return {
    kind: 'message', name: 'EDA1', radioId: 'R1', fromId: '?', hopLen: 1,
    lat: EDA1[0], lon: EDA1[1], msgTs: T, ts_epoch: T + 1,
    path: 'ead8', rx_rssi: -101, rx_snr: 9.25, snr: 9.25,
    rx_copies: [
      { path: 'ead8', rx_rssi: -101, rx_snr: 9.25 },
      { path: 'ead8c1e9', rx_rssi: -119, rx_snr: -6.5 },
      { path: 'ead8c2aa', rx_rssi: -104, rx_snr: 6.25 },
      { path: 'ead8c2aa9f84', rx_rssi: -109, rx_snr: -3.0 },
    ],
    ...over,
  };
}
function row(over = {}) {
  return { ts: T, path: 'ead8', path_len: 1, path_hash_size: 2, payload_type: 'GRP_TXT',
           route_type: 'TC_FLOOD', rssi: -101.0, snr: 9.25, radio_id: 'R1', ...over };
}
const same = (a, b) => a[0] === b[0] && a[1] === b[1];

// 1. The primary copy: EDA1 → ead8 → us.
{
  const res = build([msg()])(row());
  assert(res && !res.direct, 'a resolved relayed packet draws a line');
  assert(res.points.length === 3, 'three points: sender, ead8, us, got ' + (res && res.points.length));
  assert(same(res.points[0], EDA1), 'the line starts at the sender');
  assert(same(res.points[1], HOPS.ead8), 'then the first repeater');
  assert(same(res.points[2], RADIO), 'and ends at our radio');
  assert(res.relayedSender === 'EDA1', 'the result names the sender for the tooltip');
}

// 2. A later copy with three hops, matched through rx_copies (real 21:11:13 row).
{
  const res = build([msg()])(row({ ts: T + 2, path: 'ead8c2aa9f84', path_len: 3, rssi: -109.0, snr: -3.0 }));
  assert(res.points.length === 5, 'sender + 3 hops + us');
  assert(same(res.points[0], EDA1) && same(res.points[1], HOPS.ead8), 'copy line starts at the sender');
  assert(res.relayedSender === 'EDA1', 'copy names the sender');
}

// 3. Same path, other signal: the real 21:11:15 row (ead8, -103 / 7.5) is NOT a
//    stored copy of this message. No sender.
{
  const res = build([msg()])(row({ ts: T + 4, rssi: -103.0, snr: 7.5 }));
  assert(res.points.length === 2, 'a non-copy keeps hops → us only');
  assert(!res.relayedSender, 'a non-copy names no sender');
}

// 3b. Each signal value on its own: RSSI differs only, then SNR differs only.
{
  assert(!build([msg()])(row({ rssi: -102.0 })).relayedSender, 'RSSI must match, not just SNR');
  assert(!build([msg()])(row({ snr: 9.0 })).relayedSender, 'SNR must match, not just RSSI');
}

// 4. Signal equal but path different: no sender.
{
  const res = build([msg()])(row({ path: 'c2aa', rssi: -101.0, snr: 9.25 }));
  assert(!res.relayedSender, 'path must match too');
}

// 5. Outside the time window.
{
  const res = build([msg()])(row({ ts: T + 21 }));
  assert(!res.relayedSender, 'more than 20 s apart is not the same message');
}

// 6. Wrong radio, DM vs channel, sender without position.
{
  assert(!build([msg({ radioId: 'R2' })])(row()).relayedSender, 'another radio\'s message does not match');
  assert(!build([msg({ fromId: 'abcdef123456' })])(row()).relayedSender, 'a DM does not match a GRP_TXT');
  assert(!build([msg({ lat: null, lon: null })])(row()).relayedSender, 'no sender position, no sender point');
  assert(!build([msg({ kind: 'trace' })])(row()).relayedSender, 'only message entries match');
}

// 7. Two senders at different positions both matching: no guess.
{
  const other = msg({ name: 'OTHER', lat: 45.0, lon: 14.0 });
  const res = build([msg(), other])(row());
  assert(!res.relayedSender && res.points.length === 2, 'ambiguous sender = no sender line');
}

// 8. Every hop unresolved: no sender line, the ring stays.
{
  const res = build([msg()], {})(row());
  assert(res.direct === true, 'unresolved hops keep the ring at our radio');
  assert(!res.relayedSender, 'and no sender');
}

// 9. Sender at the first hop's spot: nothing to add.
{
  const res = build([msg({ lat: HOPS.ead8[0], lon: HOPS.ead8[1] })])(row());
  assert(res.points.length === 2 && !res.relayedSender, 'a zero-length leg is not added');
}

// 10. An old entry without msgTs falls back to the browser time it was logged.
{
  const res = build([msg({ msgTs: undefined, ts_epoch: T + 3 })])(row());
  assert(res.relayedSender === 'EDA1', 'ts_epoch is the fallback clock');
}

// 11. A 0-hop packet is untouched by this: still the direct matcher's case.
{
  const direct = msg({ hopLen: 0, path: '', rx_rssi: -60, rx_snr: 11, rx_copies: [] });
  const res = build([direct])(row({ path: '', path_len: 0, rssi: -60, snr: 11 }));
  assert(res && res.sender === 'EDA1' && res.points.length === 2, 'direct packet: sender → us as before');
  assert(!res.relayedSender, 'the relayed field stays empty for a direct packet');
}

// 12. The tooltip names the sender at the start of the hop chain.
{
  const launch = extract('_mcRxLaunch');
  assert(/res\.relayedSender \? `from <b>\$\{escHtml\(res\.relayedSender\)\}<\/b><br>`/.test(launch),
         'the tooltip shows "from <sender>"');
}

console.log('ok: MC traces start at the sender for relayed message copies');
