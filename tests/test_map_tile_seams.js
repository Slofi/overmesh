// Map tile seams (S541, Filip: "tile edges are visible, forming a visible grid").
// With OM's page zoom, Chromium rounds each tile on its own: gaps show the map
// background, overlaps are ADDED into white lines by Leaflet 1.9.4's
// plus-lighter. Measured fix = both halves together; either alone is worse:
//  - app.js: every GridLayer tile drawn 1 px larger than its own tile size;
//  - app.css: normal blending for tiles, more specific than leaflet.css.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const js = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const css = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
const leafletCss = fs.readFileSync(path.join(REPO, 'static/leaflet/leaflet.css'), 'utf8');
function assert(c, m) { if (!c) { console.error('FAIL: ' + m); process.exit(1); } }

// 1. The overlap, run for real against a fake Leaflet.
const start = js.indexOf("  if (window.L && L.GridLayer && typeof L.GridLayer.prototype._initTile === 'function') {");
assert(start > 0, 'the tile overlap patch exists');
const end = js.indexOf('\n  }\n', start);
const block = js.slice(start, end + 4);
function fakeLeaflet(tileSize) {
  const proto = { _initTile(t) { const s = this.getTileSize(); t.style.width = s.x + 'px'; t.style.height = s.y + 'px'; },
                  getTileSize() { return { x: tileSize, y: tileSize }; } };
  const L = { GridLayer: { prototype: proto, include(o) { Object.assign(proto, o); } } };
  new Function('window', 'L', block)({ L }, L);
  const tile = { style: {} };
  proto._initTile.call(proto, tile);
  return tile.style;
}
const s256 = fakeLeaflet(256), s512 = fakeLeaflet(512);
assert(s256.width === '257px' && s256.height === '257px', '256 px tiles drawn 257 px, got ' + s256.width);
assert(s512.width === '513px' && s512.height === '513px', '512 px tiles drawn 513 px (own size + 1), got ' + s512.width);

// 2. Normal blending, and it must outrank Leaflet's rule.
assert(/mix-blend-mode:\s*plus-lighter/.test(leafletCss), 'leaflet.css still sets plus-lighter (else revisit this fix)');
const rule = css.match(/([^{}]+)\{\s*mix-blend-mode:\s*normal;\s*\}/);
assert(rule, 'app.css sets normal blending for tiles');
const sel = rule[1].trim();
assert(sel === '.leaflet-container .leaflet-tile-pane img.leaflet-tile', 'the selector stays the specific one: ' + sel);
// leaflet.css: .leaflet-container img.leaflet-tile = 2 classes + 1 type; ours = 3 classes + 1 type.
assert((sel.match(/\./g) || []).length > 2, 'more specific than leaflet.css');

console.log('ok: map tiles overlap by 1 px with normal blending (no seams, no white lines)');
