"""Clipboard migration, budgets and local lookup use disposable SQLite and public synthetic entries."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import clipstore as store


class ClipStoreTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "fixture.db"
        self.c = self.enterContext(closing(self.connect()))

    def connect(self):
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        return c

    def record(self, text, ts, app="Demo", kind="text", payload=None):
        return store.record(self.c, kind, text, payload, ts, app, "Sample", bytes)

    def pin(self, cid, value=True):
        with self.c:
            self.c.execute("BEGIN IMMEDIATE")
            return store.set_pin(self.c, cid, value)

    def test_pin_editor_reorders_without_changing_shortcuts_and_rejects_stale_writes(self):
        store.initialize(self.c)
        first, second = self.record("One", 1), self.record("Two", 2)
        self.pin(first)
        self.pin(second)
        with self.c:
            store.manage_pin(self.c, first, {"key": "/"})
            store.manage_pin(self.c, second, {"target": first})
            store.manage_pin(self.c, first, {"previous": "One", "text": "Updated note"})
        self.assertEqual([(r["id"], r["pin_key"]) for r in store.page(self.c)["items"]], [(second, "b"), (first, "/")])
        self.assertEqual(store.page(self.c, "updated")["items"][0]["id"], first)
        self.assertFalse(self.c.execute("SELECT 1 FROM clips_fts WHERE clips_fts MATCH 'One'").fetchone())
        self.assertEqual(self.record("Updated note", 5), first)
        for body in ({"key": "b"}, {"key": "ab"}, {"previous": "One", "text": "Edit"},
                     {"previous": "Updated note", "text": "Two"}, {"previous": "Updated note", "text": "921062"}):
            with self.assertRaises(ValueError), self.c:
                store.manage_pin(self.c, first, body)
        self.c.execute("INSERT INTO clips_fts(clips_fts,rank) VALUES('integrity-check',1)")

    @unittest.skipUnless(sys.platform == "darwin" and os.getenv("GITHUB_ACTIONS"), "requires a Mac Vision session")
    def test_apple_vision_clipboard_text(self):
        from PIL import Image, ImageDraw, ImageFont
        from platform_macos import VisionOcr
        import io
        import clipocr
        image = Image.new("RGB", (1024, 256), "white")
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 64)
        ImageDraw.Draw(image).text((16, 64), "Capy lighthouse test", font=font, fill="black")
        data = io.BytesIO()
        image.save(data, "PNG")
        result = clipocr.recognize(data.getvalue(), lambda im: " ".join(r["text"] for r in VisionOcr().lines(im)))
        self.assertIn("lighthouse", result.lower())

    def test_local_image_index_is_grant_scoped_and_never_converts_the_clip(self):
        import io
        import clipocr
        from types import SimpleNamespace
        from PIL import Image
        store.initialize(self.c)
        data = io.BytesIO()
        Image.new("RGB", (10, 10), "white").save(data, "PNG")
        cid = self.record("Image", 1, kind="image", payload=data.getvalue())
        app = SimpleNamespace(db=self.connect, decrypt=bytes, ocr=lambda _: "Project lighthouse")
        grant = [True]
        def revoke(_):
            grant[0] = False
            return "Revoked recognition"
        with patch.object(app, "ocr", revoke):
            clipocr.fill(app, lambda: grant[0])
        self.assertFalse(store.page(self.c, "Revoked")["items"])
        clipocr.fill(app, lambda: True)
        self.assertEqual(self.record("Image", 2, kind="image", payload=data.getvalue()), cid)
        self.assertEqual(store.page(self.c, "LIGHTHOUSE")["items"][0]["image_text"], "Project lighthouse")
        self.assertEqual(store.entry(self.c, cid, bytes), ("image", "Image", data.getvalue()))
        self.assertFalse(self.c.execute("SELECT * FROM clips_fts WHERE clips_fts MATCH 'lighthouse'").fetchall())
        self.assertEqual(clipocr.recognize(data.getvalue(), lambda _: "Verification code 321450"), "")
        store.clear(self.c)
        self.assertFalse(store.page(self.c, "lighthouse")["items"])

    def test_legacy_migration_aliases_vectors_rewind_and_highwater(self):
        self.c.executescript("""CREATE TABLE clips(id INTEGER PRIMARY KEY,ts REAL,app TEXT,title TEXT,text TEXT,emb BLOB);
            CREATE INDEX clips_ts ON clips(ts);
            CREATE VIRTUAL TABLE clips_fts USING fts5(text,app,content='clips',content_rowid='id');
            CREATE TRIGGER clips_ai AFTER INSERT ON clips BEGIN
            INSERT INTO clips_fts(rowid,text,app) VALUES(new.id,new.text,new.app); END;""")
        self.c.executemany("INSERT INTO clips VALUES(?,?,?,?,?,?)", [
            (3, 10, "First", "T", "duplicate sample", b"old"), (4, 13, "Other", "T", "unique sample", b"keep"),
            (50, 20, "Last", "T", "duplicate sample", b"new")])
        self.c.commit()
        store.initialize(self.c)
        store.initialize(self.c)
        self.assertEqual([(r["id"], r["ts"]) for r in store.timeline(self.c)], [(3,10),(4,13),(50,20)])
        self.assertEqual([r["id"] for r in store.page(self.c)["items"]], [3,4])
        self.assertEqual(store.page(self.c,cid=50)["items"][0]["id"], 3)
        self.assertEqual(self.c.execute("SELECT emb FROM clips WHERE id=3").fetchone()[0], b"new")
        self.assertEqual(self.pin(3), "a")
        self.assertEqual(self.record("duplicate sample", 30, "Current"), 3)
        self.assertTrue(store.page(self.c,cid=50)["items"][0]["pinned"])
        self.assertEqual([r[0] for r in self.c.execute("SELECT rowid FROM clips_fts WHERE clips_fts MATCH 'current'")], [3])
        self.assertFalse(list(self.c.execute("SELECT rowid FROM clips_fts WHERE clips_fts MATCH 'last'")))
        self.assertEqual(len(store.timeline(self.c)), 4)
        with patch.object(store, "MAX_UNPINNED", 1):
            self.assertGreater(self.record("new sample A", 40), 50)
            self.record("new sample B", 41)
        self.assertEqual(len(store.page(self.c)["items"]), 3)  # original unique rows stay on their existing age policy
        self.assertEqual(store.expire(self.c, 35), 1)
        with self.c:
            self.c.execute("DELETE FROM clips WHERE id=3")
        self.assertEqual(store.page(self.c,cid=50)["items"], [])
        self.assertEqual(self.c.execute("SELECT count(*) FROM clip_aliases").fetchone()[0], 0)
        self.c.execute("INSERT INTO clips_fts(clips_fts,rank) VALUES('integrity-check',1)")

    def test_pin_letters_order_exhaustion_recopy_and_reopen(self):
        store.initialize(self.c)
        ids = [self.record(f"Demo {i}", i) for i in range(28)]
        keys = [self.pin(cid) for cid in ids[:27]]
        self.assertEqual(keys, list("abcdefghijklmnopqrstuvwxyz") + [None])
        self.assertEqual(self.pin(ids[0]), "a")
        self.assertEqual(self.record("Demo 3", 130), ids[3])
        with closing(self.connect()) as reopened:
            self.assertEqual([(r["id"], r["pin_key"]) for r in store.page(reopened)["items"][:27]], list(zip(ids,keys)))
        self.pin(ids[5], False)
        self.assertEqual(self.pin(ids[27]), "f")
        self.assertIsNone(store.page(self.c,cid=ids[26])["items"][0]["pin_key"])

    def test_search_literal_unicode_fuzzy_rank_paging(self):
        store.initialize(self.c)
        fuzzy = self.record("Quarterly Budget Review", 1)
        exact = self.record("QBR", 2)
        accented = self.record("Straße 100%_complete", 3, "Büro")
        self.assertEqual(store.page(self.c,"STRASSE")["items"][0]["id"], accented)
        self.assertEqual(len(store.page(self.c,"%_")["items"]), 1)
        self.assertFalse(store.page(self.c,"no-match")["items"])
        self.assertEqual(store.page(self.c,"büro")["items"][0]["id"], accented)
        self.assertTrue(store.page(self.c,"qbr",1)["more"])
        self.assertEqual(store.page(self.c,"qbr",1)["items"][0]["id"], exact)
        self.assertEqual(store.page(self.c,"qbr",1,1)["items"][0]["id"], fuzzy)
        self.assertFalse(store.page(self.c,"qbr",1,1)["more"])
        self.pin(fuzzy)
        self.assertEqual([r["id"] for r in store.page(self.c,"qbr")["items"]], [fuzzy,exact])

    def test_budgets_pin_retention_and_media_cleanup(self):
        store.initialize(self.c)
        with patch.object(store, "MAX_UNPINNED", 2), patch.object(store, "MAX_UNPINNED_BYTES", 2500):
            pinned = self.record("Image A",1,kind="image",payload=store.PNG+b"a"*1500)
            self.pin(pinned)
            expired = self.record("Image B",2,kind="image",payload=store.PNG+b"b"*1500)
            survivor = self.record("Image C",3,kind="image",payload=store.PNG+b"c"*1500)
            self.assertEqual(store.page(self.c,cid=expired)["items"], [])
            self.assertEqual(store.page(self.c,cid=pinned)["items"][0]["pin_key"], "a")
            self.assertEqual(self.c.execute("SELECT count(*) FROM clip_payloads").fetchone()[0], 2)
            self.assertEqual(store.expire(self.c, 4),1)
            self.assertIsNone(store.entry(self.c,survivor,bytes))
            self.assertIsNotNone(store.entry(self.c,pinned,bytes))

    def test_file_minimization_media_boundaries_and_rollback(self):
        store.initialize(self.c)
        paths = [r"C:\SyntheticPrivateParent\Fixture.txt", r"D:\Sample\Logo.png"]
        payload = json.dumps(paths).encode()
        protect = lambda b: bytes(v ^ 0x77 for v in b)
        cid = store.record(self.c,"files","\n".join(paths),payload,1,"Demo",paths[0],protect)
        self.record("Image",2,kind="image",payload=store.PNG+b"safe")
        self.record("RichDemo",3,kind="rich",payload=b"<b>RichDemo</b>")
        self.assertEqual(store.page(self.c,cid=cid)["items"][0]["text"], "Fixture.txt\nLogo.png")
        self.assertEqual(store.page(self.c,"SyntheticPrivateParent")["items"], [])
        self.assertFalse(self.c.execute("SELECT rowid FROM clips_fts WHERE clips_fts MATCH 'richdemo'").fetchall())
        self.assertFalse(self.c.execute("SELECT id FROM clips WHERE emb IS NULL AND kind='text'").fetchall())
        self.assertEqual(store.entry(self.c,cid,protect), ("files","\n".join(paths),payload))
        self.assertNotIn(b"SyntheticPrivateParent",self.path.read_bytes())
        def fail(data):
            raise OSError("synthetic encryption failure")
        with self.assertRaises(OSError):
            store.record(self.c,"image","Not saved",store.PNG+b"failed",4,"App",None,fail)
        self.assertEqual(len(store.page(self.c)["items"]),3)

    def test_concurrent_same_content_keeps_one_id_and_latest_source(self):
        store.initialize(self.c)
        def copy(i):
            with closing(self.connect()) as c:
                return store.record(c,"text","Common fixture",None,i,f"App{i}","T",bytes)
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(copy,range(16)))
        self.assertEqual(len(set(ids)),1)
        self.assertEqual(store.page(self.c)["items"][0]["app"], "App15")
