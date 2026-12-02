"""S529 (Claude, Filip: "improve the jokes ... add more, so there is more diversity").

The bot's reply texts live in ONE table each (bot.BOT_JOKES / BOT_PING_LINES / BOT_ACK_LINES /
BOT_TEST_LINES / BOT_DOT_LINES), used by both the Meshtastic and the MeshCore builders. These checks pin
what makes a line shippable on a mesh:

- it fits: a MeshCore message is 160 bytes (mesh_mc.MC_MAX_DM_MSG_BYTES) and the reply also carries the
  "[label] " prefix, on a channel the sender-name prefix, and for ping/ack/test the RF info, so each table
  has a byte budget (emoji count as their real UTF-8 size);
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
    "BOT_PING_LINES": 55,
    "BOT_ACK_LINES": 50,
    "BOT_TEST_LINES": 55,
    "BOT_DOT_LINES": 80,
}
MC_MESSAGE_BYTES = 160
LABEL = "[OM Bot Ljubljana] "          # the longest label in use today (gandalf)
CHANNEL_SENDER = "X" * 32 + ": "       # MeshCore puts "<sender>: " in front of a channel text
RF_WORST = " [RF] SNR:-12.25 dB | RSSI:-120"


class BotTextTests(unittest.TestCase):
    def test_every_table_is_present_and_varied(self):
        for name in BUDGETS:
            lines = getattr(bot, name)
            self.assertIsInstance(lines, list, name)
            self.assertGreaterEqual(len(lines), 15, f"{name}: keep some variety")

    def test_reply_tables_hold_seventy_lines(self):
        # S533 (Claude, Filip: "add 8 more, so there are 30 random replies ... for all of BOT replies")
        # then (same session): "5 more for all bot trigger words" -> 35, then "a bunch more" -> 50, then "20 more for each" -> 70
        for name in ("BOT_PING_LINES", "BOT_ACK_LINES", "BOT_TEST_LINES", "BOT_DOT_LINES"):
            self.assertEqual(len(getattr(bot, name)), 70, name)

    def test_lines_fit_their_budget(self):
        for name, budget in BUDGETS.items():
            for line in getattr(bot, name):
                self.assertLessEqual(len(line.encode("utf-8")), budget, f"{name}: {line!r}")

    def test_worst_case_reply_fits_one_meshcore_message(self):
        # The longest line of each table, with every prefix and suffix it can get.
        worst = {
            "BOT_JOKES": lambda s: LABEL + s,
            "BOT_PING_LINES": lambda s: LABEL + "\U0001F3D3PONG | " + s + " " + RF_WORST,
            "BOT_ACK_LINES": lambda s: LABEL + "✋" + s + RF_WORST,
            "BOT_TEST_LINES": lambda s: LABEL + "\U0001F399" + s + RF_WORST,
            "BOT_DOT_LINES": lambda s: LABEL + "\U0001F440 " + s,
        }
        for name, build in worst.items():
            longest = max(getattr(bot, name), key=lambda s: len(s.encode("utf-8")))
            total = len((CHANNEL_SENDER + build(longest)).encode("utf-8"))
            self.assertLessEqual(total, MC_MESSAGE_BYTES, f"{name}: {total} B for {longest!r}")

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
            self.assertEqual(len(re.findall(rf"random\.choice\({name}\)", src)), 2, name)
        self.assertEqual(len(re.findall(r"random\.choice\(BOT_JOKES\)", src)), 2)
        # a reply line must exist only once in the file: in its table
        self.assertEqual(src.count("Beep, Boop, Bop, still a bot."), 1)
        self.assertEqual(src.count("Ack to you!"), 1)


if __name__ == "__main__":
    unittest.main()
