"""One-step export: Markdown to Apple Notes, meeting Markdown with or without the transcript, and the routes."""
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import exportnotes  # noqa: E402
import meetingroutes  # noqa: E402
import meetings  # noqa: E402


class HtmlTests(unittest.TestCase):
    def test_notes_markdown(self):
        html = exportnotes.markdown_to_html("# Sync\n\n## Action items\n- [ ] Send **deck** (Dana)\n- [x] Book room\n"
                                            "## Decisions\n- Ship *Friday*\n1. First\n2. Second\nSee [doc](https://example.com/a).")
        self.assertIn("<h1>Sync</h1>", html)
        self.assertIn("<ul><li>☐ Send <b>deck</b> (Dana)</li><li>☑ Book room</li></ul>", html)
        self.assertIn("<ul><li>Ship <i>Friday</i></li></ul><ol><li>First</li><li>Second</li></ol>", html)
        self.assertIn('<a href="https://example.com/a">doc</a>', html)

    def test_text_is_escaped(self):
        html = exportnotes.markdown_to_html('<script>alert(1)</script> & "x" [y](javascript:alert(1))')
        self.assertNotIn("<script>", html)
        self.assertNotIn('href="javascript', html)
        self.assertIn("&lt;script&gt;", html)


class AppleNotesTests(unittest.TestCase):
    def test_only_on_a_mac(self):
        with patch.object(exportnotes.sys, "platform", "win32"):
            self.assertEqual(exportnotes.targets(), {"apple_notes": False})
            with self.assertRaises(RuntimeError):
                exportnotes.to_apple_notes("t", "x")

    def test_text_goes_in_as_arguments_not_script(self):
        done = types.SimpleNamespace(returncode=0, stdout="x-coredata://note/1\n", stderr="")
        with patch.object(exportnotes.sys, "platform", "darwin"), \
             patch.object(exportnotes.subprocess, "run", return_value=done) as run:
            self.assertEqual(exportnotes.to_apple_notes('Plan "A"', 'end tell\n- item'), "x-coredata://note/1")
        args, kwargs = run.call_args
        self.assertEqual(args[0][:3], ["/usr/bin/osascript", "-", "Capy Space"])
        self.assertTrue(args[0][3].startswith("<h1>Plan &quot;A&quot;</h1>"))
        self.assertEqual(kwargs["input"], exportnotes._SCRIPT)
        self.assertNotIn("end tell\n- item", kwargs["input"])

    def test_automation_refusal_explains_the_fix(self):
        done = types.SimpleNamespace(returncode=1, stdout="", stderr="execution error: Not authorized to send Apple events to Notes. (-1743)")
        with patch.object(exportnotes.sys, "platform", "darwin"), patch.object(exportnotes.subprocess, "run", return_value=done):
            with self.assertRaisesRegex(RuntimeError, "Automation"):
                exportnotes.to_apple_notes("t", "x")


class FakeHandler:
    def __init__(self):
        self.sent = None

    def _json(self, obj, code=200):
        self.sent = (code, obj)
        return self.sent


class RouteTests(unittest.TestCase):
    meeting = {"id": "abcdefabcdef", "title": "Sync", "started": 1_800_000_000, "duration": 300,
               "notes": {"summary": "We met."}, "segments": [{"t": 1, "who": "You", "text": "hello"}]}

    def call(self, path, body):
        h = FakeHandler()
        app = types.SimpleNamespace(meetings=types.SimpleNamespace(
            REC=meetings.Recorder(), load=lambda mid: dict(self.meeting), to_markdown=meetings.to_markdown))
        meetingroutes.post(h, None, types.SimpleNamespace(path=path), body, None, app)
        return h.sent

    def test_markdown_without_transcript(self):
        md = meetings.to_markdown(self.meeting, transcript=False)
        self.assertIn("## Summary", md)
        self.assertNotIn("Transcript", md)
        self.assertIn("You: hello", meetings.to_markdown(self.meeting))

    def test_meeting_to_notes_leaves_out_the_transcript_by_default(self):
        with patch.object(exportnotes, "to_apple_notes", return_value="id1") as send:
            self.assertEqual(self.call("/api/meetings/abcdefabcdef/export", {"to": "notes"}), (200, {"ok": True, "id": "id1"}))
        title, md = send.call_args.args
        self.assertEqual(title, "Sync")
        self.assertNotIn("Transcript", md)

    def test_chat_answer_to_notes(self):
        with patch.object(exportnotes, "to_apple_notes", return_value="id2") as send:
            got = self.call("/api/export/notes", {"title": "What's due?", "markdown": "## Capy\n\nThe deck."})
        self.assertEqual(got[0], 200)
        send.assert_called_once_with("What's due?", "## Capy\n\nThe deck.")
        self.assertEqual(self.call("/api/export/notes", {"markdown": "  "})[0], 400)

    def test_errors_come_back_as_messages(self):
        with patch.object(exportnotes, "to_apple_notes", side_effect=RuntimeError("Apple Notes is only available on a Mac.")), \
             patch.object(exportnotes, "available", return_value=False):
            code, body = self.call("/api/export/notes", {"markdown": "x"})
        self.assertEqual((code, body["error"]), (404, "Apple Notes is only available on a Mac."))
        json.dumps(body)


if __name__ == "__main__":
    unittest.main()
