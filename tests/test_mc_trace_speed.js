// MC traces: one speed for every packet, and a FALLING STAR, not a snail on a rail (S541 round M).
//
// Filip, 2026-12-13: "speed is on, dotted lines are so-so, and the traces are horrible.. Now they
// do look like 'snails on rails'.. Make them look more like falling stars, a dot with a trail,
// that extends from the sender to the 'target', with slowly fading tail, but a long tail".
//
// So the real launch + step code runs here on a fake map (1 degree of longitude = 1000 px on the
// equator) and checks:
//  - the head still moves at ONE on-screen speed, measured on two very different paths;
//  - during the 350 ms lead ONLY the faint guide shows, nothing else;
//  - the trail is MC_RX_TRAIL_PIECES pieces whose opacity and weight strictly increase toward
//    the head, it reaches back to the sender on a short path, and is capped at MC_RX_TRAIL_PX
//    on a long one;
//  - on arrival the trail's back end slides INTO the target while every piece fades, and the
//    head/glow/guide fade with it;
//  - at the end every layer the packet owned (pieces, glow, core, guide) is removed.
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
assert(/MC_RX_TRAIL_PX/.test(consts), 'trail cap constant present');
assert(/MC_RX_TRAIL_PIECES/.test(consts), 'trail piece count present');

const layers = [];
const code = [
  consts,
  'let _mcRxAnims = [];',
  'const map = { latLngToContainerPoint: ([lat, lon]) => ({ x: lon * 1000, y: -lat * 1000 }), removeLayer: l => { l.removed = true; } };',
  'const mapMini = { latLngToContainerPoint: ([lat, lon]) => ({ x: lon * 1000, y: -lat * 1000 }), removeLayer: l => { l.removed = true; } };',
  'const leafletMap = map;',
  'function mk(kind, latlngs, opts) { const l = { kind, latlngs, opts: Object.assign({}, opts), removed: false,',
  '  addTo() { layers.push(this); return this; }, setLatLngs(v) { this.latlngs = v; }, setLatLng(v) { this.latlng = v; },',
  '  setStyle(o) { Object.assign(this.opts, o); }, bindTooltip() { this.tooltip = true; return this; } }; return l; }',
  'const L = { polyline: (ll, o) => mk("line", ll, o), circleMarker: (ll, o) => Object.assign(mk("dot", ll, o), { latlng: ll }) };',
  'const _mcRxColor = () => "#a855f7"; const escHtml = s => String(s);',
  'function _mcRxUpdateCount() {} function _mcRxStartLoop() {} function _mcRxLaunchDirect() {}',
  extract('_mcRxGeometry'), extract('_mcRxPointAt'), extract('_mcRxSlice'),
  extract('_mcRxPixelLength'), extract('_mcRxTiming'), extract('_mcRxLaunch'),
  extract('_mcRxRemoveAnim'),
  extract('_mcRxStep').replace('_mcRxRaf = null;', ''),
  'return { launch: r => _mcRxLaunch(r, map), launchOn: (r, m) => _mcRxLaunch(r, m), step: _mcRxStep,',
  '  anims: () => _mcRxAnims, mapMini,',
  '  C: { MC_RX_SPEED_PX_S, MC_RX_GUIDE_LEAD_MS, MC_RX_MIN_MS, MC_RX_MAX_MS,',
  '       MC_RX_TRAIL_PX, MC_RX_TRAIL_PIECES, MC_RX_FADE_MS } };',
].join('\n');
const api = new Function('layers', code)(layers);
const C = api.C;
assert(C.MC_RX_SPEED_PX_S > 0 && C.MC_RX_SPEED_PX_S <= 200, 'not too fast: <= 200 px/s, got ' + C.MC_RX_SPEED_PX_S);
assert(C.MC_RX_TRAIL_PIECES >= 2, 'a fading trail needs several pieces, got ' + C.MC_RX_TRAIL_PIECES);
assert(C.MC_RX_TRAIL_PX === 320, 'the trail cap is the spec 320 px, got ' + C.MC_RX_TRAIL_PX);
assert(C.MC_RX_TRAIL_PIECES === 10, 'the trail is the spec 10 pieces, got ' + C.MC_RX_TRAIL_PIECES);

// Straight paths along the equator: pixel length = degrees x 1000.
const res = pts => ({ points: pts, hopMeta: [], totalHops: pts.length - 2, resolvedHops: pts.length - 2,
  row: { payload_type: 'GRP_TXT', route_type: 'FLOOD', ts: 1 } });
const longFew = res([[0, 0], [0, 0.6], [0, 1.2]]);                                   // 2 hops, 1200 px
const shortMany = res([[0, 0], [0, 0.08], [0, 0.16], [0, 0.24], [0, 0.32], [0, 0.4]]); // 5 hops, 400 px

const pxOf = ll => ll[1] * 1000;
const trailPx = pieces => {
  let total = 0;
  for (const p of pieces) {
    const ll = p.latlngs || [];
    for (let i = 1; i < ll.length; i++) total += Math.abs(pxOf(ll[i]) - pxOf(ll[i - 1]));
  }
  return total;
};
// The trailing end of the visible trail (where the faintest piece starts).
const backOf = pieces => {
  for (const p of pieces) if (p.latlngs && p.latlngs.length) return pxOf(p.latlngs[0]);
  return NaN;
};

// Launch one packet and hand back its layer groups (add order = tail pieces first, head last).
function launch(r, map) {
  layers.length = 0;
  api.anims().length = 0;
  if (map) api.launchOn(r, map); else api.launch(r);
  const a = api.anims()[0];
  assert(a, 'the packet launched');
  const guide = layers.find(l => l.kind === 'line' && l.opts.dashArray);
  const pieces = layers.filter(l => l.kind === 'line' && !l.opts.dashArray);
  const glow = layers.find(l => l.kind === 'dot' && l.opts.fillColor !== '#fff');
  const core = layers.find(l => l.kind === 'dot' && l.opts.fillColor === '#fff');
  assert(guide && glow && core, 'guide, glow and white core drawn');
  assert(layers.length === C.MC_RX_TRAIL_PIECES + 3,
         `every packet owns ${C.MC_RX_TRAIL_PIECES} trail pieces + guide + glow + core, got ${layers.length}`);
  return { a, guide, pieces, glow, core };
}

// ── 1. the launch: faint guide first, trail gradient, head dark during the lead ──
{
  const { a, guide, pieces, glow, core } = launch(longFew);
  assert(layers.indexOf(guide) < layers.indexOf(pieces[0]), 'the guide is added first, under the trace');
  assert(guide.latlngs.length === longFew.points.length, 'the guide spans the whole path from the start');
  assert(guide.opts.color === pieces[0].opts.color, 'the guide is in the packet colour, like its star');
  // Filip (S541): the 1.5 px / .35 hint was "lost a bit": 2 px / .6, still dotted under the star.
  // Then still "not visible enough": the packet's colour, 2.5 px, .85, 3/6 dashes.
  assert(guide.opts.dashArray === '3 6' && Math.abs(guide.opts.weight - 2.5) < 1e-9
         && Math.abs(guide.opts.opacity - 0.7) < 1e-9, 'the guide is a clearly visible dotted line (.85 was too harsh)');
  assert(core.opts.radius === 3.5 && glow.opts.radius === 9, 'bright small core over a soft big glow');
  assert(glow.opts.fillColor === '#a855f7', 'the glow is in the packet colour');
  assert(core.opts.stroke === false && glow.opts.stroke === false, 'head and glow have no border');
  assert(core.tooltip === true && glow.tooltip !== true, 'the tooltip stays on the core');
  assert(pieces.length === C.MC_RX_TRAIL_PIECES, 'the trail has ' + C.MC_RX_TRAIL_PIECES + ' pieces');
  for (let i = 1; i < pieces.length; i++) {
    assert(pieces[i].opts.opacity > pieces[i - 1].opts.opacity,
           `trail opacity strictly increases toward the head (piece ${i}: ${pieces[i - 1].opts.opacity} -> ${pieces[i].opts.opacity})`);
    assert(pieces[i].opts.weight > pieces[i - 1].opts.weight,
           `trail weight strictly increases toward the head (piece ${i}: ${pieces[i - 1].opts.weight} -> ${pieces[i].opts.weight})`);
  }
  assert(pieces[0].opts.opacity <= 0.06 && pieces[pieces.length - 1].opts.opacity >= 0.94,
         'the trail fades from nearly gone at the tail to nearly solid at the head');
  assert(pieces[0].opts.weight <= 1.01 && pieces[pieces.length - 1].opts.weight >= 4.4,
         'the trail is thin at the tail and thick at the head');

  // The lead: the guide alone, nothing else on the map yet.
  const t0 = 1000;
  api.step(t0);                                  // starts the clock
  api.step(t0 + C.MC_RX_GUIDE_LEAD_MS - 50);     // still inside the lead
  assert(pieces.every(p => p.latlngs.length === 0), 'during the lead only the guide shows (trail empty)');
  assert(core.opts.fillOpacity === 0, 'during the lead the head is dark, got fillOpacity ' + core.opts.fillOpacity);
  assert(glow.opts.fillOpacity === 0, 'during the lead the glow is dark, got fillOpacity ' + glow.opts.fillOpacity);
  assert(Math.abs(guide.opts.opacity - 0.7) < 1e-9, 'the guide is visible during the lead');

  // Then the head appears and moves at the one speed.
  const t1 = t0 + C.MC_RX_GUIDE_LEAD_MS + 500;
  api.step(t1);
  assert(core.opts.fillOpacity === 1 && Math.abs(glow.opts.fillOpacity - 0.35) < 1e-9,
         'after the lead the head and glow are lit');
  const x1 = pxOf(core.latlng);
  const t2 = t1 + 1000;
  api.step(t2);
  const x2 = pxOf(core.latlng);
  const speed = x2 - x1;
  assert(Math.abs(speed - C.MC_RX_SPEED_PX_S) < 2, `long, few hops: ${speed.toFixed(1)} px/s`);
  assert(Math.abs(a.duration - 1200 / C.MC_RX_SPEED_PX_S * 1000) < 1, 'duration from pixel length');
}

// ── 2. the same speed on a short, many-hop path ──
{
  const { a, core } = launch(shortMany);
  const t0 = 2000;
  api.step(t0);
  const t1 = t0 + C.MC_RX_GUIDE_LEAD_MS + 300;
  api.step(t1);
  const x1 = pxOf(core.latlng);
  const t2 = t1 + 700;
  api.step(t2);
  const x2 = pxOf(core.latlng);
  const speed = (x2 - x1) / ((t2 - t1) / 1000);
  assert(Math.abs(speed - C.MC_RX_SPEED_PX_S) < 2, `short, many hops: ${speed.toFixed(1)} px/s`);
  assert(Math.abs(a.duration - 400 / C.MC_RX_SPEED_PX_S * 1000) < 1, 'duration from pixel length');
}

// ── 3. trail length: capped at MC_RX_TRAIL_PX on a long path ──
{
  const { a, pieces, core } = launch(longFew);
  const t0 = 3000;
  api.step(t0);
  api.step(t0 + C.MC_RX_GUIDE_LEAD_MS + 3000);   // 45 % of 1200 px = 540 px travelled
  assert(pxOf(core.latlng) > C.MC_RX_TRAIL_PX, 'the head is further than the cap');
  assert(Math.abs(trailPx(pieces) - C.MC_RX_TRAIL_PX) <= 1,
         `long path: the trail is capped at ${C.MC_RX_TRAIL_PX} px, got ${trailPx(pieces).toFixed(1)}`);
  assert(backOf(pieces) > 1, 'long path: the trail does not reach the sender, it is a comet tail');
}

// ── 4. trail length: all the way back to the sender on a short path ──
{
  const { a, pieces, core } = launch(shortMany);
  const t0 = 4000;
  api.step(t0);
  api.step(t0 + C.MC_RX_GUIDE_LEAD_MS + 0.4 * a.duration);   // 40 % of the way
  assert(Math.abs(backOf(pieces)) <= 1, `short path: the trail reaches back to the sender, got ${backOf(pieces)} px`);
  assert(Math.abs(trailPx(pieces) - pxOf(core.latlng)) <= 1,
         `short path: the trail is as long as the distance travelled (${trailPx(pieces).toFixed(1)} vs ${pxOf(core.latlng).toFixed(1)})`);
}

// ── 5. burn-out: the trail slides into the target, everything fades, then all is removed ──
{
  const { a, guide, pieces, glow, core } = launch(longFew);
  const t0 = 5000;
  api.step(t0);
  const arrival = t0 + C.MC_RX_GUIDE_LEAD_MS + a.duration;
  api.step(arrival + 200);
  const back1 = backOf(pieces);
  const ops1 = pieces.map(p => p.opts.opacity);
  assert(core.opts.fillOpacity < 1 && glow.opts.fillOpacity < 0.35, 'on arrival the head and glow start to fade');
  assert(guide.opts.opacity < 0.7, 'the guide fades with the burn-out');
  api.step(arrival + 500);
  const back2 = backOf(pieces);
  assert(back2 > back1 + 1, `the trail back end slides into the target: ${back1.toFixed(1)} -> ${back2.toFixed(1)} px`);
  pieces.forEach((p, i) => assert(p.opts.opacity < ops1[i] - 1e-9,
    `piece ${i} fades during the burn-out (${ops1[i].toFixed(3)} -> ${p.opts.opacity.toFixed(3)})`));
  assert(Math.abs(pxOf(core.latlng) - 1200) < 0.01, 'the head stops at the target while burning out');

  // After the fade every single layer is gone.
  api.step(arrival + C.MC_RX_FADE_MS + 100);
  assert(api.anims().length === 0, 'the finished packet is dropped');
  assert(layers.every(l => l.removed), 'every layer (pieces, glow, core, guide) is removed from the map');
}

// ── 6. clamps still hold: a tiny path does not crawl, a huge one does not race for ever ──
{
  const tiny = launch(res([[0, 0], [0, 0.01]])).a;
  assert(tiny.duration === C.MC_RX_MIN_MS, 'tiny path: minimum duration');
  const huge = launch(res([[0, 0], [0, 10]])).a;
  assert(huge.duration === C.MC_RX_MAX_MS, 'huge path: maximum duration');
}

// ── 7. the minimap gets the same star, smaller: half the weights, smaller head ──
{
  const main = launch(longFew);
  const mainWeights = main.pieces.map(p => p.opts.weight);
  const mini = launch(longFew, api.mapMini);
  mini.pieces.forEach((p, i) => assert(Math.abs(p.opts.weight - mainWeights[i] / 2) < 1e-9,
    `minimap trail weights are half the main map's (piece ${i}: ${p.opts.weight})`));
  assert(mini.glow.opts.radius === 6 && mini.core.opts.radius === 2.5, 'minimap head radii 6 / 2.5');
  assert(mini.guide.opts.dashArray === '2 6' && mini.guide.opts.weight === 2, 'minimap guide is finer');
}

// The old per-hop formula is gone from the launch.
assert(!/geom\.segs\.length \* MC_RX_HOP_MS/.test(extract('_mcRxLaunch')), 'no per-hop duration in the launch');
// The pieces and the guide are removed with the rest.
assert(/a\.pieces/.test(extract('_mcRxRemoveAnim')) && /a\.guide/.test(extract('_mcRxRemoveAnim')),
       'the trail pieces and the guide are removed with the trace');

console.log(`ok: MC traces are falling stars (${C.MC_RX_TRAIL_PIECES} fading pieces, ${C.MC_RX_TRAIL_PX} px cap) at one speed (${C.MC_RX_SPEED_PX_S} px/s) with a faint guide first`);
