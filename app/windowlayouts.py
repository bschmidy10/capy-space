"""Saved window layouts on Windows: the part of window snapping that Windows' own Snap doesn't do.

Windows already snaps with Win+arrows, drag-to-edge and Snap Layouts, so Capy leaves that alone. What it adds is
memory: save where every window sits for one set of monitors, and when the same monitors are plugged in again the
windows go back (``window_layouts_autorestore``). The Mac app does the same in Swift (WindowSnapper.swift); both keep
frames as fractions of a monitor's work area so a resolution change doesn't scatter them.

The layout logic is pure Python and tested anywhere. The Win32 calls are only made on Windows.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

IS_WINDOWS = sys.platform == "win32"
LIMIT = 20

Rect = tuple[float, float, float, float]  # x, y, width, height


# --------------------------------------------------------------------------- geometry and matching (portable)

def relative(frame: Rect, work: Rect) -> Rect:
    """A window's frame as fractions of a monitor's work area."""
    x, y, w, h = frame
    wx, wy, ww, wh = work
    if ww <= 0 or wh <= 0:
        return (0.0, 0.0, 0.0, 0.0)
    return ((x - wx) / ww, (y - wy) / wh, w / ww, h / wh)


def absolute(fraction: Rect, work: Rect) -> tuple[int, int, int, int]:
    """The inverse of ``relative``, kept on the monitor so a title bar never lands off screen."""
    fx, fy, fw, fh = fraction
    wx, wy, ww, wh = work
    w = int(round(min(max(fw * ww, 120), ww)))
    h = int(round(min(max(fh * wh, 80), wh)))
    x = int(round(min(max(wx + fx * ww, wx), wx + ww - w)))
    y = int(round(min(max(wy + fy * wh, wy), wy + wh - h)))
    return (x, y, w, h)


def nearly_equal(a: Rect, b: Rect, tolerance: float = 3) -> bool:
    return all(abs(p - q) <= tolerance for p, q in zip(a, b))


def signature(monitors: list[dict]) -> list[str]:
    """The set of monitors a layout belongs to."""
    return sorted(m["id"] for m in monitors)


def _overlap(a: Rect, b: Rect) -> float:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def monitor_for(frame: Rect, monitors: list[dict]) -> dict | None:
    """The monitor holding most of a window, else the first (primary) one."""
    if not monitors:
        return None
    best = max(monitors, key=lambda m: _overlap(tuple(m["work"]), frame))
    return best if _overlap(tuple(best["work"]), frame) > 0 else monitors[0]


def capture(windows: list[dict], monitors: list[dict], name: str | None = None, layout_id: str | None = None) -> dict:
    """A layout from open windows: [{app, app_name, title, frame, maximized}] on [{id, name, work}]."""
    saved = []
    for w in windows:
        m = monitor_for(tuple(w["frame"]), monitors)
        if m is None:
            continue
        saved.append({"app": w["app"], "app_name": w.get("app_name") or w["app"], "title": w.get("title", ""),
                      "display": m["id"], "frame": list(relative(tuple(w["frame"]), tuple(m["work"]))),
                      "maximized": bool(w.get("maximized"))})
    label = name or " + ".join(m["name"] for m in monitors) or "These displays"
    return {"id": layout_id or uuid.uuid4().hex, "name": label, "displays": signature(monitors), "windows": saved,
            "saved": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def summary(layout: dict) -> str:
    n = len(layout["windows"])
    apps = len({w["app"] for w in layout["windows"]})
    d = len(layout["displays"])
    return f"{n} window{'s' * (n != 1)} in {apps} app{'s' * (apps != 1)}, {d} display{'s' * (d != 1)}"


def plan(layout: dict, windows: list[dict], monitors: list[dict]) -> list[tuple[int, tuple[int, int, int, int], bool]]:
    """Where each open window goes: (index into ``windows``, frame, maximized). Same app and title first, then the
    app's other windows in order. Windows the layout doesn't mention stay put; a missing monitor maps to the first."""
    if not monitors:
        return []
    unused = set(range(len(windows)))
    pairs: list[tuple[int, dict]] = []
    leftovers = []
    for s in layout["windows"]:
        i = next((i for i in range(len(windows)) if i in unused and s["title"]
                  and windows[i]["app"] == s["app"] and windows[i].get("title") == s["title"]), None)
        if i is None:
            leftovers.append(s)
        else:
            unused.discard(i)
            pairs.append((i, s))
    for s in leftovers:
        i = next((i for i in range(len(windows)) if i in unused and windows[i]["app"] == s["app"]), None)
        if i is not None:
            unused.discard(i)
            pairs.append((i, s))
    moves = []
    for i, s in pairs:
        m = next((m for m in monitors if m["id"] == s["display"]), monitors[0])
        frame = absolute(tuple(s["frame"]), tuple(m["work"]))
        maximized = bool(s.get("maximized"))
        if maximized == bool(windows[i].get("maximized")) and nearly_equal(frame, tuple(windows[i]["frame"])):
            continue
        moves.append((i, frame, maximized))
    return sorted(moves)


# --------------------------------------------------------------------------- store

class Store:
    """data/window-layouts.json: one layout per set of monitors, newest first."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()

    def load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [x for x in data.get("layouts", []) if isinstance(x, dict) and "displays" in x]
        except (OSError, ValueError, AttributeError):
            return []

    def _write(self, layouts: list[dict]):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"layouts": layouts}, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def save(self, layout: dict) -> dict:
        with self.lock:
            layouts = self.load()
            old = next((x for x in layouts if x["displays"] == layout["displays"]), None)
            if old:
                layout["id"] = old["id"]
            layouts = [layout] + [x for x in layouts if x["displays"] != layout["displays"]]
            self._write(layouts[:LIMIT])
        return layout

    def remove(self, layout_id: str) -> bool:
        with self.lock:
            layouts = self.load()
            kept = [x for x in layouts if x.get("id") != layout_id]
            if len(kept) != len(layouts):
                self._write(kept)
            return len(kept) != len(layouts)

    def for_displays(self, displays: list[str]) -> dict | None:
        return next((x for x in self.load() if x["displays"] == displays), None)


# --------------------------------------------------------------------------- Win32

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
    _dwmapi = ctypes.WinDLL("dwmapi")  # type: ignore[attr-defined]  # Windows only

    class _MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

    class _DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32), ("DeviceString", wintypes.WCHAR * 128),
                    ("StateFlags", wintypes.DWORD), ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]

    _MONITORENUMPROC = ctypes.WINFUNCTYPE(  # type: ignore[attr-defined]
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]
    _GWL_EXSTYLE, _WS_EX_TOOLWINDOW, _WS_EX_NOACTIVATE = -20, 0x80, 0x08000000
    _GW_OWNER, _SW_RESTORE, _SW_MAXIMIZE = 4, 9, 3
    _SWP_NOZORDER, _SWP_NOACTIVATE = 0x0004, 0x0010
    _DWMWA_CLOAKED, _MONITORINFOF_PRIMARY, _EDD_GET_DEVICE_INTERFACE_NAME = 14, 1, 1
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    # Handles are pointer-sized: declare them, or ctypes passes and returns 32-bit ints.
    _H, _B = wintypes.HWND, wintypes.BOOL
    for _name, _args, _res in (
            ("GetWindowLongPtrW", [_H, ctypes.c_int], ctypes.c_ssize_t), ("GetWindow", [_H, wintypes.UINT], _H),
            ("IsWindowVisible", [_H], _B), ("IsIconic", [_H], _B), ("IsZoomed", [_H], _B),
            ("GetWindowTextLengthW", [_H], ctypes.c_int), ("GetWindowTextW", [_H, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            ("GetWindowThreadProcessId", [_H, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            ("GetWindowRect", [_H, ctypes.POINTER(wintypes.RECT)], _B), ("ShowWindow", [_H, ctypes.c_int], _B),
            ("SetWindowPos", [_H, _H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT], _B),
            ("GetMonitorInfoW", [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)], _B),
            ("EnumDisplayDevicesW", [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_DISPLAY_DEVICEW), wintypes.DWORD], _B)):
        getattr(_user32, _name).argtypes, getattr(_user32, _name).restype = _args, _res
    _kernel32.OpenProcess.argtypes, _kernel32.OpenProcess.restype = [wintypes.DWORD, _B, wintypes.DWORD], wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _dwmapi.DwmGetWindowAttribute.argtypes = [_H, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]


def _monitor_id(device: str) -> str:
    """The monitor's hardware path (stable across reboots and ports), else the adapter output's name."""
    d = _DISPLAY_DEVICEW()
    d.cb = ctypes.sizeof(d)
    if _user32.EnumDisplayDevicesW(device, 0, ctypes.byref(d), _EDD_GET_DEVICE_INTERFACE_NAME) and d.DeviceID:
        return d.DeviceID
    return device


def _monitor_name(device: str) -> str:
    d = _DISPLAY_DEVICEW()
    d.cb = ctypes.sizeof(d)
    if _user32.EnumDisplayDevicesW(device, 0, ctypes.byref(d), 0) and d.DeviceString.strip():
        return d.DeviceString.strip()
    return device.replace("\\\\.\\", "")


def monitors() -> list[dict]:
    """Connected monitors, primary first: [{id, name, work: [x, y, w, h]}] in screen pixels."""
    if not IS_WINDOWS:
        return []
    found: list[dict] = []

    def visit(hmon, _hdc, _rect, _data):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcWork
            found.append({"id": _monitor_id(info.szDevice), "name": _monitor_name(info.szDevice),
                          "work": [r.left, r.top, r.right - r.left, r.bottom - r.top],
                          "primary": bool(info.dwFlags & _MONITORINFOF_PRIMARY)})
        return True

    _user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(visit), 0)
    found.sort(key=lambda m: not m["primary"])
    # Two identical monitors can share a hardware path: keep each id unique.
    seen: dict[str, int] = {}
    for m in found:
        seen[m["id"]] = seen.get(m["id"], 0) + 1
        if seen[m["id"]] > 1:
            m["id"] = f"{m['id']}#{seen[m['id']]}"
    return found


def _exe(hwnd) -> str:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == os.getpid():
        return ""
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        _kernel32.CloseHandle(handle)


def windows() -> list[dict]:
    """Visible top-level app windows in Z order: [{hwnd, app, app_name, title, frame, maximized}]."""
    if not IS_WINDOWS:
        return []
    found: list[dict] = []

    def visit(hwnd, _data):
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd) or _user32.GetWindow(hwnd, _GW_OWNER):
            return True
        ex = _user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
        if ex & (_WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE):
            return True
        cloaked = wintypes.DWORD()
        _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        if cloaked.value:  # on another virtual desktop, or a suspended UWP frame
            return True
        n = _user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        title = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, title, n + 1)
        exe = _exe(hwnd)
        if not exe:
            return True
        r = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        found.append({"hwnd": hwnd, "app": os.path.basename(exe).lower(), "app_name": Path(exe).stem,
                      "title": title.value, "frame": [r.left, r.top, r.right - r.left, r.bottom - r.top],
                      "maximized": bool(_user32.IsZoomed(hwnd))})
        return True

    _user32.EnumWindows(_WNDENUMPROC(visit), 0)
    return found


def _place(hwnd, frame: tuple[int, int, int, int], maximized: bool):
    """Moves a window; a maximized one is restored, moved to its monitor, then maximized there."""
    if _user32.IsZoomed(hwnd) or _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, _SW_RESTORE)
    x, y, w, h = frame
    _user32.SetWindowPos(hwnd, None, x, y, w, h, _SWP_NOZORDER | _SWP_NOACTIVATE)
    if maximized:
        _user32.ShowWindow(hwnd, _SW_MAXIMIZE)


# --------------------------------------------------------------------------- the service's API

class Layouts:
    """Save, restore and auto-restore, for the server's /api/windows/layouts and its monitor watcher."""

    def __init__(self, data: Path, autorestore: Callable[[], bool], log: Callable[[str], None] = lambda _m: None):
        self.store = Store(data / "window-layouts.json")
        self.autorestore = autorestore
        self.log = log
        self.busy = threading.Lock()

    def report(self, message: str | None = None) -> dict:
        current = signature(monitors())
        out: dict = {"platform": "windows" if IS_WINDOWS else sys.platform, "supported": IS_WINDOWS,
                     "autorestore": self.autorestore(), "displays": [m["name"] for m in monitors()],
                     "layouts": [{"id": x["id"], "name": x["name"], "summary": summary(x), "saved": x.get("saved", ""),
                                  "current": x["displays"] == current} for x in self.store.load()]}
        if message:
            out["message"] = message
        return out

    def save(self) -> str:
        if not IS_WINDOWS:
            return "Saved layouts work in the Windows app."
        mons = monitors()
        layout = self.store.save(capture(windows(), mons))
        return f"Saved {summary(layout)}."

    def restore(self, layout_id: str | None = None) -> str:
        if not IS_WINDOWS:
            return "Saved layouts work in the Windows app."
        mons = monitors()
        layout = (next((x for x in self.store.load() if x["id"] == layout_id), None) if layout_id
                  else self.store.for_displays(signature(mons)))
        if not layout:
            return "No layout is saved for these displays yet."
        if not self.busy.acquire(blocking=False):
            return "Still arranging windows. Try again in a moment."
        try:
            live = windows()
            moves = plan(layout, live, mons)
            for i, frame, maximized in moves:
                try:
                    _place(live[i]["hwnd"], frame, maximized)
                except OSError:
                    pass
        finally:
            self.busy.release()
        if not moves:
            return f"Windows already match {layout['name']}."
        return f"Moved {len(moves)} window{'s' * (len(moves) != 1)} to {layout['name']}."

    def remove(self, layout_id: str) -> str:
        return "Layout removed." if self.store.remove(layout_id) else "That layout is already gone."

    def watch(self, stop: threading.Event, interval: float = 3.0):
        """Puts windows back when the set of monitors changes to one with a saved layout. Polls, because the
        server has no window to receive WM_DISPLAYCHANGE; a change has to hold for two polls (docks flap)."""
        if not IS_WINDOWS:
            return
        last = signature(monitors())
        pending: list[str] | None = None
        while not stop.wait(interval):
            try:
                now = signature(monitors())
            except OSError:
                continue
            if now == last:
                pending = None
                continue
            if pending != now:
                pending = now  # wait one more poll for the windows to move themselves first
                continue
            last, pending = now, None
            if self.autorestore() and self.store.for_displays(now):
                time.sleep(1)
                self.log("window layouts: " + self.restore())


_INSTANCE: Layouts | None = None


def configure(data: Path, autorestore: Callable[[], bool], log: Callable[[str], None] = lambda _m: None) -> Layouts:
    """The server's one Layouts, for its routes and the Toolbox's launcher commands."""
    global _INSTANCE
    _INSTANCE = Layouts(data, autorestore, log)
    return _INSTANCE


def instance() -> Layouts | None:
    return _INSTANCE
