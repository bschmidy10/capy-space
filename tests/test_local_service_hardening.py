"""Local service and indexer regressions with disposable data."""
from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import zipfile

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import fileindex
import imagesearch
import myrecall as app
import power


class ServiceRequests(unittest.TestCase):
    def setUp(self):
        self.handler = app.make_handler({}, None, None, "fixture", threading.Event())
        self.database = self.enterContext(patch.object(app, "db", side_effect=AssertionError("opened History")))
        self.enterContext(patch.object(app.LOCK, "locked", return_value=False))

    def request(self, method, path, *, authenticated=True, body=b""):
        auth = b"X-MyRecall-Token: fixture\r\nX-MyRecall: 1\r\n" if authenticated else b""
        head = (f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n").encode()
        handler = self.handler.__new__(self.handler)
        handler.rfile = io.BytesIO(head + auth + b"\r\n" + body)
        handler.wfile = io.BytesIO()
        handler.client_address = ("127.0.0.1", 1)
        handler.handle_one_request()
        headers, payload = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(headers.split()[1]), headers, payload

    def test_authentication_and_background_polls_do_not_open_history(self):
        for method, route in (("GET", "/api/status"), ("POST", "/api/delete"), ("GET", "/api/voice/status")):
            self.assertEqual(self.request(method, route, authenticated=False)[0], 403)
        for route in ("/api/voice/status", "/api/hub/inbox", "/api/lock/status", "/api/shield/status"):
            self.assertEqual(self.request("GET", route)[0], 200)
        self.database.assert_not_called()

    def test_json_size_limit_and_page_script_policy(self):
        with patch.object(app, "MAX_JSON_REQUEST", 32):
            payload = json.dumps({"text": "fixture" * 10}).encode()
            self.assertEqual(self.request("POST", "/api/hub/inject", body=payload)[0], 413)
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"script-src 'self';", headers)
        self.assertIn(b"object-src 'none';", headers)
        self.assertIn(b"X-Content-Type-Options: nosniff", headers)
        self.database.assert_not_called()


class FileIndexSafety(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(fileindex, "STATUS", self.root / "index-status.json"))

    def test_office_extraction_limits_expanded_members(self):
        target = self.root / "fixture.docx"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            for name in ("document", "header1", "footer1"):
                z.writestr(f"word/{name}.xml", f"<w:t>{name}</w:t>" + " " * 128 + "<w:t>after limit</w:t>")
        with patch.multiple(fileindex, OFFICE_PART_LIMIT=64, OFFICE_TOTAL_LIMIT=128):
            self.assertEqual(fileindex.extract_text(target), "document\nheader1")

    def test_scan_prunes_development_dirs_and_skips_special_files(self):
        (self.root / "note.txt").touch()
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "generated.txt").touch()
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.root / "named-pipe.txt")
        paths = [Path(row[0]).name for row in fileindex.scan([str(self.root)], 10)]
        self.assertEqual(paths, ["note.txt"])

    def _tree(self, files):
        for rel in files:
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    def _scanned(self, **kw):
        return sorted(str(Path(row[0]).relative_to(self.root)).replace(os.sep, "/")
                      for row in fileindex.scan([str(self.root)], 10, **kw))

    def test_scan_skips_app_bundles_and_library_packages(self):
        self._tree(["note.md", "Old Capy.app/Contents/Resources/icon.png", "Old Capy.app/Contents/Info.plist",
                    "Photos Library.photoslibrary/originals/a.jpg", "Kit.framework/Headers/kit.h"])
        self.assertEqual(self._scanned(), ["note.md"])

    def test_scan_keeps_only_documents_inside_code_projects(self):
        self._tree(["notes.txt", "proj/.git/HEAD", "proj/README.md", "proj/src/app.ts", "proj/docs/spec.pdf",
                    "proj/dist/README.md", "proj/dist/bundle.js", "web/package.json", "web/index.js",
                    "photos/beach.jpg"])
        self.assertEqual(self._scanned(), ["notes.txt", "photos/beach.jpg", "proj/README.md", "proj/docs/spec.pdf"])

    def test_scan_can_include_code_but_never_build_output(self):
        self._tree(["proj/Cargo.toml", "proj/src/main.rs", "proj/target/debug/out.txt"])
        self.assertEqual(self._scanned(index_code=True), ["proj/Cargo.toml", "proj/src/main.rs"])

    def test_a_root_that_looks_like_a_project_is_still_indexed(self):
        self._tree(["package.json", "letter.txt", "photo.png", "sibling/a.ts"])
        self.assertEqual(self._scanned(), ["letter.txt", "package.json", "photo.png", "sibling/a.ts"])

    def test_leaving_a_project_restores_full_indexing(self):
        self._tree(["a/proj/.git/HEAD", "a/proj/x.ts", "a/zz/y.ts", "b/z.ts"])
        self.assertEqual(self._scanned(), ["a/zz/y.ts", "b/z.ts"])

    def test_photo_rebuild_skips_denied_path_and_continues(self):
        allowed = self.root / "allowed.png"
        denied = self.root / "denied.png"
        for image in (allowed, denied):
            Image.new("RGB", (2, 2)).save(image)
        vision = Mock(name="test vision")
        vision.name = "fixture"
        vision.embed.return_value = [np.zeros(2, dtype=np.float32)]

        def check_policy(path):
            if Path(path) == denied:
                raise PermissionError("Denied fixture")

        with closing(sqlite3.connect(":memory:")) as db, \
                patch.object(imagesearch, "indexed_with", return_value="fixture"), \
                patch.object(fileindex.shieldpolicy, "require_local_path", side_effect=check_policy), \
                patch.object(power, "mode", return_value="full"), \
                patch.object(fileindex.Image, "open", wraps=Image.open) as read:
            db.row_factory = sqlite3.Row
            db.executescript("CREATE TABLE files(id, path, name, kind); CREATE TABLE chunks(file_id, idx, space, text, emb);")
            db.executemany("INSERT INTO files VALUES (?,?,?,'image')",
                           [(1, str(denied), denied.name), (2, str(allowed), allowed.name)])
            self.assertEqual(fileindex.refresh_image_vectors(db, {"files_roots": [str(self.root)]},
                                                           vision, threading.Event(), batch=1), 1)
            read.assert_called_once_with(str(allowed))
            self.assertEqual([r[0] for r in db.execute("SELECT file_id FROM chunks")], [2])

    def test_waiting_for_power_ends_on_shutdown(self):
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.return_value = True
        with patch.object(power, "mode", return_value="battery"):
            self.assertFalse(fileindex.wait_for_power({}, stop))
            stop.wait.assert_called_once()
