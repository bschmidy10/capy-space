"""Offline protection regressions. Network dispatch uses memory sockets and synthetic records."""
import concurrent.futures
import http.client
import importlib
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


class PolicyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=temp.name, USERPROFILE=temp.name,
                                     MYRECALL_ROOT=str(self.root / "MyRecall")))
        import shieldpolicy
        self.policy = shieldpolicy
        self.path = self.root / "MyRecall" / "data" / "shield-policy.json"
        self.enterContext(patch.object(shieldpolicy, "_STATE_PATH", self.path))
        shieldpolicy.install()

    def test_default_corruption_and_repair(self):
        p = self.policy
        self.assertEqual(p.status(), {"enabled": True, "healthy": True})
        self.assertFalse(self.path.exists())
        self.assertEqual(p.revision(), "default")
        with self.assertRaises(ValueError):
            p.set_enabled(0)
        self.assertEqual(p.set_enabled(False), {"enabled": False, "healthy": True})
        first = p.revision()
        p.set_enabled(False)
        self.assertNotEqual(first, p.revision())
        for raw in (b"", b"{", b" " * 257, b'{"enabled":false}', b"null", b"\xff",
                    b'{"enabled":true,"enabled":false,"revision":"' + b"a"*32 + b'"}'):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                self.assertEqual(p.status(), {"enabled": True, "healthy": False})
                with self.assertRaises(PermissionError):
                    p.require_unprotected()
        with patch.object(Path, "open", side_effect=PermissionError):
            self.assertEqual(p.status(), {"enabled": True, "healthy": False})
        self.assertEqual(p.set_enabled(True), {"enabled": True, "healthy": True})

    def test_atomic_updates_and_independent_interpreter(self):
        p = self.policy
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            states = list(pool.map(lambda n: p.set_enabled(bool(n % 2)), range(24)))
        self.assertTrue(all(item["healthy"] for item in states))
        p.set_enabled(False)
        child = "import sys; sys.path.insert(0, sys.argv[1]); import shieldpolicy as p; print(p.enabled()); p.set_enabled(True)"
        result = subprocess.run([sys.executable, "-I", "-B", "-c", child, str(APP)], capture_output=True,
                                check=True, text=True, timeout=10)
        self.assertEqual(result.stdout.strip(), "False")
        self.assertTrue(p.enabled())
        writer = ("import sys; sys.path.insert(0, sys.argv[1]); import shieldpolicy as p; "
                  "assert all(p.set_enabled(bool(n % 2))['healthy'] for n in range(10))")
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            def launch(_):
                return subprocess.run([sys.executable, "-I", "-B", "-c", writer, str(APP)], capture_output=True,
                                      check=True, timeout=20)
            list(pool.map(launch, range(3)))
        self.assertTrue(p.status()["healthy"])

    def test_network_entry_points_and_direct_loopback(self):
        p = self.policy
        for event, args in (
            ("socket.getaddrinfo", ("fixture.invalid", 443, 0, 1, 0)),
            ("socket.gethostbyname", ("fixture.invalid",)),
            ("socket.connect", (object(), ("192.0.2.5", 80))),
            ("socket.sendto", (object(), ("224.0.0.167", 53317))),
            ("urllib.Request", ("https://fixture.invalid/x", None, {}, "GET")),
        ):
            with self.subTest(event=event), self.assertRaises(PermissionError):
                sys.audit(event, *args)
        sock = Mock()
        sock.getpeername.return_value = ("127.0.0.1", 18181)
        conn = http.client.HTTPConnection("127.0.0.1", 18181)
        conn.sock = sock
        conn.send(b"POST /v1/chat/completions HTTP/1.1\r\n\r\n")
        with self.assertRaises(PermissionError):
            conn.send(b"GET http://fixture.invalid/ HTTP/1.1\r\n\r\n")
        sock.getpeername.return_value = ("192.0.2.5", 18181)
        with self.assertRaises(PermissionError):
            conn.send(b"body")
        self.assertEqual(sock.sendall.call_count, 1)
        self.assertTrue(p.enabled())

    @unittest.skipUnless(hasattr(socket, "AF_UNIX") and os.name == "posix", "Unix sockets only")
    def test_mac_app_control_socket_is_the_only_local_socket_allowed(self):
        self.assertTrue(self.policy.enabled())
        data = self.path.parent
        data.mkdir(parents=True, exist_ok=True)
        short = Path(tempfile.mkdtemp(dir="/tmp"))  # sun_path is short; the other socket lives outside data/
        self.addCleanup(lambda: [f.unlink() for f in short.iterdir()] and None or short.rmdir())
        for path, allowed in ((data / "overlay.sock", True), (short / "overlay.sock", False),
                              (data / "other.sock", False)):
            with self.subTest(path=path.name, allowed=allowed):
                if len(str(path)) > 100:
                    self.skipTest("temporary folder too long for a Unix socket")
                server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.addCleanup(server.close)
                server.bind(str(path))
                server.listen(1)
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    if allowed:
                        client.connect(str(path))
                    else:
                        with self.assertRaises(PermissionError):
                            client.connect(str(path))
                path.unlink()
        # A look-alike address on another socket family is still outbound.
        with self.assertRaises(PermissionError):
            sys.audit("socket.connect", Mock(family=socket.AF_INET), str(data / "overlay.sock"))

    def test_unknown_peers_fail_closed(self):
        conn = http.client.HTTPConnection("127.0.0.1", 18200)
        conn.sock = Mock()
        for value in (None, "", (), ("127.0.0.1",), ("127.0.0.1", "18200"), object(), Mock()):
            with self.subTest(peer=value):
                conn.sock.getpeername.return_value = value
                with self.assertRaises(PermissionError):
                    conn.send(b"private fixture")
        conn.sock.getpeername.side_effect = RuntimeError("invalid mock")
        with self.assertRaises(PermissionError):
            conn.send(b"private fixture")
        conn.sock.sendall.assert_not_called()

    def test_reimports_share_the_guard_and_fixture_preference(self):
        p = self.policy
        with patch.dict(sys.modules):
            del sys.modules["shieldpolicy"]
            second = importlib.import_module("shieldpolicy")
            self.assertIs(second, p)
            self.enterContext(patch.object(p, "_STATE_PATH", self.root / "reload-fixture.json"))
            second.set_enabled(False)
            with patch.object(sys, "addaudithook", side_effect=AssertionError("duplicate hook")):
                importlib.reload(second).install()
                self.assertFalse(p.enabled())
                with p.unprotected_operation():
                    second.set_enabled(True)
                    with self.assertRaises(PermissionError):
                        sys.audit("socket.connect", object(), ("127.0.0.1", 80))

    def test_toggle_between_headers_and_private_body_on_reused_local_proxy(self):
        p = self.policy
        p.set_enabled(False)
        conn = http.client.HTTPConnection("127.0.0.1", 9000)
        conn.sock = Mock()
        conn.sock.sendall.side_effect = lambda _: p.set_enabled(True)
        with self.assertRaises(PermissionError), p.unprotected_operation():
            conn.request("POST", "/fixture", b"synthetic private body")
        writes = conn.sock.sendall.call_args_list
        self.assertEqual(len(writes), 1)
        self.assertNotIn(b"synthetic private body", writes[0].args[0])
        p.set_enabled(False)
        with p.unprotected_operation():
            p.set_enabled(True)
            p.set_enabled(False)
            with self.assertRaises(PermissionError):
                conn.send(b"stale")

    def test_approved_provider_pins_dns_peer_and_revalidates_at_body(self):
        p = self.policy
        host = "api.openai.com"
        # Use fake DNS, TCP and TLS; address selection and HTTP serialization are real.
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        conn = http.client.HTTPSConnection(host, context=tls, timeout=1)
        raw = Mock()
        target = ("8.8.8.8", 443)
        raw.getpeername.return_value = target
        def resolve(name, port, **kwargs):
            sys.audit("socket.getaddrinfo", name, port, 0, 1, 6)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", target)]
        raw.connect.side_effect = lambda addr: sys.audit("socket.connect", raw, addr)
        allowed = True
        def check():
            if not allowed:
                raise PermissionError("Preview revoked")
        def sent(_):
            nonlocal allowed
            allowed = False
        raw.sendall.side_effect = sent
        with patch.object(socket, "getaddrinfo", side_effect=resolve) as dns, patch.object(socket, "socket", return_value=raw), \
             patch.object(tls, "wrap_socket", return_value=raw) as wrap, p.approved_provider(conn, check):
            with self.assertRaises(PermissionError):
                sys.audit("socket.getaddrinfo", "unrelated.invalid", 443, 0, 1, 6)
            conn.connect()
            conn.auto_open = False
            with self.assertRaisesRegex(PermissionError, "Preview revoked"):
                conn.request("POST", "/v1/responses", b"fixed library fixture")
        dns.assert_called_once()
        raw.connect.assert_called_once_with(target)
        self.assertEqual(wrap.call_args.kwargs["server_hostname"], host)
        self.assertEqual(raw.sendall.call_count, 1)
        self.assertIsNone(conn.sock)

    def test_provider_rejects_mixed_private_dns_and_tunnels(self):
        p = self.policy
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        conn = http.client.HTTPSConnection("api.x.ai", context=ctx, timeout=1)
        for address in ("127.0.0.1", "10.0.0.1", "::1", "ff02::1", "169.254.169.254"):
            rows = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, 443)) for addr in ("8.8.8.8", address)]
            with self.subTest(address=address), patch.object(socket, "getaddrinfo", return_value=rows), \
                 patch.object(socket, "socket", side_effect=AssertionError("opened TCP")), \
                 self.assertRaises(PermissionError), p.approved_provider(conn, lambda: None):
                conn.connect()
        conn.set_tunnel("api.openai.com")
        with self.assertRaises(PermissionError), p.approved_provider(conn, lambda: None):
            self.fail("proxy tunnel")
        for host in ("127.0.0.1", "api.openai.com.example", "api.openai.com:444"):
            conn = http.client.HTTPSConnection(host, context=ctx)
            with self.assertRaises(PermissionError), p.approved_provider(conn, lambda: None):
                self.fail("arbitrary provider")

    @unittest.skipUnless(sys.platform == "win32", "UNC paths and drive types exist only on Windows")
    def test_network_paths_are_rejected_before_filesystem_lookup(self):
        p = self.policy
        p.set_enabled(True)
        with patch.object(Path, "lstat", side_effect=AssertionError("filesystem touched")):
            for path in (r"\\fixture.invalid\share\file", r"\\?\UNC\fixture.invalid\share\file"):
                with self.subTest(path=path), self.assertRaises(PermissionError):
                    p.require_local_path(path)
            with patch.object(p.ctypes.windll.kernel32, "GetDriveTypeW", return_value=4), self.assertRaises(PermissionError):
                p.require_local_path(r"Z:\fixture\doc.txt")
        p.require_local_path(self.root / "new file.txt")

    def test_search_and_ambient_briefing_keep_local_results(self):
        import briefing
        self.enterContext(patch.dict(sys.modules))
        sys.modules.pop("websearch", None)
        import websearch
        self.addCleanup(websearch.STORE.c.close)
        self.addCleanup(briefing._cache.clear)
        with patch.object(websearch._S, "get", side_effect=AssertionError("network")), \
             patch.object(websearch.POOL, "submit", side_effect=AssertionError("ambient job")):
            with self.assertRaises(PermissionError):
                websearch.fetch("https://fixture.invalid")
            with self.assertRaises(PermissionError):
                websearch.read("https://fixture.invalid")
            self.assertIsNone(websearch.lookup("summarize my fixture"))
            with self.assertRaises(websearch.PrivacyError):
                websearch.lookup("fixture", explicit=True)
            b = briefing.build({"web_home_city": "Fixture Town"}, {"unlocked": lambda: True, "name": lambda: "Test",
                               "reminders": lambda: [{"text": "fixture reminder"}], "day_summary": lambda: None}, intro=False)
            self.assertIn("fixture reminder", b["text"])
            self.assertEqual(b["cards"], [])
            with self.assertRaises(PermissionError), patch.object(briefing, "installed_engine") as child:
                briefing.engine_check({})
            child.assert_not_called()

    def test_agent_refuses_before_dns_and_after_approval(self):
        import agent
        run = object.__new__(agent.AgentRun)
        with patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS")):
            self.policy.set_enabled(False)
            self.assertIsNone(run._blocked("open_url", {"url": "https://fixture.invalid"}))
            self.policy.set_enabled(True)
            self.assertTrue(agent._bad_url("https://fixture.invalid"))
            for tool in agent.EXTERNAL_ACTIONS:
                self.assertTrue(run._blocked(tool, {}))
                with self.assertRaises(PermissionError):
                    run._execute(tool, {}, None)

    @unittest.skipUnless(sys.platform == "win32", "the Windows Click to Do panel (clicktodo.py); the Mac one is ClickToDo.swift")
    def test_clipboard_shell_and_calendar_handoffs(self):
        import clicktodo
        panel = object.__new__(clicktodo.ActionPanel)
        panel.status = Mock()
        with patch.object(clicktodo.os, "startfile", side_effect=AssertionError("OS handoff")), \
             patch.object(clicktodo.webbrowser, "open", side_effect=AssertionError("browser")), \
             patch.object(clicktodo, "copy_image", side_effect=AssertionError("clipboard")):
            for _, action in panel.entities("https://fixture.invalid test@fixture.invalid"):
                action()
            panel.clip("synthetic", "copied")
            panel.copy_img()
            panel.search_web()
            panel.search_recall()
            panel.finish_calendar()
        self.assertEqual(panel.status.configure.call_count, 7)

    def test_native_catalog_and_audio_gates_precede_sdk(self):
        import selfcheck
        import livecaptions
        import meetings
        import voice
        from queue import Queue
        with patch.dict(sys.modules, foundry_local_sdk=None):
            check = object.__new__(selfcheck.SelfCheck)
            # A Mac uses Apple's on-device recognizer, so there is no speech catalog for Shield to pause.
            self.assertEqual(check._speech()[0], "ok" if sys.platform == "darwin" else "warn")
            with self.assertRaises(PermissionError):
                check.check_models({})
            with self.assertRaises(PermissionError):
                voice.VOICE._ensure_model()
            with self.assertRaises(PermissionError):
                meetings.Recorder().start()
            with patch.object(livecaptions.threading, "Thread") as thread, \
                 patch.object(livecaptions, "run_caption_capture") as capture:
                engine = livecaptions.Engine({"captions_source": "mic"}, Queue())
                thread.reset_mock()  # The constructor registered its idle translation worker.
                engine.start()
                self.assertIn("Shield", engine.ui_q.get_nowait()[1])
                self.assertFalse(engine.running.is_set())
                thread.assert_not_called()
                capture.assert_not_called()

                # Queue an allowed Start, then replace the grant before its worker runs.
                self.policy.set_enabled(False)
                engine.start()
                work = thread.call_args.kwargs
                self.assertIs(work["args"][0], engine.running)
                self.assertEqual(work["args"][2], "mic")
                self.policy.set_enabled(True)
                self.policy.set_enabled(False)
                with patch.object(livecaptions.log, "exception"):
                    work["target"](*work["args"])
                self.assertIn("Shield", engine.ui_q.get_nowait()[1])
                self.assertFalse(engine.running.is_set())
                capture.assert_not_called()

    def test_lan_is_idle_and_stale_approval_is_rejected(self):
        import capysend
        ctx = {"data": self.root / "send", "unlocked": lambda: True}
        with patch.object(capysend, "Runtime", side_effect=AssertionError("LAN identity")), \
             patch.object(capysend, "interfaces", side_effect=AssertionError("enumerated adapters")):
            self.assertFalse(capysend.dispatch("status", {}, ctx)["running"])
            with self.assertRaises(PermissionError):
                capysend.dispatch("start", {"address": "192.168.0.1"}, ctx)
        self.assertFalse(ctx["data"].exists())
        self.policy.set_enabled(False)
        runtime = object.__new__(capysend.Runtime)
        runtime.policy_revision = self.policy.revision()
        runtime.unlocked = lambda: True
        runtime.closed = Mock(is_set=lambda: False)
        runtime.check()
        interrupt = capysend.TransferInterrupt(runtime.policy_revision)
        self.assertFalse(interrupt.is_set())
        self.policy.set_enabled(True)
        self.assertTrue(interrupt.is_set())
        self.policy.set_enabled(False)
        with self.assertRaises(PermissionError):
            runtime.check()


if __name__ == "__main__":
    unittest.main()

