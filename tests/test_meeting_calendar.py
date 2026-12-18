"""Calendar-aware meeting notes: matching the event, naming the meeting, and listing attendees."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import meetingcalendar as mc  # noqa: E402
import meetings  # noqa: E402

T = 1_800_000_000.0  # recording start


def event(title, start, end, people=(), **extra):
    return {"title": title, "start": T + start * 60, "end": T + end * 60,
            "attendees": [{"name": n, "email": f"{n.lower()}@example.com"} for n in people], **extra}


class PickTests(unittest.TestCase):
    def test_event_on_at_the_time(self):
        got = mc.pick([event("Lunch", -120, -60), event("Design review", -2, 30, ["Dana"])], T)
        self.assertEqual(got["title"], "Design review")

    def test_starting_a_little_early_counts(self):
        self.assertEqual(mc.pick([event("Standup", 10, 25, ["Sam"])], T)["title"], "Standup")
        self.assertIsNone(mc.pick([event("Later", 30, 60, ["Sam"])], T))

    def test_almost_over_does_not_count(self):
        self.assertIsNone(mc.pick([event("Ending", -58, 2, ["Sam"])], T))

    def test_all_day_events_are_ignored(self):
        self.assertIsNone(mc.pick([event("Holiday", -600, 600, all_day=True)], T))

    def test_prefers_meetings_with_people_then_the_call_app(self):
        events = [event("Focus time", -30, 60), event("1:1 Dana", 0, 30, ["Dana"], location="Teams"),
                  event("Vendor sync", 0, 30, ["Lee"], location="https://zoom.us/j/123")]
        self.assertEqual(mc.pick(events, T, "zoom.us")["title"], "Vendor sync")
        self.assertEqual(mc.pick(events, T, "Microsoft Teams")["title"], "1:1 Dana")

    def test_public_keeps_only_names_and_emails(self):
        e = event("Sync", 0, 30, ["Dana"], notes="secret dial-in 1234", url="https://x")
        e["attendees"].append({"name": "", "email": "me@example.com", "me": True})
        got = mc.public(e)
        self.assertNotIn("notes", got)
        self.assertEqual(got["attendees"], [{"name": "Dana", "email": "dana@example.com"},
                                            {"name": "me", "email": "me@example.com", "me": True}])

    def test_unsupported_platform_finds_nothing(self):
        with patch.object(mc.sys, "platform", "linux"):
            self.assertIsNone(mc.event_at(T))

    def test_lookup_errors_find_nothing(self):
        with patch.object(mc.sys, "platform", "darwin"), patch.object(mc, "_mac_events", side_effect=RuntimeError("x")):
            self.assertIsNone(mc.event_at(T))


class MeetingTests(unittest.TestCase):
    cal = {"title": "Q3 planning", "start": T, "end": T + 1800, "organizer": "Dana Lee", "source": "Calendar",
           "attendees": [{"name": "Dana Lee", "email": "dana@example.com"}, {"name": "Sam", "email": ""},
                         {"name": "Me", "email": "", "me": True}]}

    def test_calendar_names_an_untitled_or_auto_titled_meeting(self):
        for m in ({"title": ""}, {"title": "Zoom call", "title_auto": True}):
            meetings.apply_calendar(m, self.cal)
            self.assertEqual(m["title"], "Q3 planning")
            self.assertNotIn("title_auto", m)

    def test_a_typed_title_wins(self):
        m = {"title": "Budget chat"}
        meetings.apply_calendar(m, self.cal)
        self.assertEqual(m["title"], "Budget chat")
        self.assertEqual(m["calendar"]["organizer"], "Dana Lee")

    def test_no_event_is_remembered_so_it_is_not_looked_up_again(self):
        m = {"title": ""}
        meetings.apply_calendar(m, None)
        self.assertEqual(m["calendar"], {})

    def test_attendees_in_markdown_search_and_rows(self):
        m = {"id": "abcdefabcdef", "title": "Q3 planning", "started": T, "duration": 600, "calendar": self.cal,
             "segments": [{"t": 1, "who": "You", "text": "hello"}]}
        self.assertEqual(meetings.attendees_line(m), "Dana Lee (organizer), Sam, you")
        self.assertIn("Attendees: Dana Lee (organizer), Sam, you", meetings.to_markdown(m))
        self.assertEqual(meetings.summary_row(m)["people"], ["Dana Lee", "Sam"])
        self.assertIn("Attendees: Dana Lee", meetings.ask_context(m, "who came?"))

    def test_notes_title_replaces_an_auto_title_without_calendar(self):
        m = {"id": "abcdefabcdef", "title": "Zoom call", "title_auto": True, "started": T, "duration": 60,
             "status": "processing", "segments": [{"t": 1, "who": "You", "text": "Let's plan the launch"}]}
        notes = {"title": "Launch planning", "summary": "", "key_points": [], "decisions": [], "action_items": [],
                 "open_questions": []}
        saved = []
        with patch.object(meetings, "load", return_value=m), patch.object(meetings, "save", side_effect=saved.append), \
             patch.object(meetings, "_path", return_value=Path(__file__)), \
             patch.object(meetings, "_cfg", {"meetings_calendar": True}), \
             patch.object(meetings.meetingcalendar, "event_at", return_value=None) as lookup, \
             patch.object(meetings, "name_speakers"), patch.object(meetings, "write_notes", return_value=notes):
            meetings.Recorder().process("abcdefabcdef")
        lookup.assert_called_once()
        self.assertEqual(saved[-1]["title"], "Launch planning")
        self.assertEqual(saved[-1]["calendar"], {})


if __name__ == "__main__":
    unittest.main()
