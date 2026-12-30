"""Only synthetic text, fixture rows and throwaway storage. No system clipboard or live profile."""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import clipstore
import history
import myrecall as app
import privacy_session as session
import recent_privacy as recent
import recentlydeleted
import redact


class PrivacySessionTests(unittest.TestCase):
    def test_clipboard_heuristics(self):
        for text in ("436 028", "867530", "One-time code 243577", "Zp4!uv389QV", "ZZ24-XP3E-93J6",
                     "x7de 89ed 4h8c 9p01", "Reminder\n223314", "Account password: demo-only"):
            self.assertTrue(redact.unsafe_copy(text), text)
        for text in ("Meet after lunch at 11", "https://example.org/Q2-Demo123", "Notes for Friday", "hello", "123"):
            self.assertFalse(redact.unsafe_copy(text), text)

    def test_clipboard_markup_is_not_a_password(self):
        from clipformats import _BasicHTML, _Skipped, _screen
        _screen("Version:1.0\r\nStartHTML:0000000105\r\nEndHTML:0000000305\r\n<b>Safe</b>")
        _BasicHTML(False).sanitized("<b>Safe</b>", None)
        with self.assertRaises(_Skipped):
            _screen('<i title="password: sensitive-word">Safe</i>')
        with self.assertRaises(_Skipped):
            _BasicHTML(False).sanitized("<b>436</b>028", None)

    def test_remote_matching(self):
        for fg in ({"app": "Screen Sharing"}, {"exe": r"C:\Windows\System32\mstsc.exe"},
                   {"app": "ncplayer.app"}, {"bundle": "com.microsoft.rdc.macos"},
                   {"url": "https://desk.screenconnect.com/x"}):
            self.assertTrue(session.remote(fg), fg)
        for url in ("https://notscreenconnect.com", "https://example.org/desk.screenconnect.com"):
            self.assertFalse(session.remote({"app": "Example", "url": url}))

    def test_deadline_survives_restart_and_preserves_existing_pause(self):
        with tempfile.TemporaryDirectory() as root, patch.object(app, "STATE_PATH", Path(root)/"state.json"):
            state = app.State()
            state.set("paused", True)
            old = session.stamp(state)
            session.change(state, 15)
            self.assertTrue(session.until(app.State()))
            with patch.object(time, "time", return_value=time.time()+901):
                self.assertFalse(session.until(state))
            session.change(state, -1)
            self.assertEqual(session.until(app.State()), -1)
            with patch.object(app, "foreground_window") as foreground:
                self.assertIsNone(app.clip_capture_source({}, state, "text"))
                foreground.assert_not_called()
            session.change(state, 0)
            self.assertFalse(session.permitted(state, old))
            self.assertTrue(state.get("paused"))
            for bad in (True, 2, "15", None, 15.0):
                with self.assertRaises(ValueError):
                    session.change(state, bad)

    def test_locked_and_expired_access(self):
        for name in ("preview", "forget", "resume"):
            self.assertTrue(app.LOCKED_EXTRA.match("/api/privacy/" + name))
        with self.assertRaises(history.Locked), history.grant(lambda: None):
            self.fail()

    def test_old_question_log_leaves_after_the_keep_time(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "DATA", root))
        log = root / "sim" / "traces.dat"
        log.parent.mkdir()
        log.write_bytes(b"sealed")
        app.expire_question_log({"retention_days": 30})
        self.assertTrue(log.exists())
        old = time.time() - 31 * 86400
        os.utime(log, (old, old))
        app.expire_question_log({"retention_days": 30})
        self.assertFalse(log.parent.exists())
        app.expire_question_log({"retention_days": 30})

    def test_forget_is_scoped_to_the_reviewed_interval(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "FRAMES", root))
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        c.executescript(app.SCHEMA)
        clipstore.initialize(c)
        recentlydeleted.initialize(c)
        now = time.time()
        for t, value in ((now-7000, "Old"), (now-40, "Recent"), (now-42, "Pinned")):
            clipstore.record(c, "text", value, None, t, "Fixture", "", bytes)
        with c:
            c.execute("UPDATE clips SET pinned=1 WHERE text='Pinned'")
            c.execute("INSERT INTO frames(ts,app,title,path,width,height,text) VALUES (?,?,?,?,?,?,?)",
                      (now-300, "Example", "Title", "fixture", 10, 10, "Demo"))
        for store, rows in ((recent.capymem, [{"source": "learned", "updated": now-35, "id": "a"},
                                            {"source": "you", "updated": now-15, "id": "b"}]),):
            data = {"items": rows}
            self.enterContext(patch.object(store, "load", return_value=data))
            self.enterContext(patch.object(store, "save", side_effect=data.update))
        plan = recent.preview(c)
        self.assertEqual(plan["counts"], dict(moments=1, bin=0, copies=1, memories=1))
        with self.assertRaises(recent.Expired):
            recent.confirm(c, app, "unreviewed")
        clipstore.record(c, "text", "Later", None, now+5, "Fixture", "", bytes)
        recent.confirm(c, app, plan["token"])
        self.assertEqual({r[0] for r in c.execute("SELECT text FROM clips")}, {"Old", "Pinned", "Later"})
        self.assertEqual(c.execute("SELECT count(*) FROM clips_fts WHERE clips_fts MATCH 'Recent'").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT count(*) FROM frames").fetchone()[0], 0)
        self.assertEqual([r["id"] for r in recent.capymem.load()["items"]], ["b"])
        with self.assertRaises(recent.Expired):
            recent.confirm(c, app, plan["token"])
