"""Offline bootstrap exchange and loaded-document accessibility regressions."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


@contextmanager
def bootstrap_server():
    # Exercise real root/asset handling. App APIs have synthetic replies only.
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, MYRECALL_ROOT=tmp,
                                                          LOCALAPPDATA=tmp, USERPROFILE=tmp):
        import myrecall
        token = secrets.token_urlsafe(32)
        base = myrecall.make_handler({}, None, None, token, threading.Event())
        seen = []
        assets = {"/" + p.name for p in (APP / "web").iterdir() if p.is_file()}
        shield = {"enabled": True, "healthy": True}
        replies = {"/api/status": {"ui_version": 1, "lock": {"locked": True}, "shield": shield,
                                   "paused": True, "frames": 0, "power": {}},
                   "/api/shield/status": shield, "/api/hub/prefs": {"briefing_auto": False},
                   "/api/hub/inbox": [], "/api/meetings": [], "/api/create/recent": [],
                   "/api/clips": [], "/api/timeline": [], "/api/files/search": []}

        class Fixture(base):
            def do_GET(self):
                path = urlsplit(self.path).path
                if path == "/" or path in assets or path == "/favicon.ico":
                    return super().do_GET()
                if self._authorized({}) and path in replies:
                    return self._json(replies[path])
                self._send(404, b"")

            def do_POST(self):
                self._send(404, b"")

            def _send(self, code, body, ctype="application/json", extra=None):
                if urlsplit(self.path).path == "/":
                    seen.append((code, token in self.path, token in (self.headers.get("Cookie") or "")))
                return super()._send(code, body, ctype, extra)

        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
            thread.start()
            try:
                yield server.server_port, token, seen
            finally:
                server.shutdown()
                thread.join()


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.port, self.token, self.seen = self.enterContext(bootstrap_server())

    def request(self, path, **headers):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=3)) as conn:
            conn.request("GET", path, headers=headers)
            res = conn.getresponse()
            return res.status, res.headers, res.read()

    def test_exchange_preserves_fields_and_repairs_stale_cookie(self):
        fields = "view=home&q=a%2Bb+%26+c&mode=files&overlay=1&x=&x=2"
        status, headers, body = self.request("/?%74=" + self.token + "&" + fields + "&t=discard",
                                             Cookie="myrecall=expired")
        self.assertEqual((status, body), (303, b""))
        self.assertTrue(headers["Location"] == "/?" + fields)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        cookie = SimpleCookie(headers["Set-Cookie"])["myrecall"]
        self.assertTrue(cookie.value == self.token and cookie["httponly"])
        self.assertEqual((cookie["samesite"], cookie["path"]), ("Strict", "/"))
        status, _, html = self.request(headers["Location"], Cookie="myrecall=" + cookie.value)
        self.assertEqual(status, 200)
        self.assertTrue(b"<html" in html.lower() and self.token.encode() not in html)

    def test_invalid_credentials_never_exchange(self):
        for target, headers in [
            ("/", {}),
            ("/?t=expired", {"Cookie": "myrecall=expired"}),
            ("/?t=%C3%A9", {}),
            ("/", {"Cookie": "othermyrecall=" + self.token}),
            ("/", {"Cookie": "myrecall=" + self.token + "!"}),
            ("/", {"X-MyRecall-Token": "expired"}),
            ("/?t=" + self.token, {"Host": "outside.invalid", "Cookie": "myrecall=" + self.token}),
        ]:
            status, response, _ = self.request(target, **headers)
            self.assertEqual(status, 403)
            self.assertIsNone(response["Location"])
            self.assertIsNone(response["Set-Cookie"])

    def test_root_only_recovery_and_header_precedence(self):
        valid = {"Cookie": "myrecall=" + self.token}
        self.assertEqual(self.request("/?t=", **valid)[1]["Location"], "/")
        self.assertEqual(self.request("/?t=expired", **valid)[1]["Location"], "/")
        self.assertEqual(self.request("/", **valid, **{"X-MyRecall-Token": "expired"})[0], 200)
        self.assertEqual(self.request("/", **valid, **{"X-MyRecall-Token": "\xff"})[0], 200)
        self.assertEqual(self.request("/", **{"X-MyRecall-Token": self.token})[0], 200)
        self.assertEqual(self.request("/", Cookie="myrecall=expired", **{"X-MyRecall-Token": self.token})[0], 403)
        self.assertEqual(self.request("/", Cookie="myrecall=expired!", **{"X-MyRecall-Token": self.token})[0], 403)
        self.assertEqual(self.request("/app.js?t=" + self.token, Cookie="myrecall=expired")[0], 403)

    @unittest.skipUnless(sys.platform == "win32", "Windows native smoke (qualification/native_smoke.py)")
    def test_edge_loaded_accessibility_and_refresh(self):
        from test_capyplugins_ui import PluginsBrowserTests as runtime
        runtime.setUpClass()
        sys.path.insert(0, str(APP.parent / "qualification"))
        import native_smoke as native
        origin = "http://127.0.0.1:" + str(self.port)
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            profile = tmp / "edge-profile"
            env = native.fixture_env(tmp)
            flags = [f for f in native.BROWSER_FLAGS if f != "--no-proxy-server"]
            argv = [runtime.config["browser"], *flags, "--edge-skip-compat-layer-relaunch",
                    "--headless=new", "--disable-gpu", "--remote-debugging-port=0",
                    "--proxy-server=http://blocked.invalid:80", "--proxy-bypass-list=<-loopback>;" + origin,
                    "--user-data-dir=" + str(profile), "about:blank"]
            desktop = "CapySmoke-" + secrets.token_hex(10)
            with native.private_desktop(desktop), native.component_process(argv, env, tmp, desktop) as running:
                port_file = profile / "DevToolsActivePort"
                deadline = time.monotonic() + 15
                while not port_file.is_file() and running() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(port_file.is_file(), "Isolated Edge debugging endpoint unavailable")
                port, endpoint = port_file.read_text().splitlines()
                self.assertTrue(port.isdigit() and endpoint.startswith("/devtools/browser/"))
                run = subprocess.run([runtime.node, "-e", EDGE], input=json.dumps({
                    "ws": "ws://127.0.0.1:" + port + endpoint, "port": self.port, "marker": self.token,
                }), env=dict(env, NODE_PATH=runtime.env["NODE_PATH"]), capture_output=True, text=True, timeout=45)
        # Emit only our own fixed checkpoint; browser errors may contain navigation inputs.
        self.assertEqual(run.returncode, 0, run.stdout if run.stdout in CHECKPOINTS else "Edge fixture failed")
        self.assertEqual(self.seen, [(303, True, False), (200, False, True), (200, False, True)])


CHECKPOINTS = ("launch", "navigate", "document", "links", "tree", "history", "refresh", "requests")

EDGE = r"""
const fs = require("fs");
const { chromium } = require("playwright");
const { ws, port, marker } = JSON.parse(fs.readFileSync(0, "utf8"));
const origin = "http://127.0.0.1:" + port;
const fields = "?view=home&mode=files&q=a%2Bb+%26+c&overlay=1";
let phase = "launch";
const check = ok => { if (!ok) throw Error(); };
(async () => {
  const browser = await chromium.connectOverCDP(ws, {timeout: 7000});
  try {
    const ctx = browser.contexts()[0];
    await ctx.addCookies([{url:origin, name:"myrecall", value:"expired", httpOnly:true, sameSite:"Strict"}]);
    let outside = 0, leaks = 0;
    await ctx.route("**/*", route => {
      if (new URL(route.request().url()).origin !== origin) { outside++; return route.abort(); }
      return route.continue();
    });
    const page = await ctx.newPage();
    page.on("request", r => {
      if ((!r.isNavigationRequest() && r.url().includes(marker)) ||
          (r.headers().referer || "").includes(marker)) leaks++;
    });
    phase = "navigate";
    const response = await page.goto(origin + "/?t=" + marker + "&" + fields.slice(1) + "#main");
    check(response.status() === 200 && response.request().redirectedFrom());
    phase = "document";
    const clean = origin + "/" + fields + "#main";
    check(page.url() === clean);
    check(await page.evaluate(key => !document.documentElement.outerHTML.includes(key) &&
      !document.cookie.includes(key) && document.querySelector("#main") !== null, marker));
    phase = "links";
    const links = await page.locator("a[href]").evaluateAll(nodes => nodes.map(n => n.href));
    check(links.includes(clean) && links.every(href => !href.includes(marker)));
    const cdp = await ctx.newCDPSession(page);
    phase = "tree";
    const { nodes } = await cdp.send("Accessibility.getFullAXTree");
    check(nodes.some(n => n.role?.value === "RootWebArea" &&
      n.properties?.some(p => p.name === "url" && p.value.value === clean)));
    check(nodes.some(n => n.role?.value === "link") && !JSON.stringify(nodes).includes(marker));
    phase = "history";
    const nav = await cdp.send("Page.getNavigationHistory");
    check(nav.entries[nav.currentIndex].url === clean);
    phase = "refresh";
    check((await page.reload()).status() === 200 && page.url() === clean);
    phase = "requests";
    check(outside === 0 && leaks === 0);
  } finally { await browser.close(); }
})().catch(() => {process.stdout.write(phase); process.exitCode = 1;});
"""


if __name__ == "__main__":
    unittest.main()
