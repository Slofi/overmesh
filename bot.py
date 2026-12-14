import hashlib
import hmac
import json
import logging
import math
import os
import random
import re
import tempfile
import threading
import time
from datetime import datetime

from config import CONFIG, CONFIG_LOCK, DATA_DIR
from db import save_message, save_mc_message
from helpers import (
    _next_msg_id, push_to_sse,
    _radio_id_for_iface,
    get_node_name, get_node_short_name,
    get_node_data,
)
from state import (
    connections, connections_lock,
    chat_messages, chat_lock,
    bot_activity, bot_activity_lock,
    _bot_config_cache, _bot_config_cache_lock,
    _motd_last_sent_per_radio, _motd_event,
)

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

BOT_CONFIG_PATH = os.path.join(DATA_DIR, "bot_config.json")

BOT_CONFIG_DEFAULTS = {
    "enabled": False,
    "bot_label": "OM Bot Ljubljana",
    "listen_channels": [0],
    "commands": {
        "ping":   {"enabled": True,  "respond_via": "same"},
        "ack":    {"enabled": True,  "respond_via": "same"},
        "test":   {"enabled": True,  "respond_via": "same"},
        "sitrep": {"enabled": True,  "respond_via": "same"},
        "cmd":    {"enabled": True,  "respond_via": "same"},
        "motd":   {"enabled": False, "respond_via": "same"},
        "joke":   {"enabled": True,  "respond_via": "same"},
        "dot":    {"enabled": True,  "respond_via": "same"},
        "relay":  {"enabled": True,  "respond_via": "dm", "relay_mode": "dm", "relay_channel": 0},
    },
    "motd": {
        "enabled": False,
        "mode": "interval",
        "interval_hours": 4,
        "fixed_time": "08:00",
        "message": "",
        "channels": [],
    },
}

# S529 (Claude, at Filip's ask): ONE home per reply list, used by BOTH the Meshtastic and the MeshCore
# builders. Budgets (bytes, emoji count 4) keep a reply inside one 160-byte MeshCore message after the
# [label], a channel sender name and the hop/byte/scope info: jokes <= 100, ping/test <= 55, ack <= 50, dot <= 80
# (pinned by tests/test_bot_texts.py, with no duplicates and no em dashes).
# Jokes: mesh, MeshCore, radio, field and hobby humour, plus a few about the bot itself.
BOT_JOKES = [
    "Why don't mesh nodes play poker? They always broadcast their hand.",
    'I tried to tell a LoRa joke, but it got lost in transmission.',
    "How do hams say goodbye? 73. Saying 'later' wastes bandwidth.",
    'Why was the SDR dongle so happy? Outstanding reception.',
    'Why do mesh nodes make terrible gossips? They repeat everything to everyone.',
    'Two hams talking is a QSO. Three is a net. A hundred is a pile-up.',
    "What's a Raspberry Pi's biggest fear? SD card corruption at 3 AM.",
    "A mesh network's worst nightmare? A partition. Nobody talks to anyone.",
    'Why does the Faraday cage never get any texts? It blocks everyone.',
    "What's the difference between a ham and a pizza? A pizza can feed a family of four.",
    'Why did the packet take the long route? Hop-timism.',
    "LoRa's dating profile: long range, slow but steady, low maintenance.",
    'Why did the Yagi go on a diet? Too much gain.',
    'The coax and the antenna broke up. It was a bad match from the start.',
    'Why did the SMA connector go to therapy? Attachment issues.',
    "A ham's favourite film: The Silence of the Bands.",
    'Why did the GPS need glasses? Poor satellite geometry.',
    'What do you call a node at 0% battery? A very expensive paperweight.',
    'The Yagi left the dipole. Said it wanted someone more directional.',
    "What did the oscilloscope say at the party? I see what you're putting out.",
    'What do you call a node with perfect timing? Crystal-controlled.',
    'Why did the node ignore the ping? It was on do-not-disturb.',
    'My repeater and I have a lot in common. We repeat what we hear and take no responsibility.',
    'I asked the repeater for directions. It said: hop on.',
    'Why do repeaters never win arguments? They only repeat the other side.',
    "Why was the repeater tired? It carried everyone's conversations all night.",
    "Why don't repeaters take holidays? Someone has to keep the gossip flowing.",
    'Why did the message take nine hops? It wanted to see the country.',
    'Two nodes walk into a bar. The third one hears about it four seconds later.',
    'The mesh is like a rumour: it gets there eventually, slightly changed.',
    'A mesh with one node is called a diary.',
    "Zero hops means you're talking to your neighbour. More than most people manage.",
    'A message without an ACK is like a postcard. You hope it arrived.',
    'Spreading factor 12: for when you have something to say and all day to say it.',
    'SF7 is quick and stays close. SF12 is slow and goes far. Pick your personality.',
    'Why is the LoRa radio so calm? Spread spectrum. Nothing gets to it.',
    'Coax is like small talk: every metre you add, you lose a little more.',
    'The best antenna is the one you actually put up.',
    'Line of sight is a state of mind. Also of terrain.',
    'Every hill is a repeater site if you believe hard enough.',
    'My antenna has more gain than my savings account.',
    "What's the range of my node? Depends on the hill and who's asking.",
    "Duty cycle limits: the mesh's way of saying that's enough talking for now.",
    "I don't always transmit. But when I do, the duty cycle is watching.",
    "Why are radio people bad at secrets? They're always on the air.",
    "Hams don't argue. They have a frank exchange of views on 40 metres.",
    "Ham radio: where 'just one more antenna' is a lifestyle.",
    'SWR 1:1 on the first try. Said nobody, ever.',
    'Why did the dummy load feel useless? All that power and nothing to say.',
    'What do you call a solar node in November? Optimistic.',
    'Solar node in winter: three hours of sun, twenty-one hours of hope.',
    'Battery at 12%. The node is fine. The operator is not.',
    'My node is weatherproof. The enclosure is a work in progress.',
    'Silicone, zip ties and hope: the three pillars of every field install.',
    'Heat shrink fixes everything. Except bad soldering. Mostly.',
    'Why did the LiPo go to court? It swelled up and became a problem.',
    "A good field kit has one of everything and two of the cable you'll lose.",
    "Rain on the mast? That's not weather, that's an enclosure test.",
    'Why did the node climb the mountain? Somebody said the coverage was better up there.',
    'Why did the GPS point to the ocean? It was dreaming of 0, 0.',
    'Null Island: the busiest place on every unconfigured map.',
    "Where do new nodes go on holiday? Null Island. Everyone's been.",
    'My position is shared to five decimals. My plans for the weekend, not so much.',
    'The difference between a hobby and an obsession? About four more nodes.',
    "Nobody needs eleven nodes. That's why I have twelve.",
    "Mesh rule one: if it worked yesterday, don't touch it today.",
    'Mesh rule two: you will touch it today.',
    'How many mesh people to change a bulb? One, plus three to say it works on their firmware.',
    "My node's uptime is longer than any of my New Year's resolutions.",
    'Firmware update available. Translation: your evening plans have changed.',
    'Bluetooth pairing: the hardest part of off-grid communication.',
    'Why did the node reboot? It needed a moment to think about its choices.',
    "I named my node. Now I can't reflash it without feeling guilty.",
    'Every mesh has one node called Test. It is never a test.',
    "The mesh doesn't need the internet. That's the whole point. Mostly.",
    'This joke travelled several hops to reach you. Please laugh accordingly.',
    "This joke cost about a second of airtime. Worth it? Don't answer that.",
    'If you can read this, the mesh works. Please clap quietly to save airtime.',
    'What do you call a repeater that tells jokes? Me. Hello.',
    "I'm a bot on a mesh network. My jokes have range, not quality.",
    'Bot rule: one joke per request. The mesh has suffered enough.',
    'Ping me for a pong, joke me for a joke. Simple life.',
    "A packet walks into a bar. Barman: we don't serve your type. Packet: I'm just passing through.",
    'Why did the antenna get invited to every party? It picked up everything.',
    'I asked my repeater how it felt. It said: same as you, just louder.',
    "Why did the node pack a towel? A hitchhiker said it's the most useful thing you can carry.",
    "My node has 99 problems. It's still counting the hops to number 100.",
    "Luke, I am your repeater. Nooo, that's impossible! Search your path, Luke.",
    "Do or do not, there is no try. Unless it's a direct message. Then there are retries.",
    'A long time ago, in a mesh far, far away, a packet was still on its way.',
    "Why don't Jedi need repeaters? The Force has excellent coverage.",
    'I find your lack of antenna disturbing. (Every Sith at a field day.)',
    'Use the Force, Luke. Or a better antenna. Both work, one is cheaper.',
    "These aren't the nodes you're looking for. (Every node behind a hill.)",
    'Infinite Improbability Drive: what it takes for a new node to connect on the first try.',
    'Vogon poetry is the third worst in the universe. First place: a log file at 3 AM.',
    'Arthur Dent never got the hang of Thursdays. I never got the hang of firmware updates.',
    'The Babel fish: the original protocol bridge. No config files required.',
    'Marvin would make a great repeater. Brain the size of a planet, forwarding packets all day.',
    'Self-hosting: when the server goes down, you know exactly who to blame.',
    'Flashlight people and mesh people are alike: there is always one more model to try.',
    'So long, and thanks for all the packets.',
    'The mesh is mostly harmless. The firmware updates, less so.',
    'HAL 9000 never opened the pod bay doors. My node never opens port 80. We understand each other.',
    'Starfleet has subspace radio. We have LoRa and a hill. Same vibe, smaller budget.',
    "Yoda's repeater config: forward all packets, you must. Ask questions later, you will.",
    "Help me, Obi-Wan Kenobi, you're my only hop. (Every node at the edge of coverage.)",
    'Mr Spock on LoRa range: highly illogical. And yet it works.',
    'Doc Brown needed 1.21 gigawatts. A mesh node needs 0.1 watts and a sunny day.',
    'Red pill or blue pill? Mesh people take the antenna and see how far it goes.',
    "This repeater isn't dead. It's resting. Lovely plumage, too.",
    'Every mesh has a Gandalf: old, always on, and nothing passes without its say.',
    'A hoopy frood always knows where the towel is. A good operator, where the charger is.',
    "The packets hung in the air in much the same way that bricks don't. Hence repeaters.",
    'Time is an illusion. Packet arrival time, doubly so.',
    'Why did the stormtrooper buy a mesh node? He heard it could reach distant targets.',
    'Live long and prosper. Or at least long range and low power.',
    'Bilbo went there and back again. So did my packet, via nine repeaters.',
    # S541 (Claude, Filip: "add some more while there")
    "Why did the repeater sit on the hill? Someone told it the view was worth every hop.",
    "Why did the dipole get a promotion? It was outstanding in its field.",
    "Long messages on LoRa build character. Mostly the patience kind.",
    "Why did the node bring a ladder? It heard the signal was on a higher level.",
    "The internet went down. The mesh didn't notice.",
    "Solar panel to battery: see you in the morning. Battery: if I make it.",
    "Why do mesh nodes never get lost? They always know their next hop.",
    "My repeater has more friends than me. To be fair, it listens better.",
    "Self-hosted, self-powered, self-explanatory. Two out of three isn't bad.",
    "There's no place like 127.0.0.1. Unless you're on the mesh, then it's the next hill.",
    "Our budget meeting was in a basement. The coffee was terrible, the files were excellent.",
    "Every unexplained packet is one filing cabinet away from a theory.",
    "The truth is in the logs. The logs are redacted.",
    "I asked for a second opinion. It arrived in the same envelope.",
    "Redacted, stamped, filed, and still funny.",
    "Never tell me the odds. Tell me the SNR instead.",
    "The Death Star had one exhaust port. Your route has three, and one is a repeater.",
    "You came in that thing? It still had a signal.",
]

# S541 (Filip: "BOT replies to MT and MC ... each system correct reply"): jokes about something only
# one network has. MeshCore picks from BOT_JOKES + BOT_JOKES_MC, Meshtastic from BOT_JOKES + BOT_JOKES_MT.
BOT_JOKES_MC = [
    "A flood advert walks into a bar. Then into every other bar in the region.",
    "MeshCore repeaters don't gossip. They forward everything and pretend they didn't read it.",
    "Why did the companion node bring a repeater to the party? It couldn't reach anyone alone.",
    "Room servers: a group chat that remembers everything you ever said.",
    "I set my node to flood. Now the whole region knows my battery level.",
    "Advert sent. Waiting for the mesh to notice me. High school all over again.",
    "A watched node never adverts.",
    "R2-D2 carried the whole Death Star plans in one go. Show-off. We get 160 bytes.",
    "Han shot first. My node adverts first. Both are still up for debate.",
    "Deep Thought took 7.5 million years to answer. Still quicker than some flood adverts.",
    "Don't Panic. Also, don't flood advert every minute. Mostly the second one.",
    "Why did Gandalf block the bridge? Somebody tried to flood advert across it.",
    "Why did the Borg switch to MeshCore? Resistance on the coax was getting too high.",
    "The Falcon did the Kessel Run in 12 parsecs. My flood advert did it in 12 hops.",
    "I love flood adverts. I love the whooshing sound they make as they go by.",
    "My node's advert is like Groot: it says the same thing every time, and we love it anyway.",
]

BOT_JOKES_MT = [
    "LongFast: the name promises two things. The mesh delivers one, on a good day.",
    "Hop limit 3: because some messages should stay among friends.",
    "My node sent its nodeinfo again. Yes, we remember you. We always do.",
    "Channel utilization at 40%. The mesh politely asks everyone to breathe in.",
    "Why did the router node get promoted? It rebroadcast everything and never complained.",
    "Meshtastic and MQTT walk into a bar. The whole internet hears about it.",
    "My Meshtastic node has three settings: on, off, and why is it rebooting.",
    "R2-D2 carried the Death Star plans in one go. Show-off. We get about 200 bytes.",
]
# ping -> "PONG | <line>"
BOT_PING_LINES = [
    'Still here, and glad you asked.',
    'Not dead yet.',
    'Present and accounted for.',
    'You rang?',
    'Did someone say ping?',
    'Responding as trained.',
    'Alive and well.',
    'Mesh is alive!',
    'Roger that, I exist.',
    'Beep, Boop, Bop, still a bot.',
    'Oh, you noticed me!',
    'Here!',
    'Awake. Mostly.',
    'Up and listening.',
    'Hearing you fine.',
    "This one's on the house.",
    "Here. I don't get out much.",
    'Still on, still listening.',
    'Reporting for duty.',
    "Yes, I'm here. I didn't miss your message.",
    'Here and smiling. In spirit, anyway.',
    'Alive. Caffeine not required.',
    "Don't panic. I'm here.",
    'Mostly harmless, fully awake.',
    'Here, and I know where my towel is.',
    'So long, and thanks for the ping!',
    'Listening. The answer is still 42.',
    'Here! Thanks for checking on me.',
    'Your ping made it. So did I.',
    'Here, keeping the mesh company.',
    'Here. Oh no, not again, said the bowl of petunias.',
    "I'd stand up, but I'm a bot. Here anyway!",
    'Pong! My one move, and I nail it every time.',
    'Here, pretending this is a busy day.',
    'Here! I was just practising my pong.',
    "This is not the bot you're looking for. Kidding, it is!",
    "The Force is strong with this mesh.",
    'Here. Share and Enjoy!',
    'Brain the size of a planet, and I get to pong. Fun!',
    'Pong! Faster than the Kessel Run. Well, almost.',
    'Here. I have a good feeling about this.',
    'Pong from the far side of the mesh.',
    'Present. Made the jump to lightspeed for you.',
    'Here! Running on solar and good vibes.',
    "Self-hosted, home-grown, still here.",
    'Here. Stay on target... stay on target...',
    'Here! Your ping arrived in one piece.',
    'Here. The moka pot is on, figuratively.',
    'Here, with a full battery and a fuller heart.',
    "May the mesh be with you.",
    "I'm sorry Dave, I'm afraid I can.",
    "I'll be back. Actually, I never left.",
    "Engaged. Make it so.",
    "Live long and prosper.",
    "You shall not... oh, it's a ping. Come in, then.",
    'Pong! Great Scott, that was quick.',
    'Here. I know kung fu. And pong.',
    "Resistance to pinging is futile.",
    "Nobody expects a fast reply.",
    "Elementary, my dear operator.",
    "Here! Phone home? No need, I'm on the mesh.",
    "To infinity, and the next repeater!",
    'Here, like a good flashlight: always on low.',
    'Present! No cloud was involved in this reply.',
    'Here, off-grid and on time.',
    'Pong, hand-delivered by tiny radio waves.',
    'Here! Somewhere a repeater just smiled.',
    "One does not simply ping without a reply.",
    "Bigger on the inside, honestly.",
    "The spice must flow, and so must packets.",
    # S541 (Claude, Filip: "add some more while there")
    "Signal in, smile out. Same as always.",
    "Fresh from the repeater, still warm.",
    "Answering from behind a very tall hill.",
    "No ping goes unanswered on my watch.",
    "Present. Tea in one hand, antenna in the other.",
    "Your ping: received, admired, returned.",
    "Returned to sender, with love.",
    "I've seen things you wouldn't believe. Also your ping.",
    "Who you gonna call? This node, apparently.",
    "Pong! Served with topspin.",
    "Signal received. The file stays open.",
    "Even the basement heard that one.",
    "No anomalies. Slightly disappointed.",
    "That ping was not a weather balloon.",
    "Trust the packet, not the witness.",
    "I am not the BOT you are looking for.",
    "A ping from the Outer Rim. Welcome.",
]
# ack
BOT_ACK_LINES = [
    'Ack to you!',
    'Copy that!',
    'Acknowledged',
    'Received!',
    'Loud and clear',
    'Message received, filing it away',
    'Got it, doing nothing about it',
    'Confirmed. Mostly.',
    '10-4, good buddy',
    'Wilco',
    'Copy, over',
    'Got it, thanks',
    'Noted. In pencil.',
    'Roger, roger',
    'Ack. The mesh delivered.',
    'Received and appreciated',
    'Ack, safe and sound',
    "Ack! Don't panic, it arrived",
    'Received, logged, appreciated',
    'Copy. Thanks for the message!',
    'Got it, towel and all',
    'Ack. Mostly harmless, fully received',
    'Received with a friendly wave',
    'Ack, the mesh says hi back',
    'Message in, smile out',
    'Got it, it made the trip',
    "Copy that, you're coming through",
    'Ack! Nice and clean',
    'Received. Have a good one!',
    'Ack, filed under Good News',
    'Ack! Your message has been hugged',
    'Received. I read it twice, it was that good',
    'Ack! The mesh did a little dance',
    'Got it. Framing it for the wall',
    'Ack: stamped, approved, mildly admired',
    'Ack. May the Force be with your message',
    'Got it. Share and Enjoy!',
    'Received. These are the bytes you sent',
    'Ack! Not a single byte panicked',
    'Received, I have. Ack, I do',
    'Ack! Kept safer than the Death Star plans',
    'Got it, no Vogon poetry detected',
    'Message received. Improbably fast, too',
    'Ack! Delivered by the finest repeaters',
    'Got it. Filed, sorted, smiled at',
    'Ack, with greetings from all the hops',
    'Ack! This one made the jump to hyperspace',
    'Received. Lovely message, five stars',
    'Ack. No droids were harmed',
    'Copy! The mesh is in a good mood today',
    'Ack. Make it so',
    'Got it. Live long and prosper',
    'Ack. Message terminated. Kindly.',
    'Copy. Great Scott, that was fast',
    'Ack! You shall pass',
    'Received. Elementary, my dear sender',
    "Ack. It's a trap! No, just a nice message",
    'Got it. The packet abides',
    'Ack! Nobody expects the Mesh Acknowledgement',
    'Received. Shiny!',
    'Ack. One ACK to rule them all',
    'Got it. Resistance was futile',
    'Ack. Houston, no problem here',
    'Received. Engage the happy dance',
    'Ack, signed, sealed, delivered',
    'Copy that. Mischief managed',
    'Received. Phasers set to friendly',
    'Ack! Beam me another one, Scotty',
    'Got it. The eagle has landed',
    'Ack! Delivered by owl. Well, by LoRa',
    # S541 (Claude, Filip: "add some more while there")
    "Got it. Tucked in safe and warm",
    "Ack. Your bytes are in good hands",
    "Received. Hop, hop, hooray",
    "Ack! Signed by every repeater on the way",
    "Copy. I'll treasure it like a spare battery",
    "Got it. Chewie says hi",
    "Ack. That message has a nice ring to it",
    "Received. Ten out of ten, would ack again",
    "Ack. The packet has landed, crew is fine",
    "Got it. Safe as a towel in a dry bag",
    "Noted. Somewhere in a locked drawer.",
    "Acknowledged, and happily unclassified.",
    "Copy that. No black oil on it.",
    "Logged before the evidence vanished.",
    "Ack. The file was already open.",
    "Ack. The odds were in your favour.",
    "Received, and no bounty on this packet.",
]
# test
BOT_TEST_LINES = [
    'Roger that!',
    'Testing 1, 2, 3',
    'Read you loud and clear',
    'Signal received',
    'Loud and clear',
    'Coming through loud and hot',
    'Heard you, and happy to report it',
    'Five by five',
    'Is this thing on? Yes, yes it is',
    'Transmission received, sanity intact',
    'Strength 5, readability 5',
    'Clear as a bell',
    'Your signal is better than my day',
    'Mesh works, miracles do happen',
    'Test passed. Your radio works',
    "You're on the air",
    'Clear copy',
    'Good signal, good test',
    'Test received, grade: A',
    "Test complete. Don't panic, it works",
    'Test result: 42. Also, it works',
    'Mostly harmless, fully readable',
    'Your radio and I are on speaking terms',
    'Received. You can put the towel away',
    'Test received, the mesh approves',
    'Coming in nice and clean',
    'Got your test, sending a wave back',
    'Test heard, all systems friendly',
    'Signal solid, operator excellent',
    'Test OK. Carry on, good work',
    'Test passed. The Babel fish got every word',
    'Loud, clear, and slightly handsome',
    'Test received. Your radio deserves a biscuit',
    'Test OK. Somewhere a repeater is very proud',
    'Signal so clear I can see my reflection',
    'Test OK. The Force is strong with your radio',
    'Received. I find your lack of static pleasing',
    'Test passed. Improbably well, actually',
    'Five by five. Even Marvin would be impressed',
    'Test received. Stay on target, all good',
    'Your signal: crisp as a Bohinj morning',
    'Clear copy, all the way to Tatooine',
    'Test complete. Not a single packet panicked',
    'Loud and clear. Your antenna is doing great',
    "Test OK. This is the signal you're looking for",
    'Received. The mesh says hi, and well done',
    'Test heard over hill and repeater',
    'Signal check: far better than Vogon poetry',
    'Test passed. Self-hosted and proud of it',
    'Strong signal. The Death Star would be jealous',
    'Test OK. Your signal has the high ground',
    'Hello there! Test received, loud and clear',
    'Test OK. Signal power level: over 9000',
    'Test received. Make it so, Number One',
    'Clear as dilithium. Test passed',
    'Test passed. Great Scott, 1.21 gigawatts!',
    'You shall pass. This test, anyway',
    'Ground control to Major Tom: all good',
    'Test heard. The Matrix has you, in a good way',
    'Test received. Smooth as a fresh SMA thread',
    'Signal check: shiny, captain',
    'Test OK. Even a stormtrooper would hit this one',
    'Test passed with flying colours and tiny packets',
    'Received. Your antenna is clearly a high achiever',
    'Test OK. Off-grid and on point',
    'Test received. No need to call the eagles',
    'Test OK. Ludicrous speed not required',
    'Received. Strength 5, wit 5, charm 5',
    'Test received. Beam quality: Scotty-certified',
    'Test OK. Your signal sparks joy',
    # S541 (Claude, Filip: "add some more while there")
    "Test OK. Your signal has excellent manners",
    "Received. The waterfall looks lovely today",
    "Test passed. Even the noise floor is impressed",
    "Loud and clear from here to the next ridge",
    "Test OK. Packets arriving in tidy little rows",
    "Received. Your radio has the right stuff",
    "Test heard. Somebody give that antenna a raise",
    "Clear as a crisp winter morning on Krvavec",
    "Test OK. Zero static, full marks",
    "Received. Your SNR made my day",
    "All systems normal. Suspiciously normal.",
    "The probe came back with a clean sheet.",
    "Nothing paranormal. Yet.",
    "Sample collected. Second opinion pending.",
    "Lone Gunmen would have graphed it.",
    "Diagnostics clear. The Falcon would be jealous.",
    "All clear. Even the padawan approves.",
]
# a lone "." -> "<eyes> <line>"
BOT_DOT_LINES = [
    'Yes, I can see your . there ;)',
    'Ah, a lone dot. Minimalist.',
    'Received one (1) dot. Processing...',
    'A dot! The mesh carried it with dignity.',
    'Your . arrived safely. Was it worth it? ;)',
    '10-4, dot received.',
    'One dot, no context. Noted.',
    "That's the whole message? Bold choice.",
    'The mesh works! Proven by a dot.',
    'Dot acknowledged. Over and out.',
    'I see your . and raise you a reply.',
    'Short, sweet, and 100% LoRa.',
    'A dot. The haiku of mesh messages.',
    'Full stop received. End of story?',
    'One dot, delivered across the mesh. Logistics at its finest.',
    'Dot detected. Mesh status: alive.',
    'A single dot. Rated: mostly harmless.',
    "Dot received. Don't panic, it's only punctuation.",
    'One dot. The answer is 42, the question is still a mystery.',
    'Got your dot. Keeping it safe, next to my towel.',
    'A dot! Short messages save airtime. Thank you.',
    'Dot spotted. Hello to you too!',
    'That dot travelled far to say hi. Hi back!',
    'One small dot for you, one giant hop for the mesh.',
    'Dot logged. Every great story starts somewhere.',
    "A dot! I'll take it as a friendly wave.",
    'Your dot made it. The mesh is proud of it.',
    'Dot received. Waiting eagerly for the sequel.',
    'One dot. Morse code fans approve.',
    'A tiny dot with a big journey. Welcome!',
    'A dot! The mesh carried it like a tiny, precious egg.',
    'Dot received. Framed and hung in the server room.',
    'One dot. Deep Thought is still working out what it means.',
    "A dot! In Morse that's an E. E for excellent.",
    'Your dot joins my collection. The other one was lonely.',
    "A dot. This is not the full stop you're looking for. Or is it?",
    'One dot received. The Force guided it here.',
    'A dot! Small, but so was Yoda, and look at him.',
    "Dot logged. Marvin says it's the best dot he's seen all day. High praise.",
    'A single dot, delivered with improbable precision.',
    'Dot received. Somewhere a Vogon is writing a poem about it. Sorry in advance.',
    'A dot! Pocket-sized, like a good EDC knife.',
    'One dot, zero drama. Perfect mesh etiquette.',
    "A dot. I've seen whole conversations say less. Nicely done.",
    'Dot received. It made the trip in under twelve parsecs.',
    'A dot! Minimal airtime, maximum style.',
    'Your dot arrived. The repeaters passed it along with care.',
    'Dot spotted. A tiny lumen in the mesh.',
    'A dot. Brief, friendly, and absolutely no Vogon poetry.',
    'One dot. Wise, this message is.',
    "A dot. I'm sorry Dave, I'm afraid I can't read more into it.",
    'One dot. Fascinating. (One eyebrow raised.)',
    'A dot! Great Scott, it travelled through time to get here.',
    'A dot! Even a hobbit could carry this one to Mordor.',
    'Dot received. The Matrix glitched? No, just a dot.',
    'A dot. In space no one can hear you dot. On the mesh, we all can.',
    "A dot! That's no moon. It's a dot.",
    "One dot. I've got a bad feeling about how short this is. Kidding!",
    "Dot received. Ground control confirms: it's a dot.",
    "A dot! Bigger on the inside, I'm sure.",
    'One dot, no cookies, no trackers. The way the mesh likes it.',
    'A dot! Like a pixel of pure friendship.',
    'Dot received. Packed lighter than an ultralight hiker.',
    'A dot. The most efficient sentence ever written. No notes.',
    'Dot received. My CPU spent half a microsecond enjoying it.',
    "A dot. I'll be back... with a reply. Here it is.",
    'One dot. Live long and punctuate.',
    "Dot received. It's dangerous to go alone, so here's a reply.",
    'A dot. Achievement unlocked: shortest message of the day.',
    'One dot. The spice must flow, and so must the dots.',
    # S541 (Claude, Filip: "add some more while there")
    "One dot. The quietest hello on the mesh, and still a hello.",
    "A dot! I'll pin it on the map of tiny things.",
    "Dot received. Small packet, big heart.",
    "A dot. Even the duty cycle didn't notice that one.",
    "One dot. Somewhere a repeater forwarded it with great ceremony.",
    "A dot! Punctuation, travelling light.",
    "Dot received. I'd reply with a dot, but that felt too easy.",
    "A dot. Dense with meaning, light on bytes.",
    "One dot. Even a droid could read that one, and it did.",
    "A dot! Like a little lighthouse blink across the mesh.",
    "A single dot. File it under unexplained.",
    "Dot received. The archive is delighted.",
    "Small dot, big questions.",
    "By morning this dot will be a legend.",
    "Confirmed by a source I cannot name.",
    "A dot. This is the way.",
    "One dot, scruffy-looking, but it arrived.",
]

# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

_RADIO_ID_RE = re.compile(r'^[a-zA-Z0-9_\-]{1,64}$')



# S541 (Filip, 2026-12-13: "twice now I got the same response to a '.'"): random.choice picks
# with no memory, so a line could come back at once (15:42 and 15:43 got the same one). Each
# table is now dealt like a shuffled deck: every line once, in random order, before any line
# returns, and a new round never starts with the line that ended the last one. One deck per
# table (shared by both networks; the jokes have one per network, their tables differ). Bot
# replies run on worker threads, hence the lock. A restart deals fresh decks.
_BOT_DECKS = {}
_BOT_DECKS_LOCK = threading.Lock()


def bot_line(deck, lines):
    lines = tuple(lines)
    if not lines:
        raise IndexError("bot_line: empty table")
    with _BOT_DECKS_LOCK:
        state = _BOT_DECKS.get(deck)
        if state is None or state["lines"] != lines:
            state = {"lines": lines, "left": [], "last": None}
            _BOT_DECKS[deck] = state
        if not state["left"]:
            order = list(lines)
            random.shuffle(order)
            # lines are dealt from the END: keep the last one dealt away from the next deal
            if len(order) > 1 and order[-1] == state["last"]:
                order[0], order[-1] = order[-1], order[0]
            state["left"] = order
        line = state["left"].pop()
        state["last"] = line
        return line


def bot_ping_text(line):
    """The ping reply text (S541, Filip: some replies read "PONG | Pong."). A line that opens
    with its own "Pong" goes out after the paddle alone; every other line after "PONG | "."""
    if line[:4].lower() == "pong":
        return "\U0001F3D3" + line
    return "\U0001F3D3PONG | " + line

def _bot_config_path(radio_id):
    if not radio_id:
        return BOT_CONFIG_PATH
    if not _RADIO_ID_RE.match(str(radio_id)):
        return BOT_CONFIG_PATH
    return os.path.join(DATA_DIR, f"bot_config_{radio_id}.json")


def load_bot_config(radio_id=None):
    with _bot_config_cache_lock:
        if radio_id in _bot_config_cache:
            return json.loads(json.dumps(_bot_config_cache[radio_id]))
        path = _bot_config_path(radio_id)
        try:
            with open(path) as f:
                cfg = json.load(f)
        except FileNotFoundError:
            if radio_id and os.path.exists(BOT_CONFIG_PATH):
                try:
                    with open(BOT_CONFIG_PATH) as f:
                        cfg = json.load(f)
                except Exception:
                    cfg = {}
            else:
                cfg = {}
        except (json.JSONDecodeError, Exception) as e:
            log.warning(f"bot_config load error ({e}), falling back to defaults")
            cfg = {}
        merged = json.loads(json.dumps(BOT_CONFIG_DEFAULTS))
        merged.update({k: v for k, v in cfg.items() if k not in ("commands", "motd")})
        motd_defaults = json.loads(json.dumps(BOT_CONFIG_DEFAULTS["motd"]))
        motd_defaults.update(cfg.get("motd", {}) if isinstance(cfg.get("motd", {}), dict) else {})
        merged["motd"] = motd_defaults
        for cmd, defaults in BOT_CONFIG_DEFAULTS["commands"].items():
            if cmd not in cfg.get("commands", {}):
                merged["commands"][cmd] = json.loads(json.dumps(defaults))
            else:
                d = json.loads(json.dumps(defaults))
                d.update(cfg["commands"][cmd])
                merged["commands"][cmd] = d
        _bot_config_cache[radio_id] = merged
        return json.loads(json.dumps(merged))


def save_bot_config(cfg, radio_id=None):
    path = _bot_config_path(radio_id)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=DATA_DIR, delete=False, suffix=".tmp") as tf:
            json.dump(cfg, tf, indent=2)
            tmp = tf.name
        os.replace(tmp, path)
        with _bot_config_cache_lock:
            _bot_config_cache[radio_id] = json.loads(json.dumps(cfg))
    except Exception as e:
        log.error(f"save_bot_config failed: {e}")
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


def motd_target_channels(cfg):
    motd_cfg = cfg.get("motd", {}) if isinstance(cfg.get("motd", {}), dict) else {}
    channels = motd_cfg.get("channels")
    if isinstance(channels, list):
        cleaned = []
        for ch in channels:
            try:
                cleaned.append(int(ch))
            except (TypeError, ValueError):
                continue
        if cleaned:
            return cleaned
    listen = cfg.get("listen_channels", [0]) or [0]
    return [int(ch) for ch in listen]

# ---------------------------------------------------------------------------
# Activity log + SSE
# ---------------------------------------------------------------------------

def log_bot_activity(from_name, command, response, channel):
    entry = {
        "ts":        int(time.time()),
        "from_name": from_name,
        "command":   command,
        "response":  response,
        "channel":   channel,
    }
    with bot_activity_lock:
        bot_activity.append(entry)
        if len(bot_activity) > 100:
            bot_activity.pop(0)
    push_to_sse(json.dumps({"type": "bot_activity", "entry": entry}))


def push_bot_chat_message(text, channel, radio_id, dest_id=None, to_name=None):
    """Surface a bot reply in the chat tab (same SSE stream as regular messages)."""
    msg = {
        "id":        _next_msg_id(),
        "from_id":   "bot",
        "from_name": "Bot",
        "to_id":     dest_id,
        "to_name":   to_name,
        "channel":   channel,
        "text":      text,
        "ts":        int(time.time()),
        "sent":      False,
        "is_dm":     bool(dest_id),
        "status":    "delivered",
        "radio_id":  radio_id,
    }
    with chat_lock:
        chat_messages.append(msg)
        if len(chat_messages) > 500:
            chat_messages.pop(0)
    save_message(msg)
    push_to_sse(json.dumps(msg))

# ---------------------------------------------------------------------------
# Sitrep + MOTD builders
# ---------------------------------------------------------------------------

def build_sitrep():
    nodes  = get_node_data()
    remote = [n for n in nodes if not n.get("is_local") and n.get("id")]
    total  = len(remote)

    def sname(n):
        return n.get("short_name") or n.get("long_name") or n.get("id", "?")

    if not remote:
        return "👀 In Mesh: 0"

    recent = sorted(remote, key=lambda n: n.get("last_heard_ts", 0), reverse=True)
    seen_lines = "; ".join(
        f"{sname(n)}, {n['last_heard']}" for n in recent[:3] if n.get("last_heard")
    )

    cutoff     = int(time.time()) - 900
    online     = sum(1 for n in remote if (n.get("last_heard_ts") or 0) > cutoff)
    local_node = next((n for n in nodes if n.get("is_local")), None)
    air_util   = local_node.get("air_util") if local_node else None

    parts = []
    if seen_lines:
        parts.append(f"Last Seen:\n{seen_lines}")
    summary = f"👀 In Mesh: {total} | 🟢 Online: {online}"
    if air_util is not None:
        summary += f" | 📶 Air: {air_util:.1f}%"
    parts.append(summary)
    return "\n\n".join(parts)


def build_motd_text(cfg):
    nodes  = get_node_data()
    remote = [n for n in nodes if not n.get("is_local") and n.get("id")]
    cutoff = int(time.time()) - 900
    online = sum(1 for n in remote if (n.get("last_heard_ts") or 0) > cutoff)
    custom = cfg["motd"].get("message", "")
    return f"Bot active | {online} nodes online" + (f" | {custom}" if custom else "")

# ---------------------------------------------------------------------------
# Send helpers
# ---------------------------------------------------------------------------

def send_bot_response(iface, text, channel_index, dest_id=None):
    if CONFIG.get("silent_mode"):
        log.info("[bot] Silent Running active — MT bot response suppressed")
        return False
    try:
        if dest_id:
            iface.sendText(text, destinationId=dest_id, channelIndex=channel_index, wantAck=True)
        else:
            iface.sendText(text, channelIndex=channel_index, wantAck=True)
        return True
    except Exception as e:
        log.warning(f"Bot send error: {e}")
        return False


def send_and_record_bot_response(iface, text, channel_index, radio_id, dest_id=None, to_name=None):
    if send_bot_response(iface, text, channel_index, dest_id):
        push_bot_chat_message(text, channel_index, radio_id, dest_id, to_name)

# ---------------------------------------------------------------------------
# Command handler
# ---------------------------------------------------------------------------

def handle_bot_command(packet, interface):
    try:
        radio_id = _radio_id_for_iface(interface)
        cfg = load_bot_config(radio_id)
        if not cfg.get("enabled"):
            return
        # Silent Running: the command is ignored on purpose and it is LOGGED. A suppression nobody can see is
        # indistinguishable from a broken bot — Filip proved the silence live and asked for the line (2026-10-16).
        if CONFIG.get("silent_mode"):
            log.info(f"[bot] Silent Running active — MT bot command from {packet.get('fromId', '?')} ignored, no reply sent")
            return

        prefix  = f"[{cfg.get('bot_label', 'OM Bot')}]"
        decoded = packet.get("decoded", {})
        if decoded.get("portnum") != "TEXT_MESSAGE_APP":
            return

        from_id   = packet.get("fromId", "")
        to_id     = packet.get("toId", "^all")
        channel   = packet.get("channel", 0)
        text      = (decoded.get("text") or "").strip()
        is_dm     = (to_id != "^all")

        if not is_dm and channel not in cfg.get("listen_channels", [0]):
            return
        if not text:
            return

        from_name = get_node_name(from_id)

        # --- Multi-word: relay <TARGET> <message> ---
        if text.lower().startswith("relay "):
            if not cfg["commands"].get("relay", {}).get("enabled"):
                return
            parts = text.split(" ", 2)
            if len(parts) < 3:
                response = f"{prefix} Usage: relay <SHORT_NAME> <message>"
            else:
                target_name = parts[1]
                relay_msg   = parts[2]
                target_id   = None
                with connections_lock:
                    for state in connections.values():
                        iface_r = state.get("iface")
                        if iface_r and iface_r.nodes:
                            for node in iface_r.nodes.values():
                                user_n = node.get("user", {})
                                if user_n.get("shortName", "").lower() == target_name.lower():
                                    target_id = user_n.get("id")
                                    break
                        if target_id:
                            break
                if not target_id:
                    response = f"{prefix} Node '{target_name}' not found on mesh."
                else:
                    relay_cfg  = cfg["commands"].get("relay", {})
                    relay_mode = relay_cfg.get("relay_mode", "dm")
                    relay_ch   = int(relay_cfg.get("relay_channel", 0))
                    from_short = get_node_short_name(from_id)
                    relay_text = f"[{cfg.get('bot_label', 'OM Bot')} relay from {from_short}]: {relay_msg}"
                    log.info(f"Relay: {from_id} → {target_id} ({target_name}) mode={relay_mode} ch={channel}: {relay_msg!r}")
                    try:
                        if relay_mode == "broadcast":
                            interface.sendText(relay_text, channelIndex=relay_ch)
                        else:
                            interface.sendText(relay_text, destinationId=target_id, channelIndex=relay_ch)
                        response = f"{prefix} Relayed to {target_name}."
                        log_bot_activity(from_name, "relay", f"→ {target_name}: {relay_msg}", channel)
                    except Exception as e:
                        response = f"{prefix} Failed to relay to {target_name}: {e}"
                        log_bot_activity(from_name, "relay", f"FAILED → {target_name}: {e}", channel)
                    threading.Thread(
                        target=send_bot_response,
                        args=(interface, response, channel, from_id),
                        daemon=True,
                    ).start()
                    return
            threading.Thread(
                target=send_bot_response,
                args=(interface, response, channel, from_id),
                daemon=True,
            ).start()
            log_bot_activity(from_name, "relay", response, channel)
            return

        # --- Single-word commands ---
        cmd_key = "dot" if text == "." else text.lower().split()[0].rstrip("!?.,;")
        if not cmd_key:
            return

        cmd_cfg = cfg["commands"].get(cmd_key)
        if not cmd_cfg or not cmd_cfg.get("enabled"):
            return

        cmd    = cmd_key
        # S542 round J: no SNR/RSSI (they only describe the last hop). The
        # Meshtastic reply carries the hop count the packet itself recorded.
        hop_info = _build_mt_hop_info(packet)

        if cmd == "ping":
            response = f"{bot_ping_text(bot_line("ping", BOT_PING_LINES))}{hop_info}"
        elif cmd == "ack":
            response = f"✋{bot_line("ack", BOT_ACK_LINES)}{hop_info}"
        elif cmd == "test":
            response = f"🎙{bot_line("test", BOT_TEST_LINES)}{hop_info}"
        elif cmd == "sitrep":
            response = build_sitrep()
        elif cmd == "cmd":
            enabled = sorted([c for c, v in cfg["commands"].items() if v.get("enabled") and c != "dot"])
            parts   = [c + (' (relay "NAME" msg)' if c == "relay" else "") for c in enabled]
            response = "Commands: " + " | ".join(parts)
        elif cmd == "motd":
            response = build_motd_text(cfg)
        elif cmd == "joke":
            response = bot_line("jokes_mt", BOT_JOKES + BOT_JOKES_MT)
        elif cmd == "dot":
            response = "👀 " + bot_line("dot", BOT_DOT_LINES)
        else:
            return

        response    = f"{prefix} {response}"
        respond_via = cmd_cfg.get("respond_via", "same")

        if respond_via == "dm" or is_dm:
            dest         = from_id
            resp_channel = channel
        else:
            dest         = None
            resp_channel = channel

        log_bot_activity(from_name, cmd, response, channel)
        threading.Thread(
            target=send_and_record_bot_response,
            args=(interface, response, resp_channel, radio_id, dest, from_name if dest else None),
            daemon=True,
        ).start()

    except Exception as e:
        log.warning(f"Bot command error: {e}")

# ---------------------------------------------------------------------------
# MC Bot
# ---------------------------------------------------------------------------

def _mc_contact_name(config_id, pubkey_pre):
    """Look up MC contact display name by pubkey prefix."""
    from state import mc_connections, mc_connections_lock
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    for pubkey, c in contacts.items():
        if pubkey.startswith(pubkey_pre[:min(len(pubkey_pre), len(pubkey))]):
            return c.get("adv_name", pubkey_pre[:8])
    return pubkey_pre[:8]


def _format_delta(delta_s):
    if delta_s < 0:
        delta_s = 0
    if delta_s < 60:     return f"{int(delta_s)}s ago"
    if delta_s < 3600:   return f"{int(delta_s) // 60}m ago"
    if delta_s < 86400:  return f"{int(delta_s) // 3600}h ago"
    return f"{int(delta_s) // 86400}d ago"


def _mc_contact_last_seen_ts(contact, now=None):
    now = int(time.time()) if now is None else int(now)
    max_future = now + 300
    for key in ("last_heard_ts", "last_seen_ts", "last_advert", "lastmod"):
        raw = (contact or {}).get(key)
        if not raw:
            continue
        try:
            ts = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 < ts <= max_future:
            return ts
    return 0


def _mc_contact_seen_ts(contact, now=None):
    now = int(time.time()) if now is None else int(now)
    return _mc_contact_last_seen_ts(contact, now=now)


def build_mc_sitrep(config_id):
    from state import mc_connections, mc_connections_lock
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    total = len(contacts)
    if not total:
        return "👀 MC: 0 contacts"
    now = int(time.time())
    cutoff = now - 3600
    recent_count = sum(1 for c in contacts.values() if _mc_contact_seen_ts(c, now) > cutoff)
    recent = sorted(contacts.values(), key=lambda c: _mc_contact_seen_ts(c, now), reverse=True)
    seen_lines = "; ".join(
        f"{c.get('adv_name', '?')[:10]}, {_format_delta(now - _mc_contact_seen_ts(c, now))}"
        for c in recent[:3] if _mc_contact_seen_ts(c, now)
    )
    parts = []
    if seen_lines:
        parts.append(f"Last Seen:\n{seen_lines}")
    parts.append(f"👀 MC Contacts: {total} | 🟢 Heard Recently: {recent_count}")
    return "\n\n".join(parts)


def build_mc_motd_text(cfg, config_id):
    from state import mc_connections, mc_connections_lock
    with mc_connections_lock:
        contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
    now = int(time.time())
    cutoff = now - 3600
    recent_count = sum(1 for c in contacts.values() if _mc_contact_seen_ts(c, now) > cutoff)
    total = len(contacts)
    custom = cfg["motd"].get("message", "")
    return (
        f"Bot active | MC: {recent_count} heard recently | {total} known contacts"
        + (f" | {custom}" if custom else "")
    )


def _build_mt_hop_info(packet):
    """Meshtastic hop part: the packet's own hopStart - hopLimit, or nothing."""
    hop_start = packet.get("hopStart")
    hop_limit = packet.get("hopLimit")
    if hop_start is None or hop_limit is None:
        return ""
    try:
        hops = int(hop_start) - int(hop_limit)
    except (TypeError, ValueError):
        return ""
    if hops < 0:
        return ""
    return " [RF] direct" if hops == 0 else f" [RF] hops {hops}"


def _mc_hop_label(msg):
    """MC hop label as before: 'direct' or 'N hops'; '' when not known."""
    try:
        hop_len = int(msg.get("path_len"))
    except (TypeError, ValueError):
        return ""
    if hop_len < 0:
        return ""
    return "direct" if hop_len == 0 else f"{hop_len} hop{'s' if hop_len != 1 else ''}"


def _mc_path_byte_size(msg, config_id=None):
    """Path hash width in bytes (1-3), from the message or the radio config."""
    path = msg.get("path") if msg.get("path") is not None else msg.get("observed_path")
    path_hex = "" if isinstance(path, list) else re.sub(r"[^0-9a-fA-F]", "", str(path or "")).lower()
    hashes, hop_len = _mc_msg_path_hashes(msg)
    size = _mc_msg_path_hash_size(msg, path_hex, hop_len, default=None)
    if size is None and hashes:
        size = max(1, min(3, (len(str(hashes[0])) + 1) // 2))
    if size is None and config_id:
        size = _mc_configured_path_hash_size(config_id)
    return max(1, min(3, size)) if size else None


def _mc_known_region_names(config_id):
    """Region names OM knows for this radio: catalog, default, channel scopes."""
    names = []

    def add(raw):
        if raw is None:
            return
        name = str(raw).strip().lstrip("#").strip().lower()
        if not name or name in ("!none", "*"):
            return
        if name not in names:
            names.append(name)

    with CONFIG_LOCK:
        for node in CONFIG.get("mc_nodes", []) or []:
            if str(node.get("id") or "") != str(config_id):
                continue
            for region in node.get("regions") or []:
                add(region)
            add(node.get("default_scope"))
            for value in (node.get("channel_scopes") or {}).values():
                add(value)
    try:
        from mesh_mc import get_mc_scope_state
        add(get_mc_scope_state(config_id)[1])
    except Exception:
        pass
    return names


def _mc_transport_code_for_name(name, payload_type, payload):
    """Firmware TransportKey::calcTransportCode: HMAC-SHA256(key, type || payload)[:2].

    Key is sha256('#name')[:16] (shared with mesh_mc._mc_scope_key_bytes), the
    type byte is the 4-bit Packet payload type, and 0000/FFFF are reserved the
    same way the firmware adjusts them. Bytes are compared in wire order, which
    is how meshcore's parser exposes transport_code (hex of the 4 packet bytes).
    """
    from mesh_mc import _mc_scope_key_bytes
    key = _mc_scope_key_bytes(name)
    digest = hmac.new(key, bytes([payload_type]) + payload, hashlib.sha256).digest()[:2]
    if digest == b"\x00\x00":
        digest = b"\x01\x00"
    elif digest == b"\xff\xff":
        digest = b"\xfe\xff"
    return digest.hex()


def _mc_region_name_for_msg(msg, config_id):
    """Name of the region whose transport code matches this packet, or ''."""
    code = msg.get("transport_code")
    if code is None:
        return ""
    if isinstance(code, (bytes, bytearray)):
        code_hex = bytes(code).hex()
    else:
        code_hex = re.sub(r"[^0-9a-fA-F]", "", str(code)).lower()
    if len(code_hex) < 4:
        return ""
    target = code_hex[:4]

    ptype = msg.get("payload_type")
    if ptype is None and msg.get("payload_typename"):
        try:
            from mesh_mc import _MC_PAYLOAD_TYPENAMES
            ptype = list(_MC_PAYLOAD_TYPENAMES).index(str(msg.get("payload_typename")).upper())
        except (ImportError, ValueError):
            ptype = None
    try:
        ptype = int(ptype)
    except (TypeError, ValueError):
        return ""
    if ptype < 0 or ptype > 15:
        return ""

    payload = msg.get("pkt_payload")
    if payload is None:
        payload = msg.get("payload_bytes")
    if isinstance(payload, str):
        try:
            payload = bytes.fromhex(payload)
        except ValueError:
            return ""
    elif isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload)
    else:
        return ""

    for name in _mc_known_region_names(config_id):
        if _mc_transport_code_for_name(name, ptype, payload) == target:
            return name
    return ""


def _mc_scope_text(msg, config_id):
    """Sender scope part: region name, 'scope ?', 'no scope' or '' (direct/unknown)."""
    route = msg.get("route_type")
    if route is None:
        route = msg.get("route_typename")
    if route is None:
        return ""
    if isinstance(route, str):
        name = route.strip().upper()
        if name in ("TC_FLOOD", "TRANSPORT_FLOOD"):
            kind = "tc_flood"
        elif name == "FLOOD":
            kind = "flood"
        elif name in ("DIRECT", "TC_DIRECT", "TRANSPORT_DIRECT"):
            kind = "direct"
        else:
            try:
                route = int(name)
            except ValueError:
                return ""
            name = ""
    else:
        name = ""
    if not name:
        try:
            route_num = int(route)
        except (TypeError, ValueError):
            return ""
        if route_num == 0:
            kind = "tc_flood"
        elif route_num == 1:
            kind = "flood"
        elif route_num in (2, 3):
            kind = "direct"
        else:
            return ""
    if kind == "direct":
        return ""
    if kind == "flood":
        return "no scope"
    return _mc_region_name_for_msg(msg, config_id) or "scope ?"


def _mc_scope_suffix(msg, config_id):
    text = _mc_scope_text(msg, config_id)
    return f" {text}" if text else ""


def _build_mc_ping_info(msg):
    """MC ping keeps ONLY the hop label (no bytes, no scope, no SNR/RSSI)."""
    hop = _mc_hop_label(msg)
    return f" [RF] {hop}" if hop else ""


def _build_mc_rf_info(msg, config_id=None):
    """MC ack info: hop label + byte width (as before, no SNR/RSSI) + scope."""
    hop = _mc_hop_label(msg)
    if hop:
        size = _mc_path_byte_size(msg, config_id)
        if size:
            hop += f" · {size}B/hop"
    scope_suffix = _mc_scope_suffix(msg, config_id)
    if not hop and not scope_suffix:
        return ""
    return f" [RF] {hop}{scope_suffix}" if hop else f" [RF]{scope_suffix}"


def _mc_msg_path_hash_size(msg, path_hex="", hop_len=None, default=1):
    for key in ("path_hash_size", "observed_path_hash_size"):
        value = msg.get(key)
        if value is not None:
            try:
                size = int(value)
                if size > 0:
                    return max(1, min(3, size))
            except (TypeError, ValueError):
                pass
    for key in ("path_hash_mode", "observed_path_hash_mode"):
        value = msg.get(key)
        if value is not None:
            try:
                mode = int(value)
                if mode >= 0:
                    return max(1, min(3, mode + 1))
            except (TypeError, ValueError):
                pass
    if path_hex and hop_len:
        try:
            chars_per_hop = len(path_hex) // int(hop_len)
            if chars_per_hop >= 2:
                return max(1, min(3, chars_per_hop // 2))
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    return default


def _mc_configured_path_hash_size(config_id):
    from state import mc_connections, mc_connections_lock
    with mc_connections_lock:
        conn = mc_connections.get(config_id, {})
        for source in (conn.get("node_info") or {}, conn.get("config") or {}):
            mode = source.get("path_hash_mode")
            if mode is not None:
                try:
                    return max(1, min(3, int(mode) + 1))
                except (TypeError, ValueError):
                    pass
    for node in CONFIG.get("mc_nodes", []) or []:
        if str(node.get("id") or "") != str(config_id):
            continue
        mode = node.get("path_hash_mode")
        if mode is not None:
            try:
                return max(1, min(3, int(mode) + 1))
            except (TypeError, ValueError):
                pass
    return 3


def _mc_msg_path_byte_suffix(msg, hashes=None, hop_len=None, config_id=None):
    path = msg.get("path") if msg.get("path") is not None else msg.get("observed_path")
    path_hex = "" if isinstance(path, list) else re.sub(r"[^0-9a-fA-F]", "", str(path or "")).lower()
    size = _mc_msg_path_hash_size(msg, path_hex, hop_len, default=None)
    if size is None and hashes:
        size = max(1, min(3, (len(str(hashes[0])) + 1) // 2))
    if size is None:
        size = _mc_configured_path_hash_size(config_id)
    return f" | {size}byte" if size else ""


def _mc_msg_path_hashes(msg):
    path = msg.get("path") if msg.get("path") is not None else msg.get("observed_path")
    try:
        hop_len = int(msg.get("path_len") if msg.get("path_len") is not None else msg.get("observed_path_len"))
    except (TypeError, ValueError):
        hop_len = None

    if hop_len == 0:
        return [], 0
    if isinstance(path, list):
        hashes = []
        limit = hop_len if hop_len and hop_len > 0 else len(path)
        for node in path[:limit]:
            hop_hash = node.get("hash") if isinstance(node, dict) else node
            if hop_hash:
                hashes.append(str(hop_hash).lower())
        return hashes, hop_len

    path_hex = re.sub(r"[^0-9a-fA-F]", "", str(path or "")).lower()
    if not path_hex:
        return [], hop_len
    hash_size = _mc_msg_path_hash_size(msg, path_hex, hop_len, default=1)
    hash_chars = max(2, hash_size * 2)
    count = hop_len if hop_len and hop_len > 0 else max(1, len(path_hex) // hash_chars)
    hashes = [
        path_hex[i * hash_chars:(i + 1) * hash_chars]
        for i in range(count)
        if path_hex[i * hash_chars:(i + 1) * hash_chars]
    ]
    return hashes, hop_len


def _mc_contact_key(contact, fallback=""):
    for key in ("public_key", "full_key", "id"):
        value = (contact or {}).get(key)
        if value:
            return str(value)
    return str(fallback or "")


def _mc_hop_short_label(contact, fallback_hash):
    clean_id = re.sub(r"[^A-Za-z0-9]", "", _mc_contact_key(contact, fallback_hash)).upper()
    fallback = re.sub(r"[^A-Za-z0-9]", "", str(fallback_hash or "")).upper()
    return (clean_id or fallback or "?")[:3]


def _mc_contacts_by_prefix(config_id, prefix):
    if not prefix:
        return []
    lp = str(prefix).lower()
    from state import mc_connections, mc_connections_lock
    with mc_connections_lock:
        conn = mc_connections.get(config_id, {})
        sources = [dict(conn.get("contacts", {})), dict(conn.get("live_contacts", {}))]
    seen = set()
    matches = []
    for contacts in sources:
        for key, contact in contacts.items():
            full_key = _mc_contact_key(contact, key).lower()
            if not full_key.startswith(lp):
                continue
            dedupe_key = full_key or str(key).lower()
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            matches.append(contact)
    return matches


# Whole-route path resolution (S514, EST-460). A 2-byte hash can name two
# repeaters 150 km apart (86a8: Ljubljana + Pordenone). Resolving each hop on
# its own, by recency, is how Dioniso ended up in a bot reply on the mesh.
# The same rule lives in static/js/app.js (_mcResolveWholePath) so the map and
# the bot cannot disagree: a small Viterbi over the whole path, cost = leg km +
# a strong penalty per leg over the maximum believable LoRa link + anchors to
# the sender and to our radio. Real SLO mountain links in the measured data
# reach 60-80 km, hence 80 km; 500 km-equivalent makes an over-long leg a last
# resort, never a tie-break. Keep the two constants in step with app.js.
MC_PATH_MAX_LINK_KM = 80.0
MC_PATH_LINK_PENALTY_KM = 500.0
MC_PATH_AMBIGUOUS_MARGIN_KM = 12.0


def _mc_contact_latlon(contact):
    """(lat, lon) from a stored contact, or (None, None). 0/0 means no fix."""
    for lat_key, lon_key in (("adv_lat", "adv_lon"), ("latitude", "longitude")):
        lat = (contact or {}).get(lat_key)
        lon = (contact or {}).get(lon_key)
        if lat is None or lon is None:
            continue
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            continue
        if lat == 0.0 and lon == 0.0:
            continue
        return lat, lon
    return None, None


def _mc_distance_km(lat1, lon1, lat2, lon2):
    if None in (lat1, lon1, lat2, lon2):
        return None
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _mc_own_position(config_id):
    from state import mc_connections, mc_connections_lock
    with mc_connections_lock:
        conn = mc_connections.get(config_id, {})
        node = dict(conn.get("node_info") or {})
    return _mc_contact_latlon(node)


def _mc_sender_position(config_id, msg):
    prefix = str((msg or {}).get("pubkey_prefix") or (msg or {}).get("pubkey_pre") or "").lower()
    if not prefix:
        return None, None
    matches = _mc_contacts_by_prefix(config_id, prefix)
    matches = sorted(matches, key=lambda c: _mc_contact_seen_ts(c), reverse=True)
    for contact in matches:
        lat, lon = _mc_contact_latlon(contact)
        if lat is not None:
            return lat, lon
    return None, None


def _mc_hop_candidates(config_id, hop_hash):
    """(all matches, positioned candidates, repeaters-first)."""
    matches = _mc_contacts_by_prefix(config_id, hop_hash)
    repeaters = []
    for contact in matches:
        try:
            contact_type = int(contact.get("type") or 0)
        except (TypeError, ValueError):
            contact_type = 0
        if contact_type == 2:
            repeaters.append(contact)
    pool = repeaters or matches
    positioned = []
    seen = set()
    for contact in pool:
        lat, lon = _mc_contact_latlon(contact)
        if lat is None:
            continue
        key = _mc_contact_key(contact).lower()
        if key in seen:
            continue
        seen.add(key)
        positioned.append(contact)
    return matches, positioned


def _mc_link_cost_km(a, b):
    """Distance plus the over-long-leg penalty; a and b are (lat, lon)."""
    if not a or not b:
        return 0.0
    km = _mc_distance_km(a[0], a[1], b[0], b[1])
    if km is None:
        return 0.0
    if km > MC_PATH_MAX_LINK_KM:
        return km + MC_PATH_LINK_PENALTY_KM + (km - MC_PATH_MAX_LINK_KM) * 4.0
    return km


def _mc_resolve_path_contacts(config_id, hop_hashes, start_pos, end_pos):
    """Resolve the WHOLE path with the shared Viterbi rule.

    hop_hashes are in travel order: hop 0 is next to start_pos (the sender in
    an as-received MC path), the last hop is next to end_pos (our radio).
    Returns one dict per hop, or None when any hop has no positioned candidate
    (the caller then falls back to the old per-hop behaviour, exactly as
    before). Hops with one candidate are fixed cost-only points.
    """
    if not hop_hashes:
        return None
    per_hop = []
    meta = []
    for hop_hash in hop_hashes:
        matches, positioned = _mc_hop_candidates(config_id, hop_hash)
        if not positioned:
            return None
        per_hop.append(positioned)
        meta.append((len(matches), len(positioned)))
    n = len(per_hop)
    pos = [[_mc_contact_latlon(c) for c in cands] for cands in per_hop]

    costs = []          # costs[k][j] = cheapest cost from start through hop k=j
    prevs = []          # prevs[k][j] = index at hop k-1
    first = []
    for j in range(len(per_hop[0])):
        leg = _mc_link_cost_km(start_pos, pos[0][j]) if start_pos and start_pos[0] is not None else 0.0
        first.append(leg)
    costs.append(first)
    prevs.append([None] * len(first))
    for k in range(1, n):
        row = []
        prow = []
        for j in range(len(per_hop[k])):
            best = None
            best_i = None
            for i in range(len(per_hop[k - 1])):
                leg = _mc_link_cost_km(pos[k - 1][i], pos[k][j])
                total = costs[k - 1][i] + leg
                if best is None or total < best:
                    best = total
                    best_i = i
            row.append(best)
            prow.append(best_i)
        costs.append(row)
        prevs.append(prow)

    suffix = [[0.0] * len(per_hop[k]) for k in range(n)]
    last_anchor = []
    for j in range(len(per_hop[n - 1])):
        leg = _mc_link_cost_km(pos[n - 1][j], end_pos) if end_pos and end_pos[0] is not None else 0.0
        last_anchor.append(leg)
        suffix[n - 1][j] = leg
    for k in range(n - 2, -1, -1):
        for j in range(len(per_hop[k])):
            best = None
            for m in range(len(per_hop[k + 1])):
                leg = _mc_link_cost_km(pos[k][j], pos[k + 1][m])
                total = leg + suffix[k + 1][m]
                if best is None or total < best:
                    best = total
            suffix[k][j] = best

    totals = [costs[n - 1][j] + suffix[n - 1][j] for j in range(len(per_hop[n - 1]))]
    best_j = min(range(len(totals)), key=lambda j: totals[j])
    best_total = totals[best_j]
    chosen = [None] * n
    chosen[n - 1] = best_j
    for k in range(n - 1, 0, -1):
        chosen[k - 1] = prevs[k][chosen[k]]

    out = []
    for k in range(n):
        alt_gap = None
        if len(per_hop[k]) > 1:
            for a in range(len(per_hop[k])):
                if a == chosen[k]:
                    continue
                total = costs[k][a] + suffix[k][a]
                gap = total - best_total
                if alt_gap is None or gap < alt_gap:
                    alt_gap = gap
        match_count, selected_count = meta[k]
        out.append({
            "contact": per_hop[k][chosen[k]],
            "ambiguous": alt_gap is not None and alt_gap < MC_PATH_AMBIGUOUS_MARGIN_KM,
            "gap_km": alt_gap,
            "match_count": match_count,
            "selected_count": selected_count,
        })
    return out


def _mc_resolve_hop_contact(config_id, hop_hash):
    """Single-hop resolver, kept for callers that only have one hash.

    Distance to our radio wins when both sides have a position; recency is
    only the last tie-break (and the whole rule when nothing is positioned).
    """
    matches, positioned = _mc_hop_candidates(config_id, hop_hash)
    if not matches:
        return None
    repeaters = []
    for contact in matches:
        try:
            contact_type = int(contact.get("type") or 0)
        except (TypeError, ValueError):
            contact_type = 0
        if contact_type == 2:
            repeaters.append(contact)
    pool = repeaters or matches
    own = _mc_own_position(config_id)
    positioned = [c for c in positioned if c in pool]
    if own[0] is not None and positioned:
        def sort_key(contact):
            lat, lon = _mc_contact_latlon(contact)
            km = _mc_distance_km(own[0], own[1], lat, lon)
            return (km if km is not None else float("inf"), -_mc_contact_seen_ts(contact))
        return sorted(positioned, key=sort_key)[0]
    return sorted(pool, key=lambda c: _mc_contact_seen_ts(c), reverse=True)[0]


def _build_mc_test_hops_info(msg, config_id):
    hashes, hop_len = _mc_msg_path_hashes(msg)
    display_hops = hop_len if hop_len is not None else len(hashes) if hashes else "?"
    byte_suffix = _mc_msg_path_byte_suffix(msg, hashes, hop_len, config_id)
    if hop_len == 0:
        info = f" | Hops(0): direct{byte_suffix}"
    elif hashes:
        start_pos = _mc_sender_position(config_id, msg)
        end_pos = _mc_own_position(config_id)
        resolutions = _mc_resolve_path_contacts(config_id, hashes, start_pos, end_pos)
        labels = []
        for idx, hop_hash in enumerate(hashes):
            contact = resolutions[idx]["contact"] if resolutions else _mc_resolve_hop_contact(config_id, hop_hash)
            labels.append(_mc_hop_short_label(contact, hop_hash))
        info = f" | Hops({display_hops}): {', '.join(labels)}{byte_suffix}"
    elif hop_len and hop_len > 0:
        info = f" | Hops({hop_len}): unknown{byte_suffix}"
    else:
        info = f" | Hops(?): unknown{byte_suffix}"
    # S542 round J: same scope part as MC ack (same helper, same wording).
    return info + _mc_scope_suffix(msg, config_id)


# A reply to an incoming flood message waits a random few seconds first. Fired
# instantly it lands on top of the repeaters rebroadcasting that very message,
# and the asker loses both (S470: EDC-3 in the next room got none of CD's
# replies; the one PONG that arrived answered the only ping no repeater
# relayed). Random, so two bots answering the same command do not collide.
# 2-3 s since S530 (was 3-5 s, Filip: too long). Measured on CD's own records,
# 442 messages 2026-10-24..12-01: half of all repeater echoes arrive within
# 2.5 s of the first copy, the last echo of a typical message at 2.65 s; MeshCore
# repeaters wait random 0..2.5x airtime (tx_delay_factor 0.5), ~1.6-2.2 s here.
MC_BOT_REPLY_DELAY_S = (2.0, 3.0)


def _mc_bot_reply_wait():
    time.sleep(random.uniform(*MC_BOT_REPLY_DELAY_S))


def send_mc_bot_response(config_id, text, chan_idx, dest_pre=None, reply_delay=False):
    """Send bot reply via MC. Runs in a background thread — blocks until sent or timeout.
    reply_delay=True for answers to an incoming message (see MC_BOT_REPLY_DELAY_S);
    Silent Running is checked AFTER the wait, so switching it on meanwhile still holds."""
    if reply_delay:
        _mc_bot_reply_wait()
    if CONFIG.get("silent_mode"):
        log.info("[bot] Silent Running active — MC bot response suppressed")
        return False
    from mesh_mc import send_chan_msg, send_dm
    try:
        if dest_pre:
            send_dm(config_id, dest_pre, text, timeout=15)
        else:
            send_chan_msg(config_id, chan_idx, text, timeout=15)
        return True
    except Exception as e:
        log.warning(f"[MCBot:{config_id}] send failed: {e}")
        return False


def _mc_radio_name(config_id):
    for node in CONFIG.get("mc_nodes", []) or []:
        if node.get("id") == config_id:
            return node.get("name") or config_id
    return config_id


def store_mc_bot_reply(config_id, text, chan_idx, dest_pre=None, to_name=None):
    """Persist a bot reply in the MC message archive, so a reload shows it.

    Until S504 (2026-11-15) the reply left the server only as an SSE event: it
    lived in the browser that happened to be listening and nowhere else. A
    client that was off when the answer was sent never saw it, and any reload
    dropped it. The row is written with the same shape the send routes use, so
    `/api/mc/<radio>/messages` returns it on a fresh load.
    """
    msg = {
        "type":       "mc_message",
        "radio_id":   config_id,
        "radio_name": _mc_radio_name(config_id),
        "network":    "mc",
        "subtype":    "dm" if dest_pre else "channel",
        "channel":    chan_idx if chan_idx is not None else 0,
        "from_id":    "bot",
        "from_name":  "Bot",
        "text":       text,
        "ts":         int(time.time()),
        "sent":       True,
        "status":     "delivered",
    }
    if dest_pre:
        msg["to_id"] = dest_pre
        msg["to_name"] = to_name
    try:
        stored_id = save_mc_message(msg)
        if stored_id and not msg.get("id"):
            msg["id"] = stored_id
    except Exception as e:
        log.warning(f"[MCBot:{config_id}] could not store bot reply: {e}")
    return msg


def send_and_record_mc_bot_response(config_id, text, chan_idx, dest_pre=None, to_name=None, cmd=""):
    if send_mc_bot_response(config_id, text, chan_idx, dest_pre, reply_delay=True):
        stored = store_mc_bot_reply(config_id, text, chan_idx, dest_pre, to_name)
        # S529: the archive row is the one truth. Push it exactly as a normal
        # sent message, id included, so a live browser stores it under the same
        # key as a later archive fetch instead of adding a second, client-made
        # bot row. The activity-log event below carries no chat row.
        if stored.get("id"):
            push_to_sse(stored)
        else:
            log.warning(f"[MCBot:{config_id}] bot reply has no stored id; chat will show it only after a successful archive write")
        push_to_sse({
            "type": "mc_bot_reply",
            "radio_id": config_id,
            "to_id": dest_pre,
            "to_name": to_name,
            "cmd": cmd,
            "text": text,
            "channel": chan_idx,
        })


def handle_mc_bot_command(msg, config_id, subtype):
    """Handle a bot command arriving on an MC channel or DM."""
    try:
        cfg = load_bot_config(config_id)
        if not cfg.get("enabled"):
            return
        # Same reasoning as the MT side: say it out loud, so "no reply" in the log is never ambiguous
        # (Filip, 2026-10-16).
        if CONFIG.get("silent_mode"):
            who = msg.get("pubkey_prefix") or msg.get("pubkey_pre") or "?"
            log.info(f"[bot] Silent Running active — MC bot command from {who} on {config_id} ({subtype}) ignored, no reply sent")
            return

        prefix  = f"[{cfg.get('bot_label', 'OM Bot')}]"
        text    = (msg.get("text") or "").strip()
        if not text:
            return

        is_dm    = (subtype == "dm")
        channel  = msg.get("channel_idx", 0)
        from_pre = msg.get("pubkey_prefix", "?") if is_dm else msg.get("pubkey_pre", "?")

        if not is_dm and channel not in cfg.get("listen_channels", [0]):
            return

        from_name = _mc_contact_name(config_id, from_pre)

        # MC channel messages embed sender name as "Name: actual_text" — strip it
        if not is_dm:
            colon_idx = text.find(': ')
            if 0 < colon_idx < 50:
                text = text[colon_idx + 2:].strip()

        if not text:
            return

        # --- relay <TARGET> <message> ---
        if text.lower().startswith("relay "):
            if not cfg["commands"].get("relay", {}).get("enabled"):
                return
            parts = text.split(" ", 2)
            if len(parts) < 3:
                response = f"{prefix} Usage: relay <NAME> <message>"
            else:
                target_name = parts[1]
                relay_msg   = parts[2]
                target_pre  = None
                from state import mc_connections, mc_connections_lock
                with mc_connections_lock:
                    contacts = dict(mc_connections.get(config_id, {}).get("contacts", {}))
                for pubkey, c in contacts.items():
                    if c.get("adv_name", "").lower() == target_name.lower():
                        target_pre = pubkey[:12]
                        break
                if not target_pre:
                    response = f"{prefix} Contact '{target_name}' not found on MC mesh."
                else:
                    relay_cfg  = cfg["commands"].get("relay", {})
                    relay_mode = relay_cfg.get("relay_mode", "dm")
                    relay_ch   = int(relay_cfg.get("relay_channel", 0))
                    relay_text = f"[{cfg.get('bot_label', 'OM Bot')} relay from {from_name[:10]}]: {relay_msg}"
                    try:
                        dest = None if relay_mode == "broadcast" else target_pre
                        threading.Thread(
                            target=send_mc_bot_response,
                            args=(config_id, relay_text, relay_ch, dest),
                            kwargs={"reply_delay": True},
                            daemon=True,
                        ).start()
                        response = f"{prefix} Relayed to {target_name}."
                        log_bot_activity(from_name, "relay", f"→ {target_name}: {relay_msg}", channel)
                    except Exception as e:
                        response = f"{prefix} Failed to relay: {e}"
                        log_bot_activity(from_name, "relay", f"FAILED: {e}", channel)
                    resp_dest = from_pre if is_dm else None
                    threading.Thread(
                        target=send_and_record_mc_bot_response,
                        args=(config_id, response, channel, resp_dest, from_name, "relay"),
                        daemon=True,
                    ).start()
                    return

            resp_dest = from_pre if is_dm else None
            threading.Thread(
                target=send_and_record_mc_bot_response,
                args=(config_id, response, channel, resp_dest, from_name, "relay"),
                daemon=True,
            ).start()
            log_bot_activity(from_name, "relay", response, channel)
            return

        # --- Single-word commands ---
        cmd_key = "dot" if text == "." else text.lower().split()[0].rstrip("!?.,;")
        if not cmd_key:
            return

        cmd_cfg = cfg["commands"].get(cmd_key)
        if not cmd_cfg or not cmd_cfg.get("enabled"):
            return

        cmd = cmd_key
        if cmd == "ping":
            # S542 round J (Filip): ping keeps ONLY the hop count.
            response = bot_ping_text(bot_line("ping", BOT_PING_LINES)) + _build_mc_ping_info(msg)
        elif cmd == "ack":
            response = "✋" + bot_line("ack", BOT_ACK_LINES) + _build_mc_rf_info(msg, config_id)
        elif cmd == "test":
            response = "🎙" + bot_line("test", BOT_TEST_LINES) + _build_mc_test_hops_info(msg, config_id)
        elif cmd == "sitrep":
            response = build_mc_sitrep(config_id)
        elif cmd == "cmd":
            enabled = sorted([c for c, v in cfg["commands"].items() if v.get("enabled") and c != "dot"])
            parts_l = [c + (' (relay "NAME" msg)' if c == "relay" else "") for c in enabled]
            response = "Commands: " + " | ".join(parts_l)
        elif cmd == "motd":
            response = build_mc_motd_text(cfg, config_id)
        elif cmd == "joke":
            response = bot_line("jokes_mc", BOT_JOKES + BOT_JOKES_MC)
        elif cmd == "dot":
            response = "👀 " + bot_line("dot", BOT_DOT_LINES)
        else:
            return

        response    = f"{prefix} {response}"
        respond_via = cmd_cfg.get("respond_via", "same")

        if respond_via == "dm" or is_dm:
            dest_pre = from_pre
            resp_ch  = 0
        else:
            dest_pre = None
            resp_ch  = channel

        log_bot_activity(from_name, cmd, response, channel)
        threading.Thread(
            target=send_and_record_mc_bot_response,
            args=(config_id, response, resp_ch, dest_pre, from_name, cmd),
            daemon=True,
        ).start()

    except Exception as e:
        log.warning(f"[MCBot:{config_id}] command error: {e}")


# ---------------------------------------------------------------------------
# MOTD scheduler
# ---------------------------------------------------------------------------

def motd_scheduler_loop():
    """Wakes every 60s (or early on config change) and fires MOTD for each radio that needs it."""
    while True:
        try:
            _motd_event.wait(timeout=60)
            _motd_event.clear()

            with connections_lock:
                connected_ids = [
                    rid for rid, state in connections.items()
                    if state.get("status") == "connected" and state.get("iface")
                ]

            now = int(time.time())
            for radio_id in connected_ids:
                with connections_lock:
                    state = connections.get(radio_id, {})
                    if state.get("status") != "connected":
                        continue
                    iface = state.get("iface")
                if not iface:
                    continue
                try:
                    cfg = load_bot_config(radio_id)
                    if not cfg.get("enabled") or not cfg.get("motd", {}).get("enabled") or CONFIG.get("silent_mode"):
                        continue
                    last_sent = _motd_last_sent_per_radio.get(radio_id, 0)
                    mode      = cfg["motd"].get("mode", "interval")
                    should_fire = False
                    if mode == "fixed":
                        fixed_time = cfg["motd"].get("fixed_time", "08:00")
                        try:
                            h, m = map(int, fixed_time.split(":"))
                            if not (0 <= h <= 23 and 0 <= m <= 59):
                                raise ValueError("out of range")
                        except ValueError:
                            h, m = 8, 0
                        now_dt  = datetime.now()
                        fire_dt = now_dt.replace(hour=h, minute=m, second=0, microsecond=0)
                        if abs((now_dt - fire_dt).total_seconds()) < 90 and last_sent < fire_dt.timestamp():
                            should_fire = True
                    else:
                        interval_secs = cfg["motd"].get("interval_hours", 4) * 3600
                        should_fire   = (now - last_sent) >= interval_secs
                    if not should_fire:
                        continue
                    text     = f"[{cfg.get('bot_label', 'OM Bot')}] {build_motd_text(cfg)}"
                    channels = motd_target_channels(cfg)
                    for ch in channels:
                        send_bot_response(iface, text, ch)
                        push_bot_chat_message(text, ch, radio_id)
                    _motd_last_sent_per_radio[radio_id] = int(fire_dt.timestamp()) if mode == "fixed" else now
                    log_bot_activity("Bot", "motd_scheduled", text, channels[0])
                except Exception as e:
                    log.warning(f"MOTD error for {radio_id}: {e}")

            # --- MC radios ---
            from state import mc_connections, mc_connections_lock
            with mc_connections_lock:
                mc_connected_ids = [
                    rid for rid, state in mc_connections.items()
                    if state.get("status") == "connected"
                ]
            for radio_id in mc_connected_ids:
                try:
                    cfg = load_bot_config(radio_id)
                    if not cfg.get("enabled") or not cfg.get("motd", {}).get("enabled") or CONFIG.get("silent_mode"):
                        continue
                    last_sent = _motd_last_sent_per_radio.get(radio_id, 0)
                    mode      = cfg["motd"].get("mode", "interval")
                    should_fire = False
                    fire_ts     = now
                    if mode == "fixed":
                        fixed_time = cfg["motd"].get("fixed_time", "08:00")
                        try:
                            h, m = map(int, fixed_time.split(":"))
                            if not (0 <= h <= 23 and 0 <= m <= 59):
                                raise ValueError("out of range")
                        except ValueError:
                            h, m = 8, 0
                        now_dt  = datetime.now()
                        fire_dt = now_dt.replace(hour=h, minute=m, second=0, microsecond=0)
                        if abs((now_dt - fire_dt).total_seconds()) < 90 and last_sent < fire_dt.timestamp():
                            should_fire = True
                            fire_ts     = int(fire_dt.timestamp())
                    else:
                        interval_secs = cfg["motd"].get("interval_hours", 4) * 3600
                        should_fire   = (now - last_sent) >= interval_secs
                    if not should_fire:
                        continue
                    text     = f"[{cfg.get('bot_label', 'OM Bot')}] {build_mc_motd_text(cfg, radio_id)}"
                    channels = motd_target_channels(cfg)
                    for ch in channels:
                        threading.Thread(
                            target=send_mc_bot_response,
                            args=(radio_id, text, ch),
                            daemon=True,
                        ).start()
                    _motd_last_sent_per_radio[radio_id] = fire_ts
                    log_bot_activity("Bot", "motd_scheduled_mc", text, channels[0])
                except Exception as e:
                    log.warning(f"MOTD MC error for {radio_id}: {e}")

        except Exception as e:
            log.warning(f"MOTD scheduler error: {e}")
