"""Offline WebView2 candidate rehearsal. Both the hub and the backdrop use fixture data."""
import argparse
from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as wt
import json
from pathlib import Path

import sys
import threading
import time
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "qualification"), str(ROOT / "native/overlay")]
from stage_candidate import image_pair, write_pair
import native_smoke as ns

DRIVER = r"""
(() => {
 const bridge = chrome.webview;
 const pause = () => new Promise(resolve => setTimeout(resolve, 30));
 async function wait(f) { for (let i=0;i<240;i++) { if (f()) return; await pause(); } throw Error("DOM timeout"); }
 async function report(stage) {
   await fetch("/_fixture/result", {method:"POST",headers:{"Content-Type":"application/json","X-MyRecall":"1"},
                                     body: JSON.stringify({stage})});
 }
 bridge.addEventListener("message", async e => {
   const m = e.data || {};
   try {
     if (m.type === "hide") return report("hidden");
     if (m.type === "prep") { await wait(() => document.body.classList.contains("overlay-backdrop") ||
               document.documentElement.dataset.transparency === "reduced"); return report("prepared"); }
     if (m.type !== "show") return;
     if (m.view === "files") {
       await wait(() => document.getElementById("findQuery") || document.querySelector('[data-nav="files"][aria-current="page"]') ||
                  document.querySelector('[data-nav="files"].on'));
       return report("files");
     }
     if (m.view !== "home" || !m.bg.startsWith("data:image/png;base64,")) throw Error("initial handoff");
     await wait(() => document.querySelector("#hubform #hubq") && document.querySelector('#shieldIndicator[data-state="on"]'));
     document.querySelector("#hubq").value = QUESTION;
     document.querySelector("#hubform button[type=submit]").click();
     await wait(() => document.querySelector("#conv .msg.me")?.textContent === QUESTION &&
              document.querySelector("#conv .msg.ai")?.innerText.includes(ANSWER) &&
              document.querySelector("#conv .msg.ai").getBoundingClientRect().height > 0);
     await report("answer");
   } catch (e) { await report("error "+String(e)); }
 });
})();
"""

def stage(candidate, tmp):
    dest = tmp / "candidate"
    dest.mkdir()
    write_pair(image_pair(candidate), dest)
    return dest / "capy-overlay.exe"


@contextmanager
def inspect_private_desktop(name):
    """Attach this fresh inspector thread only. Never select the input desktop."""
    tid = ns.winfn("kernel32", "GetCurrentThreadId", wt.DWORD)()
    original = ns.required(ns.winfn("user32", "GetThreadDesktop", wt.HANDLE, wt.DWORD)(tid))
    handle = ns.required(ns.winfn("user32", "OpenDesktopW", wt.HANDLE, wt.LPCWSTR, wt.DWORD,
                                  wt.BOOL, wt.DWORD)(name, 0, False, 0x00c3))
    bind = ns.winfn("user32", "SetThreadDesktop", wt.BOOL, wt.HANDLE)
    try:
        ns.required(bind(handle))
        ns.check(ns.current_desktop() == name and name.startswith("CapyRustOverlay-"), "private desktop required")
        yield
    finally:
        ns.required(bind(original))
        ns.required(ns.winfn("user32", "CloseDesktop", wt.BOOL, wt.HANDLE)(handle))


def native_state(name):
    # Only the exact candidate class on the unique fixture desktop.
    from concurrent.futures import ThreadPoolExecutor
    def read():
        with inspect_private_desktop(name):
            hwnd = ns.required(ns.winfn("user32","FindWindowW",wt.HWND,wt.LPCWSTR,wt.LPCWSTR)(
                "CapySpace.RustOverlay.1","Capy Space"))
            cloak, affinity = wt.DWORD(), wt.DWORD()
            hr = ns.winfn("dwmapi","DwmGetWindowAttribute",ct.c_long,wt.HWND,wt.DWORD,ct.c_void_p,wt.DWORD)(
                hwnd,14,ct.byref(cloak),4)
            ns.check(hr == 0,"cannot verify candidate cloaking")
            ns.required(ns.winfn("user32","GetWindowDisplayAffinity",wt.BOOL,wt.HWND,ct.POINTER(wt.DWORD))(
                hwnd,ct.byref(affinity)))
            return cloak.value, affinity.value
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(read).result()


def check_cloak(name, hidden):
    deadline = time.monotonic() + 3
    while True:
        cloaked, affinity = native_state(name)
        ns.check(affinity == 0x11, "capture exclusion missing")
        # The compositor can apply other cloak bits to a non-input desktop.
        if bool(cloaked & 1) == hidden:
            return
        ns.check(time.monotonic() < deadline, "incorrect application cloak state")
        time.sleep(.05)


def expect(seen, running, stage):
    deadline = time.monotonic() + 35
    while not seen["finished"].wait(.1):
        ns.check(running(), "candidate exited before "+stage)
        ns.check(time.monotonic() < deadline, "candidate timed out before "+stage)
    result = seen["result"]
    seen["finished"].clear()
    ns.check(result == {"stage": stage}, "unexpected fixture result "+repr(result))


def forward(exe, env, desktop, *command):
    with ns.component_process([exe, "--fixture", *command], env, exe.parent, desktop) as alive:
        deadline = time.monotonic() + 6
        while alive():
            ns.check(time.monotonic() < deadline,"forwarder timed out")
            time.sleep(.025)


def run(candidate):
    with ns.fixture_directory() as tmp:
        exe = stage(candidate, tmp)
        env = ns.fixture_env(tmp)
        desktop = "CapyRustOverlay-"+uuid4().hex
        with ns.private_desktop(desktop), patch.object(ns,"DRIVER",DRIVER), ns.fixture_service() as (port, token, seen):
            ns.configure_fixture_hub(tmp, env, port, token)
            with ns.component_process([exe,"--fixture",f"--url=http://127.0.0.1:{port}/?t={token}","show","home"],
                                      env, exe.parent, desktop) as running:
                expect(seen,running,"answer")
                check_cloak(desktop,False)
                forward(exe,env,desktop,"hide")
                expect(seen,running,"hidden")
                check_cloak(desktop,True)
                forward(exe,env,desktop,"prep")
                expect(seen,running,"prepared")
                forward(exe,env,desktop,"show","files")
                expect(seen,running,"files")
                check_cloak(desktop,False)
                forward(exe,env,desktop,"quit")
                deadline = time.monotonic()+5
                while running():
                    ns.check(time.monotonic()<deadline,"candidate did not quit")
                    time.sleep(.05)
        print("PASS: actual hub DOM and synthetic streamed answer, affinity, cloak, prep, files handoff and quit.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate",type=Path,default=ROOT/"native/target/debug/capy-overlay.exe")
    run(parser.parse_args().candidate.resolve(strict=True))
