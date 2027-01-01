"""Screenshot search: which files count as screenshots, the index (with secrets left out), search and the time words.
Synthetic only: a fake OCR engine, temporary folders, no real screenshots."""
from pathlib import Path
import os
import plistlib
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import screenshots  # noqa: E402

WORDS = {}  # file name -> the lines the fake OCR "reads" in it


def fake_ocr_for(path_by_size):
    def ocr_lines(img):
        text = path_by_size[img.size]
        return [{"text": line, "words": [{"text": w, "x": 0, "y": 0, "w": 10, "h": 10} for w in line.split()]}
                for line in text.splitlines()]
    return ocr_lines


class Folders(unittest.TestCase):
    def test_names(self):
        for name in ("Screenshot 2026-12-18 at 9.41.02 AM.png", "Screen Shot 2021-03-01 at 10.00.00.png",
                     "Screenshot (14).png", "CleanShot 2026-01-02.png", "Bildschirmfoto 2026-12-18 um 09.41.02.png",
                     "スクリーンショット 2026-12-18 9.41.02.png", "Capture d’écran 2026-12-18 à 09.41.02.png"):
            with self.subTest(name=name):
                self.assertTrue(screenshots.is_screenshot(name))
        for name in ("holiday.png", "Screenshot notes.txt", ".Screenshot hidden.png", "Screen Recording 2026.mov"):
            with self.subTest(name=name):
                self.assertFalse(screenshots.is_screenshot(name))
        self.assertTrue(screenshots.is_screenshot("anything.jpg", every_image=True))
        self.assertFalse(screenshots.is_screenshot("anything.pdf", every_image=True))

    def test_mac_follows_the_screenshot_app_location(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for d in ("Desktop", "Pictures/Screenshots", "Shots"):
                (home / d).mkdir(parents=True)
            prefs = home / "Library" / "Preferences"
            prefs.mkdir(parents=True)
            self.assertEqual(screenshots.folders(home, "darwin")[0], (home / "Desktop", False))
            (home / "Pictures" / "Capy Screenshots").mkdir()
            self.assertEqual(screenshots.folders(home, "darwin")[0], (home / "Pictures" / "Capy Screenshots", True))
            self.assertEqual(screenshots.folders(home, "darwin", {"screenshot_folder": str(home / "Shots")})[0],
                             (home / "Shots", True))
            (home / "Pictures" / "Capy Screenshots").rmdir()
            with (prefs / "com.apple.screencapture.plist").open("wb") as f:
                plistlib.dump({"location": str(home / "Shots")}, f)
            got = screenshots.folders(home, "darwin")
            self.assertEqual(got[0], (home / "Shots", False))
            self.assertIn((home / "Pictures" / "Screenshots", True), got)
            self.assertEqual(len(got), len({p for p, _ in got}))

    def test_windows_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for d in ("Pictures/Screenshots", "OneDrive/Pictures/Screenshots", "Desktop"):
                (home / d).mkdir(parents=True)
            got = screenshots.folders(home, "win32")
            self.assertIn((home / "Pictures" / "Screenshots", True), got)
            self.assertIn((home / "OneDrive" / "Pictures" / "Screenshots", True), got)
            self.assertIn((home / "Desktop", False), got)


class Index(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.desk = root / "data", root / "Desktop"
        self.desk.mkdir()
        self.patch = patch.object(screenshots, "DATA", self.data)
        self.patch.start()
        self.sizes = {}
        self.cfg = {"screenshot_search": True, "redact_secrets": True}

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def shot(self, name, text, age_days=0.0):
        size = (400 + len(self.sizes), 300)
        self.sizes[size] = text
        path = self.desk / name
        Image.new("RGB", size, "white").save(path)
        t = time.time() - age_days * 86400
        os.utime(path, (t, t))
        return path

    def index(self):
        screenshots.init_db()
        return screenshots.run_once(self.cfg, roots=[(self.desk, False)], ocr_lines=fake_ocr_for(self.sizes), batch=50)

    def test_finds_screenshots_by_their_words(self):
        self.shot("Screenshot 1.png", "Your order has shipped\nTracking number 1Z999AA10123456784")
        self.shot("Screenshot 2.png", "Error: connection refused on port 5432")
        self.shot("holiday.png", "Tracking number on a photo that isn't a screenshot")
        self.assertEqual(self.index(), 0)
        hits = screenshots.search("find the screenshot with the tracking number")
        self.assertEqual([h["name"] for h in hits], ["Screenshot 1.png"])
        self.assertIn("[[Tracking]]", hits[0]["snippet"])
        self.assertEqual(hits[0]["match"], "all")
        self.assertEqual(screenshots.search("screenshot of the connect error")[0]["name"], "Screenshot 2.png")  # prefixes
        self.assertEqual(screenshots.search('"port 5432"')[0]["name"], "Screenshot 2.png")
        self.assertEqual(screenshots.search('"5432 port"'), [])
        # Quick Ask with Capy Shield on asks for the chosen one by name (launcher.py).
        self.shot("Screenshot 2026-12-31 at 14.03.22.png", "Tracking number again")
        self.shot("Screenshot 2026-12-31 at 14.05.10.png", "Tracking number again")
        self.index()
        named = screenshots.search('find the screenshot with "Screenshot 2026-12-31 at 14.03.22"')
        self.assertEqual([h["name"] for h in named], ["Screenshot 2026-12-31 at 14.03.22.png"])
        some = screenshots.search("tracking error")
        self.assertEqual({h["name"] for h in some}, {"Screenshot 1.png", "Screenshot 2.png",
                                                     "Screenshot 2026-12-31 at 14.03.22.png", "Screenshot 2026-12-31 at 14.05.10.png"})
        self.assertTrue(all(h["match"] == "some" for h in some))

    def test_secrets_are_not_stored(self):
        self.shot("Screenshot key.png", "wifi password: hunter22secret\ncard 4111 1111 1111 1111")
        self.index()
        with screenshots.connect() as c:
            text = c.execute("SELECT text FROM shots").fetchone()[0]
        self.assertNotIn("hunter22secret", text)
        self.assertNotIn("4111", text)
        self.assertIn("[redacted password]", text)
        self.assertEqual(screenshots.search("hunter22secret"), [])
        self.assertEqual(screenshots.search("wifi password")[0]["name"], "Screenshot key.png")

    def test_changes_and_deletions(self):
        a = self.shot("Screenshot a.png", "first words")
        self.index()
        a.unlink()
        self.shot("Screenshot b.png", "second words")
        self.index()
        self.assertEqual([h["name"] for h in screenshots.search("words")], ["Screenshot b.png"])

    def test_unreadable_folder_keeps_its_rows(self):
        self.shot("Screenshot a.png", "kept words")
        self.index()
        with patch.object(screenshots.os, "scandir", side_effect=PermissionError):
            screenshots.run_once(self.cfg, roots=[(self.desk, False)], ocr_lines=fake_ocr_for(self.sizes))
        self.assertEqual(len(screenshots.search("kept")), 1)

    def test_newest_first_in_batches(self):
        for i in range(5):
            self.shot(f"Screenshot {i}.png", f"note {i}", age_days=i)
        screenshots.init_db()
        left = screenshots.run_once(self.cfg, roots=[(self.desk, False)], ocr_lines=fake_ocr_for(self.sizes), batch=2)
        self.assertEqual(left, 3)
        self.assertEqual({h["name"] for h in screenshots.search("note")}, {"Screenshot 0.png", "Screenshot 1.png"})

    def test_time_words(self):
        now = time.time()
        self.shot("Screenshot new.png", "invoice total 120", age_days=0)
        self.shot("Screenshot old.png", "invoice total 80", age_days=20)
        self.index()
        self.assertEqual([h["name"] for h in screenshots.search("invoice screenshot from today", now=now)],
                         ["Screenshot new.png"])
        self.assertEqual(len(screenshots.search("invoice in the last 30 days", now=now)), 2)
        self.assertEqual([h["name"] for h in screenshots.search("my latest screenshots")][:1], ["Screenshot new.png"])
        since, until, rest = screenshots.when("the screenshot from yesterday with the code", now)
        self.assertLess(since, until)
        self.assertNotIn("yesterday", rest)

    def test_turning_off_forgets_the_words(self):
        self.shot("Screenshot a.png", "private words")
        self.index()
        stop = threading.Event()
        cfg = dict(self.cfg)
        calls = []

        def wait(seconds):
            calls.append(seconds)
            if len(calls) == 1:
                cfg["screenshot_search"] = False  # turned off in Settings after one pass
            else:
                stop.set()
            return stop.is_set()

        with patch.object(screenshots, "run_once", return_value=0), patch.object(stop, "wait", side_effect=wait), \
                patch("power.mode", return_value="full"):
            screenshots.run(cfg, stop)
        self.assertEqual(screenshots.search("private"), [])

    def test_off_by_default_on_a_mac(self):
        with patch.object(screenshots.sys, "platform", "darwin"):
            self.assertFalse(screenshots.enabled({}))
        with patch.object(screenshots.sys, "platform", "win32"):
            self.assertTrue(screenshots.enabled({}))
            self.assertFalse(screenshots.enabled({"screenshot_search": True, "config_recovery_required": True}))


class Terms(unittest.TestCase):
    def test_filler_is_dropped(self):
        self.assertEqual(screenshots.terms("Find the screenshot that says “gate B12” with my boarding pass"),
                         (["gate B12"], ["boarding", "pass"]))
        self.assertEqual(screenshots.terms("show me my screenshots"), ([], []))


if __name__ == "__main__":
    unittest.main()
