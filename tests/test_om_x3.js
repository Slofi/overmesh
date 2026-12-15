// S542 round OM-X3 — one way to close things; unsaved edits are not lost.
//
// What this pins against the REAL files:
//  - ONE outside-close mechanism (a single document-level `click` listener in
//    capture phase) and ONE global Escape handler that closes only the TOPMOST
//    overlay; every modal, menu, popover, panel and picker is in the registry
//    and closes on Escape and on an outside click (table over all overlay ids);
//  - dialog shells: every dialog uses the shared box/header/X/body shell, the
//    three width sizes (sm/md/lg), and mobile max-width + scroll;
//  - close controls: the shared 34px/44px-hit control on menus, panels, pickers,
//    popups and toasts; the alerts panel keeps its no-X exception;
//  - neutral `.btn-secondary` never turns red on hover; red hover only on
//    danger controls;
//  - dirty editors (notes, marks, MC route editor, MC remote manager, overlay
//    draft, map DM) ask "Discard changes?" [Keep editing] [Discard] (red) when
//    closed with changes, and close at once when unchanged;
//  - ARMED: an Escape handler that closes two overlays FAILS; a dirty MC route
//    editor closing silently FAILS; a red .btn-secondary hover FAILS; a dialog
//    without the shell/size FAILS.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');
const css = fs.readFileSync(path.join(REPO, 'static/css/app.css'), 'utf8');

function assert(cond, msg) {
  if (!cond) { console.error('FAIL: ' + msg); process.exit(1); }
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

function rule(selector) {
  const start = css.indexOf(selector + ' {');
  assert(start >= 0, `CSS rule ${selector} not found`);
  return css.slice(start, css.indexOf('}', start));
}

// ── 1. Static: modal shell, sizes, mobile, close controls ───────────────────
const DIALOG_IDS = [
  'confirm-modal', 'mc-delete-modal', 'node-cleanup-modal', 'sr-confirm-modal',
  'polar-customize-modal', 'alert-modal', 'toc-tpl-picker-modal', 'intro-modal',
  'manual-modal', 'action-modal',
];

function modalShellErrors(html) {
  const errs = [];
  for (const id of DIALOG_IDS) {
    const at = html.indexOf(`id="${id}"`);
    if (at < 0) { errs.push(`${id} missing`); continue; }
    const end = html.indexOf('<div id="app-topo-bg"', at);
    const block = html.slice(at, end > at ? end : html.length);
    if (!/class="modal-box modal-(sm|md|lg)"/.test(block)) errs.push(`${id} must use one of the 3 shell sizes (modal-sm/md/lg)`);
    if (!/class="modal-header"/.test(block)) errs.push(`${id} has no shared modal-header`);
    if (!/class="modal-close"/.test(block)) errs.push(`${id} has no shared modal close control`);
    if (!/class="modal-body"/.test(block)) errs.push(`${id} has no shared modal-body`);
    if (/class="modal-box"[^>]*style="[^"]*width:/.test(block)) errs.push(`${id} still uses an ad-hoc inline width`);
  }
  if (/<div id="confirm-modal" class="modal-overlay"[^>]*onclick=/.test(html)) errs.push('confirm-modal still has a backdrop onclick');
  if (/onclick="if\(event\.target===this\)/.test(html)) errs.push('a modal still uses the old inline backdrop onclick');
  for (const id of ['confirm-modal', 'mc-delete-modal', 'node-cleanup-modal', 'alert-modal', 'toc-tpl-picker-modal']) {
    const at = html.indexOf(`id="${id}"`);
    const end = html.indexOf('<div id="app-topo-bg"', at);
    const block = html.slice(at, end > at ? end : html.length);
    const cancelAt = block.indexOf('>Cancel</button>');
    if (cancelAt < 0) { errs.push(`${id} has no Cancel button`); continue; }
    const okAt = block.search(/id="confirm-ok"|onclick="commitNodeCleanup\('all'\)"|onclick="_tocPickTemplateClose\(\)"[^>]*>Cancel|id="node-cleanup-del-all"/);
    if (id === 'confirm-modal' && !(block.indexOf('id="confirm-cancel"') < block.indexOf('id="confirm-ok"'))) {
      errs.push('confirm modal must put Cancel/Keep editing before the verb');
    }
  }
  return errs;
}
assert(modalShellErrors(tpl).length === 0, 'dialog shells: ' + modalShellErrors(tpl).join('; '));
assert(/<button id="confirm-cancel" class="btn-secondary" onclick="confirmCancel\(\)">Cancel<\/button>/.test(tpl),
  'confirm modal Cancel button must carry #confirm-cancel so its label can become "Keep editing"');
assert(/--modal-sm:\s*360px/.test(css) && /--modal-md:\s*480px/.test(css) && /--modal-lg:\s*760px/.test(css),
  'three modal widths must be tokens (sm/md/lg)');
assert(/\.modal-box\.modal-sm\s*\{\s*width:\s*var\(--modal-sm\)/.test(css)
  && /\.modal-box\.modal-md\s*\{\s*width:\s*var\(--modal-md\)/.test(css)
  && /\.modal-box\.modal-lg\s*\{\s*width:\s*var\(--modal-lg\)/.test(css),
  'sm/md/lg classes must take their widths from the 3 tokens');
assert(/overflow-y:\s*auto/.test(rule('.modal-body')) && /max-height:/.test(rule('.modal-box')),
  'every dialog body scrolls and every dialog box is height-capped');
assert(/@media \(max-width: 640px\)[\s\S]*?\.modal-box\s*\{[^}]*width:\s*calc\(100vw - 16px\)[\s\S]*?max-height:\s*calc\(100vh/,
  'mobile rule must set max-width and max-height for every modal box (I55)');
console.log('ok: one dialog shell, 3 width sizes, mobile max-width/scroll, Cancel before Verb');

// Close controls: shared class on every surface that has an X.
const CLOSE_CONTROLS = [
  ['#power-menu', /id="power-menu"[\s\S]*?class="surface-close menu-close"/],
  ['#cols-menu', /id="cols-menu"[\s\S]*?class="surface-close menu-close"/],
  ['#mc-advert-menu', /id="mc-advert-menu"[\s\S]*?class="surface-close menu-close"/],
  ['#emoji-picker', /id="emoji-picker"[\s\S]*?class="surface-close menu-close"/],
  ['#mc-statusreq-panel', /id="mc-statusreq-panel"[\s\S]*?class="surface-close"[^>]*onclick="_closeDetailPanel\(\)"/],
  ['#mc-sense-detail', /id="mc-sense-detail"[\s\S]*?class="surface-close"[^>]*onclick="_closeMcSenseDetail\(\)"/],
];
for (const [label, re] of CLOSE_CONTROLS) assert(re.test(tpl), `${label} must carry the shared close control`);
assert(/id="cpicker-overlay"[\s\S]*?class="surface-close"[^>]*onclick="closeCPicker\(\)"/.test(tpl),
  'colour picker must carry the shared close control');
assert(/class="map-dm-close"/.test(tpl) && /class="surface-close toast-close"/.test(src),
  'map DM and toasts use the shared close control');
assert(/panel\.id = 'map-layer-panel'[\s\S]*?class="surface-close menu-close"[\s\S]*?_closeMapLayerPanel\(\)/.test(src),
  'map layer panel must carry the shared close control');
assert(/closeBtn\.className = 'surface-close map-tr-close'/.test(src),
  'dynamic map panels must carry the shared close control');
assert(/class="hop-pop-close"/.test(src), 'hop popover keeps the shared close control');
assert(/class="surface-close"[^>]*_closeFloatingById\('mc-contact-popup'\)/.test(src)
  && /class="surface-close"[^>]*_closeFloatingById\('toc-mt-mention-popup'\)/.test(src),
  'contact/mention popups must carry the shared close control');
assert(!/class="alerts-close"/.test(src), 'the alerts panel keeps its one deliberate no-X exception');
console.log('ok: shared close control on modals, menus, panels, pickers, popovers and toasts');

// Neutral buttons never turn red on hover (I28).
function neutralHoverErrors(cssText) {
  const errs = [];
  const at = cssText.indexOf('.btn-secondary:hover {');
  if (at < 0) { errs.push('.btn-secondary:hover rule missing'); return errs; }
  const body = cssText.slice(at, cssText.indexOf('}', at));
  if (/--red/.test(body)) errs.push('.btn-secondary:hover turns neutral buttons red (I28)');
  if (!/--muted|--text/.test(body)) errs.push('.btn-secondary:hover must use neutral hover colours');
  const danger = rule('.btn-secondary.btn-danger:hover');
  if (!/--red/.test(danger)) errs.push('danger controls need a red hover');
  const confirmDanger = rule('#confirm-ok.confirm-danger:hover');
  if (!/--red/.test(confirmDanger)) errs.push('#confirm-ok.confirm-danger:hover must stay red');
  return errs;
}
assert(neutralHoverErrors(css).length === 0, 'hover: ' + neutralHoverErrors(css).join('; '));
console.log('ok: neutral .btn-secondary never hovers red; red hover only on danger controls');

// ── 2. Live: ONE overlay registry, topmost-only Esc + outside click ──────────
const OVERLAY_IDS = [
  'map-layer-panel', 'mc-sense-detail', 'mc-statusreq-panel', 'map-panel-window',
  'map-dm-window', 'alerts-panel', 'power-menu', 'cols-menu', 'mc-advert-menu',
  'emoji-picker', 'hop-list-popover', 'mc-contact-popup', 'toc-mt-mention-popup',
  'toc-mention-dropdown', 'toc-mission-dropdown',
  'intro-modal', 'manual-modal', 'polar-customize-modal', 'toc-tpl-picker-modal',
  'mc-delete-modal', 'node-cleanup-modal', 'sr-confirm-modal', 'action-modal',
  'cpicker-overlay', 'alert-modal', 'confirm-modal',
];
const CLASS_OPEN = new Set([
  'map-layer-panel', 'alerts-panel', 'power-menu',
  'alert-modal', 'confirm-modal', 'action-modal', 'sr-confirm-modal',
  'node-cleanup-modal', 'mc-delete-modal', 'toc-tpl-picker-modal', 'polar-customize-modal',
  'manual-modal', 'intro-modal', 'cpicker-overlay',
]);
const VISIBLE_OPEN = new Set(['map-dm-window']);
const HOP = new Set(['hop-list-popover']);
const MAP_PANEL = new Set(['map-panel-window']);

const overlayBlockNames = [
  '_overlayClassOpen', '_overlayClassVisible', '_overlayShown', '_overlayModalBox',
  '_closePowerMenu', 'closeAlertsPanel', '_closeMcAdvertMenu', '_closeEmojiPicker',
  '_closeMapLayerPanel', '_closeFloatingById', '_lastMapPanel', '_closeLastMapPanel',
  '_overlayDefs', '_overlayPickModeActive', '_overlayTopmost', '_overlayTargetInsideBox',
  '_overlayTargetInTrigger', '_overlayHandleEscape', '_overlayHandleOutsideClick',
];

function makeOverlaySandbox() {
  const calls = [];
  const els = {};
  const mapPanels = [];
  const state = { hop: false };
  function el(id) {
    const cls = new Set();
    const box = { id: id + '-box', inside: {}, contains(t) { return t === box.inside || t === box; } };
    const o = {
      id, classList: {
        add: c => cls.add(c), remove: c => cls.delete(c),
        contains: c => cls.has(c),
        toggle: (c, on) => { if (on === undefined) cls.has(c) ? cls.delete(c) : cls.add(c); else if (on) cls.add(c); else cls.delete(c); },
      },
      style: { display: 'none' },
      querySelector: sel => (sel === '.modal-box' ? box : null),
      _box: box,
      contains: t => t === o,
    };
    return o;
  }
  for (const id of OVERLAY_IDS) els[id] = el(id);
  const doc = {
    getElementById(id) {
      if (HOP.has(id)) return state.hop ? els[id] : null;
      return els[id] || null;
    },
    querySelectorAll(sel) {
      if (sel === '.map-panel-window') return mapPanels;
      return [];
    },
  };
  function markClosed(id) {
    calls.push(id);
    const e = els[id];
    if (!e) return;
    if (HOP.has(id)) { state.hop = false; return; }
    if (MAP_PANEL.has(id)) {
      while (mapPanels.length) mapPanels.pop();
      return;
    }
    e.classList.remove('open');
    e.classList.remove('visible');
    e.style.display = 'none';
  }
  const stubs = {
    _wpPickMode: false,
    _mapPickMode: false,
    _closeMcSenseDetail: () => markClosed('mc-sense-detail'),
    _closeDetailPanel: () => markClosed('mc-statusreq-panel'),
    closeMapDM: () => markClosed('map-dm-window'),
    _closeLiveColsMenu: () => markClosed('cols-menu'),
    _closeHopPopover: () => markClosed('hop-list-popover'),
    _tocHideMentionDropdown: () => markClosed('toc-mention-dropdown'),
    tocHideMissionSuggestions: () => markClosed('toc-mission-dropdown'),
    closeOmIntro: () => markClosed('intro-modal'),
    closeOmManual: () => markClosed('manual-modal'),
    closePolarCustomize: () => markClosed('polar-customize-modal'),
    _tocPickTemplateClose: () => markClosed('toc-tpl-picker-modal'),
    mcDeleteCancel: () => markClosed('mc-delete-modal'),
    closeNodeCleanupModal: () => markClosed('node-cleanup-modal'),
    srConfirmCancel: () => markClosed('sr-confirm-modal'),
    closeModal: () => markClosed('action-modal'),
    closeCPicker: () => markClosed('cpicker-overlay'),
    alertClose: () => markClosed('alert-modal'),
    confirmCancel: () => markClosed('confirm-modal'),
  };
  const names = Object.keys(stubs);
  const values = names.map(n => stubs[n]);
  const code = overlayBlockNames.map(n => extractFunction(src, n)).join('\n')
    + '\nreturn { _overlayDefs, _overlayTopmost, _overlayHandleEscape, _overlayHandleOutsideClick };';
  const api = new Function('document', ...names, code)(doc, ...values);
  function closeAll() {
    for (const id of OVERLAY_IDS) {
      const e = els[id];
      e.classList.remove('open');
      e.classList.remove('visible');
      e.style.display = 'none';
    }
    mapPanels.length = 0;
    state.hop = false;
    calls.length = 0;
  }
  function open(id) {
    closeAll();
    const e = els[id];
    if (CLASS_OPEN.has(id)) e.classList.add('open');
    else if (VISIBLE_OPEN.has(id)) e.classList.add('visible');
    else if (HOP.has(id)) state.hop = true;
    else if (MAP_PANEL.has(id)) {
      const panel = {
        id: 'map-panel-1',
        _closed: false,
        inside: {},
        querySelector(sel) {
          if (sel !== '.map-tr-close') return null;
          return { onclick: () => { panel._closed = true; mapPanels.pop(); calls.push('map-panel-window'); } };
        },
        contains(t) { return t === panel.inside || t === panel; },
      };
      panel.remove = () => { mapPanels.pop(); };
      mapPanels.push(panel);
    } else {
      e.style.display = 'block';
    }
  }
  return { api, els, state, mapPanels, calls, open, closeAll, doc };
}

// Table over every overlay id: Esc closes it and nothing else; outside closes it;
// a click inside its box does not close it.
function singleOverlayErrors(sb) {
  const errs = [];
  const esc = { key: 'Escape', preventDefault() {}, stopPropagation() {} };
  const outside = { closest: () => null };
  for (const id of OVERLAY_IDS) {
    sb.open(id);
    const top = sb.api._overlayTopmost();
    if (!top || top.id !== id) { errs.push(`${id}: registry topmost is ${top && top.id}`); continue; }
    sb.calls.length = 0;
    sb.api._overlayHandleEscape(esc);
    if (top.isOpen()) errs.push(`${id}: Escape did not close it`);
    sb.open(id);
    sb.calls.length = 0;
    sb.api._overlayHandleOutsideClick({ target: outside });
    if (top.isOpen()) errs.push(`${id}: outside click did not close it`);
    sb.open(id);
    const box = top.getBox();
    // Modal entries return the inner .modal-box; the rest return the overlay element.
    const inside = box && box.inside ? box.inside : box;
    sb.calls.length = 0;
    sb.api._overlayHandleOutsideClick({ target: inside });
    if (!top.isOpen()) errs.push(`${id}: click inside its box closed it`);
  }
  // trigger exemption: the alerts bell must be able to toggle its own panel
  sb.open('alerts-panel');
  const bell = { closest: sel => sel === '#alerts-btn-wrap' };
  sb.api._overlayHandleOutsideClick({ target: bell });
  if (!sb.api._overlayDefs().find(d => d.id === 'alerts-panel').isOpen()) {
    errs.push('alerts-panel: clicking its bell trigger must not be treated as outside');
  }
  return errs;
}

// Only the TOPMOST open overlay may close. Pairwise over every overlay id.
function topmostOnlyErrors(sb, escHandler) {
  const errs = [];
  const esc = { key: 'Escape', preventDefault() {}, stopPropagation() {} };
  const outside = { closest: () => null };
  const handler = escHandler || ((e) => sb.api._overlayHandleEscape(e));
  function openSecond(hi) {
    const e = sb.els[hi];
    if (CLASS_OPEN.has(hi)) e.classList.add('open');
    else if (VISIBLE_OPEN.has(hi)) e.classList.add('visible');
    else if (HOP.has(hi)) sb.state.hop = true;
    else if (MAP_PANEL.has(hi)) {
      const panel = {
        inside: {},
        querySelector: () => ({ onclick: () => { const k = sb.mapPanels.indexOf(panel); if (k >= 0) sb.mapPanels.splice(k, 1); } }),
        contains(t) { return t === panel.inside || t === panel; },
      };
      sb.mapPanels.push(panel);
    } else e.style.display = 'block';
  }
  for (let i = 0; i < OVERLAY_IDS.length; i++) {
    for (let j = i + 1; j < OVERLAY_IDS.length; j++) {
      const lo = OVERLAY_IDS[i], hi = OVERLAY_IDS[j];
      sb.closeAll();
      sb.open(lo);
      openSecond(hi);
      const hiDef = sb.api._overlayDefs().find(d => d.id === hi);
      const loDef = sb.api._overlayDefs().find(d => d.id === lo);
      handler(esc);
      if (hiDef.isOpen()) errs.push(`Esc: ${hi} (topmost over ${lo}) did not close`);
      if (!loDef.isOpen()) errs.push(`Esc: ${lo} (under ${hi}) also closed — two overlays closed`);
      // Re-open the topmost for the independent outside-click check.
      openSecond(hi);
      sb.api._overlayHandleOutsideClick({ target: outside });
      if (hiDef.isOpen()) errs.push(`outside: ${hi} (topmost over ${lo}) did not close`);
      if (!loDef.isOpen()) errs.push(`outside: ${lo} (under ${hi}) also closed — two overlays closed`);
    }
  }
  return errs;
}

{
  const sb = makeOverlaySandbox();
  const topIds = sb.api._overlayDefs().map(d => d.id);
  assert(topIds.length === OVERLAY_IDS.length, `overlay registry count ${topIds.length} != ${OVERLAY_IDS.length}`);
  for (const id of OVERLAY_IDS) assert(topIds.includes(id), `overlay registry is missing ${id}`);
  const single = singleOverlayErrors(sb);
  assert(single.length === 0, 'overlay table: ' + single.join('; '));
  const pairs = topmostOnlyErrors(sb);
  assert(pairs.length === 0, 'topmost-only: ' + pairs.join('; '));
  console.log(`ok: ${OVERLAY_IDS.length} overlays close on Esc + outside; only the topmost closes`);

  // ARMED: an Esc handler that closes every open overlay must FAIL.
  const badEscape = (e) => {
    if (!e || e.key !== 'Escape') return;
    for (const d of sb.api._overlayDefs()) if (d.isOpen()) d.close();
  };
  const armPairs = topmostOnlyErrors(sb, badEscape);
  assert(armPairs.some(m => /also closed — two overlays closed/.test(m)),
    'ARM: Escape closing two overlays must fail the topmost-only check');
  console.log('ok: ARM — an Esc handler closing two overlays FAILS');
}

// The one mechanism is ONE capture click listener + ONE keydown listener.
assert((src.match(/document\.addEventListener\('click', _overlayHandleOutsideClick, true\)/g) || []).length === 1,
  'exactly one outside-close listener (_overlayHandleOutsideClick, capture) must be registered');
assert(/document\.addEventListener\('keydown', _overlayHandleEscape, true\)/.test(src),
  'one global Escape handler must be registered');
assert(!/document\.addEventListener\('pointerdown'/.test(src),
  'no pointerdown outside-close listeners may remain (one mechanism only)');
assert(!/event\.target===this/.test(tpl), 'no inline backdrop onclick may remain');
console.log('ok: one outside-close mechanism (document click capture) + one global Esc handler');

// ── 3. Live: dirty editors ask "Discard changes?" ────────────────────────────
function makeDraftSandbox(mutateBlock) {
  const els = {};
  function clsEl(id) {
    const cls = new Set();
    return {
      id, textContent: '', innerHTML: '', style: {}, value: '', checked: false, disabled: false,
      classList: {
        add: c => cls.add(c), remove: c => cls.delete(c),
        contains: c => cls.has(c), toggle: (c, on) => { if (on) cls.add(c); else cls.delete(c); },
      },
      querySelector: () => null,
    };
  }
  const actionModal = clsEl('action-modal');
  const modalTitle = clsEl('modal-title');
  const body = clsEl('modal-body');
  body._fields = [];
  body.querySelectorAll = (sel) => body._fields;
  body._setHtml = (html) => {
    body._fields = [];
    const re = /<(input|select|textarea)\b([^>]*)>/gi;
    let m;
    while ((m = re.exec(html))) {
      const tag = m[1].toLowerCase();
      const attrs = m[2];
      const idm = /id="([^"]*)"/.exec(attrs);
      const typem = /type="([^"]*)"/.exec(attrs);
      const valm = /value="([^"]*)"/.exec(attrs);
      const id = idm ? idm[1] : '';
      const f = {
        id, tagName: tag.toUpperCase(), type: typem ? typem[1] : (tag === 'input' ? 'text' : tag),
        value: valm ? valm[1] : '', checked: /\bchecked\b/.test(attrs), disabled: /\bdisabled\b/.test(attrs),
        closest: sel => (sel === '#modal-body' ? body : null),
      };
      body._fields.push(f);
    }
  };
  Object.defineProperty(body, 'innerHTML', {
    get() { return body._html || ''; },
    set(v) { body._html = v; body._setHtml(v); },
  });
  els['action-modal'] = actionModal;
  els['modal-title'] = modalTitle;
  els['modal-body'] = body;
  const document = {
    getElementById: id => els[id] || null,
    addEventListener: () => {},
  };
  const confirmCalls = [];
  const timers = [];
  const start = src.indexOf('// ── Unsaved-edit tracking for the action dialog');
  const end = src.indexOf('function _detailRows(', start);
  assert(start > 0 && end > start, 'draft-tracking block not found');
  let block = src.slice(start, end);
  if (mutateBlock) block = mutateBlock(block);
  const code = `
    let _editWpId = null, _editNoteId = null, _mcRouteEditor = null;
    let _wpMarkerEmoji = '📍', _wpDestNode = null, _nodeInfoTimer = null;
    function _modalResetScroll() {}
    function _gpsShareCleanup() {}
    function _mcRemoteFlushQueuedAdvert() {}
    function _mcRouteDropMap() {}
    ${extractFunction(src, '_confirmDiscard')}
    ${block}
    return { openModal, closeModal, _closeActionModalNow, _actionModalDirty, _resetActionModalDraft,
      _markActionModalSaved, _markMarkerModalBaseline, _markerModalDirty, _mcRouteEditorDirty,
      _onModalDraftEdit, set: (k, v) => { eval(k + ' = v'); }, get: (k) => eval(k) };
  `;
  const showConfirm = (message, onOk, opts) => { confirmCalls.push({ message, onOk, opts: opts || {} }); };
  const api = new Function('document', 'showConfirm', 'setTimeout', 'clearTimeout', code)(
    document, showConfirm, (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, () => {});
  return { api, els, body, confirmCalls, actionModal };
}

function dirtyEditorErrors(sb) {
  const errs = [];
  const { api, body, confirmCalls, actionModal } = sb;
  const input = () => body._fields.find(f => f.id === 'nf-note');
  const edit = (f, v) => { f.value = v; api._onModalDraftEdit({ target: f }); };
  // clean: no dialog, closes at once
  confirmCalls.length = 0;
  api.openModal('Note: X', '<textarea id="nf-note">hello</textarea>');
  api.closeModal();
  if (actionModal.classList.contains('open')) errs.push('clean editor did not close at once');
  if (confirmCalls.length) errs.push('clean editor opened the discard dialog');
  // dirty: asks THE dialog, stays open on Keep editing, closes on Discard
  confirmCalls.length = 0;
  api.openModal('Note: X', '<textarea id="nf-note">hello</textarea>');
  edit(input(), 'changed');
  api.closeModal();
  if (!actionModal.classList.contains('open')) errs.push('dirty editor closed silently (no discard question)');
  if (confirmCalls.length !== 1) { errs.push(`dirty editor expected 1 discard question, got ${confirmCalls.length}`); return errs; }
  const c = confirmCalls[0];
  if (c.opts.title !== 'Discard changes?' || c.opts.verb !== 'Discard' || c.opts.danger !== true
      || c.opts.cancelVerb !== 'Keep editing') {
    errs.push(`discard dialog options wrong: ${JSON.stringify(c.opts)}`);
  }
  // Keep editing (Cancel) leaves it open
  api.closeModal();
  if (!actionModal.classList.contains('open')) errs.push('Keep editing closed the editor');
  // Discard callback closes it
  c.onOk();
  if (actionModal.classList.contains('open')) errs.push('Discard did not close the editor');
  // reverted edit = not dirty (only when something changed)
  confirmCalls.length = 0;
  api.openModal('Note: Y', '<input id="nf-note" value="a">');
  edit(input(), 'b');
  edit(input(), 'a');
  api.closeModal();
  if (actionModal.classList.contains('open')) errs.push('reverted edit still asked discard');
  if (confirmCalls.length) errs.push('reverted edit opened the discard dialog');
  // marker emoji (not an input) also counts as a change
  confirmCalls.length = 0;
  api.openModal('New Mark / Note', '<input id="wp-name-input" value="">');
  api.set('_wpMarkerEmoji', '📍');
  api._markMarkerModalBaseline();
  api.set('_wpMarkerEmoji', '⛺');
  api.closeModal();
  if (!actionModal.classList.contains('open')) errs.push('changed marker emoji closed silently');
  api._closeActionModalNow();
  // route editor: hops changed in state (not an input) -> dirty
  confirmCalls.length = 0;
  api.openModal('MC Route: X', '');
  api.set('_mcRouteEditor', { selected: ['aaaa'], pathHashMode: '1' });
  api.set('_mcRouteDraftBaseline', { selected: ['aaaa'], pathHashMode: '1' });
  api._resetActionModalDraft(api._mcRouteEditorDirty);
  api.set('_mcRouteEditor', { selected: ['aaaa', 'bbbb'], pathHashMode: '1' });
  api.closeModal();
  if (!actionModal.classList.contains('open')) errs.push('dirty MC route editor closed silently');
  if (confirmCalls.length !== 1) errs.push(`dirty route editor expected 1 discard question, got ${confirmCalls.length}`);
  else if (confirmCalls[0].opts.title !== 'Discard changes?') errs.push('route editor asked the wrong question');
  api._closeActionModalNow();
  // route editor saved (baseline refreshed) closes without asking
  confirmCalls.length = 0;
  api.openModal('MC Route: Y', '');
  api.set('_mcRouteEditor', { selected: ['aaaa'], pathHashMode: '1' });
  api.set('_mcRouteDraftBaseline', { selected: ['aaaa'], pathHashMode: '1' });
  api._resetActionModalDraft(api._mcRouteEditorDirty);
  api._markActionModalSaved(api._mcRouteEditorDirty);
  api.closeModal();
  if (actionModal.classList.contains('open')) errs.push('saved route editor did not close');
  if (confirmCalls.length) errs.push('saved route editor asked discard');
  return errs;
}

{
  const sb = makeDraftSandbox();
  const errs = dirtyEditorErrors(sb);
  assert(errs.length === 0, 'dirty editors: ' + errs.join('; '));
  console.log('ok: dirty editors ask "Discard changes?" [Keep editing] [Discard]; clean/reverted/saved close at once');

  // ARMED: a dirty MC route editor closing silently must FAIL the same check.
  const silent = makeDraftSandbox(block => block.replace('if (_actionModalDirty()) {', 'if (false && _actionModalDirty()) {'));
  const armErrs = dirtyEditorErrors(silent);
  assert(armErrs.some(m => /dirty MC route editor closed silently|dirty editor closed silently/.test(m)),
    'ARM: a dirty editor closing silently must fail the check');
  console.log('ok: ARM — a dirty MC route editor closing silently FAILS');
}

// Overlay / geofence draft cancel asks only when the draft changed.
{
  const draft0 = { mode: 'polygon', layerId: null, name: '', description: '', color: '#f59e0b', enabled: true,
    vertices: [{ lat: 1, lon: 1 }], center: null, radius_m: 0, finished: false, is_geofence: false,
    geofence: { enter: true, leave: true, notify_app: true, notify_browser: true, networks: 'both' } };
  let asked = [], discarded = 0;
  const code = [
    'let _mapLayerDraft = __draft; let _mapLayerDraftBaseline = "";',
    extractFunction(src, '_mapLayerDraftFingerprint'),
    extractFunction(src, 'cancelMapLayerDraft'),
    'return { fp: _mapLayerDraftFingerprint, cancel: cancelMapLayerDraft,',
    '  setDraft: v => { _mapLayerDraft = v; }, getDraft: () => _mapLayerDraft,',
    '  setBaseline: v => { _mapLayerDraftBaseline = v; } };',
  ].join('\n');
  const api = new Function('__draft', '_confirmDiscard', '_discardMapLayerDraft', code)(
    JSON.parse(JSON.stringify(draft0)), fn => asked.push(fn),
    () => { discarded++; api.setDraft(null); });
  api.setBaseline(api.fp());
  api.cancel();
  assert(discarded === 1 && asked.length === 0, 'unchanged overlay draft closes at once');
  api.setDraft({ ...api.getDraft(), name: 'Camp' });
  api.cancel();
  assert(asked.length === 1 && discarded === 1, 'changed overlay draft must ask Discard changes?');
  asked[0]();
  assert(discarded === 2 && api.getDraft() === null, 'Discard drops the overlay draft');
  console.log('ok: overlay/geofence draft cancel asks only when the draft changed');
}

// Static dirty hooks: every named editor participates.
assert(/openModal\('New Mark \/ Note'[\s\S]*?_markMarkerModalBaseline\(\)/.test(src),
  'Mark/Note creation must reset its dirty baseline');
assert(/openModal\('Edit Note'[\s\S]*?_markMarkerModalBaseline\(\)/.test(src),
  'Edit Note must reset its dirty baseline');
assert(/openModal\('Edit Mark'[\s\S]*?_markMarkerModalBaseline\(\)/.test(src),
  'Edit Mark must reset its dirty baseline');
assert(/function openMcRouteEditor[\s\S]*?_mcRouteDraftBaseline =[\s\S]*?_resetActionModalDraft\(_mcRouteEditorDirty\)/.test(src),
  'MC Route editor must track its baseline');
assert(/document\.getElementById\('action-modal'\)\.classList\.add\('open'\);\s*_modalResetScroll\(\);[\s\S]*?_resetActionModalDraft\(\);/.test(src),
  'MC remote manager must reset its dirty baseline');
assert(/function closeMapDM\(force = false\)[\s\S]*?_confirmDiscard/.test(src),
  'closing the map DM window with typed text must ask discard');
assert(!/setTimeout\(closeModal,/.test(src), 'successful saves must close the editor directly, never via the dirty check');
assert(/_activeTrPanel = null/.test(src), 'dynamic map panel close bookkeeping stays in place');
console.log('ok: all named editors (notes, marks, route, remote manager, overlay draft, map DM) track changes');

// ARMED: red hover on .btn-secondary must FAIL the CSS check.
{
  const bad = css.replace('.btn-secondary:hover { border-color: var(--muted); color: var(--text); }',
    '.btn-secondary:hover { border-color: var(--red); color: var(--red); }');
  assert(bad !== css, 'ARM setup: .btn-secondary:hover rule not found');
  assert(neutralHoverErrors(bad).some(e => /turns neutral buttons red/.test(e)),
    'ARM: red .btn-secondary hover must fail');
  console.log('ok: ARM — red .btn-secondary hover FAILS');
}

// ARMED: a dialog without the shell/size must FAIL the shell scan.
{
  const badTpl = tpl.replace('<div class="modal-box modal-sm">', '<div class="modal-box" style="width:321px">');
  assert(badTpl !== tpl, 'ARM setup: dialog shell markup not found');
  assert(modalShellErrors(badTpl).length > 0, 'ARM: a dialog without the shared shell/size must fail');
  console.log('ok: ARM — a dialog without the shell/size FAILS');
}

console.log('ok: S542 OM-X3 close/dismiss rule, discard protection, dialog shell, neutral hover, arms');
