"""Screen history stays under its size limit and old snapshots are recompressed."""
from contextlib import closing
import io
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import myrecall as app

DAY = 86400


class HistoryStorage(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "FRAMES", self.root))
        self.enterContext(patch.object(app.VEC, "invalidate"))
        # Identity "encryption" keeps the fixture independent of the platform key store.
        self.enterContext(patch.object(app, "encrypt", lambda b: b))
        self.enterContext(patch.object(app, "decrypt", lambda b: b))
        self.addCleanup(app.invalidate_frame_usage)
        self.db = self.enterContext(closing(sqlite3.connect(self.root / "fixture.db")))
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE frames(id INTEGER PRIMARY KEY, ts REAL, path TEXT, width INTEGER, height INTEGER, compacted INTEGER)")

    def add(self, fid, ts, size=None, image=None):
        rel = f"f{fid}"
        if image is not None:
            buf = io.BytesIO()
            image.save(buf, "WEBP", quality=90)
            payload = buf.getvalue()
        else:
            payload = b"x" * size
        (self.root / (rel + ".bin")).write_bytes(payload)
        (self.root / (rel + "_t.bin")).write_bytes(b"t")
        w, h = image.size if image is not None else (0, 0)
        self.db.execute("INSERT INTO frames(id, ts, path, width, height) VALUES(?,?,?,?,?)", (fid, ts, rel, w, h))
        self.db.commit()

    def ids(self):
        return [r[0] for r in self.db.execute("SELECT id FROM frames ORDER BY ts")]

    def test_cap_removes_oldest_first(self):
        for i in range(10):
            self.add(i + 1, 1000 + i, size=1000)
        # ~10 KB of snapshots against a 6 KB cap: the oldest go, the newest stay.
        self.assertEqual(app.enforce_history_cap(self.db, {"history_max_gb": 6e-6}), 5)
        self.assertEqual(self.ids(), [6, 7, 8, 9, 10])
        self.assertFalse((self.root / "f1.bin").exists())
        self.assertLessEqual(app.directory_bytes(self.root, ".bin"), 6000)

    def test_no_cap_or_under_cap_keeps_everything(self):
        for i in range(3):
            self.add(i + 1, 1000 + i, size=1000)
        self.assertEqual(app.enforce_history_cap(self.db, {"history_max_gb": 0}), 0)
        self.assertEqual(app.enforce_history_cap(self.db, {"history_max_gb": 1}), 0)
        self.assertEqual(self.ids(), [1, 2, 3])

    def test_compaction_shrinks_old_frames_only_once(self):
        noise = Image.fromarray(np.random.default_rng(1).integers(0, 255, (900, 1920, 3), dtype=np.uint8))
        now = 100 * DAY
        self.add(1, now - 10 * DAY, image=noise)
        self.add(2, now - 1 * DAY, image=noise)
        before = (self.root / "f1.bin").stat().st_size
        done, saved = app.compact_frames(self.db, {"history_compact_days": 7}, now=now)
        self.assertEqual(done, 1)
        self.assertGreater(saved, 0)
        after = (self.root / "f1.bin").read_bytes()
        self.assertLess(len(after), before)
        with Image.open(io.BytesIO(after)) as im:
            self.assertEqual(im.width, app.COMPACT_WIDTH)
        row = self.db.execute("SELECT width, height, compacted FROM frames WHERE id=1").fetchone()
        self.assertEqual(tuple(row), (app.COMPACT_WIDTH, 600, 1))
        self.assertEqual(self.db.execute("SELECT compacted FROM frames WHERE id=2").fetchone()[0], None)
        self.assertEqual((self.root / "f1_t.bin").read_bytes(), b"t")  # thumbnail untouched
        self.assertEqual(app.compact_frames(self.db, {"history_compact_days": 7}, now=now), (0, 0))
        self.assertEqual(app.compact_frames(self.db, {"history_compact_days": 0}, now=now + 30 * DAY), (0, 0))

    def test_compaction_skips_missing_and_unreadable_files(self):
        self.add(1, 0, size=10)  # not an image
        self.add(2, 0, size=10)
        (self.root / "f2.bin").unlink()
        done, saved = app.compact_frames(self.db, {"history_compact_days": 1}, stop=threading.Event(), now=10 * DAY)
        self.assertEqual((done, saved), (2, 0))
        self.assertEqual((self.root / "f1.bin").read_bytes(), b"x" * 10)

    def test_vacuum_with_sqlcipher_text_page_size(self):
        # Keep both thresholds intact when the Mac driver returns a numeric string.
        for free, total, expected in [(0, 8, False), (15624, 20000, False),
                                      (15625, 62501, False), (15625, 62500, True)]:
            with self.subTest(free=free, total=total):
                db = Mock()
                db.execute.return_value.fetchone.side_effect = [(free,), (total,), ("4096",)]
                self.assertIs(app.vacuum_if_bloated(db), expected)
                commands = [call.args[0] for call in db.execute.call_args_list]
                self.assertEqual("VACUUM" in commands, expected)
                self.assertEqual("PRAGMA wal_checkpoint(TRUNCATE)" in commands, expected)

    def test_vacuum_returns_space_after_large_deletes(self):
        c = self.db
        c.execute("CREATE TABLE blobs(b BLOB)")
        c.executemany("INSERT INTO blobs VALUES(?)", [(b"z" * 100_000,) for _ in range(800)])
        c.commit()
        self.assertFalse(app.vacuum_if_bloated(c))
        c.execute("DELETE FROM blobs")
        c.commit()
        size = (self.root / "fixture.db").stat().st_size
        self.assertTrue(app.vacuum_if_bloated(c))
        self.assertLess((self.root / "fixture.db").stat().st_size, size / 4)

    def test_prefs_accept_limits(self):
        self.assertEqual(app.PREF_KEYS["history_max_gb"], (int, 0, 10000))
        self.assertEqual(app.PREF_KEYS["history_compact_days"], (int, 0, 3650))
        self.assertEqual(app.DEFAULT_CONFIG["history_max_gb"], 20)
        self.assertEqual(app.DEFAULT_CONFIG["history_compact_days"], 7)


if __name__ == "__main__":
    unittest.main()
