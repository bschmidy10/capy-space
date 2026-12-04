"""HTTP access, request-size and content guards before History is opened."""
from contextlib import closing
import http.client
from http.server import ThreadingHTTPServer
from pathlib import Path
import sqlite3
import tempfile
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import myrecall as mr


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.lock = self.enterContext(patch.object(mr.LOCK, "locked", return_value=False))
        self.db = self.enterContext(patch.object(mr, "db", side_effect=AssertionError("opened History")))
        self.model = self.enterContext(patch.object(mr.trustedlocal, "chat"))
        self.enterContext(patch.object(mr, "utility_context", return_value={
            "grant_id": lambda: None if self.lock.return_value else b"fixture-only-grant",
            "unlocked": lambda: not self.lock.return_value,
        }))
        handler = mr.make_handler({}, None, None, "synthetic-token", threading.Event())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .03}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.headers = {"X-MyRecall-Token":"synthetic-token","X-MyRecall":"1","Content-Type":"application/json"}

    def request(self, headers, body=b'{"question":"Demo?","captured_at":123}'):
        c = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            c.request("POST", "/api/frame/4/question", body, headers)
            r = c.getresponse()
            r.read()
            return r.status
        finally:
            c.close()

    def test_authorize_before_open(self):
        for key in ("X-MyRecall", "X-MyRecall-Token"):
            self.assertEqual(self.request({k:v for k,v in self.headers.items() if k!=key}), 403)
        self.lock.return_value = True
        self.assertEqual(self.request(self.headers), 423)
        self.db.assert_not_called()
        self.model.assert_not_called()

    def test_image_binding_and_archive_free_lock_check(self):
        with closing(http.client.HTTPConnection(*self.server.server_address, timeout=3)) as connection:
            connection.request("GET", "/api/lock/status", headers=self.headers)
            response = connection.getresponse()
            self.assertEqual((response.status, response.read()), (200, b'{"locked": false}'))
        self.db.assert_not_called()
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(mr, "FRAMES", folder))
        self.enterContext(patch.object(mr, "decrypt", side_effect=bytes))
        (folder / "sample_t.bin").write_bytes(b"synthetic thumbnail")
        def disposable():
            db = sqlite3.connect(":memory:")
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE frames(id INTEGER, path TEXT, ts REAL)")
            db.execute("INSERT INTO frames VALUES(4, 'sample', 123.187)")
            return db
        self.db.side_effect = disposable
        for stamp, expected in (("123.187", 200), ("123.1", 409), ("bad", 409)):
            client = http.client.HTTPConnection(*self.server.server_address, timeout=3)
            try:
                client.request("GET", "/img/4_t?captured_at=" + stamp, headers=self.headers)
                result = client.getresponse()
                self.assertEqual(result.status, expected)
                self.assertEqual(result.read(), b"synthetic thumbnail" if expected == 200 else b"")
            finally:
                client.close()

    def test_enforce_size_and_type_before_open(self):
        self.assertEqual(self.request({**self.headers,"Content-Type":"text/plain"}), 415)
        self.assertEqual(self.request(self.headers, b"x"*16385), 413)
        self.assertEqual(self.request(self.headers, b"{"), 400)
        self.assertEqual(self.request({**self.headers, "Content-Length":"invalid"}, b""), 400)
        self.db.assert_not_called()
        self.model.assert_not_called()
