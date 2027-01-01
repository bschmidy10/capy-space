"""What is the foreground browser window showing? Private (InPrivate / Incognito / Private Browsing) and which site.

Windows: UI Automation (the accessibility API screen readers use): the address bar's value and, for Chrome-family
browsers, the "Incognito"/"InPrivate browsing" toolbar button. ~35 ms per query, done only for browser windows, on
a dedicated COM thread so it can't disturb the OCR (WinRT) on the capture thread. macOS: AppleScript (see
_mac_inspect). Cached per window + title.
"""
from __future__ import annotations

import queue
import re
import threading
import time
from urllib.parse import urlsplit

BROWSERS = {"msedge.exe", "chrome.exe", "brave.exe", "vivaldi.exe", "opera.exe", "opera_gx.exe", "arc.exe",
            "firefox.exe", "thorium.exe", "chromium.exe"}
PRIVATE_TITLE = re.compile(r"\[InPrivate\]|Private Browsing|\(Incognito\)|Incognito\s*[-–]|InPrivate", re.I)
PRIVATE_BUTTONS = ("incognito", "inprivate browsing", "private browsing")

_q: queue.Queue = queue.Queue()
_cache: dict = {}


def _worker():
    import comtypes
    import comtypes.client
    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except OSError:
        pass  # importing comtypes on this thread already initialised COM (single-threaded): fine for UIA here
    UIA = comtypes.client.GetModule("UIAutomationCore.dll")
    uia = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
    c_edit = uia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, UIA.UIA_EditControlTypeId)
    c_btn = uia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, UIA.UIA_ButtonControlTypeId)
    while True:
        hwnd, want_private, reply = _q.get()
        out = {"url": None, "private": False}
        try:
            el = uia.ElementFromHandle(hwnd)
            edits = el.FindAll(UIA.TreeScope_Descendants, c_edit)
            for i in range(min(edits.Length, 6)):
                e = edits.GetElement(i)
                name = (e.CurrentName or "").lower()
                if "address" in name or "search or enter" in name or "url" in (e.CurrentAutomationId or "").lower():
                    out["url"] = e.GetCurrentPropertyValue(UIA.UIA_ValueValuePropertyId) or None
                    break
            if want_private:
                btns = el.FindAll(UIA.TreeScope_Descendants, c_btn)
                for i in range(min(btns.Length, 80)):
                    n = (btns.GetElement(i).CurrentName or "").lower()
                    if n in PRIVATE_BUTTONS or n.startswith("incognito"):
                        out["private"] = True
                        break
        except Exception:
            pass
        reply.put(out)


import sys  # noqa: E402

if sys.platform == "win32":
    threading.Thread(target=_worker, daemon=True, name="uia").start()

# macOS: the foreground app's executable name, as platform_macos reports it ("Google Chrome", "Safari", ...).
MAC_CHROMIUM = {"google chrome": "Google Chrome", "microsoft edge": "Microsoft Edge", "brave browser": "Brave Browser",
                "arc": "Arc", "vivaldi": "Vivaldi", "chromium": "Chromium", "opera": "Opera"}
MAC_BROWSERS = {*MAC_CHROMIUM, "safari", "firefox", "orion", "zen"}


def _osascript(script: str) -> str:
    import subprocess
    try:
        out = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def _mac_inspect(app: str, want_url: bool, want_private: bool) -> dict:
    """Ask the browser with AppleScript (macOS asks once for Automation permission per browser).

    Fails closed: Chrome-family browsers report Incognito windows as mode "incognito"; if the answer is anything
    other than "normal" (permission denied, a timeout) the window counts as private. Safari, Firefox and the others
    have no way to tell a private window apart, so they always count as unconfirmed ("private_unknown") and the
    caller skips them while exclude_private is on. A URL that can't be read is reported as "url_unknown"."""
    out = {"url": None, "private": False, "private_unknown": False, "url_unknown": False}
    if app in MAC_CHROMIUM:
        name = MAC_CHROMIUM[app]
        if want_private:
            mode = _osascript(f'tell application "{name}" to get mode of front window')
            out["private"] = mode == "incognito"
            out["private_unknown"] = mode not in ("normal", "incognito")
        if want_url and not (out["private"] or out["private_unknown"]):
            out["url"] = _osascript(f'tell application "{name}" to get URL of active tab of front window') or None
    else:
        out["private_unknown"] = want_private
        # An unconfirmed window is skipped whatever its address, so don't have macOS ask to control Safari for nothing:
        # its question covered the screenshot picker.
        if app == "safari" and want_url and not want_private:
            out["url"] = _osascript('tell application "Safari" to get URL of front document') or None
    out["url_unknown"] = want_url and not out["url"]
    return out


def inspect(hwnd: int, exe_name: str, title: str, need_url: bool, need_private: bool, *, fresh=False) -> dict:
    """{"browser": bool, "private": bool, "url": str|None, "host": str|None}"""
    exe_name = exe_name.lower()
    if sys.platform == "darwin":
        if exe_name not in MAC_BROWSERS:
            return {"browser": False, "private": False, "url": None, "host": None}
    elif exe_name not in BROWSERS:
        return {"browser": False, "private": False, "url": None, "host": None}
    private = bool(PRIVATE_TITLE.search(title or ""))
    if private or not (need_url or need_private):
        return {"browser": True, "private": private, "url": None, "host": None}
    key = (hwnd, title, need_url, need_private)
    hit = _cache.get(key)
    if not fresh and hit and time.time() - hit["t"] < 60:
        return hit["v"]
    if sys.platform == "darwin":
        r = _mac_inspect(exe_name, need_url, need_private)
    else:
        reply: queue.Queue = queue.Queue()
        _q.put((hwnd, need_private and exe_name != "firefox.exe", reply))
        try:
            r = reply.get(timeout=2)
        except queue.Empty:
            r = {"url": None, "private": False, "private_unknown": need_private, "url_unknown": need_url}
    url = r["url"]
    host = None
    if url:
        u = url if "://" in url else "http://" + url
        try:
            host = (urlsplit(u).hostname or "").lower() or None
        except ValueError:
            host = None
    v = {"browser": True, "private": r["private"], "url": url, "host": host,
         "private_unknown": r.get("private_unknown", False), "url_unknown": r.get("url_unknown", need_url and not url)}
    if len(_cache) > 200:
        _cache.clear()
    _cache[key] = {"t": time.time(), "v": v}
    return v


def site_matches(host: str | None, url: str | None, patterns: list[str]) -> str | None:
    """'bank.com' matches bank.com and *.bank.com; 'example.com/private' matches that path prefix."""
    if not host:
        return None
    for p in patterns or []:
        p = p.strip().lower()
        p = re.sub(r"^[a-z]+://", "", p).removeprefix("www.").strip("/")
        if not p:
            continue
        dom, _, path = p.partition("/")
        h = host.removeprefix("www.")
        if h == dom or h.endswith("." + dom):
            if not path:
                return p
            u = re.sub(r"^[a-z]+://", "", (url or "").lower()).removeprefix("www.")
            if u.startswith(f"{dom}/{path}") or u.startswith(f"{h}/{path}"):
                return p
    return None
