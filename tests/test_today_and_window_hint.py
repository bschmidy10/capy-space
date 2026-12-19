"""Ask Capy's Today strip (app/today.py, meetingcalendar.next_event) and the composer's window chip
(screenctx.hinted_source). Native calls are faked, so this runs on any OS."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import meetingcalendar  # noqa: E402
import screenctx  # noqa: E402
import today  # noqa: E402


class WindowHint(unittest.TestCase):
    window = {"app": "Safari", "title": "Pricing – Acme Cloud", "hwnd": 17, "pid": 31}
    allow = staticmethod(lambda *_args, **_kwargs: False)

    def test_only_the_window_the_chip_showed_is_used(self):
        hint = {"app": "Safari", "title": "Pricing – Acme Cloud"}
        with patch.object(screenctx, "_window_for_use", return_value=self.window), \
             patch.object(screenctx, "window_image") as capture:
            source = screenctx.hinted_source({}, self.allow, hint, grant=b"g")
            self.assertEqual(len(source), 32)
            self.assertTrue(screenctx._consume_source(source, self.window, b"g"))
            self.assertIsNone(screenctx.hinted_source({}, self.allow, {**hint, "title": "Another tab"}, grant=b"g"))
            self.assertIsNone(screenctx.hinted_source({}, self.allow, {**hint, "app": "Chrome"}, grant=b"g"))
            self.assertIsNone(screenctx.hinted_source({}, self.allow, "Safari", grant=b"g"))
            capture.assert_not_called()

    def test_privacy_settings_win_over_the_chip(self):
        hint = {"app": "Safari", "title": "Pricing – Acme Cloud"}
        with patch.object(screenctx, "_window_for_use", return_value=self.window):
            self.assertIsNone(screenctx.hinted_source({"screen_aware": False}, self.allow, hint))
            self.assertIsNone(screenctx.hinted_source({"config_recovery_required": True}, self.allow, hint))
            self.assertIsNone(screenctx.hinted_source({}, lambda *_a, **_k: True, hint))
        with patch.object(screenctx, "_window_for_use", return_value=None):
            self.assertIsNone(screenctx.hinted_source({}, self.allow, hint))

    def test_suggested_questions_are_screen_questions(self):
        # overlay-home.js offers these for the window in the chip; each must read the window, not chat in general.
        script = (APP / "web" / "overlay-home.js").read_text(encoding="utf-8")
        block = script[script.index("function overlaySuggestions"):]
        import re
        asked = re.findall(r'T\("([^"]+)"\)', block[:block.index("out.push(...pick")])
        self.assertGreaterEqual(len(asked), 10)
        with patch.object(screenctx.sys, "platform", "darwin"):
            for question in asked:
                self.assertTrue(screenctx.is_screen_question(question, True), question)
                self.assertTrue(screenctx.SCREEN_RE.search(question), question)


class TodayStrip(unittest.TestCase):
    def setUp(self):
        meetingcalendar._next_cache.clear()

    def test_next_meeting_skips_all_day_and_finished_events(self):
        now = 1_800_000_000
        events = [
            {"title": "Holiday", "start": now - 3600, "end": now + 80000, "all_day": True},
            {"title": "Earlier", "start": now - 7200, "end": now - 3600},
            {"title": "Design review", "start": now + 1800, "end": now + 3600,
             "attendees": [{"name": "Me", "me": True}, {"name": "Maya"}, {"name": "Sam"}], "notes": "private"},
            {"title": "Later", "start": now + 7200, "end": now + 9000},
        ]
        with patch.object(meetingcalendar.sys, "platform", "darwin"), \
             patch.object(meetingcalendar, "calendar_access", return_value="granted"), \
             patch.object(meetingcalendar, "_mac_events", return_value=events) as read:
            got = meetingcalendar.next_event(now)
            self.assertEqual(got, {"title": "Design review", "start": now + 1800, "end": now + 3600, "people": 2,
                                   "now": False, "source": ""})
            meetingcalendar.next_event(now + 10)
            read.assert_called_once()  # cached for a minute

    def test_never_asks_for_calendar_access(self):
        with patch.object(meetingcalendar.sys, "platform", "darwin"), \
             patch.object(meetingcalendar, "calendar_access", return_value="ask"), \
             patch.object(meetingcalendar, "_mac_store") as store:
            self.assertIsNone(meetingcalendar.next_event(1_800_000_000))
            store.assert_not_called()

    def test_moments_are_recent_distinct_windows(self):
        now = time.time()
        rows = [{"id": 9, "ts": now - 60, "app": "Figma", "title": "Overlay"},
                {"id": 8, "ts": now - 90, "app": "Figma", "title": "Overlay"},
                {"id": 7, "ts": now - 120, "app": "", "title": ""},
                {"id": 6, "ts": now - 600, "app": "Mail", "title": "Re: Offsite"},
                {"id": 5, "ts": now - 900, "app": "Safari", "title": "Pricing"},
                {"id": 4, "ts": now - 1200, "app": "Notes", "title": "Ideas"}]
        with patch.object(today.historydb, "timeline", return_value=rows):
            self.assertEqual([m["id"] for m in today.moments(None, now)], [9, 6, 5])
        old = [{"id": 3, "ts": now - 2 * 86400, "app": "Mail", "title": "Old"}]
        with patch.object(today.historydb, "timeline", return_value=old):
            self.assertEqual(today.moments(None, now), [])

    def test_build_respects_the_calendar_and_promise_settings(self):
        import promises
        item = {"id": "a" * 12, "task": "Send the deck", "due_label": "due Friday", "overdue": False, "quote": "secret"}
        with patch.object(today.historydb, "timeline", return_value=[]), \
             patch.object(promises, "for_briefing", return_value=[item]), \
             patch.object(meetingcalendar, "next_event", return_value={"title": "Sync"}) as meeting:
            got = today.build(None, {})
            self.assertEqual(got["promises"], [{"id": "a" * 12, "task": "Send the deck", "due_label": "due Friday",
                                                "overdue": False}])
            self.assertEqual(got["meeting"], {"title": "Sync"})
            off = today.build(None, {"meetings_calendar": False, "promises": False})
            self.assertEqual((off["meeting"], off["promises"]), (None, []))
            meeting.assert_called_once()


if __name__ == "__main__":
    unittest.main()
