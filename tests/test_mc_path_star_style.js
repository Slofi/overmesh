// MC activity paths now speak the falling star's visual language (S541 round N).
//
// Filip, 2026-12-13, right after the new traces went live: "woow a totally new style.. now
// the MC activity paths really look off compared to those shooting stars! Compare the looks
// and change/modify the MC activity paths, but do keep some arrows on them, so it is clear
// which way the MSG went.."
//
// So the REAL showMcHoverPath runs here on a fake Leaflet (1 degree of latitude = 1000 px)
// and checks the look, not the strings:
//  - pieces' opacity AND weight strictly increase from the sender end to the receiving end,
//    across a gap too (a gap holds no layer, but the fade does not restart after it);
//  - no dashArray on any layer of a REAL path (the old dotted look is gone);
//  - a flood path is still visibly a guess: faint dotted hint, no pieces;
//  - every non-gap segment has 1..4 chevrons, one per ~90 px by length, and every apex is
//    AHEAD of its base along the segment (an arrow pointing backwards would fail here);
//  - none across a gap;
//  - the start point is a hollow ring, the end point a white core on the biggest glow;
//  - every layer lands in _mcHoverLines, and showMcHoverPath(null, false) removes them all;
//  - hop labels are still pushed to _mcHoverHopLabels.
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

// The real constants, so a change of 0.25/4.5/90 is tested as it ships.
const consts = src.split('\n').filter(l => /^  const MC_PATH_[A-Z0-9_]+ = [0-9.]+;/.test(l)).join('\n');
assert(/MC_PATH_PIECES/.test(consts), 'MC_PATH_PIECES present');
assert(/MC_PATH_OP_START/.test(consts) && /MC_PATH_W_END/.test(consts), 'fade + weight ends present');
assert(/MC_PATH_CHEVRON_PX/.test(consts), 'chevron spacing present');

// ---- fake Leaflet: a layer records what it was asked to draw -----------------------
function makeFakeL() {
  function layer(kind, latlngs, options) {
    return {
      kind,
      latlngs: JSON.parse(JSON.stringify(latlngs == null ? [] : latlngs)),
      options: Object.assign({}, options),
      addedTo: null,
      tooltip: null,
      tooltipOpen: false,
      addTo(m) { m.layers.push(this); this.addedTo = m; return this; },
      bindTooltip(text, opts) { this.tooltip = { text, opts: Object.assign({}, opts) }; return this; },
      openTooltip() { this.tooltipOpen = true; return this; },
      getTooltip() { return this.tooltip ? { getElement: () => this.el || null } : null; },
      setStyle(o) { Object.assign(this.options, o); },
      getRadius() { return this.options.radius; },
    };
  }
  return {
    polyline: (ll, o) => layer('polyline', ll, o),
    circleMarker: (ll, o) => Object.assign(layer('circleMarker', [ll], o), { latlng: ll }),
    marker: (ll, o) => Object.assign(layer('marker', [ll], o), { latlng: ll }),
    divIcon: o => Object.assign({ divIcon: true }, o),
    point: (x, y) => ({ x, y }),
  };
}

// Each call gets its own sandbox, so _mcHoverLines starts empty.
function harness() {
  const FAKE_L = makeFakeL();
  const code = [
    consts,
    'let _mcHoverLines = [];',
    'let _mcHoverHopLabels = [];',
    'let _mcActiveHoverPath = null;',
    'let leafletMap = null;',
    'let _showTrMap = true;',
    'const L = FAKE_L;',
    'function _snrLineColor(snr) { if (snr == null) return "#a78bfa"; if (snr >= 0) return "#4ade80"; if (snr >= -10) return "#facc15"; return "#f87171"; }',
    'function _mcAltHopLabelClear() {}',
    'function escHtml(s) { return String(s == null ? "" : s); }',
    'function _mcHopConfidenceLabel() { return ""; }',
    'function _distanceLabel(km) { return Math.round(km) + " km"; }',
    extract('_mcPathDistanceFractions'),
    extract('_mcPathPieceStyle'),
    extract('_mcSegmentPixelLength'),
    extract('_mcChevronCount'),
    extract('_mcWingArm'),
    extract('_mcWingLatLngs'),
    extract('_mcPathSegmentSnr'),
    extract('_mcPathPointSnr'),
    extract('_mcPathWarningText'),
    extract('_mcPathWarnIndex'),
    extract('_mcHopTooltipHtml'),
    extract('showMcHoverPath'),
    `return {
       setMap(m) { leafletMap = m; },
       show: showMcHoverPath,
       lines() { return _mcHoverLines; },
       labels() { return _mcHoverHopLabels; },
     };`,
  ].join('\n');
  const api = new Function('FAKE_L', code)(FAKE_L);
  const map = {
    layers: [],
    getZoom: () => 10,
    latLngToLayerPoint: ([lat, lon]) => ({ x: lon * 1000, y: -lat * 1000 }),
    layerPointToLatLng: ({ x, y }) => ({ lat: -y / 1000, lng: x / 1000 }),
    removeLayer(l) {
      const i = this.layers.indexOf(l);
      if (i >= 0) this.layers.splice(i, 1);
      l.removed = true;
    },
  };
  api.setMap(map);
  return { api, map };
}

const byRole = (layers, role) => layers.filter(l => l.options.mcRole === role);
const isPolyline = l => l.kind === 'polyline';
const near = (a, b, eps = 1e-9) => Math.abs(a - b) <= eps;

// ---- 1. a real path: a frozen star, sender -> target ------------------------------
// PIXELS: p0->p1 50, p1->p2 180 (THE GAP), p2->p3 360, p3->p4 180. One message with an
// SNR on the segment after the gap, so the tooltip and the per-segment colour are tested.
const P = [
  [46.000, 14.000],  // sender  (start)
  [46.050, 14.000],  // relay A
  [46.230, 14.000],  // relay B  (p1->p2 is the unknown hop: nothing is drawn across it)
  [46.590, 14.000],  // relay C
  [46.770, 14.000],  // our radio (end)
];
const path3 = {
  points: P,
  kind: 'message',
  partial: true,
  segmentSnrs: [null, null, 3.5, null],
  snr: null,
  gapAfterPoints: [1],
  hops: [
    { pointIndex: 2, hash: 'a1b2', name: 'RPTR-B', legKm: 5 },
    { pointIndex: 3, hash: 'c3d4', name: 'RPTR-C', legKm: 9 },
  ],
};

{
  const { api, map } = harness();
  api.show(path3, true);
  const lines = api.lines();

  // 1a. pieces exist, are solid, and are two-point slices of the drawn segments.
  const pieces = byRole(lines, 'piece');
  assert(pieces.length >= 3, 'pieces drawn on a real path, got ' + pieces.length);
  pieces.forEach(p => {
    assert(p.kind === 'polyline', 'a piece is a polyline');
    assert(p.latlngs.length === 2, 'a piece is one slice, got ' + p.latlngs.length + ' points');
    assert(p.options.dashArray === null, 'a piece is SOLID, dashArray=' + p.options.dashArray);
  });

  // 1b. the fade: strictly brighter and thicker from the sender end to our radio —
  //     this is the assertion a flat-style regression dies on.
  for (let i = 1; i < pieces.length; i++) {
    assert(pieces[i].options.opacity > pieces[i - 1].options.opacity,
      `piece ${i} must be brighter than piece ${i - 1} (${pieces[i].options.opacity} vs ${pieces[i - 1].options.opacity})`);
    assert(pieces[i].options.weight > pieces[i - 1].options.weight,
      `piece ${i} must be thicker than piece ${i - 1} (${pieces[i].options.weight} vs ${pieces[i - 1].options.weight})`);
  }
  // Filip: .25 was "a bit to translucent": the start stays clearly visible, the fade only a hint.
  assert(pieces[0].options.opacity >= 0.55 && pieces[0].options.opacity <= 0.7, 'the sender end is visible but softer, got ' + pieces[0].options.opacity);
  assert(pieces[pieces.length - 1].options.opacity >= 0.9, 'the receiving end is bright, got ' + pieces[pieces.length - 1].options.opacity);
  assert(pieces[0].options.weight <= 2.6, 'the sender end starts thinner, got ' + pieces[0].options.weight);
  assert(pieces[pieces.length - 1].options.weight >= 4.3, 'the receiving end is thick, got ' + pieces[pieces.length - 1].options.weight);

  // 1c. the gap: no layer is drawn across p1->p2, and the fade does not restart after it.
  const crossesGap = l => isPolyline(l) && l.latlngs.length === 2
    && near(l.latlngs[0][0], P[1][0]) && near(l.latlngs[1][0], P[2][0]);
  assert(!map.layers.some(crossesGap), 'nothing is drawn across the unknown hop');
  const gapIdx = lines.indexOf(pieces.find(p => near(p.latlngs[0][0], P[2][0])));
  assert(gapIdx > 0, 'the first piece after the gap is found');
  assert(pieces[gapIdx].options.opacity > Math.min(...pieces.slice(0, gapIdx).map(p => p.options.opacity)),
    'the fade continues across the gap instead of restarting at 0.25');

  // 1d. no dashArray anywhere on a real path (the old dotted language is gone).
  lines.filter(isPolyline).forEach(l => {
    assert(l.options.dashArray === null, `no dashArray on a real path (role ${l.options.mcRole}: ${l.options.dashArray})`);
  });

  // 1e. one soft glow polyline per DRAWN segment, coloured like the segment, no dark halo.
  const glows = byRole(lines, 'glow');
  assert(glows.length === 3, 'one glow per drawn segment (3 of 4, one is the gap), got ' + glows.length);
  glows.forEach(g => {
    assert(g.options.dashArray === null && g.options.opacity === 0.22, 'the glow is solid and .22');
    assert(g.options.weight >= 8, 'the glow is a wide soft band, got ' + g.options.weight);
    assert(g.options.color !== '#111', 'no dark halo any more');
  });
  assert(glows[1].options.color === '#4ade80', 'the SNR segment glows in its SNR colour, got ' + glows[1].options.color);

  // 1f. the SNR tooltip stays on the segment — one invisible wider hit line, not on pieces.
  const hits = byRole(lines, 'hit');
  assert(hits.length === 1, 'one hit line for the one segment with an SNR, got ' + hits.length);
  assert(/SNR 3\.5 dB/.test(hits[0].tooltip.text), 'the SNR tooltip text is kept');
  assert(hits[0].options.opacity === 0 && hits[0].options.weight >= 10, 'the hit line is invisible and wide');
  assert(byRole(lines, 'piece').every(p => !p.tooltip), 'pieces carry no tooltip of their own');

  // 1g. chevrons: 1..4 per non-gap segment, by length, apex ahead of its base.
  const chevrons = byRole(lines, 'chevron');
  assert(chevrons.length > 0, 'direction chevrons exist');
  const u = [0, 1];  // every test segment runs due north in the fake projection
  const along = (pt, p1, p2) => {
    const len = Math.hypot(p2[0] - p1[0], p2[1] - p1[1]) || 1;
    return ((pt[0] - p1[0]) * (p2[0] - p1[0]) + (pt[1] - p1[1]) * (p2[1] - p1[1])) / len;
  };
  const expected = (a, b) => Math.max(1, Math.min(4, Math.round(Math.hypot((b[0] - a[0]) * 1000, (b[1] - a[1]) * 1000) / 90)));
  const drawnSegs = [[0, 1], [2, 3], [3, 4]];
  drawnSegs.forEach(([a, b]) => {
    const p1 = P[a], p2 = P[b];
    const onSeg = chevrons.filter(c => {
      const tip = c.latlngs[1];
      const d = along(tip, p1, p2);
      return d > 0 && d < Math.hypot(p2[0] - p1[0], p2[1] - p1[1]) - 1e-9;
    });
    assert(onSeg.length === expected(p1, p2),
      `segment p${a}->p${b}: ${onSeg.length} chevrons, expected ${expected(p1, p2)} for its length`);
    onSeg.forEach(c => {
      const [left, tip, right] = c.latlngs;
      assert(c.latlngs.length === 3, 'a chevron is a V');
      assert(along(tip, p1, p2) > along(left, p1, p2), 'the apex is AHEAD of its left base (points toward the END)');
      assert(along(tip, p1, p2) > along(right, p1, p2), 'the apex is AHEAD of its right base (points toward the END)');
      assert(c.options.dashArray === null, 'a chevron is solid');
      assert(c.options.opacity >= 0.7, 'a chevron stays visible, got ' + c.options.opacity);
      assert(c.options.weight >= 2.5 && c.options.weight <= 4.5, 'a chevron uses the local piece weight, got ' + c.options.weight);
    });
  });
  // ...and none across the gap: a chevron on a segment that does not exist.
  const onGap = chevrons.filter(c => {
    const tip = c.latlngs[1];
    const d = along(tip, P[1], P[2]);
    return d > 0 && d < Math.hypot(P[2][0] - P[1][0], P[2][1] - P[1][1]) - 1e-9;
  });
  assert(onGap.length === 0, 'no chevrons across the unknown hop, got ' + onGap.length);
  void u;

  // 1h. hop points: a hollow ring at the start, a white core on a glow at the end.
  const ring = byRole(lines, 'start-ring');
  assert(ring.length === 1, 'one start ring');
  assert(ring[0].kind === 'circleMarker' && ring[0].options.fill === false, 'the start is a HOLLOW ring');
  assert(ring[0].options.radius === 5 && ring[0].options.weight === 1.5 && ring[0].options.opacity === 0.7,
    'start ring is r5 / stroke 1.5 / .7');
  const glowDots = byRole(lines, 'head-glow');
  const cores = byRole(lines, 'head-core');
  assert(glowDots.length === P.length - 1 && cores.length === P.length - 1, 'every non-start point is a head');
  const endGlow = glowDots[glowDots.length - 1];
  const endCore = cores[cores.length - 1];
  assert(endCore.options.radius === 4.5 && endCore.options.fillColor === '#fff', 'the end is the biggest white core');
  assert(endGlow.options.radius === 10 && endGlow.options.fillOpacity === 0.45, 'the end glow is r10 / .45');
  // Every hop glows equally (the strength meant nothing); only the end is bigger.
  assert(glowDots[0].options.radius === 8 && glowDots[0].options.fillOpacity === 0.45, 'inner heads are r8 / .45, the same strength as the end');
  assert(endCore.options.fillColor !== ring[0].options.color, 'start and end read differently');
  assert(glowDots[2].options.fillColor === '#4ade80', 'an SNR point glows in its SNR colour');

  // 1i. labels are still pushed for the alternate-path raise.
  const labels = api.labels();
  assert(labels.length === 2, 'both hop labels are pushed, got ' + labels.length);
  assert(labels.every(it => it.marker && it.marker.getTooltip().getElement() !== undefined), 'each label has its marker');
  assert(labels[0].marker.tooltipOpen && /RPTR-B/.test(labels[0].marker.tooltip.text), 'the label is open and names the hop');

  // 1j. the "!" is unchanged: a marker, on the first known point after the gap.
  const warn = lines.filter(l => l.kind === 'marker');
  assert(warn.length === 1, 'one "!" marker on a partial path');
  assert(near(warn[0].latlng[0], P[2][0]), 'the "!" sits on the first known point after the gap');

  // 1k. bookkeeping: every layer on the map is in _mcHoverLines, and a clear removes them all.
  assert(map.layers.length === lines.length, `every layer lands in _mcHoverLines (${map.layers.length} on map, ${lines.length} booked)`);
  assert(map.layers.every(l => lines.includes(l)), 'no layer was added without being booked');
  api.show(null, false);
  assert(map.layers.length === 0, 'showMcHoverPath(null, false) removes them all, left ' + map.layers.length);
  assert(api.lines().length === 0 && api.labels().length === 0, 'the bookkeeping lists are emptied too');
}

// ---- 2. a flood path is still visibly a guess -------------------------------------
{
  const { api, map } = harness();
  api.show({ points: [[46.0, 14.0], [46.5, 14.5]], flood: true }, true);
  const lines = api.lines();

  assert(byRole(lines, 'piece').length === 0, 'a flood path draws NO fade pieces');
  assert(byRole(lines, 'glow').length === 0, 'a flood path has no glow body');
  assert(byRole(lines, 'head-core').length === 0 && byRole(lines, 'start-ring').length === 0, 'a flood path has no hop heads');
  assert(lines.filter(l => l.kind === 'marker').length === 0, 'a flood path makes no claim with a "!"');

  const guide = byRole(lines, 'guide');
  assert(guide.length === 1, 'one faint dotted hint');
  assert(guide[0].options.dashArray === '1 7' && guide[0].options.weight === 1.5 && guide[0].options.opacity === 0.5,
    'the hint is the star guide style: 1.5 px, .5, "1 7"');
  assert(guide[0].options.color === '#94a3b8', 'the flood colour is unchanged');

  const chevrons = byRole(lines, 'chevron');
  assert(chevrons.length === 4, 'the guess still shows which way it is believed to go (max 4), got ' + chevrons.length);
  chevrons.forEach(c => assert(c.options.opacity <= 0.5, 'flood chevrons stay low-opacity, got ' + c.options.opacity));
  assert(map.layers.length === lines.length, 'a flood path is booked too');
}

// ---- 3. kind colours and the plain two-point path ---------------------------------
{
  const { api } = harness();
  api.show({ points: [[46.0, 14.0], [46.2, 14.0]], kind: 'ping', segmentSnrs: [null] }, true);
  const pieces = byRole(api.lines(), 'piece');
  assert(pieces.length >= 1, 'a two-point ping still gets pieces');
  assert(pieces.every(p => p.options.color === '#22c55e'), 'the ping colour is unchanged');
  assert(pieces[0].options.opacity < pieces[pieces.length - 1].options.opacity, 'two-point path fades too');
  assert(byRole(api.lines(), 'hit').length === 0, 'no SNR, no hit line');
}

// Claude's review: the straight guess for an unknown path runs the way the packet went, so its
// arrows point the right way (it was radio -> contact for every kind).
{
  const a = src.indexOf("const _MC_INCOMING_KINDS");
  const b = src.indexOf("function _mcShowMainPathForEntry(");
  assert(a > 0 && b > a, '_mcGuessLine sits before _mcShowMainPathForEntry');
  const guess = new Function(src.slice(a, b) + '; return _mcGuessLine;')();
  const us = [46.0, 14.5], them = [46.1, 14.6];
  for (const k of ['message', 'advert', 'discover']) {
    const g = guess({ kind: k, lat: them[0], lon: them[1] }, us[0], us[1]);
    assert(g.flood && g.points[0][0] === them[0] && g.points[1][0] === us[0], k + ': the guess runs contact -> us');
  }
  for (const k of ['ping', 'trace', 'sent_message', 'bot_reply']) {
    const g = guess({ kind: k, lat: them[0], lon: them[1] }, us[0], us[1]);
    assert(g.points[0][0] === us[0] && g.points[1][0] === them[0], k + ': the guess runs us -> contact');
  }
  assert(!/pathToShow = \{ points: \[\[radioLat, radioLon\], \[entry\.lat, entry\.lon\]\], flood: true \}/.test(src),
         'no fallback builds the radio -> contact line for every kind any more');
}

console.log('ok: MC activity paths wear the falling star (fade, chevrons forward, flood still a guess)');
