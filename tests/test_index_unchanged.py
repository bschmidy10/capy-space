"""A file whose time changed but whose bytes didn't (a copy, checkout, sync or touch) keeps its index entry instead of
being read and embedded again. Changed bytes, and an index version bump, still re-read it."""
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import numpy as np  # noqa: E402

import fileindex  # noqa: E402
import power  # noqa: E402


class UnchangedFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.tmp / "docs"
        self.root.mkdir()
        dbfile = self.tmp / "files.db"

        opened = []

        def connect():
            c = sqlite3.connect(dbfile, check_same_thread=False)
            c.row_factory = sqlite3.Row
            opened.append(c)
            return c
        self.addCleanup(lambda: [c.close() for c in opened])  # Windows can't delete an open database
        self.enterContext(patch.object(fileindex, "files_db", connect))
        self.enterContext(patch.object(fileindex, "STATUS", self.tmp / "status.json"))
        self.enterContext(patch.object(power, "mode", return_value="full"))
        self.embeds = []
        self.enterContext(patch.object(fileindex, "embed_texts", side_effect=lambda cfg, texts: (
            self.embeds.extend(texts), [np.zeros(2, dtype=np.float32) for _ in texts])[1]))
        fileindex.init_files_db()
        self.c = connect()
        self.cfg = {"files_roots": [str(self.root)]}
        self.note = self.root / "note.txt"
        self.note.write_text("quarterly plan")

    def run_pass(self):
        self.embeds.clear()
        return fileindex.run_once(self.c, self.cfg, None, threading.Event())

    def test_touch_keeps_the_index_and_records_the_new_time(self):
        self.assertEqual((1, 0), self.run_pass())
        self.assertTrue(self.embeds)
        later = self.note.stat().st_mtime + 100
        os.utime(self.note, (later, later))
        self.assertEqual((0, 0), self.run_pass())
        self.assertEqual([], self.embeds)
        self.assertAlmostEqual(later, self.c.execute("SELECT mtime FROM files").fetchone()[0])
        self.assertEqual((0, 0), self.run_pass())  # and isn't looked at again

    def test_new_contents_are_read_again(self):
        self.run_pass()
        self.note.write_text("quarterly plan v2")
        later = self.note.stat().st_mtime + 100
        os.utime(self.note, (later, later))
        self.assertEqual((1, 0), self.run_pass())
        self.assertTrue(self.embeds)

    def test_an_index_version_bump_still_rereads(self):
        self.run_pass()
        self.c.execute("PRAGMA user_version=1")
        self.c.commit()
        fileindex.init_files_db()
        self.assertEqual((1, 0), self.run_pass())
        self.assertTrue(self.embeds)


if __name__ == "__main__":
    unittest.main()
