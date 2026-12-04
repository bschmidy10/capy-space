"""Run app entry points on disposable fixtures, selecting the candidate or normally staged bridge."""
from contextlib import closing
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]
import clipstore as store
import nativeclipboard
from PIL import Image


class Bridge(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, MYRECALL_ROOT=str(self.folder)))
        import myrecall
        self.mr = myrecall
        self.enterContext(patch.object(myrecall, "DB_PATH", self.folder / "fixture.db"))
        self.c = self.enterContext(closing(myrecall.db()))
        self.c.execute("PRAGMA journal_mode=WAL")
        store.initialize(self.c)

    def test_capture_handler_dpapi_reuse_and_digest(self):
        png = BytesIO()
        Image.new("RGB",(3,4),"teal").save(png,"PNG")
        image = png.getvalue()
        raw = json.dumps(["fictional/Archive/A.txt", "relative\\B.png"], indent=2).encode()
        api = nativeclipboard.installed()
        if api:
            dispatch = self.enterContext(patch.object(api, "_record", wraps=api._record))
        protect = self.enterContext(patch.object(self.mr, "encrypt", wraps=self.mr.encrypt))
        handler = self.mr.make_clip_handler({}, None, source=lambda kind: {"app":"Ink","title":"Sample title"})
        for _ in range(2):
            handler("Note sample")
            handler("Test pixels", "image", image)
            handler("Private label ignored", "files", raw)
        self.assertEqual(protect.call_count, 2)
        if api:
            self.assertEqual(dispatch.call_count, 6)
        rows = list(self.c.execute("SELECT id,kind,text,title,digest FROM clips ORDER BY id"))
        self.assertEqual(len(rows),3)
        for row, label, payload in zip(rows, ["Note sample","Test pixels","A.txt\nB.png"], [None,image,raw]):
            cid, kind, txt, title, digest = row
            self.assertEqual(txt, label)
            self.assertEqual(title, "Sample title" if kind == "text" else None)
            self.assertEqual(digest, store._python_digest(kind, label, payload))
            self.assertEqual(store.entry(self.c, cid, self.mr.decrypt)[2], payload)
            if payload:
                enc = self.c.execute("SELECT protected FROM clip_payloads WHERE id=?", (cid,)).fetchone()[0]
                self.assertNotIn(payload,enc)
                self.assertEqual(self.mr._python_dpapi(enc,False),payload)

    def test_legacy_file_presentation_raw_identity_and_bad_payload(self):
        paths = ["\\", "demo/Mar\u00e9e.TXT/", "relative", "C:\\demo\\\U0001f9ab.txt"]
        bodies = [json.dumps(paths).encode(), json.dumps(paths, ensure_ascii=False, indent=2).encode()]
        expected = "\nMar\u00e9e.TXT\nrelative\n\U0001f9ab.txt"
        for raw in bodies:
            cid = store.record(self.c,"files","source",raw,1,None,"ignored",bytes)
            row = self.c.execute("SELECT text,digest FROM clips WHERE id=?", (cid,)).fetchone()
            self.assertEqual(tuple(row), (expected, store._python_digest("files",expected,raw)))
        self.assertEqual(self.c.execute("SELECT count(*) FROM clips").fetchone()[0],2)
        for bad in (b"[]", b"null", b"[false]", b'["x\\u0000"]', b"\xff"):
            with self.assertRaises(ValueError):
                store.record(self.c,"files","test",bad,1,None,None,bytes)

    def test_injected_db_failure_and_retry(self):
        payload = store.PNG + b"synthetic"
        self.c.execute("CREATE TRIGGER fail_fixture BEFORE INSERT ON clip_payloads BEGIN SELECT raise(abort,'fixture'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture"):
            store.record(self.c,"image","Image",payload,1,"App",None,bytes)
        self.assertEqual(self.c.execute("SELECT count(*) FROM clips").fetchone()[0],0)
        self.assertFalse(self.c.in_transaction)
        self.c.execute("DROP TRIGGER fail_fixture")
        cid = store.record(self.c,"image","Image",payload,1,"App",None,bytes)
        self.assertEqual(store.entry(self.c,cid,bytes)[2],payload)

    def test_delete_alias_clear_and_erasure(self):
        marker = "opalpencilsample"
        cid = store.record(self.c,"text",marker,None,1,None,None,bytes)
        keep = store.record(self.c,"rich","Pinned",b"heldfixture",2,"Ink",None,bytes)
        with self.c:
            store.set_pin(self.c,keep,True)
            self.c.execute("INSERT INTO clip_aliases VALUES(42,?,1,NULL)", (cid,))
        self.c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        self.assertIn(marker.encode(),self.mr.DB_PATH.read_bytes())
        self.assertEqual(store.delete(self.c,42),1)
        self.assertEqual(store.delete(self.c,42),0)
        self.assertEqual(store.clear(self.c,keep_pinned=True),0)
        self.assertEqual(store.entry(self.c,keep,bytes)[2],b"heldfixture")
        self.assertEqual(store.clear(self.c),1)
        self.assertNotIn(marker.encode(), self.mr.DB_PATH.read_bytes())
        self.assertNotIn(b"heldfixture", self.mr.DB_PATH.read_bytes())
        self.assertEqual(Path(str(self.mr.DB_PATH)+"-wal").stat().st_size,0)
        self.assertEqual(self.c.execute("SELECT count(*) FROM clip_aliases").fetchone()[0],0)


def mutation_suite():
    # Reuse the authenticated Python HTTP fixture. Its clipboard publisher, model and DB are isolated.
    from test_clipboard_manager_routes import ClipboardManagerTests

    class ManagerMutations(unittest.TestCase):
        setUp = ClipboardManagerTests.setUp
        req = ClipboardManagerTests.request
        record = ClipboardManagerTests.record

        def test_revoked_before_commit_rolls_back_pin_delete_clear(self):
            cid=self.record("text","Fixture marker")
            with closing(self.mr_db()) as c, c:
                c.execute("INSERT INTO clip_aliases VALUES(77,?,5,'Old')",(cid,))
            for action,body,function in [("77/pin",{"pinned":True},"set_pin"),("77/delete",{},"delete"),
                                         ("clear",{"confirm":"DELETE"},"clear")]:
                self.grant=b"original"
                real=getattr(store,function)
                def rotate(*args,**kwargs):
                    value=real(*args,**kwargs)
                    self.grant=b"replacement"
                    return value
                with patch.object(store,function,side_effect=rotate) as attempted:
                    self.assertEqual(self.req("POST","clips/"+action,body)[0],423)
                    attempted.assert_called_once()
                with closing(self.mr_db()) as c:
                    self.assertEqual(tuple(c.execute("SELECT id,pinned FROM clips").fetchone()),(cid,0))
                    self.assertEqual(store.canonical_id(c,77),cid)
                    self.assertEqual(c.execute("SELECT rowid FROM clips_fts WHERE clips_fts MATCH 'marker'").fetchone()[0],cid)

        @staticmethod
        def mr_db():
            import myrecall
            return myrecall.db()

        def test_http_wal_reader_survives_until_next_authorized_write(self):
            import myrecall
            marker="mosslettersfixture"
            gone=self.record("text",marker)
            held=self.record("text","Held fixture")
            with closing(self.mr_db()) as c:
                c.execute("PRAGMA journal_mode=WAL").fetchone()
                c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            with closing(self.mr_db()) as reader:
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT text FROM clips WHERE id=?",(gone,)).fetchone()[0],marker)
                self.assertEqual(self.req("POST",f"clips/{gone}/delete",{})[:2],(200,{"ok":True}))
                self.assertEqual(reader.execute("SELECT text FROM clips WHERE id=?",(gone,)).fetchone()[0],marker)
                with closing(self.mr_db()) as c:
                    self.assertIsNone(c.execute("SELECT id FROM clips WHERE id=?",(gone,)).fetchone())
            self.assertEqual(self.req("POST",f"clips/{held}/pin",{"pinned":True})[0],200)
            self.assertNotIn(marker.encode(),myrecall.DB_PATH.read_bytes())
            wal=Path(str(myrecall.DB_PATH)+"-wal")
            self.assertFalse(wal.exists() and wal.stat().st_size)

        def test_reject_ambiguous_and_empty_commands(self):
            import http.client
            cid=self.record("text","Amber sample")
            for suffix,body in [("clear",b'{"confirm":"NO","confirm":"DELETE"}'),("clear",b'["DELETE"]'),
                                (f"{cid}/delete",b""),(f"{cid}/pin",b'{"pinned":false,"pinned":true}'),
                                (f"{cid}/delete?q=unexpected",b"{}")]:
                with closing(http.client.HTTPConnection(*self.addr,timeout=3)) as conn:
                    conn.request("POST","/api/clips/"+suffix,body,headers=self.headers)
                    response=conn.getresponse()
                    self.assertEqual(response.status,400)
                    response.read()
            with closing(self.mr_db()) as c:
                self.assertEqual(tuple(c.execute("SELECT id,pinned FROM clips").fetchone()),(cid,0))

    return unittest.defaultTestLoader.loadTestsFromTestCase(ManagerMutations)


if __name__ == "__main__":
    if sys.argv[1:] not in (["candidate"], ["staged"], ["python"]):
        raise SystemExit("Select candidate, staged or python")
    if sys.argv[1] == "python":
        nativeclipboard.installed = lambda: None
    if sys.argv[1] == "candidate":
        nativeclipboard._DLL = (ROOT / "native/target/release/capy_clipboard.dll").resolve(strict=True)
        assert nativeclipboard.installed() is not None
    print("Clipboard backend:", "DLL" if nativeclipboard.installed() else "Python", flush=True)
    with tempfile.TemporaryDirectory() as name, patch.dict(os.environ, MYRECALL_ROOT=name):
        cases = unittest.defaultTestLoader.loadTestsFromNames([
            "__main__.Bridge","test_clipstore","test_clipstore_erasure",
            "test_clipboard_manager_routes.ClipboardManagerTests.test_listing_pins_clear_modes_and_invalid_bodies",
            "test_clipboard_manager_routes.ClipboardManagerTests.test_migrated_aliases_resolve_for_manager_copy_actions_pin_and_delete",
            "test_clipboard_manager_routes.ClipboardManagerTests.test_png_files_copy_native_attestation_and_model_isolation"])
        cases.addTests(mutation_suite())
        raise SystemExit(not unittest.TextTestRunner(verbosity=1).run(cases).wasSuccessful())
