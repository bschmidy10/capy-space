"""AI app access: the MCP server other apps start (capymcp.py), Capy's side of it (aiaccess.py), approval per request,
the access log, and setting up Claude Desktop."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import aiaccess  # noqa: E402
import capymcp  # noqa: E402


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class ParseCallTests(unittest.TestCase):
    def test_accepts_a_plain_search(self):
        client, tool, args = aiaccess.parse_call({"client": "Claude <b>Desktop</b>", "tool": "search_files",
                                                  "arguments": {"query": "  lease   renewal "}})
        self.assertEqual(client, "Claude bDesktopb")  # markup characters are dropped from the shown name
        self.assertEqual((tool, args), ("search_files", {"query": "lease renewal", "limit": 5}))

    def test_screen_history_filters(self):
        _, _, args = aiaccess.parse_call({"tool": "search_screen_history",
                                          "arguments": {"query": "deck", "days": 7, "app": "Keynote", "limit": 3}})
        self.assertEqual(args, {"query": "deck", "limit": 3, "days": 7, "app": "Keynote"})

    def test_rejects_anything_else(self):
        bad = [
            {"tool": "delete_history", "arguments": {"query": "x"}},
            {"tool": "search_files", "arguments": {"query": ""}},
            {"tool": "search_files", "arguments": {"query": "x" * 301}},
            {"tool": "search_files", "arguments": {"query": "x", "limit": 50}},
            {"tool": "search_files", "arguments": {"query": "x", "limit": True}},
            {"tool": "search_files", "arguments": {"query": "x", "days": 3}},
            {"tool": "search_files", "arguments": {"query": "x", "path": "/etc"}},
            {"tool": "search_files", "arguments": {"query": "x"}, "extra": 1},
            ["search_files"],
        ]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(ValueError):
                aiaccess.parse_call(body)


class BrokerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.enc = lambda b: b"E" + b[::-1]
        self.dec = lambda b: b[1:][::-1]
        self.broker = aiaccess.Broker(self.data, self.enc, self.dec)

    def test_off_until_a_key_is_made_and_only_its_digest_is_saved(self):
        self.assertFalse(self.broker.enabled())
        key = self.broker.new_key()
        self.assertTrue(self.broker.authorized("Bearer " + key))
        self.assertFalse(self.broker.authorized("Bearer " + key + "x"))
        self.assertFalse(self.broker.authorized(key))
        self.assertNotIn(key, (self.data / "aiaccess.json").read_text())
        again = aiaccess.Broker(self.data)  # survives a restart
        self.assertTrue(again.authorized("Bearer " + key))
        newer = again.new_key()
        self.assertFalse(again.authorized("Bearer " + key))
        self.assertTrue(again.authorized("Bearer " + newer))
        again.turn_off()
        self.assertFalse(aiaccess.Broker(self.data).enabled())

    def test_allow_needs_a_live_unlock(self):
        request = self.broker.submit("Claude Desktop", "search_files", {"query": "x", "limit": 5})
        self.assertTrue(self.broker.decide(request.id, True, None))
        self.assertEqual(self.broker.wait(request, timeout=1), "denied")

    def test_no_answer_expires_and_turning_off_denies_whats_waiting(self):
        request = self.broker.submit("A", "search_files", {"query": "x", "limit": 5})
        self.assertEqual(self.broker.wait(request, timeout=0.05), "expired")
        self.assertFalse(self.broker.decide(request.id, True, b"g"))  # too late
        self.broker.new_key()
        request = self.broker.submit("A", "search_files", {"query": "x", "limit": 5})
        self.broker.turn_off()
        self.assertEqual(self.broker.wait(request, timeout=1), "denied")

    def test_a_few_requests_wait_at_most(self):
        held = [self.broker.submit("A", "search_files", {"query": str(i), "limit": 5}) for i in range(aiaccess.MAX_PENDING)]
        self.assertTrue(all(held))
        self.assertIsNone(self.broker.submit("A", "search_files", {"query": "more", "limit": 5}))
        self.assertEqual([r["query"] for r in self.broker.waiting()], ["0", "1", "2", "3"])

    def test_log_is_encrypted_bounded_and_the_summary_has_no_search_text(self):
        for i in range(aiaccess.LOG_LIMIT + 5):
            self.broker.record("Claude Desktop", "search_meetings", {"query": f"budget {i}"}, "allowed", 2)
        raw = (self.data / "aiaccess-log.bin").read_bytes()
        self.assertTrue(raw.startswith(b"E"))
        self.assertNotIn(b"budget", raw)
        reopened = aiaccess.Broker(self.data, self.enc, self.dec)
        rows = reopened.log()
        self.assertEqual(len(rows), aiaccess.LOG_LIMIT)
        self.assertEqual(rows[0]["query"], f"budget {aiaccess.LOG_LIMIT + 4}")  # newest first
        summary = reopened.summary()
        self.assertEqual(len(summary["requests"]), 50)
        self.assertNotIn("query", summary["requests"][0])
        self.assertEqual(summary["requests"][0]["what"], "Meeting notes")
        reopened.clear_log()
        self.assertEqual(reopened.log(), [])
        self.assertFalse((self.data / "aiaccess-log.bin").exists())


class HidePersonalTests(unittest.TestCase):
    TEXT = "Paid with 4111 1111 1111 1111, password: hunter22 and key sk-ant-" + "a" * 30 + " for Capy Space"
    ROWS = [{"title": "Call with Dana", "time": "Mon", "people": ["Dana Lee", "Omar Reyes"],
             "text": "Omar: mail Dana at dana@example.com or call +1 (202) 555-0180. " + TEXT}]

    def test_shield_off_hides_secrets_but_keeps_the_text(self):
        row = aiaccess.hide_personal(self.ROWS, "invoice", protected=False)[0]
        for secret in ("4111", "hunter22", "aaaaaaaaaa"):
            self.assertNotIn(secret, row["text"])
        self.assertIn("[CARD_1]", row["text"])
        self.assertIn("Capy Space", row["text"])  # the app's own name isn't a secret here
        self.assertIn("dana@example.com", row["text"])

    def test_shield_on_hides_people_and_contact_details_everywhere(self):
        row = aiaccess.hide_personal(self.ROWS, "invoice", ["Dana Lee", "Omar Reyes"])[0]
        text = json.dumps(row)
        for private in ("Dana", "Omar", "Reyes", "example.com", "555-0180", "4111", "hunter22"):
            self.assertNotIn(private, text)
        self.assertEqual(row["title"], "Call with [NAME_1]")
        self.assertEqual(row["people"], ["[NAME_1]", "[NAME_2]"])  # the same person keeps one label
        self.assertEqual(row["time"], "Mon")
        self.assertIn("Capy Space", text)

    def test_a_person_named_in_the_search_stays_visible(self):
        row = aiaccess.hide_personal(self.ROWS, "what did dana say", ["Dana Lee", "Omar Reyes"])[0]
        self.assertEqual(row["people"], ["Dana Lee", "[NAME_1]"])
        self.assertNotIn("dana@example.com", row["text"])


class _Handler:
    """The parts of myrecall's request handler aiaccess.handle uses."""

    @staticmethod
    def make(broker_ctx):
        from http.server import BaseHTTPRequestHandler

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                return aiaccess.handle(self, "GET", broker_ctx)

            def do_POST(self):
                return aiaccess.handle(self, "POST", broker_ctx)
        return H


@contextmanager
def serve(handler_cls):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler_cls) as server:
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            thread.join(5)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.broker = aiaccess.configure(Path(tmp.name))
        self.addCleanup(setattr, aiaccess, "BROKER", None)
        self.key = self.broker.new_key()
        self.grant = [b"session-1"]
        self.prompts = []
        self.runs = []

        def run(tool, args, grant):
            self.runs.append((tool, args, grant))
            return [{"name": "visa.pdf", "page": 2, "text": "Card 4111 1111 1111 1111 renews in May"}]
        self.ctx = {"show_prompt": lambda: self.prompts.append(1), "grant_id": lambda: self.grant[0],
                    "run": run, "stop": threading.Event(), "protected": lambda: True, "known_names": lambda: []}
        self.port = self.enterContext(serve(_Handler.make(self.ctx)))

    def post(self, body, key=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", aiaccess.BASE + "/call", body=json.dumps(body), headers={
                "Authorization": "Bearer " + (key or self.key), "Content-Type": "application/json", **(headers or {})})
            response = conn.getresponse()
            return response.status, json.loads(response.read() or b"{}")
        finally:
            conn.close()

    def call_and_answer(self, allow, body=None):
        result = {}
        thread = threading.Thread(target=lambda: result.update(zip(("status", "body"), self.post(
            body or {"client": "Claude Desktop", "tool": "search_files", "arguments": {"query": "visa renewal"}}))))
        thread.start()
        self.assertTrue(wait_for(lambda: self.broker.waiting()))
        waiting = self.broker.waiting()[0]
        self.assertEqual((waiting["client"], waiting["what"], waiting["query"]), ("Claude Desktop", "Files", "visa renewal"))
        self.assertEqual(self.runs, [])  # nothing is read before you answer
        if allow is not None:
            self.broker.decide(waiting["id"], allow, self.grant[0] if allow else None)
        thread.join(10)
        return result["status"], result["body"]

    def test_allowed_search_returns_scrubbed_results_and_is_logged(self):
        status, body = self.call_and_answer(True)
        self.assertEqual(status, 200)
        self.assertEqual(self.prompts, [1])
        self.assertEqual(self.runs, [("search_files", {"query": "visa renewal", "limit": 5}, b"session-1")])
        self.assertEqual(body["results"][0]["text"], "Card [CARD_1] renews in May")
        entry = self.broker.log()[0]
        self.assertEqual((entry["client"], entry["decision"], entry["results"], entry["query"]),
                         ("Claude Desktop", "allowed", 1, "visa renewal"))

    def test_denied_search_reads_nothing(self):
        status, body = self.call_and_answer(False)
        self.assertEqual(status, 403)
        self.assertIn("declined", body["error"])
        self.assertEqual(self.runs, [])
        self.assertEqual(self.broker.log()[0]["decision"], "denied")

    def test_no_answer_means_no(self):
        with patch.object(aiaccess, "APPROVAL_SECONDS", 0.2):
            status, body = self.call_and_answer(None)
        self.assertEqual(status, 403)
        self.assertIn("didn't answer", body["error"])
        self.assertEqual(self.runs, [])
        self.assertEqual(self.broker.log()[0]["decision"], "expired")

    def test_locking_after_allow_stops_the_search(self):
        def lock_then_run(tool, args, grant):
            self.grant[0] = None
            return [{"name": "x", "text": "secret"}]
        self.ctx["run"] = lock_then_run
        status, body = self.call_and_answer(True)
        self.assertEqual(status, 423)
        self.assertNotIn("secret", json.dumps(body))
        self.assertEqual(self.broker.log()[0]["decision"], "locked")

    def test_needs_the_key_and_refuses_browsers(self):
        args = {"tool": "search_files", "arguments": {"query": "x"}}
        self.assertEqual(self.post(args, key="capy-mcp-wrong")[0], 401)
        self.assertEqual(self.post(args, headers={"Origin": "https://evil.example"})[0], 401)
        self.assertEqual(self.post(args, headers={"Host": "evil.example"})[0], 401)
        self.broker.turn_off()
        self.assertEqual(self.post(args)[0], 401)
        self.assertEqual(self.broker.waiting(), [])
        self.assertEqual(self.prompts, [])

    def test_bad_arguments_never_reach_you(self):
        status, _ = self.post({"tool": "search_files", "arguments": {"query": "x", "limit": 99}})
        self.assertEqual(status, 400)
        self.assertEqual(self.prompts, [])


class BridgeTests(unittest.TestCase):
    """capymcp.py speaking MCP on one side and forwarding to Capy on the other."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.broker = aiaccess.configure(Path(tmp.name))
        self.addCleanup(setattr, aiaccess, "BROKER", None)
        self.key = self.broker.new_key()
        ctx = {"show_prompt": lambda: None, "grant_id": lambda: b"g", "stop": threading.Event(),
               "protected": lambda: True, "known_names": lambda: [],
               "run": lambda tool, args, grant: [{"time": "Thu Dec 17 2026, 3:04 PM", "app": "Slack",
                                                  "title": "#launch", "text": "Ship date moved to Jan 12"}]}
        self.port = self.enterContext(serve(_Handler.make(ctx)))
        self.out = io.StringIO()
        self.bridge = capymcp.Bridge(self.key, self.port, out=self.out)

    def messages(self):
        return [json.loads(line) for line in self.out.getvalue().splitlines()]

    def test_handshake_and_tool_list(self):
        self.bridge.handle_line(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-ai", "version": "0.1"}}}))
        self.bridge.handle_line(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.bridge.handle_line(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
        self.bridge.handle_line(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "nope"}))
        init, tools, unknown = self.messages()
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(init["result"]["serverInfo"]["name"], "capy-space")
        self.assertEqual(self.bridge.client, "Claude Desktop")
        self.assertEqual([t["name"] for t in tools["result"]["tools"]], list(aiaccess.TOOLS))
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools["result"]["tools"]))
        self.assertEqual(unknown["error"]["code"], -32601)

    def test_older_clients_get_their_version(self):
        self.bridge.handle_line(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                            "params": {"protocolVersion": "2024-11-05"}}))
        self.bridge.handle_line(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                                            "params": {"protocolVersion": "1999-01-01"}}))
        old, unknown = self.messages()
        self.assertEqual(old["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(unknown["result"]["protocolVersion"], capymcp.PROTOCOL_VERSIONS[0])

    def test_a_call_waits_for_your_answer_then_returns_text(self):
        self.bridge.client = "Claude Desktop"
        self.bridge.handle_line(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
            "name": "search_screen_history", "arguments": {"query": "ship date", "app": "Slack"}}}))
        self.bridge.handle_line(json.dumps({"jsonrpc": "2.0", "id": 8, "method": "ping"}))  # answered meanwhile
        self.assertTrue(wait_for(lambda: self.broker.waiting()))
        self.assertEqual(self.broker.waiting()[0]["app"], "Slack")
        self.assertEqual(self.messages(), [{"jsonrpc": "2.0", "id": 8, "result": {}}])
        self.broker.decide(self.broker.waiting()[0]["id"], True, b"g")
        self.assertTrue(wait_for(lambda: len(self.messages()) == 2))
        result = self.messages()[1]["result"]
        self.assertFalse(result["isError"])
        self.assertIn("Ship date moved to Jan 12", result["content"][0]["text"])
        self.assertIn("Slack · #launch", result["content"][0]["text"])
        self.assertEqual(result["structuredContent"]["results"][0]["app"], "Slack")

    def test_a_declined_call_is_a_tool_error(self):
        self.bridge.handle_line(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {
            "name": "search_meetings", "arguments": {"query": "budget"}}}))
        self.assertTrue(wait_for(lambda: self.broker.waiting()))
        self.broker.decide(self.broker.waiting()[0]["id"], False, None)
        self.assertTrue(wait_for(lambda: self.messages()))
        result = self.messages()[0]["result"]
        self.assertTrue(result["isError"])
        self.assertIn("declined", result["content"][0]["text"])

    def test_capy_not_running(self):
        bridge = capymcp.Bridge(self.key, 1, out=self.out)
        bridge.call(4, {"name": "search_files", "arguments": {"query": "x"}})
        result = self.messages()[0]["result"]
        self.assertTrue(result["isError"])
        self.assertIn("isn't running", result["content"][0]["text"])

    def test_runs_as_a_real_subprocess(self):
        import subprocess
        proc = subprocess.run([sys.executable, str(APP / "capymcp.py")], input="\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})]) + "\n",
            capture_output=True, text=True, timeout=20,
            env={**os.environ, "CAPY_MCP_KEY": self.key, "CAPY_PORT": str(self.port)})
        lines = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([m["id"] for m in lines], [1, 2])
        self.assertEqual(len(lines[1]["result"]["tools"]), 3)
        missing = subprocess.run([sys.executable, str(APP / "capymcp.py")], input="", capture_output=True, text=True,
                                 timeout=20, env={k: v for k, v in os.environ.items() if k != "CAPY_MCP_KEY"})
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(missing.stdout, "")


class ClaudeDesktopSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "Claude" / "claude_desktop_config.json"
        self.path.parent.mkdir()
        self.enterContext(patch.object(aiaccess, "claude_desktop_config_path", lambda: self.path))
        self.ctx = {"port": 18200, "python": sys.executable}

    def test_adds_capy_and_keeps_everything_else(self):
        self.path.write_text(json.dumps({"mcpServers": {"files": {"command": "npx"}}, "globalShortcut": "Ctrl+Space"}))
        aiaccess.install_claude_desktop("capy-mcp-abc", self.ctx)
        data = json.loads(self.path.read_text())
        self.assertEqual(data["globalShortcut"], "Ctrl+Space")
        self.assertEqual(data["mcpServers"]["files"], {"command": "npx"})
        capy = data["mcpServers"]["capy-space"]
        self.assertEqual(capy["args"], [str(APP / "capymcp.py")])
        self.assertEqual(capy["env"], {"CAPY_MCP_KEY": "capy-mcp-abc", "CAPY_PORT": "18200"})
        self.assertTrue(self.path.with_name(self.path.name + ".capy-backup").exists())
        self.assertEqual(aiaccess.claude_desktop_status(), {"installed": True, "connected": True})
        self.assertTrue(aiaccess.remove_claude_desktop())
        data = json.loads(self.path.read_text())
        self.assertEqual(set(data["mcpServers"]), {"files"})
        self.assertFalse(aiaccess.remove_claude_desktop())

    def test_creates_the_file_when_claude_has_none(self):
        aiaccess.install_claude_desktop("capy-mcp-abc", self.ctx)
        self.assertIn("capy-space", json.loads(self.path.read_text())["mcpServers"])

    def test_never_overwrites_a_file_it_cant_read(self):
        self.path.write_text("{ not json")
        with self.assertRaises(ValueError):
            aiaccess.install_claude_desktop("capy-mcp-abc", self.ctx)
        self.assertEqual(self.path.read_text(), "{ not json")

    def test_not_installed(self):
        with patch.object(aiaccess, "claude_desktop_config_path", lambda: None):
            with self.assertRaises(LookupError):
                aiaccess.install_claude_desktop("k", self.ctx)
            self.assertEqual(aiaccess.claude_desktop_status(), {"installed": False, "connected": False})


class ManageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.broker = aiaccess.configure(Path(tmp.name))
        self.addCleanup(setattr, aiaccess, "BROKER", None)
        self.enterContext(patch.object(aiaccess, "claude_desktop_config_path", lambda: None))
        self.grant = [b"g"]
        self.ctx = {"grant_id": lambda: self.grant[0], "port": 18200}

    def test_connect_status_decide_and_off(self):
        made = aiaccess.manage("ai-connect", {}, self.ctx)
        key = made["config"]["mcpServers"]["capy-space"]["env"]["CAPY_MCP_KEY"]
        self.assertTrue(self.broker.authorized("Bearer " + key))
        request = self.broker.submit("Cursor", "search_files", {"query": "q", "limit": 5})
        status = aiaccess.manage("ai-status", {}, self.ctx)
        self.assertTrue(status["enabled"])
        self.assertEqual(status["pending"][0]["client"], "Cursor")
        self.grant[0] = None
        with self.assertRaises(PermissionError):
            aiaccess.manage("ai-decide", {"id": request.id, "allow": True}, self.ctx)
        self.grant[0] = b"g"
        self.assertEqual(aiaccess.manage("ai-decide", {"id": request.id, "allow": True}, self.ctx)["pending"], [])
        self.assertEqual((request.decision, request.grant), ("allowed", b"g"))
        with self.assertRaises(LookupError):
            aiaccess.manage("ai-decide", {"id": request.id, "allow": False}, self.ctx)
        self.assertFalse(aiaccess.manage("ai-off", {}, self.ctx)["enabled"])
        self.assertFalse(self.broker.authorized("Bearer " + key))
        with self.assertRaises(ValueError):
            aiaccess.manage("ai-status", {"x": 1}, self.ctx)


class CapyServiceTests(unittest.TestCase):
    """Through myrecall's real request handler: the route, the unlock check and the searches it runs."""

    def test_route_and_search(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, MYRECALL_ROOT=tmp, LOCALAPPDATA=tmp, USERPROFILE=tmp):
            import myrecall
            handler = myrecall.make_handler({"web_port": 18200}, None, None, secrets.token_urlsafe(16), threading.Event())
            self.addCleanup(setattr, aiaccess, "BROKER", None)
            key = aiaccess.BROKER.new_key()
            seen = []

            def fake_search(embedder, tool, args, grant_id, grant):
                seen.append((tool, args, grant))
                return [{"title": "Budget review", "time": "Mon", "text": "Decided to cut travel"}]
            import hubwin
            with patch.object(myrecall.LOCK, "grant_id", lambda cfg: b"unlocked"), \
                    patch.object(hubwin, "show_hub"), \
                    patch.object(myrecall, "ai_search", fake_search), serve(handler) as port:
                result = {}

                def call():
                    conn = HTTPConnection("127.0.0.1", port, timeout=10)
                    conn.request("POST", "/shield/mcp/v1/call", body=json.dumps(
                        {"client": "Claude Desktop", "tool": "search_meetings", "arguments": {"query": "budget"}}),
                        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
                    r = conn.getresponse()
                    result.update(status=r.status, body=json.loads(r.read()))
                    conn.close()
                thread = threading.Thread(target=call)
                thread.start()
                self.assertTrue(wait_for(lambda: aiaccess.BROKER.waiting()))
                aiaccess.BROKER.decide(aiaccess.BROKER.waiting()[0]["id"], True, b"unlocked")
                thread.join(10)
                # the hub's own token doesn't open this endpoint, and this key doesn't open the hub
                conn = HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("GET", "/api/status", headers={"X-MyRecall-Token": key})
                self.assertEqual(conn.getresponse().status, 403)
                conn.close()
            self.assertEqual(result["status"], 200)
            self.assertEqual(result["body"]["results"][0]["text"], "Decided to cut travel")
            self.assertEqual(seen, [("search_meetings", {"query": "budget", "limit": 5}, b"unlocked")])

    def test_ai_search_reads_only_inside_the_grant(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, MYRECALL_ROOT=tmp, LOCALAPPDATA=tmp, USERPROFILE=tmp):
            import myrecall
            meeting = {"started": 1_766_000_000, "segments": []}
            with patch.object(myrecall, "files_passages", lambda e, q, k: [
                    {"name": "lease.pdf", "page": 3, "mtime": 1_766_000_000, "text": "Rent is due on the 1st", "path": "/x"}] * 9), \
                    patch.object(myrecall.meetings, "search", lambda q, limit: [
                        {"id": "a" * 12, "title": "Rent call", "status": "done", "people": ["Dana"]},
                        {"id": "b" * 12, "title": "Still processing", "status": "processing"}]), \
                    patch.object(myrecall.meetings, "load", lambda mid: meeting), \
                    patch.object(myrecall.meetings, "ask_context", lambda m, q, budget_words: "Agreed to pay early"):
                files = myrecall.ai_search(None, "search_files", {"query": "rent", "limit": 2}, lambda: b"g", b"g")
                self.assertEqual(len(files), 2)
                self.assertEqual(set(files[0]), {"name", "page", "modified", "text"})  # no full paths
                notes = myrecall.ai_search(None, "search_meetings", {"query": "rent", "limit": 5}, lambda: b"g", b"g")
                self.assertEqual([(n["title"], n["people"], n["text"]) for n in notes], [("Rent call", ["Dana"], "Agreed to pay early")])
                with self.assertRaises(myrecall.historydb.Locked):
                    myrecall.ai_search(None, "search_files", {"query": "rent", "limit": 2}, lambda: None, b"g")


if __name__ == "__main__":
    unittest.main()
