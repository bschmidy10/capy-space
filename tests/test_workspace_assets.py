"""Exercise the installed HTTP allowlist for every resource referenced by the shell."""
import http.client
from contextlib import closing
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import myrecall


class ShellAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and "src" in attrs:
            self.urls[attrs["src"]] = "text/javascript"
        if tag == "link" and attrs.get("rel") in {"stylesheet", "icon"}:
            self.urls[attrs["href"]] = "text/css" if attrs["rel"] == "stylesheet" else "image/png"


class WorkspaceAssets(unittest.TestCase):
    def test_in_process_script_routes_without_network(self):
        import getroutes
        from types import SimpleNamespace
        from urllib.parse import urlparse

        shell = ShellAssets()
        shell.feed((myrecall.WEB_DIR / "index.html").read_text(encoding="utf-8"))
        handler = SimpleNamespace(_send=lambda code, data, mime: (code, data, mime))
        for path, expected in shell.urls.items():
            if expected == "text/javascript":
                with self.subTest(path=path):
                    code, data, mime = getroutes.get(handler, None, urlparse(path), {}, None, myrecall)
                    self.assertEqual((code, mime.split(";")[0]), (200, expected))
                    self.assertEqual(data, (myrecall.WEB_DIR / path[1:]).read_bytes())


    def test_authenticated_shell_serves_every_script_and_stylesheet(self):
        handler = myrecall.make_handler({}, None, None, "fixture", threading.Event())
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), handler))
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
        self.addCleanup(server.shutdown)

        def get(path, headers=None):
            with closing(http.client.HTTPConnection(*server.server_address, timeout=3)) as conn:
                conn.request("GET", path, headers=headers or {})
                res = conn.getresponse()
                return res.status, res.getheader("Content-Type", "").split(";")[0], res.read()

        headers = {"X-MyRecall-Token": "fixture"}
        with patch.object(myrecall, "db", side_effect=AssertionError("Static assets opened History")):
            code, mime, html = get("/", headers)
            self.assertEqual((code, mime), (200, "text/html"))
            shell = ShellAssets()
            shell.feed(html.decode("utf-8"))
            for entry in ("/clipboard-workspace.css", "/toolsview.js", "/tools-workspace.css", "/plugins-workspace.css", "/settings-workspace.css", "/workspace.css", "/navigation.css", "/theme.css", "/settings.js", "/toolbox.js", "/devicechecks.js", "/overlay-home.css", "/home-layout.js", "/overlay-home.js", "/tokens.css", "/keyboard.js", "/chat-history.css", "/chat-history.js", "/first-run.js"):
                self.assertIn(entry, shell.urls)
            for path, expected in shell.urls.items():
                with self.subTest(path=path):
                    self.assertTrue(path.startswith("/") and not path.startswith("//"))
                    self.assertEqual(get(path)[0], 403)
                    status, mime, body = get(path, headers)
                    self.assertEqual((status, mime), (200, expected))
                    self.assertTrue(body)
                    self.assertEqual(body, (myrecall.WEB_DIR / path[1:]).read_bytes())
