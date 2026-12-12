// Where the "!" sits on an MC path, and where the line breaks (S541).
// Filip: "the '!' should be on the first RPTR after the 'unknown position'
// [part], not on the ERA-3 at the end!" Real functions, fakes around them.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.join(__dirname, '..', 'static/js/app.js'), 'utf8');
function assert(c, m) { if (!c) { console.error('FAIL: ' + m); process.exit(1); } }
function extract(name, endMarker = '\n  }') {
  const s = src.indexOf(`function ${name}(`); assert(s >= 0, name + ' not found');
  const e = src.indexOf(endMarker, s); return src.slice(s, e + endMarker.length);
}
const warnIdx = new Function(extract('_mcPathWarnIndex') + '\nreturn _mcPathWarnIndex;')();
const reverse = new Function(extract('_mcReversePathResult') + '\nreturn _mcReversePathResult;')();
const P5 = [[0, 0], [1, 1], [2, 2], [3, 3], [4, 4]];

// 1. An explicit index (an unknown END) wins.
assert(warnIdx({ warnPointIndex: 0 }, P5, new Set([2])) === 0, 'explicit index wins');
// 2. Unknown middle hop: the first known point AFTER the first gap.
assert(warnIdx({}, P5, new Set([1])) === 2, 'gap after 1 -> "!" on point 2');
assert(warnIdx({}, P5, new Set([3, 1])) === 2, 'the first gap decides');
// 3. No gap, an ambiguous hop: on that hop.
assert(warnIdx({ hops: [{ pointIndex: 3, ambiguous: true }, { pointIndex: 1, confidence: 'likely' }] }, P5, new Set()) === 1,
  'the first ambiguous hop');
// 4. Nothing to point at: the last point, as before.
assert(warnIdx({}, P5, new Set()) === 4, 'fallback: last point');
assert(warnIdx({}, P5, new Set([4, 9, -1])) === 4, 'gap indices out of range are ignored');

// 5. Reversal flips the gap list (uneven path: the old code kept index 0 here,
//    which would cut the WRONG segment). Built radio-first: [us, a, (gap) b, c, sender].
const built = { points: [[9, 9], [1, 1], [2, 2], [3, 3], [5, 5]], gapAfterPoints: [1], hops: [], warnPointIndex: null };
const rev = reverse(built);
assert(JSON.stringify(rev.points[0]) === '[5,5]' && JSON.stringify(rev.points[4]) === '[9,9]', 'points flipped');
assert(JSON.stringify(rev.gapAfterPoints) === '[2]', 'gap between a and b stays between a and b: ' + JSON.stringify(rev.gapAfterPoints));
assert(warnIdx(rev, rev.points, new Set(rev.gapAfterPoints)) === 3, '"!" on a, the first known point after the gap (sender -> us)');
assert(reverse({ points: [[1, 1], [2, 2]] }).gapAfterPoints === undefined, 'no gap list stays no gap list');

// 6. The alternate copy no longer flips the gaps a second time.
const alt = extract('_mcAltCopyPathResult');
assert(!/lastIdx - i - 1/.test(alt), 'the copy path must not re-flip what the reversal flipped');

// 7. showMcHoverPath uses the rule.
assert(/const warnIdx = _mcPathWarnIndex\(pathResult, points, gapAfter\);/.test(src), 'the map uses _mcPathWarnIndex');

console.log('ok: the "!" sits after the unknown part, and gaps follow the reversal');
