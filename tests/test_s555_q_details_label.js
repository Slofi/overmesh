// S555-Q (Filip): the "Sense" button in the MC map pop-ups is renamed to
// "Details" — it only opens the Sense side panel with this node's card selected
// and transmits nothing. The Sense panel / "Sense Mesh" feature keeps its name.
//
// Pinned:
//  - both MC map pop-up builders (cluster item and single marker) carry
//    label "Details" and title "Show what OM knows about this node in the side panel";
//  - their onclick still only selects the card in the Sense side panel (no send);
//  - the old "Select in Sense panel" / ">Sense<" pop-up button is gone;
//  - no MT pop-up has the old Sense button either;
//  - the toolbar Sense button and "Sense Mesh" text are untouched;
//  - the help tables name the new Details button.
const fs = require('fs');
const path = require('path');
const REPO = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'static/js/app.js'), 'utf8');
const tpl = fs.readFileSync(path.join(REPO, 'templates/index.html'), 'utf8');

function assert(cond, msg) {
  if (!cond) {
    console.error('FAIL: ' + msg);
    process.exit(1);
  }
}

const DETAIL_TITLE = 'Show what OM knows about this node in the side panel';

// Both MC map pop-up builders (cluster + single marker) use the new label/title.
const detailsButtons = [...src.matchAll(/<button class="map-popup-btn" title="([^"]*)" onclick="([^"]*)">Details<\/button>/g)];
const popupDetails = detailsButtons.filter(m => /selectMcSenseContact\(/.test(m[2]));
assert(popupDetails.length === 2,
  `expected 2 MC map-popup Details buttons calling selectMcSenseContact, got ${popupDetails.length}`);
for (const m of popupDetails) {
  assert(m[1] === DETAIL_TITLE, `Details title must be "${DETAIL_TITLE}", got "${m[1]}"`);
  assert(!/doMcPing\(|fetch\(|doMcStatusReq\(|statusreq/.test(m[2]),
    'the Details button must only open the side panel (no ping/status transmission)');
  assert(/toggleSensePanel\(true\)/.test(m[2]) && /switchSenseNet\('mc'\)/.test(m[2]),
    'Details must open the MC side panel');
}
assert(!src.includes('title="Select in Sense panel"'),
  'the old "Select in Sense panel" pop-up button must be gone');
assert(!/>Sense<\/button>/.test(src),
  'no map-pop-up may still be labelled Sense (only the toolbar button keeps that name)');

// The MT map pop-ups never had the Sense button; pin that no MT twin slipped in.
for (const m of src.matchAll(/<button class="map-popup-btn"[^>]*>Sense<\/button>/g)) {
  assert(false, 'found a map popup still labelled Sense: ' + m[0]);
}

// Toolbar / feature names stay as requested.
assert(/<button type="button" class="btn"\s+id="map-btn-sense" onclick="toggleSensePanel\(true\)"[^>]*>Sense<\/button>/.test(tpl),
  'the toolbar Sense button must keep its name');
assert(src.includes("document.getElementById('sense-btn').textContent = 'Sense Mesh';"),
  'the "Sense Mesh" feature button must keep its name');

// Help tables name the new Details button and no longer imply the popup Sense button.
assert((src.match(/\['Details', 'Show what OM knows about this node in the side panel\.'\]/g) || []).length >= 2,
  'help tables (MC Contacts and MC Map) must document the Details button');
assert(src.includes("For a repeater or room server, Ping logs in first"),
  'help text must explain the S555-R login-first repeater Ping flow');
assert(src.includes("skipped: needs a direct route"),
  'help text must explain that anonymous info is skipped without a direct route');
assert(!src.includes("Select in Sense panel"),
  'no help or source text should name the old popup Sense action');

console.log('ok: S555-Q Details label');
