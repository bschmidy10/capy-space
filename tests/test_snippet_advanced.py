import datetime
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import snippets


class AdvancedSnippets(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.box = snippets.Store(Path(root.name))

    def test_nesting_conditions_and_date(self):
        self.box.save({"trigger": ";team", "body": "{choice:Plan=Plus|Basic}{if:Plan=Plus} Support{end}"})
        self.box.save({"trigger": ";quote", "body": "{include:;team} {date+1b:YYYY-MM-DD}"})
        friday = datetime.datetime(2026, 12, 18)
        self.assertEqual(snippets.expand(self.box, ";quote", {"Plan": "Plus"}, now=friday)["text"], "Plus Support 2026-12-21")
        self.assertEqual(snippets.expand(self.box, ";quote", {"Plan": "Basic"}, now=friday)["text"], "Basic 2026-12-21")
        self.assertEqual(snippets.shift(friday, "-1b").day, 17)

    def test_limits(self):
        self.box.save({"trigger": ";loop", "body": "{include:;loop}"})
        with self.assertRaises(snippets.SnippetError):
            snippets.expand(self.box, ";loop")
        for body in ["{end}", "{if:Name=Joe}", "{delay:9999}", "{script:untrusted}", "{tab}"*13]:
            with self.assertRaises(snippets.SnippetError):
                snippets.render(body)

    def test_actions_are_data(self):
        result = snippets.render("{clipboard}{tab}ok{delay:10}{script:javascript}", clipboard="{return}")
        self.assertEqual(result["steps"][0], {"action": "tab", "arg": None, "text": "{return}"})
        self.assertEqual(result["steps"][2]["arg"], "javascript")

    def test_formatted_and_usage(self):
        old = self.box.save({"trigger": ";rich", "body": "**Hi** <img src=x>", "formatted": True})
        self.assertIn("<strong>Hi</strong> &lt;img", snippets.expand(self.box, ";rich")["html"])
        before = self.box.triggers()
        self.box.note_use(";rich", 12)
        self.assertEqual(self.box.triggers(), before)
        self.box.save(dict(old, body="Edited"))
        state = snippets.Store(self.box.path.parent).listing()
        self.assertEqual(state["versions"][0]["body"], old["body"])
        self.assertEqual(state["usage"][old["id"]], [1, 7])
