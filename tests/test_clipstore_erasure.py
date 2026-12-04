"""Clipboard erasure fixtures use disposable SQLite files and synthetic markers only."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import clipprivacy
import clipstore


class ClipboardErasure(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "fixture.db"
        self.wal = Path(str(self.path) + "-wal")
        self.c = self.enterContext(closing(sqlite3.connect(self.path)))
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("PRAGMA secure_delete=OFF")

    def record(self, text, ts, kind="text", payload=None):
        return clipstore.record(self.c, kind, text, payload, ts, "Fixture", "Synthetic", bytes)

    def written(self, marker):
        self.c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        self.assertIn(marker.encode(), self.path.read_bytes())

    def gone(self, *markers):
        self.assertEqual(self.wal.stat().st_size, 0)
        raw = self.path.read_bytes()
        for marker in markers:
            self.assertNotIn(marker.encode(), raw)
        with self.c:
            for level in (0, 1):
                self.c.execute("INSERT INTO clips_fts(clips_fts,rank) VALUES('integrity-check',?)", (level,))

    def test_clear_pins_aliases_payloads_and_fts(self):
        clipstore.initialize(self.c)
        text = "quillvortexfixtureonly"
        self.record(text, 1)
        cid = self.record("Synthetic media label", 2, "rich", b"rasterpayloadfixture")
        with self.c:
            clipstore.set_pin(self.c, cid, True)
            self.c.execute("INSERT INTO clip_aliases VALUES(?,?,?,?)", (cid, cid, 2, "aliasfixtureonly"))
            self.c.execute("CREATE TABLE unrelated(t TEXT)")
            self.c.execute("INSERT INTO unrelated VALUES('surviving fixture')")
        self.written(text)
        with clipprivacy.writer(self.c, truncate=True):
            self.c.execute("DELETE FROM clips WHERE pinned=0")
        self.gone(text)
        self.assertEqual(clipstore.entry(self.c, cid, bytes)[2], b"rasterpayloadfixture")
        self.written("rasterpayloadfixture")
        with clipprivacy.writer(self.c, truncate=True):
            self.c.execute("DELETE FROM clips")
        self.gone("rasterpayloadfixture", "aliasfixtureonly", "Synthetic media label")
        self.assertEqual(self.c.execute("SELECT t FROM unrelated").fetchone()[0], "surviving fixture")

    def test_retention_prune_and_unpin(self):
        clipstore.initialize(self.c)
        pin = self.record("heldmarkerfixture", 1)
        with self.c:
            clipstore.set_pin(self.c, pin, True)
        self.record("quotamarkerfixture", 2)
        self.written("quotamarkerfixture")
        with patch.object(clipstore, "MAX_UNPINNED", 1):
            self.record("newestfixture", 3)
            self.gone("quotamarkerfixture")
            with clipprivacy.writer(self.c, truncate=True):
                clipstore.set_pin(self.c, pin, False)
        self.gone("heldmarkerfixture")
        self.written("newestfixture")
        self.assertEqual(clipstore.expire(self.c, 4), 1)
        self.gone("newestfixture")

    def test_migration_drops_superseded_title_and_vector(self):
        self.c.executescript("""CREATE TABLE clips(id INTEGER PRIMARY KEY,ts REAL,app TEXT,title TEXT,text TEXT,emb BLOB);
            CREATE VIRTUAL TABLE clips_fts USING fts5(text,app,content='clips',content_rowid='id');""")
        self.c.executemany("INSERT INTO clips VALUES(?,?,?,?,?,?)", [
            (1, 1, "First", "oldtitlefixture", "same text", b"oldvectorfixture"),
            (2, 2, "Latest", "New title", "same text", b"new vector")])
        self.c.commit()
        self.written("oldtitlefixture")
        clipstore.initialize(self.c)
        self.gone("oldtitlefixture", "oldvectorfixture")
        self.assertEqual(self.c.execute("SELECT title,emb FROM clips").fetchone(), ("New title", b"new vector"))
        self.assertEqual(len(clipstore.timeline(self.c)), 2)

    def test_pinned_reader_defers_then_retries_checkpoint(self):
        clipstore.initialize(self.c)
        marker = "readersnapshotfixture"
        cid = self.record(marker, 1)
        self.written(marker)
        with closing(sqlite3.connect(self.path)) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT text FROM clips").fetchone()[0], marker)
            self.c.execute("PRAGMA busy_timeout=17000")
            with clipprivacy.writer(self.c, truncate=True):
                self.c.execute("DELETE FROM clips WHERE id=?", (cid,))
            self.assertIsNone(self.c.execute("SELECT text FROM clips").fetchone())
            self.assertEqual(reader.execute("SELECT text FROM clips").fetchone()[0], marker)
            self.assertIn(marker.encode(), self.path.read_bytes())
            self.assertGreater(self.wal.stat().st_size, 0)
            self.assertEqual(self.c.execute("PRAGMA busy_timeout").fetchone()[0], 17000)
        self.assertEqual(clipstore.expire(self.c, 0), 0)  # Empty retention sweep retries the pending checkpoint.
        self.gone(marker)

    def test_fts_mode_transition_and_transaction_rollback(self):
        clipstore.initialize(self.c)
        if sqlite3.sqlite_version_info >= (3, 42, 0):
            expected = int(clipprivacy._native_fts_erasure())
            with self.c:
                self.c.execute("INSERT INTO clips_fts(clips_fts,rank) VALUES('secure-delete',?)", (1 - expected,))
            clipstore.initialize(self.c)
            self.assertEqual(self.c.execute("SELECT v FROM clips_fts_config WHERE k='secure-delete'").fetchone()[0],
                             expected)
        marker = "rollbackfixture"
        self.record(marker, 1)
        self.c.execute("PRAGMA main.secure_delete=FAST")
        with self.assertRaisesRegex(RuntimeError, "fixture"):
            with clipprivacy.writer(self.c, truncate=True):
                self.assertEqual(self.c.execute("PRAGMA main.secure_delete").fetchone()[0], 1)
                self.c.execute("DELETE FROM clips")
                raise RuntimeError("fixture")
        self.assertEqual(self.c.execute("PRAGMA main.secure_delete").fetchone()[0], 2)
        self.assertEqual(self.c.execute("SELECT rowid FROM clips_fts WHERE clips_fts MATCH ?", (marker,)).fetchone()[0], 1)
        with clipprivacy.writer(self.c, truncate=True):
            self.c.execute("DELETE FROM clips")
        self.gone(marker)
        self.assertEqual(self.c.execute("PRAGMA main.secure_delete").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
