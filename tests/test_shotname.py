"""Screenshots named after what's in them (app/shotname.py)."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import shotname  # noqa: E402
import shots  # noqa: E402


def line(text, h=12, y=0):
    return {"text": text, "words": [{"text": w, "x": 0, "y": y, "w": 10, "h": h} for w in text.split()]}


RECEIPT = [line("delta.com"), line("Your trip is booked", h=30), line("Total $312.40"), line("password: hunter22", h=60)]


class ShotNameTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = {"screenshot_folder": str(self.folder)}
        self.path = shots.save(shots.png_bytes(Image.new("RGB", (40, 30), "white")), self.cfg, when=1_800_000_000)

    def suggest(self, ask=None, lines=RECEIPT):
        return shotname.suggest(str(self.path), self.cfg, ask, lambda img: lines)

    def test_model_names_it_from_words_without_secrets(self):
        asked = []
        self.assertEqual(self.suggest(lambda p: asked.append(p) or '"Delta trip.png"\n'), "Delta trip")
        self.assertIn("Your trip is booked", asked[0])
        self.assertNotIn("hunter22", asked[0])

    def test_falls_back_to_the_largest_line_that_is_safe(self):
        def broken(prompt):
            raise OSError
        for ask in (None, broken, lambda p: "", lambda p: "Sorry, I can't help"):
            self.assertEqual(self.suggest(ask), "Your trip is booked")
        self.assertEqual(self.suggest(lines=[]), "")
        self.assertEqual(self.suggest(lines=[line("12:45 | 98%")]), "")

    def test_names_are_safe_and_short(self):
        self.assertEqual(shotname.clean("../a/b: Report?*"), "a b Report")
        self.assertEqual(shotname.clean("Q3"), "")
        self.assertEqual(shotname.clean("領収書 東京"), "領収書 東京")
        self.assertLessEqual(len(shotname.clean("wonderful " * 20)), shotname.MAX_NAME)

    def test_rename_keeps_the_date_and_leaves_touched_files_alone(self):
        before = self.path.stat()
        stamp = self.path.stem.removeprefix("Capy ")
        named = shotname.rename(self.path, "Delta trip", before)
        self.assertEqual(named.name, f"Delta trip {stamp}.png")
        self.assertFalse(self.path.exists())
        self.assertIsNone(shotname.rename(self.path, "Again", before))  # gone
        os.utime(named, (1, 1))
        self.assertIsNone(shotname.rename(named, "Again", before))      # changed since
        self.assertIsNone(shotname.rename(named, "", named.stat()))

    def test_background_run_and_its_switch(self):
        from unittest.mock import patch
        self.assertIsNone(shotname.later(self.path, {**self.cfg, "screenshot_names": False}, lambda: None))
        with patch("screenshots._ocr_lines", return_value=RECEIPT):
            shotname.later(self.path, self.cfg, lambda: None).join(10)
        self.assertEqual([p.name[:19] for p in self.folder.iterdir()], ["Your trip is booked"])


if __name__ == "__main__":
    unittest.main()
