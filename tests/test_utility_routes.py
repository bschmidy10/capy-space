"""Exercise Capy's actual utility HTTP boundaries using synthetic inputs on loopback."""
from contextlib import ExitStack, closing
import http.client
from http.server import ThreadingHTTPServer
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import capyutilities  # noqa: F401 - loaded before the tests swap sys.modules entries
import shieldclient
import trustedlocal


class Boundaries(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"MYRECALL_ROOT": str(tmp), "LOCALAPPDATA": str(tmp)}))
        import myrecall as mr
        import shieldpolicy
        stack.enter_context(patch.object(shieldpolicy, "_STATE_PATH", tmp / "shield-policy.json"))
        stack.enter_context(patch.object(mr, "DATA", tmp))
        stack.enter_context(patch.object(mr, "db", side_effect=lambda: sqlite3.connect(":memory:")))
        self.locked = False
        stack.enter_context(patch.object(mr.LOCK, "locked", side_effect=lambda cfg: self.locked))
        stack.enter_context(patch.object(shieldclient, "ACCESS", shieldclient.ClientAccess()))
        self.chat = stack.enter_context(patch.object(trustedlocal, "chat", return_value="synthetic local answer"))
        self.picker = stack.enter_context(patch.object(mr, "pick_path", return_value="sample.txt"))
        server = ThreadingHTTPServer(("127.0.0.1", 0), mr.make_handler({}, None, None, "local-test", threading.Event()))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        self.port = server.server_port
        self.auth = {"X-MyRecall": "1", "X-MyRecall-Token": "local-test"}

    def request(self, path, body=None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        data = json.dumps(body).encode() if body is not None else None
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request("GET" if body is None else "POST", path, data, h)
            r = conn.getresponse()
            raw = r.read()
            return r.status, json.loads(raw) if r.getheader("Content-Type", "").startswith("application/json") else raw

    def test_appwide_shield_switch_and_external_link(self):
        switch = "/api/utilities/shield/set-protection"
        link = {"url": "https://fixture.invalid/article"}
        state = "/api/shield/status"
        self.assertEqual(self.request(state, headers=self.auth)[1], {"enabled": True, "healthy": True})
        self.assertEqual(self.request(switch, {"enabled": False})[0], 403)
        self.assertEqual(self.request(switch, {"enabled": "false"}, self.auth)[0], 400)
        self.locked = True
        self.assertEqual(self.request(switch, {"enabled": False}, self.auth)[0], 423)
        self.locked = False
        with patch("capyplatform.open_path") as handoff:
            self.assertEqual(self.request("/api/open-source-link", link, self.auth)[0], 403)
            handoff.assert_not_called()
            self.assertFalse(self.request(switch, {"enabled": False}, self.auth)[1]["enabled"])
            self.assertEqual(self.request("/api/open-source-link", {"url":"file:///private"}, self.auth)[0], 400)
            self.assertEqual(self.request("/api/open-source-link", link, self.auth)[0], 200)
            handoff.assert_called_once_with(link["url"])
            self.assertTrue(self.request(switch, {"enabled": True}, self.auth)[1]["enabled"])
            self.assertEqual(self.request("/api/open-source-link", link, self.auth)[0], 403)
            handoff.assert_called_once()

    def key(self):
        code, result = self.request("/api/utilities/shield/client-key", {}, self.auth)
        self.assertEqual(code, 200)
        return {"Authorization": "Bearer " + result["key"]}

    def test_session_and_csrf_gate_every_utility(self):
        for action in ("send/status", "find/status", "shield/client-key", "shield/image-preview",
                       "plugins/sports-status", "plugins/sports-games", "plugins/sports-settings"):
            path = "/api/utilities/" + action
            self.assertEqual(self.request(path, {})[0], 403)
            self.assertEqual(self.request(path, {}, {"X-MyRecall-Token": "local-test"})[0], 403)
            self.locked = True
            self.assertEqual(self.request(path, {}, self.auth)[0], 423)
            self.locked = False

    def test_open_idle_panel_does_not_starve_background_work(self):
        import foreground
        for action in ("send/status", "find/status", "plugins/sports-status", "plugins/sports-games"):
            with foreground.http_request("POST", f"/api/utilities/{action}"):
                self.assertFalse(foreground.snapshot()["active"])
        with foreground.http_request("POST", "/api/utilities/find/search"):
            self.assertTrue(foreground.snapshot()["active"])

    def test_agent_uses_find_for_structured_filename_queries(self):
        import capyfind
        import myrecall as mr
        # The web tools are independent and create a cache connection on import.
        with patch.dict(sys.modules, {"websearch": Mock()}):
            ctx = mr.agent_ctx({}, None)
        with patch.object(capyfind, "dispatch", return_value={"results": [
            {"path": "fixture.txt", "name": "fixture.txt", "kind": "file"}]}) as run:
            for query in ("ext:txt name:fix*", "folder:archive", "!dm:yesterday"):
                self.assertEqual(ctx["search_files"](query)[0]["preview"], "fixture.txt")
                self.assertEqual(run.call_args.args[:2], ("search", {"query": query, "limit": 12}))
                capyfind.compile_query(query, "name")

    def test_picker_never_sends_and_refuses_parameters(self):
        self.assertEqual(self.request("/api/utilities/send/pick-file", {}, self.auth), (200, {"path": "sample.txt"}))
        self.assertEqual(self.request("/api/utilities/send/pick-file", {"send": True}, self.auth)[0], 400)
        self.picker.assert_called_once_with("send-file")

    def test_client_key_is_separate_and_replacement_revokes_old_key(self):
        url = "/shield/v1/models"
        first = self.key()
        self.assertEqual(self.request(url, headers=self.auth)[0], 401)
        self.assertEqual(self.request(url, headers=first)[1]["data"][0]["id"], "capy-private")
        self.assertEqual(self.request(url, headers=dict(first, Origin="http://untrusted.example"))[0], 401)
        second = self.key()
        self.assertEqual(self.request(url, headers=first)[0], 401)
        self.assertEqual(self.request("/api/utilities/shield/client-key", {}, second)[0], 403)
        self.locked = True
        self.assertEqual(self.request(url, headers=second)[0], 423)
        self.locked = False
        self.assertEqual(self.request("/api/utilities/shield/client-revoke", {}, self.auth)[0], 200)
        self.assertEqual(self.request(url, headers=second)[0], 401)

    def test_text_bridge_rejects_tools_images_and_external_model(self):
        key = self.key()
        url = "/shield/v1/chat/completions"
        msg = {"model": "capy-private", "messages": [{"role": "user", "content": "private fixture"}]}
        for extra in ({"tools": []}, {"model": "cloud"}, {"messages": [{"role": "user", "content": [{"type": "image_url"}]}]}):
            self.assertEqual(self.request(url, dict(msg, **extra), key)[0], 400)
        self.chat.assert_not_called()
        self.assertEqual(self.request(url, msg, key)[1]["choices"][0]["message"]["content"], "synthetic local answer")
        code, raw = self.request(url, dict(msg, stream=True), key)
        self.assertEqual(code, 200)
        self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))

    def test_post_read_lock_does_not_return_private_reply(self):
        key = self.key()
        def during(*_):
            self.locked = True
            return "late sensitive answer"
        self.chat.side_effect = during
        code, result = self.request("/shield/v1/chat/completions",
            {"model": "capy-private", "messages": [{"role": "user", "content": "sample"}]}, key)
        self.assertEqual(code, 403)
        self.assertNotIn("late sensitive answer", str(result))

    def test_wrong_content_type_and_unknown_actions(self):
        self.assertEqual(self.request("/api/utilities/send/pick-file", {},
                                     dict(self.auth, **{"Content-Type": "text/plain"}))[0], 415)
        self.assertEqual(self.request("/api/utilities/unknown/do", {}, self.auth)[0], 404)
        self.picker.assert_not_called()


class TrustedEngine(unittest.TestCase):
    def test_concurrent_cold_starts_share_the_owned_process(self):
        import myrecall as mr
        import llmbackend
        import time
        ready = threading.Event()
        barrier = threading.Barrier(2)
        results = []
        process = Mock()
        process.poll.return_value = None
        def launch(*args, **kwargs):
            time.sleep(.025)
            ready.set()
            return process
        cfg = {"llm_url": "http://127.0.0.1:18181/v1", "llm_model": "local/fixture", "llm_autostart": True}
        def request():
            barrier.wait(timeout=4)
            results.append(mr.ensure_llm(cfg))
        with ExitStack() as stack:
            exe = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "llama-server.exe"
            exe.touch()
            stack.enter_context(patch.dict(mr.shieldlocal.ENGINES, {mr.shieldlocal.CHAT: (exe,)}))
            stack.enter_context(patch.object(mr.shieldlocal, "launch_inputs"))
            stack.enter_context(patch.object(mr, "_llm_proc", None))
            for field in ("_llm_power", "_llm_engine", "_llm_last"):
                stack.enter_context(patch.object(mr, field, [None]))
            stack.enter_context(patch.object(mr, "_port_open", side_effect=lambda _: ready.is_set()))
            stack.enter_context(patch.object(mr, "npu_power_mode", return_value="burst"))
            stack.enter_context(patch.object(llmbackend, "choose", return_value="llamacpp"))
            stack.enter_context(patch.object(llmbackend, "command", return_value=([str(exe)], {})))
            stack.enter_context(patch.object(llmbackend, "launch_files", return_value={}))
            popen = stack.enter_context(patch.object(mr.subprocess, "Popen", side_effect=launch))
            workers = [threading.Thread(target=request) for _ in range(2)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(5)
            self.assertEqual(results, [None, None])
            popen.assert_called_once()
            self.assertIs(mr._llm_proc, process)

    def test_remote_urls_rejected(self):
        for url in ("https://example.org/v1", "http://127.0.0.1:1234/v1?remote=1",
                    "http://user@localhost:1234/v1", "http://127.0.0.1:1234/other"):
            with self.subTest(url=url), self.assertRaises(PermissionError):
                trustedlocal.endpoint_port(url)

    @unittest.skipUnless(os.name == "nt", "Windows socket owner lookup")
    def test_unrelated_loopback_server_receives_zero_bytes(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            received = []
            def listen():
                with listener.accept()[0] as conn:
                    conn.settimeout(3)
                    received.append(conn.recv(2048))
            thread = threading.Thread(target=listen, daemon=True)
            thread.start()
            with self.assertRaisesRegex(PermissionError, "not a trusted"):
                trustedlocal.post(listener.getsockname()[1], "/v1/chat/completions", {"private": "canary"},
                                  [Path(sys.executable)], lambda: True, Mock(pid=os.getpid() + 1, poll=lambda: None))
            thread.join(4)
            self.assertEqual(received, [b""])

    @unittest.skipUnless(os.name == "nt", "Windows socket owner lookup")
    def test_witness_identifies_the_established_server_socket(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with socket.create_connection(listener.getsockname()) as client, listener.accept()[0]:
                pid, executable = trustedlocal._server_identity(client)
            self.assertEqual(pid, os.getpid())
            self.assertTrue(executable.is_file())
