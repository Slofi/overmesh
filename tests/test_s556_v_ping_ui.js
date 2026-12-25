// S556-V: Ping UI helper checks for the 2026-12-25.1 bug sweep (V3, V7, V10).
//
//  - V3: _mcPingStoredRelays uses _mcPathHashSize with out_path_hash_mode and
//    prefers the bucket's precomputed relays/names, so 2-byte hops stay intact;
//  - V7: _mcPingRouteBackInfo wording comes from facts (no stored route is not
//    called a stored route; known zero-hop says 0 hops in both rows);
//  - V10 (nit 2): _mcPingFmtSnrSigned matches the backend rule: -0.04 is
//    "-0.0", not "+0.0".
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

function extractFunction(text, name) {
  const re = new RegExp(String.raw`(?:async\s+)?function\s+${name}\s*\(`);
  const m = re.exec(text);
  assert(m, `${name}() not found in app.js`);
  let paren = text.indexOf('(', m.index + m[0].length - 1);
  let pd = 0, pq = null, pesc = false, closeParen = -1;
  for (let i = paren; i < text.length; i++) {
    const c = text[i];
    if (pq) {
      if (pesc) pesc = false;
      else if (c === '\\') pesc = true;
      else if (c === pq) pq = null;
      continue;
    }
    if (c === "'" || c === '"' || c === '`') { pq = c; continue; }
    if (c === '(') pd++;
    else if (c === ')') { pd--; if (pd === 0) { closeParen = i; break; } }
  }
  assert(closeParen > paren, `${name}() has no parameter list end`);
  let brace = text.indexOf('{', closeParen + 1);
  assert(brace >= 0, `${name}() has no body`);
  let d = 0, q = null, esc = false, line = false, block = false;
  for (let j = brace; j < text.length; j++) {
    const c = text[j], n = text[j + 1];
    if (line) { if (c === '\n') line = false; continue; }
    if (block) { if (c === '*' && n === '/') { block = false; j++; } continue; }
    if (q) {
      if (esc) esc = false;
      else if (c === '\\') esc = true;
      else if (c === q) q = null;
      continue;
    }
    if (c === '/' && n === '/') { line = true; j++; continue; }
    if (c === '/' && n === '*') { block = true; j++; continue; }
    if (c === "'" || c === '"' || c === '`') { q = c; continue; }
    if (c === '{') d++;
    else if (c === '}') { d--; if (d === 0) return text.slice(m.index, j + 1); }
  }
  assert(false, `${name}() has no closing brace`);
}

const fnNames = [
  '_mcPathHashSize', '_mcPingFmtSnrSigned', '_mcPingStoredRelays',
  '_mcPingRouteBackInfo',
];
const fnSource = fnNames.map(n => extractFunction(src, n)).join('\n\n');
const api = new Function(
  'findMcContactByKeyPrefix',
  fnSource + '\nreturn { hashSize: _mcPathHashSize, snr: _mcPingFmtSnrSigned, storedRelays: _mcPingStoredRelays, routeBack: _mcPingRouteBackInfo };'
)(() => null);

// V10: signed SNR formatting matches backend _mc_ping_fmt_snr_signed.
{
  assert(api.snr(-0.04) === '-0.0', `-0.04 must be "-0.0", got "${api.snr(-0.04)}"`);
  assert(api.snr(-0.05) === '-0.1', `-0.05 must be "-0.1", got "${api.snr(-0.05)}"`);
  assert(api.snr(0) === '+0.0', `0 must be "+0.0", got "${api.snr(0)}"`);
  assert(api.snr(8.25) === '+8.3', `8.25 must be "+8.3", got "${api.snr(8.25)}"`);
  assert(api.snr(-10.25) === '-10.3', `-10.25 must be "-10.3", got "${api.snr(-10.25)}"`);
  assert(api.snr(-0) === '-0.0', `-0 must be "-0.0", got "${api.snr(-0)}"`);
}

// V3: mode 1 means 2-byte hops; precomputed relays win.
{
  const d = {
    radio_id: 'r1',
    route_after_login: {
      out_path_len: 2, out_path: 'aabbccdd',
      out_path_hash_size: null, out_path_hash_mode: 1, relays: [],
    },
  };
  const relays = api.storedRelays(d);
  assert(relays.length === 2, `expected 2 relays, got ${relays.length}`);
  assert(relays[0].hash === 'aabb' && relays[1].hash === 'ccdd',
    `mode 1 must keep aabb and ccdd intact, got ${relays.map(r => r.hash).join(',')}`);

  const pre = {
    radio_id: 'r1',
    route_after_login: {
      out_path_len: 2, out_path: 'aabbccdd', out_path_hash_mode: 1,
      relays: [{ hash: 'aabb', name: 'Relay One' }, { hash: 'ccdd', name: 'Relay Two' }],
      relay_names: ['Relay One', 'Relay Two'], via_text: 'Relay One → Relay Two',
    },
  };
  const preRelays = api.storedRelays(pre);
  assert(preRelays[0].name === 'Relay One' && preRelays[1].name === 'Relay Two',
    'precomputed bucket relays must be preferred');
}

// V7: wording from facts, never contradicting the Hops row.
{
  const directReply = { reply_route_type: 'DIRECT', reply_path_len: 0 };
  const known = api.routeBack({
    route_after_login: {
      out_path_len: 1, out_path: 'bb', out_path_hash_mode: 0,
      relay_names: ['Relay One'], via_text: 'Relay One',
    },
    reply: directReply, trace: null,
  }, directReply, null);
  assert(known.routeBackText === 'stored route (hops not visible in a direct reply) via Relay One',
    `stored route wording got "${known.routeBackText}"`);
  assert(known.hopsText === '1 hop via Relay One', `hops row got "${known.hopsText}"`);

  const zero = api.routeBack({
    route_after_login: {
      out_path_len: 0, out_path: '', out_path_hash_mode: 0, relays: [],
    },
    reply: directReply, trace: null,
  }, directReply, null);
  assert(zero.routeBackText === '0 hops (direct reply)',
    `zero-hop Route back must say 0 hops, got "${zero.routeBackText}"`);
  assert(zero.hopsText === '0 hops', `zero-hop Hops row got "${zero.hopsText}"`);
  assert(zero.routeTypeText === 'direct route (0 hops)',
    `zero-hop route type got "${zero.routeTypeText}"`);

  const none = api.routeBack({
    route_after_login: {
      out_path_len: -1, out_path: '', out_path_hash_mode: -1, relays: [],
    },
    reply: directReply, trace: null,
  }, directReply, null);
  assert(none.routeBackText === 'direct reply (hops not visible; no stored route)',
    `no-stored-route wording got "${none.routeBackText}"`);
  assert(none.hopsText === 'unknown', `unknown Hops row got "${none.hopsText}"`);
  assert(none.hops === null, 'no stored route means unknown hops');
}

console.log('ok: S556-V Ping UI (mode-aware stored relays, fact-based route back, signed SNR)');
