"""Selected-frame evidence and privacy lifetime, using disposable frames only."""
import base64
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import moment


class MomentTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE frames(id INTEGER PRIMARY KEY, ts REAL, path TEXT, text TEXT)")
        self.db.executemany("INSERT INTO frames VALUES(?,?,?,?)", [
            (4, 123.187, "violet", "Queue violet\nError A-13\nRunning"),
            (5, 124.835, "orange", "Queue orange\nError A-31\nStopped")])
        self.grant = "first"
        self.body = {"question": "What error code appeared?", "captured_at": 123.187}
        self.image = Mock(return_value=None)
        self.chat = Mock(return_value=json.dumps({"source": "text", "quote": "Error A-13", "answer": "A-13."}))

    def ask(self):
        return moment.answer(self.db, 4, self.body, grant_id=lambda: self.grant,
                             load_image=self.image, chat=self.chat)

    def test_one_frame_only_and_exact_time(self):
        reply = self.ask()
        self.assertEqual((4, 123.187, "Error A-13", "text"),
                         (reply["frame_id"], reply["captured_at"], reply["quote"], reply["source"]))
        messages, _ = self.chat.call_args.args
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertNotIn("A-31", str(messages))
        self.image.assert_not_called()

    def test_quoted_identifier_beats_mistyped_answer(self):
        self.chat.return_value = json.dumps({"source": "text", "answer": "Code A-1.", "quote": "Error A-13"})
        self.assertEqual(self.ask()["answer"], 'The snapshot reads “Error A-13”.')

    def test_explicit_abstention_has_no_unrelated_citation(self):
        self.chat.return_value = json.dumps({"source": "text", "quote": "Queue violet",
                                              "answer": "That fact is not mentioned in this snapshot."})
        result = self.ask()
        self.assertEqual((result["source"], result["quote"]), ("none", ""))

    def test_wrapped_quote_keeps_original_characters(self):
        self.chat.return_value = json.dumps({"source": "text", "answer": "Violet.", "quote": "Queue violet Error A-13"})
        self.assertEqual(self.ask()["quote"], "Queue violet\nError A-13")

    def test_invalid_model_evidence_does_not_get_retried_as_visual(self):
        for response in ["not JSON", json.dumps({"source":"text","quote":"Error A-31","answer":"A-31"}),
                         json.dumps({"source":"visual","quote":"","answer":"Secret from another frame"})]:
            with self.subTest(response=response):
                self.chat.return_value = response
                result = self.ask()
                self.assertEqual((result["source"], result["quote"]), ("none", ""))
        self.image.assert_not_called()

    def test_missing_pixels_and_text_does_not_start_model(self):
        self.db.execute("UPDATE frames SET text='' WHERE id=4")
        self.assertEqual(self.ask()["source"], "none")
        self.image.assert_called_once_with("violet")
        self.chat.assert_not_called()

    def test_visual_retry_reads_only_selected_frame(self):
        self.chat.side_effect = [json.dumps({"source":"none","answer":"Unknown.","quote":""}),
                                 json.dumps({"source":"visual","answer":"A person waved.","quote":""})]
        self.image.return_value = "data:image/jpeg;base64,U0FN"
        self.body["question"] = "What did the person do?"
        self.assertEqual(self.ask()["source"], "visual")
        self.assertIsInstance(self.chat.call_args_list[0].args[0][-1]["content"], str)
        self.assertIn(self.image.return_value, str(self.chat.call_args_list[1].args[0][-1]["content"]))
        self.image.assert_called_once_with("violet")

    def test_stale_selection_unavailable_before_model(self):
        self.body["captured_at"] = 123.2
        with self.assertRaises(moment.MomentChanged): self.ask()
        self.db.execute("DELETE FROM frames WHERE id=4")
        with self.assertRaises(moment.MomentGone): self.ask()
        self.chat.assert_not_called()

    def test_recheck_on_grant_rotation_or_deleted_or_reused_row(self):
        def change(what):
            if what == "grant":
                self.grant = "different"
            elif what == "delete":
                self.db.execute("DELETE FROM frames WHERE id=4")
            else:
                self.db.execute("UPDATE frames SET ts=200, path='other' WHERE id=4")
            return '{"source":"text","answer":"A-13","quote":"Error A-13"}'
        for what, error in [("grant", moment.MomentLocked), ("delete", moment.MomentGone),
                            ("replace", moment.MomentChanged)]:
            with self.subTest(what=what):
                self.db.execute("INSERT OR REPLACE INTO frames VALUES(4,123.187,'violet','Error A-13')")
                self.grant = "first"
                self.chat.side_effect = lambda *_, change_type=what: change(change_type)
                with self.assertRaises(error): self.ask()

    def test_reject_bad_bodies_and_locked_grant(self):
        for bad in [{"question":"?"}, {"question":"?","captured_at":True},
                    {"question":"?","captured_at":float("inf")},
                    {"question":"   ","captured_at":123.187},
                    {"question":"?","captured_at":123.187,"other_frames":[5]}]:
            self.body = bad
            with self.assertRaises(moment.InvalidQuestion): self.ask()
        self.body = {"question":"?","captured_at":123.187}
        self.grant = None
        with self.assertRaises(moment.MomentLocked): self.ask()
        self.chat.assert_not_called()

    def test_saved_pixel_loader(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with self.assertRaises(moment.MomentChanged):
            moment.snapshot_image(root, "../something", bytes)
        self.assertIsNone(moment.snapshot_image(root, "missing", bytes))
        img = Image.new("RGB", (1800, 900), (187, 19, 11))
        img.save(root / "fixture.bin", "WEBP")
        data = moment.snapshot_image(root, "fixture", bytes)
        with Image.open(io.BytesIO(base64.b64decode(data.partition(",")[2]))) as im:
            self.assertEqual((im.format, im.size), ("JPEG", (1280, 640)))
            self.assertIsNone(im.getexif().get(274))
