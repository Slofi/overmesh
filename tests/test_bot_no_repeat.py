"""Bot replies are dealt like a shuffled deck: no line repeats until the table is used up (S541).

Filip, 2026-12-13: "twice now I got the same response to a '.'. Is that really a coincidence?"
It was chance (random.choice has no memory: ERA-3 sent the same "." line at 15:42 and 15:43),
but the code allowed it. bot_line() deals every line of a table once, in random order, before
any line comes back, and a new round never opens with the line that closed the previous one.
"""
import os
import random
import sys
import threading
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import bot  # noqa: E402


class BotLineDeck(unittest.TestCase):
    def setUp(self):
        bot._BOT_DECKS.clear()

    def test_one_round_uses_every_line_once(self):
        for name in ("BOT_DOT_LINES", "BOT_PING_LINES", "BOT_ACK_LINES", "BOT_TEST_LINES"):
            lines = getattr(bot, name)
            dealt = [bot.bot_line(name, lines) for _ in range(len(lines))]
            self.assertEqual(sorted(dealt), sorted(lines), name)

    def test_no_line_repeats_within_a_table_length(self):
        lines = bot.BOT_DOT_LINES
        dealt = [bot.bot_line("dot", lines) for _ in range(len(lines) * 25)]
        n = len(lines)
        for i in range(1, len(dealt)):
            self.assertNotEqual(dealt[i], dealt[i - 1], f"back-to-back repeat at {i}")
        # inside one round nothing repeats; across the seam only back-to-back is ruled out
        for r in range(25):
            self.assertEqual(len(set(dealt[r * n:(r + 1) * n])), n, f"round {r}")

    def test_seam_never_repeats_even_when_the_shuffle_would(self):
        lines = ["a", "b", "c"]
        real = random.shuffle
        try:
            # force every shuffle to put "a" last: the next round would open with the line
            # that closed this one (lines are dealt from the end)
            random.shuffle = lambda seq: seq.sort(key=lambda x: x != "a", reverse=True)
            dealt = [bot.bot_line("t", lines) for _ in range(30)]
        finally:
            random.shuffle = real
        for i in range(1, len(dealt)):
            self.assertNotEqual(dealt[i], dealt[i - 1], dealt)

    def test_networks_keep_their_own_jokes_deck(self):
        mt = bot.BOT_JOKES + bot.BOT_JOKES_MT
        mc = bot.BOT_JOKES + bot.BOT_JOKES_MC
        got_mt = {bot.bot_line("jokes_mt", mt) for _ in range(len(mt))}
        got_mc = {bot.bot_line("jokes_mc", mc) for _ in range(len(mc))}
        self.assertEqual(got_mt, set(mt))
        self.assertEqual(got_mc, set(mc))
        self.assertFalse(got_mt & set(bot.BOT_JOKES_MC))
        self.assertFalse(got_mc & set(bot.BOT_JOKES_MT))

    def test_a_changed_table_starts_a_fresh_deck(self):
        bot.bot_line("x", ["a", "b"])
        self.assertIn(bot.bot_line("x", ["c", "d"]), ("c", "d"))

    def test_threads_never_get_the_same_line_in_one_round(self):
        lines = bot.BOT_DOT_LINES
        out, lock = [], threading.Lock()

        def worker():
            for _ in range(len(lines) // 4):
                line = bot.bot_line("dot", lines)
                with lock:
                    out.append(line)
        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(out), len(set(out)))

    def test_empty_table_refuses(self):
        with self.assertRaises(IndexError):
            bot.bot_line("empty", [])


if __name__ == "__main__":
    unittest.main()
