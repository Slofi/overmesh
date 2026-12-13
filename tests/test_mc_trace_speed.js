// MC traces: one speed for every packet, and the whole path shown first as a dotted guide (S541).
//
// Filip, 2026-12-13: "some traces seem to go faster than others, too fast! I suspect it has to do
// with the length of a path". The cause: each trace took 420 ms PER HOP over its whole length, so
// its speed was distance / (hops x 420 ms): a path with long hops raced, one with short hops
// crawled. And: "first there should be a dotted, greyed out line, spanning the full path, and then
// a trace over it".
//
// The real launch + step code runs here on a fake map (1 degree of longitude = 1000 px on the
// equator), and the dot's on-screen speed is measured for paths of different lengths and hops.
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

const consts = src.split('\n').filter(l => /^  const MC_RX_[A-Z_]+ = [0-9.]+;/.test(l)).join('\n');
assert(/MC_RX_SPEED_PX_S/.test(consts), 'speed constant present');

const layers = [];
const code = [
  consts,
  'let _mcRxAnims = [];',
  'const map = { latLngToContainerPoint: ([lat, lon]) => ({ x: lon * 1000, y: -lat * 1000 }), removeLayer: l => { l.removed = true; } };',
  'const leafletMap = map;',
  'function mk(kind, latlngs, opts) { const l = { kind, latlngs, opts: Object.assign({}, opts), removed: false,',
  '  addTo() { layers.push(this); return this; }, setLatLngs(v) { this.latlngs = v; }, setLatLng(v) { this.latlng = v; },',
  '  setStyle(o) { Object.assign(this.opts, o); }, bindTooltip() { return this; } }; return l; }',
  'const L = { polyline: (ll, o) => mk("line", ll, o), circleMarker: (ll, o) => Object.assign(mk("dot", ll, o), { latlng: ll }) };',
  'const _mcRxColor = () => "#a855f7"; const escHtml = s => String(s);',
  'function _mcRxUpdateCount() {} function _mcRxStartLoop() {} function _mcRxLaunchDirect() {}',
  extract('_mcRxGeometry'), extract('_mcRxPointAt'), extract('_mcRxSlice'),
  extract('_mcRxPixelLength'), extract('_mcRxTiming'), extract('_mcRxLaunch'),
  extract('_mcRxRemoveAnim'),
  extract('_mcRxStep').replace('_mcRxRaf = null;', ''),
  'return { launch: r => _mcRxLaunch(r, map), step: _mcRxStep, anims: () => _mcRxAnims, C: { MC_RX_SPEED_PX_S, MC_RX_GUIDE_LEAD_MS, MC_RX_MIN_MS, MC_RX_MAX_MS, MC_RX_TAIL_PX } };',
].join('\n');
const api = new Function('layers', code)(layers);
const C = api.C;
assert(C.MC_RX_SPEED_PX_S > 0 && C.MC_RX_SPEED_PX_S <= 200, 'not too fast: <= 200 px/s, got ' + C.MC_RX_SPEED_PX_S);

// Straight paths along the equator: pixel length = degrees x 1000.
const res = pts => ({ points: pts, hopMeta: [], totalHops: pts.length - 2, resolvedHops: pts.length - 2,
  row: { payload_type: 'GRP_TXT', route_type: 'FLOOD', ts: 1 } });
const longFew = res([[0, 0], [0, 0.6], [0, 1.2]]);                                   // 2 hops, 1200 px
const shortMany = res([[0, 0], [0, 0.08], [0, 0.16], [0, 0.24], [0, 0.32], [0, 0.4]]); // 5 hops, 400 px

function speedOf(r) {
  layers.length = 0;
  api.anims().length = 0;
  api.launch(r);
  const a = api.anims()[0];
  const guide = layers.find(l => l.kind === 'line' && l.opts.dashArray);
  const tail = layers.find(l => l.kind === 'line' && !l.opts.dashArray);
  const dot = layers.find(l => l.kind === 'dot');
  assert(guide && tail && dot, 'guide, tail and dot drawn');
  assert(layers.indexOf(guide) < layers.indexOf(tail), 'the guide is added first, under the trace');
  assert(guide.latlngs.length === r.points.length, 'the guide spans the whole path from the start');
  assert(/#9|grey|gray/i.test(guide.opts.color), 'the guide is grey');
  api.step(1000);                                    // starts the clock
  api.step(1000 + C.MC_RX_GUIDE_LEAD_MS - 50);       // still inside the lead: the trace has not moved
  assert(tail.latlngs.length === 0, 'during the lead only the guide shows');
  const t1 = 1000 + C.MC_RX_GUIDE_LEAD_MS + 500;
  api.step(t1);
  const x1 = map0(dot.latlng);
  const t2 = t1 + 1000;
  api.step(t2);
  const x2 = map0(dot.latlng);
  const pxPerS = (x2 - x1) / ((t2 - t1) / 1000);
  // to the end: the guide fades with the trace and is removed with it
  api.step(t2 + a.duration + 2000);
  return { pxPerS, a, guide, tail };
}
function map0(ll) { return ll[1] * 1000; }

const s1 = speedOf(longFew);
const s2 = speedOf(shortMany);
assert(Math.abs(s1.pxPerS - C.MC_RX_SPEED_PX_S) < 2, `long, few hops: ${s1.pxPerS.toFixed(1)} px/s`);
assert(Math.abs(s2.pxPerS - C.MC_RX_SPEED_PX_S) < 2, `short, many hops: ${s2.pxPerS.toFixed(1)} px/s`);
assert(Math.abs(s1.a.duration - 1200 / C.MC_RX_SPEED_PX_S * 1000) < 1, 'duration from pixel length');
assert(Math.abs(s1.a.tailFrac * 1200 - C.MC_RX_TAIL_PX) < 1 && Math.abs(s2.a.tailFrac * 400 - C.MC_RX_TAIL_PX) < 1,
       'the tail is the same number of pixels on both paths');
assert(s1.a.done && s2.a.done, 'both finish');

// Clamps: a tiny path still moves visibly, a huge one does not crawl for ever.
const tiny = speedOf(res([[0, 0], [0, 0.01]]));
assert(tiny.a.duration === C.MC_RX_MIN_MS, 'tiny path: minimum duration');
const huge = speedOf(res([[0, 0], [0, 10]]));
assert(huge.a.duration === C.MC_RX_MAX_MS, 'huge path: maximum duration');

// The old per-hop formula is gone from the launch.
assert(!/geom\.segs\.length \* MC_RX_HOP_MS/.test(extract('_mcRxLaunch')), 'no per-hop duration in the launch');
// The guide is removed with the rest.
assert(/a\.guide/.test(extract('_mcRxRemoveAnim')), 'the guide line is removed with the trace');

console.log(`ok: MC traces move at one speed (${s1.pxPerS.toFixed(0)} px/s on both paths) and show a dotted guide first`);
