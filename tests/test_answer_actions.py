"""Next steps under a chat answer (Add reminder, Open in app) and the meeting moment a source card opens."""
import sqlite3
import sys
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import answeractions  # noqa: E402
import meetings  # noqa: E402
import reminders  # noqa: E402


class Handler:
    def _json(self, body, code=200):
        return code, body


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.locked = False
        self.grant = b"grant"
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.execute("CREATE TABLE frames (id INTEGER PRIMARY KEY, ts REAL, app TEXT, site TEXT)")
        self.db.execute("INSERT INTO frames VALUES (11, 1.0, 'Safari', 'example.com')")
        self.addCleanup(self.db.close)
        self.app = types.SimpleNamespace(LOCK=types.SimpleNamespace(locked=lambda cfg: self.locked),
                                         closing=closing, db=lambda: types.SimpleNamespace(close=lambda: None))
        self.env = types.SimpleNamespace(cfg={}, utilities={"grant_id": lambda: self.grant})
        self.enterContext(patch.object(answeractions.shieldpolicy, "enabled", return_value=False))

    def post(self, path, body):
        return answeractions.post(Handler(), types.SimpleNamespace(path=path), body, self.env, self.app)

    def test_other_paths_are_not_handled(self):
        self.assertIs(self.post("/api/answers/other", {}), answeractions.NOT_HANDLED)

    def test_locked_with_your_personal_data(self):
        self.locked = True
        self.assertEqual(self.post("/api/answers/reminder", {"task": "x"}), (423, {"locked": True}))
        self.assertEqual(self.post("/api/answers/open-app", {"id": 11}), (423, {"locked": True}))

    def test_reminder_uses_the_confirmed_text(self):
        with patch.object(answeractions.sys, "platform", "darwin"), \
                patch.object(answeractions.reminders, "to_reminders", return_value={"to": "Reminders", "message": "ok"}) as add:
            code, body = self.post("/api/answers/reminder", {"task": "  Leave for\nthe airport ", "notes": "You asked Capy: when?"})
        self.assertEqual((code, body["message"]), (200, "ok"))
        add.assert_called_once_with("Leave for the airport", "Found by Capy Space: You asked Capy: when?")

    def test_reminder_needs_text_and_respects_shield(self):
        self.assertEqual(self.post("/api/answers/reminder", {"task": "   "})[0], 400)
        with patch.object(answeractions.shieldpolicy, "enabled", return_value=True):
            code, body = self.post("/api/answers/reminder", {"task": "Call Sam"})
        self.assertEqual((code, body["error"]), (409, "Capy Shield blocks sending this to another app."))

    def test_open_app_reads_the_app_from_history_not_the_page(self):
        with patch.object(answeractions, "frame_app", side_effect=lambda c, fid: "Safari" if fid == 11 else ""), \
                patch.object(answeractions, "open_app") as opened:
            self.assertEqual(self.post("/api/answers/open-app", {"id": "11", "app": "Terminal"}), (200, {"ok": True, "app": "Safari"}))
            self.assertEqual(self.post("/api/answers/open-app", {"id": 12})[0], 404)
            self.assertEqual(self.post("/api/answers/open-app", {"id": "x"})[0], 400)
        opened.assert_called_once_with("Safari")

    def test_frame_app_from_history(self):
        with patch.object(answeractions.historydb, "rows", lambda c, op, ids: self.db.execute(
                "SELECT id,ts,app,site FROM frames WHERE id IN (SELECT value FROM json_each(?))", (ids,)).fetchall()):
            self.assertEqual(answeractions.frame_app(self.db, 11), "Safari")
            self.assertEqual(answeractions.frame_app(self.db, 99), "")

    def test_open_app_only_on_a_mac_and_only_app_names(self):
        with patch.object(answeractions.sys, "platform", "win32"), self.assertRaises(RuntimeError):
            answeractions.open_app("Safari")
        with patch.object(answeractions.sys, "platform", "darwin"), \
                patch.object(answeractions.subprocess, "run") as run:
            for bad in ("", "/bin/sh", "-n"):
                with self.assertRaises(RuntimeError):
                    answeractions.open_app(bad)
            run.assert_not_called()
            run.return_value = types.SimpleNamespace(returncode=0)
            answeractions.open_app("Safari")
            self.assertEqual(run.call_args.args[0], ["/usr/bin/open", "-a", "Safari"])

    def test_targets_name_what_works_here(self):
        with patch.object(answeractions.sys, "platform", "darwin"), \
                patch.object(answeractions.reminders, "target_name", return_value="Reminders"):
            self.assertEqual(answeractions.targets(), {"reminders": "Reminders", "open_app": True})
        with patch.object(answeractions.sys, "platform", "win32"), \
                patch.object(answeractions.reminders, "target_name", return_value="To Do"):
            self.assertEqual(answeractions.targets(), {"reminders": "To Do", "open_app": False})


class ReminderTests(unittest.TestCase):
    def test_reminders_get_the_text_as_arguments(self):
        done = types.SimpleNamespace(returncode=0, stdout="x-apple-reminder://1\n", stderr="")
        with patch.object(reminders.subprocess, "run", return_value=done) as run:
            self.assertEqual(reminders.to_reminders("Send the deck", "From a chat")["to"], "Reminders")
        self.assertEqual(run.call_args.args[0], ["/usr/bin/osascript", "-", "Send the deck", "From a chat"])
        self.assertNotIn("Send the deck", run.call_args.kwargs["input"])

    def test_refusal_explains_the_fix(self):
        done = types.SimpleNamespace(returncode=1, stdout="", stderr="Not authorized to send Apple events to Reminders. (-1743)")
        with patch.object(reminders.subprocess, "run", return_value=done), self.assertRaisesRegex(RuntimeError, "Automation"):
            reminders.to_reminders("Send the deck", "")

    def test_windows_without_outlook_copies_and_opens_to_do(self):
        clip = types.SimpleNamespace(restore_entry=Mock(return_value=True))
        with patch.object(reminders, "_outlook_task", return_value=False), patch.dict(sys.modules, clipboard=clip), \
                patch.object(reminders.os, "startfile", create=True) as start:
            self.assertTrue(reminders.to_todo("Send the deck", "")["copied"])
        start.assert_called_once_with(reminders.TODO_APP)
        clip.restore_entry.assert_called_once_with("text", "Send the deck", None)

    def test_windows_with_outlook(self):
        with patch.object(reminders, "_outlook_task", return_value=True):
            self.assertIn("Outlook", reminders.to_todo("Send the deck", "")["message"])


class MeetingMomentTests(unittest.TestCase):
    def test_best_matching_line(self):
        m = {"segments": [{"t": 3.0, "text": "Hello everyone"}, {"t": 754.2, "text": "Sam will pick you up from the airport"},
                          {"t": 900.0, "text": "airport parking"}]}
        self.assertEqual(meetings.best_moment(m, "who picks me up at the airport?"), 754.2)
        self.assertIsNone(meetings.best_moment(m, "budget"))
        self.assertIsNone(meetings.best_moment({"segments": []}, "airport"))


if __name__ == "__main__":
    unittest.main()
