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

    def test_optional_multiline_and_date(self):
        body = "{pickdate:Due}{optional:Details}\n{multiline:Notes=Check order}\n{end}"
        self.box.save(dict(trigger=";task", body=body))
        now = datetime.datetime(2026, 12, 20)
        asks = snippets.expand(self.box, ";task", now=now)["fields"]
        self.assertEqual([a["kind"] for a in asks], ["pickdate", "optional", "multiline"])
        self.assertEqual(snippets.expand(self.box, ";task", {}, now=now)["text"], "2026-12-20")
        values = dict(Details="yes", Due="2028-02-29", Notes="Line 1\nLine 2")
        self.assertEqual(snippets.expand(self.box, ";task", values)["text"], "2028-02-29\nLine 1\nLine 2\n")
        self.assertEqual(snippets.render("{optional:Extra=yes}x{end}")["text"], "x")
        self.assertFalse(snippets.needs_clipboard({"body":body, "kind":"ai"}))
        with self.assertRaises(snippets.SnippetError):
            snippets.render(body, {"Due":"2026-02-29"})
        for invalid in ("{optional:Extra}", "{pickdate:Due=Friday}", "{field:A}{optional:A}x{end}",
                        "".join("{field:x%d}" % i for i in range(13))):
            with self.assertRaises(snippets.SnippetError):
                snippets.fields(invalid)

    def test_group_shortcuts_and_scope(self):
        rule = dict(name="Sales", prefix="/", mode="only", apps=["Mail", "com.edit.app"], delimiters=" ,")
        self.box.save(dict(trigger="hi", group=rule, body="Welcome", formatted=True))
        keys = self.box.triggers()["triggers"]
        self.assertIn("/hi ", keys)
        matcher = snippets.TriggerMatcher(keys)
        self.assertEqual([matcher.feed(c) for c in "/hi,"], [None, None, None, "/hi,"])
        self.assertEqual(snippets.expansion_target(self.box, "/hi,", {}, ["com.edit.app"]), ("hi", ","))
        for apps in ([], ["BadMail"], ["Other"]):
            self.assertEqual(snippets.expansion_target(self.box, "/hi ", {}, apps), (None, ""))
            self.assertEqual(snippets.expansion_target(self.box, "hi", {}, apps, True), (None, ""))
        result = snippets.expand(self.box, "hi", apps=["MAIL"])
        snippets.retain_delimiter(result, ",")
        self.assertEqual(result["text"], "Welcome,")
        self.assertTrue(result["html"].endswith(","))
        self.box.save(dict(trigger=";wrapper", body="{include:hi}"))
        with self.assertRaises(snippets.SnippetError):
            snippets.expand(self.box, ";wrapper", apps=["Elsewhere"])

    def test_group_updates_are_atomic(self):
        rule = dict(name="Office", prefix="/", mode="except", apps=["Notes"], delimiters=" ", keep=False)
        first = self.box.save(dict(trigger="hello", group=rule, body="Hi"))
        self.box.save(dict(trigger="bye", group=rule, body="Goodbye"))
        self.assertEqual(snippets.expansion_target(self.box, "/bye ", {}, ["MAIL"]), ("bye", ""))
        self.assertEqual(snippets.expansion_target(self.box, "/bye ", {}, ["notes"]), (None, ""))
        self.assertEqual(snippets.expansion_target(self.box, "/bye ", {}, []), (None, ""))
        self.box.save(dict(first, group=dict(rule, prefix="@", delimiters="")))
        self.assertIn("@bye", self.box.triggers()["triggers"])
        with self.assertRaises(snippets.SnippetError):
            self.box.save(dict(trigger="@bye", body="Another"))
        with self.assertRaises(snippets.SnippetError):
            self.box.save(dict(first, group=dict(rule, apps=[])))
        self.assertIn("@bye", self.box.triggers()["triggers"])
        self.box.save(dict(first, group=dict(rule, enabled=False)))
        self.assertNotIn("/bye ", self.box.triggers()["triggers"])
        self.assertEqual(snippets.expansion_target(self.box, "bye", {}, ["Mail"], True), (None, ""))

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
