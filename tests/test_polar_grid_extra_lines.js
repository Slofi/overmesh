// S542 round I (Filip, 2026-12-14): the polar grid shows only the 4 cardinal
// lines by default; the extra-lines switch adds ALL the others (30-degree minor
// spokes + NE/SE/SW/NW intercardinals).
//
// Runs the REAL _drawPolarGrid() from static/js/app.js with a fake Leaflet so
// the exact polylines and labels it creates can be inspected.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const html = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}
function eq(got, want, what) {
  assert(got === want, `${what}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`);
}
function eqList(got, want, what) {
  assert(JSON.stringify(got) === JSON.stringify(want),
    `${what}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`);
}
function extract(name, endMarker = '\n  }') {
  const start = src.indexOf(`function ${name}(`);
  assert(start >= 0, `${name}() not found in app.js`);
  const end = src.indexOf(endMarker, start);
  assert(end > start, `${name}() has no end marker`);
  return src.slice(start, end + endMarker.length);
}

function runDraw(intercardinalsOn) {
  const lines = [];
  const markers = [];
  const circles = [];
  const state = { lastKm: 0, lastBearing: 0 };
  const L = {
    layerGroup: () => ({ addTo: m => m }),
    circle: (latlng, opts) => ({ latlng, opts, addTo: () => { circles.push({ latlng, opts }); return this; } }),
    polyline: (pts, opts) => ({
      bearing: state.lastBearing,
      opts,
      addTo: () => { lines.push({ pts, opts, bearing: state.lastBearing }); return this; },
    }),
    marker: (pt, opts) => ({
      pt,
      opts,
      html: opts && opts.icon && opts.icon.html,
      bearing: state.lastBearing,
      addTo: () => { markers.push({ pt, opts, html: opts && opts.icon && opts.icon.html, bearing: state.lastBearing }); return this; },
    }),
    divIcon: o => o,
  };
  const leafletMap = { removeLayer: () => {} };
  const code = [
    'let _showPolarGrid = true;',
    'let _polarGridLayer = null;',
    `let _showIntercardinals = ${intercardinalsOn ? 'true' : 'false'};`,
    'let _polarGridColor = "#000000";',
    'let _polarGridHardness = 0.25;',
    'function _mtLocalPosition() { return {lat: 46.0, lon: 14.0}; }',
    'function _distanceStepsKm() { return [{km: 1, label: "1km"}]; }',
    'function _offsetByKm(lat, lon, km, bearing) { state.lastKm = km; state.lastBearing = bearing; return [lat + km * 1e-4, lon + bearing * 1e-3]; }',
    extract('_hexToRgba'),
    extract('_tintColor'),
    extract('_clearPolarGrid'),
    extract('_drawPolarGrid'),
    '_drawPolarGrid();',
  ].join('\n');
  new Function('leafletMap', 'L', 'lines', 'markers', 'circles', 'state', code)(
    leafletMap, L, lines, markers, circles, state
  );
  return { lines, markers, circles };
}

function labelsOf(markers) {
  return markers
    .map(m => {
      const match = /<div[^>]*>([^<]+)<\/div>/.exec(m.html || '');
      return match ? match[1].trim() : '';
    })
    .filter(t => /^(N|E|S|W|NE|SE|SW|NW)$/.test(t));
}

// ── OFF: only the 4 cardinal spokes + N/E/S/W labels + rings ───────────────
const off = runDraw(false);
const offBearings = off.lines.map(l => l.bearing).sort((a, b) => a - b);
eqList(offBearings, [0, 90, 180, 270], 'switch OFF spoke bearings (got/want)');
eq(off.lines.length, 4, 'switch OFF spoke polyline count (got/want)');
off.lines.forEach(l => {
  eq(l.opts.dashArray, null, `switch OFF cardinal ${l.bearing} dashArray (got/want)`);
});
const offLabels = labelsOf(off.markers);
eqList(offLabels.slice().sort(), ['E', 'N', 'S', 'W'], 'switch OFF direction labels (got/want)');
['NE', 'SE', 'SW', 'NW'].forEach(lab => {
  assert(!offLabels.includes(lab), `switch OFF must not draw label ${lab}, got ${JSON.stringify(offLabels)}`);
});
eq(off.circles.length, 1, 'switch OFF range ring count (got/want)');
assert(off.markers.some(m => (m.html || '').includes('>1km<')), 'switch OFF must keep range-ring km label');

// ── ON: 4 cardinals + 8 minor (30 deg) + 4 intercardinals + labels ───────────
const on = runDraw(true);
const onBearings = on.lines.map(l => l.bearing).sort((a, b) => a - b);
eqList(onBearings, [0, 30, 45, 60, 90, 120, 135, 150, 180, 210, 225, 240, 270, 300, 315, 330],
  'switch ON spoke bearings (got/want)');
eq(on.lines.length, 16, 'switch ON spoke polyline count (got/want)');
const minorBearings = [30, 60, 120, 150, 210, 240, 300, 330];
minorBearings.forEach(b => {
  const line = on.lines.find(l => l.bearing === b);
  assert(line, `switch ON must draw minor spoke at ${b}`);
  eq(line.opts.dashArray, '3,6', `switch ON minor spoke ${b} dashArray (got/want)`);
});
[45, 135, 225, 315].forEach(b => {
  const line = on.lines.find(l => l.bearing === b);
  assert(line, `switch ON must draw intercardinal spoke at ${b}`);
  eq(line.opts.dashArray, '8,6', `switch ON intercardinal spoke ${b} dashArray (got/want)`);
});
const onLabels = labelsOf(on.markers);
eqList(onLabels.slice().sort(), ['E', 'N', 'NE', 'NW', 'S', 'SE', 'SW', 'W'],
  'switch ON direction labels (got/want)');
eq(on.circles.length, 1, 'switch ON range ring count (got/want)');
assert(on.markers.some(m => (m.html || '').includes('>1km<')), 'switch ON must keep range-ring km label');

// ── I2: the switch label names what it now does; stored key unchanged ────────
assert(html.includes('Extra bearing lines (30 deg + NE/SE/SW/NW)'),
  'polar customise switch label must name the extra bearing lines');
assert(!html.includes('NE / SE / SW / NW lines'),
  'old switch label must be replaced');
assert(src.includes("localStorage.setItem('mapPolarIntercard'"),
  'the stored key mapPolarIntercard must stay unchanged');
assert(src.includes("localStorage.getItem('mapPolarIntercard')"),
  'the stored key mapPolarIntercard must stay unchanged');

console.log('PASS: polar grid cardinals always, extra bearing lines only when switch ON');
