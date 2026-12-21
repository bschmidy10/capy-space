from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"app"))
import clipstore
import library_transfer as moves
import snippet_sync as sync
import snippets


class Exchange(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "Shared"
        self.folder.mkdir()

    def test_csv_quoted_and_safe(self):
        csv = '\ufeffabbreviation,snippet,label\r\n;hello,"Hello,\n{tab} %cursor%",Greeting\r\n;old,Ignored,Title'
        rows, skipped = moves.csv_snippets(csv, {";old"})
        self.assertEqual(skipped, 1)
        self.assertFalse(rows[0]["enabled"])
        self.assertEqual(snippets.render(rows[0]["body"])["text"], "Hello,\n{tab} ")

    def test_maccy_readonly_pins_and_rollback(self):
        file = self.root / "Storage.sqlite"
        source = sqlite3.connect(file)
        source.executescript("""
        CREATE TABLE ZHISTORYITEM(Z_PK INTEGER,ZPIN TEXT,ZAPPLICATION TEXT,ZLASTCOPIEDAT REAL);
        CREATE TABLE ZHISTORYITEMCONTENT(ZITEM INTEGER,ZTYPE TEXT,ZVALUE BLOB);
        INSERT INTO ZHISTORYITEM VALUES(1,'r','Demo',810000000),(2,NULL,'Vault',810000001),(3,NULL,'Demo',810000002);
        INSERT INTO ZHISTORYITEMCONTENT VALUES(1,'public.utf8-plain-text',CAST('First' AS BLOB)),
        (2,'public.utf8-plain-text',CAST('Ignored' AS BLOB)),(3,'public.utf8-plain-text',CAST('Second' AS BLOB));
        """)
        source.close()
        before = file.read_bytes()
        rows, skipped = moves.maccy(str(file), {}, False, lambda cfg, fg, clip: fg["app"]=="Vault")
        self.assertEqual((len(rows),skipped), (2,1))
        self.assertEqual(before, file.read_bytes())
        db = sqlite3.connect(self.root/"test.db")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        clipstore.initialize(db)
        with self.assertRaises(PermissionError):
            moves.add_clips(db, rows, Mock(side_effect=[None,PermissionError]), bytes)
        self.assertEqual(clipstore.page(db)["items"], [])
        self.assertEqual(moves.add_clips(db, rows, lambda: None, bytes), 2)
        self.assertEqual(moves.add_clips(db, rows, lambda: None, bytes), 0)
        self.assertTrue(clipstore.page(db)["items"][0]["pinned"])

    def test_explicit_team_totals_and_groups(self):
        from unittest.mock import patch
        policy = self.enterContext(patch.object(sync.shieldpolicy, "_state", return_value=(False, "fixture")))
        publisher, reader = self.root / "a", self.root / "b"
        publisher.mkdir()
        reader.mkdir()
        a, b = [dict(DATA=home, encrypt=bytes, decrypt=bytes, grant_id=lambda: b"ok") for home in (publisher, reader)]
        left, right = snippets.Store(publisher), snippets.Store(reader)
        options = dict(action="connect", folder=str(self.folder), phrase="shared test passphrase",
                       selected=[], groups=["Service"], mode="publish")
        group = {"name":"Service", "prefix":"/"}
        left.save(dict(trigger="job", body="Private template text", group=group))
        left.save(dict(trigger="private", body="Never share this"))
        self.assertEqual(sync.handle(a, left, options)["published"], 1)
        left.save(dict(trigger="quote", body="{optional:Tax}Tax{end}", group=group))
        self.assertEqual(sync.handle(a, left, {"action":"sync"})["published"], 1)
        self.assertEqual(sync.handle(b, right, dict(options, mode="receive"))["received"], 2)
        self.assertFalse(any(s["enabled"] for s in right.load()["snippets"] if s["trigger"] in ("job","quote")))
        self.assertNotIn("private", [s["trigger"] for s in right.load()["snippets"]])
        left.note_use("job", 23)
        left.note_use("private", 500)
        path = self.folder/"Capy-Usage.capy"
        self.assertFalse(path.exists())
        self.assertEqual(sync.handle(a, left, {"action":"totals"})["devices"], 0)
        self.assertFalse(path.exists())
        report = sync.handle(a, left, {"action":"share-totals"})
        self.assertEqual(report, dict(devices=1, shared=True, expansions=1, characters=20))
        self.assertNotIn(b"Service", path.read_bytes())
        self.assertNotIn(b"Private template text", path.read_bytes())
        self.assertEqual(sync.handle(a, left, {"action":"share-totals"}), report)
        self.assertEqual(sync.handle(b, right, {"action":"totals"}), dict(report, shared=False))
        with self.assertRaises(ValueError):
            sync.handle(b, right, {"action":"share-totals"})
        before = path.read_bytes()
        with self.assertRaises(PermissionError):
            sync.handle(dict(a, grant_id=lambda:None), left, {"action":"remove-totals"})
        self.assertEqual(path.read_bytes(), before)
        policy.return_value = (True, "locked")
        with self.assertRaises(PermissionError):
            sync.handle(a, left, {"action":"share-totals"})
        self.assertEqual(path.read_bytes(), before)
        policy.return_value = (False, "fixture")
        self.assertEqual(sync.handle(a, left, {"action":"remove-totals"})["devices"], 0)
        with self.assertRaises(ValueError):
            sync.handle(a, left, dict(options, groups=["unknown"]))
        path.write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            sync.handle(a, left, {"action":"share-totals"})
        self.assertEqual(path.read_bytes(), b"invalid")

    def test_two_profiles_and_conflicts(self):
        def setup(name):
            home = self.root / name
            home.mkdir()
            ctx = dict(DATA=home, encrypt=bytes, decrypt=bytes, grant_id=lambda: b"ok")
            return ctx, snippets.Store(home)
        a, left = setup("first")
        b, right = setup("second")
        secret = "example library test"
        options = dict(folder=str(self.folder), mode="both", phrase=secret, selected=[])
        local = left.save({"trigger":";test","body":"First body"})
        sync.configure(a,left,dict(options,selected=[local["id"]]),lambda:None)
        file = self.folder / "Capy-Snippets.capy"
        self.assertNotIn(b"First body",file.read_bytes())
        with self.assertRaises(ValueError):
            sync.configure(b,right,dict(options,phrase="not my password"),lambda:None)
        self.assertEqual(sync.configure(b,right,options,lambda:None)["received"],1)
        self.assertIsNone(right.find(";test"))
        self.assertIsNone(right.find(";test",{}))
        peer = next(x for x in right.load()["snippets"] if x["trigger"]==";test")
        right.save(dict(peer,body="From second"))
        sync.exchange(b,right,sync.read_config(b),lambda:None)
        left.save(dict(local,body="From first"))
        self.assertEqual(sync.exchange(a,left,sync.read_config(a),lambda:None)["conflicts"],1)
        self.assertEqual(left.find(";test")["body"],"From first")
        self.assertEqual(sync.decode(file.read_bytes(),secret)[";test"]["body"],"From second")
        sync.handle(a,left,{"action":"disconnect"})
        self.assertFalse(sync.config_path(a).exists())
        self.assertTrue(file.exists())
