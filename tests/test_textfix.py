"""Fix selected text (app/textfix.py): what the model is asked, and what may replace someone's words."""
from pathlib import Path
import sys
import unittest

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import textfix  # noqa: E402
import toolbox  # noqa: E402


def model(reply, **status):
    def stream(cfg, messages, write, **options):
        stream.asked = (messages, options)
        write(reply)
        return {"phase": "answer", "finish": "stop", **status}
    return stream


class TextFixTest(unittest.TestCase):
    def test_keeps_the_selections_own_edges(self):
        stream = model("Their coming? No, they're coming.\n")
        got = textfix.run({}, {"action": "fix", "text": "  there coming\n\n"}, stream)
        self.assertEqual(got, {"text": "  Their coming? No, they're coming.\n\n"})
        self.assertIn("<text>\nthere coming\n</text>", stream.asked[0][0]["content"])

    def test_wrapping_the_model_adds_is_removed_but_the_persons_quotes_stay(self):
        self.assertEqual(textfix.tidy("hi", '<text>"Hello."</text>', "fix"), "Hello.")
        self.assertEqual(textfix.tidy('"hi"', '"Hello."', "fix"), '"Hello."')
        self.assertEqual(textfix.tidy("Lunch?\n", "Yes, noon works.", "reply_yes"), "Yes, noon works.")

    def test_a_table_comes_back_ready_for_a_spreadsheet(self):
        reply = "```\n| Name | Price |\n|---|:---:|\n| Tea | $3 |\n| Cake |\n```"
        got = textfix.run({}, {"action": "table", "text": "tea 3, cake"}, model(reply))
        self.assertEqual(got, {"text": "Name\tPrice\nTea\t$3\nCake\t"})
        self.assertIn("table", textfix.run({}, {"action": "table", "text": "hi"}, model("No idea."))["error"])

    def test_nothing_to_tabulate_is_said_instead_of_a_one_row_table(self):
        for reply in ("No table.", "| No table |", "| Note |\n|---|"):
            with self.subTest(reply=reply):
                self.assertIn("table", textfix.run({}, {"action": "table", "text": "hi"}, model(reply))["error"])

    def test_the_language_is_kept_with_the_wording_that_works(self):
        for action in ("fix", "shorten", "formal", "friendly", "summarize", "explain"):
            with self.subTest(action=action):
                self.assertIn("Keep the language it is written in", textfix.ACTIONS[action])

    def test_bullets_are_mentioned_only_when_the_person_asks_for_a_list(self):
        for wanted, bullets in (("Turn this into a bulleted list", True), ("use Bullet points", True),
                                ("make this sound more excited", False), ("make it stylistic", False)):
            with self.subTest(wanted=wanted):
                self.assertEqual("•" in textfix.request("custom", "hi", "", wanted)[1], bullets)

    def test_a_cut_off_rewrite_is_never_offered(self):
        got = textfix.run({}, {"action": "fix", "text": "a long text"}, model("a long", finish="length"))
        self.assertNotIn("text", got)
        self.assertIn("too long", got["error"])

    def test_model_problems_are_errors_not_text(self):
        got = textfix.run({}, {"action": "fix", "text": "hi"}, model("The model is loading.", status="unavailable"))
        self.assertEqual(got, {"error": "The model is loading."})
        self.assertIn("error", textfix.run({}, {"action": "fix", "text": "hi"}, model("  ")))

    def test_one_at_a_time_and_free_again_after_a_failure(self):
        def broken(*_, **__):
            self.assertIn("still working", textfix.run({}, {"action": "fix", "text": "x"}, model("y"))["error"])
            raise RuntimeError
        with self.assertRaises(RuntimeError):
            textfix.run({}, {"action": "fix", "text": "x"}, broken)
        self.assertEqual(textfix.run({}, {"action": "fix", "text": "x"}, model("y")), {"text": "y"})

    def test_bad_requests_say_why(self):
        for args in (("fix", " "), ("fix", "x" * (textfix.MAX_TEXT + 1)), ("translate", "hi", "Klingon"),
                     ("custom", "hi", "", " "), ("nope", "hi")):
            with self.subTest(args=args[0]), self.assertRaises(ValueError):
                textfix.request(*args)
        with self.assertRaises(ValueError):
            textfix.run({}, {"action": "fix"}, model("y"))
        self.assertIn("into French", textfix.request("translate", "hi", "French")[1])
        self.assertIn("as a haiku", textfix.request("custom", "hi", "", "as a haiku")[1])

    def test_mac_only_tool_with_a_free_shortcut(self):
        tool = toolbox.get("textfix")
        self.assertEqual(toolbox.hotkey({}, "textfix", toolbox.MAC), "ctrl+option+f")
        self.assertNotIn("textfix", [t.id for t in toolbox.tools(toolbox.WIN)])
        self.assertFalse([c for c in toolbox.clashes({}, toolbox.MAC) if tool.id in (c["id"], c.get("with_id"))])

    def test_the_mac_app_lists_the_same_actions_and_languages(self):
        import re
        import clickactions
        swift = (APP.parent / "macos/Sources/CapyCore/TextFix.swift").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r'id: "(\w+)"', swift)), set(textfix.ACTIONS) | {"translate", "custom"})
        langs = re.search(r"languages = \[(.*?)\]", swift).group(1)
        self.assertEqual(re.findall(r'"(\w+)"', langs), clickactions.LANGS)


if __name__ == "__main__":
    unittest.main()
