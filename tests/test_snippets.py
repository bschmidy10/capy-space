"""Text snippets: templates, trigger matching, the saved list, expansion and the HTTP routes."""
import datetime as dt
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "app"))
import snippetroutes  # noqa: E402
import snippets  # noqa: E402
import snippets_win  # noqa: E402

NOW = dt.datetime(2026, 1, 31, 15, 4, 5)


class TemplateTests(unittest.TestCase):
    def test_plain_text_and_escaped_braces(self):
        self.assertEqual(snippets.render("Hi {{there}}", now=NOW), {"text": "Hi {there}", "cursor_back": 0})

    def test_dates_times_and_offsets(self):
        self.assertEqual(snippets.render("{date}", now=NOW)["text"], "January 31, 2026")
        self.assertEqual(snippets.render("{time}", now=NOW)["text"], "3:04 PM")
        self.assertEqual(snippets.render("{date:YYYY-MM-DD} {time:HH:mm:ss}", now=NOW)["text"], "2026-01-31 15:04:05")
        self.assertEqual(snippets.render("{date+1m:ddd MMM D}", now=NOW)["text"], "Sat Feb 28")  # clamps to month end
        self.assertEqual(snippets.render("{date-1w:D/M/YY}", now=NOW)["text"], "24/1/26")
        self.assertEqual(snippets.render("{date+1y:[Due] dddd}", now=NOW)["text"], "Due Sunday")

    def test_fields_choices_and_cursor(self):
        body = "Hi {field:Name=there}, {choice:When=today|tomorrow}. {cursor}Thanks, {field:Name}"
        self.assertEqual(snippets.fields(body), [{"name": "Name", "default": "there"},
                                                 {"name": "When", "options": ["today", "tomorrow"]}])
        out = snippets.render(body, {"Name": "Ana", "When": "tomorrow"}, now=NOW)
        self.assertEqual(out["text"], "Hi Ana, tomorrow. Thanks, Ana")
        self.assertEqual(out["cursor_back"], len("Thanks, Ana"))
        # Defaults fill in, and a choice that isn't on the list falls back to the first one.
        self.assertEqual(snippets.render(body, {"When": "never"}, now=NOW)["text"], "Hi there, today. Thanks, there")

    def test_clipboard(self):
        self.assertEqual(snippets.render("> {clipboard}", clipboard="copied")["text"], "> copied")

    def test_caret_steps_count_what_a_person_sees(self):
        self.assertEqual(snippets.caret_steps("abc"), 3)
        self.assertEqual(snippets.caret_steps("e\u0301"), 1)  # e + combining accent
        self.assertEqual(snippets.caret_steps("👍🏽"), 1)
        self.assertEqual(snippets.caret_steps("👨‍👩‍👧"), 1)

    def test_bad_bodies_explain_themselves(self):
        for body in ("{nope}", "{date+3x}", "{field:}", "{choice:Pick=one}", "stray { brace", "a } b",
                     "{cursor}{cursor}"):
            with self.subTest(body=body), self.assertRaises(snippets.SnippetError):
                snippets.parse(body)


class MatcherTests(unittest.TestCase):
    def typed(self, matcher, text):
        return [hit for hit in map(matcher.feed, text) if hit]

    def test_fires_on_the_last_character(self):
        m = snippets.TriggerMatcher([";sig", ";date"])
        self.assertEqual(self.typed(m, "Thanks;sig"), [";sig"])
        self.assertEqual(self.typed(m, " ;date"), [";date"])

    def test_word_triggers_need_a_word_start(self):
        m = snippets.TriggerMatcher(["btw"])
        self.assertEqual(self.typed(m, "abtw"), [])
        self.assertEqual(self.typed(m, " btw"), ["btw"])

    def test_backspace_reset_and_control_keys(self):
        m = snippets.TriggerMatcher([";ok"])
        self.typed(m, ";ox")
        m.backspace()
        self.assertEqual(m.feed("k"), ";ok")
        self.typed(m, ";o")
        self.assertIsNone(m.feed("\r"))
        self.assertIsNone(m.feed("k"))

    def test_buffer_stays_short(self):
        m = snippets.TriggerMatcher([";x"])
        self.typed(m, "a" * 500)
        self.assertLessEqual(len(m.buffer), snippets.MAX_TRIGGER + 1)

    def test_no_triggers_no_buffer(self):
        m = snippets.TriggerMatcher()
        self.typed(m, "secret")
        self.assertEqual(m.buffer, "")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = snippets.Store(Path(self.dir.name))

    def tearDown(self):
        self.dir.cleanup()

    def test_defaults_until_the_first_save(self):
        live = self.store.triggers()
        self.assertTrue(live["enabled"])
        self.assertIn(";sig", live["triggers"])
        self.assertIn(";fix", live["triggers"])
        self.assertFalse((Path(self.dir.name) / snippets.FILE).exists())

    def test_save_edit_delete_and_versions(self):
        first = self.store.triggers()["version"]
        saved = self.store.save({"trigger": ";addr", "body": "1 Main St", "name": "Address"})
        second = self.store.triggers()["version"]
        self.assertNotEqual(first, second)
        self.assertIn(";addr", self.store.triggers()["triggers"])
        self.store.save({**saved, "body": "2 Main St"})
        self.assertEqual(self.store.find(";addr")["body"], "2 Main St")
        with self.assertRaises(snippets.SnippetError):
            self.store.save({"trigger": ";addr", "body": "dupe"})
        self.store.delete(saved["id"])
        self.assertIsNone(self.store.find(";addr"))
        with self.assertRaises(LookupError):
            self.store.delete(saved["id"])
        # A fresh Store reads the same file.
        again = snippets.Store(Path(self.dir.name))
        self.assertEqual(again.triggers(), self.store.triggers())

    def test_switches(self):
        saved = self.store.save({"trigger": ";one", "body": "1", "enabled": False})
        self.assertNotIn(";one", self.store.triggers()["triggers"])
        self.store.save({**saved, "enabled": True})
        self.store.set_enabled(False)
        self.assertEqual(self.store.triggers(), {"enabled": False, "version": self.store.load()["version"],
                                                 "triggers": []})
        self.assertIsNone(self.store.find(";one"))
        self.store.set_enabled(True)
        off = {"toolbox": {"snippets": {"on": False}}}
        self.assertEqual(self.store.triggers(off)["triggers"], [])
        self.assertIsNone(self.store.find(";one", off))
        self.assertTrue(snippets.toolbox_on({"toolbox": {"snippets": {"on": True}}}))

    def test_bad_triggers(self):
        for trigger in ("x", "has space", "{x}", "a" * 33, ";tab\t"):
            with self.subTest(trigger=trigger), self.assertRaises(snippets.SnippetError):
                self.store.save({"trigger": trigger, "body": "text"})

    def test_damaged_file_keeps_good_entries(self):
        path = Path(self.dir.name) / snippets.FILE
        path.write_text(json.dumps({"enabled": True, "snippets": [
            {"trigger": ";ok", "body": "fine"}, {"trigger": "x", "body": "bad trigger"},
            {"trigger": ";ok", "body": "duplicate"}, "junk"]}), encoding="utf-8")
        self.assertEqual(self.store.triggers()["triggers"], [";ok"])
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.store.triggers()["triggers"], [";ok"])  # the last good list stays


class QuickTests(unittest.TestCase):
    """Keeping a clip as a snippet, with a trigger Capy picks."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.box = snippets.Store(Path(tmp.name))

    def test_picks_a_trigger_and_keeps_braces_literal(self):
        saved, new = self.box.quick("  The office {main} address\r\n1 Main Street\n")
        self.assertEqual((saved["trigger"], new), (";office", True))
        self.assertEqual(snippets.render(saved["body"])["text"], "The office {main} address\n1 Main Street")
        self.assertEqual(self.box.quick("The office {main} address\n1 Main Street"), (saved, False))
        with self.assertRaises(snippets.SnippetError):
            self.box.quick(" \n")

    def test_suggestions_never_get_in_each_others_way(self):
        def item(trigger, **group):
            return {"trigger": trigger, "id": trigger, "enabled": True, **({"group": group} if group else {})}
        suggest = snippets.suggest_trigger
        self.assertEqual(suggest("ann@example.com", []), ";email")
        self.assertEqual(suggest("https://example.com/a", []), ";link")
        self.assertEqual(suggest("+1 (555) 010-0100", []), ";phone")
        self.assertEqual(suggest("...", []), "")
        self.assertEqual(suggest("home base", [item(";home")]), ";hb")
        self.assertEqual(suggest("home", [item(";home")]), ";2home")
        self.assertNotIn(suggest("home base", [item(";ho")]), (";home", ";homeb"))  # ;ho would fire first
        self.assertEqual(suggest("home", [item(";homework")]), ";2home")  # ;home would fire inside ;homework


class ExpandTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = snippets.Store(Path(self.dir.name))

    def tearDown(self):
        self.dir.cleanup()

    def test_text_snippet(self):
        self.assertEqual(snippets.expand(self.store, ";iso", now=NOW),
                         {"status": "ok", "text": "2026-01-31 15:04", "cursor_back": 0})
        self.assertEqual(snippets.expand(self.store, ";nope"), {"status": "none"})

    def test_fields_are_asked_first(self):
        reply = snippets.expand(self.store, ";mtg")
        self.assertEqual(reply["status"], "fields")
        self.assertEqual([f["name"] for f in reply["fields"]], ["Name", "When"])
        done = snippets.expand(self.store, ";mtg", {"Name": "Sam", "When": "yesterday"})
        self.assertTrue(done["text"].startswith("Hi Sam,\n\nThanks for meeting yesterday. "))
        self.assertEqual(done["cursor_back"], len("\n\nBest,"))

    def test_clipboard_read_only_when_needed(self):
        reads = []

        def clip():
            reads.append(1)
            return "copied"
        snippets.expand(self.store, ";iso", clipboard=clip, now=NOW)
        self.assertEqual(reads, [])
        self.store.save({"trigger": ";quote", "body": "“{clipboard}”"})
        self.assertEqual(snippets.expand(self.store, ";quote", clipboard=clip)["text"], "“copied”")
        self.assertEqual(reads, [1])

    def test_ai_rewrites_the_clipboard(self):
        asked = []

        def ai(messages):
            asked.append(messages)
            return '"I have a cat."'
        reply = snippets.expand(self.store, ";fix", clipboard=lambda: "i has a cat", ai=ai)
        self.assertEqual(reply, {"status": "ok", "text": "I have a cat.", "cursor_back": 0})
        self.assertEqual(asked[0][0]["content"], snippets.AI_SYSTEM)
        self.assertIn("i has a cat", asked[0][1]["content"])
        self.assertIn("Fix the spelling", asked[0][1]["content"])

    def test_ai_needs_copied_text_and_a_model(self):
        self.assertEqual(snippets.expand(self.store, ";fix", clipboard=lambda: "  ", ai=lambda m: "x")["status"], "error")
        self.assertEqual(snippets.expand(self.store, ";fix", clipboard=lambda: "text")["status"], "error")

        def broken(messages):
            raise RuntimeError("model down")
        self.assertEqual(snippets.expand(self.store, ";fix", clipboard=lambda: "t", ai=broken)["status"], "error")
        self.assertEqual(snippets.expand(self.store, ";fix", clipboard=lambda: "t", ai=lambda m: " ")["status"], "error")

    def test_ai_from_fill_ins_needs_no_clipboard(self):
        self.store.save({"trigger": ";no", "kind": "ai", "body": "Write a kind one-line no to {field:Who}."})
        self.assertEqual(snippets.expand(self.store, ";no")["status"], "fields")
        reply = snippets.expand(self.store, ";no", {"Who": "Sam"}, clipboard=lambda: "", ai=lambda m: "No thanks, Sam!")
        self.assertEqual(reply["text"], "No thanks, Sam!")

    def test_ai_reply_cleanup(self):
        self.assertEqual(snippets.clean_ai_reply("```text\nFixed.\n```"), "Fixed.")
        self.assertEqual(snippets.clean_ai_reply("“Quoted.”"), "Quoted.")


class FakeHandler:
    def __init__(self, body=None, origin=None):
        raw = b"" if body is None else json.dumps(body).encode()
        self.headers = _Headers({"Host": "127.0.0.1:18200", "Content-Length": str(len(raw)),
                                 "Content-Type": "application/json", **({"Origin": origin} if origin else {})})
        self.rfile = io.BytesIO(raw)
        self.sent = None

    def _json(self, obj, code=200):
        self.sent = (code, obj)


class _Headers(dict):
    def get_content_type(self):
        return self.get("Content-Type", "").split(";")[0]


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.app = types.SimpleNamespace(DATA=Path(self.dir.name))
        self.env = types.SimpleNamespace(cfg={})
        snippetroutes._stores.clear()

    def tearDown(self):
        self.dir.cleanup()

    def call(self, method, path, body=None, origin=None):
        h = FakeHandler(body, origin)
        snippetroutes.handle(h, method, types.SimpleNamespace(path=path), self.env, self.app)
        return h.sent

    def test_list_triggers_save_and_preview(self):
        code, listing = self.call("GET", "/api/snippets")
        self.assertEqual(code, 200)
        self.assertEqual(listing["tool"]["id"], "snippets")
        code, live = self.call("GET", "/api/snippets/triggers")
        self.assertNotIn("snippets", live)  # a watcher gets triggers only
        code, saved = self.call("POST", "/api/snippets/save", {"snippet": {"trigger": ";hi", "body": "Hello"}})
        self.assertEqual(code, 200)
        self.assertIn(";hi", saved["triggers"])
        code, quick = self.call("POST", "/api/snippets/quick", {"text": "Home address"})
        self.assertEqual((code, quick["typed"], quick["new"]), (200, ";home", True))
        self.assertEqual(self.call("POST", "/api/snippets/quick", {})[0], 400)
        code, bad = self.call("POST", "/api/snippets/save", {"snippet": {"trigger": "x", "body": "Hello"}})
        self.assertEqual(code, 400)
        self.assertIn("trigger", bad["error"])
        code, preview = self.call("POST", "/api/snippets/preview", {"body": "Hi {field:Name}"})
        self.assertEqual(preview["fields"], [{"name": "Name", "default": ""}])
        code, expanded = self.call("POST", "/api/snippets/expand", {"trigger": ";hi"})
        self.assertEqual(expanded, {"status": "ok", "text": "Hello", "cursor_back": 0})

    def test_switch_and_delete(self):
        code, live = self.call("POST", "/api/snippets/enabled", {"enabled": False})
        self.assertEqual((code, live["triggers"], live["enabled"], live["toolbox_on"]), (200, [], False, True))
        self.env.cfg = {"toolbox": {"snippets": {"on": False}}}  # off in Settings › Toolbox too
        code, live = self.call("POST", "/api/snippets/enabled", {"enabled": True})
        self.assertEqual((code, live["triggers"], live["enabled"], live["toolbox_on"]), (200, [], True, False))
        self.assertEqual(self.call("POST", "/api/snippets/enabled", {"enabled": "no"})[0], 400)
        self.assertEqual(self.call("POST", "/api/snippets/delete", {"id": "missing"})[0], 404)

    def test_cross_site_requests_are_refused(self):
        self.assertEqual(self.call("GET", "/api/snippets", origin="https://evil.example")[0], 403)

    def test_watchers_may_expand_while_locked(self):
        self.assertEqual(snippetroutes.UNLOCKED_PATHS, {"/api/snippets/triggers", "/api/snippets/expand"})


class WindowsTypingTests(unittest.TestCase):
    def test_key_events(self):
        events = snippets_win.key_events(2, "a\nb", 1)
        self.assertEqual(events[:4], [(8, 0, 0), (8, 0, 2), (8, 0, 0), (8, 0, 2)])  # two backspaces
        self.assertEqual(events[4:6], [(0, ord("a"), 4), (0, ord("a"), 6)])
        self.assertEqual(events[6:10], [(16, 0, 0), (13, 0, 0), (13, 0, 2), (16, 0, 2)])  # Shift+Enter
        self.assertEqual(events[-2:], [(0x25, 0, 0), (0x25, 0, 2)])  # one Left arrow

    def test_surrogate_pairs(self):
        events = snippets_win.key_events(0, "😀", 0)
        self.assertEqual([unit for _, unit, flags in events if not flags & 2], [0xD83D, 0xDE00])

    def test_erase_counts_visible_characters(self):
        self.assertEqual(snippets_win.erase_count(";sig"), 4)
        self.assertEqual(snippets_win.erase_count(";café"), 5)


class ToolboxTests(unittest.TestCase):
    def test_registered_with_the_toolbox(self):
        import toolbox
        tool = toolbox.get("snippets")
        self.assertIsNotNone(tool)
        self.assertEqual((tool.page, tool.mac_hotkey, tool.win_hotkey), ("snippets", "off", "off"))
        self.assertTrue(snippets.toolbox_on({}))
        self.assertFalse(snippets.toolbox_on({"toolbox": {"snippets": {"on": False}}}))


class WiringTests(unittest.TestCase):
    def test_helper_and_page_are_registered(self):
        source = (PROJECT / "app" / "myrecall.py").read_text(encoding="utf-8")
        self.assertIn('"snippets": "snippets_win.py"', source)
        self.assertIn('u.path.startswith("/api/snippets/")', source)
        index = (PROJECT / "app" / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-nav="snippets"', index)
        self.assertIn('<script src="/snippets.js"></script>', index)
        self.assertIn('"/snippets.js"', (PROJECT / "app" / "getroutes.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
