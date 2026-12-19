"""Service responsiveness and recovery with disposable data and loopback HTTP."""
import http.client
import json
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import myrecall as app


class ServiceQuality(unittest.TestCase):
    def test_history_delete_preserves_new_capture_and_retries_locked_file(self):
        import sqlite3
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "FRAMES", root))
        self.enterContext(patch.object(app.VEC, "invalidate"))
        db = self.enterContext(closing(sqlite3.connect(root / "fixture.db")))
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE frames(id INTEGER PRIMARY KEY, path TEXT NOT NULL)")
        db.executemany("INSERT INTO frames VALUES(?,?)", [(1, "old"), (2, "busy")])
        db.commit()
        for name in ("old", "busy"):
            for suffix in (".bin", "_t.bin"):
                (root / (name + suffix)).write_bytes(b"fixture")
        original = Path.unlink
        def concurrent_change(path, **kwargs):
            if path.name == "old.bin":
                with closing(sqlite3.connect(root / "fixture.db")) as writer, writer:
                    writer.execute("INSERT INTO frames VALUES(3,'new')")
                (root / "new.bin").write_bytes(b"fixture")
            if path.name == "busy_t.bin":
                raise PermissionError("fixture held open")
            original(path, **kwargs)
        with patch.object(Path, "unlink", concurrent_change), self.assertRaisesRegex(OSError, "retry"):
            app.delete_frames(db, "1=1")
        self.assertEqual([r["path"] for r in db.execute("SELECT path FROM frames ORDER BY id")], ["busy", "new"])
        self.assertTrue((root / "new.bin").is_file())
        self.assertEqual(app.delete_frames(db, "path=?", ("busy",)), 1)
        self.assertFalse((root / "busy_t.bin").exists())
        self.assertEqual(db.execute("SELECT path FROM frames").fetchone()[0], "new")

    def test_log_tail_ignores_partial_lines_and_preserves_utf8(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log = root / "capy.log"
        log.write_bytes(b"x" * (512 * 1024) + "\nEarlier\r\nRécupération\nDone\n".encode())
        self.assertEqual(app.log_tail(log, 2), ["Récupération", "Done"])
        self.assertEqual(app.log_tail(log, 400), ["Earlier", "Récupération", "Done"])
        log.write_text("first record", encoding="utf-8")
        self.assertEqual(app.log_tail(log, 1), ["first record"])

    def test_size_counter_cache_expiry_and_invalidation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        nested = root / "day"
        nested.mkdir()
        (nested / "one.bin").write_bytes(b"abc")
        (nested / "other.txt").write_bytes(b"ignored")
        self.addCleanup(app.invalidate_frame_usage)
        with patch.object(app.time, "monotonic", return_value=1.0) as clock:
            self.assertEqual(app.frame_storage_bytes(root), 3)
            (nested / "one_t.bin").write_bytes(b"def")
            self.assertEqual(app.frame_storage_bytes(root), 3)
            clock.return_value = 302
            self.assertEqual(app.frame_storage_bytes(root), 6)
            (nested / "one.bin").unlink()
            app.invalidate_frame_usage()
            self.assertEqual(app.frame_storage_bytes(root), 3)

    def test_shell_independent_of_archive_and_invalid_inputs_are_recoverable(self):
        handler = app.make_handler({}, None, None, "fixture", threading.Event())
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), handler))
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.shutdown)
        def request(method, path, payload=None, authenticated=True):
            headers = {"X-MyRecall-Token": "fixture", "X-MyRecall": "1"} if authenticated else {}
            with closing(http.client.HTTPConnection(*server.server_address, timeout=4)) as client:
                client.request(method, path, payload, headers)
                reply = client.getresponse()
                return reply.status, reply.read()
        with patch.object(app, "db") as db:
            self.assertEqual(request("GET", "/", authenticated=False)[0], 403)
            self.assertEqual(request("GET", "/liquid.css")[0], 200)
            db.assert_not_called()
            for payload in (b"{", b"[]", b"null", b"\xff"):
                status, body = request("POST", "/api/nonexistent", payload)
                self.assertEqual(status, 400)
                self.assertIn("JSON", json.loads(body)["error"])
            self.assertEqual(request("POST", "/api/nonexistent", b"{}")[0], 404)
            self.assertEqual(request("GET", "/liquid.css")[0], 200)
