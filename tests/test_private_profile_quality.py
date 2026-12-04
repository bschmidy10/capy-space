"""Memory, briefing, and message ingestion with isolated storage and synthetic Win32 buffers."""
import base64
import ctypes
import json
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch


APP = Path(__file__).resolve().parents[1] / "app"


@unittest.skipUnless(sys.platform == "win32", "Uses Windows DPAPI and WCHAR buffers")
class PrivateProfileQuality(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch.object(sys, "path", [str(APP), *sys.path]))
        # Discard modules initialized with this suite's disposable profile paths.
        cls.enterClassContext(patch.dict(sys.modules))

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="capy-fixture-profile-")))
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.root), APPDATA=str(self.root),
                                     USERPROFILE=str(self.root), MYRECALL_ROOT=str(self.root)))
        import briefing
        import capymem
        import clipboard
        import myrecall
        self.mem, self.brief, self.clip, self.app = capymem, briefing, clipboard, myrecall
        self.enterContext(patch.object(capymem, "PATH", self.root / "memory.dat"))
        self.enterContext(patch.object(capymem, "_cache", {}))
        self.enterContext(patch.object(capymem, "EMBED", None))
        self.enterContext(patch.object(briefing, "_cache", {}))
        self.enterContext(patch.object(briefing.shieldpolicy, "enabled", return_value=True))
        self.enterContext(patch.dict(sys.modules, websearch=types.ModuleType("websearch")))
        self.enterContext(patch.object(myrecall, "set_prefs", side_effect=AssertionError("settings write")))
        self.enterContext(patch.object(myrecall, "llm_once", side_effect=AssertionError("model call")))
        self.locked = False
        self.enterContext(patch.object(myrecall.LOCK, "locked", side_effect=lambda cfg: self.locked))
        self.cfg = {"capy_memory": True}

    def remember(self, question):
        result = self.app.memory_command(self.cfg, question)
        self.assertTrue(result.get("saved"), result)
        return result["saved"]["id"]

    def test_dpapi_cold_reload_lock_unlock_and_clear(self):
        self.remember("Call me Tess")
        self.remember("Remember that I prefer indigo notebooks")
        persisted = base64.b64decode(self.mem.PATH.read_bytes(), validate=True)
        self.assertNotIn(b"indigo", persisted)
        self.assertIn(b"indigo", self.mem._dpapi(persisted, False))
        self.mem._cache.clear()
        self.assertIn("indigo", self.app.memory_command(self.cfg, "show me your memory")["reply"])
        self.locked = True
        self.assertIn("locked", self.app.memory_command(self.cfg, "show me your memory")["reply"])
        block = self.app.memory_block(self.cfg, "What do I prefer?")
        self.assertIn("Tess", block)
        self.assertNotIn("indigo", block)
        self.locked = False
        self.assertIn("indigo", self.app.memory_block(self.cfg, "What do I prefer?"))
        self.assertTrue(self.app.memory_command(self.cfg, "forget indigo notebooks")["forgot"])
        self.mem._cache.clear()
        self.assertEqual(self.mem.profile()["name"], "Tess")
        self.assertNotIn("indigo", str(self.mem.public()))
        self.mem.clear()
        self.mem._cache.clear()
        self.assertEqual(self.mem.public(), {"profile": {}, "items": []})

    def test_forget_profile_field_keeps_unrelated_note(self):
        self.remember("Call me Tess")
        self.remember("Remember that the project name is Meadow")
        self.app.memory_command(self.cfg, "forget my name")
        self.mem._cache.clear()
        self.assertNotIn("name", self.mem.profile())
        self.assertNotIn("Tess", str(self.mem.public()))
        self.assertIn("Meadow", str(self.mem.public()))

    def test_removing_the_current_profile_note_by_id(self):
        old = self.remember("Call me Tess")
        current = self.remember("Call me Rowan")
        self.assertTrue(self.mem.remove(old))
        self.assertEqual(self.mem.profile()["name"], "Rowan")
        self.assertTrue(self.mem.remove(current))
        self.mem._cache.clear()
        self.assertNotIn("name", self.mem.profile())

    def test_memory_secret_detector_failure_and_private_key_marker(self):
        import redact
        with patch.object(redact, "find", side_effect=RuntimeError("fixture unavailable")):
            self.assertIsNone(self.mem.add("A synthetic note during detector failure"))
        self.assertIsNone(self.mem.add("-----BEGIN PRIVATE KEY----- fixture marker only"))
        self.assertIsNone(self.mem.add("password: SYNTHETIC_MARKER"))
        self.assertEqual(self.mem.public()["items"], [])

    def test_rejected_command_has_no_profile_or_preference_side_effect(self):
        for question in ("Call me Password", "Remember that my password is synthetic metric"):
            with self.subTest(question=question):
                self.assertNotIn("saved", self.app.memory_command(self.cfg, question))
        self.mem._cache.clear()
        self.assertEqual(self.mem.public(), {"items":[], "profile":{}})

    def test_briefing_refreshes_after_clear_and_hides_locked_sections(self):
        self.remember("Call me Tess")
        self.remember("Remember to file the indigo sample")
        with patch.object(self.app, "day_summary", return_value={"apps":[("Fixture", 8)], "label":"Yesterday",
                                                                "last":"Synthetic draft", "meetings":[]}) as day:
            ctx = self.app.briefing_ctx(self.cfg)
            brief = lambda: self.brief.build(self.cfg, ctx, intro=False)
            first = brief()
            self.assertIn("Tess", first["hello"])
            self.assertIn("indigo", first["text"])
            self.assertIn("Synthetic draft", first["text"])
            self.assertEqual(first["cards"], [])
            self.locked = True
            day.reset_mock()
            locked = brief()
            day.assert_not_called()
            self.assertTrue(locked["locked"])
            self.assertIsNone(locked["yesterday"])
            self.assertEqual(locked["reminders"], [])
            self.assertNotIn("indigo", str(locked))
            self.locked = False
            self.assertIn("indigo", brief()["text"])
            self.mem.clear()
            after = brief()
            self.assertNotIn("Tess", str(after))
            self.assertNotIn("indigo", str(after))

    def test_lock_during_briefing(self):
        def day():
            self.locked = True
            return {"apps":[("Fixture", 1)], "label":"Yesterday", "last":"private fixture draft"}

        ctx = {"unlocked": lambda: not self.locked, "day_summary":day, "name":lambda: "",
               "reminders":Mock(return_value=[{"text":"private fixture reminder"}]),
               "llm":Mock(return_value="private fixture introduction")}
        result = self.brief.build({}, ctx)
        self.assertTrue(result["locked"])
        self.assertNotIn("private fixture", json.dumps(result))
        ctx["reminders"].assert_not_called()
        ctx["llm"].assert_not_called()

    def test_lock_while_generating_briefing_intro(self):
        def local_stub(_prompt):
            self.locked = True
            return "private fixture introduction"

        ctx = {"unlocked":lambda: not self.locked, "day_summary":lambda: None, "name":lambda: "",
               "reminders":lambda: [{"text":"private fixture reminder"}], "llm":local_stub}
        result = self.brief.build({}, ctx)
        self.assertTrue(result["locked"])
        self.assertNotIn("private fixture", json.dumps(result))

    def test_win32_clipboard_consent_flags(self):
        clip = self.clip
        user, kernel = Mock(), Mock()
        text = ctypes.create_unicode_buffer("Synthetic allowed clipboard text")
        flag = ctypes.c_uint32(1)
        handles = {13:text, 101:flag}
        formats = {"CanIncludeInClipboardHistory":101, "Clipboard Viewer Ignore":102,
                   "ExcludeClipboardContentFromMonitorProcessing":103}
        available = {13, 101}
        user.OpenClipboard.return_value = True
        user.RegisterClipboardFormatW.side_effect = formats.__getitem__
        user.IsClipboardFormatAvailable.side_effect = available.__contains__
        user.GetClipboardData.side_effect = lambda f: f
        kernel.GlobalLock.side_effect = lambda h: ctypes.addressof(handles[h])
        kernel.GlobalSize.side_effect = lambda h: ctypes.sizeof(handles[h])
        with patch.object(clip, "user32", user), patch.object(clip, "kernel32", kernel):
            self.assertEqual(clip.read_text(), (text.value, ""))
            flag.value = 0
            self.assertIsNone(clip.read_text()[0])
            flag.value = 1
            for fmt in (102, 103):
                available.add(fmt)
                self.assertIsNone(clip.read_text()[0])
                available.remove(fmt)
            user.GetClipboardData.side_effect = lambda f: 0 if f == 101 else f
            self.assertIsNone(clip.read_text()[0])
            self.assertEqual(user.CloseClipboard.call_count, 5)
            available.remove(101)
            handles[13] = ctypes.create_unicode_buffer("x" * (clip.MAX_CHARS + 1))
            self.assertIsNone(clip.read_text()[0])

    def clipboard_ingestion(self):
        path = self.root / "clips.db"
        def db():
            c = sqlite3.connect(path)
            c.row_factory = sqlite3.Row
            return c
        with closing(db()) as c:
            self.app.clipstore.initialize(c)
        self.enterContext(patch.object(self.clip, "_foreground_stamp", return_value=(1, 1, 1)))
        cfg = {"exclude_processes":["FixtureVault.exe"], "exclude_title_keywords":["Private fixture"],
               "exclude_private":True, "exclude_sites":["example.invalid"]}
        state = {"paused":False}
        fg = {"app":"FixtureNotes.exe", "title":"Synthetic note", "hwnd":0}
        self.enterContext(patch.object(self.app, "foreground_window", return_value=fg))
        self.enterContext(patch.object(self.app, "db", side_effect=db))
        watcher = self.clip.ClipWatcher(self.app.make_clip_handler(cfg, state))
        def copied(value):
            with patch.object(self.clip, "read_text", return_value=(value, "")):
                watcher._wndproc(0, self.clip.WM_CLIPBOARDUPDATE, 0, 0)
        def rows():
            with closing(db()) as c:
                return [r[0] for r in c.execute("SELECT text FROM clips ORDER BY id")]
        return copied, rows, state, fg

    def test_clipboard_ingestion_exclusions_and_recopy(self):
        copied, rows, state, fg = self.clipboard_ingestion()
        state["paused"] = True
        copied("Synthetic public notebook")
        self.assertEqual(rows(), [])
        state["paused"] = False
        copied("Synthetic public notebook")
        copied("Synthetic public notebook")
        fg["app"] = "FixtureVault.exe"
        copied("Excluded app fixture")
        fg.update(app="FixtureNotes.exe", title="Private fixture")
        copied("Excluded title fixture")
        fg.update(app="FixtureBrowser.exe", title="Fixture tab", hwnd=42)
        browser = types.SimpleNamespace(inspect=Mock(), site_matches=Mock())
        with patch.dict(sys.modules, browser=browser):
            browser.inspect.return_value = {"browser":True, "private":True, "host":"", "url":""}
            copied("Private browsing fixture")
            browser.inspect.return_value = {"browser":True, "private":False, "host":"example.invalid",
                                            "url":"https://example.invalid/"}
            browser.site_matches.return_value = "example.invalid"
            copied("Excluded site fixture")
        self.assertEqual(rows(), ["Synthetic public notebook"])

    def test_clipboard_ingestion_sensitive_content(self):
        copied, rows, _, _ = self.clipboard_ingestion()
        for value in ("password: SYNTHETIC_MARKER", "Test card 4242 4242 4242 4242",
                      "-----BEGIN PRIVATE KEY-----\nfixture only",
                      "Sample line\n" * 405 + "password: SYNTHETIC_MARKER"):
            with self.subTest(prefix=value[:12]):
                copied(value)
                self.assertNotIn(value, rows())
