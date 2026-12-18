"""Capy Space hub window + Copilot key.

* The Copilot key sends Win+Shift+F23. A low-level keyboard hook catches F23 (with or without Win+Shift) and
  swallows it, so Windows doesn't also act on it - the same approach PowerToys uses to remap the key.
* Any other shortcut ("ctrl+alt+space", ...) uses a normal RegisterHotKey.
* The hub is MyRecall's web UI in a standalone Edge app window (its own profile in MyRecall\\data\\hub-edge).
  The key toggles it: open/focus, or minimise when it is already in front.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

from branding import APP_NAME as TITLE, HUB_TITLES as TITLES  # noqa: F401 - tests read hubwin.TITLE
import nativeplatform

user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
ROOT = Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
EDGE = next((p for p in (Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
                         Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe") if p.exists()), None)

WH_KEYBOARD_LL, WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 13, 0x100, 0x101, 0x104, 0x105
VK_F23 = 0x86


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, wt.DWORD]
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = ctypes.c_void_p  # 64-bit handle; the default int return type truncates it


HOLD_MS = 350


class _CopilotPress:
    """Resolve a physical press exactly once, even when key-up races the hold timer."""
    def __init__(self, on_hold):
        self.on_hold = on_hold
        self.lock = threading.Lock()
        self.timer = None
        self.started = 0.0
        self.held = False

    def down(self):
        with self.lock:
            if self.timer is not None:
                return False
            self.started = time.monotonic()
            self.held = False
            timer = threading.Timer(HOLD_MS / 1000, lambda: self._timeout(timer))
            self.timer = timer
            timer.daemon = True
            timer.start()
            return True

    def _timeout(self, timer):
        with self.lock:
            if timer is self.timer and not self.held:
                self.held = True
                self.on_hold()

    def release_is_tap(self):
        with self.lock:
            if self.timer is None:
                return False
            self.timer.cancel()
            self.timer = None
            if self.held:
                return False
            if time.monotonic() - self.started >= HOLD_MS / 1000:
                self.on_hold()  # Windows can deliver key-up before a delayed timer runs.
                return False
            return True


def copilot_key_thread(q: queue.Queue, event: str = "hub", on_down=None, on_tap=None):
    """Swallow F23. Tap opens the current hub, hold toggles Active Overlay once."""
    press = _CopilotPress(lambda: q.put(("toggle-active-mode", None)))

    def proc(code, wparam, lparam):
        if code == 0:
            kb = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if kb.vkCode == VK_F23:
                if wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                    if press.down() and on_down:
                        threading.Thread(target=on_down, daemon=True).start()
                elif wparam in (WM_KEYUP, WM_SYSKEYUP) and press.release_is_tap():
                    if on_tap:
                        threading.Thread(target=on_tap, daemon=True).start()
                    else:
                        q.put((event, None))
                return 1  # swallow: Windows never sees the Copilot key press
        return user32.CallNextHookEx(None, code, wparam, lparam)

    cb = HOOKPROC(proc)  # keep a reference for the life of the thread
    hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, cb, kernel32.GetModuleHandleW(None), 0)
    if not hook:
        q.put(("error", f"Could not install the Copilot key hook (error {ctypes.GetLastError()})."))
        return
    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    user32.UnhookWindowsHookEx(hook)


# --------------------------------------------------------------------------- window management

EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def _windows() -> dict:
    """The hub windows that exist: "overlay" (the full-screen glass host, even while hidden) and "edge" (the classic
    Edge app window, when open or minimised)."""
    out = {"overlay": nativeplatform.rust_window() if _RUST else None, "edge": None}

    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n not in (len(t) for t in TITLES):
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if buf.value not in TITLES:
            return True
        cls = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls, 128)
        if not _RUST and cls.value.startswith("WindowsForms") and not out["overlay"]:
            out["overlay"] = hwnd
        elif cls.value.startswith("Chrome_WidgetWin") and not out["edge"] and \
                (user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd)):  # app-mode window, not a browser tab
            out["edge"] = hwnd
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return out


_dwm = ctypes.windll.dwmapi


def _shown(hwnd) -> bool:
    """Visible and not cloaked: the overlay stays "visible" (cloaked) between uses so it can appear instantly."""
    if not hwnd or not user32.IsWindowVisible(hwnd):
        return False
    cloaked = ctypes.c_int(0)
    _dwm.DwmGetWindowAttribute(wt.HWND(hwnd), 14, ctypes.byref(cloaked), 4)  # DWMWA_CLOAKED
    return cloaked.value == 0


def find_hub() -> int | None:
    """The hub the user can see: the overlay while it's showing, else the Edge window."""
    w = _windows()
    if _shown(w["overlay"]):
        return w["overlay"]
    return w["edge"]


def is_overlay(hwnd) -> bool:
    if _RUST:
        return bool(hwnd) and hwnd == nativeplatform.rust_window()
    cls = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, cls, 128)
    return cls.value.startswith("WindowsForms")


# --------------------------------------------------------------------------- full-screen glass overlay

_RUST = nativeplatform.rust_selected()
OVERLAY_EXE = nativeplatform.RUST_EXE if _RUST else ROOT / "overlay" / "bin" / "MyRecallOverlay.exe"


def hub_style() -> str:
    """Hotkey helpers read the applied preference without restarting."""
    import json
    try:
        style = json.loads((ROOT / "config.json").read_text(encoding="utf-8")).get("hub_style", "overlay")
    except Exception:
        style = "overlay"
    return style


def overlay_on() -> bool:
    return hub_style() == "overlay" and (_RUST or OVERLAY_EXE.exists())


def _post_to_hub(cfg, path, body):
    import json
    import urllib.request
    import hubipc
    token = (ROOT / "data" / "token.txt").read_text().strip()
    req = urllib.request.Request(f"http://127.0.0.1:{cfg.get('web_port', 18200)}{path}",
                                 json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "X-MyRecall": "1", "X-MyRecall-Token": token})
    with hubipc.open_request(req, timeout=3):
        pass


def companion_command(cfg, command):
    _post_to_hub(cfg, "/api/active-overlay/open", {"command": command})


class COPYDATASTRUCT(ctypes.Structure):
    _fields_ = [("dwData", ctypes.c_size_t), ("cbData", wt.DWORD), ("lpData", ctypes.c_void_p)]


def _fg(hwnd: int):
    fg = user32.GetForegroundWindow()
    cur = kernel32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(fg, None)
    user32.AttachThreadInput(fg_thread, cur, True)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.AttachThreadInput(fg_thread, cur, False)


def overlay_cmd(cmd: str, cfg: dict | None = None):
    """Send one host command, using the launcher only when no host exists."""
    if _RUST:
        def startup_url():
            local_cfg = cfg
            if local_cfg is None:
                import myrecall
                local_cfg = myrecall.load_config()
            return _url(local_cfg, "home")
        nativeplatform.rust_command(cmd, startup_url)
        return
    result = nativeplatform.try_send(cmd)
    if result is None:  # DLL not staged: retain the existing Python implementation.
        h = _windows()["overlay"]
    elif result == nativeplatform.ABSENT:
        h = None
    else:
        return  # Accepted or terminal native error. Never replay uncertain delivery.
    if not h:
        if cmd in ("hide", "quit") or not OVERLAY_EXE.exists():
            return
        if cfg is None:
            import myrecall
            cfg = myrecall.load_config()
        tok = (ROOT / "data" / "token.txt").read_text().strip()
        subprocess.Popen([str(OVERLAY_EXE), f"--url=http://127.0.0.1:{cfg.get('web_port', 18200)}/?t={tok}", *cmd.split()],
                         creationflags=0x08000000)
        return
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    user32.AllowSetForegroundWindow(pid.value)
    buf = ctypes.create_unicode_buffer(cmd)
    cds = COPYDATASTRUCT(0, ctypes.sizeof(buf), ctypes.cast(buf, ctypes.c_void_p))
    res = ctypes.c_size_t()
    user32.SendMessageTimeoutW(wt.HWND(h), 0x4A, 0, ctypes.byref(cds), 0x2, 3000, ctypes.byref(res))  # WM_COPYDATA


def overlay_prep():
    """Copilot key went down: let the overlay grab the screen now, so it can appear the moment the key comes up."""
    if overlay_on():
        h = _windows()["overlay"]
        if h and not _shown(h):
            overlay_cmd("prep")


def _overlay_show(cfg: dict, view: str):
    overlay_cmd("show" if view == "home" else f"show {view}", cfg)  # "home": come back to wherever you were


def open_window(cfg: dict, view: str = "home"):
    """The classic Edge app window (Preferences → Open Capy Space as → Window, or ⧉ in the overlay)."""
    h = _windows()["edge"]
    if h:
        _focus(h)
        return
    if not EDGE:
        import webbrowser
        webbrowser.open(_url(cfg, view))
        return
    profile = ROOT / "data" / "hub-edge"
    subprocess.Popen([str(EDGE), f"--app={_url(cfg, view)}", f"--user-data-dir={profile}", "--window-size=1240,900",
                      "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-features=Translate"],
                     creationflags=0x08000000)
    for _ in range(40):  # bring the new window to the front once it exists
        time.sleep(0.15)
        h = _windows()["edge"]
        if h:
            _focus(h)
            break


ICO = ROOT / "app" / "assets" / "myrecall.ico"
user32.LoadImageW.restype = wt.HANDLE
user32.LoadImageW.argtypes = (wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT)
user32.SendMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_icons: list = []


def set_icon(hwnd: int):
    """Give the hub window (an Edge app window) the Capy Space icon in its title bar, Alt+Tab and the taskbar."""
    if not ICO.exists():
        return
    if not _icons:
        big = user32.LoadImageW(None, str(ICO), 1, 64, 64, 0x10)    # IMAGE_ICON, LR_LOADFROMFILE
        small = user32.LoadImageW(None, str(ICO), 1, 32, 32, 0x10)
        _icons.extend([big, small])
    big, small = _icons
    if big:
        user32.SendMessageW(hwnd, 0x80, 1, big)      # WM_SETICON, ICON_BIG
    if small:
        user32.SendMessageW(hwnd, 0x80, 0, small)    # ICON_SMALL


def _focus(hwnd: int):
    set_icon(hwnd)
    fg = user32.GetForegroundWindow()
    cur = kernel32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(fg, None)
    user32.AttachThreadInput(fg_thread, cur, True)  # lets us legitimately take the foreground
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.ShowWindow(hwnd, 5)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.AttachThreadInput(fg_thread, cur, False)


def is_hub_foreground() -> bool:
    h = find_hub()
    return bool(h) and user32.GetForegroundWindow() == h


def hide_hub():
    h = find_hub()
    if h and is_overlay(h):
        overlay_cmd("hide")
    elif h:
        user32.ShowWindow(h, 6)  # SW_MINIMIZE
    elif _RUST:
        overlay_cmd("hide")  # Also cancel a show waiting for page readiness.


def show_hub(cfg: dict, view: str = "home"):
    """Open or focus the hub (never minimise) - used after voice input."""
    if hub_style() in ("overlay", "active") and (_RUST or OVERLAY_EXE.exists()):
        _overlay_show(cfg, view)
        return
    h = find_hub()
    if h:
        _focus(h)
        if view == "clipboard":
            _post_to_hub(cfg, "/api/hub/inject", {"nav": view})
    else:
        open_window(cfg, view)


def toggle_hub(cfg: dict, view: str = "home"):
    style = hub_style()
    if style == "active" and view == "home":
        full = _windows()["overlay"]
        if _shown(full) and user32.GetForegroundWindow() == full:
            overlay_cmd("hide")
            return
        try:
            companion_command(cfg, "toggle")
        except OSError:
            show_hub(cfg, "prefs")
        return
    if style in ("overlay", "active") and _RUST:
        overlay_cmd("toggle" if view == "home" else f"toggle {view}", cfg)
        return
    if style in ("overlay", "active") and OVERLAY_EXE.exists():
        h = _windows()["overlay"]
        if _shown(h) and user32.GetForegroundWindow() == h:
            overlay_cmd("hide")
        else:
            _overlay_show(cfg, view)
        return
    h = _windows()["edge"]
    if h and user32.GetForegroundWindow() == h:
        user32.ShowWindow(h, 6)
        return
    open_window(cfg, view)


_undocked: dict = {}


def toggle_dock() -> str:
    """Compact mode: dock the hub as a narrow full-height panel on the right edge (like Copilot), or restore it."""
    h = _windows()["edge"]
    if not h:
        raise LookupError("hub not open")
    r = wt.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    scale = (user32.GetDpiForWindow(h) or 96) / 96
    if user32.IsZoomed(h):
        user32.ShowWindow(h, 9)  # un-maximize first
    if h in _undocked:  # docked -> back to where it was
        x, y, w, hh = _undocked.pop(h)
        user32.MoveWindow(h, x, y, w, hh, True)
        _focus(h)
        return "full"
    _undocked[h] = (r.left, r.top, r.right - r.left, r.bottom - r.top)
    mon = user32.MonitorFromWindow(h, 2)

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(mon, ctypes.byref(mi))
    wa = mi.rcWork
    w = int(460 * scale)
    user32.MoveWindow(h, wa.right - w, wa.top, w, wa.bottom - wa.top, True)
    _focus(h)
    return "compact"


def _url(cfg: dict, view: str) -> str:
    tok = (ROOT / "data" / "token.txt").read_text().strip()
    return f"http://127.0.0.1:{cfg.get('web_port', 18200)}/?t={tok}&view={view}"
