"""Exercise the installed opt-in through the normal app launcher on a never-displayed desktop."""
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback
from unittest.mock import patch
from uuid import uuid4

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
import smoke

ns = smoke.ns
sys.path.insert(0, str(smoke.ROOT / "app"))

DRIVER = r"""
(() => {
 const events = [];
 let posting = Promise.resolve();
 function record(e) {
   events.push(e);
   const body = JSON.stringify({events,visits});
   posting = posting.then(() => fetch('/_fixture/result', {method:'POST',
     headers:{'Content-Type':'application/json','X-MyRecall':'1'}, body}));
 }
 const visits = Number(localStorage.getItem('capyFixtureVisits') || 0) + 1;
 localStorage.setItem('capyFixtureVisits', visits);
 window.addEventListener('load', () => record('loaded'));
 chrome.webview.addEventListener('message', e => {
    const m = e.data;
    if (m.type === 'show') record('show '+m.view);
    if (m.type === 'prep' || m.type === 'hide') record(m.type);
 });
})();
"""


def require_private(tmp):
    desktop = os.environ["CAPY_OVERLAY_FIXTURE_DESKTOP"]
    assert ns.current_desktop() == desktop == "CapyRustOverlay-" + tmp.name[-32:]
    assert Path(os.environ["MYRECALL_ROOT"]).resolve().is_relative_to(tmp)
    assert os.environ["CAPY_OVERLAY_HOST"] == "rust"
    return desktop


def entry():
    import launch
    with patch.object(sys, "argv", [launch.__file__, "files"]):
        launch.main()


def exercise(tmp):
    desktop = require_private(tmp)
    import hubwin
    import nativeplatform as bridge
    assert hubwin._RUST and hubwin.OVERLAY_EXE == bridge.RUST_EXE
    gate = threading.Event()

    class GatedServer(ns.ThreadingHTTPServer):
        def finish_request(self, request, address):
            if gate.wait(15):
                super().finish_request(request, address)

    with (patch.object(ns, "DRIVER", DRIVER), patch.object(ns, "ThreadingHTTPServer", GatedServer),
          ns.fixture_service() as (port, token, seen)):
        root = ns.configure_fixture_hub(tmp, os.environ, port, token)
        assert root == hubwin.ROOT
        legacy = root / "data/overlay-webview2"
        legacy.mkdir()
        (legacy / "sentinel").write_bytes(b"legacy profile fixture")
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(tmp / "wrong-profile")
        cfg = {"web_port": port}
        observed = []

        def expect(next_events, visits=1):
            observed.extend(next_events)
            until = time.monotonic() + 12
            while time.monotonic() < until:
                got = seen["result"] or {}
                if got == {"events": observed, "visits": visits}:
                    return
                time.sleep(.02)
            raise AssertionError(f"Expected {observed}, visits={visits}; got {seen['result']}")

        def receiver():
            hwnd = bridge.rust_window()
            assert hwnd and hubwin.is_overlay(hwnd) and hubwin._windows()["overlay"] == hwnd
            pid = wt.DWORD()
            assert bridge._pid(hwnd, ct.byref(pid)) and pid.value
            return hwnd, pid.value

        def stop():
            hubwin.overlay_cmd("quit", cfg)
            until = time.monotonic()+5
            while bridge.rust_window():
                assert time.monotonic() < until, "receiver did not quit"
                time.sleep(.02)

        assert bridge.rust_window() is None
        hubwin.hide_hub()
        hubwin.overlay_cmd("quit", cfg)
        assert bridge.rust_window() is None
        # Match the incumbent C# instance's mutex on this unique test desktop.
        mutex = ns.winfn("kernel32", "CreateMutexW", wt.HANDLE, wt.LPVOID, wt.BOOL, wt.LPCWSTR)
        close = ns.winfn("kernel32", "CloseHandle", wt.BOOL, wt.HANDLE)
        shared = "Local\\MyRecall.Overlay" + desktop
        incumbent = ns.required(mutex(None, False, shared))
        try:
            try:
                entry()
            except OSError:
                pass
            else:
                raise AssertionError("launcher opened a second host over a C# incumbent")
            assert bridge.rust_window() is None
            assert not (root / "data/overlay-rust-webview2").exists()
        finally:
            ns.required(close(incumbent))
        try:
            entry()
            first = receiver()
            check = ns.required(mutex(None, False, shared))
            already_exists = ct.get_last_error() == 183
            ns.required(close(check))
            assert already_exists, "Rust must hold the C# exclusion mutex"
            # A cold show is still pending: HTTP responses have been withheld.
            hubwin.toggle_hub(cfg)
        finally:
            gate.set()
        expect(["loaded"])
        smoke.check_cloak(desktop, True)
        hubwin.overlay_prep()
        expect(["prep"])

        argv = [sys.executable, "-I", "-B", str(HERE), "--entry", str(tmp)]
        subprocess.run(argv, check=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        expect(["show files"])
        smoke.check_cloak(desktop, False)
        assert receiver() == first
        hubwin.toggle_hub(cfg)
        expect(["hide"])
        smoke.check_cloak(desktop, True)
        hubwin.toggle_hub(cfg, "files")
        hubwin.toggle_hub(cfg)
        expect(["show files", "hide"])
        smoke.check_cloak(desktop, True)
        hubwin.show_hub(cfg)
        expect(["show "])
        hubwin.hide_hub()
        expect(["hide"])
        assert receiver() == first
        stop()

        # Race two ordinary launchers against an absent host. They share one
        # receiver and one persisted fixture WebView profile across relaunch.
        seen["result"] = None
        callers = [subprocess.Popen(argv, creationflags=subprocess.CREATE_NO_WINDOW) for _ in range(2)]
        assert all(c.wait(timeout=15) == 0 for c in callers)
        until = time.monotonic()+15
        while time.monotonic() < until:
            got = seen["result"] or {}
            if got.get("visits") == 2 and "show files" in got.get("events", []):
                break
            time.sleep(.02)
        else:
            raise AssertionError("normal relaunch did not reuse its isolated profile")
        smoke.check_cloak(desktop, False)
        receiver()  # Rejects duplicate candidates.
        stop()
        assert list(legacy.iterdir()) == [legacy / "sentinel"]
        assert (legacy / "sentinel").read_bytes() == b"legacy profile fixture"
        assert not (tmp / "wrong-profile").exists()
        assert any((root / "data/overlay-rust-webview2").rglob("Preferences"))


def run():
    with ns.fixture_directory() as outer:
        tag = uuid4().hex
        tmp = outer / tag
        tmp.mkdir()
        env = ns.fixture_env(tmp)
        desktop = "CapyRustOverlay-" + tag
        env.update(CAPY_OVERLAY_HOST="rust", CAPY_OVERLAY_FIXTURE_DESKTOP=desktop)
        with ns.private_desktop(desktop), ns.component_process(
                [sys.executable, "-I", "-B", HERE, "--worker", tmp], env, tmp, desktop) as alive:
            until = time.monotonic()+90
            while alive():
                assert time.monotonic() < until, "private launcher worker timed out"
                time.sleep(.05)
            assert (tmp / "result").read_text() == "pass", (tmp / "result").read_text()
    print("PASS: installed launcher, pending show cancellation, private WebView profile, prep, fast toggles, independent and simultaneous callers, quit.")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        run()
    else:
        tmp = Path(sys.argv[2]).resolve(strict=True)
        require_private(tmp)
        if sys.argv[1] == "--entry":
            entry()
        else:
            assert sys.argv[1] == "--worker"
            try:
                exercise(tmp)
            except BaseException:
                (tmp / "result").write_text(traceback.format_exc())
                raise
            (tmp / "result").write_text("pass")
