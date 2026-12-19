"""Offline M6 scheduler and foreground request regressions, using a private loopback fixture."""
from contextlib import closing, ExitStack, nullcontext, redirect_stderr, redirect_stdout
import http.client
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


def setUpModule():
    global foreground, mr, sim, q, agent, convo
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
    import sim
    import qualify_sim_replay as q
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
        self.assertTrue(q.capy_idle(1000))
        responses = []
        t = threading.Thread(target=lambda: responses.append(self.http("/api/chat", "POST")[0]))
        t.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(json.loads(self.http(path)[1]), {"active": True, "idle_seconds": 0.0})
            self.assertFalse(q.capy_idle(0))
        finally:
            release.set()
            t.join(3)
        self.assertEqual(responses, [200])
        self.assertFalse(q.capy_idle(10))
        self.clock.monotonic.return_value = 1010.0
        self.assertTrue(q.capy_idle(10))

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

    def test_auto_loop_checks_start_and_each_counted_model_decision(self):
        stop = threading.Event()
        self.enterContext(patch.object(sim, "_auto_context", None))
        self.enterContext(patch.object(sim, "_history", return_value=[]))
        self.enterContext(patch.object(sim, "_read", side_effect=lambda path, default, **kwargs: default))
        self.enterContext(patch.object(sim, "prune_traces"))
        os_idle, ac = Mock(return_value=2000), Mock(return_value=True)
        def wait(seconds):
            if seconds == 1200:
                stop.set()
            return stop.is_set()

        self.enterContext(patch.object(stop, "wait", side_effect=wait))
        model = Mock(return_value="fixture")
        calls, decisions, outcomes = {}, [], []
        active = threading.Event()

        def interactive_work():
            with foreground.request():
                active.set()
                # The foreground approval uses the same SIM model slot.
                acquired = sim._npu.acquire(timeout=2)
                outcomes.append(acquired)
                if acquired:
                    sim._npu.release()
            self.clock.monotonic.return_value += 601.0
            with sim._npu:
                sim._npu.notify_all()

        def round_(cfg, ctx):
            guarded = sim._counted_context(ctx, calls)["draft"]
            decisions.append(ctx["should_yield"]())
            with sim._npu:
                t = threading.Thread(target=interactive_work)
                t.start()
                active.wait(3)
                decisions.append(ctx["should_yield"]())
                guarded("fixture")
            t.join(3)
            ac.return_value = False
            decisions.append(ctx["should_yield"]())
            ac.return_value = True
            os_idle.return_value = 1
            decisions.append(ctx["should_yield"]())

        def make_ctx():
            return {"draft": model, "locked": lambda: False}

        round_mock = self.enterContext(patch.object(sim, "run_round", side_effect=round_))
        with foreground.request():
            sim.auto_loop(lambda: {}, make_ctx, os_idle, ac, stop)
        round_mock.assert_not_called()
        stop.clear()
        self.clock.monotonic.return_value = 1600.0
        sim.auto_loop(lambda: {}, make_ctx, os_idle, ac, stop)
        round_mock.assert_called_once()
        self.assertEqual(decisions, [False, True, True, True])
        self.assertEqual(outcomes, [True])
        model.assert_called_once_with("fixture")
        self.assertEqual(calls, {"draft": 1})

    def test_probe_absent_and_unknown_failures(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))  # Reserved but not listening.
            self.cfg_path.write_text(json.dumps({"web_port": sock.getsockname()[1]}), encoding="utf-8")
            if os.name != "nt":
                # macOS drops a connection to a bound socket that isn't listening (a timeout, not a refusal),
                # so free the port: nothing listening there is what "Capy is absent" looks like on a Mac.
                sock.close()
            self.assertTrue(q.capy_idle(600))
        self.cfg_path.write_text("invalid", encoding="utf-8")
        self.assertFalse(q.capy_idle(0))
        self.serve()
        token = self.root / "data" / "token.txt"
        token.write_text("wrong", encoding="ascii")
        self.assertFalse(q.capy_idle(0))
        token.unlink()
        self.assertFalse(q.capy_idle(0))
        token.write_text("fixture", encoding="ascii")
        for value in (None, {"active": 0, "idle_seconds": 100}, {"active": False, "idle_seconds": True},
                      {"active": False, "idle_seconds": float("inf")}, {"active": False, "idle_seconds": -1}):
            with self.subTest(value=value), patch.object(foreground, "snapshot", return_value=value):
                self.assertFalse(q.capy_idle(0))
        with patch.object(http.client.HTTPConnection, "connect", side_effect=TimeoutError):
            self.assertFalse(q.capy_idle(0))

    def test_background_cli_pauses_and_resumes_committed_trial(self):
        self.serve()
        self.enterContext(patch.object(q, "power_line", return_value="ac"))
        self.enterContext(patch.object(q, "idle_seconds", return_value=2000))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        path = self.root / "ledger.sqlite"
        args = ["--background-idle", "10", "--run", "foreground-fixture", "--ledger", str(path),
                "--pairs", "1", "--brief"]
        with foreground.request():
            self.assertEqual(q.main(args), 75)
        self.assertFalse(path.exists())
        self.clock.monotonic.return_value = 1010.0

        original = q.Scripted.answer
        with ExitStack() as work:
            def answer(engine, rule, visible):
                work.enter_context(foreground.request())
                return original(engine, rule, visible)

            with patch.object(q.Scripted, "answer", answer):
                self.assertEqual(q.main(args), 75)
        with closing(sqlite3.connect(path)) as db:
            first, = db.execute("SELECT id FROM trials").fetchall()
            self.assertEqual(db.execute("SELECT count(*) FROM pending").fetchone(), (0,))
        self.clock.monotonic.return_value = 1020.0
        self.assertEqual(q.main(args), 0)
        with closing(sqlite3.connect(path)) as db:
            self.assertIn(first, db.execute("SELECT id FROM trials").fetchall())
            self.assertGreater(db.execute("SELECT count(*) FROM trials").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM pending").fetchone(), (0,))



def tearDownModule():
    # pytest never runs unittest's module cleanups on its own; without this, the patches above leak into later files.
    unittest.case.doModuleCleanups()

if __name__ == "__main__":
    unittest.main()
