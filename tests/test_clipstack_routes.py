"""The paste stack routes (/api/clips/stack): queued per unlock, popped in order, and refused while locked."""
from contextlib import closing
import http.client
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import clipstack  # noqa: E402
import myrecall as mr  # noqa: E402


class PasteStackRoutes(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(mr, "DB_PATH", root / "fixture.sqlite"))
        self.enterContext(patch.object(mr, "DATA", root))
        self.enterContext(patch.object(mr, "STATE_PATH", root / "state.json"))
        self.grant = b"fixture grant"
        self.enterContext(patch.object(mr.LOCK, "locked", side_effect=lambda cfg: self.grant is None))
        self.enterContext(patch.object(mr, "utility_context", return_value={"grant_id": lambda: self.grant,
                                                                           "unlocked": lambda: self.grant is not None}))
        mr.init_db()
        self.enterContext(patch.object(clipstack, "_ids", []))  # a fresh stack, whatever ran before
        self.enterContext(patch.object(clipstack, "_grant", None))
        server = ThreadingHTTPServer(("127.0.0.1", 0), mr.make_handler({"lock_with_hello": True}, Mock(), Mock(),
                                                                         "fixture", threading.Event()))
        self.addr = server.server_address
        self.addCleanup(server.server_close)
        runner = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
        runner.start()
        self.addCleanup(runner.join)
        self.addCleanup(server.shutdown)
        self.headers = {"X-MyRecall-Token": "fixture", "X-MyRecall": "1", "Content-Type": "application/json"}

    def request(self, method, route, body=None, headers=None):
        with closing(http.client.HTTPConnection(*self.addr, timeout=3)) as c:
            c.request(method, "/api/" + route, json.dumps(body).encode() if body is not None else None,
                      self.headers if headers is None else headers)
            response = c.getresponse()
            data = response.read()
            if response.getheader("Content-Type", "").startswith("application/json"):
                data = json.loads(data)
            return response.status, data

    def test_paste_stack_is_per_unlock_and_pops_in_order(self):
        self.assertEqual(self.request("GET", "clips/stack"), (200, {"ids": []}))
        self.assertEqual(self.request("POST", "clips/stack", {"ids": [3, 1, 3, 2]}), (200, {"ids": [3, 1, 2]}))
        for bad in ({"ids": "1"}, {"ids": [0]}, {"ids": [True]}, {"ids": list(range(1, 60))}, {"ids": [1], "x": 1}):
            self.assertEqual(self.request("POST", "clips/stack", bad)[0], 400)
        self.assertEqual(self.request("POST", "clips/stack/next", {}), (200, {"id": 3, "remaining": 2}))
        self.assertEqual(self.request("POST", "clips/stack/next", {"x": 1})[0], 400)
        self.assertEqual(self.request("POST", "clips/stack", {"ids": [1]}, {"X-MyRecall-Token": "fixture"})[0], 403)
        self.grant = None
        self.assertEqual(self.request("GET", "clips/stack")[0], 423)  # (a refused POST may reset the socket)
        self.grant = b"another unlock"
        self.assertEqual(self.request("GET", "clips/stack"), (200, {"ids": []}))
        self.assertEqual(self.request("POST", "clips/stack/next", {}), (200, {"id": None, "remaining": 0}))


if __name__ == "__main__":
    unittest.main()
