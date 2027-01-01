"""Click to Do's portable half: the prompts both overlays use, and the Mac overlay's /api/clicktodo/action."""
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import clickactions  # noqa: E402

IMAGE = "data:image/jpeg;base64,AAAA"


class Requests(unittest.TestCase):
    def test_text_actions(self):
        system, content, tokens = clickactions.request("Summarize", "  Some text  ")
        self.assertTrue(system.startswith(clickactions.PROMPTS["Summarize"]))
        self.assertIn("plain text only", system)
        self.assertEqual((content, tokens), ("Some text", 700))
        system, _, _ = clickactions.request("Rewrite: shorter", "x")
        self.assertIn("half as long", system)
        system, _, _ = clickactions.request("Translate", "hola", language="German")
        self.assertIn("into German", system)

    def test_image_actions_send_the_picture(self):
        _, content, _ = clickactions.request("Ask", "Total: $40", question="What is the total?", image=IMAGE)
        self.assertEqual(content[1], {"type": "image_url", "image_url": {"url": IMAGE}})
        self.assertIn("Question: What is the total?", content[0]["text"])
        self.assertNotIn("The table in it", content[0]["text"])
        _, content, _ = clickactions.request("Ask", "Item Qty Rake 3", question="How many rakes?", image=IMAGE, table="Item | Qty\nRake | 3")
        self.assertIn("one row per line:\n\"\"\"\nItem | Qty\nRake | 3\n", content[0]["text"])
        _, content, _ = clickactions.request("Describe", "", image=IMAGE)  # no text needed to describe a picture
        self.assertEqual(content[0]["text"], "Describe this.")

    def test_a_summary_gets_the_table_row_by_row(self):
        _, content, _ = clickactions.request("Summarize", "Item Rakes Qty 3", table="Item | Qty\nRakes | 3")
        self.assertTrue(content.endswith("one row per line:\nItem | Qty\nRakes | 3"))
        _, content, _ = clickactions.request("Rewrite: shorter", "Item Rakes", table="Item | Qty")
        self.assertEqual(content, "Item Rakes")

    def test_refusals(self):
        for args, kwargs in [(("Delete everything", "x"), {}), (("Summarize", "   "), {}), (("Ask", "x"), {"question": "q"}),
                             (("Ask", "x"), {"image": IMAGE}), (("Translate", "x"), {"language": "Klingon"})]:
            with self.assertRaises(ValueError):
                clickactions.request(*args, **kwargs)

    def test_calendar(self):
        system, content, tokens = clickactions.request("Calendar", "Lunch tomorrow at noon")
        self.assertIn("Reply with ONLY a JSON object", system)
        self.assertNotIn("tomorrow", content)
        self.assertEqual(tokens, 200)
        ev = clickactions.parse_event('Sure! {"title": "Lunch", "start": "2026-12-16T12:00", "end": null}')
        self.assertEqual(ev["title"], "Lunch")
        ics = clickactions.make_ics(ev)
        self.assertIn("DTSTART:20261216T120000", ics)
        self.assertIn("DTEND:20261216T130000", ics)
        for raw in ("no event", '{"title": "x", "start": "next week"}', "[1, 2]"):
            with self.assertRaises(ValueError):
                clickactions.parse_event(raw)

    def test_resolve_dates(self):
        now = datetime(2026, 12, 15, 9, 0)  # a Tuesday
        self.assertEqual(clickactions.resolve_dates("tomorrow", now), "Wednesday 2026-12-16")
        self.assertEqual(clickactions.resolve_dates("Friday Dec 18", now), "Friday Dec 18")

    def test_clean(self):
        self.assertEqual(clickactions.clean("## Title\n**bold** and\n* item"), "Title\nbold and\n• item")


class FakeHandler:
    def __init__(self):
        self.wfile = io.BytesIO()
        self.status = None
        self.reply = None

    def _json(self, obj, code=200):
        self.status, self.reply = code, obj
        return obj

    def send_response(self, code):
        self.status = code

    def send_header(self, *args):
        pass

    def end_headers(self):
        pass


class ActionEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import myrecall
        cls.mr = myrecall

    def test_streams_text(self):
        handler = FakeHandler()
        seen = {}

        def chat(cfg, messages, write, system=None, **kwargs):
            seen.update(messages=messages, system=system, max_tokens=kwargs.get("max_tokens"))
            write("one ")
            write("two")
        with patch.object(self.mr, "stream_chat", chat):
            self.mr.clicktodo_action(handler, {}, {"action": "Explain", "text": "E = mc^2"})
        self.assertEqual(handler.status, 200)
        self.assertEqual(handler.wfile.getvalue().decode(), "one two")
        self.assertEqual(seen["messages"], [{"role": "user", "content": "E = mc^2"}])
        self.assertIn("plain, simple language", seen["system"])

    def test_bad_request_and_oversized_image(self):
        handler = FakeHandler()
        with patch.object(self.mr, "stream_chat", side_effect=AssertionError):
            self.mr.clicktodo_action(handler, {}, {"action": "Ask", "question": "q", "image": "javascript:x"})
        self.assertEqual(handler.status, 400)

    def test_calendar_opens_the_event(self):
        handler = FakeHandler()
        reply = '{"title": "Dentist", "start": "2026-12-18T09:30", "end": null, "location": "Main St"}'
        with patch.object(self.mr, "stream_chat", lambda cfg, messages, write, **kw: write(reply)), \
             patch.object(self.mr.shieldpolicy, "enabled", return_value=False), \
             patch.object(self.mr.shieldpolicy, "require_unprotected", return_value=None), \
             patch.object(self.mr.capyplatform, "open_path") as opened:
            self.mr.clicktodo_action(handler, {}, {"action": "Calendar", "text": "Dentist Friday 9:30 at Main St"})
        self.assertEqual((handler.status, handler.reply), (200, {"title": "Dentist"}))
        path = Path(opened.call_args.args[0])
        self.assertIn("SUMMARY:Dentist", path.read_text(encoding="utf-8"))
        path.unlink()

    def test_calendar_direct_returns_the_event_without_opening_anything(self):
        """With Capy Shield on too: the Mac app shows the event and adds it only when asked."""
        handler = FakeHandler()
        reply = '{"title": "Dentist", "start": "2026-12-18T09:30", "end": null, "location": "Main St", "notes": null}'
        with patch.object(self.mr, "stream_chat", lambda cfg, messages, write, **kw: write(reply)), \
             patch.object(self.mr.shieldpolicy, "enabled", return_value=True), \
             patch.object(self.mr.shieldpolicy, "require_unprotected", side_effect=PermissionError), \
             patch.object(self.mr.capyplatform, "open_path", side_effect=AssertionError):
            self.mr.clicktodo_action(handler, {}, {"action": "Calendar", "text": "Dentist Friday 9:30", "direct": True})
        self.assertEqual(handler.status, 200)
        self.assertEqual(handler.reply, {"title": "Dentist", "start": "2026-12-18T09:30", "end": "2026-12-18T10:30",
                                         "location": "Main St", "notes": ""})

    def test_event_fields_fix_a_backwards_end(self):
        fields = clickactions.event_fields({"title": " ", "start": "2026-12-18T15:00", "end": "2026-12-18T14:00"})
        self.assertEqual((fields["title"], fields["end"]), ("Event", "2026-12-18T16:00"))

    def test_calendar_respects_capy_shield(self):
        handler = FakeHandler()
        with patch.object(self.mr, "stream_chat", side_effect=AssertionError), \
             patch.object(self.mr.shieldpolicy, "enabled", return_value=True):
            self.mr.clicktodo_action(handler, {}, {"action": "Calendar", "text": "Lunch at noon"})
        self.assertEqual(handler.status, 403)

    def test_unreadable_event(self):
        handler = FakeHandler()
        with patch.object(self.mr, "stream_chat", lambda cfg, messages, write, **kw: write("I can't tell.")), \
             patch.object(self.mr.shieldpolicy, "enabled", return_value=False):
            self.mr.clicktodo_action(handler, {}, {"action": "Calendar", "text": "hello"})
        self.assertEqual(handler.status, 422)
        json.dumps(handler.reply)


if __name__ == "__main__":
    unittest.main()
