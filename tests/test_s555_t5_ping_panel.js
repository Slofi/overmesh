// S555-T5: Ping panel wording follows the MeshCore packet facts.
//
// Runs the real app.js Ping render functions against a fake DOM:
//  - a relayed TRACE shows every hop ("us -> relay -7.0 dB ..."), the summary
//    says "Trace via <relay>", and nowhere claims "it hears us / we hear it";
//  - a DIRECT reply with path '' never reads as zero hops / 'direct':
//    Route back says "stored route (hops not visible in a direct reply)"
//    with "via <relay>", Hops shows the stored/trace count (or unknown) and
//    Route type no longer says bare DIRECT;
//  - region names render as separate chips (real RegionMap::exportNamesTo
//    comma list + the glued '*name' form);
//  - a blank login returning admin permissions is labelled "known to this
//    repeater as admin", never "blank guest login · admin";
//  - MCU temperature 0.0 °C is kept (firmware omits unsupported channels
//    rather than reporting 0.0); absent shows '-';
//  - a timed-out section reports its wait ("no answer within 12 s").
//
// Armed: without the T5 helpers/wording every check below FAILS.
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

function extractFunction(text, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(text);
  assert(m, `${name}() not found in app.js`);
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

const fnNames = [
  '_mcPingTargetType', '_mcPingResponderTarget', '_mcPingFmtRtt',
  '_mcPingFmtSnrSigned', '_mcPingFmtWait', '_mcPingWaitSuffix',
  '_mcPingTraceIsRelayed', '_mcPingTraceHopText', '_mcPingTraceVia',
  '_mcPingLoginLabel', '_mcPingStoredRelays', '_mcPingRouteBackInfo',
  '_mcPingBatPctFromMv', '_mcPingBatPctFromV', '_mcPingFmtUptimeShort',
  '_mcPingRegionsHtml', '_mcPingClockUtc', '_mcPingClockHtml',
  '_mcPingSummaryText', '_mcPingTelemetryHtml', '_mcPingNeighboursHtml',
  '_mcPingCompanionHtml', '_mcPingStatusRowsHtml', '_mcPingRenderResult',
];
const fnSource = fnNames.map(n => extractFunction(src, n)).join('\n\n');

function buildHarness(contacts = {}) {
  const els = {};
  const mkEl = id => ({
    id, style: {}, dataset: {}, innerHTML: '', textContent: '',
    classList: { contains: () => false, toggle: () => {} },
  });
  for (const id of ['mc-statusreq-panel', 'mc-statusreq-title', 'mc-statusreq-body']) {
    els[id] = mkEl(id);
  }
  const document = { getElementById: id => els[id] || null };
  const localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
  const state = { contacts };
  const code = [
    'let _mcStatusReqPending = null;',
    'let _mcPingPathActive = false;',
    'let _mcRxTracesOn = true;',
    'let _mcSenseLogEntries = [];',
    'const leafletMap = {};',
    'function escHtml(s) { return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }',
    'function jsSafe(s) { return String(s == null ? "" : s); }',
    'function mcPathHopLabel(n) { return Number(n) === 0 ? "direct" : `${n} hops`; }',
    'function _mcDetailApplySize() {}',
    'function showMcHoverPath() {}',
    'function _mcStartPingTrace() {}',
    'function _mcRemotePasswordKey(pk, rid) { return `mcRemotePassword:${rid || ""}:${(pk || "").slice(0,12)}`; }',
    'function findMcContactByKeyPrefix(pk) {',
    '  const p = String(pk || "").toLowerCase();',
    '  for (const k of Object.keys(state.contacts || {})) {',
    '    if (k.toLowerCase().startsWith(p)) return state.contacts[k];',
    '  }',
    '  return null;',
    '}',
    'function _mcSenseRadioPos() { return [46.0, 14.0]; }',
    'function decodeMcPath() { return null; }',
    'function decodeMcEventPath() { return null; }',
    'function decodeMcRelayPath() { return null; }',
    'function _mcRxLaunch() {}',
    'function _mcAddPingLogEntry(data, contact, pathResult) { _mcSenseLogEntries.unshift({ kind: "ping", pathResult: null }); return 0; }',
    'function _mcInlineHopPathHtml(entry, pathResult, idx, fallback) { return fallback ? escHtml(fallback) : "-"; }',
    'function _mcLogHopListHtml() { return ""; }',
    'function _mcUpdateContactLastSeen() {}',
    'function _mcTraceProbeButton() { return ""; }',
    fnSource,
    'return { state, render: _mcPingRenderResult, summary: _mcPingSummaryText, regions: _mcPingRegionsHtml, telemetry: _mcPingTelemetryHtml, loginLabel: _mcPingLoginLabel };',
  ].join('\n');
  const api = new Function('document', 'localStorage', 'state', code)(document, localStorage, state);
  return { api, els };
}

const CONTACTS = {
  'ead8bbbb': { adv_name: 'SI-LJ Askerceva', full_key: 'ead8' + 'bb'.repeat(30), latitude: 46.05, longitude: 14.05 },
  '6736aaaa': { adv_name: 'SI-Krim', full_key: '6736' + 'aa'.repeat(30), latitude: 46.1, longitude: 14.1, type: 2, out_path_len: 1, out_path: 'ead8', out_path_hash_size: 2 },
  'aabbccddeeff': { adv_name: 'SI-Krim', full_key: '6736' + 'aa'.repeat(30), latitude: 46.1, longitude: 14.1, type: 2, out_path_len: 1, out_path: 'ead8', out_path_hash_size: 2 },
};

function textOf(html) {
  return html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
}

// 1. Relay relayed trace -> per-hop list + "Trace via ..." + no hears-us claim.
{
  const H = buildHarness(CONTACTS);
  const hopText = 'us → SI-LJ Askerceva -7.0 dB · SI-LJ Askerceva → SI-Krim -10.3 dB · '
    + 'SI-Krim → SI-LJ Askerceva +1.5 dB · SI-LJ Askerceva → us +7.0 dB';
  const d = {
    ok: true, radio_id: 'r1', pubkey_pre: '6736aaaa', reachable: true,
    trace: {
      state: 'ok', sent: true, relayed: true, direct_neighbour: false,
      relays: [{ hash: 'ead8', name: 'SI-LJ Askerceva' }],
      via_text: 'SI-LJ Askerceva', hop_text: hopText,
      hops: [
        { from: 'us', to: 'SI-LJ Askerceva', snr: -7.0 },
        { from: 'SI-LJ Askerceva', to: 'SI-Krim', snr: -10.25 },
        { from: 'SI-Krim', to: 'SI-LJ Askerceva', snr: 1.5 },
        { from: 'SI-LJ Askerceva', to: 'us', snr: 7.0 },
      ],
      it_hears_us_snr: null, we_hear_it_snr: null, path: [],
    },
    login: { ok: true, source: 'guest', is_admin: true, acl_permissions: 3 },
    reply: { reply_captured: true, reply_path: '', reply_path_len: 0, reply_path_hash_size: 2,
             reply_rssi: -105, reply_snr: 6.75, reply_route_type: 'DIRECT' },
    request: { out_path: 'ead8', out_path_len: 1, out_path_hash_size: 2, direct: true, flood: false },
    route_after_login: { out_path: 'ead8', out_path_len: 1, out_path_hash_size: 2, direct: true },
    status_state: 'no_answer', status: null,
    status_error: 'No answer to the status request.', status_wait_s: 12,
    login_reply: {},
    anonymous: {
      state: 'ok',
      owner: { state: 'ok', name: 'SI-Krim', owner: '' },
      clock: { state: 'ok', clock: 1700000000, delta_s: 0, wrong: false, source: 'owner' },
      regions: { state: 'ok', names: ['*', 'sisi-notsi-goreueurope'] },
    },
    telemetry_state: 'no_answer', telemetry: null,
    telemetry_error: 'No answer to the telemetry request.', telemetry_wait_s: 12,
    neighbours_state: 'no_answer', neighbours: null,
    neighbours_error: 'No answer to the neighbours request.', neighbours_wait_s: 12,
  };
  H.api.render(d, '6736aaaa', 'r1', 'SI-Krim', CONTACTS['6736aaaa'], false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  const text = textOf(html);
  assert(text.includes(hopText), 'panel must list every hop with names and SNRs: ' + text);
  assert(text.includes('Trace via SI-LJ Askerceva'), 'summary must say Trace via <relay>');
  assert(!text.includes('It hears us') && !text.includes('we hear it') && !text.includes('Hears us'),
    'a relayed trace must never claim it hears us / we hear it');
  assert(text.includes('blank login · known to this repeater as admin'),
    'blank ACL admin login must be labelled known to this repeater as admin');
  assert(!text.includes('blank guest login'), 'never imply the guest password gave admin');

  // Direct reply rows: no bare direct / zero hops.
  assert(text.includes('stored route (hops not visible in a direct reply)'),
    'Route back must say stored route (hops not visible in a direct reply)');
  assert(text.includes('via SI-LJ Askerceva'), 'Route back must name the stored relay');
  assert(text.includes('1 hop via SI-LJ Askerceva'), 'Hops must show the stored/trace count + via');
  assert(!/Route type\s*:?\s*DIRECT\s/.test(text) && !text.includes('Route type : DIRECT'),
    'Route type must not show bare DIRECT for a direct-routed reply');
  assert(!/Hops\s*:?\s*direct\b/i.test(text), 'Hops must never be "direct" meaning zero hops');
  assert(!/>direct</i.test(html), 'panel must never render a bare direct hop count');

  // Regions as separate chips.
  assert(/<span[^>]*>\*<\/span>/.test(html), 'wildcard region is its own chip');
  assert(/<span[^>]*>sisi-notsi-goreueurope<\/span>/.test(html), 'region name is its own chip');
  assert(!/>\*sisi-notsi-goreueurope</.test(html), 'regions must not be one glued chip');

  // Timed-out sections report their wait.
  assert(text.includes('no answer within 12 s'),
    'timed-out sections must report their wait time: ' + text);
  assert((text.match(/no answer within 12 s/g) || []).length >= 3,
    'status, telemetry and neighbours waits each reported');
}

// 2. Route info helper fallback (no backend route_back field) + unknown hops.
{
  const H = buildHarness(CONTACTS);
  const info = H.api.loginLabel({ ok: true, source: 'guest', is_admin: false, acl_permissions: 1 });
  assert(info === 'blank login · read-only', 'read-only ACL login label');
  const info2 = H.api.loginLabel({ ok: true, source: 'guest', is_admin: false, acl_permissions: 0 });
  assert(info2 === 'blank login · guest', 'blank guest login label');
  const info3 = H.api.loginLabel({ ok: true, source: 'saved', is_admin: true, acl_permissions: 3 });
  assert(info3 === 'saved login · admin', 'saved admin login label');

  const d = {
    ok: true, radio_id: 'r1', pubkey_pre: '6736aaaa', reachable: true,
    login: { ok: true, source: 'guest', is_admin: false, acl_permissions: 0,
             reply: { reply_captured: true, reply_path: '', reply_path_len: 0,
                      reply_path_hash_size: 2, reply_snr: 6.75, reply_rssi: -105,
                      reply_route_type: 'DIRECT' } },
    reply: { reply_captured: true, reply_path: '', reply_path_len: 0, reply_path_hash_size: 2,
             reply_snr: 6.75, reply_rssi: -105, reply_route_type: 'DIRECT' },
    request: { out_path: 'ead8', out_path_len: 1, out_path_hash_size: 2, direct: true, flood: false },
    route_after_login: { out_path: 'ead8', out_path_len: 1, out_path_hash_size: 2, direct: true },
    status_state: 'ok', status: { bat: 4170, uptime: 3600 },
    anonymous: { state: 'skipped', owner: { state: 'skipped' }, clock: { state: 'skipped' }, regions: { state: 'skipped' } },
    telemetry_state: 'ok',
    telemetry: { state: 'ok', battery_v: 4.17, mcu_temp_c: 0.0 },
  };
  H.api.render(d, '6736aaaa', 'r1', 'SI-Krim', CONTACTS['6736aaaa'], false);
  const html = H.els['mc-statusreq-body'].innerHTML;
  const text = textOf(html);
  assert(text.includes('via SI-LJ Askerceva'),
    'login proof + route back must name the stored relay: ' + text);
  assert(text.includes('1 hop via SI-LJ Askerceva') || text.includes('1 hop'),
    'stored out_path gives the hop count even with an empty direct reply path');
  assert(!/route\s+direct\b/i.test(text), 'login proof must not call the reply route direct');
  assert(text.includes('MCU temperature 0.0 °C'),
    '0.0 °C is kept as reported by this board');
  assert(!text.includes('not reported by this board'),
    'source does not prove 0.0 means unsupported');
}

// 3. Absent temperature channel shows '-', never 0.0.
{
  const H = buildHarness(CONTACTS);
  const html = H.api.telemetry({ state: 'ok', battery_v: 4.17, mcu_temp_c: null }, 'ok', null);
  assert(html.includes('MCU temperature -'), 'absent temperature channel shows -');
  assert(!html.includes('0.0 °C'), 'absent temperature must not become 0.0 °C');
  assert(!html.includes('not reported by this board'), 'no unsupported-board claim');
  const zero = H.api.telemetry({ state: 'ok', battery_v: 4.17, mcu_temp_c: 0.0 }, 'ok', null);
  assert(zero.includes('MCU temperature 0.0 °C'), 'reported 0.0 °C is kept');
}

// 4. Regions string input is split defensively into chips too.
{
  const H = buildHarness(CONTACTS);
  const html = H.api.regions({ state: 'ok', names: '*,sisi-notsi-goreueurope' });
  assert(/>\*<\/span>/.test(html) && />sisi-notsi-goreueurope<\/span>/.test(html),
    'comma-separated names string renders as separate chips');
}

console.log('ok: S555-T5 Ping panel (relayed trace hops, direct reply labels, region chips, ACL login label, temperature rule, wait times)');
