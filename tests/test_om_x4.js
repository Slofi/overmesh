// S542 round OM-X4 — touch, keyboard and visual consistency (part 4 of 4).
//
// What this pins against the REAL files:
//  - touch (@media (pointer: coarse)): hover-only message/tab actions become
//    always visible, row icons get readable contrast, every listed control has
//    a >= 44 px hit area computed from the CSS, and the colour picker fits a
//    320 px phone (grid + 44 px swatches); desktop (pointer: fine) is untouched;
//  - keyboard/a11y: clickable div/span/td/th controls are either real <button>s
//    or carry role="button" + tabindex="0" with a key handler; ONE global
//    :focus-visible ring; ONE disabled style (and no inline disabled override);
//    Enter submits a dialog ONLY from an input opted in with data-enter-submit
//    (named button target), never from search/secondary fields or a textarea;
//  - one look per state: one active/selected treatment for tabs/pills/toolbar
//    buttons; visibility pills (Nodes/History/Map) are "MT | MC" with the
//    network-pill classes like Sense (no eye, no "Show"), aria-pressed follows
//    the state and each toggles on its own (both on/off possible); one primary
//    button style; one verb map used by THE dialog callers; one icon per action
//    (refresh/edit/delete/close) and aria-label on every icon-only control;
//  - ARMED: a hover-only action without its coarse rule FAILS; a clickable div
//    without role FAILS; a < 44 px coarse target FAILS; a second focus outline
//    FAILS; dialog callers bypassing the verb map FAIL; eye/"Show MT" back on a
//    visibility pill FAILS; exclusive visibility pills FAIL.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');
const css = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
}

// ── helpers ──────────────────────────────────────────────────────────────────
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

function countOccurrences(text, needle) {
  if (!needle) return 0;
  return text.split(needle).length - 1;
}

function decodeEntities(s) {
  return String(s)
    .replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (_, d) => String.fromCodePoint(Number(d)))
    .replace(/&times;/g, '×').replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>');
}

// ── CSS parser (rules + media blocks, no nesting beyond @media) ──────────────
function stripCssComments(s) {
  return s.replace(/\/\*[\s\S]*?\*\//g, '');
}
function parseCss(cssText, media = null) {
  const rules = [];
  let i = 0;
  while (i < cssText.length) {
    while (i < cssText.length && /\s/.test(cssText[i])) i++;
    if (i >= cssText.length) break;
    let j = i, q = null, esc = false;
    while (j < cssText.length) {
      const c = cssText[j];
      if (q) {
        if (esc) esc = false;
        else if (c === '\\') esc = true;
        else if (c === q) q = null;
        j++;
        continue;
      }
      if (c === '"' || c === "'") { q = c; j++; continue; }
      if (c === '{' || c === ';') break;
      j++;
    }
    if (j >= cssText.length) break;
    if (cssText[j] === ';') { i = j + 1; continue; }
    const prelude = cssText.slice(i, j).trim();
    let depth = 1, k = j + 1;
    while (k < cssText.length && depth > 0) {
      if (cssText[k] === '{') depth++;
      else if (cssText[k] === '}') depth--;
      k++;
    }
    const body = cssText.slice(j + 1, k - 1);
    i = k;
    if (prelude.startsWith('@media')) {
      rules.push(...parseCss(body, prelude));
    } else if (!prelude.startsWith('@')) {
      rules.push({ selector: prelude, body, media });
    }
  }
  return rules;
}
function sels(rule) {
  return rule.selector.split(',').map(s => s.trim()).filter(Boolean);
}
function decls(body) {
  const out = {};
  for (const part of body.split(';')) {
    const at = part.indexOf(':');
    if (at < 0) continue;
    out[part.slice(0, at).trim().toLowerCase()] = part.slice(at + 1).trim();
  }
  return out;
}
function px(val) {
  const m = /(-?\d+(?:\.\d+)?)px/.exec(String(val || ''));
  return m ? Number(m[1]) : null;
}

const rules = parseCss(stripCssComments(css));
const coarseRules = rules.filter(r => r.media && /pointer\s*:\s*coarse/.test(r.media));

// ── 1. Touch targets, hover-only, colour picker (R9, I29-I30, I54) ───────────
const TOUCH_TARGETS = [
  'button', '.btn', '.act-btn', '.map-popup-btn', '.overlay-tool-btn', '.overlay-mini-btn',
  '.search-clear', '.star', '.delete-btn', '.ignore-btn', '.unignore-btn', '.msg-reply-btn',
  '.dm-tab-close', '.mc-route-badge', '.mt-route-badge', '.cpicker-sw', '.cpicker-recent-sw',
  '.cpicker-hbtn', '.cpicker-mbtn', '#cpicker-plus', '.emoji-btn', '.emoji-cat-tab', '.emoji-item',
  '.map-locate-btn', '.map-layer-opt', '.mp-item', '.leaflet-control-zoom-in',
  '.leaflet-control-zoom-out', '.surface-close', '.modal-close', '.hop-pop-close',
  '.map-dm-close', '.toast-close', '.menu-close', '.zoom-step-btn', '.log-sop-action', '.st-swatch',
];

function effectiveHit(target, coarse) {
  let w = 0, h = 0, found = false;
  for (const r of coarse) {
    if (!sels(r).includes(target)) continue;
    found = true;
    const d = decls(r.body);
    const cw = px(d['min-width']) ?? px(d['width']);
    const ch = px(d['min-height']) ?? px(d['height']);
    if (cw != null) w = Math.max(w, cw);
    if (ch != null) h = Math.max(h, ch);
  }
  return { found, w, h };
}
function touchTargetErrors(cssText) {
  const parsed = parseCss(stripCssComments(cssText));
  const coarse = parsed.filter(r => r.media && /pointer\s*:\s*coarse/.test(r.media));
  const errs = [];
  for (const t of TOUCH_TARGETS) {
    const hit = effectiveHit(t, coarse);
    if (!hit.found) { errs.push(`${t}: no @media (pointer: coarse) rule`); continue; }
    if (hit.w < 44 || hit.h < 44) errs.push(`${t}: coarse hit area ${hit.w}x${hit.h} < 44x44`);
  }
  return errs;
}
assert(touchTargetErrors(css).length === 0, 'touch targets: ' + touchTargetErrors(css).join('; '));
console.log(`ok: ${TOUCH_TARGETS.length} listed controls have >= 44x44 px hit areas under @media (pointer: coarse)`);

// Hover-only actions: every rule hidden with opacity:0 and revealed on :hover
// needs an always-visible coarse rule; row icons need readable touch contrast.
function hoverOnlyErrors(cssText) {
  const parsed = parseCss(stripCssComments(cssText));
  const coarse = parsed.filter(r => r.media && /pointer\s*:\s*coarse/.test(r.media));
  const errs = [];
  const hidden = new Set();
  for (const r of parsed) {
    if (r.media) continue;
    if (!/(?:^|;)\s*opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)/.test(r.body)) continue;
    for (const sel of sels(r)) if (!/:hover|:focus|:active/.test(sel)) hidden.add(sel);
  }
  const revealed = new Set();
  for (const r of parsed) {
    if (!sels(r).some(s => /:hover/.test(s))) continue;
    if (!/(?:^|;)\s*opacity\s*:\s*1\s*(?:;|$)/.test(r.body)) continue;
    for (const h of hidden) if (sels(r).some(s => s.includes(h))) revealed.add(h);
  }
  for (const h of revealed) {
    const ok = coarse.some(r => sels(r).includes(h) && decls(r.body).opacity === '1');
    if (!ok) errs.push(`${h}: hover-only action has no pointer:coarse visibility rule`);
  }
  const dm = parsed.find(r => !r.media && sels(r).includes('.dm-tab-close') && /opacity\s*:\s*0?\.\d+/.test(r.body));
  if (dm) {
    const ok = coarse.some(r => sels(r).includes('.dm-tab-close') && decls(r.body).opacity === '1');
    if (!ok) errs.push('.dm-tab-close: hover-semi-hidden tab close has no coarse always-visible rule');
  }
  for (const ic of ['.star', '.delete-btn', '.ignore-btn']) {
    const ok = coarse.some(r => sels(r).includes(ic) && /var\(--(muted|text|yellow|accent)\)/.test(decls(r.body).color || ''));
    if (!ok) errs.push(`${ic}: no readable contrast colour under pointer:coarse`);
  }
  return errs;
}
assert(hoverOnlyErrors(css).length === 0, 'hover-only: ' + hoverOnlyErrors(css).join('; '));
console.log('ok: no hover-only action without a pointer:coarse counterpart; row icons readable on touch');

// Colour picker fits a 320 px phone with 44 px swatches.
function pickerFits320Errors(cssText) {
  const parsed = parseCss(stripCssComments(cssText));
  const coarse = parsed.filter(r => r.media && /pointer\s*:\s*coarse/.test(r.media));
  const errs = [];
  let modalMax = null, modalPad = 0, gridCols = 0, gridColPx = 0, gridGap = 0;
  for (const r of coarse) {
    const list = sels(r);
    const d = decls(r.body);
    if (list.includes('#cpicker-overlay #cpicker-modal')) {
      if (d['max-width']) modalMax = Math.min(modalMax == null ? Infinity : modalMax, px(d['max-width']) ?? Infinity);
      if (d.padding) modalPad = Math.max(modalPad, px(d.padding) ?? 0);
      const m = /calc\(\s*100vw\s*-\s*(\d+)px\s*\)/.exec(d.width || '');
      if (m) modalMax = Math.min(modalMax == null ? Infinity : modalMax, 320 - Number(m[1]));
    }
    if (list.includes('#cpicker-grid')) {
      const m = /repeat\(\s*(\d+)\s*,\s*(\d+)px\s*\)/.exec(d['grid-template-columns'] || '');
      if (m) { gridCols = Number(m[1]); gridColPx = Number(m[2]); }
      if (d.gap) gridGap = px(d.gap) ?? 0;
    }
  }
  if (!modalMax) errs.push('#cpicker-modal has no 320px fit rule under pointer:coarse');
  if (!gridCols) errs.push('#cpicker-grid has no fixed 44px column rule under pointer:coarse');
  if (gridColPx < 44) errs.push(`#cpicker-grid swatches are ${gridColPx}px < 44px`);
  if (modalMax && gridCols) {
    const inner = modalMax - modalPad * 2;
    const needed = gridCols * gridColPx + (gridCols - 1) * gridGap;
    if (needed > inner) errs.push(`colour picker grid ${needed}px > inner width ${inner}px at 320px`);
  }
  return errs;
}
assert(pickerFits320Errors(css).length === 0, 'picker 320: ' + pickerFits320Errors(css).join('; '));
console.log('ok: colour picker fits 320px on touch with 44px swatches');

// ── 2. Keyboard / a11y (R5, I37-I40) ─────────────────────────────────────────
function templateClickableErrors(html) {
  const errs = [];
  const re = /<(div|span|td|th)\b[^>]*\bonclick\s*=\s*"[^"]*"[^>]*>/g;
  let m;
  while ((m = re.exec(html))) {
    const tag = m[0];
    if (/onclick="event\.stopPropagation\(\)"/.test(tag)) continue;
    if (!/role="button"/.test(tag)) errs.push(`clickable <${m[1]}> without role="button": ${tag.slice(0, 90)}`);
    if (!/tabindex="0"/.test(tag)) errs.push(`clickable <${m[1]}> without tabindex="0": ${tag.slice(0, 90)}`);
    if (!/onkeydown="[^"]*(Enter|event\.key)/.test(tag)) errs.push(`clickable <${m[1]}> without a key handler: ${tag.slice(0, 90)}`);
  }
  return errs;
}
assert(templateClickableErrors(tpl).length === 0, 'template clickables: ' + templateClickableErrors(tpl).join('; '));

// Dynamic clickables in app.js: role + tabindex + the global Enter/Space delegate.
const GLOBAL_KEY = /document\.addEventListener\('keydown', _handleRoleButtonKeys\)/.test(src);
assert(GLOBAL_KEY, 'global Enter/Space delegate for role="button" controls must be registered');
const ROLE_PATTERNS = [
  ['alert node link', /<span class="alert-node-link" role="button" tabindex="0"/g, 1],
  ['sense status dismiss', /<span role="button" tabindex="0" aria-label="Dismiss" onclick="document\.getElementById\('sense-status'\)/g, 1],
  ['DM tab close MT', /<span class="dm-tab-close" role="button" tabindex="0" aria-label="Close DM tab" onclick="closeDmTab\(/g, 1],
  ['DM tab close MC', /<span class="dm-tab-close" role="button" tabindex="0" aria-label="Close DM tab" onclick="closeMcDmTab\(/g, 1],
  ['chat sender MT', /<span class="msg-sender-link" role="button" tabindex="0" onclick="openChatNodeActions\(/g, 1],
  ['chat sender MC', /<span class="msg-sender-link" role="button" tabindex="0" onclick="showMcContactPopup\(/g, 1],
  ['node star', /<span class="star [^"]*" role="button" tabindex="0" aria-label="[^"]+" onclick=/g, 4],
  ['notes cell', /<td class="notes-cell" role="button" tabindex="0" aria-label="Edit note" onclick=/g, 4],
  ['unignore action', /<span class="unignore-btn" role="button" tabindex="0" aria-label="Unignore"/g, 4],
  ['ignore action', /<span class="ignore-btn" role="button" tabindex="0" aria-label="Ignore"/g, 4],
  ['delete action', /<span class="delete-btn" role="button" tabindex="0" aria-label="Delete"/g, 4],
  ['stale cleanup link', /<span role="button" tabindex="0" style="color:var\(--red\);cursor:pointer;text-decoration:underline dotted" onclick="runStaleNodeCleanup\(\)"/g, 1],
  ['copy command', /<span class="om-ss-cmd" role="button" tabindex="0" aria-label="Copy command"/g, 1],
  ['map items', /<div class="mp-item" role="button" tabindex="0"/g, 3],
  ['route remove node', /<span role="button" tabindex="0" aria-label="Remove" onclick="wpRemoveNode\(\)"/g, 1],
  ['MC log rows', /<div role="button" tabindex="0" class="\$\{isPinned \? 'mc-route-selected' : ''\}"/g, 4],
  ['MC sense card', /<div class="sense-node-card[^"]*" data-id="[^"]*" role="button" tabindex="0"/g, 1],
  ['collector search result', /<div role="button" tabindex="0" style="padding:6px 10px;cursor:pointer;border-bottom:1px solid var\(--border\);display:flex/g, 1],
  ['offline region result', /<div role="button" tabindex="0" style="padding:6px 10px;cursor:pointer;border-bottom:1px solid var\(--border\)"/g, 1],
  ['trace type chip', /<span role="button" tabindex="0" onclick="toggleMcTraceType\(/g, 1],
  ['scan result name', /<span role="button" tabindex="0" onclick="\$\{reveal\}"/g, 1],
  ['TOC category badge', /<span role="button" tabindex="0" onclick="document\.getElementById\('toc-filter-category'\)/g, 1],
  ['alert message entry', /isMsgAlert \? 'role="button" tabindex="0"' : ''/g, 1],
  ['MT sense card/line roles', /setAttribute\('role', 'button'\)/g, 3],
];
function dynamicRoleErrors(source) {
  const errs = [];
  for (const [label, re, want] of ROLE_PATTERNS) {
    const got = (source.match(re) || []).length;
    if (got < want) errs.push(`${label}: ${got}/${want} role+tabindex controls found`);
  }
  const roleCount = (source.match(/setAttribute\('role', 'button'\)/g) || []).length;
  const tabCount = (source.match(/setAttribute\('tabindex', '0'\)/g) || []).length;
  if (roleCount < 3 || tabCount < 3) errs.push('MT Sense cards/lines missing dynamic role/tabindex');
  if (!/document\.addEventListener\('keydown', _handleRoleButtonKeys\)/.test(source)) errs.push('global role-button key delegate missing');
  return errs;
}
assert(dynamicRoleErrors(src).length === 0, 'dynamic clickables: ' + dynamicRoleErrors(src).join('; '));
console.log('ok: clickable div/span/td/th controls are <button> or role=button + tabindex + key handler');

// Native buttons where the inventory found clickable divs (I37).
const MUST_BE_BUTTON_IDS = [
  'btn-live', 'btn-history', 'nodes-mt-pill', 'nodes-mc-pill', 'nodes-mqtt-pill',
  'hist-mt-pill', 'hist-mc-pill', 'chat-net-mt', 'chat-net-mc', 'map-btn-map',
  'map-btn-sense', 'map-mt-pill', 'map-mc-pill', 'sense-net-mt', 'sense-net-mc',
  'sense-passive-btn', 'sense-active-btn', 'bot-net-mt', 'bot-net-mc', 'relay-mode-dm',
  'relay-mode-broadcast', 'motd-mode-interval', 'motd-mode-fixed', 'add-type-serial',
  'add-type-tcp', 'mc-add-type-serial', 'mc-add-type-tcp', 'mc-add-type-ble',
  'settings-accent-swatch', 'pip-btn', 'marks-panel-hdr', 'notes-panel-hdr', 'overlay-panel-hdr',
];
for (const id of MUST_BE_BUTTON_IDS) {
  assert(new RegExp(`<button\\b[^>]*\\bid="${id}"`).test(tpl), `#${id} must be a <button>`);
}
assert((tpl.match(/<button type="button" class="tab(?: active)?"/g) || []).length === 6,
  'all 6 top tabs must be <button>s');
assert(/<button type="button" class="map-dm-close"/.test(tpl), 'map DM close must be a <button>');
assert(/<button type="button" class="link-btn"/.test(tpl), 'Polar Grid Custom… must be a <button>');
assert(/<button type="button" class="pg-check-row"/.test(tpl), 'Polar Grid bearing-lines option must be a <button>');
assert(countOccurrences(src, "L.DomUtil.create('button', 'map-locate-btn'") === 4,
  'the 4 Leaflet map controls must be real <button>s');
assert(countOccurrences(src, "L.DomUtil.create('button', 'map-layer-opt'") === 3,
  'map layer option rows must be real <button>s');
assert((src.match(/document\.createElement\('button'\)/g) || []).length >= 4,
  'colour swatches + emoji cells must be real <button>s');
console.log('ok: template + Leaflet + palette/emoji controls converted to <button>');

// ONE focus-visible ring and ONE disabled style.
function focusRingErrors(cssText) {
  const parsed = parseCss(stripCssComments(cssText));
  const rings = parsed.filter(r => r.selector.includes(':focus-visible') && /(?:^|;)\s*outline\s*:\s*(?!none)/.test(r.body));
  const errs = [];
  if (rings.length !== 1) errs.push(`expected 1 :focus-visible outline rule, found ${rings.length}`);
  if (rings.length === 1) {
    const list = sels(rings[0]);
    const body = decls(rings[0].body);
    if (!list.some(s => s === 'button' || s.startsWith('button:'))) errs.push('focus rule must cover button');
    if (!list.some(s => s.includes('[role="button"]'))) errs.push('focus rule must cover [role="button"]');
    if (!/var\(--accent\)/.test(body.outline || '')) errs.push('focus ring must use the accent colour');
  }
  return errs;
}
assert(focusRingErrors(css).length === 0, 'focus-visible: ' + focusRingErrors(css).join('; '));

function disabledStyleErrors(cssText, jsText, htmlText) {
  const parsed = parseCss(stripCssComments(cssText));
  const errs = [];
  const disabledRules = parsed.filter(r => sels(r).some(s => /button:disabled|\.btn:disabled/.test(s)));
  if (disabledRules.length !== 1) errs.push(`expected 1 shared button:disabled rule, found ${disabledRules.length}`);
  if (disabledRules.length === 1) {
    const list = sels(disabledRules[0]);
    const d = decls(disabledRules[0].body);
    if (!list.includes('button:disabled')) errs.push('disabled rule must cover button:disabled');
    if (!list.includes('.btn:disabled')) errs.push('disabled rule must cover .btn:disabled');
    if (!list.some(s => s.includes('[role="button"][aria-disabled="true"]'))) errs.push('disabled rule must cover role=button');
    if (!/0\.\d+/.test(d.opacity || '')) errs.push('disabled rule must dim (opacity)');
    if (!/not-allowed/.test(d.cursor || '')) errs.push('disabled rule must use cursor:not-allowed');
  }
  if (/opacity:0\.35;cursor:default/.test(jsText) || /opacity:0\.35;cursor:default/.test(htmlText)) {
    errs.push('inline disabled opacity overrides still exist');
  }
  return errs;
}
assert(disabledStyleErrors(css, src, tpl).length === 0, 'disabled: ' + disabledStyleErrors(css, src, tpl).join('; '));
console.log('ok: one global :focus-visible ring and one shared disabled style (no inline overrides)');

// Dialog-Enter helpers shared by the sandbox tests and the real-markup tests.
function extractDialogApi(source) {
  const roleFn = extractFunction(source, '_handleRoleButtonKeys');
  const readyFn = extractFunction(source, '_dialogButtonReady');
  const primaryFn = extractFunction(source, '_dialogPrimaryButton');
  const submitFn = extractFunction(source, '_dialogEnterSubmitButton');
  const enterFn = extractFunction(source, '_handleDialogEnter');
  return new Function(
    `${roleFn}\n${readyFn}\n${primaryFn}\n${submitFn}\n${enterFn}\n` +
    'return { _handleRoleButtonKeys, _dialogButtonReady, _dialogPrimaryButton, _dialogEnterSubmitButton, _handleDialogEnter };'
  )();
}
function tagAttr(tag, name) {
  const m = new RegExp(`\\s${name}="([^"]*)"`).exec(tag);
  return m ? m[1] : null;
}
function tagHasAttr(tag, name) {
  return new RegExp(`\\s${name}(?:="[^"]*")?`).test(tag);
}
function findInputTag(html, id) {
  const re = /<input\b[^>]*>/g;
  let m;
  while ((m = re.exec(html))) if (tagAttr(m[0], 'id') === id) return m[0];
  return null;
}
function findButtonTag(html, id) {
  const re = /<button\b[^>]*>/g;
  let m;
  while ((m = re.exec(html))) if (tagAttr(m[0], 'id') === id) return m[0];
  return null;
}
// Drive the REAL _handleDialogEnter() against one real input tag and the real
// button tags of its dialog; button clicks are recorded by their onclick function.
function simulateDialogEnter(source, inputTag, buttonTags) {
  const api = extractDialogApi(source);
  const calls = {};
  const buttons = buttonTags.filter(Boolean).map(tag => ({
    id: tagAttr(tag, 'id'),
    disabled: /\sdisabled\b/.test(tag),
    getAttribute: n => tagAttr(tag, n),
    getClientRects: () => [{}],
    closest: () => null,
    click() {
      const onclick = tagAttr(tag, 'onclick') || '';
      const fn = (/^([A-Za-z_$][\w$]*)\s*\(/.exec(onclick) || [, 'onclick'])[1];
      calls[fn] = (calls[fn] || 0) + 1;
    },
  }));
  const box = {
    classList: { contains: c => c === 'open' },
    querySelector(sel) {
      const m = /^#([\w-]+)$/.exec(sel);
      return m ? (buttons.find(b => b.id === m[1]) || null) : null;
    },
    querySelectorAll: () => buttons.filter(b => !b.disabled),
    closest: sel => (sel.includes('.modal-overlay') ? modal : null),
    parentElement: null,
  };
  const modal = {
    classList: { contains: c => c === 'open' },
    querySelector: sel => box.querySelector(sel),
    querySelectorAll: () => box.querySelectorAll(),
  };
  box.parentElement = modal;
  const input = {
    tagName: 'INPUT',
    isContentEditable: false,
    hasAttribute: n => tagHasAttr(inputTag, n),
    getAttribute: n => tagAttr(inputTag, n),
    closest: sel => ((sel.includes('.modal-box') || sel.includes('#cpicker-modal')) ? box : null),
  };
  let prevented = 0;
  api._handleDialogEnter({ key: 'Enter', target: input, preventDefault() { prevented++; } });
  return { calls, prevented };
}

// The ONLY inputs allowed to opt in (S543 OM-X4b): the 5 whose own Enter
// handlers X4 removed, each keeping the SAME target it had at b3cc2c1.
const DIALOG_ENTER_ALLOWED = [
  ['app.js:dm-input->dm-send-btn', 'sendDM', true],
  ['app.js:wp-name-input->wp-send-btn', 'sendWaypoint', true],
  ['app.js:note-name-input->note-save-btn', 'saveMapNote', false],
  ['app.js:note-name-input->note-edit-save-btn', 'saveNoteEdit', false],
  ['app.js:wp-name-input->wp-edit-save-btn', 'saveWaypoint', false],
];

// Global key handlers: live behaviour of _handleRoleButtonKeys + _handleDialogEnter.
{
  const api = extractDialogApi(src);

  let clicks = 0, prevented = 0;
  const el = { disabled: false, click() { clicks++; } };
  const spanTarget = {
    tagName: 'SPAN',
    closest(sel) { return sel === '[role="button"][tabindex]' ? el : null; },
  };
  const ev = { key: 'Enter', target: spanTarget, preventDefault() { prevented++; } };
  api._handleRoleButtonKeys(ev);
  assert(clicks === 1 && prevented === 1, 'Enter on role=button element must click it once');
  api._handleRoleButtonKeys({ ...ev, key: ' ', target: spanTarget });
  assert(clicks === 2, 'Space on role=button element must click it');
  api._handleRoleButtonKeys({ ...ev, key: 'a', target: spanTarget });
  assert(clicks === 2, 'other keys must not activate role=button');
  api._handleRoleButtonKeys({ ...ev, key: 'Enter', target: { tagName: 'BUTTON', closest: () => el } });
  assert(clicks === 2, 'native <button> keeps its own Enter behaviour');

  function dialogSandbox() {
    let keyClicks = 0, enterPrevented = 0;
    const primary = {
      disabled: false, closest: () => null,
      click() { keyClicks++; },
    };
    const modal = {
      classList: { contains: c => c === 'open' },
      querySelectorAll: () => [primary],
      querySelector: () => null,
    };
    const box = { closest: sel => (sel.includes('.modal-overlay') ? modal : null), parentElement: modal };
    const makeInput = (optIn, named) => ({
      tagName: 'INPUT',
      isContentEditable: false,
      hasAttribute: n => (optIn && n === 'data-enter-submit'),
      getAttribute: n => (optIn && n === 'data-enter-submit' ? (named || '') : null),
      closest: sel => (sel.includes('.modal-box') ? box : null),
    });
    const opted = makeInput(true);
    const plain = makeInput(false);
    const textarea = { tagName: 'TEXTAREA', hasAttribute: () => true, getAttribute: () => '', closest: sel => (sel.includes('.modal-box') ? box : null) };
    const button = { tagName: 'BUTTON', hasAttribute: () => true, getAttribute: () => '', closest: sel => (sel.includes('.modal-box') ? box : null) };
    const ev = (target, k = 'Enter') => ({ key: k, target, preventDefault() { enterPrevented++; } });
    api._handleDialogEnter(ev(plain));
    assert(keyClicks === 0 && enterPrevented === 0, 'Enter in a dialog input without data-enter-submit must do nothing');
    api._handleDialogEnter(ev(opted));
    assert(keyClicks === 1 && enterPrevented === 1, 'Enter in an opted-in dialog input must activate the primary button');
    // data-enter-submit="id" presses the named button, not the first primary.
    let namedClicks = 0;
    const namedBtn = { disabled: false, closest: () => null, click() { namedClicks++; } };
    const namedModal = {
      classList: { contains: c => c === 'open' },
      querySelectorAll: () => [primary],
      querySelector: sel => (sel === '#btn-2' ? namedBtn : null),
    };
    const namedBox = { closest: sel => (sel.includes('.modal-overlay') ? namedModal : null), parentElement: namedModal };
    const namedInput = {
      tagName: 'INPUT', isContentEditable: false,
      hasAttribute: n => n === 'data-enter-submit', getAttribute: () => 'btn-2',
      closest: sel => (sel.includes('.modal-box') ? namedBox : null),
    };
    api._handleDialogEnter(ev(namedInput));
    assert(namedClicks === 1 && keyClicks === 1, 'data-enter-submit="id" must press the named button, not the first primary');
    api._handleDialogEnter(ev(textarea));
    assert(keyClicks === 1, 'Enter in a textarea must NOT activate a dialog button');
    api._handleDialogEnter(ev(button));
    assert(keyClicks === 1, 'Enter on a native dialog button must not double-activate');
    // Colour picker: its real inputs do not opt in, so Enter there does nothing.
    let pickClicks = 0;
    const pickPrimary = { disabled: false, closest: () => null, click() { pickClicks++; } };
    const cOverlay = { classList: { contains: c => c === 'open' } };
    const cBox = {
      id: 'cpicker-modal',
      querySelectorAll: () => [pickPrimary],
      querySelector: () => null,
      closest: sel => (sel === '#cpicker-overlay' ? cOverlay : null),
    };
    const cInput = { tagName: 'INPUT', isContentEditable: false, hasAttribute: () => false, getAttribute: () => null, closest: sel => (sel.includes('#cpicker-modal') ? cBox : null) };
    api._handleDialogEnter({ key: 'Enter', target: cInput, preventDefault() { enterPrevented++; } });
    assert(pickClicks === 0, 'Enter in a non-opted colour picker input must not activate Select');
    const cInputOptIn = { ...cInput, hasAttribute: n => n === 'data-enter-submit', getAttribute: () => '' };
    api._handleDialogEnter({ key: 'Enter', target: cInputOptIn, preventDefault() {} });
    assert(pickClicks === 1, 'an opted-in colour picker input would activate its primary');
  }
  dialogSandbox();
  assert(/<button class="btn-secondary modal-primary" onclick="alertClose\(\)">OK<\/button>/.test(tpl),
    'Notice modal OK must be marked modal-primary');
  assert(/<button class="btn-secondary modal-primary" onclick="closeOmIntro\(true\)">Start<\/button>/.test(tpl),
    'Intro Start must be marked modal-primary (no inline accent style)');
  assert(!/onkeydown="if\(event\.key==='Enter'\)(?:sendDM|sendWaypoint|saveMapNote|saveNoteEdit|saveWaypoint)/.test(src),
    'dialog inputs must use the one dialog-Enter rule, not per-input Enter handlers');
  console.log('ok: Enter/Space activates role=button controls; Enter submits a dialog only from a data-enter-submit input');
}

// ── 3. One look per state (R2/R8, I41, I43-I44, I34-I35, I31) ────────────────
// One active/selected treatment for tabs/pills/toolbar buttons.
const activeRule = rules.find(r => !r.media && sels(r).includes('.tab.active') && sels(r).includes('.btn.active'));
assert(activeRule, 'one shared active-state rule for .tab.active and .btn.active must exist');
{
  const list = sels(activeRule);
  const d = decls(activeRule.body);
  for (const sel of ['.channel-tab.active', '.settings-tab.active', '.cpicker-mbtn.active', '.emoji-cat-tab.active', '.overlay-tool-btn.active', '.map-layer-opt.active', '.map-locate-btn.active', '.map-popup-btn.active']) {
    assert(list.includes(sel), `shared active rule must include ${sel}`);
  }
  assert(/var\(--accent-dim\)/.test(d.background || '') && /var\(--accent\)/.test(d['border-color'] || '') && /var\(--accent\)/.test(d.color || ''),
    'shared active treatment must be accent-dim background + accent border/text');
}
// Visibility pills (Nodes, History, Map) are "MT | MC" like Sense: network-pill
// classes, no eye, no "Show"; each toggles on its own (both on or both off
// possible) and aria-pressed follows the state.
const VIS_PILLS = [
  ['nodes-mt-pill', 'MT', 'mt'], ['nodes-mc-pill', 'MC', 'mc'],
  ['hist-mt-pill', 'MT', 'mt'], ['hist-mc-pill', 'MC', 'mc'],
  ['map-mt-pill', 'MT', 'mt'], ['map-mc-pill', 'MC', 'mc'],
];
function visPillMarkupErrors(htmlText, cssText) {
  const errs = [];
  for (const [id, label, net] of VIS_PILLS) {
    const m = new RegExp(`<button\\b[^>]*id="${id}"[^>]*>([\\s\\S]*?)</button>`).exec(htmlText);
    if (!m) { errs.push(`#${id} must be a <button>`); continue; }
    const tag = m[0].slice(0, m[0].indexOf('>') + 1);
    const innerRaw = m[1];
    const cls = tagAttr(tag, 'class') || '';
    if (!/\btype="button"/.test(tag)) errs.push(`#${id} must be type="button"`);
    if (!/\bbtn\b/.test(cls) || !new RegExp(`\\bbtn-net-${net}\\b`).test(cls)) {
      errs.push(`#${id} must carry btn + btn-net-${net} (got class "${cls}")`);
    }
    if (/vis-pill|vis-eye/.test(m[0])) errs.push(`#${id} still carries vis-pill/vis-eye`);
    if (/<[^>]+>/.test(innerRaw)) errs.push(`#${id} must have a plain text label, no eye span`);
    const inner = decodeEntities(innerRaw.replace(/<[^>]*>/g, '')).trim();
    if (inner !== label) errs.push(`#${id} label got "${inner}" want "${label}"`);
    if (/Show\b/i.test(innerRaw) || inner.includes('\u{1F441}')) errs.push(`#${id} must not say Show or show an eye`);
    if (tagAttr(tag, 'aria-pressed') !== 'true') errs.push(`#${id} must start aria-pressed="true"`);
    if (!/\bactive\b/.test(cls)) errs.push(`#${id} must start active`);
    if (!tagAttr(tag, 'title')) errs.push(`#${id} must keep its title tooltip`);
  }
  const netIds = ['chat-net-mt', 'chat-net-mc', 'sense-net-mt', 'sense-net-mc', 'bot-net-mt', 'bot-net-mc'];
  for (const id of netIds) {
    const m = new RegExp(`<button\\b[^>]*id="${id}"[^>]*>`).exec(htmlText);
    if (!m) { errs.push(`network pill #${id} must be a button`); continue; }
    if (!/btn-net-(mt|mc)/.test(m[0])) errs.push(`#${id} must carry its network colour class`);
    if (/vis-pill/.test(m[0])) errs.push(`#${id} must not be a visibility pill`);
  }
  for (const net of ['mt', 'mc']) {
    const s = new RegExp(`<button\\b[^>]*id="sense-net-${net}"[^>]*>([\\s\\S]*?)</button>`).exec(htmlText);
    if (s && decodeEntities(s[1].replace(/<[^>]*>/g, '')).trim() !== net.toUpperCase()) {
      errs.push(`#sense-net-${net} must stay the matching Sense ${net.toUpperCase()} pill`);
    }
  }
  if (/vis-pill|vis-eye/.test(cssText)) errs.push('unused .vis-pill/.vis-eye CSS must be removed');
  return errs;
}

// Each pill toggles on its own: run the REAL toggle/init functions against a
// fake document seeded from the template, and check .active + aria-pressed.
function visPillBehaviourErrors(source, markup = tpl) {
  const errs = [];
  const els = {};
  for (const [id] of VIS_PILLS) {
    const m = new RegExp(`<button\\b[^>]*id="${id}"[^>]*>`).exec(markup);
    const cls = new Set(((m && tagAttr(m[0], 'class')) || '').split(/\s+/).filter(Boolean));
    const attrs = {};
    if (m && tagAttr(m[0], 'aria-pressed') != null) attrs['aria-pressed'] = tagAttr(m[0], 'aria-pressed');
    els[id] = {
      id, style: {}, classList: {
        toggle(c, on) { if (on) cls.add(c); else cls.delete(c); },
        contains(c) { return cls.has(c); },
      },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    };
  }
  const store = {};
  const document = { getElementById: id => els[id] || null };
  const localStorage = {
    getItem: k => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
  };
  const noop = () => {};
  let api;
  try {
    api = new Function(
      'document', 'localStorage', 'allNodes', 'mcLastStatus', 'pipOpen',
      'updateMapMarkers', 'renderMcMapMarkers', 'updatePipMarkers', '_updateScanBtnVisibility',
      '_updateMapLegend', '_scheduleSignalHeatmapRefresh', 'renderLive', 'filterHistory',
      '_syncHistoryIgnoredBtns', 'initMqttFilterPill',
      `
      let mapShowMt = true, mapShowMc = true, historyShowMt = true, historyShowMc = true;
      ${extractFunction(source, '_setVisPill')}
      ${extractFunction(source, 'toggleNodeFilter')}
      ${extractFunction(source, 'toggleMapFilter')}
      ${extractFunction(source, 'toggleHistoryNet')}
      ${extractFunction(source, 'initNodesFilterPills')}
      ${extractFunction(source, 'initMapFilterPills')}
      return { toggleNodeFilter, toggleMapFilter, toggleHistoryNet, initNodesFilterPills, initMapFilterPills };
      `
    )(document, localStorage, [], {}, false,
       noop, noop, noop, noop, noop, noop, noop, noop, noop, noop);
  } catch (e) {
    return ['visibility pill sandbox failed: ' + (e && e.message || e)];
  }
  const checkPair = (mtId, mcId, mt, mc, label) => {
    const gotMt = els[mtId].classList.contains('active');
    const gotMc = els[mcId].classList.contains('active');
    if (gotMt !== mt) errs.push(`${label}: #${mtId} active got ${gotMt} want ${mt}`);
    if (gotMc !== mc) errs.push(`${label}: #${mcId} active got ${gotMc} want ${mc} (each pill toggles on its own)`);
    const ariaMt = els[mtId].getAttribute('aria-pressed');
    const ariaMc = els[mcId].getAttribute('aria-pressed');
    if (ariaMt !== String(mt)) errs.push(`${label}: #${mtId} aria-pressed got ${ariaMt} want ${mt}`);
    if (ariaMc !== String(mc)) errs.push(`${label}: #${mcId} aria-pressed got ${ariaMc} want ${mc}`);
  };
  const checkNodesMap = (label, mt, mc) => {
    checkPair('nodes-mt-pill', 'nodes-mc-pill', mt, mc, label + ' [Nodes]');
    checkPair('map-mt-pill', 'map-mc-pill', mt, mc, label + ' [Map]');
  };
  api.toggleNodeFilter('mt');
  checkNodesMap('Nodes MT off', false, true);
  api.toggleNodeFilter('mc');
  checkNodesMap('Nodes MC off too (both off allowed)', false, false);
  api.toggleNodeFilter('mc');
  checkNodesMap('Nodes MC back on', false, true);
  api.toggleNodeFilter('mt');
  checkNodesMap('Nodes both on possible', true, true);
  api.toggleMapFilter('mc');
  checkNodesMap('Map MC off', true, false);
  api.toggleMapFilter('mc');
  api.toggleMapFilter('mt');
  checkNodesMap('Map MT off', false, true);
  api.toggleMapFilter('mc');
  checkNodesMap('Map both off allowed', false, false);
  api.toggleMapFilter('mc');
  api.toggleMapFilter('mt');
  checkNodesMap('Map both on possible', true, true);
  // init helpers re-sync class + aria-pressed from the saved state.
  api.toggleNodeFilter('mt');
  api.toggleNodeFilter('mc');
  els['nodes-mt-pill'].classList.toggle('active', true);
  els['nodes-mt-pill'].setAttribute('aria-pressed', 'true');
  api.initNodesFilterPills();
  api.initMapFilterPills();
  checkNodesMap('init pills resync both off', false, false);
  // History has its own pair of flags and toggles independently too.
  api.toggleHistoryNet('mt');
  checkPair('hist-mt-pill', 'hist-mc-pill', false, true, 'History MT off');
  api.toggleHistoryNet('mc');
  checkPair('hist-mt-pill', 'hist-mc-pill', false, false, 'History both off allowed');
  api.toggleHistoryNet('mc');
  checkPair('hist-mt-pill', 'hist-mc-pill', false, true, 'History MC back on');
  api.toggleHistoryNet('mt');
  checkPair('hist-mt-pill', 'hist-mc-pill', true, true, 'History both on possible');
  return errs;
}

{
  const markErrs = visPillMarkupErrors(tpl, css);
  assert(markErrs.length === 0, 'visibility pills markup: ' + markErrs.join('; '));
  const behErrs = visPillBehaviourErrors(src);
  assert(behErrs.length === 0, 'visibility pills behaviour: ' + behErrs.join('; '));
  const netMt = rules.filter(r => !r.media && sels(r).includes('.btn-net-mt.active'));
  const netMc = rules.filter(r => !r.media && sels(r).includes('.btn-net-mc.active'));
  assert(netMt.some(r => /var\(--green\)/.test(decls(r.body).color || '')), 'MT network pill active must use the MT network colour');
  assert(netMc.some(r => /var\(--mc-color\)/.test(decls(r.body).color || '')), 'MC network pill active must use the MC network colour');
  console.log('ok: visibility pills are MT | MC with network-pill classes (no eye/Show); aria-pressed follows state; each toggles independently (both on/off possible)');
}

// One primary button style (Send buttons are the filled exception, S543 OM-X4c).
{
  const primary = rules.find(r => !r.media &&
    sels(r).includes('.btn-primary') &&
    sels(r).includes('.cpicker-hbtn.primary') && sels(r).includes('.modal-primary'));
  assert(primary, 'one shared primary-button rule must cover .btn-primary, .cpicker-hbtn.primary, .modal-primary');
  const d = decls(primary.body);
  assert(/var\(--accent-dim\)/.test(d.background || '') && /var\(--accent\)/.test(d.border || '') && /var\(--accent\)/.test(d.color || ''),
    'primary button style must be accent-dim + accent border/text');
  assert(!sels(primary).includes('.dm-send'),
    'Send buttons must NOT use the outlined primary style (they stay filled, S543 OM-X4c)');
  assert(/<button id="sense-btn" class="btn-primary"/.test(tpl), '#sense-btn must use the one primary style');
  assert(!/id="sense-btn"[^>]*style="[^"]*background:var\(--accent\)/.test(tpl), '#sense-btn must not keep the ad-hoc inline primary style');
  assert(!/closeOmIntro\(true\)"[^>]*style="[^"]*accent/.test(tpl), 'Intro Start must not carry an inline accent style');
}
console.log('ok: one primary button style (Send buttons are the filled exception)');

// ── S543 OM-X4c: Send stays filled, --accent-on contrast, 320px composer ─────
function dmSendErrors(cssText) {
  const parsed = parseCss(stripCssComments(cssText));
  const errs = [];
  const base = parsed.filter(r => !r.media &&
    sels(r).includes('.dm-send') && !sels(r).some(s => /:hover|:focus|:active/.test(s)));
  if (!base.length) errs.push('no base .dm-send rule');
  const withBg = base.filter(r => /var\(--accent(?![-\w])/.test(decls(r.body).background || ''));
  if (!withBg.length) errs.push('.dm-send has no background: var(--accent) rule');
  for (const r of base) {
    const d = decls(r.body);
    if (d.background && !/var\(--accent(?![-\w])/.test(d.background)) {
      errs.push(`.dm-send background is "${d.background}", want var(--accent)`);
    }
    if (d.color && !/var\(--accent-on\)/.test(d.color)) {
      errs.push(`.dm-send color is "${d.color}", want var(--accent-on)`);
    }
  }
  const primary = parsed.find(r => !r.media &&
    sels(r).includes('.btn-primary') && sels(r).includes('.cpicker-hbtn.primary'));
  if (primary && sels(primary).includes('.dm-send')) errs.push('outlined primary rule still includes .dm-send');
  const colorRules = base.filter(r => decls(r.body).background || decls(r.body).color);
  if (colorRules.length) {
    const d = decls(colorRules[colorRules.length - 1].body);
    if (!/var\(--accent(?![-\w])/.test(d.background || '') || !/var\(--accent-on\)/.test(d.color || '')) {
      errs.push(`effective .dm-send is background "${d.background || ''}" color "${d.color || ''}"`);
    }
  }
  return errs;
}
assert(dmSendErrors(css).length === 0, 'Send button style: ' + dmSendErrors(css).join('; '));
{
  const d = decls(rules.filter(r => !r.media && sels(r).includes('.dm-send') &&
    !sels(r).some(s => /:hover|:focus|:active/.test(s))).pop().body);
  console.log(`ok: .dm-send is filled (background got ${d.background} want var(--accent); color got ${d.color} want var(--accent-on)); not the outlined primary`);
}

// applyAccentColor() with the real function in a fake document.
function runApplyAccentColor(hex, source) {
  const seen = {};
  const document = {
    documentElement: { style: { setProperty(k, v) { seen[k] = v; } } },
    querySelector: () => null,
  };
  const updateMapMarkers = () => {};
  const allNodes = [];
  const _tintFavicon = () => {};
  const code = `
    let _accentColor = '', _accentFreshColor = '';
    ${extractFunction(source, '_hexToHsl')}
    ${extractFunction(source, '_hslToHex')}
    ${extractFunction(source, '_accentOnColor')}
    ${extractFunction(source, 'applyAccentColor')}
    applyAccentColor(${JSON.stringify(hex)});
    return { accent: _accentColor, fresh: _accentFreshColor };
  `;
  const out = new Function('document', 'updateMapMarkers', 'allNodes', '_tintFavicon', code)(
    document, updateMapMarkers, allNodes, _tintFavicon);
  return { seen, accent: out.accent, fresh: out.fresh };
}
function accentOnErrors(source, hex, want) {
  const got = runApplyAccentColor(hex, source).seen['--accent-on'];
  return got === want ? [] : [`applyAccentColor(${hex}) --accent-on got ${got} want ${want}`];
}
{
  const rootBlock = (/:root\s*\{([\s\S]*?)\}/.exec(css) || [])[1] || '';
  assert(/--accent-on\s*:\s*#000\b/.test(rootBlock),
    'default --accent-on must be #000 (default accent #4ade80)');
  for (const [hex, want] of [['#4ade80', '#000'], ['#1e3a8a', '#fff'], ['#ffff00', '#000']]) {
    const errs = accentOnErrors(src, hex, want);
    assert(errs.length === 0, errs.join('; '));
  }
  const g = runApplyAccentColor('#4ade80', src).seen;
  const d = runApplyAccentColor('#1e3a8a', src).seen;
  const y = runApplyAccentColor('#ffff00', src).seen;
  console.log(`ok: applyAccentColor --accent-on: #4ade80 got ${g['--accent-on']} want #000; #1e3a8a got ${d['--accent-on']} want #fff; #ffff00 got ${y['--accent-on']} want #000`);
}

// Every element filled with var(--accent) must use var(--accent-on) for its text.
function accentFillTextErrors(cssText, jsText, htmlText) {
  const parsed = parseCss(stripCssComments(cssText));
  const errs = [];
  let cssChecked = 0, jsChecked = 0, htmlChecked = 0;
  for (const r of parsed) {
    const d = decls(r.body);
    const bg = d.background || d['background-color'] || '';
    // Only a full accent fill (not color-mix/rgba tinting) needs accent-on text.
    if (!/^\s*var\(--accent(?:\s*,[^)]*)?\)\s*$/.test(bg)) continue;
    const list = sels(r);
    const textSels = list.filter(s => !/::(?:before|after)\b/.test(s) && s !== '.st-swatch');
    if (!textSels.length) continue;
    cssChecked++;
    if (!/var\(--accent-on\)/.test(d.color || '')) {
      errs.push(`CSS ${list.join(', ')}: --accent fill has color "${d.color || '(none)'}" (want var(--accent-on))`);
    }
  }
  const jsBgRe = /(?:background(?:-color)?\s*[:=]\s*[^;\n]{0,180}?var\(--accent(?![-\w])|const\s+bg\s*=\s*[^;\n]{0,180}?var\(--accent(?![-\w]))/g;
  let m;
  while ((m = jsBgRe.exec(jsText))) {
    const matched = m[0];
    if (/color-mix|rgba\(|linear-gradient/.test(matched)) continue;
    const before = jsText.slice(Math.max(0, m.index - 140), m.index);
    if (/om-ss-dot/.test(before)) continue; // decorative splash pulse dot, no text
    jsChecked++;
    const near = jsText.slice(m.index, m.index + 360);
    if (!/var\(--accent-on\)/.test(near)) {
      errs.push(`JS --accent fill "${matched.replace(/\s+/g, ' ').slice(0, 80)}" has no var(--accent-on) text colour`);
    }
  }
  const htmlBgRe = /background(?:-color)?\s*:\s*[^;"']{0,60}?var\(--accent(?![-\w])/g;
  while ((m = htmlBgRe.exec(htmlText))) {
    const lt = htmlText.lastIndexOf('<', m.index);
    const gt = htmlText.indexOf('>', m.index);
    const tag = lt >= 0 && gt > lt ? htmlText.slice(lt, gt + 1) : '';
    if (/mask-image|tile-progress-bar|region-dl-bar/.test(tag)) continue;
    htmlChecked++;
    if (!/color\s*:\s*[^;"']*var\(--accent-on\)/.test(tag)) {
      errs.push(`HTML ${tag.slice(0, 90)}: --accent fill has no var(--accent-on) text colour`);
    }
  }
  if (!cssChecked) errs.push('no CSS --accent fill rules scanned');
  if (!jsChecked) errs.push('no JS --accent fill styles scanned');
  return { errs, cssChecked, jsChecked, htmlChecked };
}
{
  const r = accentFillTextErrors(css, src, tpl);
  assert(r.errs.length === 0, 'accent-filled text: ' + r.errs.join('; '));
  console.log(`ok: every text-bearing --accent fill uses var(--accent-on) (CSS ${r.cssChecked}, JS ${r.jsChecked}, HTML ${r.htmlChecked} scanned; decorative only: toggle knobs, .st-swatch, masked logo, progress bars)`);
}

// Phone (pointer: coarse, 320px): the chat composer row must fit and Send must
// keep its whole label + a 44x44 hit area.
function phoneComposerErrors(cssText, htmlText) {
  const parsed = parseCss(stripCssComments(cssText));
  const errs = [];
  const coarse = parsed.filter(r => r.media && /pointer\s*:\s*coarse/.test(r.media));
  const base = parsed.filter(r => !r.media);
  function merge(list, pred) {
    const out = {};
    for (const r of list) if (pred(sels(r))) Object.assign(out, decls(r.body));
    return out;
  }
  const baseDm = merge(base, list => list.includes('.dm-send') && !list.some(s => /:hover|:focus|:active/.test(s)));
  const coarseDm = merge(coarse, list => list.includes('.dm-send') || list.includes('button'));
  const minW = Math.max(px(coarseDm['min-width']) || 0, px(coarseDm.width) || 0);
  const minH = Math.max(px(coarseDm['min-height']) || 0, px(coarseDm.height) || 0);
  if (minW < 44 || minH < 44) errs.push(`.dm-send coarse touch target ${minW}x${minH} < 44x44`);
  if (String(baseDm['flex-shrink']) !== '0') errs.push('.dm-send must set flex-shrink: 0');
  if (!/nowrap/.test(baseDm['white-space'] || '')) errs.push('.dm-send must set white-space: nowrap');
  const bar = merge(coarse, list => list.includes('.chat-input-bar'));
  const padL = px(bar['padding-left']), padR = px(bar['padding-right']), gap = px(bar.gap);
  if (padL == null || padR == null || gap == null) {
    errs.push('coarse .chat-input-bar must set padding-left, padding-right and gap');
  }
  const inputCoarse = merge(coarse, list => list.includes('#chat-input') || list.includes('#mc-chat-input'));
  if (String(inputCoarse['min-width']).trim() !== '0') errs.push('coarse chat inputs must set min-width: 0');
  const mobile = parsed.filter(r => r.media && /max-width\s*:\s*640px/.test(r.media));
  const bodyDecls = merge(mobile, list => list.includes('body'));
  const bodyPad = px(bodyDecls.padding) ?? 4;
  const rowWidth = 320 - 2 * bodyPad;
  const counterM = /id="mc-byte-counter"[^>]*min-width\s*:\s*(\d+)px/.exec(htmlText);
  const counterW = counterM ? Number(counterM[1]) : 28;
  const emojiCoarse = merge(coarse, list => list.includes('.emoji-btn') || list.includes('button'));
  const emojiW = Math.max(px(emojiCoarse['min-width']) || 0, px(emojiCoarse.width) || 0);
  const sendFont = px(baseDm['font-size']) || 13;
  const sendPadL = px(coarseDm['padding-left']);
  const sendPadR = px(coarseDm['padding-right']);
  if (sendPadL == null || sendPadR == null) errs.push('coarse .dm-send must set padding-left and padding-right');
  const sendLabelW = 'Send'.length * sendFont * 0.62;
  const sendW = Math.max(minW, sendLabelW + (sendPadL || 0) + (sendPadR || 0));
  const advTag = (/<button[^>]*id="mc-advert-btn"[^>]*>/.exec(htmlText) || [''])[0];
  let advW = 44;
  if (advTag) {
    const fs = Number((/font-size\s*:\s*(\d+)px/.exec(advTag) || [])[1] || 12);
    const ph = Number((/padding\s*:\s*0\s+(\d+)px/.exec(advTag) || [])[1] || 10);
    advW = Math.max(44, 'Advert ▲'.length * fs * 0.62 + 2 * ph);
  }
  const children = 5; // input + byte counter + emoji + Send + Advert (MC row is the widest)
  const forced = (padL || 0) + (padR || 0) + (gap || 0) * (children - 1) + counterW + emojiW + sendW + advW;
  if (forced > rowWidth) errs.push(`chat composer forces ${forced.toFixed(1)}px > ${rowWidth}px row at 320px`);
  const inputLeft = rowWidth - forced;
  if (inputLeft < 24) errs.push(`chat composer leaves only ${inputLeft.toFixed(1)}px for the input at 320px`);
  return { errs, forced, rowWidth, inputLeft, sendW, minW, minH };
}
{
  const r = phoneComposerErrors(css, tpl);
  assert(r.errs.length === 0, 'phone composer: ' + r.errs.join('; '));
  console.log(`ok: phone composer at 320px — row ${r.rowWidth}px, fixed ${r.forced.toFixed(1)}px, input ${r.inputLeft.toFixed(1)}px; .dm-send ${r.sendW.toFixed(1)}px wide, touch target ${r.minW}x${r.minH} >= 44x44`);
}

// ARMED: putting the outlined style back on .dm-send must FAIL.
{
  const bad = css + '\n.dm-send { background: var(--accent-dim); border: 1px solid var(--accent); color: var(--accent); }\n';
  const errs = dmSendErrors(bad);
  assert(errs.length > 0, 'ARM: outlined .dm-send must fail');
  console.log('ok: ARM — outlined .dm-send FAILS: ' + errs[0]);
}
// ARMED: hard-coding color:#000 for the accent text must FAIL on a dark accent.
{
  const bad = src.replace("return onBlack > onWhite ? '#000' : '#fff';", "return '#000';");
  assert(bad !== src, 'ARM setup: _accentOnColor return not found');
  const errs = accentOnErrors(bad, '#1e3a8a', '#fff');
  assert(errs.length > 0 && /got #000 want #fff/.test(errs[0]),
    'ARM: hard-coded #000 for #1e3a8a must fail');
  console.log('ok: ARM — hard-coded #000 on dark accent FAILS: ' + errs[0]);
}

// One verb map used by THE dialog callers.
function parseVerbMap(source) {
  const m = /const OM_VERBS = Object\.freeze\(\{([\s\S]*?)\}\);/m.exec(source);
  assert(m, 'OM_VERBS map not found in app.js');
  return new Function('return ({' + m[1] + '});')();
}
function verbMapErrors(source) {
  const errs = [];
  let map;
  try { map = parseVerbMap(source); } catch (e) { return [e.message]; }
  const canonical = { delete: 'Delete', remove: 'Remove', clear: 'Clear', restart: 'Restart', reboot: 'Reboot', close: 'Close' };
  for (const [k, v] of Object.entries(canonical)) {
    if (map[k] !== v) errs.push(`OM_VERBS.${k} must be "${v}"`);
  }
  const confirmFn = extractFunction(source, 'showConfirm');
  if (!/Object\.entries\(OM_VERBS\)/.test(confirmFn)) errs.push('showConfirm() does not resolve verbs through OM_VERBS');
  const values = new Set(Object.values(map));
  const verbs = new Set();
  for (const m of source.matchAll(/verb\s*:\s*'([^']+)'/g)) verbs.add(m[1]);
  for (const v of verbs) {
    if (!values.has(v)) errs.push(`caller verb "${v}" is not in OM_VERBS`);
    const key = String(v).toLowerCase();
    const hit = Object.entries(map).find(([k, val]) => k.toLowerCase() === key || String(val).toLowerCase() === key);
    if (!hit || hit[1] !== v) errs.push(`caller verb "${v}" does not resolve through the map`);
  }
  return errs;
}
assert(verbMapErrors(src).length === 0, 'verb map: ' + verbMapErrors(src).join('; '));
{
  // Live: every caller verb comes out of showConfirm as the canonical map label.
  const mapSrc = /const OM_VERBS = Object\.freeze\(\{[\s\S]*?\}\);/.exec(src)[0];
  const dialogApi = new Function('document', [
    mapSrc,
    'let _confirmCallback = null; let _confirmCancelCallback = null;',
    extractFunction(src, 'showConfirm'),
    'return { showConfirm, map: OM_VERBS };',
  ].join('\n'))({
    getElementById() {
      const cls = new Set();
      return {
        textContent: '', innerHTML: '', classList: { add: c => cls.add(c), remove: c => cls.delete(c), toggle: () => {} },
        _cls: cls,
      };
    },
  });
  const values = new Set(Object.values(dialogApi.map));
  const verbs = new Set();
  for (const m of src.matchAll(/verb\s*:\s*'([^']+)'/g)) verbs.add(m[1]);
  for (const v of verbs) {
    dialogApi.showConfirm('x', () => {}, { title: 't', verb: v, danger: true });
    assert(values.has(v), `verb "${v}" must be a canonical value in OM_VERBS`);
    // alias lookup by map key must yield the same label
    const entry = Object.entries(dialogApi.map).find(([, val]) => val === v);
    if (entry) {
      dialogApi.showConfirm('x', () => {}, { title: 't', verb: entry[0], danger: true });
      assert(values.has(dialogApi.map[entry[0]]), `alias key ${entry[0]} must resolve`);
    }
  }
  console.log(`ok: showConfirm resolves all ${verbs.size} caller verbs through the one OM_VERBS map`);
}

// One icon per action + aria-label on icon-only controls.
{
  const iconsMatch = /const OM_ICONS = Object\.freeze\(\{([\s\S]*?)\}\)/.exec(src);
  assert(iconsMatch, 'OM_ICONS map must exist');
  const icons = new Function('return ({' + iconsMatch[1] + '})')();
  assert(icons.refresh === '↻' && icons.edit === '✎' && icons.delete === '✕' && icons.close === '×',
    'OM_ICONS must hold the one canonical glyph per action');
  assert(/class="dm-tab-close"[^>]*title="Close DM tab">×<\/span>/.test(src),
    'DM tab close must use the canonical close glyph ×');
  assert(/<button[^>]*aria-label="Close"[^>]*>&times;<\/button>/.test(tpl) || /&times;<\/button>/.test(tpl),
    'close controls keep the × glyph');
  assert(/onclick="tocEdit\([^)]*\)"[^>]*>\$\{OM_ICONS\.edit\}<\/button>/.test(src),
    'TOC edit must use the one edit icon from OM_ICONS');
  assert(/onclick="tocDelete\([^)]*\)"[^>]*>\$\{OM_ICONS\.delete\}<\/button>/.test(src),
    'TOC delete must use the one delete icon from OM_ICONS');

  function iconOnlyErrors(text, name) {
    const errs = [];
    const re = /<button\b([^>]*)>([\s\S]*?)<\/button>/g;
    let m;
    while ((m = re.exec(text))) {
      const attrs = m[1], innerRaw = m[2];
      if (/\$\{/.test(innerRaw)) continue; // dynamic label resolved elsewhere
      const inner = decodeEntities(innerRaw.replace(/<[^>]*>/g, '')).trim();
      if (/[A-Za-z]/.test(inner)) continue; // has a visible word label
      if (!/aria-label\s*=\s*"[^"]+"/.test(attrs)) {
        errs.push(`${name}: icon-only <button${attrs.slice(0, 60)}>${innerRaw.trim().slice(0, 20)}</button> lacks aria-label`);
      }
    }
    return errs;
  }
  const iconErrs = iconOnlyErrors(tpl, 'index.html').concat(iconOnlyErrors(src, 'app.js'));
  assert(iconErrs.length === 0, 'icon-only controls: ' + iconErrs.join('; '));
}
console.log('ok: one icon per action (refresh/edit/delete/close) + aria-label on every icon-only control');

// User-facing tabs were not renamed (R: do not rename tabs).
{
  const labels = ['Nodes', 'Chat', 'Map', 'Bot', 'Log', 'Settings'];
  const tabs = [...tpl.matchAll(/<button type="button" class="tab(?: active)?"[^>]*>([^<]+)<\/button>/g)].map(m => m[1]);
  assert(JSON.stringify(tabs) === JSON.stringify(labels), `top tab labels changed: ${JSON.stringify(tabs)}`);
}
console.log('ok: top tabs keep their names and order');

// S543 OM-X4b: Enter in a dialog submits ONLY from inputs that opt in with
// data-enter-submit. Source scan: every opted-in input is in the allowed list.
{
  function optedInInputs(text, name) {
    const out = [];
    const re = /<input\b[^>]*>/g;
    let m;
    while ((m = re.exec(text))) {
      if (!tagHasAttr(m[0], 'data-enter-submit')) continue;
      const id = tagAttr(m[0], 'id') || '?';
      const target = tagAttr(m[0], 'data-enter-submit') || '';
      out.push(`${name}:${id}->${target || '(primary)'}`);
    }
    return out;
  }
  const found = optedInInputs(src, 'app.js').concat(optedInInputs(tpl, 'index.html'));
  const allowed = DIALOG_ENTER_ALLOWED.map(([key]) => key);
  const notAllowed = found.filter(f => !allowed.includes(f));
  assert(notAllowed.length === 0, 'data-enter-submit input not in allowed list: ' + notAllowed.join('; '));
  const missing = allowed.filter(a => !found.includes(a));
  assert(missing.length === 0, 'allowed data-enter-submit input missing: ' + missing.join('; '));
  for (const [key, fnName] of DIALOG_ENTER_ALLOWED) {
    const targetId = key.split('->')[1];
    const re = new RegExp(`<button\\b[^>]*\\bid="${targetId}"[^>]*>`);
    const bm = re.exec(src) || re.exec(tpl);
    assert(bm, `opted-in target button #${targetId} must exist`);
    const onclick = tagAttr(bm[0], 'onclick') || '';
    assert(new RegExp(`^${fnName}\\s*\\(`).test(onclick),
      `#${targetId} must call ${fnName}() (got ${onclick})`);
  }
  console.log(`ok: every data-enter-submit input is in the allowed list (${found.length}: ${found.map(f => f.split(':')[1]).join(', ')})`);
}

// ── ARMED checks ─────────────────────────────────────────────────────────────
{
  // 1. A hover-only action without its coarse rule must FAIL.
  const bad = css.replace(/\n\s*\.msg-reply-btn \{ opacity: 1; \}/, '');
  assert(bad !== css, 'ARM setup: coarse .msg-reply-btn opacity rule not found');
  const errs = hoverOnlyErrors(bad);
  assert(errs.some(e => /\.msg-reply-btn/.test(e)), 'ARM: hover-only action without coarse rule must fail');
  console.log('ok: ARM — a hover-only action without the coarse rule FAILS');
}
{
  // 2. A coarse target below 44 px must FAIL.
  const bad = css.replace(/min-width: 44px;\n\s*min-height: 44px;/, 'min-width: 32px;\n        min-height: 32px;');
  assert(bad !== css, 'ARM setup: coarse 44px rule not found');
  assert(touchTargetErrors(bad).some(e => /< 44x44/.test(e)), 'ARM: a <44px coarse target must fail');
  console.log('ok: ARM — a coarse hit area below 44 px FAILS');
}
{
  // 3. A clickable non-button without role must FAIL (template and app.js scans).
  const badTpl = tpl.replace('role="button" tabindex="0" onclick="setLiveSort(\'long_name\')"', 'onclick="setLiveSort(\'long_name\')"');
  assert(badTpl !== tpl, 'ARM setup: sortable th role not found');
  assert(templateClickableErrors(badTpl).length > 0, 'ARM: clickable th without role must fail');
  const badDiv = '<div class="mp-item" onclick="zoomToMapLayer(1)">x</div>';
  assert(templateClickableErrors(badDiv).length > 0, 'ARM: clickable div without role must fail');
  const badSrc = src.replace('<span class="alert-node-link" role="button" tabindex="0"', '<span class="alert-node-link"');
  assert(badSrc !== src, 'ARM setup: alert-node-link role not found');
  assert(dynamicRoleErrors(badSrc).some(e => /alert node link/.test(e)), 'ARM: dynamic clickable span without role must fail');
  console.log('ok: ARM — a clickable div/span without role FAILS');
}
{
  // 4. A second focus-visible outline must FAIL.
  const bad = css + '\n.zz-extra:focus-visible { outline: 2px solid red; }\n';
  assert(focusRingErrors(bad).some(e => /expected 1/.test(e)), 'ARM: a second focus ring must fail');
  console.log('ok: ARM — a second :focus-visible outline rule FAILS');
}
{
  // 5. Dialog callers bypassing the verb map must FAIL.
  const bad = src.replace('Object.entries(OM_VERBS).find', '[].find');
  assert(bad !== src, 'ARM setup: showConfirm OM_VERBS lookup not found');
  assert(verbMapErrors(bad).some(e => /OM_VERBS/.test(e)), 'ARM: showConfirm bypassing OM_VERBS must fail');
  console.log('ok: ARM — showConfirm bypassing the verb map FAILS');
}
{
  // 6. Putting the eye + "Show MT" back on a visibility pill must FAIL.
  const bad = tpl.replace(
    /(<button\b[^>]*id="map-mt-pill"[^>]*>)[^<]*(<\/button>)/,
    '$1<span class="vis-eye" aria-hidden="true">👁</span>Show MT$2'
  );
  assert(bad !== tpl, 'ARM setup: map-mt-pill button not found');
  const errs = visPillMarkupErrors(bad, css);
  assert(errs.length > 0, 'ARM: eye + Show MT back on a visibility pill must fail');
  console.log('ok: ARM — eye/Show MT back on a visibility pill FAILS: ' + errs[0]);
}
{
  // 7. Making the two pills exclusive (one on switches the other off) must FAIL.
  let bad = src;
  for (const [flag, other] of [['mapShowMt', 'mapShowMc'], ['mapShowMc', 'mapShowMt']]) {
    const needle = `${flag} = !${flag};`;
    assert(bad.includes(needle), `ARM setup: "${needle}" not found`);
    bad = bad.split(needle).join(`${needle} if (${flag}) ${other} = false;`);
  }
  const errs = visPillBehaviourErrors(bad);
  assert(errs.length > 0, 'ARM: exclusive visibility pills must fail');
  console.log('ok: ARM — exclusive visibility pills FAIL: ' + errs[0]);
}

// ── S543 OM-X4b: real dialog markup + armed opt-in check ─────────────────────
(async () => {
  async function renderWaypointModal(mapShowMt, mapShowMc) {
    let modalHtml = '';
    const openModal = (title, html) => { modalHtml = html; };
    const localStorage = { getItem: () => null, setItem: () => {} };
    const doc = { getElementById: () => ({ focus() {} }) };
    const setTimeoutStub = () => 0;
    const clearTimeoutStub = () => {};
    const AbortControllerStub = class { constructor() { this.signal = {}; } abort() {} };
    const fetchStub = () => Promise.reject(new Error('no radio in test'));
    const fn = new Function(
      'escHtml', 'jsSafe', 'WP_EMOJIS', 'openModal', 'BASE_PATH', 'activeRadioId',
      'fetch', 'AbortController', 'clearTimeout', 'setTimeout', 'document',
      'mapShowMt', 'mapShowMc', 'mcLastStatus', 'localStorage', '_markMarkerModalBaseline',
      'return ' + extractFunction(src, 'openWaypointModal')
    );
    const openWaypointModal = fn(
      s => String(s == null ? '' : s), s => String(s == null ? '' : s),
      [['📍', '📝']], openModal, '', null, fetchStub, AbortControllerStub,
      clearTimeoutStub, setTimeoutStub, doc, mapShowMt, mapShowMc,
      { r1: { status: 'connected' } }, localStorage, () => {}
    );
    await openWaypointModal(46.04321, 14.51234);
    return modalHtml;
  }
  function renderEditNoteModal() {
    let modalHtml = '';
    const fn = new Function(
      'notesData', 'escHtml', 'jsSafe', 'WP_EMOJIS', 'openModal', 'leafletMap',
      '_markMarkerModalBaseline', 'document', 'setTimeout',
      'return ' + extractFunction(src, 'openEditNoteModal')
    );
    const openEditNoteModal = fn(
      { 1: { name: 'Parking spot', description: 'by the trailhead', marker_emoji: '📝' } },
      s => String(s == null ? '' : s), s => String(s == null ? '' : s),
      [['📍', '📝']], (title, html) => { modalHtml = html; }, null, () => {},
      { getElementById: () => ({ focus() {} }) }, () => 0
    );
    openEditNoteModal(1);
    return modalHtml;
  }
  async function renderEditWaypointModal() {
    let modalHtml = '';
    const fn = new Function(
      'waypointsData', 'allNodes', 'escHtml', 'jsSafe', 'WP_EMOJIS', 'openModal',
      'BASE_PATH', 'activeRadioId', 'fetch', 'AbortController', 'clearTimeout',
      'setTimeout', 'document', '_markMarkerModalBaseline',
      'return ' + extractFunction(src, 'openEditWaypointModal')
    );
    const openEditWaypointModal = fn(
      { 1: { name: 'Camp', description: 'near water\n46.0,14.0', marker_emoji: '📍', channel_index: 0, destination_ids: null } },
      [], s => String(s == null ? '' : s), s => String(s == null ? '' : s),
      [['📍', '📝']], (title, html) => { modalHtml = html; }, '', null,
      () => Promise.reject(new Error('no radio in test')),
      class { constructor() { this.signal = {}; } abort() {} },
      () => {}, () => 0, { getElementById: () => ({ focus() {} }) }, () => {}
    );
    await openEditWaypointModal(1);
    return modalHtml;
  }
  function renderDmModal() {
    let modalHtml = '';
    const fn = new Function('openModal', 'escHtml', 'jsSafe', 'setTimeout', 'document',
      'return ' + extractFunction(src, 'doDM'));
    const doDM = fn(
      (title, html) => { modalHtml = html; },
      s => String(s == null ? '' : s), s => String(s == null ? '' : s),
      () => 0, { getElementById: () => ({ focus() {} }) }
    );
    doDM('n1', 'Node One');
    return modalHtml;
  }

  function dialogEnterErrors(source, markups) {
    const errs = [];
    const check = (cond, msg) => { if (!cond) errs.push(msg); };

    // 1. New Mark / Note: Search node is NOT opted in and presses nothing.
    const wpHtml = markups.newWpHtml;
    const searchTag = findInputTag(wpHtml, 'wp-node-search');
    const wpSendTag = findButtonTag(wpHtml, 'wp-send-btn');
    const noteSaveTag = findButtonTag(wpHtml, 'note-save-btn');
    check(searchTag, 'real New Mark / Note markup lacks #wp-node-search');
    check(wpSendTag, 'real New Mark / Note markup lacks #wp-send-btn');
    check(noteSaveTag, 'real New Mark / Note markup lacks #note-save-btn');
    if (!searchTag || !wpSendTag || !noteSaveTag) return errs;
    check(!tagHasAttr(searchTag, 'data-enter-submit'), '#wp-node-search must NOT opt in to Enter submit');
    const rSearch = simulateDialogEnter(source, searchTag, [wpSendTag, noteSaveTag]);
    const searchSends = rSearch.calls.sendWaypoint || 0;
    if (searchSends > 0) errs.push(`Enter in Search node pressed Send (got ${searchSends} call${searchSends === 1 ? '' : 's'}, want 0)`);
    check(rSearch.prevented === 0, 'Enter in Search node must not preventDefault');

    // 2. wp-name-input (Mark tab) still presses Send -> sendWaypoint().
    const wpNameTag = findInputTag(wpHtml, 'wp-name-input');
    check(wpNameTag, 'real New Mark / Note markup lacks #wp-name-input');
    if (wpNameTag) {
      check(tagAttr(wpNameTag, 'data-enter-submit') === 'wp-send-btn', 'wp-name-input must opt in naming wp-send-btn');
      const r = simulateDialogEnter(source, wpNameTag, [wpSendTag, noteSaveTag]);
      check((r.calls.sendWaypoint || 0) === 1, `Enter in wp-name-input must still send (got ${r.calls.sendWaypoint || 0}, want 1)`);
      check(!r.calls.saveMapNote, 'Enter in wp-name-input pressed Save instead of Send');
    }

    // 3. Self Note name still saves locally -> saveMapNote(), never Send.
    const noteHtml = markups.noteWpHtml;
    const noteNameTag = findInputTag(noteHtml, 'note-name-input');
    const noteSaveTag2 = findButtonTag(noteHtml, 'note-save-btn');
    const wpSendTag2 = findButtonTag(noteHtml, 'wp-send-btn');
    check(noteNameTag && noteSaveTag2, 'real Self Note markup lacks note-name-input/note-save-btn');
    if (noteNameTag && noteSaveTag2) {
      check(tagAttr(noteNameTag, 'data-enter-submit') === 'note-save-btn', 'note-name-input must opt in naming note-save-btn');
      const r = simulateDialogEnter(source, noteNameTag, [noteSaveTag2, wpSendTag2]);
      check((r.calls.saveMapNote || 0) === 1, `Enter in the note name must save (got ${r.calls.saveMapNote || 0}, want 1)`);
      check(!r.calls.sendWaypoint, 'Enter in the note name pressed Send (must never transmit)');
    }

    // 4. Edit Note: note-name-input -> saveNoteEdit().
    const editNoteHtml = markups.editNoteHtml;
    const enTag = findInputTag(editNoteHtml, 'note-name-input');
    const enSaveTag = findButtonTag(editNoteHtml, 'note-edit-save-btn');
    check(enTag && enSaveTag, 'real Edit Note markup lacks note-name-input/note-edit-save-btn');
    if (enTag && enSaveTag) {
      check(tagAttr(enTag, 'data-enter-submit') === 'note-edit-save-btn', 'Edit Note name must opt in naming note-edit-save-btn');
      const r = simulateDialogEnter(source, enTag, [enSaveTag]);
      check((r.calls.saveNoteEdit || 0) === 1, `Enter in Edit Note name must save (got ${r.calls.saveNoteEdit || 0}, want 1)`);
      check(!r.calls.sendWaypoint, 'Enter in Edit Note name must never transmit');
    }

    // 5. Edit Mark: wp-name-input -> saveWaypoint() (local save, not Send).
    const editWpHtml = markups.editWpHtml;
    const ewTag = findInputTag(editWpHtml, 'wp-name-input');
    const ewSaveTag = findButtonTag(editWpHtml, 'wp-edit-save-btn');
    check(ewTag && ewSaveTag, 'real Edit Mark markup lacks wp-name-input/wp-edit-save-btn');
    if (ewTag && ewSaveTag) {
      check(tagAttr(ewTag, 'data-enter-submit') === 'wp-edit-save-btn', 'Edit Mark name must opt in naming wp-edit-save-btn');
      const r = simulateDialogEnter(source, ewTag, [ewSaveTag]);
      check((r.calls.saveWaypoint || 0) === 1, `Enter in Edit Mark name must save (got ${r.calls.saveWaypoint || 0}, want 1)`);
      check(!r.calls.sendWaypoint, 'Enter in Edit Mark name pressed Send');
    }

    // 6. Direct Message: dm-input -> sendDM() (same as b3cc2c1, deliberate single field).
    const dmHtml = markups.dmHtml;
    const dmTag = findInputTag(dmHtml, 'dm-input');
    const dmSendTag = findButtonTag(dmHtml, 'dm-send-btn');
    check(dmTag && dmSendTag, 'real DM markup lacks dm-input/dm-send-btn');
    if (dmTag && dmSendTag) {
      check(tagAttr(dmTag, 'data-enter-submit') === 'dm-send-btn', 'dm-input must opt in naming dm-send-btn');
      const r = simulateDialogEnter(source, dmTag, [dmSendTag]);
      check((r.calls.sendDM || 0) === 1, `Enter in dm-input must still send a DM (got ${r.calls.sendDM || 0}, want 1)`);
    }

    // 7. Secondary fields and the Edit Mark node search never submit.
    for (const [html, id] of [
      [wpHtml, 'wp-desc-input'],
      [noteHtml, 'note-desc-input'],
      [editNoteHtml, 'note-desc-input'],
      [editWpHtml, 'wp-desc-input'],
      [editWpHtml, 'wp-node-search'],
    ]) {
      const tag = findInputTag(html, id);
      check(tag, `real markup lacks #${id}`);
      if (!tag) continue;
      check(!tagHasAttr(tag, 'data-enter-submit'), `#${id} must not opt in to Enter submit`);
      const r = simulateDialogEnter(source, tag, [wpSendTag, noteSaveTag, wpSendTag2, enSaveTag, ewSaveTag, dmSendTag]);
      check(Object.keys(r.calls).length === 0, `Enter in #${id} must press nothing (got ${Object.keys(r.calls).join(', ')})`);
      check(r.prevented === 0, `Enter in #${id} must not preventDefault`);
    }
    return errs;
  }

  const markups = {
    newWpHtml: await renderWaypointModal(true, true),
    noteWpHtml: await renderWaypointModal(false, true),
    editNoteHtml: renderEditNoteModal(),
    editWpHtml: await renderEditWaypointModal(),
    dmHtml: renderDmModal(),
  };
  const realErrs = dialogEnterErrors(src, markups);
  assert(realErrs.length === 0, 'real dialog markup: ' + realErrs.join('; '));
  {
    const wpHtml = markups.newWpHtml;
    const searchTag = findInputTag(wpHtml, 'wp-node-search');
    const wpNameTag = findInputTag(wpHtml, 'wp-name-input');
    const wpSendTag = findButtonTag(wpHtml, 'wp-send-btn');
    const noteSaveTag = findButtonTag(wpHtml, 'note-save-btn');
    const noteHtml = markups.noteWpHtml;
    const noteNameTag = findInputTag(noteHtml, 'note-name-input');
    const noteSaveTag2 = findButtonTag(noteHtml, 'note-save-btn');
    const dmHtml = markups.dmHtml;
    const dmTag = findInputTag(dmHtml, 'dm-input');
    const dmSendTag = findButtonTag(dmHtml, 'dm-send-btn');
    const searchGot = simulateDialogEnter(src, searchTag, [wpSendTag, noteSaveTag]).calls.sendWaypoint || 0;
    const wpGot = simulateDialogEnter(src, wpNameTag, [wpSendTag, noteSaveTag]).calls.sendWaypoint || 0;
    const noteGot = simulateDialogEnter(src, noteNameTag, [noteSaveTag2, wpSendTag]).calls.saveMapNote || 0;
    const dmGot = simulateDialogEnter(src, dmTag, [dmSendTag]).calls.sendDM || 0;
    console.log(`ok: real dialogs — Search node: sendWaypoint got ${searchGot} want 0; wp-name-input: got ${wpGot} want 1; note name: saveMapNote got ${noteGot} want 1; dm-input: sendDM got ${dmGot} want 1`);
  }

  // ARM: drop the opt-in check line -> Enter in Search node must press Send.
  {
    const optInLine = "    if (!t.hasAttribute || !t.hasAttribute('data-enter-submit')) return;";
    assert(src.includes(optInLine), 'ARM setup: dialog Enter opt-in check not found');
    const bad = src.replace(optInLine, '');
    const errs = dialogEnterErrors(bad, markups);
    const armErr = errs.find(e => /Enter in Search node pressed Send/.test(e));
    assert(armErr,
      'ARM: dropping the opt-in check must fail with "Enter in Search node pressed Send" (got: ' + errs.join('; ') + ')');
    console.log('ok: ARM — ' + armErr + ' (FAILS as required)');
  }

  console.log('ok: S542 OM-X4 touch, keyboard/a11y, one look per state, verbs/icons, arms');
})().catch(e => { console.error('FAIL: ' + (e && e.message || e)); process.exit(1); });
