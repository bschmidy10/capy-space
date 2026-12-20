"""Promises: finding "I'll send the deck Friday" in meetings and on screen, the list, Reminders / To Do, the briefing."""
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import briefing  # noqa: E402
import promiseroutes  # noqa: E402
import promises  # noqa: E402

WED = datetime(2026, 12, 16, 10, 0)  # a Wednesday morning


class Store(unittest.TestCase):
    """Each test gets its own empty, unencrypted list."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(promises, "PATH", root / "promises.dat"))
        self.enterContext(patch.object(promises, "_cache", {}))
        self.enterContext(patch.object(promises, "_crypto", lambda data, protect: data))
        self.enterContext(patch.object(promises, "_screen_found", []))
        self.enterContext(patch.object(promises, "_last_notice", [0.0]))
        self.announce = self.enterContext(patch.object(promises, "announce"))


class FollowUpTests(Store):
    def test_due_done_and_distinct_from_my_promises(self):
        item = promises.follow_up({"owner": "Taylor", "task": "Project estimate", "due": "2020-01-01"})
        self.assertTrue(item["overdue"])
        self.assertEqual(promises.open_items(), [])
        self.assertEqual(promises.for_briefing(), [])
        self.assertEqual(promises.waiting()[0]["source"]["label"], "Taylor")
        promises.follow_up({"id": item["id"], "due": "2099-12-01"})
        self.assertFalse(promises.waiting()[0]["overdue"])
        promises.follow_up({"id": item["id"], "done": True})
        self.assertEqual(promises.waiting(), [])

    def test_revocation_before_write(self):
        with self.assertRaises(PermissionError):
            promises.follow_up({"owner": "Alex", "task": "Send quote"}, Mock(side_effect=PermissionError))
        self.assertEqual(promises.waiting(), [])


class FindTests(unittest.TestCase):
    def found(self, text):
        return [(f["task"], f["due"]) for f in promises.find(text, WED)]

    def test_promises_with_dates(self):
        cases = {
            "I'll send the deck Friday.": ("Send the deck", "2026-12-18"),
            "Sure, I will get back to you by end of day": ("Get back to them", "2026-12-16T17:00"),
            "I can review it by Tuesday": ("Review it", "2026-12-22"),
            "I'll send you the updated budget next week": ("Send the updated budget", "2026-12-21"),
            "i'll ping you on the 22nd": ("Ping them", "2026-12-22"),
            "I'm going to put together a proposal by Dec 30": ("Put together a proposal", "2026-12-30"),
            "I'll follow up with legal in a couple of days": ("Follow up with legal", "2026-12-18"),
            "Yeah I'll book the room for Monday morning": ("Book the room", "2026-12-21"),
            "I promise to pay you back by 1/15": ("Pay them back", "2027-01-15"),
            "Let me check with Dana and get back to you tomorrow at 3pm": ("Check with Dana and get back to them",
                                                                            "2026-12-17T15:00"),
            "I will share the notes with everyone EOW, but not the recording": ("Share the notes with everyone", "2026-12-18"),
            "OK I'll email the client\nafter lunch tomorrow": ("Email the client", "2026-12-17T12:00"),
            "I'll send the contract over": ("Send the contract over", ""),
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [want])

    def test_not_promises(self):
        for text in ("Let me check", "I'll be there", "Can I send it?", "I won't send it", "I will think about it",
                     "We will send it Friday", "I'll get going", "Dana: I can see that", "I'll send it, okay?",
                     "Will you send the deck Friday?", "I can look into it"):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [])

    def test_two_promises_in_one_message_and_repeats(self):
        text = "Thanks! I'll send the notes today. I'll also book a follow-up for next Tuesday.\nI'll send the notes today."
        self.assertEqual(self.found(text), [("Send the notes", "2026-12-16"), ("Book a follow-up", "2026-12-22")])

    def test_long_clauses_are_cut(self):
        task = self.found("I'll write " + "very " * 30 + "long notes")[0][0]
        self.assertLessEqual(len(task.split()), promises.MAX_TASK_WORDS)
        self.assertTrue(task.endswith("…"))


class DueTests(unittest.TestCase):
    def due(self, text, now=WED):
        return promises.parse_due(text, now)[0]

    def test_relative_days(self):
        self.assertEqual(self.due("by Wednesday"), "2026-12-23")  # always a day after today
        self.assertEqual(self.due("this weekend"), "2026-12-19")
        self.assertEqual(self.due("end of the month"), "2026-12-31")
        self.assertEqual(self.due("next month"), "2027-01-01")
        self.assertEqual(self.due("in 2 weeks"), "2026-12-30")
        self.assertEqual(self.due("end of next week"), "2026-12-25")
        self.assertEqual(self.due("by the end of the week", datetime(2026, 12, 19, 9)), "2026-12-25")  # on Saturday

    def test_calendar_dates_roll_forward(self):
        self.assertEqual(self.due("on Jan 3rd"), "2027-01-03")
        self.assertEqual(self.due("by 3 March"), "2027-03-03")
        self.assertEqual(self.due("the 10th"), "2027-01-10")
        self.assertEqual(self.due("the 31st", datetime(2027, 2, 2)), "2027-03-31")

    def test_times(self):
        self.assertEqual(self.due("at 4:30 pm"), "2026-12-16T16:30")
        self.assertEqual(self.due("by 9am"), "2026-12-17T09:00")  # already past today
        self.assertEqual(self.due("Friday at noon"), "2026-12-18T12:00")
        self.assertEqual(self.due("no date here"), "")

    def test_labels(self):
        self.assertEqual(promises.due_label("2026-12-16", WED), "today")
        self.assertEqual(promises.due_label("2026-12-17T15:00", WED), "3:00 PM tomorrow")
        self.assertEqual(promises.due_label("2026-12-18", WED), "Fri")
        self.assertEqual(promises.due_label("2027-01-05", WED), "Tue Jan 5")
        self.assertEqual(promises.due_label("2026-12-14", WED), "overdue since Mon")


class ListTests(Store):
    def test_saved_once_and_closed_ones_are_not_offered_again(self):
        new = promises.record([{"task": "Send the deck", "due": "2026-12-18", "quote": "I'll send the deck Friday"}],
                              {"kind": "screen", "label": "Slack"})
        self.assertEqual(len(new), 1)
        self.assertEqual(promises.record([{"task": "Send the deck over"}], {"kind": "screen"}), [])
        promises.set_status(new[0]["id"], "dismissed")
        self.assertEqual(promises.record([{"task": "send the deck"}], {"kind": "screen"}), [])
        self.assertEqual(promises.open_items(), [])

    def test_secrets_are_never_kept(self):
        self.assertEqual(promises.record([{"task": "Send the card 4111 1111 1111 1111"}], {"kind": "screen"}), [])

    def test_file_round_trip(self):
        promises.record([{"task": "Book the room"}], {"kind": "meeting", "label": "Sync"})
        promises._cache.clear()
        self.assertEqual([p["task"] for p in promises.open_items()], ["Book the room"])
        promises.clear()
        self.assertEqual(promises.open_items(), [])
        self.assertFalse(promises.PATH.exists())

    def test_briefing_list_is_due_soon_or_recent(self):
        with patch.object(promises.time, "time", return_value=WED.timestamp()):
            promises.record([{"task": "Send the deck", "due": "2026-12-18"}, {"task": "File the taxes", "due": "2027-04-15"},
                             {"task": "Email the landlord"}, {"task": "Pay the plumber", "due": "2026-12-14"}],
                            {"kind": "screen", "label": "Mail"})
        got = promises.for_briefing(WED)
        self.assertEqual([p["task"] for p in got], ["Pay the plumber", "Send the deck", "Email the landlord"])
        self.assertTrue(got[0]["overdue"])
        self.assertEqual(got[1]["source"], {"kind": "screen", "label": "Mail", "meeting": ""})


class MeetingTests(Store):
    def meeting(self, **kw):
        m = {"id": "abc123abc123", "title": "Weekly sync", "started": WED.timestamp(), "sources": "both",
             "notes": {"action_items": [{"task": "Send the deck to Dana", "owner": "You", "due": "Friday"},
                                        {"task": "Book the venue", "owner": "Dana", "due": ""},
                                        {"task": "Draft the budget", "owner": "Tess Ortiz", "due": "next week"}]},
             "segments": [{"t": 60, "who": "You", "src": "mic", "text": "And I'll call the printer tomorrow."},
                          {"t": 90, "who": "Others", "src": "system", "text": "I'll update the roadmap by Monday."},
                          {"t": 95, "who": "You", "src": "mic", "text": "I'll send the deck to Dana Friday."}]}
        m.update(kw)
        return m

    def test_your_action_items_and_your_own_lines(self):
        new = promises.from_meeting(self.meeting(), {}, me=("Tess",))
        self.assertEqual([(p["task"], p["due"]) for p in new], [("Send the deck to Dana", "2026-12-18"),
                                                                 ("Draft the budget", "2026-12-21"),
                                                                 ("Call the printer", "2026-12-17")])
        self.assertEqual(new[0]["source"], {"kind": "meeting", "label": "Weekly sync", "meeting": "abc123abc123"})
        self.announce.assert_called_once()

    def test_in_person_recordings_skip_transcript_lines(self):
        new = promises.from_meeting(self.meeting(sources="mic", notes={}), {})
        self.assertEqual(new, [])

    def test_turned_off(self):
        self.assertEqual(promises.from_meeting(self.meeting(), {"promises_meetings": False}), [])
        self.assertEqual(promises.from_meeting(self.meeting(), {"promises": False}), [])


class ScreenTests(Store):
    def test_only_mail_and_chat_windows(self):
        text = "Dana Lee 9:41 AM\nCan you send the Q4 deck?\nI'll send the deck Friday\nReply  Forward"
        self.assertEqual(promises.from_screen({}, text, {"app": "Code.exe", "title": "notes.md"}), [])
        self.assertEqual(promises.from_screen({}, text, {"app": "msedge.exe", "site": "en.wikipedia.org"}), [])
        new = promises.from_screen({}, text, {"app": "Slack", "title": "Slack"})
        self.assertEqual([p["task"] for p in new], ["Send the deck"])
        self.assertEqual(new[0]["source"]["label"], "Slack")
        gmail = promises.from_screen({}, "I'll review the draft tomorrow", {"app": "chrome.exe", "site": "mail.google.com"})
        self.assertEqual(gmail[0]["source"]["label"], "Gmail")

    def test_hourly_cap_and_setting(self):
        lines = "\n".join(f"I'll email client {n} tomorrow." for n in range(10))
        self.assertEqual(promises.from_screen({"promises_screen": False}, lines, {"app": "Mail"}), [])
        self.assertEqual(len(promises.from_screen({}, lines, {"app": "Mail"})), promises.SCREEN_PER_HOUR)
        self.assertEqual(promises.from_screen({}, "I'll call the bank tomorrow", {"app": "Mail"}), [])


class NoticeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(promises, "_last_notice", [0.0]))

    def test_windows_toast_then_quiet_for_a_while(self):
        item = {"task": "Send the deck", "due": ""}
        with patch.object(promises.sys, "platform", "win32"), patch.object(briefing, "nudge") as nudge:
            promises.announce([item], {})
            promises.announce([item], {})
        nudge.assert_called_once()
        self.assertIn("Send the deck", nudge.call_args[0][1])

    def test_mac_sends_only_a_fixed_event(self):
        activity = types.SimpleNamespace(allowed=lambda cfg: True, announce=Mock())
        with patch.object(promises.sys, "platform", "darwin"), patch.dict(sys.modules, activity=activity):
            promises.announce([{"task": "Send the secret plan", "due": ""}], {})
        activity.announce.assert_called_once_with("promise-found")

    def test_muted(self):
        with patch.object(briefing, "nudge") as nudge:
            promises.announce([{"task": "x y", "due": ""}], {"dnd": True})
            promises.announce([{"task": "x y", "due": ""}], {"promises_notify": False})
        nudge.assert_not_called()


class AddTests(Store):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("shieldpolicy.enabled", return_value=False))
        self.item = promises.record([{"task": "Send the deck", "due": "2026-12-18T15:30", "quote": "I'll send the deck"}],
                                    {"kind": "meeting", "label": "Weekly sync"})[0]

    def test_reminders_get_the_text_as_arguments(self):
        done = types.SimpleNamespace(returncode=0, stdout="x-apple-reminder://1\n", stderr="")
        with patch.object(promises.sys, "platform", "darwin"), patch.object(promises.subprocess, "run", return_value=done) as run:
            result = promises.add_to_tasks(self.item["id"])
        self.assertEqual(result["to"], "Reminders")
        args, kwargs = run.call_args
        self.assertEqual(args[0][:3], ["/usr/bin/osascript", "-", "Send the deck"])
        self.assertEqual(args[0][4:], ["time", "2026", "12", "18", str(15 * 60 + 30)])
        self.assertIn("Weekly sync", args[0][3])
        self.assertNotIn("Send the deck", kwargs["input"])
        self.assertEqual(promises.get(self.item["id"])["status"], "added")

    def test_reminders_refusal_explains_the_fix(self):
        done = types.SimpleNamespace(returncode=1, stdout="", stderr="Not authorized to send Apple events to Reminders. (-1743)")
        with patch.object(promises.sys, "platform", "darwin"), patch.object(promises.subprocess, "run", return_value=done):
            with self.assertRaisesRegex(RuntimeError, "Automation"):
                promises.add_to_tasks(self.item["id"])
        self.assertEqual(promises.get(self.item["id"])["status"], "new")

    def test_date_only_is_an_all_day_reminder(self):
        self.assertEqual(promises._due_parts("2026-12-18"), ("day", ["2026", "12", "18", "540"]))
        self.assertEqual(promises._due_parts(""), ("none", ["0", "0", "0", "0"]))

    def test_windows_without_outlook_copies_and_opens_to_do(self):
        clip = types.SimpleNamespace(restore_entry=Mock(return_value=True))
        with patch.object(promises.sys, "platform", "win32"), patch.object(promises, "_outlook_task", return_value=False), \
             patch.dict(sys.modules, clipboard=clip), patch.object(promises.os, "startfile", create=True) as start:
            result = promises.add_to_tasks(self.item["id"])
        start.assert_called_once_with(promises.TODO_APP)
        clip.restore_entry.assert_called_once()
        self.assertTrue(result["copied"])
        self.assertEqual(promises.get(self.item["id"])["added_to"], "To Do")

    def test_windows_with_outlook(self):
        with patch.object(promises.sys, "platform", "win32"), patch.object(promises, "_outlook_task", return_value=True):
            self.assertIn("Outlook", promises.add_to_tasks(self.item["id"])["message"])

    def test_shield_blocks_the_hand_off(self):
        with patch("shieldpolicy.enabled", return_value=True), patch.object(promises.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "Shield"):
                promises.add_to_tasks(self.item["id"])
        run.assert_not_called()


class Handler:
    def __init__(self):
        self.sent = None

    def _json(self, obj, code=200):
        self.sent = (code, obj)
        return self.sent

    def _send(self, code, body, ctype):
        self.sent = (code, body)
        return self.sent


class RouteTests(Store):
    def setUp(self):
        super().setUp()
        self.locked = False
        self.app = types.SimpleNamespace(LOCK=types.SimpleNamespace(locked=lambda cfg: self.locked))
        self.env = types.SimpleNamespace(cfg={})
        self.pid = promises.record([{"task": "Send the deck"}], {"kind": "screen", "label": "Mail"})[0]["id"]

    def get(self):
        return promiseroutes.get(Handler(), types.SimpleNamespace(path="/api/promises"), self.env, self.app)

    def post(self, path):
        return promiseroutes.post(Handler(), types.SimpleNamespace(path=path), {}, self.env, self.app)

    def test_locked_with_your_personal_data(self):
        self.locked = True
        self.assertEqual(self.get(), (423, {"locked": True}))
        self.assertEqual(self.post(f"/api/promises/{self.pid}/done")[0], 423)

    def test_list_done_and_not_mine(self):
        code, body = self.get()
        self.assertEqual([p["task"] for p in body["promises"]], ["Send the deck"])
        self.assertEqual(self.post(f"/api/promises/{self.pid}/dismiss")[1]["promise"]["status"], "dismissed")
        self.assertEqual(self.get()[1]["promises"], [])
        self.assertEqual(self.post("/api/promises/000000000000/done")[0], 404)
        self.assertEqual(self.post(f"/api/promises/{self.pid}/explode")[0], 404)
        # No screen offers these, so the server doesn't either.
        self.assertEqual(self.post(f"/api/promises/{self.pid}/reopen")[0], 404)
        self.assertEqual(self.post("/api/promises/clear")[0], 404)
        self.assertIs(self.post("/api/other"), promiseroutes.NOT_HANDLED)

    def test_add_error_is_shown(self):
        with patch.object(promises, "add_to_tasks", side_effect=RuntimeError("Install Microsoft To Do")):
            self.assertEqual(self.post(f"/api/promises/{self.pid}/add"), (409, {"error": "Install Microsoft To Do"}))


class BriefingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(briefing, "_cache", {}))
        self.enterContext(patch.object(briefing.shieldpolicy, "enabled", return_value=True))
        self.locked = False
        due = {"id": "a" * 12, "task": "Send the deck", "due": "2026-12-16", "due_label": "today", "overdue": False,
               "status": "new", "source": {"kind": "meeting", "label": "Sync"}}
        self.ctx = {"unlocked": lambda: not self.locked, "day_summary": lambda: None, "reminders": lambda: [],
                    "name": lambda: "", "llm": Mock(return_value=""), "promises": Mock(return_value=[due]),
                    "promise_target": lambda: "Reminders"}

    def test_listed_while_unlocked(self):
        b = briefing.build({}, self.ctx, intro=False)
        self.assertEqual(b["promises"][0]["task"], "Send the deck")
        self.assertEqual(b["promise_target"], "Reminders")
        self.assertIn("Things the user promised to do: Send the deck (due today)", b["text"])
        self.assertIn("1 promise due", briefing.headline(b))

    def test_hidden_while_locked(self):
        self.locked = True
        b = briefing.build({}, self.ctx, intro=False)
        self.assertEqual(b["promises"], [])
        self.assertNotIn("Send the deck", json.dumps(b))
        self.ctx["promises"].assert_not_called()

    def test_older_callers_without_promises(self):
        del self.ctx["promises"], self.ctx["promise_target"]
        self.assertEqual(briefing.build({}, self.ctx, intro=False)["promises"], [])


class AskTests(unittest.TestCase):
    def test_questions(self):
        for q in ("what did I promise?", "Hey Capy, what have I committed to", "my promises", "show me my promises",
                  "what do I owe people"):
            self.assertTrue(promises.is_request(q), q)
        for q in ("what is a promise", "promise me you'll help", "good morning"):
            self.assertFalse(promises.is_request(q), q)

    def test_hub_routes_the_same_questions_to_chat(self):
        js = (Path(__file__).resolve().parents[1] / "app" / "web" / "hub-routing.js").read_text(encoding="utf-8")
        self.assertIn("PROMISE_RE.test(s)", js)

    def test_reply(self):
        items = [{"task": "Send the deck", "due_label": "Fri", "overdue": False},
                 {"task": "Pay the plumber", "due_label": "overdue since Mon", "overdue": True}]
        self.assertEqual(promises.reply_text(items), "You have 2 open promises, 1 overdue.\n• Send the deck (Fri)\n"
                                                     "• Pay the plumber (overdue since Mon)")
        self.assertIn("haven't noticed", promises.reply_text([]))


if __name__ == "__main__":
    unittest.main()
