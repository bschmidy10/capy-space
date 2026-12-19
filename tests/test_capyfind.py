"""Synthetic offline Find regressions. Set CAPYFIND_BENCHMARK=1 for the 10,240-file prototype."""
from contextlib import ExitStack, nullcontext
import ctypes
from datetime import datetime
import json
import os
import sqlite3
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import capyfind as find


def setUpModule():
    stack = ExitStack()
    unittest.addModuleCleanup(stack.close)
    temp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="capyfind-app-")))
    stack.enter_context(patch.dict(os.environ, MYRECALL_ROOT=str(temp), LOCALAPPDATA=str(temp),
                                  USERPROFILE=str(temp)))
    # Load the real fileindex policy under a synthetic installation. Leave shared imports intact.
    names = {p.stem for p in APP.glob("*.py")} - {"capyfind", "capyfind_query"}
    previous = {name: sys.modules.pop(name) for name in names if name in sys.modules}
    def restore():
        find._policy.cache_clear()
        for name in names:
            sys.modules.pop(name, None)
        sys.modules.update(previous)
    stack.callback(restore)
    find._policy.cache_clear()
    find._policy()


class FindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="capyfind-")))
        import imagesearch  # synthetic index: never ask the installed photo model (EmbeddingGemma 2) anything
        self.enterContext(patch.object(imagesearch, "query_vector", return_value=None))
        self.root = self.tmp / "library"
        self.data = self.tmp / "data"
        self.root.mkdir()
        self.data.mkdir()
        self.permit = threading.Event()
        self.permit.set()
        self.ctx = {"data": self.data, "cfg": {}, "unlocked": self.permit.is_set,
                    "semantic": Mock(return_value=[])}
        # The host temp directory can be under the real user's excluded AppData. Treat the
        # synthetic temp root as the volume boundary; all descendants use production checks.
        ancestors = find._ancestors
        self.enterContext(patch.object(find, "_ancestors", side_effect=lambda p:
            [a for a in ancestors(p) if a.is_relative_to(self.tmp)]))
        self.addCleanup(self.stop)

    def stop(self):
        index = find._indexes.pop(self.data, None)
        if index:
            index.cancel.set()
            if index.worker:
                index.worker.join(10)
                self.assertFalse(index.worker.is_alive())

    def call(self, action, **body):
        response = find.dispatch(action, body, self.ctx)
        json.dumps(response, allow_nan=False)
        return response

    def apply(self, *paths, live=False):
        return self.call("apply", roots=list(map(str, paths)), live=live)

    def wait(self, condition=None, timeout=12):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            s = self.call("status")
            if (condition(s) if condition else s["phase"] in ("idle", "waiting")):
                return s
            if s["phase"] == "error":
                self.fail("Index worker reported an error")
            time.sleep(.015)
        self.fail("Timed out waiting for Find")

    def write(self, name, content=b"x"):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p

    def names(self, query="", **kwargs):
        return [r["name"] for r in self.call("search", query=query, **kwargs)["results"]]

    def test_search_mints_resolvable_file_binding_and_omits_stale_or_folder_ids(self):
        import attachments
        doc = self.write("Specs/fixture.txt", b"Only the fixture owns this passage.")
        self.apply(self.root)
        self.wait()
        rows = {r["name"]: r for r in self.call("search")["results"]}
        token = rows[doc.name]["id"]
        self.assertRegex(token, r"^[1-9][0-9]{0,18}\.[0-9a-f]{64}$")
        self.assertNotIn("id", rows["Specs"])
        self.ctx["semantic"].return_value = [{"path": str(doc)}]
        self.assertEqual(self.call("search", mode="semantic", query="passage")["results"][0]["id"], token)
        model = Mock(return_value="Fixture reply")
        request = {"question": "What does this say?", "attachment": {"kind": "file", "id": token}}
        local = dict(data=self.data, frames=None, history=self.fail, decrypt=self.fail,
                     grant=self.permit.is_set, chat=model)
        self.assertEqual(attachments.ask(request, **local), {"answer": "Fixture reply"})
        messages, _ = model.call_args.args
        self.assertEqual(json.loads(messages[1]["content"])["text"], "Only the fixture owns this passage.")
        doc.write_bytes(b"Different synthetic contents and size")
        self.assertNotIn("id", self.call("search", query="fixture.txt")["results"][0])
        with self.assertRaises(attachments.Rejected) as error:
            attachments.ask(request, **local)
        self.assertEqual(error.exception.status, 409)
        model.assert_called_once()

    def test_cold_reads_are_inert_and_bad_requests_are_public(self):
        self.assertEqual(self.names(), [])
        self.assertFalse(self.call("resume")["live"])
        self.assertEqual(self.call("status")["roots"], [])
        self.assertFalse(list(self.data.iterdir()))
        for query in ('"broken', "size:3elephants", "dm:2024-22-01", "foo |", "| foo", "regex:a"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.names(query)
        for key, value in (("limit", True), ("offset", -1), ("sort", ["name"]), ("mode", "web")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.names(**{key: value})
        for action, body in (("apply", {"roots": []}), ("status", {}), ("browse", {}),
                             ("search", {"query": "x", "mode": "semantic"}), ("refresh", {})):
            self.permit.clear()
            with self.assertRaises(PermissionError):
                self.call(action, **body)
        self.ctx["semantic"].assert_not_called()
        self.assertFalse(list(self.data.iterdir()))

    def test_syntax_sort_pagination_unicode_and_metadata(self):
        p = self.write("Archive 1/Straße final [2].PDF", b"a" * 1025)
        self.write("Archive 1/report-01.docx", b"q" * 15)
        self.write("Archive 1/draft-02.pdf", b"q" * 10)
        self.write("Other/report-02.txt", b"q" * 5)
        self.write("!literal")
        when = datetime(2024, 10, 11, 12).timestamp()
        os.utime(p, (when, when))
        self.apply(self.root, self.root / "Archive 1")
        s = self.wait()
        self.assertEqual(s["roots"], [str(self.root)])
        self.assertEqual(s["count"], 8)
        self.assertEqual(self.names("strasse"), [p.name])
        self.assertEqual(self.names('file: ext:pdf;docx !draft size:1kb dm:2024-10-11'), [p.name])
        self.assertEqual(self.names('size:=1kb'), [])
        self.assertEqual(self.names('size:10..15', sort="size"), ["draft-02.pdf", "report-01.docx"])
        self.assertEqual(self.names('report-??.d*'), ["report-01.docx"])
        self.assertEqual(self.names('file: ext:'), ["!literal"])
        self.assertEqual(self.names('folder:"Archive 1"'), ["Archive 1"])
        self.assertEqual(self.names('path:"Archive 1" report | strasse', order="desc"), [p.name, "report-01.docx"])
        self.assertEqual(self.names('*[2].pdf'), [p.name])
        self.assertEqual(self.names('"!literal"'), ["!literal"])
        self.assertEqual(self.names(r'**\archive 1\*.docx'.replace("archive 1", '"archive 1"')), ["report-01.docx"])
        self.assertEqual(self.names('"Archive 1"', mode="path", sort="size")[-1], p.name)
        rows = self.call("search", query="file:", sort="size", order="desc", limit=2)
        self.assertEqual(rows["results"][0]["path"], str(p))
        self.assertEqual(rows["results"][0]["mtime"], when)
        self.assertEqual(rows["results"][0]["size"], 1025)
        second = self.call("search", query="file:", sort="size", order="desc", offset=rows["next_offset"], limit=2)
        self.assertEqual([r["name"] for r in second["results"]], ["draft-02.pdf", "report-02.txt"])
        self.assertEqual(self.names("file: ' OR 1=1"), [])
        self.ctx["semantic"].assert_not_called()

    def test_picker_privacy_metadata_only_and_application_data(self):
        visible = self.write("Client/book.bin", b"content-needle")
        for sub in (".private", "AppData", "sub/node_modules", "sub/bin/Debug", "obj"):
            self.write(sub + "/secret.zz")
        (self.data / "token.txt").write_bytes(b"synthetic")
        if os.name == "nt":
            hidden = self.write("hidden.zz")
            self.assertTrue(ctypes.windll.kernel32.SetFileAttributesW(str(hidden), 2))
        forbidden = self.root / "AppData"
        for root in (forbidden, self.root / ".private", self.data, self.tmp / "missing"):
            with self.subTest(root=root), self.assertRaises(ValueError):
                self.apply(root)
        for raw in ("relative", str(self.root / ".." / "data"), r"\\server\share", r"\\?\C:\Windows"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.call("apply", roots=[raw])
        self.assertEqual(self.call("browse", path=str(self.tmp))["folders"], [str(self.root)])
        self.assertNotIn(str(forbidden), self.call("browse", path=str(self.root))["folders"])
        self.apply(self.tmp)
        self.assertGreater(self.wait()["skipped"], 4)
        self.assertEqual(self.names("file:"), [visible.name])
        self.assertEqual(self.names("content-needle"), [])

    def test_refresh_persistence_and_scope_replacement(self):
        old = self.write("before.txt")
        folder = self.root / "nested"
        folder.mkdir()
        self.apply(self.root)
        self.wait()
        old.rename(folder / "after.txt")
        self.write("new.bin")
        self.assertEqual(self.names("before"), [])
        self.call("refresh")
        self.wait()
        self.assertEqual(self.names("file:"), ["after.txt", "new.bin"])
        self.stop()  # simulate a new dispatcher process
        self.assertEqual(self.names("file:"), ["after.txt", "new.bin"])
        self.apply(folder)
        self.wait()
        self.assertEqual(self.names("file:"), ["after.txt"])
        self.apply()
        self.assertEqual(self.names(), [])
        self.assertFalse(self.call("status")["live"])

    def test_semantic_is_explicit_scoped_ranked_and_rechecked(self):
        p, q = self.write("a.pdf"), self.write("b.pdf")
        other = self.tmp / "outside.pdf"
        other.touch()
        self.ctx["semantic"].return_value = [
            {"path": str(other), "name": "leak"}, {"path": str(q), "snippet": "private",
             "name": "<fake>"}, {"path": str(q)}, {"path": str(p)}, {"path": r"\\remote\share\anything"}]
        self.assertEqual(self.names("topic", mode="semantic"), [])
        self.ctx["semantic"].assert_not_called()
        self.apply(self.root)
        self.wait()
        result = self.call("search", query="topic", mode="semantic")
        self.ctx["semantic"].assert_called_once_with("topic", 50, self.data / "capyfind.sqlite3")
        self.assertEqual([r["name"] for r in result["results"]], [q.name, p.name])
        self.assertNotIn("snippet", result["results"][0])
        q.unlink()
        self.assertEqual(self.names("topic", mode="semantic"), [p.name])
        self.ctx["semantic"].side_effect = RuntimeError("private provider failure")
        result = self.call("search", query="a.pdf", mode="semantic")
        self.assertEqual(result["mode"], "name")
        self.assertEqual(result["results"][0]["name"], p.name)
        self.assertNotIn("private", result["notice"])
        self.ctx["semantic"].side_effect = lambda *_: self.permit.clear() or []
        with self.assertRaises(PermissionError):
            self.names("topic", mode="semantic")

    def semantic_fixture(self, model="models/embeddinggemma-300M-Q8_0.gguf"):
        """The real utility_context/FILEVEC loader with only the local embedding transport mocked."""
        import filesearch
        import myrecall as mr
        import numpy as np

        self.enterContext(patch.object(mr, "DATA", self.data))
        self.enterContext(patch.object(filesearch, "DATA", self.data))  # files.db lives beside the other data
        self.enterContext(patch.object(mr, "ROOT", self.tmp))
        self.enterContext(patch.object(mr, "FILEVEC", mr.FileVectors()))
        self.enterContext(patch.object(mr.LOCK, "locked", side_effect=lambda _: not self.permit.is_set()))
        self.enterContext(patch.object(mr, "files_search", side_effect=AssertionError("global retrieval")))
        self.query_vec = np.zeros(768, dtype=np.float32)
        self.query_vec[0] = 1
        transport = self.enterContext(patch.object(mr.trustedlocal, "post", return_value={
            "data": [{"index": 0, "embedding": self.query_vec.tolist()}]}))
        self.ctx = mr.utility_context({"embed_model": model, "embed_port": 1}, Mock(proc=None))
        (self.data / "embed_model.txt").write_text(model, encoding="utf-8")
        return transport

    def create_semantic_db(self):
        con = sqlite3.connect(self.data / "files.db")
        self.addCleanup(con.close)
        con.executescript("""
            CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT UNIQUE);
            CREATE TABLE chunks(id INTEGER PRIMARY KEY, file_id INTEGER, space TEXT, emb BLOB);
            CREATE INDEX chunks_file ON chunks(file_id);
        """)
        # No FTS table or text/snippet column exists in this fixture.
        return con

    def add_semantic(self, con, path, chunks):
        import numpy as np
        fid = con.execute("INSERT INTO files(path) VALUES(?)", (str(path),)).lastrowid
        for space, cosine in chunks:
            vector = self.query_vec.copy()
            vector[:2] = [cosine, np.sqrt(1.0 - cosine**2)]
            con.execute("INSERT INTO chunks(file_id,space,emb) VALUES(?,?,?)", (fid, space, vector.tobytes()))
        return fid

    def test_semantic_scope_precedes_ranking_and_caps(self):
        transport = self.semantic_fixture()
        doc = self.write("brief.pdf")
        photo = self.write("photo.jpg")
        raw = self.write("pixels.png")
        con = self.create_semantic_db()
        self.add_semantic(con, doc, [("text", .3), ("text", .86), ("text", .78)])
        semantic_path = str(photo).replace("library", "LIBRARY") if os.name == "nt" else str(photo)
        image_id = self.add_semantic(con, semantic_path, [("text", .91), ("image", .97)])
        self.add_semantic(con, raw, [("image", 1.)])
        # Even a single requested hit must survive a global top-200 dominated by outsiders.
        for i in range(240):
            self.add_semantic(con, self.tmp / "library-other" / f"{i}.pdf", [("text", 1.)])
        # These are lexically inside the root but were never eligible for the metadata index.
        self.add_semantic(con, self.write("AppData/secret.pdf"), [("text", 1.)])
        self.add_semantic(con, self.root / "never-indexed.pdf", [("text", 1.)])
        stale = self.write("gone.pdf")
        self.add_semantic(con, stale, [("text", 1.)])
        con.commit()
        self.apply(self.root)
        self.wait()
        stale.unlink()
        self.assertEqual(self.names("a topic", mode="semantic", limit=1), [photo.name])
        self.assertEqual(transport.call_args.args[2]["input"], ["task: search result | query: a topic"])
        self.assertEqual(self.names("a topic", mode="semantic"), [photo.name, doc.name])

        # In-place re-embedding can change values without changing count(*) or max(chunk id).
        con.execute("UPDATE chunks SET emb=NULL WHERE file_id=? AND space='text'", (image_id,))
        con.commit()
        self.ctx["cfg"]["embed_model"] = "models/embeddinggemma-2-Q8_0.gguf"
        (self.data / "embed_model.txt").write_text(self.ctx["cfg"]["embed_model"], encoding="utf-8")
        self.assertEqual(self.names("a topic", mode="semantic"), [doc.name])

        # Only the aligned text family can score raw Nomic vision rows. One ranked list spans file types.
        self.ctx["cfg"]["embed_model"] = "models/nomic-embed-text-v1.5.Q4_K_M.gguf"
        (self.data / "embed_model.txt").unlink()  # legacy index identity
        self.assertEqual(self.names("a topic", mode="semantic"), [raw.name, photo.name, doc.name])
        self.assertEqual(transport.call_args.args[2]["input"], ["search_query: a topic"])

    def test_semantic_large_scope_and_matching_vector_width(self):
        transport = self.semantic_fixture()
        p, other = self.write("large.pdf"), self.write("diagram.png")
        con = self.create_semantic_db()
        fid = self.add_semantic(con, p, [("text", .5)])
        con.execute("WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<4100) "
                    "INSERT INTO chunks(file_id,space,emb) SELECT ?, 'text', c.emb FROM n "
                    "CROSS JOIN chunks AS c WHERE c.id=1", (fid,))
        image_id = self.add_semantic(con, other, [("text", .9)])
        con.commit()
        self.apply(self.root)
        self.wait()
        self.assertEqual(self.names("topic", mode="semantic"), [other.name, p.name])
        import numpy as np
        short = np.array([0., 1.], dtype=np.float32)
        con.execute("INSERT INTO chunks(file_id,space,emb) VALUES(?, 'text', ?)", (image_id, short.tobytes()))
        con.commit()
        transport.return_value = {"data": [{"index": 0, "embedding": short.tolist()}]}
        self.assertEqual(self.names("topic", mode="semantic"), [other.name])

    def test_missing_index_embed_failure_and_valid_empty_are_distinct(self):
        transport = self.semantic_fixture()
        p = self.write("ledger.pdf")
        self.apply(self.root)
        self.wait()
        def lookup():
            return self.call("search", query="ledger", mode="semantic")
        result = lookup()
        self.assertEqual(result["mode"], "name")
        self.assertIn("not been built", result["notice"])
        self.assertEqual(result["results"][0]["path"], str(p))
        self.assertFalse((self.data / "files.db").exists())
        transport.assert_not_called()

        con = self.create_semantic_db()
        self.assertIn("empty", lookup()["notice"])
        self.add_semantic(con, self.tmp / "outside.pdf", [("text", 1.)])
        con.commit()
        result = lookup()
        self.assertEqual((result["mode"], result["results"]), ("semantic", []))
        transport.assert_not_called()

        self.add_semantic(con, p, [("text", .9)])
        con.commit()
        transport.side_effect = ConnectionError("synthetic private provider detail")
        result = lookup()
        self.assertEqual(result["mode"], "name")
        self.assertIn("embedding provider is unavailable", result["notice"])
        self.assertNotIn("private provider detail", result["notice"])
        self.assertEqual(result["results"][0]["name"], p.name)
        transport.side_effect = None
        transport.return_value = {"data": [{"index": 0, "embedding": [1., 0.]}]}
        self.assertIn("no compatible", lookup()["notice"])
        (self.data / "embed_model.txt").write_text("a different model", encoding="utf-8")
        self.assertIn("switching embedding models", lookup()["notice"])

    def test_lock_discards_partial_pass_refresh_resumes(self):
        self.write("stable.bin")
        self.apply(self.root)
        self.wait()
        old_count = self.call("status")["count"]
        self.write("later.bin")
        entered, release = threading.Event(), threading.Event()
        record = find._record
        def blocked(*args):
            entered.set()
            release.wait(5)
            return record(*args)
        with patch.object(find, "_record", side_effect=blocked):
            self.call("refresh")
            self.assertTrue(entered.wait(4))
            self.permit.clear()
            release.set()
            find._indexes[self.data].worker.join(5)
        self.permit.set()
        self.assertEqual(self.call("status")["phase"], "locked")
        self.assertEqual(self.call("status")["count"], old_count)
        self.assertEqual(self.names("later"), [])
        self.call("refresh")
        self.wait()
        self.assertEqual(self.names("later"), ["later.bin"])

    def test_new_scope_wins_against_inflight_scan(self):
        self.write("obsolete.txt")
        replacement = self.tmp / "approved"
        replacement.mkdir()
        (replacement / "new.txt").touch()
        entered, release = threading.Event(), threading.Event()
        record = find._record
        def slow(path, info, root):
            if path == self.root:
                entered.set()
                release.wait(5)
            return record(path, info, root)
        with patch.object(find, "_record", side_effect=slow):
            self.apply(self.root)
            self.assertTrue(entered.wait(4))
            first = find._indexes[self.data].worker
            self.apply(replacement)
            release.set()
            first.join(5)
        self.wait()
        self.assertEqual(self.names("file:"), ["new.txt"])

    @unittest.skipUnless(os.name == "nt", "Windows directory junctions")
    def test_junction_escape_and_stale_hits(self):
        import _winapi
        external = self.tmp / "outside"
        external.mkdir()
        (external / "leak.bin").touch()
        p = self.write("nested/old.bin")
        link = self.root / "redirect"
        _winapi.CreateJunction(str(external), str(link))
        self.apply(self.root)
        self.wait()
        self.assertEqual(self.names("file:"), [p.name])
        with self.assertRaises(ValueError):
            self.apply(link)
        nested = p.parent
        nested.rename(self.root / "moved")
        (external / p.name).touch()
        _winapi.CreateJunction(str(external), str(nested))
        self.assertEqual(self.names("old"), [])
        self.ctx["semantic"].return_value = [{"path": str(p)}]
        self.assertEqual(self.names("old", mode="semantic"), [])
        with patch.object(find, "_select_in_explorer") as select:
            with self.assertRaises(LookupError):
                self.call("reveal", path=str(p))
            select.assert_not_called()
        with self.assertRaises(ValueError):
            self.call("browse", path=str(nested))
        self.call("refresh")
        self.wait()
        self.assertEqual(self.names("leak"), [])
        self.assertEqual(self.names("file:"), [p.name])

    def test_live_rescan_add_modify_delete_and_disable(self):
        with patch.object(find, "_INTERVAL", .08):
            p = self.write("mutable.bin")
            self.apply(self.root, live=True)
            self.wait()
            first = self.call("status")["last_scan"]
            p.write_bytes(b"x" * 100)
            self.write("extra.json")
            self.wait(lambda s: s["count"] == 3 and s["last_scan"] != first)
            self.assertEqual(self.names("size:100"), [p.name])
            p.unlink()
            self.wait(lambda s: s["count"] == 2)
            self.apply(self.root, live=False)
            self.wait()
            self.assertEqual(self.call("status")["phase"], "idle")
            self.assertEqual(self.names("file:"), ["extra.json"])

    def test_reveal_validated_selection_only(self):
        path = self.write("select, me.cmd")
        outside = self.tmp / "outside.cmd"
        outside.touch()
        with patch.object(find, "_select_in_explorer") as select:
            self.apply(self.root)
            self.wait()
            result = self.call("search", query="*.cmd")["results"][0]
            select.assert_not_called()
            self.assertTrue(self.call("reveal", path=result["path"])["revealed"])
            select.assert_called_once_with(path)
            for raw in (str(outside), str(self.data / "token.txt"), r"\\remote\share\file.cmd"):
                with self.assertRaises(LookupError):
                    self.call("reveal", path=raw)
            self.permit.clear()
            with self.assertRaises(PermissionError):
                self.call("reveal", path=str(path))
            self.permit.set()
            path.unlink()
            with self.assertRaises(LookupError):
                self.call("reveal", path=str(path))
            select.assert_called_once()

    def test_resume_persisted_live_only_after_reopen_and_unlock(self):
        self.enterContext(patch.object(find, "_WATCH_TICK", .05))
        self.enterContext(patch.object(find, "_INTERVAL", .15))
        self.apply(self.root, live=True)
        self.wait()
        find.stop()
        self.assertFalse(find._indexes[self.data].worker.is_alive())
        self.stop()
        self.write("offline.txt")
        self.assertEqual(self.names("offline"), [])
        self.assertEqual(self.call("status")["phase"], "idle")
        self.call("resume")
        current = find._indexes[self.data].worker
        self.call("resume")
        self.assertIs(find._indexes[self.data].worker, current)
        self.wait()
        self.assertEqual(self.names("offline"), ["offline.txt"])
        self.write("after-reopen.txt")
        self.wait(lambda s: s["count"] == 3)
        self.assertEqual(self.names("after-reopen"), ["after-reopen.txt"])
        self.permit.clear()
        current.join(4)
        self.assertFalse(current.is_alive())
        self.permit.set()
        self.assertEqual(self.call("status")["phase"], "locked")
        self.write("locked.txt")
        self.call("resume")
        self.wait()
        self.assertEqual(self.names("locked"), ["locked.txt"])
        self.write("after-unlock.txt")
        self.wait(lambda s: s["count"] == 5)
        self.assertEqual(self.names("after-unlock"), ["after-unlock.txt"])
        self.apply(self.root, live=False)
        self.wait()
        self.stop()
        self.call("resume")
        self.assertIsNone(find._indexes[self.data].worker)

    def test_notification_failure_falls_back(self):
        # Both live watchers fail: ReadDirectoryChangesW on Windows, FSEvents on a Mac.
        mac_watch = patch("findwatch_mac.MacFindWatch", side_effect=OSError()) if sys.platform == "darwin" \
            else nullcontext()
        with patch.object(find, "_Watch", side_effect=OSError()), mac_watch, patch.object(find, "_INTERVAL", .08):
            self.apply(self.root, live=True)
            self.assertEqual(self.wait()["monitor"], "timer")
            self.write("fallback.zip")
            self.wait(lambda s: s["count"] == 2)
            self.assertEqual(self.names("fallback"), ["fallback.zip"])

    @unittest.skipUnless(os.name == "nt", "Windows ReadDirectoryChangesW")
    def test_native_watch_idle_and_targeted_update(self):
        self.write("unchanged/old.txt")
        self.write("changing/old.txt")
        self.enterContext(patch.object(find, "_WATCH_TICK", .05))
        self.apply(self.root, live=True)
        state = self.wait()
        self.assertEqual(state["monitor"], "windows")
        # NTFS may deliver the initial fixture writes after the first baseline scan.
        time.sleep(.40)
        last = self.call("status")["last_scan"]
        time.sleep(.25)
        self.assertEqual(self.call("status")["last_scan"], last)
        with patch.object(find, "_walk", wraps=find._walk) as walk:
            self.write("changing/new.txt")
            self.wait(lambda s: s["count"] == 6)
            for call in walk.call_args_list:
                self.assertEqual(call.args[-1], self.root / "changing")
        old = self.root / "changing"
        old.rename(self.root / "renamed")
        self.wait(lambda s: s["last_scan"] != last and bool(self.names(r"path:\renamed\ new")))
        self.assertEqual(self.names(r"path:\changing\ new"), [])
        self.assertEqual(self.names("file:"), ["new.txt", "old.txt", "old.txt"])

    @unittest.skipUnless(os.environ.get("CAPYFIND_BENCHMARK") == "1", "optional physical-file benchmark")
    def test_benchmark(self):
        for group in range(64):
            folder = self.root / f"Project-{group:02}"
            folder.mkdir()
            for i in range(160):
                ext = ("pdf", "docx", "png", "zip")[i % 4]
                (folder / f"Expense receipt {group:02}-{i:03}.{ext}").touch()
        start = time.perf_counter()
        self.apply(self.root)
        s = self.wait(timeout=180)
        elapsed = time.perf_counter() - start
        self.assertEqual(s["count"], 10305)
        print(f"\n{ s['count']:,} metadata entries, full scan and publish {elapsed:.3f} s", flush=True)
        for query, expected in (("53-148", 1), ("receipt ext:pdf", 50), (r"path:\project-42\ *.docx", 40)):
            times = []
            for _ in range(9):
                start = time.perf_counter()
                self.assertEqual(len(self.names(query)), expected)
                times.append(1000 * (time.perf_counter() - start))
            print(f"{query!r}: median {statistics.median(times):.2f} ms, max {max(times):.2f} ms", flush=True)



def tearDownModule():
    # pytest never runs unittest's module cleanups on its own; without this, the patches above leak into later files.
    unittest.case.doModuleCleanups()

if __name__ == "__main__":
    unittest.main()
