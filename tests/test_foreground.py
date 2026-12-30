"""Offline M6 scheduler and foreground request regressions, using a private loopback fixture."""
from contextlib import closing, nullcontext
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


def setUpModule():
    global foreground, mr, agent, convo
    tmp = tempfile.TemporaryDirectory(prefix="capy-m6-")
    unittest.addModuleCleanup(tmp.cleanup)
    env = patch.dict(os.environ, LOCALAPPDATA=tmp.name, USERPROFILE=tmp.name,
                     MYRECALL_ROOT=str(Path(tmp.name) / "MyRecall"))
    env.start()
    unittest.addModuleCleanup(env.stop)
    # Isolate app singletons while keeping native dependencies loaded for later suites.
    names = {file.stem for file in APP.glob("*.py")}
    previous = {name: sys.modules.pop(name) for name in names if name in sys.modules}

    def restore_modules():
        for name in names:
            sys.modules.pop(name, None)
        sys.modules.update(previous)

    unittest.addModuleCleanup(restore_modules)
    import foreground
    import myrecall as mr
    import agent
    import convo


class ForegroundTests(unittest.TestCase):
    def setUp(self):
        self.clock = Mock()
        self.clock.monotonic.return_value = 1000.0
        self.enterContext(patch.object(foreground, "time", self.clock))
        self.enterContext(patch.object(foreground, "_last", 0.0))
        self.assertEqual(foreground.snapshot(), {"active": False, "idle_seconds": 1000.0})
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp)
        self.enterContext(patch.dict(os.environ, MYRECALL_ROOT=self.tmp))
        self.cfg_path = self.root / "config.json"

    def serve(self, handler=None):
        if handler is None:
            handler = mr.make_handler({}, None, None, "fixture", threading.Event())
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.cfg_path.write_text(json.dumps({"web_port": self.port}), encoding="utf-8")
        (self.root / "data").mkdir(exist_ok=True)
        (self.root / "data" / "token.txt").write_text("fixture", encoding="ascii")
        return handler

    def http(self, path, method="GET", token="fixture", csrf="1"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        with closing(conn):
            conn.request(method, path, headers={"X-MyRecall-Token": token, "X-MyRecall": csrf})
            res = conn.getresponse()
            return res.status, res.read()

    def test_nested_overlapping_scopes_and_exception_cleanup(self):
        entered, release = threading.Event(), threading.Event()

        def overlap():
            with foreground.request():
                entered.set()
                release.wait(5)

        with self.assertRaises(BrokenPipeError), foreground.request():
            with foreground.request():
                t = threading.Thread(target=overlap)
                t.start()
                self.assertTrue(entered.wait(3))
            self.assertTrue(foreground.snapshot()["active"])
            raise BrokenPipeError()
        try:
            self.assertFalse(foreground.idle_for(0))
            self.clock.monotonic.return_value = 1010.0
        finally:
            release.set()
            t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(foreground.snapshot(), {"active": False, "idle_seconds": 0.0})
        self.clock.monotonic.return_value = 1013.0
        self.assertTrue(foreground.idle_for(3))
        self.assertFalse(foreground.idle_for(4))

    def test_live_http_auth_activity_and_passive_polls(self):
        entered, release = threading.Event(), threading.Event()
        h = mr.make_handler({}, None, None, "fixture", threading.Event())

        def route(handler, db, u):
            entered.set()
            release.wait(5)
            return handler._json({"ok": True})

        self.enterContext(patch.object(h, "_post_route", route))
        self.enterContext(patch.object(h, "_get_route", lambda self, *args: self._json({})))
        self.enterContext(patch.object(mr.LOCK, "locked", return_value=False))
        db = self.enterContext(patch.object(mr, "db"))
        self.serve(h)
        path = foreground.ACTIVITY_PATH
        self.assertEqual(self.http(path, token="wrong")[0], 403)
        self.assertEqual(json.loads(self.http(path)[1]), {"active": False, "idle_seconds": 1000.0})
        db.assert_not_called()
        for url in ("/api/status", "/api/voice/status", "/api/hub/inbox", "/api/web/live", "/app.js"):
            self.assertEqual(self.http(url)[0], 200)
        self.assertEqual(self.http("/api/chat", "POST", token="wrong")[0], 403)
        self.assertEqual(self.http("/api/chat", "POST", csrf="")[0], 403)
        responses = []
        t = threading.Thread(target=lambda: responses.append(self.http("/api/chat", "POST")[0]))
        t.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(json.loads(self.http(path)[1]), {"active": True, "idle_seconds": 0.0})
        finally:
            release.set()
            t.join(3)
        self.assertEqual(responses, [200])
        self.clock.monotonic.return_value = 1010.0

    def test_disconnected_response_clears_activity_and_closes_db(self):
        h = mr.make_handler({}, None, None, "fixture", threading.Event())
        request = object.__new__(h)
        request.headers = {"Host": "localhost", "X-MyRecall-Token": "fixture"}
        request.path = "/api/search?q=fixture"
        def disconnect(*unused):
            self.assertTrue(foreground.snapshot()["active"])
            raise BrokenPipeError
        request._get_route = disconnect
        with patch.object(mr.LOCK, "locked", return_value=False), patch.object(mr, "db") as db, \
                patch.object(mr.historydb, "grant", return_value=nullcontext()):  # private history needs a session grant
            with self.assertRaises(BrokenPipeError):
                request.do_GET()
            db.return_value.close.assert_called_once()
        self.assertEqual(foreground.snapshot(), {"active": False, "idle_seconds": 0.0})

    @unittest.skipUnless(sys.platform in ("win32", "darwin"), "\"Do it for me\" runs on Windows and macOS")
    def test_spoken_response_and_agent_thread_cover_real_work(self):
        voice = convo.Conversation()
        voice.ctx = {"cfg": {}, "locked": lambda: False, "agent_start": Mock()}
        entered, release = threading.Event(), threading.Event()

        def loop(run):
            entered.set()
            release.wait(5)

        def start_agent(task):
            self.assertTrue(foreground.snapshot()["active"])
            return mr.start_agent(task, {}, None)

        voice.ctx["agent_start"] = start_agent
        voice._say = Mock()
        voice._narrate_agent = Mock()
        with patch.object(agent, "CURRENT", None), patch.object(agent.AgentRun, "_loop", loop), \
                patch.object(mr, "agent_ctx", return_value={}):
            voice._respond("agent count the fixture tiles")
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(foreground.idle_for(0))
            finally:
                release.set()
                agent.CURRENT._thread.join(3)
        self.assertEqual(foreground.snapshot(), {"active": False, "idle_seconds": 0.0})


def tearDownModule():
    # pytest never runs unittest's module cleanups on its own; without this, the patches above leak into later files.
    unittest.case.doModuleCleanups()

if __name__ == "__main__":
    unittest.main()
