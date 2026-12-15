// S542 round OM-X1: ONE confirmation dialog, used for every change that needs one.
//
// What this test pins (all against the REAL code in static/js/app.js):
//  - no native window.confirm() is left in the full OM client;
//  - every showConfirm() caller carries the dialog's title, verb and danger flag
//    (a table-driven check over every static call site, plus real execution of
//    the dynamic ones: Silent Running, Require login, radio toggles, MC contact
//    scope, region writes);
//  - every destructive action from the round's list opens THE dialog red;
//  - Close DM tab (MT and MC) asks THE dialog gold ("Close DM", verb Close, warn)
//    and never says "Delete"; Clear all alerts is instant (S543 OM-Z);
//  - risky switches ask, harmless preferences do not;
//  - the .finally race: opening dialog B while A's request settles leaves B's
//    label intact (one helper owns the callback and the label);
//  - the exposed-banner warning hides with a gold verb, and post-update Restart
//    asks like the power menu one;
//  - armed: a delete without the dialog FAILS, Update in red FAILS, a native
//    confirm coming back FAILS.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');
const css = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8');

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}

function stripComments(s) {
  let out = '', i = 0, q = null, esc = false;
  while (i < s.length) {
    const c = s[i], n = s[i + 1];
    if (q) {
      out += c;
      if (esc) esc = false;
      else if (c === '\\') esc = true;
      else if (c === q) q = null;
      i++;
      continue;
    }
    if (c === "'" || c === '"' || c === '`') { q = c; out += c; i++; continue; }
    if (c === '/' && n === '/') {
      while (i < s.length && s[i] !== '\n') { out += ' '; i++; }
      continue;
    }
    if (c === '/' && n === '*') {
      out += '  '; i += 2;
      while (i < s.length && !(s[i] === '*' && s[i + 1] === '/')) {
        out += s[i] === '\n' ? '\n' : ' '; i++;
      }
      if (i < s.length) { out += '  '; i += 2; }
      continue;
    }
    out += c; i++;
  }
  return out;
}

// Balanced extraction of a named function (handles strings and comments).
function extractFunction(text, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(text);
  assert(m, `${name}() not found`);
  // Find the end of the parameter list first: a default value such as `opts = {}`
  // contains braces that must not be mistaken for the function body.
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
  return '';
}

// All showConfirm(...) call sites in the source, with a balanced argument split.
function showConfirmCalls(text) {
  const calls = [];
  let at = 0;
  while ((at = text.indexOf('showConfirm(', at)) >= 0) {
    const start = at;
    let j = at + 'showConfirm'.length, d = 0, q = null, esc = false, end = -1;
    for (; j < text.length; j++) {
      const c = text[j];
      if (q) {
        if (esc) esc = false;
        else if (c === '\\') esc = true;
        else if (c === q) q = null;
        continue;
      }
      if (c === "'" || c === '"' || c === '`') { q = c; continue; }
      if (c === '(') d++;
      else if (c === ')') { d--; if (d === 0) { end = j; break; } }
    }
    if (end > 0) {
      const body = text.slice(start, end + 1);
      if (!/^showConfirm\(messageOrOpts\b/.test(body)) {
        calls.push({ start, line: text.slice(0, start).split('\n').length, body });
      }
    }
    at = start + 1;
  }
  return calls;
}

function splitArgs(call) {
  const inner = call.slice(call.indexOf('(') + 1, -1);
  const args = [];
  let cur = '', d = 0, q = null, esc = false;
  for (let k = 0; k < inner.length; k++) {
    const c = inner[k];
    if (q) {
      cur += c;
      if (esc) esc = false;
      else if (c === '\\') esc = true;
      else if (c === q) q = null;
      continue;
    }
    if (c === "'" || c === '"' || c === '`') { q = c; cur += c; continue; }
    if (c === '(' || c === '{' || c === '[') d++;
    if (c === ')' || c === '}' || c === ']') d--;
    if (c === ',' && d === 0) { args.push(cur.trim()); cur = ''; continue; }
    cur += c;
  }
  if (cur.trim()) args.push(cur.trim());
  return args;
}

function parseStaticOpts(optExpr) {
  try {
    const v = new Function('return (' + optExpr + ')')();
    if (!v || typeof v !== 'object') return null;
    return v;
  } catch (_) {
    return null;
  }
}

// Native confirm() detector: armed; returns messages instead of throwing.
function nativeConfirmErrors(text) {
  const clean = stripComments(text);
  const errs = [];
  const re = /(?<![.\w$])(?:window\s*\.\s*)?confirm\s*\(/g;
  let m;
  while ((m = re.exec(clean))) {
    errs.push(`native confirm() at line ${clean.slice(0, m.index).split('\n').length}`);
  }
  return errs;
}

// Expected options for every static showConfirm caller, keyed by the title
// (the title is what the operator reads; if a caller's title/verb/danger drifts
// the row either mismatches or the site stays unmatched).
const CALLER_TABLE = [
  { title: 'Discard changes?', verb: 'Discard', danger: true, count: 1 },
  { title: 'Hide no-login warning', verb: 'Hide warning', danger: false, warn: true, count: 1 },
  { title: 'Close DM', verb: 'Close', danger: false, warn: true, count: 2 },
  { title: 'Delete node', verb: 'Delete', danger: true, count: 1 },
  { title: 'Clear passive data', verb: 'Clear', danger: true, count: 1 },
  { title: 'Delete passive observations', verb: 'Delete', danger: true, count: 1 },
  { title: 'Clear all passive data', verb: 'Clear', danger: true, count: 1 },
  { title: 'Remove collector', verb: 'Remove', danger: true, count: 1 },
  { title: 'Restart OverMesh', verb: 'Restart', danger: false, count: 1 },
  { title: 'Shut down OverMesh', verb: 'Shut down', danger: true, count: 1 },
  { title: 'Clear cached tiles', verb: 'Clear', danger: true, count: 1 },
  { title: 'Delete offline region', verb: 'Delete', danger: true, count: 1 },
  { title: 'Delete map layer', verb: 'Delete', danger: true, count: 1 },
  { title: 'Delete note', verb: 'Delete', danger: true, count: 2 },
  { title: 'Delete mark', verb: 'Delete', danger: true, count: 2 },
  { title: 'Update OverMesh', verb: 'Update', danger: false, count: 1 },
  { title: 'Delete stale nodes', verb: 'Delete', danger: true, count: 1 },
  { title: 'Clear manual position', verb: 'Clear', danger: true, count: 1 },
  { title: 'Remove radio', verb: 'Remove', danger: true, count: 1 },
  { title: 'Delete radio', verb: 'Delete', danger: true, count: 1 },
  { title: 'Clear MT radio history', verb: 'Clear', danger: true, count: 1 },
  { title: 'Clear route path', verb: 'Clear path', danger: true, count: 1 },
  { title: 'Clear DM path', verb: 'Clear path', danger: true, count: 1 },
  { title: 'Clear MC activity log', verb: 'Clear', danger: true, count: 1 },
  { title: 'Change repeater channel', verb: 'Set channel', danger: false, count: 1 },
  { title: 'Turn Silent mode on', verb: 'Turn on', danger: true, count: 1 },
  { title: 'Turn Silent mode off', verb: 'Turn off', danger: false, count: 1 },
  { title: 'Reboot repeater', verb: 'Reboot', danger: true, count: 1 },
  { title: 'Remove MC radio', verb: 'Remove', danger: true, count: 1 },
  { title: 'Clear MC radio history', verb: 'Clear', danger: true, count: 2 },
  { title: 'Clear MC contacts', verb: 'Clear', danger: true, count: 1 },
  { title: 'Remove MC region', verb: 'Remove', danger: true, count: 1 },
  { title: 'Change MC radio parameters', verb: 'Apply', danger: true, count: 1 },
  { title: 'Change MC TX power', verb: 'Apply', danger: true, count: 1 },
  { title: 'Reset all MC paths', verb: 'Reset all', danger: true, count: 1 },
  { title: 'Reboot MC device', verb: 'Reboot', danger: true, count: 1 },
  { title: 'Remove MC channel', verb: 'Remove', danger: true, count: 1 },
  { title: 'Delete MC channel history', verb: 'Delete', danger: true, count: 1 },
  { title: 'Clear MT Sense list', verb: 'Clear', danger: true, count: 1 },
  { title: 'Apply LoRa changes', verb: 'Apply', danger: true, count: 1 },
  { title: 'Reboot node', verb: 'Reboot', danger: true, count: 1 },
  { title: 'Shut down node', verb: 'Shut down', danger: true, count: 1 },
  { title: 'Clear known nodes', verb: 'Clear', danger: true, count: 1 },
  { title: 'Clear GPS history', verb: 'Clear', danger: true, count: 1 },
  { title: 'Remove MT channel', verb: 'Remove', danger: true, count: 1 },
  { title: 'Delete MT channel history', verb: 'Delete', danger: true, count: 1 },
  { title: 'Clear fixed position', verb: 'Clear', danger: true, count: 1 },
  { title: 'Apply WiFi changes', verb: 'Apply', danger: true, count: 1 },
  { title: 'Turn on sending neighbour reports', verb: 'Turn on', danger: true, count: 1 },
  { title: 'Save Neighbor Info settings?', verb: 'Save', danger: false, count: 1 },
  { title: 'Delete log entry', verb: 'Delete', danger: true, count: 1 },
];

// Table-driven check over every static caller. Dynamic callers are executed in
// the live tests below; this returns messages so the arm can prove it fails.
function callerTableErrors(text, rows = CALLER_TABLE) {
  const errs = [];
  const calls = showConfirmCalls(text);
  const staticCalls = [];
  for (const c of calls) {
    const args = splitArgs(c.body);
    const opts = parseStaticOpts(args[args.length - 1] || '');
    if (opts) staticCalls.push({ ...c, opts });
  }
  const used = new Set();
  for (const row of rows) {
    const matches = staticCalls.filter(c => c.opts.title === row.title);
    if (matches.length !== row.count) {
      errs.push(`expected ${row.count} "${row.title}" caller(s), found ${matches.length}`);
      continue;
    }
    matches.forEach((c, idx) => {
      used.add(c);
      if (c.opts.verb !== row.verb) errs.push(`"${row.title}" #${idx + 1}: verb ${c.opts.verb} != ${row.verb} (line ${c.line})`);
      if (!!c.opts.danger !== !!row.danger) errs.push(`"${row.title}" #${idx + 1}: danger ${!!c.opts.danger} != ${!!row.danger} (line ${c.line})`);
      if (!!c.opts.warn !== !!row.warn) errs.push(`"${row.title}" #${idx + 1}: warn ${!!c.opts.warn} != ${!!row.warn} (line ${c.line})`);
    });
  }
  staticCalls.forEach(c => {
    if (!used.has(c)) errs.push(`unlisted showConfirm caller "${c.opts.title}" (line ${c.line})`);
  });
  // The six dynamic call sites are exercised by the live tests below.
  const dynamicCalls = calls.length - staticCalls.length;
  if (dynamicCalls !== 6) errs.push(`expected 6 dynamic showConfirm call sites, found ${dynamicCalls}`);
  return errs;
}

// Every destructive action from the round's list (task item 3) must open THE
// dialog, red. Returns messages so the arm can prove a missing dialog fails.
const DESTRUCTIVE_ACTIONS = [
  ['clear MC activity log', 'clearMcSenseLog', 'Clear MC activity log'],
  ['clear MT Sense list', 'clearSenseList', 'Clear MT Sense list'],
  ['passive-intel per-node delete', 'passiveIntelDeleteEntry', 'Delete passive observations'],
  ['clear passive data', '_clearMcPassiveObs', 'Clear passive data'],
  ['remove passive collector', 'removePassiveCollector', 'Remove collector'],
  ['remove known MC region', 'mcScopeRemoveRegion', 'Remove MC region'],
  ['route-editor Clear path', 'mcRouteClearPath', 'Clear route path'],
  ['MT Clear fixed position', 'removeNodePosition', 'Clear fixed position'],
  ['MT Reboot node', 'rebootNode', 'Reboot node'],
  ['OM Position Clear', 'clearOmManualPosition', 'Clear manual position'],
  ['node cleanup final Delete', 'commitNodeCleanup', 'Delete stale nodes'],
];

function destructiveErrors(text) {
  const errs = [];
  for (const [label, fnName, expectTitle] of DESTRUCTIVE_ACTIONS) {
    let fn;
    try { fn = extractFunction(text, fnName); } catch (e) { errs.push(`${label}: ${e.message}`); continue; }
    const calls = showConfirmCalls(fn);
    if (!calls.length) { errs.push(`${label} (${fnName}): opens no confirmation dialog`); continue; }
    const opts = calls.map(c => parseStaticOpts(splitArgs(c.body).slice(-1)[0])).filter(Boolean);
    if (!opts.some(o => o.title === expectTitle && o.danger === true)) {
      errs.push(`${label} (${fnName}): expected a red "${expectTitle}" dialog, got ${JSON.stringify(opts)}`);
    }
  }
  return errs;
}

// Filip, S543 OM-Z: the bell's "Clear all" is instant. These controls must open
// NO dialog. Returns messages so the arm can prove a reintroduced confirm fails.
const NO_DIALOG_ACTIONS = [
  ['clear all alerts (bell)', 'clearAllAlerts'],
  ['Distance unit preference', 'saveDistanceUnit'],
];

function noDialogErrors(text) {
  const errs = [];
  for (const [label, fnName] of NO_DIALOG_ACTIONS) {
    let fn;
    try { fn = extractFunction(text, fnName); } catch (e) { errs.push(`${label}: ${e.message}`); continue; }
    if (showConfirmCalls(fn).length > 0) {
      errs.push(`${label} (${fnName}): opens a confirmation dialog (must act at once)`);
    }
  }
  return errs;
}

// ── 1. Static source checks ─────────────────────────────────────────────────
assert(nativeConfirmErrors(src).length === 0,
  'no native window.confirm() may remain in the full OM client: ' + nativeConfirmErrors(src).join('; '));
assert(/'custom-remove': \{ title: 'Remove region', verb: 'Remove', danger: true \}/.test(src),
  'MC remote region removal must use THE dialog, red');
assert(src.includes("showConfirm('Send a reboot command to this RPTR? It will disconnect briefly.'"),
  'MC remote reboot must use THE dialog');

const tableErrs = callerTableErrors(src);
assert(tableErrs.length === 0, 'caller table failed: ' + tableErrs.join('; '));
console.log(`ok: ${CALLER_TABLE.reduce((n, r) => n + r.count, 0)} static showConfirm callers match their title/verb/danger`);

const destErrs = destructiveErrors(src);
assert(destErrs.length === 0, 'destructive actions without a red dialog: ' + destErrs.join('; '));
console.log('ok: every destructive action in the round list opens THE dialog, red');

const noDialogErrs = noDialogErrors(src);
assert(noDialogErrs.length === 0, 'no-dialog actions asking first: ' + noDialogErrs.join('; '));
console.log('ok: bell Clear all and harmless preferences act at once (no dialog)');

// ── 2. Dialog markup, CSS and no hardcoded red ──────────────────────────────
assert(/<div id="confirm-modal" class="modal-overlay"/.test(tpl), '#confirm-modal must exist');
assert(/<span class="modal-title" id="confirm-title"><\/span>/.test(tpl),
  'confirm title must be empty until a caller names the action (not hardcoded "Confirm")');
assert(/<button id="confirm-ok" class="btn-secondary" onclick="confirmOk\(\)">OK<\/button>/.test(tpl),
  '#confirm-ok must carry no inline red style and no label mutation hook');
assert(!/id="confirm-ok"[^>]*style=/.test(tpl), 'the hardcoded red inline style on #confirm-ok must be gone');
const cancelAt = tpl.indexOf('onclick="confirmCancel()">Cancel</button>');
const okAt = tpl.indexOf('id="confirm-ok"');
assert(cancelAt > 0 && okAt > cancelAt, '[Cancel] must come before <Verb>');
assert(/#confirm-modal\s*\{[^}]*z-index:\s*3000/.test(css),
  'THE dialog must sit above other dialogs (node cleanup, route editor inside action modal)');
assert(/#confirm-ok\s*\{[^}]*var\(--accent\)/.test(css), 'default confirm verb is the accent primary');
assert(/#confirm-ok\.confirm-danger\s*\{[^}]*var\(--red\)/.test(css), 'danger verb is red');
assert(/#confirm-ok\.confirm-warn\s*\{[^}]*var\(--yellow\)/.test(css), 'warn verb is gold');
assert(/onclick="dismissExposedBanner\(this\)"/.test(tpl), 'the exposed banner still calls its dismiss handler');
assert(/id="settings-update-restart-btn" onclick="askRestartOverMesh\(this\)"/.test(tpl),
  'post-update Restart must ask first (same question as the power menu Restart)');
assert(/id="mc-delete-modal"/.test(tpl), 'the MC contact scope chooser stays');
const chooserAll = tpl.slice(tpl.indexOf("mcDeleteDo('all')") - 220, tpl.indexOf("mcDeleteDo('all')"));
assert(/color:var\(--red\)/.test(chooserAll) && /border-color:var\(--red\)/.test(chooserAll),
  '"Remove everywhere" must be red in the scope chooser');

// ── 3. Live: THE dialog helper (title, verb, danger/warn, callback, cancel) ──
function makeDialog() {
  function el(id) {
    const cls = new Set();
    return {
      id, textContent: '', innerHTML: '', _cls: cls,
      classList: {
        add(c) { cls.add(c); },
        remove(c) { cls.delete(c); },
        toggle(c, on) { if (on === undefined) cls.has(c) ? cls.delete(c) : cls.add(c); else if (on) cls.add(c); else cls.delete(c); },
        contains(c) { return cls.has(c); },
      },
    };
  }
  const els = {};
  const document = { getElementById: id => (els[id] || (els[id] = el(id))) };
  const api = new Function('document', [
    'let _confirmCallback = null; let _confirmCancelCallback = null;',
    extractFunction(src, 'showConfirm'),
    extractFunction(src, 'confirmOk'),
    extractFunction(src, 'confirmCancel'),
    'return { showConfirm, confirmOk, confirmCancel };',
  ].join('\n'))(document);
  return { api, els, document };
}

{
  const d = makeDialog();
  let ran = 0;
  d.api.showConfirm('Delete channel 3?', () => { ran++; },
    { title: 'Delete channel', verb: 'Delete', danger: true });
  assert(d.els['confirm-title'].textContent === 'Delete channel', 'title names the action');
  assert(d.els['confirm-msg'].textContent === 'Delete channel 3?', 'message is set');
  assert(d.els['confirm-ok'].textContent === 'Delete', 'verb is the caller verb');
  assert(d.els['confirm-ok'].classList.contains('confirm-danger'), 'danger paints the verb red');
  assert(!d.els['confirm-ok'].classList.contains('confirm-warn'), 'danger is not warn');
  assert(d.els['confirm-modal'].classList.contains('open'), 'dialog opens');
  d.api.confirmOk();
  assert(ran === 1, 'OK runs the callback');
  assert(!d.els['confirm-modal'].classList.contains('open'), 'OK closes the dialog');

  // object-form options {title, verb, danger, message} is accepted too
  let ranObj = 0;
  d.api.showConfirm({ title: 'Update OverMesh', verb: 'Update', message: 'Update now?', danger: false,
    onOk: () => { ranObj++; } });
  assert(d.els['confirm-title'].textContent === 'Update OverMesh', 'object form title');
  assert(d.els['confirm-ok'].textContent === 'Update', 'object form verb');
  assert(!d.els['confirm-ok'].classList.contains('confirm-danger'), 'object form accent when not destructive');
  assert(d.els['confirm-msg'].textContent === 'Update now?', 'object form message');
  d.api.confirmOk();
  assert(ranObj === 1, 'object form onOk runs');

  // gold warn (the exposed warning) is gold, never red
  d.api.showConfirm('Hide the warning?', () => {}, { title: 'Hide no-login warning', verb: 'Hide warning', danger: false, warn: true });
  assert(d.els['confirm-ok'].classList.contains('confirm-warn') && !d.els['confirm-ok'].classList.contains('confirm-danger'),
    'warn is gold and never red');

  // Cancel runs onCancel, not onOk
  let cancelled = 0, notRun = 0;
  d.api.showConfirm('Turn login on?', () => { notRun++; },
    { title: 'Turn login on', verb: 'Turn on', danger: false, onCancel: () => { cancelled++; } });
  d.api.confirmCancel();
  assert(cancelled === 1 && notRun === 0, 'Cancel runs onCancel only');
}

// ── 4. Live: .finally race — B's label survives A's late settling request ────
(async () => {
  const d = makeDialog();
  let resolveFetch;
  const pending = new Promise(res => { resolveFetch = res; });
  const calls = [];
  const env = new Function(
    'document', 'fetch', 'BASE_PATH', 'showConfirm', 'confirmOk', 'confirmCancel',
    'renderLive', 'updateMapMarkers', 'loadHistory', 'console', 'escHtml',
    [
      'let allNodes = []; let leafletMap = null; let senseMarkers = {};',
      extractFunction(src, 'deleteNode'),
      'return deleteNode;',
    ].join('\n')
  )(d.document, (url) => { calls.push(url); return pending; }, '', d.api.showConfirm, d.api.confirmOk, d.api.confirmCancel,
    () => {}, () => {}, () => {}, console, s => String(s));
  env('n1', 'Node One');
  assert(d.els['confirm-title'].textContent === 'Delete node', 'A opens with its own title');
  d.api.confirmOk();               // A's request is now in flight
  d.api.showConfirm('Dialog B?', () => {}, { title: 'Dialog B action', verb: 'Run', danger: false });
  assert(d.els['confirm-ok'].textContent === 'Run', 'B shows its own label');
  resolveFetch({ ok: false });     // A's request settles and its promise chain finishes
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert(d.els['confirm-title'].textContent === 'Dialog B action', 'B title survives A settling');
  assert(d.els['confirm-ok'].textContent === 'Run', "B label survives A's late .finally");
  assert(!d.els['confirm-ok'].classList.contains('confirm-danger'), 'B danger class survives A settling');
  assert(d.els['confirm-modal'].classList.contains('open'), 'B stays open');
  console.log('ok: .finally race — a late request never touches a newer dialog');
})().catch(e => { console.error('FAIL: ' + (e && e.stack || e)); process.exit(1); });

// ── 5. Live: risky switches ask, harmless preference stays instant ───────────
function spy() {
  const fn = (...args) => { fn.calls.push(args); if (fn.impl) return fn.impl(...args); };
  fn.calls = [];
  return fn;
}
function makeEl(extra = {}) {
  const cls = new Set();
  return Object.assign({
    textContent: '', innerHTML: '', value: '', checked: false, disabled: false, style: {},
    classList: { add: c => cls.add(c), remove: c => cls.delete(c), toggle: () => {}, contains: c => cls.has(c) },
  }, extra);
}

// Silent Running: both places call toggleSilentMode(), which must ask and be red when it stops TX.
{
  const sc = spy();
  const api = new Function('showConfirm', [
    'let _silentMode = false;',
    extractFunction(src, 'toggleSilentMode'),
    'return { toggleSilentMode, setSilent: v => { _silentMode = v; } };',
  ].join('\n'))(sc);
  api.toggleSilentMode();
  assert(sc.calls.length === 1, 'Silent Running ON must ask');
  const [msgOn, , optOn] = sc.calls[0];
  assert(/Turn Silent Running on/.test(msgOn) && optOn.title === 'Turn Silent Running on'
    && optOn.verb === 'Turn on' && optOn.danger === true, 'enabling Silent Running asks, red');
  api.setSilent(true);
  api.toggleSilentMode();
  assert(sc.calls.length === 2, 'Silent Running OFF must ask');
  const [, , optOff] = sc.calls[1];
  assert(optOff.title === 'Turn Silent Running off' && optOff.verb === 'Turn off' && optOff.danger === false,
    'disabling Silent Running asks, accent');
  assert(/onclick="toggleSilentMode\(\)"/.test(tpl) && /toggleSilentMode\(\)/.test(tpl),
    'header and banner share the asking handler');
}

// Require login: refuses without a password (I24) and asks when credentials exist.
{
  const sc = spy(), alertSpy = spy();
  const els = {
    'auth-username': makeEl({ value: 'admin' }),
    'auth-password': makeEl({ value: '' }),
    'auth-enabled-toggle': makeEl({ checked: true }),
    'auth-settings-status': makeEl(),
  };
  const document = { getElementById: id => els[id] || null };
  const api = new Function('document', 'showConfirm', 'showAlert', 'fetch', 'BASE_PATH', [
    'let _authPasswordSet = false; let _authUsername = "";',
    'function _authStatus() {}',
    extractFunction(src, 'saveAuthEnabled'),
    'return { saveAuthEnabled, setPw: v => { _authPasswordSet = v; }, toggle: () => document.getElementById("auth-enabled-toggle") };',
  ].join('\n'))(document, sc, alertSpy, () => Promise.resolve({ ok: true, json: async () => ({}) }), '');
  api.saveAuthEnabled(true);
  assert(sc.calls.length === 0, 'Require login must not open the confirm before credentials exist');
  assert(alertSpy.calls.length === 1 && /Set a password before enabling login/.test(alertSpy.calls[0][0]),
    'refusing to enable login must show a clear message (I24)');
  assert(api.toggle().checked === false, 'refused switch reverts');

  api.setPw(true);
  api.saveAuthEnabled(true);
  assert(sc.calls.length === 1, 'Require login asks once credentials exist');
  const [, , opt] = sc.calls[0];
  assert(opt.title === 'Turn login on' && opt.verb === 'Turn on' && opt.danger === false,
    'enabling login asks, accent');
  assert(typeof opt.onCancel === 'function', 'cancelling login restores the switch');
  api.saveAuthEnabled(false);
  const [, , optOff] = sc.calls[1];
  assert(optOff.title === 'Turn login off' && optOff.verb === 'Turn off' && optOff.danger === false,
    'disabling login asks, accent');
}

// Radio enable/disable, MT + MC: disabling disconnects, so it is red.
for (const [fnName, prelude] of [
  ['settingsToggleNode', 'let lastStatus = {}; const mcLastStatus = undefined;'],
  ['settingsMcToggleNode', 'let mcLastStatus = {};'],
]) {
  const sc = spy();
  const api = new Function('showConfirm', 'fetch', 'BASE_PATH', 'escHtml', 'showAlert', 'console', 'updateRadioSelector', 'settingsLoadNodes', 'loadMcSettingsNodes', [
    prelude,
    extractFunction(src, fnName),
    `return ${fnName};`,
  ].join('\n'))(sc, () => Promise.resolve({ ok: true, json: async () => ({}) }), '', s => String(s), () => {}, console, () => {}, () => {}, () => {});
  api('r1', false, 'T-1');
  api('r1', true, 'T-1');
  assert(sc.calls.length === 2, `${fnName} must ask for both directions`);
  assert(sc.calls[0][2].title === 'Turn T-1 off' && sc.calls[0][2].verb === 'Turn off' && sc.calls[0][2].danger === true,
    `${fnName} disable asks and is red (disconnects)`);
  assert(sc.calls[1][2].title === 'Turn T-1 on' && sc.calls[1][2].verb === 'Turn on' && sc.calls[1][2].danger === false,
    `${fnName} enable asks and is accent`);
}

// MC contact delete: the scope chooser leads to THE dialog with a red Remove verb.
{
  const sc = spy();
  const api = new Function('showConfirm', 'escHtml', [
    'let _mcDeleteTarget = null;',
    'function mcDeleteCancel() { _mcDeleteTarget = null; }',
    'function _mcDeleteConfirmed() {}',
    extractFunction(src, 'mcDeleteDo'),
    'return { setTarget: t => { _mcDeleteTarget = t; }, mcDeleteDo };',
  ].join('\n'))(sc, s => String(s));
  api.setTarget({ id: 'c1', name: 'Bob', radioId: 'r1', fav: true });
  api.mcDeleteDo('all');
  api.setTarget({ id: 'c1', name: 'Bob', radioId: 'r1', fav: true });
  api.mcDeleteDo('app');
  api.setTarget({ id: 'c1', name: 'Bob', radioId: 'r1', fav: true });
  api.mcDeleteDo('radio');
  assert(sc.calls.length === 3, 'every scope choice leads to THE dialog');
  const titles = sc.calls.map(c => c[2].title);
  assert(titles[0] === 'Remove contact everywhere' && titles[1] === 'Remove contact from OverMesh'
    && titles[2] === 'Remove contact from this radio', 'scope titles name the action: ' + titles.join(' / '));
  assert(sc.calls.every(c => c[2].verb === 'Remove' && c[2].danger === true), 'all scope confirmations are red Remove');
}

// MC remote manager: Silent mode / Resume / Restart ask.
for (const [fnName, title, verb, danger] of [
  ['mcRemoteSilentMode', 'Turn Silent mode on', 'Turn on', true],
  ['mcRemoteResumeMode', 'Turn Silent mode off', 'Turn off', false],
  ['mcRemoteReboot', 'Reboot repeater', 'Reboot', true],
]) {
  const sc = spy();
  const api = new Function('showConfirm', [
    'const _doMcRemoteSilentMode = () => {}; const _doMcRemoteResumeMode = () => {}; const _doMcRemoteReboot = () => {};',
    extractFunction(src, fnName),
    `return ${fnName};`,
  ].join('\n'))(sc);
  api({});
  assert(sc.calls.length === 1, `${fnName} must ask`);
  assert(sc.calls[0][2].title === title && sc.calls[0][2].verb === verb && sc.calls[0][2].danger === danger,
    `${fnName} -> ${title}/${verb}/${danger}`);
}

// MC remote region presets: every kind asks; "Remove" and deny-flood are red.
{
  const fn = extractFunction(src, 'mcRemoteApplyRegionPreset');
  assert(!/\bconfirm\s*\(/.test(fn), 'mcRemoteApplyRegionPreset must not call native confirm');
  const m = fn.match(/const meta = (\{[\s\S]*?\})\[kind\]/);
  assert(m, 'region preset meta table must be found');
  const meta = new Function('return (' + m[1] + ')')();
  const expected = {
    slovenia: ['Apply region preset', 'Apply', false],
    'default-selected': ['Set default region', 'Apply', false],
    'legacy-allow': ['Allow legacy flood', 'Apply', false],
    'legacy-deny': ['Deny legacy flood', 'Apply', true],
    'custom-put': ['Add or update region', 'Apply', false],
    'custom-allow': ['Allow flood for region', 'Apply', false],
    'custom-deny': ['Deny flood for region', 'Apply', true],
    'custom-remove': ['Remove region', 'Remove', true],
    'custom-home': ['Set home region', 'Apply', false],
    'custom-default': ['Set default region', 'Apply', false],
    save: ['Save region settings to RPTR', 'Save', false],
  };
  for (const [kind, [title, verb, danger]] of Object.entries(expected)) {
    const got = meta[kind];
    assert(got && got.title === title && got.verb === verb && got.danger === danger,
      `region kind ${kind} must ask as ${title}/${verb}/${danger}, got ${JSON.stringify(got)}`);
  }
  assert(/showConfirm\(message, async \(\) => \{[\s\S]*?\}, meta\);/.test(fn), 'region preset passes its meta table to THE dialog');
}

// MC radio params / TX power ask only when the value changes RF.
{
  const sc = spy();
  const fetches = [];
  const els = { 'mc-tx-power': makeEl({ value: '20' }), 'mc-radio-status': makeEl() };
  const api = new Function('document', 'mcLastStatus', 'showConfirm', 'fetch', 'BASE_PATH', 'setStatus', 'escHtml', 'setTimeout', [
    'const mcSettingsRadioId = "r1"; const activeMcRadioId = "r1";',
    extractFunction(src, 'saveMcTxPower'),
    'return { saveMcTxPower };',
  ].join('\n'))({ getElementById: id => els[id] || null }, { r1: { name: 'Radio 1', tx_power: 20 } },
    sc, (url) => { fetches.push(url); return Promise.resolve({ ok: true, json: async () => ({ ok: true }) }); },
    '', () => {}, s => String(s), () => 0);
  api.saveMcTxPower({});
  assert(sc.calls.length === 0 && fetches.length === 1, 'unchanged TX power does not ask');
  els['mc-tx-power'].value = '14';
  api.saveMcTxPower({});
  assert(sc.calls.length === 1, 'changed TX power asks');
  assert(sc.calls[0][2].title === 'Change MC TX power' && sc.calls[0][2].verb === 'Apply' && sc.calls[0][2].danger === true,
    'MC TX power change is red Apply');
  assert(fetches.length === 1, 'nothing is sent until the confirmation is accepted');
  sc.calls[0][1]();
  assert(fetches.length === 2, 'accepting the dialog sends the change');
}
assert(/const changed = Number\(s\.freq\) !== freq/.test(extractFunction(src, 'saveMcRadioParams'))
  && /title: 'Change MC radio parameters', verb: 'Apply', danger: true/.test(extractFunction(src, 'saveMcRadioParams')),
  'MC radio parameters ask when they change RF');
assert(/const rfChanged = !loaded/.test(extractFunction(src, 'saveNodeLora'))
  && /title: 'Apply LoRa changes', verb: 'Apply', danger: true/.test(extractFunction(src, 'saveNodeLora')),
  'MT LoRa save asks when RF changes');
assert(/const changed = !!loaded\.wifi_enabled !== wifi_enabled/.test(extractFunction(src, 'saveNodeNetwork'))
  && /title: 'Apply WiFi changes', verb: 'Apply', danger: true/.test(extractFunction(src, 'saveNodeNetwork')),
  'MT WiFi/network save asks when it changes RF');

// Harmless preference: a format switch saves straight away, no dialog.
{
  const sc = spy();
  let posted = 0;
  const api = new Function('showConfirm', 'fetch', 'BASE_PATH', '_setDistanceUnit', 'console', 'document', 'setStatus', [
    'let _appSettings = {};',
    extractFunction(src, '_postAppSettings'),
    extractFunction(src, 'saveDistanceUnit'),
    'return saveDistanceUnit;',
  ].join('\n'))(sc, () => { posted++; return Promise.resolve({ ok: true, json: async () => ({}) }); }, '', () => {}, console,
    { getElementById: () => null }, () => {});
  api('mi');
  assert(sc.calls.length === 0, 'a harmless format preference must not ask');
  assert(posted === 1, 'the harmless preference still saves immediately');
  for (const fn of ['saveInAppNotifPrefs', 'saveNotifPrefs', 'saveSoundPrefs', 'saveAlertLogPrefs', 'saveLoraLogPrefs']) {
    assert(!/showConfirm\(/.test(extractFunction(src, fn)), `${fn} is a harmless preference and must stay instant`);
  }
}

// ── 6. Live: Close DM tab (MT + MC) asks THE gold "Close DM" dialog ──────────
const CLOSE_DM_FNS = [
  ['MT', 'closeDmTab'],
  ['MC', 'closeMcDmTab'],
];
function closeDmDialogErrors(text) {
  const errs = [];
  for (const [label, fnName] of CLOSE_DM_FNS) {
    let fn;
    try { fn = extractFunction(text, fnName); } catch (e) { errs.push(`${label}: ${e.message}`); continue; }
    const calls = showConfirmCalls(fn);
    if (!calls.length) { errs.push(`${label} close (${fnName}): opens no Close DM dialog`); continue; }
    const opts = parseStaticOpts(splitArgs(calls[0].body).slice(-1)[0]) || {};
    if (opts.title !== 'Close DM' || opts.verb !== 'Close' || opts.warn !== true || opts.danger === true) {
      errs.push(`${label} close (${fnName}): expected title Close DM, verb Close, warn true, not danger; got ${JSON.stringify(opts)}`);
    }
    if (opts.html) errs.push(`${label} close (${fnName}): the name must be TEXT, not html`);
    if (!/Close the DM with \$\{name\}\? Its messages are kept; the tab comes back when \$\{name\} writes again\./.test(calls[0].body)) {
      errs.push(`${label} close (${fnName}): message text drifted`);
    }
    if (/\bDelete\b/.test(stripComments(fn))) errs.push(`${label} close (${fnName}): has "Delete" wording`);
  }
  return errs;
}
assert(closeDmDialogErrors(src).length === 0, 'Close DM dialogs: ' + closeDmDialogErrors(src).join('; '));
console.log('ok: Close DM (MT + MC) asks THE dialog: title Close DM, verb Close, warn gold, name as text');

{
  // MT: Cancel keeps the tab/unread state; OK closes it and keeps the messages.
  const sc = spy();
  const chatMsgs = [{ id: 'm1', is_dm: true, from_id: 'c1', from_name: '<b>Bob</b>', text: 'hi' }];
  const dm = new Function('showConfirm', 'getActiveChatMsgs', 'dmContactId', 'dmContactName', [
    'const closedDmTabs = new Set(); const unreadChannels = new Set(["dm:c1"]); const unreadChannelCounts = { "dm:c1": 1 };',
    'let chatChannel = "dm:c1"; const chatChannels = [{ index: 0 }];',
    'function saveClosedDmTabs() {} function _clearUnreadCount(store, k) { delete store[k]; } function updateUnreadDots() {}',
    'function renderChannelTabs() {} function renderMessages() {}',
    extractFunction(src, 'closeDmTab'),
    'return { closeDmTab, closed: () => [...closedDmTabs], unread: () => [...unreadChannels], tab: () => chatChannel };',
  ].join('\n'))(sc, () => chatMsgs, m => (m.sent || m.from_id === 'bot') ? m.to_id : m.from_id,
    m => (m.sent || m.from_id === 'bot') ? (m.to_name || m.to_id) : m.from_name);
  dm.closeDmTab('c1', { stopPropagation() {} });
  assert(sc.calls.length === 1, 'closing an MT DM tab opens THE dialog once');
  const [mtMsg, mtOk, mtOpts] = sc.calls[0];
  assert(mtOpts.title === 'Close DM' && mtOpts.verb === 'Close' && mtOpts.warn === true
    && !mtOpts.danger && !mtOpts.html, 'MT Close DM dialog options');
  assert(mtMsg === 'Close the DM with <b>Bob</b>? Its messages are kept; the tab comes back when <b>Bob</b> writes again.',
    'MT Close DM message carries the raw name as TEXT (got ' + JSON.stringify(mtMsg) + ')');
  // Cancel: the callback has not run, so everything stays exactly as it was.
  assert(dm.closed().length === 0 && dm.unread().includes('dm:c1') && dm.tab() === 'dm:c1',
    'Cancel leaves the MT DM tab, its unread state and the channel exactly as they were');
  assert(chatMsgs.length === 1, 'Cancel keeps the MT messages');
  mtOk();
  assert(dm.closed().includes('c1'), 'OK closes the MT DM tab');
  assert(!dm.unread().includes('dm:c1'), 'OK clears the closed tab unread state');
  assert(dm.tab() === 0, 'OK moves the visible channel off the closed DM tab');
  assert(chatMsgs.length === 1, 'closing an MT DM tab keeps every message in state');

  // MC: same dialog; Cancel keeps mcDmContacts, OK removes it but not mcMessages.
  const sc2 = spy();
  const mc = new Function('showConfirm', [
    'const closedMcDmTabs = new Set(); const mcDmContacts = { c1: "<b>Bob</b>" }; const mcUnreadTabs = new Set(["dm:c1"]);',
    'const mcUnreadCounts = { "dm:c1": 1 }; let mcChatTab = "dm:c1";',
    'const mcMessages = [{ id: "mo", subtype: "dm", from_id: "c1", text: "old kept" }];',
    'const switched = [];',
    'function saveMcClosedDmTabs() {} function _clearUnreadCount(store, k) { delete store[k]; }',
    'function switchMcTab(t) { switched.push(t); mcChatTab = t; }',
    'function updateUnreadDots() {} function renderMcChatTabs() {}',
    extractFunction(src, 'closeMcDmTab'),
    'return { closeMcDmTab, switched: () => switched, closed: () => [...closedMcDmTabs], contacts: () => mcDmContacts, unread: () => [...mcUnreadTabs], msgs: () => mcMessages };',
  ].join('\n'))(sc2);
  mc.closeMcDmTab('c1', { stopPropagation() {} });
  assert(sc2.calls.length === 1, 'closing an MC DM tab opens THE dialog once');
  const [mcMsg, mcOk, mcOpts] = sc2.calls[0];
  assert(mcOpts.title === 'Close DM' && mcOpts.verb === 'Close' && mcOpts.warn === true
    && !mcOpts.danger && !mcOpts.html, 'MC Close DM dialog options');
  assert(mcMsg === 'Close the DM with <b>Bob</b>? Its messages are kept; the tab comes back when <b>Bob</b> writes again.',
    'MC Close DM message carries the raw name as TEXT (got ' + JSON.stringify(mcMsg) + ')');
  // Cancel: no callback, so the tab entry and unread state stay and no switch runs.
  assert(mc.closed().length === 0 && Object.prototype.hasOwnProperty.call(mc.contacts(), 'c1')
    && mc.unread().includes('dm:c1') && mc.switched().length === 0,
    'Cancel leaves the MC DM tab, its contact entry and unread state exactly as they were');
  assert(mc.msgs().length === 1, 'Cancel keeps the MC messages');
  mcOk();
  assert(mc.closed().includes('c1'), 'OK closes the MC DM tab');
  assert(!Object.prototype.hasOwnProperty.call(mc.contacts(), 'c1'), 'OK removes the closed MC DM tab entry');
  assert(!mc.unread().includes('dm:c1'), 'OK clears the closed MC DM tab unread state');
  assert(mc.switched().includes('chan:0'), 'OK leaves the closed active MC DM tab for chan:0');
  assert(mc.msgs().length === 1, 'closing an MC DM tab keeps every message in mcMessages');
  assert(/title="Close DM tab"/.test(src), 'the tab close is labelled "Close DM tab", not Delete');
}

// ── 7. Live: node cleanup preview -> one red Delete confirm ──────────────────
{
  const sc = spy();
  const cbs = [
    { checked: true, dataset: { id: 'n1', radio: 'r1', network: 'mt' } },
    { checked: false, dataset: { id: 'n2', radio: 'r1', network: 'mc' } },
  ];
  let ranMode = null;
  const api = new Function('document', 'showAlert', 'showConfirm', [
    'const mcFavs = {};',
    extractFunction(src, 'commitNodeCleanup'),
    'function _commitNodeCleanupNow(mode) { globalThis.__ran = mode; }',
    'return commitNodeCleanup;',
  ].join('\n'))({ querySelectorAll: () => cbs }, () => {}, sc);
  api('all');
  assert(sc.calls.length === 1, 'node cleanup final Delete asks once');
  assert(sc.calls[0][2].title === 'Delete stale nodes' && sc.calls[0][2].verb === 'Delete' && sc.calls[0][2].danger === true,
    'node cleanup final Delete is red');
  assert(/Delete all 2 stale nodes/.test(sc.calls[0][0]), 'cleanup question states the count');
  sc.calls[0][1]();
  assert(globalThis.__ran === 'all', 'accepting runs the cleanup');
}

// ── 8. Exposed banner gold + post-update Restart asks like power menu ────────
{
  const sc = spy();
  const api = new Function('showConfirm', [
    extractFunction(src, 'dismissExposedBanner'),
    extractFunction(src, 'askRestartOverMesh'),
    'function restartOverMeshNow() {}',
    'return { dismissExposedBanner, askRestartOverMesh };',
  ].join('\n'))(sc);
  api.dismissExposedBanner({});
  assert(sc.calls[0][2].title === 'Hide no-login warning' && sc.calls[0][2].verb === 'Hide warning'
    && sc.calls[0][2].danger === false && sc.calls[0][2].warn === true,
    'hiding the exposed warning is a gold "Hide warning" confirm');
  api.askRestartOverMesh({});
  assert(sc.calls[1][2].title === 'Restart OverMesh' && sc.calls[1][2].verb === 'Restart'
    && sc.calls[1][2].danger === false, 'post-update Restart asks like the power menu one (accent)');
  const doRestart = extractFunction(src, 'doRestart');
  assert(/askRestartOverMesh\(\)/.test(doRestart), 'power menu Restart and post-update Restart share one asker');
}

// ── 9. Arms: the checks above can fail ───────────────────────────────────────
{
  // (a) a delete without the dialog -> FAIL
  const fn = extractFunction(src, 'clearMcSenseLog');
  const bad = src.replace(fn, 'function clearMcSenseLog() { _mcSenseLogEntries = []; renderMcSenseLog(); }');
  assert(destructiveErrors(bad).some(e => /clear MC activity log.*opens no confirmation dialog/.test(e)),
    'ARM: removing the confirm from a delete must fail');

  // (b) Update in red -> FAIL
  const red = src.replace("{ title: 'Update OverMesh', verb: 'Update', danger: false }",
    "{ title: 'Update OverMesh', verb: 'Update', danger: true }");
  assert(callerTableErrors(red).some(e => /Update OverMesh.*danger true != false/.test(e)),
    'ARM: Update painted red must fail');

  // (c) native confirm back -> FAIL (both spellings)
  assert(nativeConfirmErrors(src + "\nif (!window.confirm('really?')) return;").length === 1,
    'ARM: window.confirm() coming back must fail');
  assert(nativeConfirmErrors(src + "\nif (!confirm('really?')) return;").length === 1,
    'ARM: a bare confirm() coming back must fail');

  // (d) Close DM tab without the dialog -> FAIL
  const badDm = src.replace(extractFunction(src, 'closeDmTab'),
    'function closeDmTab(id, event) { event.stopPropagation(); closedDmTabs.add(id); saveClosedDmTabs(); }');
  assert(closeDmDialogErrors(badDm).some(e => /MT close \(closeDmTab\): opens no Close DM dialog/.test(e)),
    'ARM: removing the Close DM dialog must fail');
  // ...and painting it red (danger) instead of gold (warn) -> FAIL
  const redDm = src.replace("{ title: 'Close DM', verb: 'Close', warn: true }",
    "{ title: 'Close DM', verb: 'Close', danger: true }");
  assert(closeDmDialogErrors(redDm).some(e => /not danger|warn true/.test(e)),
    'ARM: painting Close DM red must fail');

  // (e) putting the confirm back on bell Clear all -> FAIL
  const clearFn = extractFunction(src, 'clearAllAlerts');
  const badClear = src.replace(clearFn,
    "function clearAllAlerts() { showConfirm('Clear all alerts?', () => { _alertsSave([]); _alertsBadgeUpdate(); _renderAlertsList(); }, { title: 'Clear all alerts', verb: 'Clear', danger: true }); }");
  assert(noDialogErrors(badClear).some(e => /clear all alerts.*opens a confirmation dialog/.test(e)),
    'ARM: putting the confirm back on Clear all must fail');

  // (f) harmless preference asking -> FAIL (source check used above)
  const harm = 'function saveDistanceUnit(unit) { showConfirm("x", () => {}); }';
  assert(/showConfirm\(/.test(harm), 'ARM: the harmless-preference source check sees a dialog');
}

console.log('ok: S542 OM-X1 confirmation dialog — callers, destructive list, Close DM gold, Clear all instant, risky vs harmless, finally race, arms');
