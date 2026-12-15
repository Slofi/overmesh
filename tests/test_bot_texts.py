"""S529 (Claude, Filip: "improve the jokes ... add more, so there is more diversity").

The bot's reply texts live in ONE table each (bot.BOT_JOKES / BOT_PING_LINES / BOT_ACK_LINES /
BOT_TEST_LINES / BOT_DOT_LINES), used by both the Meshtastic and the MeshCore builders. These checks pin
what makes a line shippable on a mesh:

- it fits: a MeshCore message is 160 bytes (mesh_mc.MC_MAX_DM_MSG_BYTES) and the reply also carries the
  "[label] " prefix, on a channel the sender-name prefix, and for ping/ack/test the hop/byte/scope info, so
  each table has a byte budget (emoji count as their real UTF-8 size);
- no duplicates inside a table (diversity is the point);
- Filip's copy rule: no em or en dashes;
- no inline copy left in the builders (one home per list).
"""
import ast
import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOT_SRC = os.path.join(REPO, "bot.py")

# The tables are plain literal lists, so they are READ from the source with ast instead of importing bot.
# Importing bot at module load imports config.py, and the first module to do that fixes OverMesh's config
# for the whole discover run (it broke the update tests when this file did it). No side effects here.
def _tables():
    with open(BOT_SRC, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name.startswith("BOT_") and isinstance(node.value, ast.List):
                try:
                    out[name] = ast.literal_eval(node.value)
                except ValueError:
                    pass
    return out


class _Bot:
    pass


bot = _Bot()
for _name, _value in _tables().items():
    setattr(bot, _name, _value)

BUDGETS = {
    "BOT_JOKES": 100,
    "BOT_JOKES_MC": 100,   # S541: jokes only MeshCore gets (flood adverts, room servers, 160 bytes ...)
    "BOT_JOKES_MT": 100,   # S541: jokes only Meshtastic gets (LongFast, hop limit, nodeinfo ...)
    "BOT_PING_LINES": 55,
    "BOT_ACK_LINES": 50,
    "BOT_TEST_LINES": 55,
    "BOT_DOT_LINES": 80,
}
MC_MESSAGE_BYTES = 160
LABEL = "[OM Bot Ljubljana] "          # the longest label in use today (gandalf)
CHANNEL_SENDER = "X" * 32 + ": "       # MeshCore puts "<sender>: " in front of a channel text
SCOPE_NAME_WORST = "x" * 30            # MeshCore RegionMap name[31]: 30 chars + NUL
# S543 OM-B: one byte+region part '<N>B, <region>' in both ACK and TEST info.
# Worst-case info suffixes (longest hop count 63, widest hash 3B, longest
# region name, one resolved 1-hop entry in the MC test hop list).
MC_PING_WORST = " | 63 hops"
MC_ACK_WORST = " | 63 hops | 3B, " + SCOPE_NAME_WORST
MC_TEST_WORST = " | Hops(1): AA0 | 3B, " + SCOPE_NAME_WORST


class BotTextTests(unittest.TestCase):
    def test_every_table_is_present_and_varied(self):
        for name in BUDGETS:
            lines = getattr(bot, name)
            self.assertIsInstance(lines, list, name)
            # the per-network joke tables are additions to the shared one, so they may be short
            floor = 5 if name in ("BOT_JOKES_MC", "BOT_JOKES_MT") else 15
            self.assertGreaterEqual(len(lines), floor, f"{name}: keep some variety")

    def test_reply_tables_hold_the_asked_number(self):
        # S533 (Claude, Filip: "add 8 more, so there are 30 random replies ... for all of BOT replies")
        # then (same session): "5 more for all bot trigger words" -> 35, then "a bunch more" -> 50, then "20 more for each" -> 70
        # S541 (Filip: "add some more while there and not just for the ping") -> 80
        # 2026-12-13 (Filip: X-Files side-quest, "add some more for each") -> 85
        # 2026-12-13 (Filip: "I am not a BOT you are looking for ... maybe more SW ones") -> 87
        for name in ("BOT_PING_LINES", "BOT_ACK_LINES", "BOT_TEST_LINES", "BOT_DOT_LINES"):
            self.assertEqual(len(getattr(bot, name)), 87, name)

    def test_lines_fit_their_budget(self):
        for name, budget in BUDGETS.items():
            for line in getattr(bot, name):
                self.assertLessEqual(len(line.encode("utf-8")), budget, f"{name}: {line!r}")

    def test_worst_case_reply_fits_one_meshcore_message(self):
        # The longest line of each table, with every prefix and suffix it can get.
        worst = {
            "BOT_JOKES": lambda s: LABEL + s,
            "BOT_JOKES_MC": lambda s: LABEL + s,
            "BOT_JOKES_MT": lambda s: LABEL + s,
            "BOT_PING_LINES": lambda s: LABEL + "\U0001F3D3PONG | " + s + MC_PING_WORST,
            "BOT_ACK_LINES": lambda s: LABEL + "✋" + s + MC_ACK_WORST,
            "BOT_TEST_LINES": lambda s: LABEL + "\U0001F399" + s + MC_TEST_WORST,
            "BOT_DOT_LINES": lambda s: LABEL + "\U0001F440 " + s,
        }
        for name, build in worst.items():
            longest = max(getattr(bot, name), key=lambda s: len(s.encode("utf-8")))
            total = len((CHANNEL_SENDER + build(longest)).encode("utf-8"))
            self.assertLessEqual(total, MC_MESSAGE_BYTES, f"{name}: {total} B > {MC_MESSAGE_BYTES} B")

    def test_no_duplicates(self):
        for name in BUDGETS:
            lines = getattr(bot, name)
            dupes = sorted({s for s in lines if lines.count(s) > 1})
            self.assertEqual(dupes, [], f"{name} repeats: {dupes}")

    def test_no_em_or_en_dashes(self):
        for name in BUDGETS:
            for line in getattr(bot, name):
                self.assertNotIn("—", line, f"{name}: {line!r}")
                self.assertNotIn("–", line, f"{name}: {line!r}")

    def test_references_are_winks_not_explained(self):
        # S533 (Claude, Filip: "A single dot. Douglas Adams would call it mostly harmless" is too much on
        # the nose; Marvin in a line is fine, naming the author is not). In-world names (Marvin, Vogon,
        # Yoda, the Force) stay; the author, the work's title and "as X would say" do not.
        banned = re.compile(r"douglas adams|hitchhiker'?s|hitchhiker-|star trek|star wars|monty python|"
                            r"tolkien|george lucas|doctor who|hemingway|would say|would call|as they say", re.I)
        for name in BUDGETS:
            for line in getattr(bot, name):
                self.assertIsNone(banned.search(line), f"{name}: {line!r}")

    def test_builders_use_the_tables_not_inline_copies(self):
        with open(BOT_SRC, encoding="utf-8") as f:
            src = f.read()
        for name in ("BOT_PING_LINES", "BOT_ACK_LINES", "BOT_TEST_LINES", "BOT_DOT_LINES"):
            # each table is used by the Meshtastic AND the MeshCore builder
            self.assertEqual(len(re.findall(rf'bot_line\("\w+", {name}\)', src)), 2, name)
        # S541: each network draws the shared jokes plus its own, never the other's
        self.assertEqual(len(re.findall(r'bot_line\("jokes_mt", BOT_JOKES \+ BOT_JOKES_MT\)', src)), 1)
        self.assertEqual(len(re.findall(r'bot_line\("jokes_mc", BOT_JOKES \+ BOT_JOKES_MC\)', src)), 1)
        self.assertNotIn("(BOT_JOKES)", src)
        self.assertNotIn("random.choice(BOT_", src)   # S541: every reply table is dealt by bot_line
        self.assertNotIn('.replace("Meshtastic", "MeshCore")', src)
        # a reply line must exist only once in the file: in its table
        self.assertEqual(src.count("Beep, Boop, Bop, still a bot."), 1)
        self.assertEqual(src.count("Ack to you!"), 1)


    def _ping_text(self):
        # the real helper, read from the source (bot is not imported here, see _tables)
        with open(BOT_SRC, encoding="utf-8") as f:
            src = f.read()
        node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "bot_ping_text")
        ns = {}
        exec(ast.get_source_segment(src, node), ns)
        return ns["bot_ping_text"]

    def test_ping_reply_never_says_pong_twice_in_a_row(self):
        # S541 (Filip: "some 'ping' responses have double pong"): "PONG | Pong." is gone; a line that
        # opens with its own Pong goes out after the paddle alone, and those stay rare.
        ping_text = self._ping_text()
        for line in bot.BOT_PING_LINES:
            reply = ping_text(line)
            self.assertNotRegex(reply, r"(?i)pong\W*\|?\W*pong\b", line)
            if line[:4].lower() == "pong":
                self.assertEqual(reply, "\U0001F3D3" + line)
            else:
                self.assertEqual(reply, "\U0001F3D3PONG | " + line)
            if line[:4].lower() != "pong":
                # after "PONG | " a second standalone Pong ("... I can. Pong!") is the double Filip
                # meant; pong as a word inside wordplay ("practising my pong") stays fine
                self.assertNotRegex(line, r"(?i)(^|[.!?]\s+)pong[.!?,]", line)
        own = [s for s in bot.BOT_PING_LINES if s[:4].lower() == "pong"]
        self.assertLessEqual(len(own), 8, f"own-Pong lines should stay rare: {len(own)}")
        self.assertGreaterEqual(len(own), 1, "some lines keep their own Pong (Filip: rare cases allowed)")

    def test_ping_builders_use_the_helper_and_wire_the_new_info(self):
        with open(BOT_SRC, encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(src.count('bot_ping_text(bot_line("ping", BOT_PING_LINES))'), 2)
        self.assertNotIn("PONG | {random.choice", src)
        # S542 round J (Filip): MC ping keeps only the hop count; ack gets the
        # hop+byte+scope helper; test keeps its hop list and appends the scope.
        self.assertIn('response = bot_ping_text(bot_line("ping", BOT_PING_LINES)) + _build_mc_ping_info(msg)', src)
        self.assertIn('response = "✋" + bot_line("ack", BOT_ACK_LINES) + _build_mc_rf_info(msg, config_id)', src)
        self.assertIn('response = "🎙" + bot_line("test", BOT_TEST_LINES) + _build_mc_test_hops_info(msg, config_id)', src)
        self.assertNotIn("rf_info = ", src)

    def test_each_network_gets_only_its_own_jokes(self):
        # S541 (Filip: "BOT replies to MT and MC ... each system correct reply").
        mc_only = re.compile(r"advert|meshcore|room server|companion|160 bytes|flood", re.I)
        mt_only = re.compile(r"meshtastic|longfast|hop limit|nodeinfo|mqtt|channel util|router node", re.I)
        for name in ("BOT_JOKES", "BOT_PING_LINES", "BOT_ACK_LINES", "BOT_TEST_LINES", "BOT_DOT_LINES"):
            for line in getattr(bot, name):
                self.assertIsNone(mc_only.search(line), f"{name} is sent on both networks: {line!r}")
                self.assertIsNone(mt_only.search(line), f"{name} is sent on both networks: {line!r}")
        for line in bot.BOT_JOKES_MC:
            self.assertIsNone(mt_only.search(line), f"BOT_JOKES_MC: {line!r}")
        for line in bot.BOT_JOKES_MT:
            self.assertIsNone(mc_only.search(line), f"BOT_JOKES_MT: {line!r}")
        self.assertEqual(set(bot.BOT_JOKES) & (set(bot.BOT_JOKES_MC) | set(bot.BOT_JOKES_MT)), set(), "a joke lives in one table")


if __name__ == "__main__":
    unittest.main()
