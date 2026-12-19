"""Active Overlay integration with disposable targets, a synthetic local model and no user desktop."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import activecontext
import activemode
import myrecall as mr


@unittest.skipUnless(sys.platform in ("win32", "darwin"), "the Active Overlay runs on Windows and macOS")
class CompanionRoutes(unittest.TestCase):
    def setUp(self):
        self.cfg = {"hub_style": "active", "screen_aware": True}
        self.grant = b"session"
        self.stop = threading.Event()
        self.target = {"x": -45, "y": 27, "hwnd": 123, "pid": 987}
        self.body = {**self.target, "question": "What does this show?"}
        self.context = Mock()
        binding = activecontext._Binding(self.target)
        binding.text, binding.image = "Fixture label: amber", None
        self.context.question_messages = activecontext.question_messages
        self.context.BrowserUnavailable = activecontext.BrowserUnavailable
        self.context.capture.return_value = {"text": binding.text, "target": binding,
                                             "verify": self.context.verify, "source": "uia"}
        self.context.verify.return_value = None
        # The routes read the target through activecontext (Windows) or activecontext_mac; both get the fixture.
        self.enterContext(patch.dict(sys.modules, activecontext=self.context, activecontext_mac=self.context))
        self.companion = self.enterContext(patch.object(mr, "COMPANION"))
        self.companion.state.return_value = {"helper_pid": 111, "command": "idle", "command_id": 1}
        self.shield = self.enterContext(patch.object(mr.shieldpolicy, "enabled", return_value=False))
        self.lock = self.enterContext(patch.object(mr.LOCK, "locked", return_value=False))
        self.model = self.enterContext(patch.object(mr.trustedlocal, "chat", return_value="Amber."))
        self.start = self.enterContext(patch.object(mr, "start_agent"))
        self.enterContext(patch.object(mr, "utility_context", return_value={"grant_id": lambda: self.grant}))
        self.enterContext(patch.object(mr, "db", side_effect=AssertionError("companion opened the history database")))
        handler = mr.make_handler(self.cfg, None, None, "fixture-token", self.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .03}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, action, body=None, auth=True, csrf=True):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["X-MyRecall-Token"] = "fixture-token"
        if csrf:
            headers["X-MyRecall"] = "1"
        client = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            client.request("GET" if body is None else "POST", "/api/active-overlay/" + action,
                           json.dumps(body) if body is not None else None, headers)
            response = client.getresponse()
            data = response.read()
            return response.status, json.loads(data) if data.startswith(b"{") else {}
        finally:
            client.close()

    def test_gates_before_any_target_read(self):
        self.assertEqual(self.request("status", auth=False)[0], 403)
        self.assertEqual(self.request("ask", self.body, csrf=False)[0], 403)
        self.assertEqual(self.request("status")[1]["locked"], False)
        self.lock.return_value = True
        self.assertEqual(self.request("act", self.body)[0], 423)
        self.lock.return_value = False
        self.cfg["hub_style"] = "overlay"
        self.assertEqual(self.request("ask", self.body)[0], 409)
        self.cfg.update(hub_style="active", screen_aware=False)
        self.assertEqual(self.request("ask", self.body)[0], 403)
        self.cfg["screen_aware"] = True
        for key, bad in (("x", True), ("hwnd", -1), ("question", " "), ("pid", 2**32)):
            self.assertEqual(self.request("ask", {**self.body, key: bad})[0], 400)
        self.assertEqual(self.request("nested/ask", self.body)[0], 404)
        self.shield.return_value = True
        self.assertIn("Shield is on", self.request("act", self.body)[1]["error"])
        self.context.capture.assert_not_called()
        self.model.assert_not_called()
        self.start.assert_not_called()

    def test_ask_never_starts_an_agent_and_rechecks_before_return(self):
        self.assertEqual(self.request("ask", self.body), (200, {"answer": "Amber."}))
        prompt = self.model.call_args.args[-2]
        self.assertIn("amber", json.dumps(prompt))
        self.assertNotIn("amber", prompt[0]["content"])
        self.model.side_effect = lambda *_: (setattr(self, "grant", b"new session"), "old reply")[1]
        self.assertEqual(self.request("ask", self.body)[0], 403)
        self.start.assert_not_called()

    def test_changed_target_and_busy_agent(self):
        self.context.verify.side_effect = PermissionError("window changed")
        self.assertEqual(self.request("act", self.body)[0], 403)
        self.start.assert_not_called()
        self.context.verify.side_effect = None
        self.start.return_value = None
        self.assertEqual(self.request("act", self.body)[0], 409)
        self.assertEqual(self.start.call_args.args[0], self.body["question"])
        self.assertIsNotNone(self.start.call_args.kwargs["overrides"]["active_target"])

    def test_hold_round_trip_through_http_restores_saved_mode(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = directory / "config.json"
        self.enterContext(patch.object(mr, "CONFIG_PATH", config))
        for previous in ("window", "overlay"):
            with self.subTest(previous=previous):
                self.cfg.update(hub_style=previous)
                config.write_text(json.dumps({**self.cfg, "other": 42}), encoding="utf-8")
                result = self.request("toggle-mode", {})
                self.assertEqual(result, (200, {"enabled": True, "hub_style": "active"}))
                saved = json.loads(config.read_text(encoding="utf-8"))
                self.assertEqual((saved["hub_previous_style"], saved["other"]), (previous, 42))
                self.cfg.clear()
                self.cfg.update(saved)  # same semantics after restarting the service
                self.assertEqual(self.request("toggle-mode", {}), (200, {"enabled": False, "hub_style": previous}))
                self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["hub_style"], previous)
        self.assertEqual(self.companion.open.call_count, 2)
        self.assertEqual(self.companion.close.call_count, 2)
        self.model.assert_not_called()
        self.context.capture.assert_not_called()

    def test_hold_respects_lock_and_auth_and_recovers_from_startup_error(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = directory / "config.json"
        config.write_text('{"hub_style":"window"}', encoding="utf-8")
        self.enterContext(patch.object(mr, "CONFIG_PATH", config))
        self.cfg.update(hub_style="window")
        self.assertEqual(self.request("toggle-mode", {}, auth=False)[0], 403)
        self.assertEqual(self.request("toggle-mode", {}, csrf=False)[0], 403)
        self.lock.return_value = True
        self.assertEqual(self.request("toggle-mode", {})[0], 423)
        self.companion.open.assert_not_called()
        self.lock.return_value = False
        self.companion.open.side_effect = OSError("fixture")
        self.assertEqual(self.request("toggle-mode", {})[0], 503)
        self.assertEqual(self.cfg["hub_style"], "window")
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {"hub_style": "window"})

    def test_legacy_active_preference_restores_full_screen(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = directory / "config.json"
        config.write_text('{"hub_style":"active"}', encoding="utf-8")
        self.enterContext(patch.object(mr, "CONFIG_PATH", config))
        self.assertEqual(self.request("toggle-mode", {}), (200, {"enabled": False, "hub_style": "overlay"}))

    @unittest.skipUnless(sys.platform == "win32", "the Windows companion child (activemode.Companion)")
    def test_controller_registers_once_per_child(self):
        controller = activemode.Companion()
        process = Mock()
        process.poll.return_value = None
        with patch.object(activemode.subprocess, "Popen", return_value=process) as launch:
            controller.open(Path("fixture"))
            secret = launch.call_args.kwargs["env"]["CAPY_OVERLAY_INSTANCE"]
            with self.assertRaises(PermissionError):
                controller.register("wrong", 12)
            controller.register(secret, 12)
            with self.assertRaises(PermissionError):
                controller.register(secret, 13)
            controller.open(Path("fixture"), "toggle")
            launch.assert_called_once()
            self.assertEqual(controller.state(), {"helper_pid": 12, "command": "toggle", "command_id": 2})
            controller.close()
            process.terminate.assert_called_once()
            self.assertEqual(controller.state()["helper_pid"], 0)
