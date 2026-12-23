// S555-R: OM Lite's MC Ping must call /ping and show an honest one-line result.
//
// Armed:
//   * if lite.js still calls /statusreq or shows "Status req sent" / "MC ping
//     sent" without checking the reply -> FAILS;
//   * if _mcLitePingLine reports "Reachable" for No reply / needs a login /
//     error, or drops the dB / battery V line -> FAILS.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/lite.js'), 'utf8');

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}

// The MC Ping branch calls the /ping route and never the reply-blind statusreq.
assert(src.includes('/ping/${encodeURIComponent(id)}'),
  'OM Lite MC Ping must call /api/mc/<radio>/ping/<node>');
assert(!src.includes('/statusreq/'),
  'OM Lite must not call the old reply-blind /statusreq endpoint');
assert(!src.includes('Status req sent'),
  'the old blind "Status req sent" line must be gone');
assert(!src.includes("'MC ping sent'"),
  'the old blind "MC ping sent" activity line must be gone');
assert(src.includes('_mcLitePingLine(d)'),
  'the ping result must be rendered through _mcLitePingLine');

const m = src.match(/function _mcLitePingLine\(d\) \{[\s\S]*?\n\}/);
assert(m, '_mcLitePingLine() not found in lite.js');
const line = new Function(`${m[0]}; return _mcLitePingLine;`)();

assert(line({
  reachable: true, status_state: 'ok',
  login: { ok: true, reply: { reply_snr: 8.26 } },
  status: { bat: 3900 },
}) === 'Reachable at 8.3 dB · 3.90 V',
  'connected guest login + status must give "Reachable at X dB · V"');

assert(line({
  reachable: true, status_state: 'no_answer',
  trace: { it_hears_us_snr: 6.5 },
  telemetry: { battery_v: 3.91 },
}) === 'Reachable at 6.5 dB · 3.91 V',
  'trace SNR + telemetry battery must be used when status/login SNR absent');

assert(line({ reachable: true, status_state: 'ok' }) === 'Reachable',
  'reachable with no signal/battery must say just Reachable (never invent values)');

assert(line({ reachable: false }) === 'No reply',
  'unreachable must say No reply, never Reachable');

assert(line({
  reachable: false, status_state: 'login_no_answer_unreachable',
  login: { ok: false, source: 'guest' },
}) === 'No answer: the repeater did not hear us, or it has a guest password.',
  'silent guest login with nothing else answering must use the unreachable wording');

assert(line({
  reachable: true, status_state: 'login_no_answer_reachable',
  login: { ok: false, source: 'guest' },
}) === 'No answer to the guest login: this repeater most likely has a guest password. Status needs a login.',
  'silent guest login after another step proved reachability must use the most-likely wording');

assert(line({
  reachable: true, status_state: 'saved_login_no_answer',
  login: { ok: false, source: 'saved' },
}) === 'No answer to the saved login (wrong password, or not heard).',
  'silent saved login must use the saved-login wording');

assert(!line({
  reachable: true, status_state: 'login_no_answer_reachable',
  login: { ok: false, source: 'guest' },
}).toLowerCase().includes('refused'),
  'a silent login must never be called refused');

assert(line({ error: 'boom' }) === 'No reply',
  'a server error must not claim Reachable');

console.log('ok: S555-R Lite MC Ping honest one-line result');
