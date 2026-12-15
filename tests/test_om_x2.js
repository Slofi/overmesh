// S542 round OM-X2 — one save model per section, one feedback per action,
// escape-safe confirmation/notice/toast messages.
//
// What this pins against the REAL files:
//  - showConfirm/showAlert/showToast render message/body as TEXT by default;
//    {html:true} is opt-in and every html caller escapes its interpolations;
//  - a node named <img src=x onerror=alert(1)> through deleteNode's dialog stays
//    literal text and creates no element in a fake DOM;
//  - one save model per Settings/Bot section (Bot instant, MT cleanup instant,
//    MC routing instant, radio config draft+Save, Login split);
//  - every save path produces exactly ONE final feedback (inline status), never
//    also a toast/alert/button label;
//  - setStatus cancels overlapping timers, errors stay red, success clears at 4 s;
//  - btnBusy preserves child markup and restores it; btnFeedback is gone;
//  - Notice modal is never used for a success message and is titled Error/Could not save;
//  - toast warning style exists, one lifetime (8 s), actionable persistent only,
//    titles name what happened;
//  - ARMED: innerHTML back as confirm default FAILS; double feedback FAILS;
//    btnFeedback textContent restore FAILS; unescaped {html:true} FAILS;
//    mixed section model FAILS; Notice success FAILS.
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

function extractFunction(text, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(text);
  assert(m, `${name}() not found`);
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
  } catch (_) { return null; }
}

const flush = () => new Promise(r => setImmediate(r));
const flushAll = async () => { for (let i = 0; i < 6; i++) await flush(); };

// ── Fake DOM with an HTML-vs-text detector ─────────────────────────────────
function decodeHtml(s) {
  return String(s).replace(/&lt;/g, '<').replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
}
function fakeEl(id) {
  const cls = new Set();
  let text = '', html = '', created = 0;
  return {
    id, _created: 0, style: {}, value: '', checked: false, disabled: false, dataset: {},
    classList: {
      add: c => cls.add(c), remove: c => cls.delete(c),
      toggle: (c, on) => { if (on === undefined) cls.has(c) ? cls.delete(c) : cls.add(c); else if (on) cls.add(c); else cls.delete(c); },
      contains: c => cls.has(c),
    },
    get textContent() { return text; },
    set textContent(v) { text = String(v); html = ''; },
    get innerHTML() { return html; },
    set innerHTML(v) {
      const s = String(v);
      const tags = s.match(/<[a-zA-Z][^>]*>/g) || [];
      created += tags.length;
      this._created += tags.length;
      html = s;
      text = decodeHtml(s.replace(/<br\s*\/?>/gi, '\n').replace(/<[^>]+>/g, ''));
    },
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}
function makeDom() {
  const els = new Proxy({}, {
    get(t, p) { if (typeof p !== 'string') return t[p]; return t[p] || (t[p] = fakeEl(p)); },
    set(t, p, v) { t[p] = v; return true; },
  });
  const document = {
    getElementById: id => els[id],
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  return { document, els };
}

// ── 1. Static security checks ──────────────────────────────────────────────
function confirmDefaultErrors(text) {
  const errs = [];
  let fn;
  try { fn = extractFunction(text, 'showConfirm'); } catch (e) { return [e.message]; }
  if (!/if \(options\.html\) msgEl\.innerHTML = text;\s*else msgEl\.textContent = text;/.test(fn)) {
    errs.push('showConfirm must render textContent by default and innerHTML only when options.html is set');
  }
  if (/msgEl\.innerHTML\s*=/.test(fn) && !/if \(options\.html\) msgEl\.innerHTML = text;/.test(fn)) {
    errs.push('showConfirm still assigns innerHTML unconditionally');
  }
  const alertFn = extractFunction(text, 'showAlert');
  if (!/if \(options\.html\) msgEl\.innerHTML = text;\s*else msgEl\.textContent = text;/.test(alertFn)) {
    errs.push('showAlert must render textContent by default and innerHTML only when options.html is set');
  }
  return errs;
}
function toastDefaultErrors(text) {
  const errs = [];
  const fn = extractFunction(text, 'showToast');
  if (!/const bodyHtml = opts\.html \? bodyText : escHtml\(bodyText\);/.test(fn)) {
    errs.push('showToast must escape the body by default and use raw HTML only with opts.html');
  }
  return errs;
}
function htmlConfirmCallerErrors(text) {
  const errs = [];
  const SAFE_VARS = new Set(['opts', 'sel', '_warn']);
  for (const c of showConfirmCalls(text)) {
    const args = splitArgs(c.body);
    let opts = parseStaticOpts(args[args.length - 1] || '');
    let msgExpr = args[0] || '';
    if (args.length === 1 && opts && typeof opts.message === 'string') {
      // object form: message already evaluated in this source shape, skip
      continue;
    }
    if (!opts || !opts.html) continue;
    const interps = [...msgExpr.matchAll(/\$\{([^}]*)\}/g)].map(m => m[1].trim());
    for (const ex of interps) {
      if (/^escHtml\(/.test(ex)) continue;
      if (SAFE_VARS.has(ex)) continue;
      errs.push(`line ${c.line}: {html:true} message interpolates unescaped ${ex}`);
    }
    if (opts.html) {
      // The HTML argument itself must carry markup (otherwise {html:true} is wrong)
      if (!/<[a-z]/i.test(msgExpr) && !/\$\{(opts|sel|_warn)\}/.test(msgExpr)) {
        errs.push(`line ${c.line}: {html:true} caller has no markup`);
      }
    }
  }
  // Interpolations inside the safe builder variables
  const fnMt = extractFunction(text, 'settingsMtClearHistory');
  if (!/escHtml\(name\)/.test(fnMt)) errs.push('settingsMtClearHistory must escape name');
  if (!/escHtml\(ch\)/.test(fnMt) || !/escHtml\(i\)/.test(fnMt)) errs.push('settingsMtClearHistory must escape channel values');
  const fnMc = extractFunction(text, 'settingsMcClearHistory');
  if (!/escHtml\(name\)/.test(fnMc)) errs.push('settingsMcClearHistory must escape name');
  if (!/escHtml\(c\.name\)/.test(fnMc) || !/escHtml\(o\.value\)/.test(fnMc)) errs.push('settingsMcClearHistory must escape channel labels/values');
  const fnDel = extractFunction(text, 'deleteNode');
  if (!/escHtml\(name\)/.test(fnDel)) errs.push('deleteNode must escape the node name');
  if (!/\$\{_warn\}/.test(fnDel) || !/const _warn = _flags\.length/.test(fnDel)) errs.push('deleteNode _warn must stay a static-flags markup suffix');
  const fnDm = extractFunction(text, 'clearMcDmPath');
  if (!/escHtml\(name\)/.test(fnDm)) errs.push('clearMcDmPath must escape the contact name');
  const fnContacts = extractFunction(text, 'settingsMcClearContacts');
  if (!/escHtml\(name\)/.test(fnContacts)) errs.push('settingsMcClearContacts must escape the radio name');
  return errs;
}
function toastHtmlCallerErrors(text) {
  const errs = [];
  for (const fn of ['maybeShowInAppMessage', 'maybeShowInAppNodeSeen', 'maybeShowInAppNodeReturned']) {
    const body = extractFunction(text, fn);
    if (!/\{ html: true \}/.test(body)) errs.push(`${fn} must pass { html: true }`);
  }
  const gf = extractFunction(text, '_checkEntityGeofences');
  if (!/escHtml\(entity\.name/.test(gf) || !/escHtml\(def\.name/.test(gf)) errs.push('geofence toast body must escape names');
  if (!/\{persistent: true, html: true\}/.test(gf)) errs.push('geofence toast must be persistent+html');
  const notif = extractFunction(text, '_msgNotifParts');
  if (!/\$\{escHtml\(who\)\}<br>\$\{escHtml\(body\)\}/.test(notif)) errs.push('_msgNotifParts html must escape sender and body');
  for (const m of text.matchAll(/maybeShowInAppNodeSeen\('[^']*',\s*([^\n]*)/g)) {
    if (!/\$\{escHtml\(/.test(m[1])) errs.push('NodeSeen call site must escape its name: ' + m[1].trim());
  }
  for (const m of text.matchAll(/maybeShowInAppNodeReturned\('[^']*',\s*([^\n]*)/g)) {
    if (!/\$\{escHtml\(/.test(m[1])) errs.push('NodeReturned call site must escape its name: ' + m[1].trim());
  }
  return errs;
}

assert(confirmDefaultErrors(src).length === 0, 'confirm default text: ' + confirmDefaultErrors(src).join('; '));
assert(toastDefaultErrors(src).length === 0, 'toast default text: ' + toastDefaultErrors(src).join('; '));
assert(htmlConfirmCallerErrors(src).length === 0, 'html confirm callers: ' + htmlConfirmCallerErrors(src).join('; '));
assert(toastHtmlCallerErrors(src).length === 0, 'html toast callers: ' + toastHtmlCallerErrors(src).join('; '));
console.log('ok: dialogs/toasts render text by default; every {html:true} caller escapes its interpolations');

// ── 2. Live fake-DOM test: evil node name through deleteNode ───────────────
{
  const { document, els } = makeDom();
  const showConfirm = new Function('document', [
    extractFunction(src, 'showConfirm'),
    'return showConfirm;',
  ].join('\n'))(document);
  const deleteNode = new Function(
    'showConfirm', 'escHtml', 'allNodes', 'renderLive', 'updateMapMarkers',
    'loadHistory', 'fetch', 'BASE_PATH', 'console', 'document', 'leafletMap', 'senseMarkers',
    [
      extractFunction(src, 'deleteNode'),
      'return deleteNode;',
    ].join('\n')
  )(showConfirm, s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
    [], () => {}, () => {}, () => {}, () => Promise.resolve({ ok: true }), '', console, document, null, {});

  const evil = '<img src=x onerror=alert(1)>';
  deleteNode('n1', evil, 'r1');
  const msgEl = els['confirm-msg'];
  const want = `Delete "${evil}" from the device and OverMesh history?`;
  assert(msgEl.textContent === want, `deleteNode dialog text must contain the literal node name; got ${JSON.stringify(msgEl.textContent)}`);
  assert(msgEl._created === 0, 'node name must create no element in the fake DOM');
  assert(!/<img/i.test(msgEl.innerHTML), 'renderable HTML must never contain the raw img tag');

  // Flags add their own safe markup, still no raw user tag
  deleteNode('n1', evil, 'r1');
  const withFlags = new Function('document', [extractFunction(src, 'showConfirm'), 'return showConfirm;'].join('\n'))(document);
  // (separate call with flagged node)
  const allNodes = [{ id: 'n1', radio_id: 'r1', is_favorite: true, is_ignored: true }];
  const deleteFlagged = new Function(
    'showConfirm', 'escHtml', 'allNodes', 'renderLive', 'updateMapMarkers',
    'loadHistory', 'fetch', 'BASE_PATH', 'console', 'document', 'leafletMap', 'senseMarkers',
    [extractFunction(src, 'deleteNode'), 'return deleteNode;'].join('\n')
  )(withFlags, s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
    allNodes, () => {}, () => {}, () => {}, () => Promise.resolve({ ok: true }), '', console, document, null, {});
  deleteFlagged('n1', evil, 'r1');
  assert(!/<img/i.test(els['confirm-msg'].innerHTML), 'flagged node name still escaped in html:true dialog');

  // Default showConfirm (no html) must not touch innerHTML at all
  const { document: d2, els: e2 } = makeDom();
  const sc = new Function('document', [extractFunction(src, 'showConfirm'), 'return showConfirm;'].join('\n'))(d2);
  sc(evil, () => {}, { title: 'Echo', verb: 'Run', danger: false });
  assert(e2['confirm-msg'].textContent === evil, 'default showConfirm shows the raw message as literal text');
  assert(e2['confirm-msg']._created === 0 && e2['confirm-msg'].innerHTML === '', 'default showConfirm must not write innerHTML');
  console.log('ok: evil node name stays literal text through deleteNode and default showConfirm');
}

// ── 3. Save models: one model per Settings/Bot section ─────────────────────
function blockAfter(text, needle, endNeedle) {
  const i = text.indexOf(needle);
  assert(i >= 0, `marker not found: ${needle}`);
  const j = endNeedle ? text.indexOf(endNeedle, i + needle.length) : text.length;
  return text.slice(i, j > i ? j : text.length);
}
function stGroupBlock(text, key) {
  const re = new RegExp(`<details class="st-group" data-key="${key}"[\\s\\S]*?<\\/details>`);
  const m = text.match(re);
  assert(m, `settings group ${key} not found`);
  return m[0];
}
function mixedSectionErrors(text) {
  const errs = [];
  const bot = blockAfter(text, 'id="bot-view-settings"', '<!-- ── TOC Log panel');
  if (/<button[^>]*onclick="saveBotConfig\(\)"[^>]*>\s*Save\s*<\/button>/.test(bot)) {
    errs.push('Bot still has a Save button for a field that now auto-saves');
  }
  if (!/id="bot-label"[^>]*onchange="saveBotConfig\(\)"/.test(bot)) errs.push('Bot label must save on change');
  if (!/id="motd-message"[^>]*onchange="saveBotConfig\(\)"/.test(bot)) errs.push('Bot MOTD message must save on change');
  if (!/id="bot-save-status"/.test(bot)) errs.push('Bot needs one Saved status element');
  const mtMaint = stGroupBlock(text, 'mt-maintenance');
  if (/Save cleanup/.test(mtMaint)) errs.push('MT cleanup must not keep a Save button beside its instant switch');
  if (!/id="mt-cleanup-enabled"[^>]*onchange="saveMtCleanup/.test(mtMaint)) errs.push('MT cleanup switch must auto-save');
  if (!/id="mt-cleanup-days"[^>]*onchange="saveMtCleanup/.test(mtMaint)) errs.push('MT cleanup days must auto-save');
  const routing = stGroupBlock(text, 'mc-routing');
  if (/Save path size/.test(routing)) errs.push('MC routing must not keep a Save button beside its instant switches');
  if (!/id="mc-path-hash-mode"[^>]*onchange="saveMcPathHashMode/.test(routing)) errs.push('MC path hash select must auto-save');
  if (!/id="mc-force-flood"[^>]*onchange="saveMcForceFlood/.test(routing)) errs.push('MC force flood must auto-save');

  // Generic: no <details> group may mix an auto-saving control with a Save button
  const DRAFT_SAVE = /^(saveNode[A-Za-z]*|saveMc[A-Za-z]*|saveMt[A-Za-z]*|saveAuthCredentials|saveThunderforestKey|saveMapTilerKey|saveCartoKey|saveStadiaKey|saveOmManualPosition)$/;
  const AUTO = /on(?:change|input)="(save[A-Za-z0-9_]+|settingsSet[A-Za-z0-9_]+|setAutoCacheTiles|setRcAutoCollect)\(/;
  const groups = [...text.matchAll(/<details class="st-group" data-key="([^"]+)"[\s\S]*?<\/details>/g)];
  for (const g of groups) {
    const key = g[1], block = g[0];
    const autos = [...block.matchAll(/on(?:change|input)="([A-Za-z0-9_]+)\(/g)]
      .map(m => m[1]).filter(fn => AUTO.test(`onchange="${fn}(`));
    const draftBtns = [...block.matchAll(/<button[^>]*onclick="([A-Za-z0-9_]+)\([^"]*"[^>]*>([^<]*)<\/button>/g)]
      .filter(m => DRAFT_SAVE.test(m[1]) && /^Save\b/.test(m[2].trim()));
    if (autos.length && draftBtns.length) {
      errs.push(`settings group ${key} mixes instant save (${autos.join(',')}) with Save button (${draftBtns.map(m => m[1]).join(',')})`);
    }
  }
  // Radio-config sections stay draft + Save
  for (const [key, fn] of [['mt-lora', 'saveNodeLora'], ['mt-connectivity', 'saveNodeNetwork'], ['mc-radio', 'saveMcRadioParams']]) {
    const b = stGroupBlock(text, key);
    if (!new RegExp(`onclick="${fn}\\(this\\)"`).test(b)) errs.push(`${key} must stay draft + Save (${fn})`);
  }
  if (!/onclick="saveMcTxPower\(this\)"/.test(stGroupBlock(text, 'mc-radio'))) errs.push('mc-radio keeps Save TX power');
  // Login switch is its own group; credentials are a separate draft group
  const login = stGroupBlock(text, 'app-auth');
  if (/Save credentials/.test(login)) errs.push('Login switch group must not mix in the credentials Save button');
  const creds = stGroupBlock(text, 'app-auth-credentials');
  if (!/Save credentials/.test(creds)) errs.push('Login credentials group must own the Save credentials button');
  if (/onchange="saveAuth/.test(creds)) errs.push('Login credentials group must not auto-save');
  return errs;
}
assert(mixedSectionErrors(tpl).length === 0, 'section save models: ' + mixedSectionErrors(tpl).join('; '));
assert(/Save radio/.test(stGroupBlock(tpl, 'mc-radio')), 'MC radio remains draft + Save');
console.log('ok: one save model per section (Bot/cleanup/routing instant, radio draft+Save, Login split)');

// ── 4. One feedback per save path, live with fake DOM ──────────────────────
function makeFeedbackSpy() {
  const status = [], toasts = [], alerts = [];
  const setStatus = (el, state, msg) => { if (!el) return; status.push({ state, msg }); };
  const showToast = (t, b, ty, tag) => toasts.push({ t, b, ty, tag });
  const showAlert = (m, o) => alerts.push({ m, o });
  const finalCount = () => status.filter(s => s.state !== 'saving' && s.state !== 'muted').length;
  return { status, toasts, alerts, setStatus, showToast, showAlert, finalCount };
}

(async () => {
  // saveBotConfig: one status, no toast/alert, button untouched
  {
    const { document, els } = makeDom();
    els['bot-enable'].checked = true;
    els['bot-label'].value = 'OM Bot';
    els['relay-broadcast-ch'].value = '0';
    els['motd-enable'].checked = true;
    els['motd-interval'].value = '4';
    els['motd-fixed-time'].value = '08:00';
    els['motd-message'].value = 'hi';
    const fb = makeFeedbackSpy();
    let fetches = 0;
    const api = new Function('document', 'fetch', 'BASE_PATH', 'setStatus', 'showToast', 'showAlert', '_botRadioId', 'renderBotStatus',
      [
        'let _botSaveSeq = 0;',
        'let botConfig = {enabled:false, bot_label:"OM", commands:{relay:{}}, motd:{enabled:false, mode:"interval", interval_hours:4, fixed_time:"08:00", message:"", channels:[]}};',
        'document.querySelectorAll = () => [];',
        extractFunction(src, 'saveBotConfig'),
        'return { run: saveBotConfig, cfg: () => botConfig };',
      ].join('\n')
    )(document, () => { fetches++; return Promise.resolve({ ok: true, json: async () => ({ ok: true }) }); }, '',
      fb.setStatus, fb.showToast, fb.showAlert, () => 'mt1', () => {});
    api.run();
    await flushAll();
    assert(fetches === 1, 'saveBotConfig must POST once');
    assert(fb.finalCount() === 1 && fb.toasts.length === 0 && fb.alerts.length === 0,
      `saveBotConfig must emit exactly one final feedback; got status=${JSON.stringify(fb.status)} toasts=${fb.toasts.length} alerts=${fb.alerts.length}`);
    assert(fb.status.some(s => s.state === 'ok' && s.msg === 'Saved.'), 'Bot success says "Saved."');
    assert(api.cfg().bot_label === 'OM Bot' && api.cfg().motd.message === 'hi', 'Bot label/MOTD are part of the same instant save');
  }

  // testMotd: busy while in flight, one result, child markup restored
  {
    const { document, els } = makeDom();
    const fb = makeFeedbackSpy();
    let resolveFetch;
    const pending = new Promise(r => { resolveFetch = r; });
    const btn = fakeEl('motd-test-btn');
    btn.innerHTML = '<span class="i">▶</span><span class="l">Test now</span>';
    const originalHtml = btn.innerHTML;
    const api = new Function('document', 'fetch', 'BASE_PATH', 'setStatus', 'showToast', 'showAlert', 'btnBusy', '_botRadioId',
      [extractFunction(src, 'testMotd'), 'return testMotd;'].join('\n')
    )(document, () => pending, '', fb.setStatus, fb.showToast, fb.showAlert,
      new Function('escHtml', [extractFunction(src, 'btnBusy'), 'return btnBusy;'].join('\n'))(s => String(s)),
      () => 'mt1');
    api(btn);
    assert(btn.disabled === true, 'Test MOTD disables its initiating button while in flight');
    resolveFetch({ ok: true, json: async () => ({ ok: true }) });
    await flushAll();
    assert(btn.disabled === false && btn.innerHTML === originalHtml, 'btnBusy restores the Test button child markup');
    assert(fb.finalCount() === 1 && fb.toasts.length === 0 && fb.alerts.length === 0,
      `testMotd must emit exactly one final feedback; got ${JSON.stringify(fb.status)} toasts=${fb.toasts.length}`);
    assert(fb.status.some(s => s.msg === 'MOTD sent.'), 'testMotd success wording');
  }

  // saveMtCleanup: one status, no toast/alert/button feedback
  {
    const { document, els } = makeDom();
    els['mt-cleanup-enabled'].checked = true;
    els['mt-cleanup-days'].value = '14';
    const fb = makeFeedbackSpy();
    const api = new Function('document', 'fetch', 'BASE_PATH', 'setStatus', 'showToast', 'showAlert',
      ['let _selectedNodeId = "mt1";', extractFunction(src, 'saveMtCleanup'), 'return saveMtCleanup;'].join('\n')
    )(document, () => Promise.resolve({ ok: true, json: async () => ({ ok: true, auto_cleanup: true, auto_cleanup_days: 14 }) }), '',
      fb.setStatus, fb.showToast, fb.showAlert);
    api(null);
    await flushAll();
    assert(fb.finalCount() === 1 && fb.toasts.length === 0 && fb.alerts.length === 0,
      `saveMtCleanup must emit one final feedback; got ${JSON.stringify(fb.status)} toasts=${fb.toasts.length}`);
    assert(fb.status.some(s => s.state === 'ok' && /^Saved\./.test(s.msg)), 'MT cleanup success starts with "Saved."');
  }

  // saveDistanceUnit through _postAppSettings: one status
  {
    const { document } = makeDom();
    const fb = makeFeedbackSpy();
    const api = new Function('document', 'fetch', 'BASE_PATH', 'setStatus', 'showToast', 'showAlert', '_setDistanceUnit',
      [
        'let _appSettings = {};',
        extractFunction(src, '_postAppSettings'),
        extractFunction(src, 'saveDistanceUnit'),
        'return saveDistanceUnit;',
      ].join('\n')
    )(document, () => Promise.resolve({ ok: true, json: async () => ({}) }), '', fb.setStatus, fb.showToast, fb.showAlert, () => {});
    api('mi');
    await flushAll();
    assert(fb.finalCount() === 1 && fb.toasts.length === 0 && fb.alerts.length === 0,
      `saveDistanceUnit must emit one final feedback; got ${JSON.stringify(fb.status)} toasts=${fb.toasts.length}`);
    assert(fb.status.some(s => s.state === 'ok' && s.msg === 'Saved.'), 'preference save says "Saved."');
  }

  // saveNodeOwner (draft+Save radio config): one status, no button feedback
  {
    const { document, els } = makeDom();
    els['node-cfg-long-name'].value = 'Node'; els['node-cfg-long-name'].placeholder = 'Node';
    els['node-cfg-short-name'].value = 'ND'; els['node-cfg-short-name'].placeholder = 'ND';
    const fb = makeFeedbackSpy();
    const api = new Function('document', 'fetch', 'BASE_PATH', 'setStatus', 'showToast', 'showAlert', 'nodeCfgStatus', 'console',
      ['let _selectedNodeId = "r1";', extractFunction(src, 'saveNodeOwner'), 'return saveNodeOwner;'].join('\n')
    )(document, () => Promise.resolve({ ok: true, status: 200, json: async () => ({}) }), '',
      fb.setStatus, fb.showToast, fb.showAlert,
      (key, msg, ok) => fb.setStatus(els[`node-cfg-${key}-status`], ok && /^(Saving|Removing|Deleting)/.test(msg) ? 'saving' : (ok ? 'ok' : 'error'), msg), console);
    const btn = fakeEl('btn'); btn.innerHTML = '<span class="ic">💾</span><span>Save names</span>';
    const before = btn.innerHTML;
    api(btn);
    await flushAll();
    assert(fb.finalCount() === 1 && fb.toasts.length === 0 && fb.alerts.length === 0,
      `saveNodeOwner must emit one final feedback; got ${JSON.stringify(fb.status)} toasts=${fb.toasts.length}`);
    assert(btn.innerHTML === before, 'saveNodeOwner never rewrites the button label (no btnFeedback)');
  }

  // saveMcPathHashMode (now instant): one status
  {
    const { document, els } = makeDom();
    els['mc-path-hash-mode'].value = '2';
    const fb = makeFeedbackSpy();
    const api = new Function('document', 'fetch', 'BASE_PATH', 'setStatus', 'showToast', 'showAlert', 'loadMcSettingsNodes', '_mcPathHashModeLabel', 'mcLastStatus', 'mcSettingsRadioId', 'activeMcRadioId',
      [extractFunction(src, 'saveMcPathHashMode'), 'return saveMcPathHashMode;'].join('\n')
    )(document, () => Promise.resolve({ ok: true, json: async () => ({ ok: true, applied: 2 }) }), '',
      fb.setStatus, fb.showToast, fb.showAlert, () => {}, () => '2B/hop', {}, 'r1', 'r1');
    api();
    await flushAll();
    assert(fb.finalCount() === 1 && fb.toasts.length === 0 && fb.alerts.length === 0,
      `saveMcPathHashMode must emit one final feedback; got ${JSON.stringify(fb.status)} toasts=${fb.toasts.length}`);
    assert(fb.status.some(s => s.state === 'ok' && s.msg === 'Saved 2B/hop.'), 'path hash success wording');
  }

  // saveMcTxPower (draft+Save, asks per X1): one status after OK
  {
    const { document, els } = makeDom();
    els['mc-tx-power'].value = '14';
    const fb = makeFeedbackSpy();
    const api = new Function('document', 'mcLastStatus', 'showConfirm', 'fetch', 'BASE_PATH', 'setStatus', 'showToast', 'showAlert', 'mcSettingsRadioId', 'activeMcRadioId',
      [extractFunction(src, 'saveMcTxPower'), 'return saveMcTxPower;'].join('\n')
    )(document, { r1: { name: 'Radio 1', tx_power: 20 } },
      (m, ok) => ok(), () => Promise.resolve({ ok: true, json: async () => ({ ok: true }) }), '',
      fb.setStatus, fb.showToast, fb.showAlert, 'r1', 'r1');
    api({});
    await flushAll();
    assert(fb.finalCount() === 1 && fb.toasts.length === 0 && fb.alerts.length === 0,
      `saveMcTxPower must emit one final feedback; got ${JSON.stringify(fb.status)} toasts=${fb.toasts.length}`);
    assert(fb.status.some(s => s.state === 'ok' && s.msg === 'Saved.'), 'MC TX power success says "Saved."');
  }

  // Error path: one red status, stays (no toast/alert)
  {
    const { document, els } = makeDom();
    els['mt-cleanup-enabled'].checked = true;
    const fb = makeFeedbackSpy();
    const timers = [];
    const api = new Function('document', 'fetch', 'BASE_PATH', 'setStatus', 'showToast', 'showAlert',
      ['let _selectedNodeId = "mt1";', extractFunction(src, 'saveMtCleanup'), 'return saveMtCleanup;'].join('\n')
    )(document, () => Promise.resolve({ ok: true, json: async () => ({ error: 'Radio offline' }) }), '',
      fb.setStatus, fb.showToast, fb.showAlert);
    api(null);
    await flushAll();
    assert(fb.finalCount() === 1 && fb.status.some(s => s.state === 'error' && s.msg === 'Radio offline'),
      'failed save yields exactly one red error status');
    assert(fb.toasts.length === 0 && fb.alerts.length === 0, 'save failure stays inline, no toast/alert');
  }
  console.log('ok: every save path emits exactly one final feedback (no duplicate btnFeedback/toast/alert)');

  // ── 5. setStatus timer behaviour ─────────────────────────────────────────
  {
    let nextId = 1;
    const timers = new Map();
    const cleared = [];
    const fakeSetTimeout = (fn, ms) => { const id = nextId++; timers.set(id, { fn, ms }); return id; };
    const fakeClearTimeout = id => { cleared.push(id); timers.delete(id); };
    const setStatus = new Function('setTimeout', 'clearTimeout', [
      'const _statusTimers = new WeakMap();',
      extractFunction(src, 'setStatus'),
      'return setStatus;',
    ].join('\n'))(fakeSetTimeout, fakeClearTimeout);
    const el = { textContent: '', style: {} };
    setStatus(el, 'ok', 'A');
    assert(timers.size === 1 && [...timers.values()][0].ms === 4000, 'success status clears after 4 s');
    const firstId = [...timers.keys()][0];
    setStatus(el, 'ok', 'B');
    assert(cleared.includes(firstId), 'a new status cancels the previous timer (I60)');
    assert(timers.size === 1, 'only one timer per element');
    setStatus(el, 'error', 'Boom');
    assert(timers.size === 0, 'errors stay until the next action (no clear timer)');
    assert(el.style.color === 'var(--red)', 'error status is red');
    setStatus(el, 'ok', 'Saved.');
    assert(el.style.color === 'var(--accent)', 'success status is accent');
  }
  console.log('ok: setStatus has one timer per element, 4 s success, errors persist red');

  // ── 6. btnBusy keeps child markup; btnFeedback gone ──────────────────────
  {
    const btnBusy = new Function('escHtml', [extractFunction(src, 'btnBusy'), 'return btnBusy;'].join('\n'))
      (s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'));
    const mkBtn = () => {
      const cls = new Set();
      let html = '<span class="ic">💾</span><span class="lbl">Save</span>';
      let childNodes = 2;
      return {
        disabled: false,
        classList: { add: c => cls.add(c), remove: c => cls.delete(c), contains: c => cls.has(c) },
        attrs: {},
        setAttribute(k, v) { this.attrs[k] = v; },
        removeAttribute(k) { delete this.attrs[k]; },
        get innerHTML() { return html; },
        set innerHTML(v) {
          html = String(v);
          childNodes = /<[a-z]/i.test(html) ? (html.match(/<[a-z][^>]*>/gi) || []).length : 0;
        },
        childCount: () => childNodes,
        markup: () => html,
      };
    };
    const b1 = mkBtn();
    const keep = btnBusy(b1);
    assert(b1.disabled === true && b1.childCount() === 2, 'btnBusy(btn) disables without touching child nodes');
    keep();
    assert(b1.disabled === false && b1.childCount() === 2, 'btnBusy restores disabled state, child nodes intact');
    const b2 = mkBtn();
    const orig = b2.innerHTML;
    const end = btnBusy(b2, 'Saving…');
    assert(b2.disabled === true && b2.innerHTML === 'Saving…', 'btnBusy(label) shows the busy label');
    end();
    assert(b2.disabled === false && b2.innerHTML === orig && b2.childCount() === 2,
      'btnBusy restores the original child markup, not a flat text label (I42)');
    assert(!/function\s+btnFeedback\b/.test(src), 'btnFeedback helper must be gone');
    if (/btnFeedback|const orig = btn\.textContent[\s\S]{0,120}btn\.textContent = orig/.test(src)) {
      assert(false, 'btnFeedback/textContent restore pattern is still in app.js');
    }
  }
  console.log('ok: btnBusy keeps and restores child markup; btnFeedback textContent restore is gone');

  // ── 7. Notice modal is never success; title + default text ────────────────
  function noticeSuccessErrors(text) {
    const errs = [];
    const re = /showAlert\(([^;]*?)\)/g;
    let m;
    while ((m = re.exec(text))) {
      const arg = m[1];
      if (/\b(cleared|successfully|success|saved|done)\b/i.test(arg) && !/\b(error|failed|could not|not |invalid|required|nothing)\b/i.test(arg)) {
        errs.push('showAlert used for a success message: ' + arg.slice(0, 80).replace(/\s+/g, ' '));
      }
    }
    const alertFn = extractFunction(text, 'showAlert');
    if (!/options\.title \|\| 'Error'/.test(alertFn)) errs.push('showAlert default title must be Error');
    if (/showAlert\(`Contacts cleared/.test(text)) errs.push('Contacts cleared must not use the Notice modal');
    if (!/showToast\('Contacts cleared'/.test(text)) errs.push('Contacts cleared must use one toast');
    return errs;
  }
  assert(noticeSuccessErrors(src).length === 0, 'notice success scan: ' + noticeSuccessErrors(src).join('; '));
  assert(/id="alert-title"/.test(tpl), 'Notice modal title must have an id showAlert can set');
  console.log('ok: Notice modal titled Error/Could not save, never used for success (Contacts cleared -> toast)');

  // ── 8. Toast style, lifetime, titles; status wording ─────────────────────
  assert(/\.toast\.toast-warning\s*\{[^}]*border-left-color:\s*var\(--yellow\)/.test(css),
    'missing .toast-warning style (I57)');
  const toastFn = extractFunction(src, 'showToast');
  assert(/setTimeout\(removeToast, 8000\)/.test(toastFn), 'one toast lifetime of 8 s');
  assert((src.match(/showToast\([^\n]*persistent:\s*true/g) || []).length === 1,
    'only the actionable geofence toast may be persistent (I57/R7)');
  assert(/showToast\(title, body, 'node-return', `geofence-[\s\S]{0,120}persistent: true/.test(src),
    'the persistent toast is the geofence one');
  for (const oldTitle of ["'TOC Log'", "'Remote Collector'", "'Passive Intel'", "'Node cleanup'", "'Signal Heatmap'", "'MT route'"]) {
    assert(!new RegExp(`showToast\\(${oldTitle}`).test(src), `toast title still a section name: ${oldTitle}`);
  }
  for (const title of ['Contacts cleared', 'Cleanup complete', 'Log imported', 'Import failed', 'Contact removed', 'Command sent', 'MOTD sent.']) {
    assert(src.includes(title), `expected action toast/status wording: ${title}`);
  }
  // Convention: no ✓/✗ prefixes on feedback; message-delivery ticks are single glyphs only
  assert(!/'✓ [A-Za-z]|'✗ [A-Za-z]/.test(src), 'no mixed ✓/✗ prefixes on feedback');
  assert(!/btnFeedback/.test(src), 'no btnFeedback left');
  assert(/'Saved\.'/.test(src) && !/'Saved!'/.test(src), 'success wording is "Saved."');
  console.log('ok: toast warning style, 8 s lifetime, action titles, wording (no ✓/✗ prefixes)');

  // ── 9. ARMS: the checks above can fail ────────────────────────────────────
  {
    // (a) innerHTML back as the showConfirm default -> FAIL
    const badDefault = src.replace('else msgEl.textContent = text;', 'else msgEl.innerHTML = text;');
    assert(badDefault !== src, 'ARM setup: default text line not found');
    assert(confirmDefaultErrors(badDefault).length > 0, 'ARM: innerHTML default in showConfirm must fail');

    // (b) toast body raw again -> FAIL
    const badToast = src.replace('const bodyHtml = opts.html ? bodyText : escHtml(bodyText);', 'const bodyHtml = bodyText;');
    assert(badToast !== src, 'ARM setup: toast default line not found');
    assert(toastDefaultErrors(badToast).length > 0, 'ARM: raw toast body must fail');

    // (c) unescaped interpolation in a {html:true} caller -> FAIL
    const badCaller = src.replace('showConfirm(`Delete "${escHtml(name)}" from the device and OverMesh history?${_warn}`',
      'showConfirm(`Delete "${name}" from the device and OverMesh history?${_warn}`');
    assert(badCaller !== src, 'ARM setup: deleteNode message not found');
    assert(htmlConfirmCallerErrors(badCaller).some(e => /unescaped/.test(e)),
      'ARM: unescaped node name in html:true must fail');

    // (d) mixed section model (Bot Save button back) -> FAIL
    const badTpl = tpl.replace('<div id="bot-save-status" class="st-status" role="status" aria-live="polite"></div>',
      '<div id="bot-save-status" class="st-status" role="status" aria-live="polite"></div><button onclick="saveBotConfig()">Save</button>');
    assert(mixedSectionErrors(badTpl).some(e => /Bot still has a Save button/.test(e)),
      'ARM: a Save button beside auto-save fields must fail');

    // (e) double feedback back -> FAIL (run the real Bot path with a toast added)
    const { document, els } = makeDom();
    els['bot-enable'].checked = true; els['bot-label'].value = 'OM Bot';
    els['relay-broadcast-ch'].value = '0'; els['motd-enable'].checked = true;
    els['motd-interval'].value = '4'; els['motd-fixed-time'].value = '08:00'; els['motd-message'].value = 'hi';
    const fb = makeFeedbackSpy();
    const mutatedFn = extractFunction(src, 'saveBotConfig').replace(
      "setStatus(statusEl, 'ok', 'Saved.');",
      "setStatus(statusEl, 'ok', 'Saved.'); showToast('Bot', 'Saved.');");
    const api = new Function('document', 'fetch', 'BASE_PATH', 'setStatus', 'showToast', 'showAlert', '_botRadioId', 'renderBotStatus',
      [
        'let _botSaveSeq = 0;',
        'let botConfig = {enabled:false, bot_label:"OM", commands:{relay:{}}, motd:{enabled:false, mode:"interval", interval_hours:4, fixed_time:"08:00", message:"", channels:[]}};',
        'document.querySelectorAll = () => [];',
        mutatedFn,
        'return saveBotConfig;',
      ].join('\n')
    )(document, () => Promise.resolve({ ok: true, json: async () => ({ ok: true }) }), '',
      fb.setStatus, fb.showToast, fb.showAlert, () => 'mt1', () => {});
    api();
    await flushAll();
    const total = fb.finalCount() + fb.toasts.length + fb.alerts.length;
    assert(total > 1, 'ARM: status + toast for one action must be counted as a double feedback');

    // (f) btnFeedback textContent restore back -> FAIL
    const badRestore = src.replace('function btnBusy(', 'function btnFeedback(btn, label) { const orig = btn.textContent; btn.textContent = label; setTimeout(() => { btn.textContent = orig; }, 1500); }\n  function btnBusy(');
    assert(/const orig = btn\.textContent[\s\S]{0,120}btn\.textContent = orig/.test(badRestore),
      'ARM: btnFeedback textContent restore must be detected');

    // (g) Notice modal for success back -> FAIL
    const badNotice = src.replace("showToast('Contacts cleared',", "showAlert('Contacts cleared',");
    assert(noticeSuccessErrors(badNotice).some(e => /Notice modal|Contacts cleared/.test(e)),
      'ARM: Notice modal used for success must fail');
  }
  console.log('ok: ARMS — innerHTML default, raw toast, unescaped html, mixed section, double feedback, btnFeedback restore, Notice success all FAIL as required');
  console.log('ok: S542 OM-X2 UI unification (security, save models, feedback, toasts, wording, arms)');
})().catch(e => { console.error('FAIL: ' + (e && e.stack || e)); process.exit(1); });
