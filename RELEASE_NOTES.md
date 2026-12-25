# OverMesh Release Notes

## 2026.12.25.1

### Added

- **Enter a repeater password from Ping.** Most repeaters let anyone log in as a guest, but some have a guest password. When a Ping's login gets no answer, the Ping panel now asks for the password (Password...), then pings again with it. It is saved for that repeater, in the same place as RPTR Manage's password, only after the repeater accepts it and only with Remember ticked. Leave it empty to clear it. OM Lite has the same.

### Fixed

- **Traces through a relay are explained properly.** Each hop is listed with its SNR. "It hears us / we hear it" is shown only when the repeater is a direct neighbour, because through a relay those numbers belong to the relay.
- **Route back** now follows the facts: it names a known stored route with its relays, says "0 hops (direct reply)" for a known zero-hop reply, and says "direct reply (hops not visible; no stored route)" when no stored route is known. The Hops and Route back rows agree.
- **Route back keeps multi-byte hops.** Radios set to 2-byte or 3-byte path hashes show the same relays in Route back and Hops as the radio stored.
- **A failed login keeps the stored route.** Ping still retries a direct login that got no reply once by flood. If that retry also gets no reply, the stored route is put back on the radio and in OM, so a wrong password or a silent repeater does not wipe a working route.
- **Fewer "no answer" sections on longer routes.** Ping now waits as long as the radio says the route needs, the login included (it used to give up after 12 s), and the other requests wait at least 1.5x the measured login time. Everything stays inside one 95 s Ping. A reply that arrives very quickly is no longer missed, and a reply that comes after the wait is noted in the log.
- **When Ping's time runs out**, later sections are not sent and say "Not sent: Ping time used up".
- **The login line** names the role the repeater gave (guest, read-only, read-write, admin), so a blank login on a repeater that knows you as admin no longer reads "blank guest login · admin".
- **Regions** show one chip per region.
- **"Not on the radio's contact list"** is no longer shown when OM's own list was just out of date: OM asks the radio first.
- **RPTR Manage's Read status** no longer claims it works without a password: it sends no login, so a repeater that wants one will not answer.

## 2026.12.23.1

### Fixed

- **Ping gets answers from repeaters.** A MeshCore repeater only answers someone who has logged in, so Ping never got a reply. Ping now logs in as a guest first (no password needed on most repeaters), or with the password you saved in RPTR Manage. A login answer proves the repeater hears you, even when OM has no route to it yet.
- **Renamed nodes keep their new name.** When a known contact adverts a new name, OM now takes it from the advert (after checking its signature), so you no longer have to delete the contact.
- **MT / MC unread dots** on the chat pills refresh every time you switch networks.

### Added

- **Ping shows what the repeater can tell without its admin password:** the SNR both ways (hears us / we hear it), battery in volts with a rough %, uptime, noise floor, packet counts, chip temperature, its neighbours, its name and owner text, its clock (flagged when it is wrong) and its flood regions. A summary line sits at the top. When something does not answer, its section says so.
- **Pings on the map.** With Traces on, a Ping is drawn going out and coming back.
- **Activity pop-ups stay open.** The path from an MC Activity entry and its pop-up stay while you move and zoom the map, until you press X or Esc. The pop-up (and the Ping result) can be resized from the bottom-right corner, and OM remembers the size.
- **OM Lite Ping** shows a short result line: reachable and the battery, or no answer.

### Changed

- The **Sense** button in the map pop-ups is now called **Details**. It shows what OM already knows about the node and sends nothing.
- One Ping per node at a time. A repeater answers only 4 requests without a login every 3 minutes, and Ping tells you when you hit that limit.

## 2026.12.17.2

### Changed

- **The shared-position pin looks like OM's own.** A position opened with Show on OM map now uses the same 📍 pin as Marks, and its map link follows your OSM / Google setting.

### Added

- **Keep a shared position.** The pin's popup has two buttons: **Note / Mark…** opens the Mark / Self Note dialog at that spot, filled in with who sent it and when, and **Add to Log** opens the Log filled in as a POSITION entry (the Log is shared with OPS-TOC). Nothing is saved until you press Save.

## 2026.12.17.1

### Added

- **Shared positions are clickable.** When an OM Lite handheld shares its GPS position in a chat, the message now shows two buttons instead of a raw link: **OSM** opens the spot on OpenStreetMap, and **Show on OM map** switches to the Map and drops a pin there with the sender, the time and the coordinates. The next shared position replaces the pin, and closing its popup removes it. Positions sent as plain "📍 lat, lon" get the button too.

## 2026.12.16.1

### Fixed

- **MeshCore firmware version.** The MeshCore Info section showed a bare number (the protocol code) as the firmware. It now shows the real version with the code beside it, for example "v1.18.0 · protocol 14", and a new Path hash row says how many bytes each hop uses.

## 2026.12.15.9

### Added

- **Info for every radio.** Settings > Meshtastic and Settings > MeshCore both start with an Info section for each radio: firmware, battery, uptime, noise floor, airtime and packet counts. The MeshCore values used to sit in the collapsed Device group. The Meshtastic values are new: the radio sends them every 15 minutes, and the refresh button asks for them at once without transmitting anything over the air.

## 2026.12.15.8

### Added

- **Neighbor Info settings for your MT radio.** Settings > Meshtastic has a Neighbor Info section: turn the module on or off, choose whether it sends its list over LoRa, and set how often (every 4 hours or more). Saving restarts the radio, so OverMesh asks first.

### Changed

- **Neighbour links on the map say when there is nothing to show.** With no neighbour reports received yet, the layer panel says so instead of staying silent.

## 2026.12.15.7

### Added

- **MT: heard via.** Meshtastic messages show which node passed them on, where the radio reports it: "via <name>", or "via ? (N candidates)" when the short relay code fits more than one node.
- **MT: who hears whom.** Nodes that run the Neighbor Info module report which nodes they hear directly. The node popup lists them with their signal ("Hears directly", "Heard directly by"), and the map layer panel can draw them as lines ("Neighbour links", off by default). OverMesh only listens for these reports and sends nothing.
- **MT radio details.** Settings > Meshtastic shows each radio's firmware version, hardware and role, and whether its own Neighbor Info module is on.

## 2026.12.15.6

### Added

- **Trace there and back.** The path editor has a "Trace there and back" button. It sends a small trace packet along the repeaters you picked and back the same way, then shows how well each link heard it (SNR), from you to the far end and back. If nothing comes back, it says the route broke somewhere. It only transmits when you press it, and it saves nothing.

## 2026.12.15.5

### Added

- **"Always flood" per contact.** The path editor has a switch that makes every DM and ping to that contact flood, with no stored route used.
- **"Use last heard path (reversed)"** in the path editor fills the editor with the path a contact's message last came by, turned around for sending. Nothing is saved until you press Save.

### Changed

- **DM ticks mean what they say.** ✓ means your radio sent the DM. ✓✓ means the recipient's radio confirmed it. "not confirmed" means no confirmation came in time; the message may still have arrived. Older DMs keep a single ✓, because until now that mark only meant "sent".
- **The main path of a message is the one OverMesh is surest about.** Packets that only arrived at the same moment are no longer shown as the message's path.

### Fixed

- **The path editor shows the route your radio really has.** It could show the path of a received message instead, in reverse order, and saving it would have stored that reversed route in the radio.

## 2026.12.15.4

### Changed

- **Your own MC node shows by its name** in Nodes, History and its contact card, the same way the Meshtastic radio's own node does. The map popups still mark both with YOU.

## 2026.12.15.3

### Added

- **Share my node.** Settings > MeshCore has a "Share my node" button for each radio: a meshcore:// link and a QR code that others can use to add your node. It works while the radio is connected.
- **Your own MC node is listed.** While connected, your MeshCore radio shows in Nodes, History and on the map, marked YOU, the same way the Meshtastic radio already did. It cannot be deleted, messaged or pinged by mistake.
- **Add a contact from <key:type:name>.** The Import contact field also accepts this form, for example when someone posts it in a channel.
- **Ticks on your channel messages.** A channel message you send shows ✓ once the radio has sent it, and "heard N×" when OverMesh hears repeaters pass it on. Channel messages have no delivery receipt, so this is how you can tell it went out. Older messages keep their dot.

### Changed

- **Bot replies:** the byte size and region read "2B, si" in both ack and test replies.

### Fixed

- **Bot replies and other sent messages show at once.** With a full message list (500 messages), a new sent message only appeared when the next message arrived.
- **MT chat history is there after an update or restart.** The page could load before the MT radio was ready and stay empty until you reloaded it.

## 2026.12.15.2

### Changed

- **Closing a DM tab asks first** ("Close DM"), in gold. Its messages are kept, and the tab comes back when that contact writes again.
- **The bell's Clear all clears at once**, with no question.
- **The bell follows what you read in Chat.** Opening a chat marks its message alerts as read. A message that arrives in the chat you are looking at no longer lights the bell; it is kept in the bell's history, already read.
- **The MT and MC switches on the Map, Nodes and History are "MT | MC" again**, in their network colours like on Sense. Both can be on.

### Fixed

- **An MC DM shows all its messages.** Sent messages stored with the contact's full key were missing from the DM tab.

## 2026.12.15.1

### Security

- **Names from the mesh are shown as text in OverMesh's questions and messages.** A node or channel name that contained web code could run it in your browser when you deleted that node. Names now always appear exactly as written.

### Changed

- **One kind of question for changes.** Anything that deletes or clears asks first, in red, with its own word on the button ("Delete channel", "Clear activity log", "Reboot node"). About a dozen actions that deleted on one click now ask. Questions that do not delete (such as Update) are no longer red. Closing a DM tab simply closes it.
- **Only risky switches ask.** Silent Running, login, turning a radio on or off, radio settings that change the RF, and the remote manager's commands ask before they act. Everyday preferences switch at once. Login can only be turned on once a password is set.
- **One way to close things.** Every window, menu and panel closes with its X, with Esc (the top one only) or by clicking outside. Closing an editor with unsaved changes asks "Discard changes?".
- **One message per action.** A save shows one short status line instead of several messages at once. Bot settings save as you change them.
- **Easier on a phone.** On touch screens, buttons and row actions are bigger and always visible. The desktop looks the same.
- **Keyboard.** Tabs and buttons can be reached with Tab and pressed with Enter or Space. Enter in a dialog only submits where it did before.
- **Send follows your accent colour**, with black or white text, whichever reads better.
- **Polar grid:** only N, E, S and W by default. The extra-lines switch adds the 30° lines and NE, SE, SW, NW.
- **Bot replies:** no more SNR and RSSI, which only describe the last hop. Ping shows the hop count; ack and test show the hops, the path byte size and the sender's region.

### Added

- **Click a hop to find it.** In the Sense paths and alternate paths, clicking a repeater's name jumps to it on the map. In Chat, clicking a hop opens the same menu as clicking a node's name.

### Fixed

- **MT chat channels show up right away** when you switch to MT. Before, they only appeared after pressing Refresh.

## 2026.12.13.13

### Changed

- **The dotted line under a trace is a little softer.** Same colour and size, at 70 % strength.

## 2026.12.13.12

### Fixed

- **A message trace starts at its sender again.** Since traces start right away, a message's trace could begin at the first repeater, because the packet reached the map a moment before the message that says who sent it. A message's trace now waits for that (usually a split second, at most 1.5 s) and then starts at the sender. Other packets still start at once.

## 2026.12.13.11

### Changed

- **Activity paths are even along their whole length.** The line no longer fades from the sender to the target; it is one strength and one width, and the arrows show the direction.
- **The dotted line under a trace is easier to see.** It now takes the colour of its trace and is stronger.

## 2026.12.13.10

### Changed

- **Clearer paths and guide lines.** Activity paths are less see-through: the fade from sender to target is now only a hint, and every repeater on a path glows equally (the end one is just bigger). The colour of a repeater's glow still shows its signal when known. The dotted line a trace runs on is easier to see.

## 2026.12.13.9

### Changed

- **Activity paths match the falling stars.** A path in Map/Sense MC activity now fades from the sender (faint, thin) to the target (bright, thick) with a soft glow, the repeaters look like the stars' heads, and the sender is a ring. Arrows stay, fewer and lighter, all pointing toward the target. A straight guess for an unknown path stays faint and dotted, and its arrows now point the way the packet went.

### Fixed

- **Traces start right away.** A heard packet is sent to the map the moment it arrives, so its trace starts together with the message instead of up to about 10 seconds later.

## 2026.12.13.8

### Changed

- **Traces look like falling stars.** Each trace now has a bright head with a soft glow and a long trail that fades toward the sender, instead of a short stub. On arrival the head fades and the trail slides into the target as it disappears. The dotted path line is now only a faint hint. The speed stays the same.

## 2026.12.13.7

### Added

- **LoRa log of everything heard.** Every packet the radios hear (MeshCore and Meshtastic), every decoded advert and every received message is written to a plain-text table, one file per day, in time order. Your own sent messages are not included. Settings, LoRa log: switch it on or off, choose how many days to keep (90 by default), and open the list of day files with "Open LoRa logs". Each file opens as plain text.

## 2026.12.13.6

### Fixed

- **Traces move at one calm speed.** Each trace used to get a fixed time per hop, so a path with long hops raced across the map while one with short hops crawled. Now every trace moves at the same speed on screen, a little slower than the fast ones were, with a tail of the same length.

### Changed

- **The whole path shows first.** A grey dotted line along the full path appears as soon as a packet is heard, and the trace then runs along it. Both fade out together.

## 2026.12.13.5

### Changed

- **Map/Sense Traces are on by default.** When Sense shows MeshCore with a radio connected, Traces start on. Switching them off with the Traces button is remembered, and so is switching them back on. After closing Sense or a radio reconnect, Traces come back on by themselves unless they were switched off.

## 2026.12.13.4

### Fixed

- **The bot no longer repeats itself so soon.** Replies used to be picked at random with no memory, so the same line could come back right away. Each reply list is now used like a shuffled deck: every line comes up once before any line returns, and a new round never starts with the line that just ended the last one. Ping, ack, test and dot each have 87 lines.

## 2026.12.13.3

### Changed

- **A few more replies and jokes.** Two more lines for ping, ack, test and dot, and three more shared jokes, including the deadpan "not the bot you are looking for" one. The texts are deliberately not listed here.

## 2026.12.13.2

### Changed

- **More replies on every trigger.** Five more lines each for ping, ack, test and dot, and five more jokes, in the same friendly voice, with a few extra winks for the curious. The texts are deliberately not listed here.

## 2026.12.13.1

### Fixed

- **An advert's path is the path it really took.** An advert's row in the activity log showed the route stored for that node (our route to it, sometimes set by hand) instead of the path the advert itself came in on. It now uses the copies this radio actually heard: the first copy draws the line, and copies that arrived by other repeaters are listed with it. When no copy was heard the row says "path ?" instead of guessing, and no line is drawn.
- **Hovering a repeater in Alternate paths no longer doubles the label.** The name was already on the map as part of the drawn path. Hovering now lifts and brightens that label instead of placing a second one on top of it.

## 2026.12.12.3

### Fixed

- **The warning mark sits where the path is unknown.** When a hop in the middle of a path has no known position, the mark now sits on the first known repeater after it, not on your radio at the end. The line also breaks at the right place on uneven paths.
- **No more double pong.** Ping replies no longer say pong twice. A few replies bring their own pong, on purpose.
- **Each network gets its own jokes.** Jokes about things only MeshCore has are told on MeshCore only, and Meshtastic got a few of its own.
- **MeshCore ping reports the signal**, like ack and test already did.

### Changed

- **More bot replies.** Ten more for ping, ack, test and dot each, and ten more jokes.

## 2026.12.12.2

### Fixed

- **No more "node seen" flood after a restart.** Every known Meshtastic node was announced again after OverMesh restarted. A node now counts as new only if this browser has never shown it.
- **No grid lines over the map.** With the page zoom above 100%, thin lines could show where map tiles meet. Tiles now overlap slightly and are drawn without the blending that turned the overlap white.
- **Alternate paths end at your radio.** When the sender's position is unknown, an alternate path now runs from its first known repeater to your radio, and the warning mark sits at the unknown sender end. Before, the line stopped at the last repeater with the mark on it.

### Changed

- **Repeater names on hover.** In the alternate paths list, hovering a repeater shows its name on the map.

## 2026.12.12.1

### Fixed

- **Messages that arrive while OverMesh is closed now show up.** When you open the page, each chat with new messages gets its dot, the Chat tab gets its dot, and each message goes to the bell. No sound and no pop-up. Each browser keeps its own record of what it has already shown.
- **Unread dots survive a reload.** MeshCore dots were lost on every reload, and so were the Meshtastic dots of the active radio.
- **Traces start at the sender.** A relayed message's trace now starts at the sender when its position is known, then follows the repeaters to your radio. Before, it started at the first repeater.

### Changed

- **Nodes that appeared while OverMesh was closed go to the bell** when you open the page, once each.
- **A missed message marks its chat even when that chat is on screen.** A dot clears when you open its chat. The Chat tab keeps its dot while any chat has new messages.

## 2026.12.02.6

### Changed

- **Bot references stay a wink.** A few replies named the author or the film outright, which spelled the joke out. They now stay inside the story.

## 2026.12.02.5

### Changed

- **Twenty more bot replies for every trigger word.** Ping, ack, test and dot now have 70 each, and there are 134 jokes. More variety: The Hitchhiker's Guide, Star Wars, Star Trek, Middle-earth and other films, plus mesh and field life.

## 2026.12.02.4

### Changed

- **A bunch more bot replies.** Ping, ack, test and dot now have 50 each, and there are 20 new jokes. Friendly, sometimes cheeky, with a nod to The Hitchhiker's Guide and Star Wars here and there.

## 2026.12.02.3

### Changed

- **Five more bot replies for every trigger word** (ping, ack, test, dot and joke), on the funnier side. Ping, ack, test and dot now have 35 each.

## 2026.12.02.2

### Changed

- **One ping reply reworded** at Filip's ask, so it stays friendly.

## 2026.12.02.1

### Changed

- **The bot has 30 different replies for ping, ack, test and a lone dot.** It picks one at random, so the same answer comes round less often. A few lines that read cold were rewritten to stay friendly, and some new ones borrow from The Hitchhiker's Guide to the Galaxy. Jokes keep their longer list.

## 2026.12.01.5

### Changed

- **The MeshCore bot answers sooner.** A reply to a message now waits 2 to 3 seconds instead of 3 to 5. The wait keeps the reply clear of the repeaters that rebroadcast the question; on CD's own records half of those echoes arrive within 2.5 seconds.
- **The count next to a remote collector's name says what it counts.** It read "N obs", which looked like the collector's buffer. It is how often OM's own radio has heard that node, so it now reads "OM heard it N×". The collector's buffer is still what RC OBS count asks for.

## 2026.12.01.4

### Fixed

- **MeshCore bot replies show once in the chat.** Since the bot's replies were saved (so a browser that was closed still sees them), each reply showed twice in a browser that was open at the time. The saved reply is now the one that is shown, live and after a reload, and old doubled copies kept in the browser are cleaned up on the next load.

### Changed

- **New bot jokes and more varied replies.** The joke list is rewritten: the ones that landed stay, the weak and repeated ones are gone, and there are new ones about repeaters, MeshCore, the field, solar power and the hobby. Ping, ack, test and the reply to a lone dot have more variety. Every reply now fits in one MeshCore message, label and signal report included.

## 2026.12.01.3

### Fixed

- **Chats open at the newest message.** Switching to a channel, a DM, another radio or back to the Chat page now always lands at the bottom, also when messages arrived while you were on another page. If you scrolled up to read older messages, a new message still does not pull you down.
- **Clicking an alert jumps to that message** in the MeshCore chat, instead of the newest one.

## 2026.12.01.2

### Fixed

- **The message next to the Share buttons clears when you change the OM Position source.** An old result (an error or "Sent") no longer stays next to the buttons as if it were about the new source.

## 2026.12.01.1

### Changed

- **Share with MT now and Share with MC now ask what to send.** In Settings › OM Position, both buttons now open a short question: **Cancel** (nothing is sent), **Radio only** (the radios get the position and send it with their next advert, as before), **Advert local** or **Advert flood** (the position is set and one advert goes out now). On Meshtastic, local means direct neighbours only (hop limit 0) and flood uses the radio's normal hop limit. The buttons can now share the hand-picked position too; automatic sharing still sends only a live GPS fix. If a MeshCore radio has location in adverts turned off, the question says so and offers to turn it on.

## 2026.11.22.2

### Fixed

- **The DM path row shows a newly learned path at once.** After Clear path, the next DM floods, and when it is acknowledged the radio stores the route it came back on. That new path now appears in the DM's path row as soon as the radio reports it, instead of the row showing "No stored path (flood)" until you switched tabs.

## 2026.11.22.1

### Added

- **Edit and Clear path in a MeshCore DM.** The row above the DM input that shows the stored path ("1 hop · c2aa") now has two buttons on the right. **Edit** opens the same route editor as the Nodes tab, map picker included, and the row shows the new path as soon as you save. **Clear path** asks first, then clears the stored path, so the next message floods and a new path is stored when one comes back. A contact with no stored path shows "No stored path (flood)" with Edit, so a path can be set from the DM too. Both buttons are off while the radio is disconnected.

## 2026.11.19.1

### Fixed

- **A MeshCore path with a shared repeater hash now picks the repeater that fits the route.** Two repeaters can share the same 2-byte hash (for example SI-LJ-Trnovo II in Ljubljana and Dioniso near Pordenone both use `86a8`). The map and the bot's hop list used to pick each hop on its own, so a path could jump to Italy and back. The whole path is now resolved as one route from our radio: the chain with the shortest believable legs wins, and hops with only one match stay as they are. A path with a hop we have no position for falls back to the old rule.

### Changed

- **The hop list shows each leg's distance** ("leg 41 km"), so a real detour through a far repeater reads as one.

## 2026.11.15.5

### Fixed

- **The Nodes screen fits the window now.** On a 1920-wide screen the table needed 1956 px, so the last column (Mute / Remove) was cut off at the right edge with no way to reach it; at smaller windows the whole page slid sideways. The row's action buttons wrap onto a second line when they must, the Name and Note columns have a ceiling and ellipsise, and the table scrolls inside its own panel instead of pushing the page. Measured before and after at 1920: 1956 -> 1885 px, 35 px to spare.
- **The top bar no longer drags the page wide.** Under 1300 px the Updated stamp hides, the Nodes toolbar's controls wrap, and the tabs move to their own line under the logo.


## 2026.11.15.4

### Changed

- **The MT Sense response log keeps its history.** Running Sense Mesh used to wipe the log and leave a "Listening…" line, so everything the previous run heard was gone. A run now adds a marker line with its start time, and the new responses stack above the old ones. The same packet is still never listed twice, and the log still stops at 200 rows.

## 2026.11.15.3

### Fixed

- **An alternate copy now draws even when its ends are unknown.** A copy used to need both the sender's position and our own radio's position before it could be drawn, so clicking one appeared to do nothing while the main path stayed on the map. When an end is missing the copy is now drawn from the repeaters it did record, and the line says relay chain only.
- **A click that cannot draw anything no longer stays silent.** The block reports what was missing, and the failed pick is not remembered, so tapping it again retries instead of doing nothing.

## 2026.11.15.2

### Changed

- **Choosing a path in the MC activity popup is a selection, not a hover.** Clicking an alternate copy now keeps its line on the map after the pointer leaves it, and the block you picked stays highlighted and says it is on the map.
- **The alternate list starts with a Main path entry.** Click it to go back and the drawn line returns to the message's own path. Until now, hovering an alternate and moving away also wiped the main path, which made the popup feel like the map had lost the message.

## 2026.11.15.1

### Added

- **Refresh from radio, on the Nodes tab.** The MeshCore section header now has a button that re-reads the radio's own contact list and takes its word for it. A contact the radio no longer holds stops being listed as "radio" and shows as "app only" instead. Nothing is deleted by a refresh.
- **The bot's replies now belong to the chat.** A MeshCore bot answer is written to the message archive, so it is still there after a reload or on a device that was switched off when the answer went out.

### Changed

- **MC activity rows say which channel a message came from.** Each chat row in the right hand panel carries a chip with the channel name, `CH n` when the channel has no name, or `DM` for a direct message. Every field the row had before is unchanged.
- **Pinging is quicker.** The legacy status request (command 27) is not implemented by current companion firmware and was being tried first on every ping. OverMesh remembers that answer per radio and goes straight to the binary status request.

### Fixed

- **"Delete from this radio" no longer fails with `ERR_CODE_NOT_FOUND`.** That answer means the radio did not hold the contact any more, which is exactly what the button was asking for. OverMesh used to keep such a contact listed as "radio" because a background refresh never shrinks that list. It now reconciles the state and says so plainly; the record stays in OverMesh as app only.
- **A leaked meshcore event task after a disconnect that timed out.** It showed up in the journal as `Task was destroyed but it is pending!`. The task is now cancelled explicitly whenever a radio is torn down, including after a failed connect.

## 2026.11.11.1

### Changed

- **Docs only, no code change.** The README and ABOUT.md are rewritten in a plainer voice. The README no longer claims traffic can be bridged between MT and MC (that feature was removed in 2026-10), and ABOUT.md now credits both AI helpers. The long dashes are gone from the public docs.

## 2026.11.07.1

### Changed

- **The Alert history panel has no × any more.** The bell's pop-up now carries only its title and **Clear all**; it closes when you tap anywhere else, and the bell toggles it. On an empty list the header is just the title.
- **Everything else keeps its close button.** This is a deliberate exception to the "one × on every surface" rule from 2026.11.06.5: dialogs, the chat hop list and the small map windows still have theirs.

## 2026.11.06.5

### Changed

- **Every pop-up, dialog and menu now looks like the same piece of the app.** One corner radius, one shadow for dialogs and a lighter one for bubbles on the map, one title size, and one close control: a bare × in the corner instead of a word, on every dialog that has one, including the four that had no close button at all.
- **The pop-ups on the map are dark now.** They were still the stock white ones; the app's dark theme for them had never applied. They now match the rest, with the same × in the corner.
- **The alerts panel gained an ×** beside Clear all, and the map's small windows, layer menu, legend, picture-in-picture frame and colour picker follow the same shape.

## 2026.11.06.4

### Changed

- **The chat hop list looks like the pop-up you get when you tap a repeater on the map.** An × in the corner instead of a Close button, the same rounded corners, shadow and spacing, a small MC or MT chip beside the title, and a smaller Show on map button. The dark panel stays, so it does not take the map pop-up's white background. The hops keep their order numbers.

## 2026.11.06.3

### Fixed

- **Messages missed while asleep reach the bell.** The alerts menu records them once each, with its badge, on MeshCore and Meshtastic, still with no sound and no pop-up.
- **A missed DM reopens its tab if you had closed it.**

## 2026.11.06.2

### Fixed

- **Messages arrive again after a laptop wakes, even when the live connection died silently.** The page could not tell its live feed was dead, and a laptop waking with the tab showing fired nothing that made it catch up. The server now sends a keepalive the page can see, and a watchdog replaces a dead feed and pulls the stored rows. The page does not reload, so text you are typing stays.
- **Messages missed while asleep show the unread dot and count on Chat,** on MeshCore and Meshtastic, without a sound or pop-up for the backlog.
- **A phone returning from another app no longer reloads every radio** unless it was away for 30 seconds or more.

## 2026.11.06.1

### Fixed

- **A chat hop badge lists the repeaters before the map.** Click or tap the hop
  count on a MeshCore or Meshtastic message to see the hops in order by name.
  A hop with no known name shows its raw id, and an ambiguous match says so.
  Direct and flood messages say they had no named repeaters. Show on map keeps
  the old click, and a mouse hover lists the names.
- **Alternate MeshCore message paths can be seen on the map.** Hover a copy in
  the Activity panel to draw it, click or tap to keep it. Hops with no known
  position are left out instead of being drawn in the wrong place.
- **The minimap can be moved with a finger, and its header buttons are finger
  sized.** The header bar dragged with a mouse only. It now uses the same pointer
  path as the resize grip, and Traces, Locate and Collapse are easier to hit
  with a finger.
- **The minimap stops polling when the page is hidden.** The Traces request kept
  running in a background tab or a phone on another app. It now stops when the
  page is hidden and resumes when it is shown.
- **The minimap own position keeps up with a live fix.** A GPS or local node
  position event moved the main map only, so the minimap could show the previous
  spot for up to 15 seconds. It now moves at once, and a lost fix removes the dot
  at once.
- **A MeshCore radio no longer shows its previous position after a reconnect.**
  The status event carries no coordinates, so the old ones stayed and the map
  marked the radio as current at its old spot. They are cleared on connect and
  filled again from the fresh status.
- **Messages that arrived while the page was asleep now appear without a
  reload.** The page pulls stored rows after a reconnect, on wake, on a back and
  forward cache restore and when the network comes back. MeshCore first, then
  Meshtastic. An evicted live feed now closes so the browser reconnects instead
  of staying silent.
- **The minimap shows your own position on MeshCore, Meshtastic and with a
  hand-picked position.** The connected MeshCore radio, the local Meshtastic node
  and the OM Position are drawn with the same markers the main map uses. Locate
  uses the same list.

## 2026.11.03.1

### Fixed

- **MeshCore contacts no longer vanish from the map after a refresh in Sense mode.** When a page reload landed in Sense, the app guessed "MeshCore not connected" before the radio's status had even arrived, switched the MeshCore map layer off, and could save Meshtastic over your MeshCore choice. The list still said 179 contacts while the map showed none. Now nothing reacts to a radio until its status has actually arrived, Sense never changes your saved map layers, and the Sense counter shows how many MeshCore markers are really drawn. (The same kind of guess was fixed once on 2026.10.16.16 and came back through other code paths; a test now replays this exact load order.)

### Changed

- **A newly added MeshCore radio no longer fills its own contact storage by itself.** "Auto-add heard contacts to the radio" now defaults to OFF: every heard contact is still saved in OverMesh, and goes to the radio only when you press "+ Radio" or switch the setting on. Radios that already have the setting keep it.

## 2026.10.16.17

### Fixed

- **Offline downloads no longer misjudge a locally-served map layer.** The check that runs before a download asked for a tile at the very corner of the world, which a regional map (Slovenia) simply does not contain, so a perfectly healthy layer served by OPS-TOC's local tile server would have been reported as failing. Now a locally-served layer is checked against **the tile server itself**: if it answers, the app tells you the tiles are already stored on the device (there is nothing to download), and if it does not, it names the local tile server that is not answering.
- The pre-download check also now tests **a tile the download actually needs**, so a limited/regional layer can no longer produce a misleading failure.

## 2026.10.16.16

### Fixed

- **Your MT/MC choice now survives a page reload.** Picking MeshCore in Chat and refreshing used to land back on Meshtastic. The cause was an internal guess: while one radio's status had not arrived yet, the app treated the other network as "not connected" and **saved** that guess over your choice, so every refresh went the same way. It now only reacts to a network that is confirmed absent, and never overwrites your choice with it. The Sense pill also shows the remembered network at load instead of always starting on MT.
- **Tile downloads now say why they fail**, instead of only how many failed. One probe tile per download reports the actual reason: the provider rejected the key, it is rate-limiting you, or it blocks browser downloads (no CORS header). The last one matters because such a layer still *displays* fine on the map while every download fails. Mid-download failures report the first reason too.

## 2026.10.16.15

### Fixed

- **Chat and Sense can no longer end up on different networks.** When a radio connects or disconnects, the MT/MC choice now moves *both* pills together. Before, the Sense side could switch on its own, leaving its pill highlighting a network the app was no longer on, and Chat disagreeing with it. Found in a bug sweep of everything shipped today.

## 2026.10.16.14

### Changed

- **History is kept by entry count again, not by age.** 1000 messages per Meshtastic radio, 2000 per MeshCore radio, 50 traceroutes and 150 in-app alerts, the limits that were always there. The 30-day rule now applies only to MeshCore **passive observations**, the one store that had no limit at all, and `app.log_retention_days` in the config sets that window (`0` keeps everything).
- Measured for the record: one Meshtastic message costs ~416 bytes and one MeshCore message ~659 bytes on disk, so the 1000-entry limit is about 400 KB per radio. The space was never the constraint.

### Fixed

- The first run of the 30-day rule this evening (VERSION 2026.10.16.13) deleted **931 Meshtastic messages** older than 30 days from the history. They are **not recoverable** (no backup of the message database exists), and this release makes sure the same rule can never touch message history again.

## 2026.10.16.13

### Added

- **Chat and the Sense panel now share one MT/MC choice.** Pick a network in either place and both follow, and the choice is remembered next time. The ordinary Map filter is deliberately left alone, so both networks can still be shown on the map at once.
- **History is now kept for 30 days and pruned automatically**, oldest first: messages (both networks), traceroute history, MeshCore passive observations, and the in-app alert log. Every prune is written to the log with what it removed. Position history keeps its own 1-year window because it feeds map tracks. Setting `log_retention_days` to `0` in `config.json` under `app` keeps everything for ever.
- **Silent Running now logs the bot commands it ignores** ("no reply sent"), so a silent bot is visible in the log instead of having to be inferred from the absence of a reply.

### Changed

- Log tables were previously bounded by count only (1000 MT / 2000 MC messages, 50 traceroutes, 150 in-app alerts), which capped size but not age.

## 2026.10.16.12

### Fixed

- On the Meshtastic side, **Sense Mesh** and **Active** now say why they do not work while Silent Running is on, with the same pop-up the MeshCore side uses ("Silent Running active…"), instead of doing nothing at all when clicked.
- **Passive** sensing is deliberately left working while silent: it only listens. Switching **Active** off is also always allowed, so Silent Running cannot trap a radio in the mode that keeps broadcasting.

## 2026.10.16.11

### Fixed

- The live Scan and Probe list no longer redraws rows under your mouse while it fills in. Hovering the panel pauses the list until you move away, and it catches up on everything that arrived; the countdown and counters keep ticking.

### Added

- A guard in the test suite itself: a test file that would never actually run now fails the build. One existing guard had been sitting there inert since it was written, which is why this exists.

## 2026.10.16.10

### Changed

- The map layer menu is grouped and ordered: the free maps first (OpenStreetMap, Esri Topo, Esri Streets, Esri Satellite, Esri Dark Gray, Esri Hillshade, OpenTopoMap), then the providers that need an API key, each under its own heading: Thunderforest, MapTiler, CARTO, Stadia Maps.
- **Esri Topo is the new default layer.** It needs no API key. A layer you chose yourself is kept as it is.

### Fixed

- Your Stadia Maps key is now part of the stored tile identity, as it already was for the other three providers. Before this, tiles cached while no key was set could keep showing after you pasted one, and two different keys would have shared cached tiles.
- The lite view defaulted to a CARTO layer that needs a key, and lite has no settings to enter one. It now defaults to Esri Topo as well, which is also available in its layer list.

## 2026.10.16.9

### Added

- Stadia Maps layers (Toner Lite, Toner Dark, Stamen Terrain, Stadia Outdoors) now have an API key field in Settings, like Thunderforest, MapTiler and CARTO. Stadia only allows keyless use from localhost, so an OverMesh reached through a domain or an IP address needs one.

### Fixed

- Layers that need a key now say so in the layer menu ("key needed"), and the star marker that Thunderforest and MapTiler layers carried is now on the CARTO and Stadia layers too, since they need a key as well.
- The Thunderforest note in Settings named two of its four layers; it names all four now.

## 2026.10.16.8

### Changed

- Scan and Probe results now appear the moment you press the button, instead of a minute later. While the radio listens, the panel shows what it hears as it arrives and counts the seconds down. If nothing has been heard yet it says so, and if the whole 60 seconds pass without an answer it says that too.

## 2026.10.16.7

### Changed

- Scan and Probe results now open in the same floating panel as the Last Heard list, at the bottom right. It stays open while you scroll the map, change tabs and use the rest of the app, and it can be scrolled itself.
- Clicking a name in the results opens the same node pop-up you get by clicking that node on the map, so DM, Ping, Manage, Map, Log and Note are one click away.
- Hovering a row pops its dot on the map and highlights the row, the same way hovering the node list on the Map/Sense tab does.

## 2026.10.16.6

### Added

- Scan and Probe now show what they found. When the 60 second window ends, a window opens listing every repeater and room server that answered the probe, then anything else heard during the scan. Each entry shows the signal we heard it on, how well it heard us, the hop count, and marks contacts that were seen for the first time in that scan.
- A Results button next to Scan and Probe reopens the last set of results, so the list can be read after the moment has passed.

### Changed

- The scan status line now reports the outcome, for example "Done: 3 results, 1 answered, 2 new", instead of only how many contacts were new.

## 2026.10.16.5

### Changed

- The reply strip at the bottom of Remote Manage now has an outline, a lighter background and a shadow, so it stands out from the panel behind it instead of blending into it.

## 2026.10.16.4

### Fixed

- The region list no longer shows a junk first entry. Every reply from the repeater starts with four header bytes, and those were being read as if they were a region name, which on this repeater appeared as ";j*". They are skipped now, and only real region names are kept.
- When the repeater does not answer a region request, the reply says why and what to do. It ignores region requests that do not arrive over a direct path, so trying once more usually works.

## 2026.10.16.3

### Changed

- Remote Manage now keeps the RPTR's answers in one place: a strip pinned to the bottom of the window. It shows the last four exchanges with the command and the time, the newest highlighted, and holds them until you press Clear. Field refreshes stay out of it, because those already fill a field of their own.
- The Regions section no longer prints a transcript of the commands it sent at the bottom. That moved into the reply strip, so the section reads shorter.

### Fixed

- An empty region read now explains itself. If the repeater does not answer the fast region request, the strip says whether it stayed silent, answered something unreadable, or could not be asked at all, and the read also asks the repeater's own region command and shows its answer word for word.

## 2026.10.16.2

### Changed

- Remote Manage, Regions, is rearranged so it reads in the order you ask things. The region list, home region and default scope come first, the Slovenia preset sits under them with a line saying exactly what it does, unscoped flood traffic gets its own allow and deny pair, and editing a single region moved into an advanced group you open only when you need it.
- The buttons say what they do: Put is now Add or update, Save is Save to RPTR, Home and Default are Set as home and Set as default, and the bare refresh arrow is Read regions.
- Reading the home region and the default scope shows the answer (Home: si, Default scope: si) next to the region list, instead of leaving it in the reply box.

### Fixed

- Deny flood and Remove region can now be used from Remote Manage. Both were accepted by the server but had no button anywhere, so they could not be reached at all. Remove asks for confirmation first.
- Remote Manage no longer writes "Can't determine destination type ... Assuming it's a repeater" on every command. The destination is described fully now, so a room server is addressed as a room server rather than as a repeater.

## 2026.10.16.1

### Changed

- OverMesh no longer advertises on its own. Adverts are now manual only: the Advert button, Scan, and a managed repeater's own advert are the only ones that go out. If a ping to a node that has never heard us comes back empty, press Advert once and ping again. Pings are also 1 to 2 seconds faster, because the adverts they used to send first are gone.

### Fixed

- Remote Manage works again. Every command it sent was failing before it left the app, so Set buttons, the region presets and the Home/Default reads all did nothing. Name, position, radio settings, adverts and region commands now reach the repeater.
- Regions can be read again. The Regions part of Remote Manage has a read button that lists the region names the repeater itself has, and it needs no admin password. Region changes (put, allow flood, deny flood, home, default, save) now actually reach the repeater.
- Silent Running really stops transmissions now. It is enforced where the bytes leave, not only when you press the button, so a Scan or a Ping that was already under way can no longer put a packet on the air after you switch it on.
- Silent Running also covers a radio that was away. Turning it on silences a radio that is unplugged or rebooting as soon as it comes back, and turning it off hands such a radio its own setting back instead of switching transmitting on for a radio Silent Running never touched.

## 2026.10.11.2

### Fixed

- Messages heard directly from a nearby radio no longer show a "path likely" badge when OverMesh can confirm the packet.

## 2026.10.11.1

This is a housekeeping release. There is nothing new to learn, but a lot of small things that were wrong, unclear or quietly broken are now fixed.

### Fixed

- On-screen text no longer contains em dashes. The long dashes used in labels, tooltips, pop-ups and error messages are gone, so the interface reads cleanly and the same way everywhere.
- Settings toggles now treat the text "false" as off. A caller sending a boolean as text (curl, Home Assistant, a script) used to switch the flag on no matter what it said.
- Silent Running now also blocks GPS pushes and automatic GPS pushes, matching every other transmit path.
- The Automation Bridge works while a login is enabled. It was answering 401 before its own token was ever checked, which broke the documented Home Assistant setup.
- The Sense button on cooldown now shows the remaining time instead of doing nothing visible.
- Ignore and Mute now report a failure instead of changing the row locally and then snapping back on the next refresh.
- A failed map DM send keeps your typed text and shows what went wrong.
- Chat and map send errors now show the server's own message instead of raw JSON.
- OM Lite Log import works again. It was uploading a file the server could not read.
- The OM Lite Sense toggle no longer starts inverted and now follows the server's actual state.
- Bad input to passive-observation cleanup and contact notes now returns a clear 400 instead of an error page.

### New and improved

- A yellow update banner across the top of the page tells you when a newer OverMesh release is available, showing the available and installed versions, an "Open updates" button and a dismiss X. Dismissal is remembered per release, so silencing one release does not hide the next one. OM Lite shows the same banner.
- The New Mark / Self Note dialog is network-aware. On a MeshCore-only map it offers just the Self Note tab, because MeshCore has no waypoint message; on Meshtastic it shows the "Mark (MT waypoint)" tab. The Self Note tab can also add the note to the Log.
- The MeshCore message badge is now honest about how sure OverMesh is that it matched a received packet to a message. It says "path unconfirmed" when the packet could not be confirmed, instead of showing a confidence that was almost always low.

### Removed

- The parked Cross-system forwarding feature has been removed. It was never enabled, so nothing changes for a normal install, and a stored cross configuration key is simply ignored from now on.
- Three dead API endpoints, a do-nothing "RC collector obs count" alert toggle, and two vendored JavaScript files that nothing referenced were removed.

---

## Earlier notes

This is the point where OverMesh stops being just the older Meshtastic dashboard with some MeshCore work around it, and becomes the real MT plus MC app.

The main change is simple: Meshtastic and MeshCore now live in one interface and are treated as equal parts of the same tool. The app is still local first, still self-hosted, and still built around real radio use.

Linux is still the strongest target and the most natural fit for attached radios and cyberdeck-style use, but the install path is also being cleaned up so OverMesh is easier to run natively on Windows and macOS.

## Highlights

Cross-system work is now real and usable. OverMesh can mirror traffic one way between MT and MC, or bridge it both ways. Rules can be saved, filtered by sender, and clearly tagged so forwarded traffic does not look like a normal local message.

MeshCore is no longer treated like a secondary panel on an MT app. It now has proper chat tabs, DM tabs, delivery state, bot support, Sense activity, map and Nodes parity work, and better heard-recently logic that matches how MC actually behaves.

Meshtastic and MeshCore now feel much closer as one product. A long consistency sweep cleaned up labels, map actions, contact and node handling, unread indicators, notifications, and a lot of the small UI mismatches that made the app feel uneven before.

## New and improved

MC bot support was expanded, including better channel-scoped replies, so a bot response stays where it belongs instead of leaking into every MC channel view.

In-app notifications were added for new messages, new nodes, and nodes seen again after a long gap, with settings toggles and calmer styling so they stay useful instead of noisy.

Per-channel history cleanup is now available in Settings on both sides, so MT and MC channel history can be cleared without wiping unrelated data.

Cross-system forwarding gained recent message dedupe, clearer tagging, saved rule editing, per-rule enable and disable, better target matching for direct commands, and a cleaner rule layout.

MC map and Sense behavior was tightened up, including node list jumps from map popups, more consistent last seen handling, and better live updates from pings and activity.

Message metadata got cleaner too. MT messages now show time without repeating the date on every line, and both systems can show SNR in the message meta when it is available, with MC treated as observed data rather than guaranteed packet metadata.

## Current shape

Mirror means one-way monitoring or copying from one system to the other.

Bridge means a two-way linked path between one MT channel and one MC channel.

Every forwarded message is clearly marked with the source system, original sender, and source channel, so relayed traffic does not pretend to be native local traffic.

## Still not in scope

DM bridging is not implemented yet.

Cross system forwarding is still channel to channel, not arbitrary message routing.

Some MC metadata is still best effort, especially where MeshCore does not expose the same packet detail as Meshtastic.
