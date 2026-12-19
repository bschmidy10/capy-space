"""Qualification against an explicit build DLL using generated history, pixels, and grants."""
from contextlib import closing
from email.message import Message
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "app"))
import history


class HistoryInterop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        profile = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="capy-history-env-"))
        cls.enterClassContext(patch.dict(os.environ, MYRECALL_ROOT=profile, LOCALAPPDATA=profile,
                                         APPDATA=profile, USERPROFILE=profile))
        import myrecall
        cls.mr = myrecall

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="capy-history-db-")))
        self.frames = self.root / "frames"
        self.frames.mkdir()
        self.enterContext(patch.object(self.mr, "DB_PATH", self.root / "fixture.db"))
        self.enterContext(patch.object(self.mr, "FRAMES", self.frames))
        self.enterContext(patch.object(self.mr, "VEC", self.mr.VectorCache()))
        self.enterContext(patch.object(history, "_installed", return_value=BACKEND))
        self.db = self.enterContext(closing(self.mr.db()))
        self.db.executescript(self.mr.SCHEMA)
        self.embedder = Mock()
        unit = self.mr.np.zeros(768, dtype=self.mr.np.float32)
        unit[0] = 1
        self.embedder.embed.return_value = [unit]
        zero = bytes(3072)
        self.db.executemany("INSERT INTO frames VALUES(?,?,?,?,?,?,?,?,?)", [
            (4,123.187,"Fixture.exe","Violet desk","day/violet",16,12,"Café queue A-13. Blue canoe.",unit.tobytes()),
            (5,123.187,"Sketch","Canoe","day/orange",16,12,"Blue queue A-31.",zero),
            (6,124.835,None,"Old import","legacy",None,None,None,None),
            (7,124.95,"Viewer",None,"short",3,2,"Violet only",b"older vector"),
            (8,125.25,"Viewer","Other","meaning",3,2,"Different page",unit.tobytes()),
        ])
        self.db.commit()
        self.gen = [b"fixture grant"]

    def handler(self, path, *, body=None, token="fixture"):
        utilities = {"grant_id": lambda: self.gen[0], "unlocked": lambda: self.gen[0] is not None}
        with patch.object(self.mr, "utility_context", return_value=utilities):
            handler = self.mr.make_handler({"lock_with_hello": False}, None, self.embedder, "fixture", threading.Event())
        h = object.__new__(handler)
        h.path, h.headers = path, Message()
        h.headers["Host"] = "127.0.0.1"
        h.headers["X-MyRecall-Token"] = token
        h.headers["X-MyRecall"] = "1"
        raw = json.dumps(body).encode() if body else b""
        h.headers["Content-Type"] = "application/json"
        h.headers["Content-Length"] = str(len(raw))
        h.rfile, h.wfile = BytesIO(raw), BytesIO()
        h.send_response, h.send_header, h.end_headers = Mock(), Mock(), Mock()
        with patch.object(self.mr.LOCK, "locked", side_effect=lambda _: self.gen[0] is None):
            (h.do_POST if body is not None else h.do_GET)()
        return h.send_response.call_args.args[0], h.wfile.getvalue()

    def test_routes_paging_precision_and_nullable_old_rows(self):
        traced = []
        self.db.set_trace_callback(traced.append)
        first = history.timeline(self.db, 124.0, 1)
        self.assertEqual(first, [{"id":5,"ts":123.187,"app":"Sketch","title":"Canoe"}])
        self.assertFalse(traced, "unexpected Python SQL on a registered History file")
        status, raw = self.handler("/api/timeline?before=123.187&before_id=5&limit=1")
        self.assertEqual((status, json.loads(raw)[0]["id"]), (200,4))
        self.assertEqual(json.loads(self.handler("/api/timeline?before=123.187")[1]), [])
        self.assertEqual(self.handler("/api/timeline?before=nan")[0], 400)
        self.assertEqual(json.loads(self.handler("/api/timeline?limit=-1")[1]), [])
        detail = json.loads(self.handler("/api/frame/6")[1])
        self.assertEqual((detail["text"], detail["width"], detail["prev"],detail["next"]), (None,None,5,7))
        self.assertEqual(self.handler("/api/frame/100")[0], 404)
        self.assertEqual(history.rows(self.db, "stats")[0], [5,123.187,125.25,1])
        self.assertEqual(history.rows(self.db,"last_before",125)[0][0],124.95)
        self.assertEqual([r[2] for r in history.rows(self.db,"day",124,125)], [124.835,124.95])
        self.assertEqual([r[2] for r in history.rows(self.db,"time_spent",124,125)], [124.835,124.95])
        with patch.object(self.mr.clipstore,"timeline",return_value=[]), patch.object(self.mr.meetings,"all_meetings",return_value=[]):
            self.assertEqual(json.loads(self.handler("/api/rewind")[1])["frames"][:2],
                             [[4,123.187,"Fixture.exe"],[5,123.187,"Sketch"]])

    def test_search_matches_legacy_snippets_scores_and_embedding_bytes(self):
        for q, since in [("blue canoe",None),("cafe",None),("violet",124.0),('café -"A-31"',None),("meaningless",None)]:
            with self.subTest(q=q), patch.object(self.mr,"VEC",self.mr.VectorCache()):
                actual = self.mr.search(self.db,self.embedder,q,since=since)
                with patch.object(history,"_installed",return_value=None), patch.object(self.mr,"VEC",self.mr.VectorCache()):
                    self.assertEqual(actual,self.mr.search(self.db,self.embedder,q,since=since))
        matches = json.loads(self.handler("/api/search?q=caf%C3%A9")[1])
        self.assertEqual((matches[0]["id"],matches[0]["match"],matches[0]["score"]), (4,"both",0.03333))
        self.assertIn("[[Café]]",matches[0]["snippet"])
        self.assertEqual([r["id"] for r in matches if r["match"]=="meaning"],[8])
        ids, packed = history.vectors(self.db, 768)
        self.assertEqual(ids,[4,5,8])
        self.assertEqual(bytes(packed),b"".join(r[0] for r in self.db.execute(
            "SELECT emb FROM frames WHERE id IN(4,5,8) ORDER BY id")))
        with patch.object(self.embedder,"embed",side_effect=RuntimeError("fixture offline")):
            self.assertEqual(self.mr.search(self.db,self.embedder,"violet",since=124)[0]["id"],7)

    def test_repeatable_wal_cursor_and_caller_transaction(self):
        self.db.executemany("INSERT INTO frames(id,ts,app) VALUES(?,?,?)",
                            ((i,i,"fixture") for i in range(20,350)))
        self.db.commit()
        received = []
        def collect(rows, _):
            if not received:
                with closing(self.mr.db()) as writer, writer:
                    writer.execute("INSERT INTO frames(id,ts) VALUES(1000,1000)")
            received.extend(r[0] for r in rows)
        history._batches(self.db,"rewind",(),collect)
        self.assertNotIn(1000,received)
        self.assertEqual(history.rows(self.db,"rewind")[-1][0],1000)
        self.db.execute("BEGIN")
        self.db.execute("UPDATE frames SET text='uncommitted' WHERE id=4")
        with patch.object(BACKEND,"batches",side_effect=AssertionError("opened a second snapshot")):
            self.assertEqual(history.selected(self.db,4)[2],"uncommitted")
        self.db.rollback()
        self.assertTrue(history.selected(self.db,4)[2].startswith("Café"))

    def test_revocation_during_batch_and_embedding_blocks_delivery(self):
        self.db.executemany("INSERT INTO frames(id,ts) VALUES(?,?)",((i,i) for i in range(100,400)))
        self.db.commit()
        batches = []
        def revoke(rows, _):
            batches.append(len(rows))
            self.gen[0] = b"new grant"
        with history.grant(lambda:self.gen[0]), self.assertRaises(history.Locked):
            history._batches(self.db,"rewind",(),revoke)
        self.assertEqual(batches,[128])
        def revoked_embed(_):
            self.gen[0] = b"replacement"
            return [self.mr.np.zeros(768,dtype=self.mr.np.float32)]
        self.embedder.embed.side_effect = revoked_embed
        status, raw = self.handler("/api/search?q=canoe")
        self.assertEqual(status,423)
        self.assertNotIn(b"canoe",raw)
        with patch.object(self.mr,"db",side_effect=AssertionError("opened protected history")):
            self.gen[0] = None
            self.assertEqual(self.handler("/api/timeline")[0],423)
            self.assertEqual(self.handler("/api/frame/4",token="unknown")[0],403)

    def test_selected_pixels_dpapi_and_identity_rechecked(self):
        from PIL import Image
        pixel = BytesIO()
        Image.new("RGB",(16,12),"violet").save(pixel,format="WEBP",lossless=True)
        raw = pixel.getvalue()
        target = self.frames / "day"
        target.mkdir()
        protected = self.mr.encrypt(raw)
        for name in ("violet.bin","violet_t.bin"):
            (target / name).write_bytes(protected)
        self.assertEqual(self.handler("/img/4_t?captured_at=123.187"),(200,raw))
        with patch.object(self.mr,"decrypt",side_effect=AssertionError("stale image opened")):
            self.assertEqual(self.handler("/img/4?captured_at=123.1")[0],409)
        body = {"question":"What color is the shape?","captured_at":123.187}
        def answer(*args,**kwargs):
            return '{"source":"visual","quote":"","answer":"Violet."}'
        with patch.object(self.mr.trustedlocal,"chat",side_effect=answer):
            status, reply = self.handler("/api/frame/4/question",body=body)
            self.assertEqual((status,json.loads(reply)["source"]), (200,"visual"))
        def replace(_):
            self.db.execute("UPDATE frames SET path='replaced' WHERE id=4")
            self.db.commit()
            return raw
        with patch.object(self.mr,"decrypt",side_effect=replace):
            self.assertEqual(self.handler("/img/4?captured_at=123.187"),(409,b""))
        self.db.execute("UPDATE frames SET path='../other' WHERE id=4")
        self.db.commit()
        with patch.object(self.mr,"decrypt",side_effect=AssertionError("outside raster opened")):
            self.assertEqual(self.handler("/img/4")[0],409)

    def test_dimension_tracks_query_model_and_excludes_only_incompatible_rows(self):
        np = self.mr.np
        self.embedder.cfg = {"embed_model": "fixture-model-A"}
        marker = self.root / "embed_model.txt"
        marker.write_text("fixture-model-A", encoding="utf-8")
        for fid, width in ((30,384), (31,1024), (32,1536), (33,3)):
            vec = np.zeros(width,dtype=np.float32)
            vec[0] = 1.0
            self.db.execute("INSERT INTO frames(id,ts,text,emb) VALUES(?,1,'width fixture',?)", (fid,vec.tobytes()))
        self.db.commit()
        self.mr.VEC.invalidate()
        for fid, width in ((31,1024),(30,384),(32,1536),(33,3),(31,1024)):
            with self.subTest(width=width):
                qv = np.zeros(width,dtype=np.float32)
                qv[0] = 1.0
                self.embedder.embed.return_value = [qv]
                result = self.mr.search(self.db,self.embedder,"unmentioned")
                self.assertEqual([(r["id"],r["match"]) for r in result], [(fid,"meaning")])
                with patch.object(history,"_installed",return_value=None),patch.object(self.mr,"VEC",self.mr.VectorCache()):
                    self.assertEqual(self.mr.search(self.db,self.embedder,"unmentioned"),result)
        self.embedder.cfg["embed_model"] = "fixture-model-B"
        self.embedder.embed.reset_mock()
        self.assertEqual(self.mr.search(self.db,self.embedder,"unmentioned"),[])
        self.embedder.embed.assert_not_called()
        self.assertEqual(self.mr.search(self.db,self.embedder,"cafe")[0]["match"],"keyword")
        marker.unlink()
        self.embedder.cfg["embed_model"] = "models/nomic-embed-text-v1.5.Q4_K_M.gguf"
        self.assertEqual(self.mr.search(self.db,self.embedder,"unmentioned")[0]["id"],31)

    def test_in_memory_temporary_uri_plain_and_explicit_transaction_fallback(self):
        shared = "file:capy-history-fixture?mode=memory&cache=shared"
        connections = [
            sqlite3.connect(":memory:",factory=history.Connection),
            sqlite3.connect("",factory=history.Connection),
            sqlite3.connect(shared,uri=True,factory=history.Connection),
            sqlite3.connect(":memory:"),
            sqlite3.connect(self.root / "ordinary.db"),
        ]
        for c in connections:
            self.addCleanup(c.close)
        with patch.object(BACKEND,"batches",side_effect=AssertionError("reopened caller's SQLite state")):
            for c in connections:
                c.execute("CREATE TABLE frames(id INTEGER PRIMARY KEY, ts, path, text)")
                c.execute("INSERT INTO frames VALUES(4,4.25,'local','fixture')")
                c.commit()
                with history.grant(lambda: b"protection-disabled"):
                    self.assertEqual(history.selected(c,4), (4.25,"local","fixture"))
                for supply in (lambda:None,lambda:"",Mock(side_effect=OSError("revoked"))):
                    with self.assertRaises(history.Locked),history.grant(supply):
                        history.selected(c,4)
            self.db.set_authorizer(lambda op,*_: sqlite3.SQLITE_DENY if op==sqlite3.SQLITE_READ else sqlite3.SQLITE_OK)
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    history.selected(self.db,4)
            finally:
                self.db.set_authorizer(None)
        with patch.object(history,"_installed",return_value=None):
            self.assertEqual(history.selected(self.db,4)[0],123.187)
        with patch.object(BACKEND,"batches",side_effect=sqlite3.DatabaseError("fixture native read failed")):
            with self.assertRaisesRegex(sqlite3.DatabaseError,"native read failed"):
                history.selected(self.db,4)
        with patch.object(self.mr,"ensure_llm",side_effect=AssertionError("model started")):
            body = {"q":"queue"}
            self.gen[0] = None
            with patch.object(self.mr,"db",side_effect=AssertionError("opened locked History")):
                self.assertEqual(self.handler("/api/ask",body=body)[0],423)

    def test_legacy_response_fences_unwritten_bytes_and_quick_recall(self):
        written = []
        class Sink:
            def write(inner, data):
                written.append(len(data))
                self.gen[0] = b"new-grant"
        with history.grant(lambda:self.gen[0]):
            self.assertFalse(history.write_body(Sink(), bytes(140000)))
        self.assertEqual(written,[65536])
        def stale(*_):
            self.gen[0] = b"replaced-again"
            return {"answer":"private-fixture-answer"}
        with patch.object(self.mr,"quick_route",return_value="recall"),patch.object(self.mr,"ask",side_effect=stale):
            status, raw = self.handler("/api/quick",body={"q":"What did I see yesterday?"})
        self.assertEqual(status,200)
        self.assertNotIn(b"private-fixture-answer",raw)

    def test_and_hits_fill_before_or_terms_and_unchanged_keyword_only_rows(self):
        self.db.executemany("INSERT INTO frames(id,ts,text) VALUES(?,?,?)",
                            ((i,10,"café canoe" if i<110 else "canoe") for i in range(100,120)))
        self.db.commit()
        self.db.execute("UPDATE frames SET emb=NULL")
        self.db.commit()
        self.mr.VEC.invalidate()
        hits=self.mr.search(self.db,self.embedder,"cafe canoe")
        self.assertGreaterEqual(len(hits),10)
        self.assertFalse(any(h["id"]>=110 for h in hits))
        self.assertTrue(all(h["match"]=="keyword" for h in hits))
        self.embedder.embed.assert_not_called()
        self.assertIn("[[café]] [[canoe]]",[h["snippet"] for h in hits])


    def test_selected_moment_refuses_revocation_and_replaced_frame(self):
        body = {"question":"What is the queue code?", "captured_at":123.187}
        def change(*_,**__):
            self.db.execute("UPDATE frames SET ts=800,path='other' WHERE id=4")
            self.db.commit()
            return '{"source":"text","quote":"A-13","answer":"A-13"}'
        with patch.object(self.mr.trustedlocal,"chat",side_effect=change):
            self.assertEqual(self.handler("/api/frame/4/question",body=body)[0],409)
        def revoke(*_,**__):
            self.gen[0] = b"rotated"
            return '{"source":"text","quote":"A-13","answer":"A-13"}'
        body["captured_at"] = 800
        with patch.object(self.mr.trustedlocal,"chat",side_effect=revoke):
            self.assertEqual(self.handler("/api/frame/4/question",body=body)[0],423)


if __name__ == "__main__":
    dll = Path(sys.argv.pop(1))
    if not dll.is_absolute() or dll.name != "capy_history.dll":
        raise ValueError("Expected the absolute build path to capy_history.dll")
    BACKEND = history.Native(dll)
    unittest.main()

