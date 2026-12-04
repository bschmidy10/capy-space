"""Windows component smoke. Run with venv/Scripts/python.exe -I -B from this repo.

--part ui, --part asr, or (default) all. --record publishes only the matching JSON.
All GUI windows use a private desktop. Headless Edge can diagnose a failed native overlay.
"""
import argparse
import base64
from contextlib import contextmanager, closing
import ctypes as ct
from ctypes import wintypes as wt
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit
import urllib.request
import uuid
import wave
from xml.sax.saxutils import escape

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
APP = ROOT / "app"
WEB = APP / "web"
HOST = ROOT / "overlay/MyRecallOverlay/Program.cs"
ALIAS = "nemotron-3.5-asr-streaming-0.6b"
QUESTION = "Repeat the component greeting."
ANSWER = "The component greeting is amber."
UTTERANCE = "The blue train arrives at noon."
# One synthetic pixel for the mini capture seam.
PIXEL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jBesAAAAASUVORK5CYII="
BROWSER_FLAGS = ["--disable-background-networking", "--disable-component-update", "--disable-sync",
                 "--disable-extensions", "--disable-breakpad", "--disable-crash-reporter", "--no-first-run",
                 "--no-default-browser-check", "--no-proxy-server", "--mute-audio",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
GIT = shutil.which("git") or str(Path(os.environ["ProgramFiles"]) / "Git/cmd/git.exe")


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def seconds(start):
    return round(time.perf_counter() - start, 3)


def fixture_env(tmp):
    profile = tmp / "profile"
    local = profile / "AppData/Local"
    paths = {"USERPROFILE": profile, "HOME": profile, "LOCALAPPDATA": local, "APPDATA": profile / "AppData/Roaming",
             "MYRECALL_ROOT": local / "MyRecall", "TEMP": tmp / "temp", "TMP": tmp / "temp",
             "DOTNET_CLI_HOME": tmp / "dotnet", "NUGET_PACKAGES": tmp / "packages"}
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, **{k: str(v) for k, v in paths.items()}, DOTNET_CLI_TELEMETRY_OPTOUT="1",
               DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1", MSBUILDDISABLENODEREUSE="1", NO_PROXY="*",
               CI="true", ORT_DISABLE_TELEMETRY="1")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
                 "WEBVIEW2_USER_DATA_FOLDER", "FOUNDRY_LOCAL_LIB_DIR"):
        env.pop(name, None)
    return env


DRIVER = r"""
(async () => {
  const wait = async (label, test) => {
    for (let i = 0; i < 200; i++) {
      const value = test(); if (value) return value;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    throw Error("Timed out waiting for " + label);
  };
  const native = !!window.chrome?.webview;
  let show = null, hostStep = null;
  if (native) chrome.webview.addEventListener("message", e => {
    if (e.data.type === "show" && !show) show = e.data;
    if (e.data.type === "fixture-step") hostStep = e.data.step;
  });
  localStorage.mrOnboarded = "1";
  localStorage.mrTheme = "dark";
  const frame = () => new Promise(requestAnimationFrame);
  async function step(name) {
    chrome.webview.postMessage("fixture-" + name);
    await wait(name, () => hostStep === name);
  }
  async function materials() {
    const root = document.documentElement, composer = document.querySelector("#hubform");
    async function refreshWithPreference(reduced) {
      const response = await fetch("/_fixture/transparency", {method:"POST",
        headers:{"Content-Type":"application/json","X-MyRecall":"1"}, body:JSON.stringify({reduced})});
      if (!response.ok) throw Error("Fixture appearance update failed");
      await refreshStatus();
      await frame(); await frame();
      const mediaReduced = matchMedia("(forced-colors: active), (prefers-reduced-transparency: reduce)").matches;
      if ((root.dataset.transparency === "reduced") !== (reduced === true || mediaReduced))
        throw Error("Unexpected transparency after /api/status: " + reduced);
    }
    const prop = (el, key, pseudo = null) => getComputedStyle(el, pseudo).getPropertyValue(key);
    const sheet = [...document.styleSheets].find(s => s.href && new URL(s.href).pathname === "/liquid.css");
    if (!sheet?.cssRules.length) throw Error("Shared liquid stylesheet did not load");
    const bg = document.querySelector("#ovbg");
    let fallback = root.dataset.transparency === "reduced";
    if (native && !fallback) {
      await wait("decoded native backdrop", () => document.body.classList.contains("overlay-backdrop"));
      if (!bg.style.backgroundImage.includes(BACKDROP) || !prop(bg, "background-image", "::after").includes("gradient"))
        throw Error("Missing native backdrop or space layer");
    }
    const filters = [composer, document.querySelector("header"), document.querySelector("#appNav")]
      .map(el => prop(el, "backdrop-filter"));
    if (native && filters.some(value => value !== "none")) throw Error("Redundant fullscreen blur");
    if (!fallback && !prop(composer, "background-image").includes("gradient")) throw Error("Missing glass composer");
    const times = [];
    let last = await frame();
    for (let i = 0; i < 24; ++i) { const now = await frame(); times.push(now - last); last = now; }
    times.sort((a, b) => a - b);
    if (native) {
      await step("glass");
      await step("warm");
      await wait("warm native backdrop", () => document.body.classList.contains("overlay-backdrop"));
    }
    await refreshWithPreference(true);
    if (root.dataset.transparency !== "reduced" || prop(composer, "backdrop-filter") !== "none" ||
        (bg && (prop(bg, "background-image") !== "none" || document.body.classList.contains("overlay-backdrop"))))
      throw Error("Windows transparency-off fallback did not take effect");
    const color = prop(composer, "background-color");
    const probe = document.createElement("canvas").getContext("2d");
    probe.fillStyle = color; probe.fillRect(0, 0, 1, 1);
    if (probe.getImageData(0, 0, 1, 1).data[3] !== 255) throw Error("Fallback composer is translucent: " + color);
    if (native) await step("opaque");
    await refreshWithPreference(false);
    await refreshWithPreference(true);
    await refreshWithPreference(null);  // older server omits the field
    if (native) {
      await step("contrast");
      await wait("forced colors", () => matchMedia("(forced-colors: active)").matches &&
        root.dataset.transparency === "reduced");
      if (prop(composer, "backdrop-filter") !== "none" || prop(bg, "background-image") !== "none")
        throw Error("Forced colors exposed the buffer");
    }
    return {stylesheet:"/liquid.css", initial_opaque:fallback, native_filters:filters, opaque_color:color,
      status_transparency:["reduced", "enabled", "legacy"],
      forced_colors:native, frame_samples:times.length, frame_median_ms:+times[12].toFixed(1),
      frame_p95_ms:+times[22].toFixed(1)};
  }
  try {
    if (native) await wait("native home handoff", () => show?.view === "home" && show.bg === BACKDROP);
    await wait("home composer and Shield status", () =>
      document.querySelector('#homeBtn[aria-current="page"]') &&
      document.querySelector('#shieldIndicator[data-state="on"]') && document.querySelector("#hubform #hubq"));
    const glass = await materials();
    document.querySelector("#hubq").value = QUESTION;
    document.querySelector("#hubform button[type=submit]").click();
    const answer = await wait("rendered question and reply", () => {
      const el = document.querySelector("#conv .msg.ai");
      return document.querySelector("#conv .msg.me")?.textContent === QUESTION &&
        el?.innerText.includes(ANSWER) && el.getBoundingClientRect().height > 0 && ANSWER;
    });
    await report({answer, page_title: document.title, bridge: native, overlay_class: document.body.classList.contains("overlay"),
      host_show: !!show, synthetic_backdrop: show?.bg === BACKDROP, shield: "on", glass});
  } catch(e) { await report({error: String(e), bridge: native, host_show: !!show, ready: document.readyState}); }
  async function report(value) {
    await fetch("/_fixture/result", {method:"POST", headers:{"Content-Type":"application/json","X-MyRecall":"1"}, body:JSON.stringify(value)});
    if (native) chrome.webview.postMessage("fixture-close");
    else window.close();
  }
})();
"""


def synthetic_backdrop():
    from PIL import Image
    band = Image.new("RGB", (2, 1), (12, 16, 34))
    band.putpixel((1, 0), (96, 116, 172))
    buffer = io.BytesIO()
    band.resize((32, 12), Image.Resampling.BILINEAR).save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


@contextmanager
def fixture_service():
    token = secrets.token_urlsafe(32)
    observed = {"requests": [], "result": None, "finished": threading.Event(), "transparency_reduced": False}
    assets = {"/" + p.name: p.read_bytes() for p in WEB.iterdir() if p.is_file()}
    driver = ("const QUESTION=" + json.dumps(QUESTION) + ", ANSWER=" + json.dumps(ANSWER)
              + ", BACKDROP=" + json.dumps(synthetic_backdrop()) + ";\n" + DRIVER).encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, data, kind, headers=None):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def auth(self):
            return (self.headers.get("Cookie") == "myrecall=" + token or self.headers.get("X-MyRecall-Token") == token)

        def do_GET(self):
            url = urlsplit(self.path)
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                return self.send_error(403)
            if url.path == "/" and parse_qs(url.query).get("t") == [token]:
                html = assets["/index.html"].replace(b"<head>", b'<head><script src="/_fixture/driver.js"></script>', 1)
                return self.reply(html, "text/html; charset=utf-8", {"Set-Cookie": f"myrecall={token}; HttpOnly; SameSite=Strict; Path=/",
                    "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'",
                    "Permissions-Policy": "microphone=(), camera=(), display-capture=()"})
            if not self.auth():
                return self.send_error(403)
            if url.path == "/_fixture/driver.js":
                return self.reply(driver, "text/javascript")
            if url.path in assets and url.path != "/index.html":
                mime = "text/javascript; charset=utf-8" if url.path.endswith(".js") else mimetypes.guess_type(url.path)[0]
                return self.reply(assets[url.path], mime or "application/octet-stream")
            protection = {"enabled": True, "healthy": True}
            responses = {"/api/status": {"paused": True, "frames": 0, "disk_mb": 0, "ui_version": 1,
                                          "retention_days": 1, "lock": {"locked": True}, "shield": protection},
                         "/api/shield/status": protection, "/api/create/recent": [],
                         "/api/hub/prefs": {"briefing_auto": False}, "/api/hub/inbox": [],
                         "/api/meetings": [], "/api/clips": [], "/api/timeline": [], "/api/prefs/all": {}}
            reduced = observed["transparency_reduced"]
            if reduced is not None:
                responses["/api/status"]["transparency_reduced"] = reduced
            if url.path in responses:
                return self.reply(json.dumps(responses[url.path]).encode(), "application/json")
            self.send_error(404)

        def do_POST(self):
            if (not self.auth() or self.headers.get("X-MyRecall") != "1"
                    or self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"):
                return self.send_error(403)
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 32768:
                return self.send_error(400)
            body = json.loads(self.rfile.read(size))
            if self.path == "/_fixture/transparency":
                if set(body) != {"reduced"} or not (body["reduced"] is None or type(body["reduced"]) is bool):
                    return self.send_error(400)
                observed["transparency_reduced"] = body["reduced"]
                return self.reply(b"{}", "application/json")
            if self.path == "/_fixture/result":
                observed["result"] = body
                self.reply(b"{}", "application/json")
                observed["finished"].set()
                return
            if self.path == "/api/webchat":
                ok = body.get("messages") == [{"role": "user", "content": QUESTION}] and body.get("web") is False
            elif self.path == "/api/quick":
                ok = body.get("q") == QUESTION and body.get("events") is True and "image" not in body
            else:
                return self.send_error(404)
            if not ok:
                return self.send_error(422)
            observed["requests"].append(self.path)
            self.reply(b'{"t":"The component greeting "}\n{"t":"is amber."}\n', "application/x-ndjson", {"X-Kind": "chat"})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            yield port, token, observed
        finally:
            server.shutdown()
            thread.join()


# CreateProcessW needs lpDesktop, which Python's Windows subprocess wrapper omits.
class Startup(ct.Structure):
    _fields_ = [("cb", wt.DWORD), ("reserved", wt.LPWSTR), ("desktop", wt.LPWSTR), ("title", wt.LPWSTR),
                ("geometry", wt.DWORD * 7), ("show", wt.WORD), ("reserved_size", wt.WORD),
                ("reserved_ptr", ct.c_void_p), ("stdin", wt.HANDLE), ("stdout", wt.HANDLE), ("stderr", wt.HANDLE)]


class ProcessInfo(ct.Structure):
    _fields_ = [("process", wt.HANDLE), ("thread", wt.HANDLE), ("pid", wt.DWORD), ("tid", wt.DWORD)]


class JobAccounting(ct.Structure):
    _fields_ = [("times", ct.c_int64 * 4), ("page_faults", wt.DWORD), ("total", wt.DWORD),
                ("active", wt.DWORD), ("terminated", wt.DWORD)]


def winfn(lib, name, result, *args):
    func = getattr(ct.WinDLL(lib, use_last_error=True), name)
    func.restype, func.argtypes = result, args
    return func


def required(value):
    if not value:
        raise ct.WinError(ct.get_last_error())
    return value


@contextmanager
def private_desktop(name):
    create = winfn("user32", "CreateDesktopW", wt.HANDLE, wt.LPCWSTR, wt.LPCWSTR, ct.c_void_p,
                   wt.DWORD, wt.DWORD, ct.c_void_p)
    desk = required(create(name, None, None, 0, 0x01ff, None))
    try:
        yield
    finally:
        winfn("user32", "CloseDesktop", wt.BOOL, wt.HANDLE)(desk)


def current_desktop():
    tid = winfn("kernel32", "GetCurrentThreadId", wt.DWORD)()
    desk = required(winfn("user32", "GetThreadDesktop", wt.HANDLE, wt.DWORD)(tid))
    buf = ct.create_unicode_buffer(256)
    size = wt.DWORD()
    required(winfn("user32", "GetUserObjectInformationW", wt.BOOL, wt.HANDLE, ct.c_int, ct.c_void_p,
                   wt.DWORD, ct.POINTER(wt.DWORD))(desk, 2, buf, ct.sizeof(buf), ct.byref(size)))
    return buf.value


def stop_fixture_job(job):
    terminate = winfn("kernel32", "TerminateJobObject", wt.BOOL, wt.HANDLE, wt.UINT)
    query = winfn("kernel32", "QueryInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int,
                  ct.c_void_p, wt.DWORD, ct.POINTER(wt.DWORD))
    required(terminate(job, 0))
    # Termination is asynchronous. The host can exit before the browser children
    # release their profile and cache files.
    info = JobAccounting()
    until = time.monotonic() + 8
    while True:
        required(query(job, 1, ct.byref(info), ct.sizeof(info), None))
        if not info.active:
            return
        check(time.monotonic() < until, "Fixture process tree did not finish terminating")
        time.sleep(.05)


@contextmanager
def component_process(argv, env, cwd, desktop=None):
    start = Startup()
    start.cb, start.desktop = ct.sizeof(start), desktop
    info = ProcessInfo()
    block = ct.create_unicode_buffer("\0".join(k + "=" + str(v) for k, v in sorted(env.items())) + "\0\0")
    cmd = ct.create_unicode_buffer(subprocess.list2cmdline([str(a) for a in argv]))
    create = winfn("kernel32", "CreateProcessW", wt.BOOL, wt.LPCWSTR, wt.LPWSTR, ct.c_void_p, ct.c_void_p,
                   wt.BOOL, wt.DWORD, ct.c_void_p, wt.LPCWSTR, ct.POINTER(Startup), ct.POINTER(ProcessInfo))
    close = winfn("kernel32", "CloseHandle", wt.BOOL, wt.HANDLE)
    wait = winfn("kernel32", "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
    job = required(winfn("kernel32", "CreateJobObjectW", wt.HANDLE, ct.c_void_p, wt.LPCWSTR)(None, None))
    try:
        required(create(str(argv[0]), cmd, None, None, False, 0x08000404, block, str(cwd), ct.byref(start), ct.byref(info)))
        assigned = winfn("kernel32", "AssignProcessToJobObject", wt.BOOL, wt.HANDLE, wt.HANDLE)(job, info.process)
        if not assigned:
            error = ct.WinError(ct.get_last_error())
            winfn("kernel32", "TerminateProcess", wt.BOOL, wt.HANDLE, wt.UINT)(info.process, 1)
            raise error
        resumed = winfn("kernel32", "ResumeThread", wt.DWORD, wt.HANDLE)(info.thread)
        check(resumed != 0xffffffff, "Could not resume component process")
        yield lambda: wait(info.process, 0) == 258
    finally:
        try:
            stop_fixture_job(job)
        finally:
            if info.process:
                wait(info.process, 4000)
                close(info.process)
                close(info.thread)
            close(job)

def replace_once(s, original, new):
    check(s.count(original) == 1, "Overlay source changed at seam: " + original[:60])
    return s.replace(original, new)


def build_host(tmp, env):
    project = tmp / "host"
    project.mkdir()
    src = HOST.read_text(encoding="utf-8-sig")
    a = src.index("    static Backdrop? Grab(Rectangle r)")
    b = src.index("    // Repeated box blur", a)
    src = src[:a] + f'    static Backdrop Grab(Rectangle r) => new("{synthetic_backdrop()}", .24, r, Environment.TickCount64);\n' + src[b:]
    src = replace_once(src, 'Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MyRecall")',
                       'Environment.GetEnvironmentVariable("MYRECALL_ROOT")!')
    src = replace_once(src, '@"Local\\MyRecall.Overlay"', '"' + uuid.uuid4().hex + '"')
    src = replace_once(src, "Screen.FromPoint(Cursor.Position)", "Screen.PrimaryScreen!")
    src = replace_once(src, "        Native.ForceForeground(Handle);\n        Activate();", "        // Fixture desktop only.")
    src = src.replace("Native.GetForegroundWindow()", "IntPtr.Zero")
    # Close just our own host after the UI result. No WM_COPYDATA, host enumeration or global keystrokes.
    src = replace_once(src, 'if (m == "hide") HideOverlay(true);', 'if (m == "hide") HideOverlay(false);')
    # Only the offline test build can capture its own rendered WebView or emulate a media feature.
    # The production WDA setting stays on. Neither command reads desktop pixels.
    src = replace_once(src, "    void OnMessage(", '''
    [DllImport("user32.dll")]
    static extern bool GetWindowDisplayAffinity(IntPtr hwnd, out uint affinity);
    async void OnMessage(''')
    src = replace_once(src, 'if (m == "hide") HideOverlay(false);', '''
        if (m == "fixture-close") {
            var ended = new TaskCompletionSource<bool>();
            web.CoreWebView2.Environment.BrowserProcessExited += (_, _) => ended.TrySetResult(true);
            web.Dispose();
            await Task.WhenAny(ended.Task, Task.Delay(5000));
            Application.Exit();
        } else if (m is "fixture-glass" or "fixture-opaque" or "fixture-contrast" or "fixture-warm") {
            string step = m.Substring(8);
            if (!GetWindowDisplayAffinity(Handle, out uint affinity) || affinity != 0x11) {
                Post(new { type = "fixture-step", step = "missing-window-affinity" });
                return;
            }
            if (step == "warm") {
                HideOverlay(false);
                Prep();
                for (int i = 0; i < 100 && !preppedPainted; i++) await Task.Delay(12);
                ShowOverlay("home");
            } else if (step == "contrast")
                await web.CoreWebView2.CallDevToolsProtocolMethodAsync("Emulation.setEmulatedMedia",
                    """{"features":[{"name":"forced-colors","value":"active"}]}""");
            else {
                using var png = File.Create(Path.Combine(Root, step + ".png"));
                await web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, png);
            }
            Post(new { type = "fixture-step", step });
        } else if (m == "hide") HideOverlay(false);''')
    src = replace_once(src, "ConfigureWebView(web.CoreWebView2);", '''
            ConfigureWebView(web.CoreWebView2);
            await web.CoreWebView2.CallDevToolsProtocolMethodAsync("Emulation.setEmulatedMedia",
                """{"features":[{"name":"forced-colors","value":"none"},{"name":"prefers-reduced-transparency","value":"no-preference"}]}""");''')
    (project / "Program.cs").write_text(src, encoding="utf-8")
    shutil.copyfile(HOST.with_name("HubOrigin.cs"), project / "HubOrigin.cs")
    ref_dir = ROOT / "overlay/bin"
    refs = "".join(f'<Reference Include="{lib}"><HintPath>{escape(str(ref_dir / (lib + ".dll")))}</HintPath></Reference>'
                   for lib in ("Microsoft.Web.WebView2.Core", "Microsoft.Web.WebView2.WinForms"))
    csproj = ('<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net9.0-windows</TargetFramework>'
              '<OutputType>WinExe</OutputType><UseWindowsForms>true</UseWindowsForms><Nullable>enable</Nullable>'
              '<ImplicitUsings>enable</ImplicitUsings><UseAppHost>false</UseAppHost><NuGetAudit>false</NuGetAudit>'
              '</PropertyGroup><ItemGroup>' + refs + '</ItemGroup></Project>')
    (project / "Host.csproj").write_text(csproj)
    nuget = project / "NuGet.Config"
    nuget.write_text('<configuration><packageSources><clear/></packageSources></configuration>')
    dotnet = shutil.which("dotnet")
    check(dotnet, "Installed dotnet SDK unavailable")
    build = subprocess.run([dotnet, "build", "Host.csproj", "--configfile", str(nuget), "--disable-build-servers",
                            "-p:UseSharedCompilation=false", "-o", "out"], cwd=project, env=env,
                           capture_output=True, text=True, timeout=120)
    check(build.returncode == 0, "Offline overlay build failed: " + (build.stdout + build.stderr)[-1400:])
    shutil.copyfile(ref_dir / "WebView2Loader.dll", project / "out/WebView2Loader.dll")
    return [dotnet, project / "out/Host.dll"]


def configure_fixture_hub(tmp, env, port, token):
    root = Path(env["MYRECALL_ROOT"]).resolve()
    check(root.is_relative_to(tmp) and root != tmp, "Expected a disposable hub installation")
    (root / "data").mkdir(exist_ok=True)
    (root / "data/token.txt").write_text(token, encoding="ascii")
    (root / "config.json").write_text(json.dumps({"web_port": port}), encoding="utf-8")
    return root


def rendered_glass(root, initial_opaque):
    from PIL import Image
    with Image.open(root / "glass.png") as glass, Image.open(root / "opaque.png") as opaque:
        check(glass.size == opaque.size and min(glass.size) >= 320, "Unexpected rendered WebView dimensions")
        size = glass.size
        first, last = (im.convert("RGB").resize((96, 64), Image.Resampling.BOX) for im in (glass, opaque))
    pairs = [(first.getpixel((x, y)), last.getpixel((x, y))) for y in range(64) for x in range(96)]
    changed = sum(max(abs(a-b) for a, b in zip(left, right)) > 8 for left, right in pairs) / len(pairs)
    dark = sum(max(left) < 52 for left, _ in pairs) / len(pairs)
    check(dark > .05, "No deep space background visible in the fullscreen composition")
    check(not initial_opaque and changed > .10, "The synthetic native backdrop did not change the rendered surface")
    return {"webview_px": list(size), "changed_sample_fraction":round(changed, 3), "dark_sample_fraction":round(dark, 3)}


def web_smoke(tmp, env, desktop, *, headless=False, window=False):
    check(desktop and desktop.startswith("CapySmoke-"), "A private smoke desktop is required")
    with fixture_service() as (port, token, seen):
        root = configure_fixture_hub(tmp, env, port, token)
        origin = f"http://127.0.0.1:{port}"
        url = origin + "/?t=" + token
        flags = [flag for flag in BROWSER_FLAGS if flag != "--no-proxy-server"]
        native = not (window or headless)
        if native:
            host = build_host(tmp, env)
            profile = tmp / "webview"
            env = dict(env, WEBVIEW2_USER_DATA_FOLDER=str(profile),
                       WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=subprocess.list2cmdline(flags))
            argv = [*host, "--url=" + url, "show", "home"]
        else:
            exe = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
            check(exe.is_file(), "Headless Edge not installed")
            profile = tmp / ("window" if window else "headless")
            argv = [exe, "--edge-skip-compat-layer-relaunch", *flags,
                    "--proxy-server=http://fixture-blocked.invalid:80", "--proxy-bypass-list=<-loopback>;" + origin,
                    "--user-data-dir=" + str(profile)]
            if window:
                argv.append("--app=" + url + "&view=home")
            else:
                argv += ["--headless=new", "--disable-gpu", url + "&view=home"]
        check(not profile.exists(), "Browser profile must start empty")
        with component_process(argv, env, tmp, desktop) as running:
            deadline = time.monotonic() + 60
            while not seen["finished"].wait(.15):
                check(running(), "Browser host exited before a UI result")
                check(time.monotonic() < deadline, f"Timed out waiting for rendered answer. Routes: {seen['requests']}")
            result = seen["result"]
            # Let the page and its browser finish the profile transaction before
            # dismantling the isolated job, including on a reported test failure.
            close_deadline = time.monotonic() + 7
            while running() and time.monotonic() < close_deadline:
                time.sleep(.05)
            check(result.get("answer") == ANSWER and seen["requests"] == ["/api/webchat"], f"Browser smoke failed: {result}")
            check(all(result[key] == native for key in ("bridge", "host_show", "overlay_class", "synthetic_backdrop")),
                  "Unexpected host coverage")
            if native:
                result["glass"].update(rendered_glass(root, result["glass"]["initial_opaque"]))
                log = (root / "data/overlay.log").read_text(encoding="utf-8")
                reveals = re.findall(r"show (\d+) ms \(([^)]+)\)", log)
                check(len(reveals) == 2 and reveals[1][1] == "prepped",
                      f"Cold and prepainted fullscreen handoffs expected: {reveals}")
                result["glass"].update(cold_reveal_ms=int(reveals[0][0]), cold_trigger=reveals[0][1],
                                       warm_reveal_ms=int(reveals[1][0]), display_affinity="WDA_EXCLUDEFROMCAPTURE")
        return dict(result, route="/api/webchat", engine="Edge app window" if window else "headless Edge" if headless else "WebView2",
                    native_host=native, original_host_sha256=digest(HOST.read_bytes()),
                    html_sha256=digest((WEB / "index.html").read_bytes()), hub_sha256=digest((WEB / "hub.js").read_bytes()),
                    temporary_profile=True, private_desktop=True,
                    host_fixture_changes=(['synthetic backdrop', 'isolated profile, log and mutex',
                                           'foreground lookup and forced activation disabled', 'rendered WebView PNG and accessibility emulation'] if native else []))


def mini_worker(tmp):
    name = os.environ["CAPY_DESKTOP"]
    check(name.startswith("CapySmoke-") and current_desktop() == name, "Mini worker is not on its fixture desktop")
    sys.path.insert(0, str(APP))
    sys.modules["mss"] = None
    import minibar
    minibar.nativeglass.glasswin.windows_appearance = lambda: (False, False, True)
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))
    called = []
    def shot():
        called.append(True)
        return PIXEL
    minibar._screenshot_data_url = shot
    root = minibar.tk.Tk()
    root.withdraw()
    try:
        bar = minibar.MiniBar(root)
        bar.show()
        root.update()
        check(bar.w.winfo_viewable() and bar.shot == PIXEL and called == [True], "Mini window or mock capture missing")
        bar.entry.insert(0, QUESTION)
        bar.entry.event_generate("<Return>")
        deadline = time.monotonic() + 8
        while True:
            root.update()
            text = bar.out.get("1.0", "end-1c")
            if not bar.busy and text == ANSWER:
                break
            check(time.monotonic() < deadline, f"Mini did not display answer: {text[:160]}")
            time.sleep(.02)
        return {"answer": text, "route": "/api/quick", "tk": root.tk.call("info", "patchlevel"),
                "screen_grab": "single synthetic pixel", "private_desktop_verified": True,
                "minibar_sha256": digest((APP / "minibar.py").read_bytes())}
    finally:
        root.destroy()


def mini_smoke(tmp, env, desktop):
    with fixture_service() as (port, token, seen):
        root = configure_fixture_hub(tmp, env, port, token)
        icon = root / "app/assets/icon-512.png"
        icon.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(APP / "assets" / icon.name, icon)
        env = dict(env, CAPY_DESKTOP=desktop)
        with component_process([sys.executable, "-I", "-B", SCRIPT, "--worker", "mini"], env, tmp, desktop) as running:
            end = time.monotonic() + 18
            while running():
                check(time.monotonic() < end, "Mini worker timeout")
                time.sleep(.05)
        result = json.loads((tmp / "mini.json").read_text())
        check(result["status"] == "pass", result.get("error", "Mini worker failed"))
        check(seen["requests"] == ["/api/quick"], "Expected one authenticated mini request")
        return result["evidence"]


def sapi_bytes(tmp, env):
    # SAPI via the offline .NET synthesizer. Select a memory stream before Speak.
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    ps = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$m = [IO.MemoryStream]::new()
try {
  $fmt = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
  $s.SetOutputToAudioStream($m, $fmt)
  $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,
    [System.Speech.Synthesis.VoiceAge]::NotSet, 0, [Globalization.CultureInfo]::GetCultureInfo('en-US'))
  $s.Speak($env:CAPY_UTTERANCE)
  $s.SetOutputToNull()
  [Console]::Write([Convert]::ToBase64String($m.ToArray()))
} finally { $s.Dispose(); $m.Dispose() }
"""
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", ps], env=dict(env, CAPY_UTTERANCE=UTTERANCE),
                            cwd=tmp, capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    check(result.returncode == 0, "SAPI WAV synthesis failed: " + result.stderr.decode(errors="replace")[:400])
    pcm = base64.b64decode(result.stdout, validate=True)
    wav = io.BytesIO()
    with wave.open(wav, "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    return wav.getvalue()


def asr_worker(tmp):
    from foundry_local_sdk import Configuration, FoundryLocalManager
    wav = sys.stdin.buffer.read()
    with wave.open(io.BytesIO(wav)) as source:
        check((source.getframerate(), source.getsampwidth(), source.getnchannels()) == (16000, 2, 1),
              "SAPI output must be 16 kHz mono signed 16-bit PCM")
        pcm = source.readframes(source.getnframes())
    check(any(pcm) and len(pcm) > 16000, "Synthetic WAV has no speech-length audio")
    cache = tmp / "models"
    sys.modules["sounddevice"] = None
    sys.path.insert(0, str(APP))
    import voice
    result = {"sapi_wav_sha256": digest(wav), "seconds_audio": round(len(pcm) / 32000, 2), "expected": UTTERANCE,
              "app_voice_sha256": digest((APP / "voice.py").read_bytes())}
    # A loopback fixture is the only catalog URL supplied. No public catalog,
    # service discovery, model download, or shared execution host is required.
    with fixture_service() as (port, _, _):
        config = Configuration(app_name="NativeCapySmoke", app_data_dir=str(tmp / "foundry"), model_cache_dir=str(cache),
                               logs_dir=str(tmp / "logs"), disable_nonessential_telemetry=True,
                               catalog_urls=[(f"http://127.0.0.1:{port}/asset-gallery/v1.0/models", None)])
        start = time.perf_counter()
        FoundryLocalManager.initialize(config)
        manager = FoundryLocalManager.instance
        try:
            models = manager.catalog.get_cached_models()
            model = next((m for m in models if ALIAS in m.id.lower()), None)
            if model is None or not model.is_cached:
                return dict(result, status="unavailable", is_cached=False, reason="Foundry did not find a cached ASR variant")
            check(Path(model.get_path()).resolve().is_relative_to(cache), "Foundry selected a model outside the fixture cache")
            result.update(model=model.id, is_cached=True, discovery_seconds=seconds(start))
            start = time.perf_counter()
            model.load()
            result["load_seconds"] = seconds(start)
            try:
                voice.VOICE.model = model
                start = time.perf_counter()
                transcript = voice.VOICE.transcribe(pcm)
                result.update(transcript=transcript, transcribe_seconds=seconds(start))
                expected = re.findall("[a-z]+", UTTERANCE.lower())
                actual = re.findall("[a-z]+", transcript.lower())
                result["status"] = "pass" if actual == expected else "fail"
                return result
            finally:
                start = time.perf_counter()
                model.unload()
                voice.VOICE.model = None
                result["unload_seconds"] = seconds(start)
        finally:
            manager.close()


def asr_smoke(tmp, env):
    wav = sapi_bytes(tmp, env)
    cache = Path(os.environ["USERPROFILE"]) / ".MyRecall/cache/models"
    models = sorted((cache / "Microsoft").glob(ALIAS + "-*"))
    if not models:
        return {"status": "unavailable", "reason": "No installed Nemotron ASR model directory",
                "sapi_wav_sha256": digest(wav)}
    source = models[0]
    check(source.is_dir() and not source.is_symlink(), "Unexpected cached model directory")
    destination = tmp / "models"
    start = time.perf_counter()
    shutil.copytree(source, destination / "Microsoft" / source.name)
    shutil.copyfile(cache / "foundry.modelinfo.json", destination / "foundry.modelinfo.json")
    copy_time = seconds(start)
    child = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "--worker", "asr"], input=wav, cwd=tmp, env=env,
                           capture_output=True, timeout=150, creationflags=subprocess.CREATE_NO_WINDOW)
    result_file = tmp / "asr.json"
    check(result_file.is_file(), f"ASR process exited {child.returncode}: {child.stderr[-240:].decode(errors='replace')}")
    result = json.loads(result_file.read_text())
    check(result["status"] == "pass", result.get("error", "ASR worker failed"))
    return dict(result["evidence"], cache_copy_seconds=copy_time)


def measure(fn, *args):
    start = time.perf_counter()
    try:
        evidence = fn(*args)
        return {"status": evidence.pop("status", "pass"), "seconds": seconds(start), **evidence}
    except Exception as exc:
        return {"status": "fail", "seconds": seconds(start), "error": f"{type(exc).__name__}: {exc}"}


@contextmanager
def fixture_directory():
    directory = tempfile.TemporaryDirectory(prefix="capy-native-")
    path = Path(directory.name).resolve()
    check(path.parent == Path(tempfile.gettempdir()).resolve() and path.name.startswith("capy-native-"),
          "Unexpected fixture directory")
    try:
        yield path
    finally:
        # Windows can briefly retain a browser cache file after the job drains.
        deadline = time.monotonic() + 30
        while True:
            try:
                directory.cleanup()
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (32, 33) or time.monotonic() >= deadline:
                    raise
                time.sleep(.5)


def run(part):
    check(subprocess.check_output([GIT, "-C", str(ROOT), "branch", "--show-current"]).strip() == b"capy-answer-context",
          "Wrong branch")
    report = {"utc": datetime.now(timezone.utc).isoformat(), "runner_sha256": digest(SCRIPT.read_bytes()), "part": part,
              "service": "isolated loopback fixture with deterministic streamed replies", "checks": {}}
    rows = report["checks"]
    with fixture_directory() as tmp:
        env = fixture_env(tmp)
        if part != "asr":
            desktop = "CapySmoke-" + uuid.uuid4().hex
            try:
                with private_desktop(desktop):
                    rows["mini"] = measure(mini_smoke, tmp, env, desktop)
                    rows["overlay"] = measure(web_smoke, tmp, env, desktop)
                    rows["window"] = measure(lambda: web_smoke(tmp, env, desktop, window=True))
                    if rows["overlay"]["status"] != "pass":
                        rows["headless"] = measure(lambda: web_smoke(tmp, env, desktop, headless=True))
            except OSError as exc:
                rows["overlay"] = {"status": "unavailable", "reason": str(exc)}
                rows.setdefault("mini", {"status": "unavailable", "reason": "Alternate desktop unavailable"})
        if part != "ui":
            rows["asr"] = measure(asr_smoke, tmp, env)
    report["passed"] = (part == "asr" or (rows["mini"]["status"] == "pass"
                         and rows["overlay"]["status"] == "pass" and rows.get("window", {}).get("status") == "pass"))
    if part != "ui":
        report["passed"] &= rows["asr"]["status"] == "pass"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--part", choices=["all", "ui", "asr"], default="all")
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--worker", choices=["mini", "asr"], help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        tmp = Path.cwd().resolve()
        check(tmp.name.startswith("capy-native-") and Path(os.environ["MYRECALL_ROOT"]) == tmp / "profile/AppData/Local/MyRecall",
              "Workers require a disposable fixture parent")
        try:
            item = {"status": "pass", "evidence": (mini_worker if args.worker == "mini" else asr_worker)(tmp)}
        except Exception as exc:
            item = {"status": "fail", "error": f"{type(exc).__name__}: {exc}"}
        (tmp / (args.worker + ".json")).write_text(json.dumps(item))
        return int(item["status"] != "pass")
    report = run(args.part)
    data = json.dumps(report, indent=2)
    if args.record:
        target = SCRIPT.parent / "results" / f"native-smoke-{args.part}.json"
        target.write_text(data + "\n", encoding="utf-8")
    print(data)
    return int(not report["passed"])


if __name__ == "__main__":
    sys.exit(main())
