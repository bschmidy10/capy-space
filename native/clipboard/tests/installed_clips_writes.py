"""Explicit POSTs against a copied release hub in a disposable installation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import http.client
import json
from pathlib import Path
import sqlite3
import sys
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parent))
import installed_clips_http as h


class Writes(unittest.TestCase):
    setUp=h.InstalledClipboard.setUp
    serve=h.InstalledClipboard.serve
    req=h.InstalledClipboard.req

    def post(self,suffix,body,headers=None):
        auth={"X-MyRecall-Token":self.token,"X-MyRecall":"1","Content-Type":"application/json"}
        data = body if isinstance(body,bytes) else json.dumps(body).encode("utf-8")
        with closing(http.client.HTTPConnection("127.0.0.1",self.port,timeout=7)) as c:
            c.request("POST","/api/clips/"+suffix,data,auth if headers is None else headers)
            r=c.getresponse()
            raw=r.read()
            return r.status,json.loads(raw) if r.getheader("Content-Type","").startswith("application/json") else raw,r.getheader("X-Capy-Clipboard-Cleanup")

    def test_migrated_ids_pins_confirmations_and_compat_erasure(self):
        with closing(sqlite3.connect(":memory:")) as legacy:
            legacy.execute("CREATE TABLE clips(id INTEGER PRIMARY KEY,ts REAL,app TEXT,title TEXT,text TEXT,emb BLOB)")
            legacy.executemany("INSERT INTO clips VALUES(?,?,?,NULL,?,?)",[
                (4,1,"First","coppernotefixture",b"first vector"),
                (105,2,"Latest","coppernotefixture",b"latest vector"),
                (17,3,"A","sprucemarkerfixture",None)])
            legacy.commit()
            h.clipstore.initialize(legacy)
            legacy.backup(self.c)
        with self.c:
            self.c.execute("CREATE TABLE unrelated(value TEXT)")
            self.c.execute("INSERT INTO unrelated VALUES('preserve fixture')")
            self.c.execute("INSERT INTO clips_fts(clips_fts,rank) VALUES('secure-delete',0)")
        dbpath = self.root/"data"/"myrecall.db"
        self.assertIn(b"sprucemarkerfixture",dbpath.read_bytes())
        with self.serve():
            p=self.post("105/pin",{"pinned":True})
            self.assertEqual(p[:2],(200,{"ok":True,"pinned":True,"pin_key":"a"}))
            self.assertEqual(self.post("4/pin",{"pinned":True})[:2],p[:2])
            self.assertEqual(self.post("clear",{"confirm":"DELETE","keep_pinned":True})[:2],(200,{"deleted":1}))
            self.assertNotIn(b"sprucemarkerfixture",dbpath.read_bytes())
            row=self.c.execute("SELECT id,pinned,pin_order,emb FROM clips").fetchone()
            self.assertEqual(tuple(row),(4,1,1,b"latest vector"))
            self.assertEqual(self.post("105/pin",{"pinned":False})[:2],(200,{"ok":True,"pinned":False,"pin_key":None}))
            self.assertEqual(self.post("105/delete",{})[:2],(200,{"ok":True}))
            self.assertEqual(self.post("105/delete",{})[0],404)
            self.assertEqual(self.c.execute("SELECT count(*) FROM clip_aliases").fetchone()[0],0)
            self.assertNotIn(b"coppernotefixture",dbpath.read_bytes())
            self.assertNotIn(b"latest vector",dbpath.read_bytes())
            self.assertEqual(self.c.execute("SELECT value FROM unrelated").fetchone()[0],"preserve fixture")
            self.c.execute("INSERT INTO clips_fts(clips_fts,rank) VALUES('integrity-check',1)")

    def test_pin_alphabet_exhaustion_stable_order_and_unpin_retention(self):
        with self.c:
            for i in range(25):
                label=f"Held fixture {i}"
                row=self.c.execute("INSERT INTO clips(ts,text,kind,digest,lookup) VALUES(3,?,'text',?,?)",
                                   (label,h.clipstore._python_digest("text",label),label)).lastrowid
                h.clipstore.set_pin(self.c,row,True)
            self.c.executemany("INSERT INTO clips(ts,text,kind,digest,lookup) VALUES(10,?,'text',?,?)",
                            ((s,h.clipstore._python_digest("text",s),s) for s in (f"Recent {n}" for n in range(1000))))
        with self.serve():
            # The original fixture already held the first key. The twenty-seventh pin still succeeds.
            self.assertEqual(self.post("101/pin",{"pinned":True})[:2],(200,{"ok":True,"pinned":True,"pin_key":None}))
            self.assertEqual(self.post("101/pin",{"pinned":True})[:2],(200,{"ok":True,"pinned":True,"pin_key":None}))
            self.assertEqual(self.c.execute("SELECT pin_order FROM clips WHERE id=?",(self.first,)).fetchone()[0],27)
            self.assertEqual(self.post("101/pin",{"pinned":False})[0],200)
            self.assertIsNone(self.c.execute("SELECT id FROM clips WHERE id=?",(self.first,)).fetchone())
            self.assertEqual(self.c.execute("SELECT count(*) FROM clips WHERE pinned=0").fetchone()[0],1000)
            self.assertEqual(self.c.execute("SELECT count(*) FROM clips WHERE pinned=1").fetchone()[0],26)
            self.assertEqual(self.c.execute("SELECT count(*) FROM clip_payloads").fetchone()[0],0)

    def test_partial_cleanup_schema_denies_mutation(self):
        self.c.execute("DROP TRIGGER clip_payload_delete")
        with self.serve():
            self.assertEqual(self.post("102/delete",{})[0],503)
            self.assertEqual(self.req("/api/clips/102/image")[:2],(200,self.png))

    def test_invalid_requests_and_authority_leave_every_row(self):
        n=self.c.execute("SELECT count(*) FROM clips").fetchone()[0]
        with self.serve():
            for suffix,body in [
                ("clear",{}),("clear",{"confirm":"delete"}),("clear",{"confirm":"DELETE","keep_pinned":1}),
                ("clear",b'{"confirm":"no","confirm":"DELETE"}'),("clear",{"confirm":"DELETE","extra":1}),
                ("101/delete",{"id":self.first}),("101/delete",b""),("101/delete?force=1",{}),
                ("101/pin",{"pinned":"false"}),("101/pin",b'{"pinned":false,"pinned":true}'),
                ("0/pin",{"pinned":True}),("9223372036854775808/delete",{})]:
                self.assertEqual(self.post(suffix,body)[0],400,(suffix,body))
            for hdr in [{},{"X-MyRecall-Token":self.token},{"X-MyRecall-Token":self.token,"X-MyRecall":"1","Origin":"https://fixture.invalid"}]:
                self.assertEqual(self.post("clear",{"confirm":"DELETE"},hdr)[0],403)
            self.assertNotEqual(self.req("/api/clips/101/delete")[0],200)
            self.assertEqual(self.post("clear",b" "*4097)[0],413)
            self.assertEqual(self.c.execute("SELECT count(*) FROM clips").fetchone()[0],n)
            self.assertEqual(self.post("clear",{"confirm":"DELETE"})[:2],(200,{"deleted":n}))
            self.assertEqual(self.c.execute("SELECT count(*) FROM clip_payloads").fetchone()[0],0)
            self.assertEqual(self.c.execute("SELECT count(*) FROM clip_aliases").fetchone()[0],0)

    def test_wal_reader_defers_cleanup_and_retry_scrubs(self):
        path=self.root/"data"/"myrecall.db"
        self.assertEqual(self.c.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
        self.c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        with self.serve():
            with closing(sqlite3.connect(path)) as old:
                old.execute("BEGIN")
                self.assertEqual(old.execute("SELECT text FROM clips WHERE id=?",(self.first,)).fetchone()[0],self.prefix)
                status,reply,cleanup=self.post("101/delete",{})
                self.assertEqual((status,reply,cleanup),(200,{"ok":True},"deferred"))
                self.assertIsNone(self.c.execute("SELECT id FROM clips WHERE id=?",(self.first,)).fetchone())
                self.assertEqual(old.execute("SELECT text FROM clips WHERE id=?",(self.first,)).fetchone()[0],self.prefix)
            # Repeat a pin already applied. Its authorized commit services the deferred checkpoint.
            self.assertEqual(self.post(f"{self.second}/pin",{"pinned":True})[0],200)
            self.assertEqual(Path(str(path)+"-wal").stat().st_size,0)
            self.assertNotIn(self.prefix.encode(),path.read_bytes())
            self.c.execute("INSERT INTO clips_fts(clips_fts,rank) VALUES('integrity-check',1)")

    def test_locked_and_fenced_wait_never_commit(self):
        with self.serve(locked=True):
            if json.loads(self.req("/api/lock/status")[1])["locked"]:
                for op,body in [("101/pin",{"pinned":True}),("101/delete",{}),("clear",{"confirm":"DELETE"})]:
                    self.assertEqual(self.post(op,body)[0],423)
        with self.serve(), ThreadPoolExecutor(2) as pool:
            self.c.execute("BEGIN IMMEDIATE")
            try:
                a=pool.submit(self.post,"101/delete",{})
                b=pool.submit(self.post,"101/delete",{})
                deadline=time.monotonic()+1.8
                while not (a.done() or b.done()) and time.monotonic()<deadline: time.sleep(.005)
                self.assertTrue(a.done() or b.done())
                busy,pending=(a,b) if a.done() else (b,a)
                self.assertEqual(busy.result()[0],429)
                self.assertFalse(pending.done())
                self.assertEqual(self.req("/api/shutdown",post=True)[0],200)
            finally:
                self.c.rollback()
            self.assertEqual(pending.result()[0],423)
        self.assertEqual(h.clipstore.canonical_id(self.c,101),self.first)
        self.assertEqual(self.c.execute("SELECT text FROM clips WHERE id=?",(self.first,)).fetchone()[0],self.prefix)


if __name__=="__main__":
    unittest.main(verbosity=2)
