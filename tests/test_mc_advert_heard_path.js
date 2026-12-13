// An advert's path in the activity log is the path its copies REALLY carried (S541).
//
// Filip, 2026-12-13, on ERA-3: an advert from EDA1 showed "Hop 1 Askerceva, Hop 2 Argus",
// which was EDA1's STORED route (our route TO it, set by hand), while ERA-3's radio had heard
// that advert direct. After he cleared the route, adverts showed no hops at all. "If we can get
// an accurate path for ADVs would be great, if not, keep it true."
//
// The real helpers run here with stub decoders: the entry takes its path from the first heard
// copy, lists the rest as alternates, says "path ?" when no copy was heard, and never reads
// the contact's out_path.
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

const calls = [];
const code = [
  'function mcPathHopLabel(h, compact){ if (h === 0) return compact ? "direct" : "Direct (0 hops)"; if (h > 0) return h + " hop" + (h !== 1 ? "s" : ""); return compact ? "flood" : "Flood"; }',
  'function _mcSenseRadioPos(){ return [46.05, 14.50]; }',
  'function decodeMcEventPath(evt, eLat, eLon, rLat, rLon){ calls.push(["event", evt.path, evt.path_len]); if (eLat == null) return null; if (evt.path_len === 0) return { points: [[rLat, rLon], [eLat, eLon]] }; return { points: [[rLat, rLon], [1, 1], [eLat, eLon]], hops: [{ hash: evt.path.slice(0, 4), pointIndex: 1 }] }; }',
  'function decodeMcRelayPath(evt){ calls.push(["relay", evt.path]); return { points: [[46.05, 14.50], [1, 1]] }; }',
  'function _mcReversePathResult(r){ return { ...r, points: [...r.points].reverse(), reversed: true }; }',
  extract('_mcAdvertPathResult'),
  extract('_mcApplyAdvertRx'),
  extract('_mcAdvertHopLabel'),
  'return { _mcApplyAdvertRx, _mcAdvertHopLabel, _mcAdvertPathResult };',
].join('\n');
const api = new Function('calls', code)(calls);

const base = () => ({ kind: 'advert', radioId: 'r', id: '564f7689abab', lat: 46.05939, lon: 14.49027 });

// 1. No copy heard: unknown, no line, no guess.
let e = api._mcApplyAdvertRx(base(), null);
assert(e.pathKnown === false, 'no copies -> pathKnown false');
assert(e.pathResult === null, 'no copies -> no map line');
assert(api._mcAdvertHopLabel(e, true) === 'path ?', 'no copies -> "path ?", got ' + api._mcAdvertHopLabel(e, true));
assert(/Unknown/.test(api._mcAdvertHopLabel(e, false)), 'no copies -> the popup says unknown');

// 2. Heard direct first, then via Askerceva: the main path is the first copy, direct.
e = api._mcApplyAdvertRx(base(), { adv_ts: 7, copies: [
  { path: '', path_len: 0, path_hash_size: 2, path_hash_mode: 1, rx_rssi: -123, rx_snr: -9 },
  { path: 'ead8', path_len: 1, path_hash_size: 2, path_hash_mode: 1, rx_rssi: -103, rx_snr: 8.75 },
] });
assert(e.pathKnown && e.hopLen === 0 && e.rawPath === '', 'main path = first copy (direct)');
assert(api._mcAdvertHopLabel(e, true) === 'direct', 'direct label, got ' + api._mcAdvertHopLabel(e, true));
assert(e.rx_copies.length === 2 && e.rx_rssi === -123, 'both copies kept, main signal from the first');
assert(e.pathResult && e.pathResult.points.length === 2 && e.pathResult.reversed, 'direct line sender -> us');
assert(e.advTs === 7, 'advert timestamp kept for late copies');

// 3. A relayed first copy: hops from the packet path, in travel order (decoded then reversed).
calls.length = 0;
e = api._mcApplyAdvertRx(base(), { adv_ts: 8, copies: [
  { path: 'ead8c2aa', path_len: 2, path_hash_size: 2, path_hash_mode: 1, rx_rssi: -102, rx_snr: 9.5 },
] });
assert(e.hopLen === 2 && e.rawPath === 'ead8c2aa' && e.pathHashSize === 2, 'relayed copy fields');
assert(calls.some(c => c[0] === 'event' && c[1] === 'ead8c2aa' && c[2] === 2), 'decoded from the heard path');
assert(api._mcAdvertHopLabel(e, false) === '2 hops · 2B/hop', 'popup label, got ' + api._mcAdvertHopLabel(e, false));

// 4. Sender position unknown: the relay chain, still from the heard path.
calls.length = 0;
e = api._mcApplyAdvertRx({ ...base(), lat: null, lon: null }, { adv_ts: 9, copies: [{ path: 'ead8', path_len: 1, path_hash_size: 2 }] });
assert(calls.some(c => c[0] === 'relay' && c[1] === 'ead8') && e.pathResult, 'relay fallback from the heard path');

// 5. An older stored entry that never recorded a path.
assert(api._mcAdvertHopLabel({ kind: 'advert' }, true) === 'path ?', 'older entry -> "path ?"');

// 6. The stored route is never read for an advert's path.
for (const fn of ['_mcAdvertPathResult', '_mcApplyAdvertRx', 'addMcSenseLogEntry', '_mcPathForLogEntry', '_mcRawHopHashesForEntry']) {
  const body = extract(fn);
  assert(!/out_path/.test(body), `${fn} must not read out_path`);
  assert(!/decodeMcPath\(contact/.test(body), `${fn} must not decode the contact route`);
}
// 7. Only real adverts / discover answers log as adverts; late copies update the entry.
assert(src.includes("if (data.via === 'advert' || data.via === 'discover') addMcSenseLogEntry(data);"), 'advert log gate');
assert(src.includes("if (data.type === 'mc_advert_rx') {") && src.includes('_mcAdvertRxUpdate(data);'), 'late copy handler');
assert(src.includes('advert_rx: _ar, via: _via, ...contactFields'), 'event facts are not merged into the contact');
// 8. The popup names the stored route as what it is.
const popup = src.slice(src.indexOf("} else if (entry.kind === 'advert') {\n      title.textContent"));
assert(popup.indexOf('Our route to ') > 0 && popup.indexOf('Our route to ') < 4000, 'stored route row labelled');
assert(popup.indexOf("'Via (as heard)'") > 0 && popup.indexOf("'Via (as heard)'") < 4000, 'heard hops labelled');

console.log('S541 advert heard path: all checks passed');
