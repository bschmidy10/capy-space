"""Service responsiveness and recovery with disposable data and loopback HTTP."""
import http.client
import io
import json
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import editsessions
import myrecall as app
import photoedit
import upscale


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
            jpeg = io.BytesIO()
            Image.new("RGB", (64, 64), "blue").save(jpeg, format="JPEG")
            for path in ("/api/edit/load", "/api/upscale"):
                for payload in (b"fixture, not a photo", jpeg.getvalue()[:-8]):
                    with patch.object(upscale, "_session") as model:
                        status, body = request("POST", path, payload)
                    self.assertEqual(status, 400)
                    self.assertIn("image", json.loads(body)["error"])
                    model.assert_not_called()
            self.assertEqual(request("POST", "/api/nonexistent", b"{}")[0], 404)
            self.assertEqual(request("GET", "/liquid.css")[0], 200)

    def test_upscale_current_revision_over_http_with_progress_save_and_undo(self):
        from concurrent.futures import ThreadPoolExecutor
        from test_media_quality import TileModel

        self.enterContext(patch.object(editsessions, "EDITS", {}))
        self.enterContext(patch.object(app, "db", side_effect=AssertionError("Archive access")))
        handler = app.make_handler({"lock_with_hello": False}, None, None, "fixture", threading.Event())
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), handler))
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
        self.addCleanup(server.shutdown)

        def request(method, path, data=None):
            with closing(http.client.HTTPConnection(*server.server_address, timeout=8)) as client:
                client.request(method, path, data, {"X-MyRecall": "1", "X-MyRecall-Token": "fixture"})
                response = client.getresponse()
                body = response.read()
                if response.getheader("Content-Type") == "application/json":
                    body = json.loads(body)
                return response.status, body

        width = 9 * (upscale.TILE - 2 * upscale.PAD)
        original = Image.new("RGB", (width, 2), (1, 2, 3))
        code, loaded = request("POST", "/api/edit/load?name=fixture.png", app._png(original))
        self.assertEqual((code, loaded["version"]), (200, 1))
        root = "/api/edit/" + loaded["id"]
        edited = Image.new("RGBA", original.size, (7, 25, 80, 128))
        with patch.object(photoedit, "remove_background", return_value=edited):
            code, cutout = request("POST", root + "/removebg?version=1")
        self.assertEqual((code, cutout["version"]), (200, 2))

        reached, release = threading.Event(), threading.Event()

        class GatedTiles(TileModel):
            calls = 0
            def run(self, outputs, feed):
                self.calls += 1
                if self.calls == 9:
                    reached.set()
                    if not release.wait(5):
                        raise AssertionError("Fixture tile was never released")
                return super().run(outputs, feed)

        path = root + "/upscale?version=2&scale=4&mode=fast"
        model = GatedTiles()
        with patch.object(upscale, "_session", return_value=(model, "fixture")), ThreadPoolExecutor(2) as pool:
            first = pool.submit(request, "POST", path)
            try:
                self.assertTrue(reached.wait(5))
                self.assertEqual(request("GET", root + "/upscale-progress"), (200, {"version": 2, "fraction": 8/9}))
                # Another photo can open and save while the first is still busy, even at the cache limit.
                for _ in range(5):
                    status, other = request("POST", "/api/edit/load?name=other.png", app._png(original))
                    self.assertEqual(status, 200)
                other_path = "/api/edit/" + other["id"] + "/image.png?version=1"
                self.assertEqual(request("GET", other_path), (200, app._png(original)))
                self.assertEqual(len(editsessions.EDITS), 5)
                duplicate = pool.submit(request, "POST", path)
            finally:
                release.set()
            code, result = first.result()
            self.assertEqual(duplicate.result()[0], 400)
        self.assertEqual(model.calls, 9)
        self.assertEqual((code, result["version"], result["w"], result["h"], result["device"]),
                         (200, 3, width * 4, 8, "fixture"))
        self.assertTrue(result["can_undo"])
        self.assertEqual(request("GET", root + "/state"),
                         (200, {"version": 3, "w": width * 4, "h": 8, "can_undo": True,
                                "history": ["Original", "Remove background", "Upscale"]}))
        self.assertEqual(request("GET", "/api/edit/ffffffffffffffff/state")[0], 404)
        self.assertEqual(request("GET", root + "/upscale-progress"), (200, {}))
        self.assertEqual(request("GET", root + "/image.png?version=2")[0], 409)
        code, saved = request("GET", root + "/image.png?version=3")
        self.assertEqual(code, 200)
        with Image.open(io.BytesIO(saved)) as png:
            self.assertEqual(png.size, (width * 4, 8))
            self.assertEqual(png.tobytes(), bytes((7, 25, 80, 128)) * (png.width * png.height))
        code, undo = request("POST", root + "/undo?version=3")
        self.assertEqual((code, undo["version"], undo["w"], undo["h"]), (200, 4, width, 2))
        self.assertEqual(request("GET", root + "/image.png?version=4"), (200, app._png(edited)))
        self.assertEqual(request("POST", root + "/reset?version=4")[0], 200)
        self.assertEqual(request("GET", root + "/image.png?version=5"), (200, app._png(original)))
        self.assertEqual(request("GET", root + "/state"),
                         (200, {"version": 5, "w": width, "h": 2, "can_undo": False, "history": ["Original"]}))

    def test_editor_undo_reset_while_another_photo_holds_model(self):
        from concurrent.futures import ThreadPoolExecutor

        session = app.EditSession(Image.new("RGB", (3, 4), "blue"), "synthetic.png")
        session.push(Image.new("RGB", (6, 8), "red"))
        with patch.dict(editsessions.EDITS, fixture=session), ThreadPoolExecutor(1) as pool:
            with editsessions._edit_lock:  # a different session is using the model
                undo = pool.submit(app.edit_action, "fixture", "undo", b"", {"version": ["2"]}).result(timeout=2)
                self.assertEqual((undo["version"], undo["w"], undo["h"], undo["can_undo"]), (3, 3, 4, False))
                session.push(Image.new("RGB", (12, 16), "green"))
                reset = pool.submit(app.edit_action, "fixture", "reset", b"", {"version": ["4"]}).result(timeout=2)
                self.assertEqual((reset["version"], reset["w"], reset["h"], reset["can_undo"]), (5, 3, 4, False))
        self.assertIs(session.current, session.original)

    def test_failed_upscale_keeps_pixels_history_and_revision(self):
        session = app.EditSession(Image.new("RGBA", (8, 4), (2, 9, 128, 42)), "fixture.png")
        with patch.dict(editsessions.EDITS, fixture=session), patch.object(upscale, "_session", side_effect=RuntimeError("fixture model offline")) as model:
            for qs in ({}, {"version": ["7"]}, {"version": ["1"], "scale": ["3"]}):
                with self.assertRaises(ValueError):
                    app.edit_action("fixture", "upscale", b"", qs)
            model.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "fixture model offline"):
                app.edit_action("fixture", "upscale", b"", {"version": ["1"], "scale": ["2"]})
            self.assertEqual(session.history, [session.original])
            self.assertIs(session.current, session.original)
            self.assertEqual(session.version, 1)
            self.assertIsNone(session.upscale_progress)

    def test_editor_and_upscaler_respect_photo_orientation(self):
        raw = io.BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        photo = Image.new("RGB", (8, 4), "white")
        photo.paste("black", (0, 0, 4, 4))
        photo.save(raw, format="PNG", exif=exif)
        raw.seek(0)
        with Image.open(raw) as image:
            editor = app.EditSession(image, "synthetic.png")
            self.assertEqual(editor.current.size, (4, 8))
            self.assertEqual(editor.current.getpixel((0, 0)), (0, 0, 0))
            self.assertEqual(editor.current.getpixel((0, 7)), (255, 255, 255))
            from test_media_quality import TileModel
            with patch.object(upscale, "_session", return_value=(TileModel(), "fixture")):
                output, _ = upscale.upscale(image, 4, "fast")
            self.assertEqual(output.size, (16, 32))
            self.assertEqual(output.getpixel((0, 31)), (255, 255, 255))

    def test_edits_preserve_transparency_and_undo(self):
        image = Image.new("RGBA", (2, 1), (30, 100, 200, 128))
        image.putpixel((0, 0), (30, 100, 200, 0))
        editor = app.EditSession(image, "transparent.png")
        cutout = Image.new("RGBA", image.size, (40, 60, 100, 128))
        with patch.dict(editsessions.EDITS, demo=editor), patch.object(photoedit, "remove_background", return_value=cutout), \
             patch.object(photoedit, "blur_background", return_value=image.convert("RGB")):
            app.edit_action("demo", "blur", b"", {})
            self.assertEqual(editor.current.getchannel("A").tobytes(), bytes([0, 128]))
            app.edit_action("demo", "removebg", b"", {})
            self.assertEqual(editor.current.getchannel("A").tobytes(), bytes([0, 64]))
            app.edit_action("demo", "undo", b"", {})
            self.assertEqual(editor.current.getchannel("A").tobytes(), bytes([0, 128]))
