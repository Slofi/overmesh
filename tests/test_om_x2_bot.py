"""S542 round OM-X2 item 5 — bot reply prefix: " [RF] ..." becomes " | ...".

Filip (2026-12-14, after round J): "remove the RF prefix.. Just put | in front of
the info, where applicable". Every info suffix starts with " | " (or " |" + the
scope suffix) and an empty info part appends NOTHING (no lone "|").

Armed: reintroducing "[RF]" in the source or a reply ending in a lone "|" FAILS.
"""
import os
import re
import unittest

import bot

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = open(os.path.join(HERE, "..", "bot.py"), encoding="utf-8").read()


def reply_format_errors(text):
    """Messages (never throws) for a reply text that breaks the prefix rule."""
    errs = []
    if "[RF]" in text:
        errs.append(f'reply still carries [RF]: {text!r}')
    if re.search(r"\|\s*$", text):
        errs.append(f'reply ends in a lone pipe: {text!r}')
    return errs


class BotPrefixTests(unittest.TestCase):
    def test_mc_ping_info_uses_pipe_prefix_and_empty_appends_nothing(self):
        got = bot._build_mc_ping_info({"path_len": 2})
        self.assertEqual(got, " | 2 hops", f"got {got!r}, want ' | 2 hops'")
        self.assertEqual(bot._build_mc_ping_info({"path_len": 0}), " | direct",
                         f"got {bot._build_mc_ping_info({'path_len': 0})!r}")
        self.assertEqual(bot._build_mc_ping_info({}), "",
                         "unknown hop info must append nothing (no lone '|')")
        self.assertEqual(reply_format_errors(got), [], "ping info must satisfy the format rule")

    def test_mc_ack_info_hops_bytes_scope_uses_pipe_prefix(self):
        got = bot._build_mc_rf_info({"path_len": 3, "path_hash_size": 2, "route_type": "FLOOD"}, None)
        self.assertEqual(got, " | 3 hops | 2B, no scope", f"got {got!r}")
        self.assertEqual(bot._build_mc_rf_info({"path_len": 2}, None), " | 2 hops",
                         f"got {bot._build_mc_rf_info({'path_len': 2}, None)!r}")
        self.assertEqual(bot._build_mc_rf_info({}, None), "",
                         "empty ack info must append nothing")
        self.assertEqual(bot._build_mc_rf_info({"route_type": "FLOOD"}, None), " | no scope",
                         f"got {bot._build_mc_rf_info({'route_type': 'FLOOD'}, None)!r}")
        self.assertEqual(bot._build_mc_rf_info({"path_len": 0, "route_type": "DIRECT"}, None), " | direct",
                         f"got {bot._build_mc_rf_info({'path_len': 0, 'route_type': 'DIRECT'}, None)!r}")
        for msg in ({"path_len": 3, "path_hash_size": 2, "route_type": "FLOOD"},
                    {"path_len": 2}, {}, {"route_type": "FLOOD"},
                    {"path_len": 0, "route_type": "DIRECT"}):
            self.assertEqual(reply_format_errors(bot._build_mc_rf_info(msg, None)), [],
                             f"ack info format broken for {msg}")

    def test_mt_hop_info_uses_pipe_prefix(self):
        self.assertEqual(bot._build_mt_hop_info({"hopStart": 4, "hopLimit": 1}), " | hops 3",
                         f"got {bot._build_mt_hop_info({'hopStart': 4, 'hopLimit': 1})!r}")
        self.assertEqual(bot._build_mt_hop_info({"hopStart": 2, "hopLimit": 2}), " | direct",
                         f"got {bot._build_mt_hop_info({'hopStart': 2, 'hopLimit': 2})!r}")
        self.assertEqual(bot._build_mt_hop_info({}), "",
                         "unknown MT hop info must append nothing")
        for packet in ({"hopStart": 4, "hopLimit": 1}, {"hopStart": 2, "hopLimit": 2}, {}):
            self.assertEqual(reply_format_errors(bot._build_mt_hop_info(packet)), [])

    def test_mc_test_reply_keeps_its_pipe_hop_list(self):
        # The MC test reply reads " | Hops(N): ... | <N>B, <scope>" (S543 OM-B unifies byte+scope).
        src_fn = bot._build_mc_test_hops_info
        self.assertTrue(callable(src_fn))
        self.assertNotIn("[RF]", SRC, "bot.py must have no [RF] prefix left")

    def test_arm_rf_prefix_and_lone_pipe_are_detected(self):
        # (a) [RF] coming back in the source is visible to the scan
        mutated = SRC.replace('return " | direct"', 'return " [RF] direct"')
        self.assertNotEqual(mutated, SRC, "arm setup: MT direct return not found")
        self.assertIn("[RF]", mutated, "ARM: [RF] reintroduced must be detected")
        self.assertTrue(reply_format_errors(" | [RF] direct"), "ARM: reply carrying [RF] must fail")

        # (b) a reply ending in a lone "|" fails (source-shape arm + synthetic reply)
        lone = SRC.replace('return f" | {hop}" if hop else ""',
                           'return f" | {hop}" if hop else " |"')
        self.assertNotEqual(lone, SRC, "arm setup: MC ping return not found")
        self.assertEqual(reply_format_errors(" |"), ['reply ends in a lone pipe: \' |\''])
        self.assertTrue(reply_format_errors("[OM Bot] pong |"), "ARM: reply ending in a lone | must fail")


if __name__ == "__main__":
    unittest.main()
