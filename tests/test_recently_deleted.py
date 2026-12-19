"""Recently deleted: one deleted snapshot, clip or saved chat can be restored for 7 days, then is purged."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import chatarchive
import clipprivacy
import clipstore
import recentlydeleted as rd


def seal(b):
    return b"S" + bytes(x ^ 0x5A for x in b)


def unseal(b):
    assert b[:1] == b"S"
    return bytes(x ^ 0x5A for x in b[1:])


FRAMES = """CREATE TABLE frames(id INTEGER PRIMARY KEY, ts REAL NOT NULL, app TEXT, title TEXT, path TEXT,
  width INTEGER, height INTEGER, text TEXT, emb BLOB, site TEXT, compacted INTEGER);
CREATE VIRTUAL TABLE frames_fts USING fts5(text, title, app, content='frames', content_rowid='id');
CREATE TRIGGER frames_ai AFTER INSERT ON frames BEGIN
  INSERT INTO frames_fts(rowid, text, title, app) VALUES (new.id, new.text, new.title, new.app); END;
CREATE TRIGGER frames_ad AFTER DELETE ON frames BEGIN
  INSERT INTO frames_fts(frames_fts, rowid, text, title, app) VALUES ('delete', old.id, old.text, old.title, old.app); END;"""


class RecentlyDeleted(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.frames = self.root / "frames"
        self.frames.mkdir()
        c = sqlite3.connect(self.root / "history.db")
        c.row_factory = sqlite3.Row
        self.c = self.enterContext(closing(c))
        self.c.executescript(FRAMES)
        clipstore.initialize(self.c)
        rd.initialize(self.c)
        rd.initialize(self.c)  # repeatable at every start

    def frame(self, fid, ts, path, text="Quarterly fixture report"):
        (self.frames / path).parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("", "_t"):
            (self.frames / (path + suffix + ".bin")).write_bytes(b"image")
        with self.c:
            self.c.execute("INSERT INTO frames(id,ts,app,title,path,width,height,text,emb,site) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (fid, ts, "Fixture App", "Report window", path, 10, 10, text, b"vec", "example.test"))

    def listed(self, **kw):
        return rd.items(self.c, unseal, self.frames, **kw)

    def test_snapshot_is_hidden_then_restored_with_its_text_searchable(self):
        self.frame(7, 1000.0, "a/one")
        self.assertEqual(rd.trash_frame(self.c, 7, seal), 1)
        self.assertIsNone(self.c.execute("SELECT 1 FROM frames WHERE id=7").fetchone())
        self.assertEqual(self.c.execute("SELECT count(*) FROM frames_fts WHERE frames_fts MATCH 'quarterly'").fetchone()[0], 0)
        self.assertTrue((self.frames / "a/one.bin").exists(), "the image waits with the item")
        blob = self.c.execute("SELECT record FROM recently_deleted").fetchone()[0]
        self.assertNotIn(b"Quarterly", blob)
        [item] = self.listed()
        self.assertEqual((item["kind"], item["label"], item["days_left"]), ("moment", "Fixture App · Report window", 7))
        result = rd.restore(self.c, item["id"], data=self.root, frames=self.frames, encrypt=seal, decrypt=unseal,
                            check=lambda: None)
        self.assertEqual((result["kind"], result["frame_id"]), ("moment", 7))
        row = self.c.execute("SELECT ts,app,site,emb FROM frames WHERE id=7").fetchone()
        self.assertEqual(tuple(row), (1000.0, "Fixture App", "example.test", None))  # re-embedded by the index
        self.assertEqual(self.c.execute("SELECT count(*) FROM frames_fts WHERE frames_fts MATCH 'quarterly'").fetchone()[0], 1)
        self.assertEqual(self.listed(), [])

    def test_expired_and_purged_snapshots_lose_their_files(self):
        self.frame(1, 1.0, "old")
        self.frame(2, 2.0, "new")
        rd.trash_frame(self.c, 1, seal, now=0.0)
        rd.trash_frame(self.c, 2, seal)
        self.assertEqual([i["label"] for i in self.listed()], ["Fixture App · Report window"])
        self.assertFalse((self.frames / "old.bin").exists())
        self.assertFalse((self.frames / "old_t.bin").exists())
        [item] = self.listed()
        self.assertEqual(rd.purge(self.c, item["id"], self.frames), 1)
        self.assertFalse((self.frames / "new.bin").exists())

    def test_restoring_a_snapshot_whose_image_is_gone_drops_it(self):
        self.frame(3, 3.0, "gone")
        rd.trash_frame(self.c, 3, seal)
        (self.frames / "gone.bin").unlink()
        [item] = self.listed()
        with self.assertRaises(rd.Unavailable):
            rd.restore(self.c, item["id"], data=self.root, frames=self.frames, encrypt=seal, decrypt=unseal, check=lambda: None)
        self.assertEqual(self.listed(), [])

    def test_clip_round_trip_keeps_payload_and_pin(self):
        cid = clipstore.record(self.c, "text", "fixture clip text", None, 50.0, "Notes", "T", seal)
        image = clipstore.record(self.c, "image", "Image 1×1", clipstore.PNG + b"pixels", 60.0, "Shot", None, seal)
        with self.c:
            self.c.execute("BEGIN IMMEDIATE")
            clipstore.set_pin(self.c, cid, True)
        for clip in (cid, image):
            with clipprivacy.writer(self.c, truncate=True, compact=False):  # as the clipboard route does
                self.c.execute("BEGIN IMMEDIATE")
                self.assertEqual(rd.trash_clip(self.c, clip, seal, unseal), 1)
        self.assertEqual(self.c.execute("SELECT count(*) FROM clips").fetchone()[0], 0)
        self.assertEqual([i["label"] for i in self.listed(kind="clip")], ["Image 1×1", "fixture clip text"])
        for item in self.listed():
            rd.restore(self.c, item["id"], data=self.root, frames=self.frames, encrypt=seal, decrypt=unseal, check=lambda: None)
        rows = {r["text"]: r for r in self.c.execute("SELECT * FROM clips")}
        self.assertTrue(rows["fixture clip text"]["pinned"])
        self.assertEqual(rows["fixture clip text"]["ts"], 50.0)
        restored = clipstore.entry(self.c, rows["Image 1×1"]["id"], unseal)
        self.assertEqual(restored[2], clipstore.PNG + b"pixels")

    def test_saved_chat_round_trip(self):
        saved = chatarchive.save_chat(self.root, "Fixture plan", [{"role": "user", "content": "hi"}], seal, lambda: None)
        rd.trash_chat(self.c, self.root, saved["id"], seal, lambda: None)
        self.assertEqual(chatarchive.list_chats(self.root, unseal, lambda: None), [])
        [item] = self.listed(kind="chat")
        self.assertEqual(item["label"], "Fixture plan")
        rd.restore(self.c, item["id"], data=self.root, frames=self.frames, encrypt=seal, decrypt=unseal, check=lambda: None)
        self.assertEqual([c["title"] for c in chatarchive.list_chats(self.root, unseal, lambda: None)], ["Fixture plan"])

    def test_empty_by_kind_and_unknown_kind(self):
        self.frame(4, 4.0, "keep")
        rd.trash_frame(self.c, 4, seal)
        cid = clipstore.record(self.c, "text", "another clip", None, 1.0, "A", None, seal)
        with clipprivacy.writer(self.c, truncate=True, compact=False):
            self.c.execute("BEGIN IMMEDIATE")
            rd.trash_clip(self.c, cid, seal, unseal)
        self.assertEqual(rd.empty(self.c, self.frames, "clip"), 1)
        self.assertEqual([i["kind"] for i in self.listed()], ["moment"])
        with self.assertRaises(ValueError):
            self.listed(kind="files")
        self.assertEqual(rd.empty(self.c, self.frames), 1)
        self.assertFalse((self.frames / "keep.bin").exists())


if __name__ == "__main__":
    unittest.main()
