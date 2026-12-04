"""On-demand Windows cursor companion. The helper samples coordinates and window IDs only."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
from http.client import HTTPException
import json
import sys
import os
from pathlib import Path
import queue
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request

import hubipc

BASE = "/api/active-overlay/"
AGENT = "/api/agent/"
TITLE = "Capy Space · Active Overlay"
MUTEX_NAME = r"Local\CapySpace.ActiveOverlay"


class HubError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Hub:
    def __init__(self, root):
        config = root / "config.json"
        prefs = json.loads(config.read_text(encoding="utf-8-sig")) if config.exists() else {}
        port = prefs.get("web_port", 18200)
        self.config = config
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid hub port")
        self.origin = f"http://127.0.0.1:{port}"
        self.token_file = root / "data" / "token.txt"

    def preferred_theme(self):
        try:
            setting = json.loads(self.config.read_text(encoding="utf-8-sig")).get("theme")
        except (OSError, ValueError):
            setting = None
        return setting if setting in ("light", "dark") else "auto"

    def request(self, path, body=None):
        headers = {"X-MyRecall": "1", "Content-Type": "application/json",
                   "X-MyRecall-Token": self.token_file.read_text(encoding="utf-8").strip()}
        req = Request(self.origin + path, None if body is None else json.dumps(body).encode(), headers)
        try:
            with hubipc.open_request(req, timeout=180 if path in (BASE+"ask", BASE+"act") else 5) as response:
                result = json.loads(response.read(2_000_000) or b"{}")
            if not isinstance(result, dict):
                raise ValueError("Invalid hub reply")
            return result
        except HTTPError as err:
            with err:
                try:
                    detail = json.loads(err.read(16384)).get("error")
                except (ValueError, AttributeError):
                    detail = None
            if err.code == 423:
                detail = "Capy Space is locked. Open the full app to unlock."
            raise HubError(err.code, str(detail or ("This target is private or unavailable." if err.code == 403
                                                   else "Capy Space could not complete this request."))) from None


@dataclass(frozen=True)
class Target:
    x: int
    y: int
    hwnd: int
    pid: int

    def body(self, question):
        return dict(x=self.x, y=self.y, hwnd=self.hwnd, pid=self.pid, question=question)


def anchored(point, area, width, height, gap):
    """Place on the pointer monitor; flip to avoid taskbars and preserve signed coordinates."""
    x, y = point
    l, t, r, b = area
    left = x + gap if x + gap + width <= r else x - gap - width
    top = y + gap if y + gap + height <= b else y - gap - height
    return max(l, min(left, r-width)), max(t, min(top, b-height))


class Follow:
    def __init__(self):
        self.bounds = self.pos = self.last = None
        self.hold_until = 0.0

    def place(self, point, area, size, now):
        geometry = (area, size)
        if geometry == self.bounds and self.pos is not None:
            x, y = self.pos
            def distance(p):
                return max(x-p[0], p[0]-x-size, y-p[1], p[1]-y-size, 0)
            d = distance(point)
            if d < size*.22 or (d < size*1.25 and d < distance(self.last)):
                self.hold_until = now + .65
            self.last = point
            if now < self.hold_until:
                return self.pos, True
        self.bounds, self.last = geometry, point
        self.pos = anchored(point, area, size, size, max(8, round(size*.44)))
        return self.pos, False


def handoff(target, panel, foreground, at_point, withdraw, activate):
    """A third-party foreground or replaced window invalidates this invocation."""
    if not target or not target.hwnd:
        return False
    seen = foreground()
    if seen not in (target.hwnd, panel) or not seen:
        return False
    # Transfer while the helper still owns foreground. Hiding an active window
    # first can activate some other application; never take focus from that app.
    if seen == panel and at_point(target) and foreground() == panel:
        activate(target.hwnd)
    withdraw()
    return at_point(target) and foreground() == target.hwnd


def returned_run(data):
    if isinstance(data, dict) and isinstance(data.get("run_id"), str):
        return data["run_id"] or None
    return None


class Overlay:
    """Main-thread state. Workers only enqueue replies, never update controls."""
    def __init__(self, desktop, send, pid):
        self.ui, self.send, self.pid = desktop, send, pid
        self.follow = Follow()
        self.mode = "hidden"
        self.last_command = None
        self.locked = True
        self.aware = False
        self.failures = self.generation = 0
        self.target = self.candidate = None
        self.busy = self.run = self.pending = None
        self.polling = False
        self.next_poll = 0
        self.message = ""

    def cancel_owned(self, run_id):
        if run_id:
            self.send(self.generation, "release", AGENT+"stop", {"run_id": run_id})

    def clear(self, mode):
        self.cancel_owned(self.run)
        self.generation += 1
        self.target = self.candidate = self.pending = self.run = self.busy = None
        self.polling = False
        self.message = ""
        self.follow = Follow()
        self.mode = mode
        self.ui.clear()

    def status(self, data):
        if isinstance(data, Exception):
            self.failures += 1
            self.clear("hidden")
            self.locked = True
            if self.failures >= 3:
                self.ui.quit()
            return
        if (data.get("enabled") is not True or type(data.get("helper_pid")) is not int
                or data["helper_pid"] != self.pid):
            self.clear("hidden")
            self.ui.quit()
            return
        locked = data.get("locked") is not False
        aware = data.get("screen_aware") is True
        if self.failures or self.last_command is None or self.locked != locked or self.aware != aware:
            self.clear("hidden" if locked else "follow")
        self.locked, self.aware, self.failures = locked, aware, 0
        serial = data.get("command_id")
        if type(serial) is not int or serial == self.last_command:
            return
        self.last_command = serial
        cmd = data.get("command")
        if cmd == "toggle" and self.mode == "panel":
            self.clear("hidden" if locked else "follow")
        elif cmd in ("prompt", "toggle"):
            self.open()

    def track(self):
        sample = self.ui.pointer()
        if sample is None:
            self.candidate = None
            self.ui.clear()
            return
        point, area, size = sample
        pos, catching = self.follow.place(point, area, size, time.monotonic())
        if not catching or self.candidate is None:
            if not self.ui.on_sprite(point):
                self.candidate = self.ui.target_at(point)
        self.ui.place(pos, size)

    def open(self):
        if self.failures:
            return
        if self.mode == "panel":
            self.ui.show_panel(self.busy not in ("ask", "act", "decide"))
            return
        if self.locked:
            self.mode = "panel"
            self.message = "Capy Space is locked. Open the full app to unlock."
        else:
            self.track()
            self.target = self.candidate
            self.mode = "panel"
            if not self.aware:
                self.message = "Screen context is off. Open the full app for Settings."
            elif not self.target:
                self.message = "No target window. Dismiss, point at an app and open Capy again."
            else:
                self.message = ""
        self.ui.open_panel(self.target)
        self.render()

    def render(self, focus=None):
        self.ui.render(self.message, self.target is not None and self.aware and not self.locked
                       and not self.busy and not self.run, self.pending, self.run, self.busy, focus)

    def request(self, kind, path, body=None):
        self.generation += 1
        self.polling = False
        self.busy = kind
        self.send(self.generation, kind, path, body)

    def action(self, kind, text=""):
        if kind in ("dismiss", "hide"):
            self.clear("follow" if kind == "dismiss" and not self.locked else "hidden")
            return
        if kind in ("hub", "prefs", "agent"):
            if kind == "agent":
                self.cancel_owned(self.run)
                self.run = self.pending = self.busy = None
                self.generation += 1
                self.polling = False
                self.render()
            self.send(self.generation, "hub", BASE+"hub", {} if kind == "hub" else {"view": kind})
            return
        if self.mode != "panel" or self.locked or self.busy:
            return
        if kind in ("ask", "act"):
            if not self.aware or not self.target or self.run:
                return
            question = text.strip()
            if not question:
                self.message = "Enter a question or describe the task first."
                self.render("input")
                return
            if len(question) > 2000:
                self.message = "Keep the question or task within 2,000 characters."
                self.render("input")
                return
            if not self.ui.prepare(self.target):
                self.target = None
                self.message = "The target changed or another app is active. Dismiss and point at the intended window again."
                self.ui.show_panel(False)
                self.render()
                return
            self.request(kind, BASE+kind, self.target.body(question))
            self.message = "Waiting for Capy to answer…" if kind == "ask" else "Starting the task…"
            self.render()
        elif self.run and kind == "stop":
            self.request(kind, AGENT+"stop", {"run_id": self.run})
            self.pending = None
            self.message = "Stopping this task…"
            self.render()
        elif self.run and self.pending and kind in ("approve", "skip", "answer"):
            p = self.pending
            if (p.get("kind") == "question") != (kind == "answer") or (kind == "answer" and not text.strip()):
                return
            if kind == "approve" and not p.get("describe"):
                return
            if kind != "skip" and not self.ui.prepare(self.target):
                self.pending = None
                self.message = "Target changed. No approval was sent. Stop this task or review it in the full app."
                self.ui.show_panel(False)
                self.render()
                return
            body = {"run_id": self.run, "decision_id": p["id"], "approve": kind != "skip"}
            if kind == "answer":
                body["answer"] = text.strip()
            self.pending = None
            self.request("decide", AGENT+"decide", body)
            self.message = "Waiting for the agent…"
            self.render()

    def agent(self, data):
        if data.get("run_id") != self.run:
            self.run = self.pending = None
            self.message = "This overlay task is no longer active."
        elif data.get("outcome") or data.get("state") not in ("thinking", "waiting", "acting"):
            self.run = self.pending = None
            self.message = str(data.get("summary") or "This task has ended.")
        else:
            p = data.get("pending")
            self.pending = p if isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"] else None
            self.message = (str(p.get("question") or p.get("describe") or "Review this step in the full app.")
                            if self.pending else {"thinking": "Planning the next step…", "waiting": "Waiting for the agent…",
                                                  "acting": "Performing the approved step…"}[data["state"]])

    def reply(self, generation, kind, data):
        if generation != self.generation or self.mode != "panel":
            if kind == "act":
                self.cancel_owned(returned_run(data))
            return
        if kind == "hub":
            if not isinstance(data, Exception):
                self.clear("hidden")
            else:
                self.message = "The full app could not be opened."
                self.render()
            return
        if kind == "poll":
            self.polling = False
        elif self.busy == kind:
            self.busy = None
        else:
            return
        if isinstance(data, Exception):
            if isinstance(data, HubError) and data.code == 423:
                self.cancel_owned(self.run)
                self.generation += 1
                self.locked = True
                self.target = self.candidate = self.run = self.pending = self.busy = None
                self.polling = False
                self.ui.scrub()
                self.message = "Capy Space is locked. Open the full app to unlock."
                self.ui.show_panel(False)
                self.render()
                return
            self.pending = None
            self.message = str(data) if isinstance(data, HubError) else "Capy Space could not be reached."
            if isinstance(data, HubError) and data.code == 403:
                self.cancel_owned(self.run)
                self.target = self.run = None
        elif kind == "ask":
            self.message = str(data.get("answer") or "Capy returned no answer.")
        else:
            if kind == "act":
                self.run = returned_run(data)
                if not self.run:
                    self.message = "The task could not be started."
            if self.run:
                self.agent(data)
        if kind in ("ask", "act", "decide"):
            self.ui.show_panel(False)
        # A fresh run can publish its first proposal just after the start reply.
        # Probe it once early. Pending decisions and subsequent polls stay on
        # the normal cadence, including when inference takes several seconds.
        early = kind == "act" and self.run and not self.pending and not isinstance(data, Exception)
        self.next_poll = time.monotonic() + (.06 if early else .7)
        self.render()

    def tick(self, now):
        if self.mode == "follow" and not self.locked:
            self.track()
        if self.mode == "panel" and self.run and not self.busy and not self.polling and now >= self.next_poll:
            self.polling = True
            self.send(self.generation, "poll", AGENT+"status", None)


def native(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = args, result
    return fn


@dataclass(frozen=True)
class PanelColors:
    body: str
    well: str
    text: str
    muted: str
    rim: str
    accent: str
    on_accent: str


def panel_palette(pref, high_contrast, light_system):
    if high_contrast:
        return None
    if pref == "light" or (pref != "dark" and light_system):
        return PanelColors("#EEF0F8", "#FAFBFF", "#272635", "#525367", "#9DA8C5", "#574581", "#FFFFFF")
    return PanelColors("#252637", "#191B2B", "#F5F3FF", "#C0BFD4", "#737897", "#CEC2F8", "#282139")


def windows_appearance():
    """Read the per-user Windows preferences. A failed query selects opaque material.
    macOS: (high contrast off, light unless Dark appearance is on, no transparency)."""
    if sys.platform == "darwin":
        import subprocess
        try:
            dark = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True,
                                  text=True, timeout=5).stdout.strip() == "Dark"
        except (OSError, subprocess.SubprocessError):
            dark = False
        return False, not dark, False
    if sys.platform != "win32":
        return False, True, False
    import winreg
    hc = HighContrast(size=ct.sizeof(HighContrast))
    query = native(ct.windll.user32, "SystemParametersInfoW", wt.BOOL, wt.UINT, wt.UINT, ct.c_void_p, wt.UINT)
    if not query(0x42, hc.size, ct.byref(hc), 0) or hc.flags & 1:
        return True, False, False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            def value(name, default):
                try:
                    return winreg.QueryValueEx(key, name)[0] == 1
                except OSError:
                    return default
            return False, value("AppsUseLightTheme", True), value("EnableTransparency", False)
    except OSError:
        return False, True, False


def mixed(a, b, amount):
    from PIL import ImageColor
    return tuple(round(x + (y-x)*amount) for x,y in zip(ImageColor.getrgb(a), ImageColor.getrgb(b)))


def glass_image(kind, colors, scale, sheen, state="normal"):
    """A small nine-slice image. Its central pixels stretch; the curved rim stays at device scale."""
    from PIL import Image, ImageDraw
    dark = colors.body == "#252637"
    ink = colors.body
    base = {"shell": ink, "field": colors.well, "primary": colors.accent,
            "button": "#38394D" if dark else "#E1E5F2", "quiet": ink}[kind]
    radius = {"shell": 21, "field": 13, "primary": 11, "button": 11, "quiet": 10}[kind]
    if state == "disabled":
        base = ink
    if state == "active" and kind == "quiet":
        base = "#35364A" if dark else "#DFE3F0"
    size = round((radius*2+14)*scale)
    # Supersample only the reusable caps, never the popup or desktop.
    n = size*3
    rad = round(radius*scale*3)
    img = Image.new("RGB",(n,n),ink)
    d = ImageDraw.Draw(img)
    mask = Image.new("L",(n,n))
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((0,0,n-1,n-1),rad,fill=255)
    etched = kind != "quiet" or state == "focus"
    light = "#F0E8FF" if dark else "#FFFFFF"
    lower = "#8F91BE" if dark else "#8595BA"
    edge = colors.accent if state == "focus" else colors.rim
    if state == "focus" and not dark:
        edge = "#594988"
    border = max(2,round((1.65 if state=="focus" else 1)*scale*3)) if etched else 0
    for y in range(n):
        t = y / max(1,n-1)
        top = max(0, 1-t/(.19 if kind=="shell" else .36))**2 if sheen else 0
        tail = .14 if kind=="shell" else .28
        bottom = max(0, (t-1+tail)/tail)**2 if sheen else 0
        if kind == "quiet":
            fill = base
        else:
            amount = top * (0.19 if dark else 0.55) if kind=="shell" else top*.10
            if state == "active":
                amount = min(1,amount+.11)
            fill = mixed(base, light, amount) if not bottom else mixed(base, lower, bottom*.12)
        d.line((0,y,n,y),fill=fill)
    body = img.copy()
    if etched:
        for y in range(n):
            t = y/max(1,n-1)
            d.line((0,y,n,y),fill=mixed(edge,light,(1-t)**3*.56 if sheen else 0))
        inset = Image.new("L",(n,n))
        ImageDraw.Draw(inset).rounded_rectangle((border,border,n-1-border,n-1-border),max(0,rad-border),fill=255)
        img.paste(body,mask=inset)
    if state == "focus" and kind == "primary":
        pad = border + max(1,round(scale*3))
        d.rounded_rectangle((pad,pad,n-1-pad,n-1-pad),max(0,rad-pad),
                            outline=colors.on_accent,width=max(2,round(scale*3)))
    if sheen and kind in ("shell","field"):
        # Feather short reflections into the bevel; the typing area stays quiet.
        import math
        glints = Image.new("RGBA",(n,n))
        pen = ImageDraw.Draw(glints)
        inset_px = border + max(1,round(scale*2))
        for bbox, start, tint in (((inset_px,inset_px,2*rad,2*rad),188,(209,231,255)),
                                  ((n-2*rad,n-2*rad,n-1-inset_px,n-1-inset_px),9,(202,184,251))):
            for angle in range(0,76,4):
                alpha = round((140 if kind=="shell" else 92) * math.sin(math.pi*(angle+2)/78))
                pen.arc(bbox,start+angle,start+angle+4,fill=(*tint,alpha),width=max(2,round(scale*2)))
        img.paste(glints,mask=glints.getchannel("A"))
    if kind == "shell":
        outside = Image.new("RGBA",(n,n))
        outside.paste(img,(0,0),mask)
    else:
        outside = Image.new("RGB",(n,n),ink)
        outside.paste(img,mask=mask)
    return outside.resize((size,size),Image.Resampling.LANCZOS), round((radius+2)*scale)


def backdrop(hwnd, client, dark):
    """Request DWM transient acrylic behind the actual popup, including the control plate.

    Only the Tk child is alpha-composited. The trusted TkTopLevel root stays a
    regular redirected window, with its margins open to the system backdrop.
    """
    if not client or client == hwnd:
        return False
    dwm = ct.windll.dwmapi
    set_attr = native(dwm,"DwmSetWindowAttribute",ct.c_long,wt.HWND,wt.DWORD,ct.c_void_p,wt.DWORD)
    get_attr = native(dwm,"DwmGetWindowAttribute",ct.c_long,wt.HWND,wt.DWORD,ct.c_void_p,wt.DWORD)
    def attr(key, number):
        value = ct.c_int(number)
        return set_attr(hwnd,key,ct.byref(value),ct.sizeof(value)) == 0
    get_style = native(ct.windll.user32,"GetWindowLongPtrW",ct.c_ssize_t,wt.HWND,ct.c_int)
    set_style = native(ct.windll.user32,"SetWindowLongPtrW",ct.c_ssize_t,wt.HWND,ct.c_int,ct.c_ssize_t)
    alpha = native(ct.windll.user32,"SetLayeredWindowAttributes",wt.BOOL,wt.HWND,wt.DWORD,ct.c_ubyte,wt.DWORD)
    extend = native(dwm,"DwmExtendFrameIntoClientArea",ct.c_long,wt.HWND,ct.c_void_p)
    attr(20, int(dark))
    if not attr(38,3):  # DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_TRANSIENTWINDOW
        return False
    value = ct.c_int()
    style = get_style(client,-20)
    ok = False
    try:
        if get_attr(hwnd,38,ct.byref(value),4) or value.value != 3:
            return False
        if extend(hwnd,(ct.c_int*4)(-1,-1,-1,-1)):
            return False
        set_style(client,-20,style | 0x80000)  # WS_EX_LAYERED on child HWNDs, Windows 8+
        opacity = 218 if dark else 228
        if style & 0x80000 or not (get_style(client,-20) & 0x80000 and alpha(client,0,opacity,2)):
            return False
        read_alpha = native(ct.windll.user32,"GetLayeredWindowAttributes",wt.BOOL,wt.HWND,
                            ct.c_void_p,ct.POINTER(ct.c_ubyte),ct.POINTER(wt.DWORD))
        actual, flags = ct.c_ubyte(), wt.DWORD()
        if not read_alpha(client,None,ct.byref(actual),ct.byref(flags)) or actual.value!=opacity or not flags.value & 2:
            return False
        attr(33,2)  # DWMWCP_ROUND
        ok = True
        return True
    finally:
        if not ok:
            set_style(client,-20,style)
            extend(hwnd,(ct.c_int*4)(0,0,0,0))
            attr(38,1)  # DWMSBT_NONE


def round_window(hwnd, width, height, radius, inset=0):
    create = native(ct.windll.gdi32,"CreateRoundRectRgn",wt.HANDLE,ct.c_int,ct.c_int,ct.c_int,
                    ct.c_int,ct.c_int,ct.c_int)
    apply = native(ct.windll.user32,"SetWindowRgn",ct.c_int,wt.HWND,wt.HANDLE,wt.BOOL)
    region = create(inset,inset,width-inset+1,height-inset+1,radius*2,radius*2)
    if region and not apply(hwnd,region,True):
        native(ct.windll.gdi32,"DeleteObject",wt.BOOL,wt.HANDLE)(region)


class HighContrast(ct.Structure):
    _fields_ = [("size", wt.UINT), ("flags", wt.DWORD), ("scheme", wt.LPWSTR)]


class MonitorInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("monitor", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]


class BitmapHeader(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("width", wt.LONG), ("height", wt.LONG),
                ("planes", wt.WORD), ("depth", wt.WORD), ("compression", wt.DWORD),
                ("bytes", wt.DWORD), ("xppm", wt.LONG), ("yppm", wt.LONG),
                ("used", wt.DWORD), ("important", wt.DWORD)]


class Blend(ct.Structure):
    _fields_ = [(name, ct.c_ubyte) for name in ("op", "flags", "alpha", "format")]


class Windows:
    def __init__(self):
        u, g = ct.WinDLL("user32", use_last_error=True), ct.WinDLL("gdi32", use_last_error=True)
        H, I, U, P = wt.HANDLE, ct.c_int, ct.c_uint, ct.c_void_p
        wp, lp = ct.c_size_t, ct.c_ssize_t
        self.dpi_context = native(u, "SetThreadDpiAwarenessContext", H, H)
        if not self.dpi_context(-4):  # PER_MONITOR_AWARE_V2, before creating Tk or other HWNDs
            raise ct.WinError(ct.get_last_error())
        self.cursor = native(u, "GetCursorPos", I, ct.POINTER(wt.POINT))
        self.monitor = native(u, "MonitorFromPoint", H, wt.POINT, U)
        self.info = native(u, "GetMonitorInfoW", I, H, ct.POINTER(MonitorInfo))
        self.dpi = native(ct.WinDLL("shcore"), "GetDpiForMonitor", ct.c_long, H, I, P, P)
        self.hit = native(u, "WindowFromPoint", H, wt.POINT)
        self.ancestor = native(u, "GetAncestor", H, H, U)
        self.process = native(u, "GetWindowThreadProcessId", U, H, ct.POINTER(wt.DWORD))
        self.foreground = native(u, "GetForegroundWindow", H)
        self.activate = native(u, "SetForegroundWindow", I, H)
        self.position = native(u, "SetWindowPos", I, H, H, I, I, I, I, U)
        self.show = native(u, "ShowWindow", I, H, I)
        self.destroy = native(u, "DestroyWindow", I, H)
        self.create = native(u, "CreateWindowExW", H, U, wt.LPCWSTR, wt.LPCWSTR, U,
                             I, I, I, I, H, H, H, P)
        self.subclass = native(u, "SetWindowLongPtrW", lp, H, I, lp)
        self.call = native(u, "CallWindowProcW", lp, lp, H, U, wp, lp)
        self.proc_type = ct.WINFUNCTYPE(lp, H, U, wp, lp)
        self.dc = native(g, "CreateCompatibleDC", H, H)
        self.dib = native(g, "CreateDIBSection", H, H, ct.POINTER(BitmapHeader), U, ct.POINTER(P), H, U)
        self.select = native(g, "SelectObject", H, H, H)
        self.del_obj = native(g, "DeleteObject", I, H)
        self.del_dc = native(g, "DeleteDC", I, H)
        self.update = native(u, "UpdateLayeredWindow", I, H, H, ct.POINTER(wt.POINT), ct.POINTER(wt.SIZE),
                             H, ct.POINTER(wt.POINT), U, ct.POINTER(Blend), U)

    def area(self, point):
        mon = self.monitor(wt.POINT(*point), 2)
        info = MonitorInfo(size=ct.sizeof(MonitorInfo))
        if not self.info(mon, ct.byref(info)):
            raise ct.WinError(ct.get_last_error())
        dx, dy = wt.UINT(96), wt.UINT(96)
        self.dpi(mon, 0, ct.byref(dx), ct.byref(dy))
        r = info.work
        return (r.left, r.top, r.right, r.bottom), max(1, dx.value/96)

    def point(self):
        p = wt.POINT()
        if not self.cursor(ct.byref(p)):
            return None  # secure/input desktop unavailable
        return p.x, p.y

    def window_at(self, point):
        child = self.hit(wt.POINT(*point))
        return self.ancestor(child, 2) if child else None

    def pid(self, hwnd):
        pid = wt.DWORD()
        if hwnd:
            self.process(hwnd, ct.byref(pid))
        return pid.value

    def upload(self, hwnd, image, pos):
        # Only the generated mascot enters this memory DC. No desktop DC or screen capture.
        dc = self.dc(None)
        if not dc:
            raise ct.WinError(ct.get_last_error())
        bmp = old = None
        try:
            size = image.width
            hdr = BitmapHeader(size=ct.sizeof(BitmapHeader), width=size, height=-size, planes=1, depth=32)
            bits = ct.c_void_p()
            bmp = self.dib(dc, ct.byref(hdr), 0, ct.byref(bits), None, 0)
            if not bmp:
                raise ct.WinError(ct.get_last_error())
            buf = image.convert("RGBa").tobytes("raw", "BGRa")
            ct.memmove(bits, buf, len(buf))
            old = self.select(dc, bmp)
            if not self.update(hwnd, None, ct.byref(wt.POINT(*pos)), ct.byref(wt.SIZE(size, size)),
                               dc, ct.byref(wt.POINT(0, 0)), 0, ct.byref(Blend(0, 0, 255, 1)), 2):
                raise ct.WinError(ct.get_last_error())
        finally:
            if old:
                self.select(dc, old)
            if bmp:
                self.del_obj(bmp)
            self.del_dc(dc)


class Desktop:
    def __init__(self, win, root):
        import make_icons
        from tkinter import ttk
        self.win, self.root = win, root
        self.native_theme = ttk.Style(root).theme_use()
        self.read_theme = lambda: "auto"
        self.read_appearance = windows_appearance
        self.apply_backdrop = backdrop
        self.skin_cache = {}
        self.refresh_job = None
        self.panel = None
        self.buttons = {}
        self.photo = make_icons.mark(tile=False)
        self.size = self.last_pos = self.decision = None
        # WS_EX_NOACTIVATE | LAYERED | TOOLWINDOW | TOPMOST. Only painted pixels hit-test.
        self.sprite = win.create(0x08080088, "STATIC", TITLE, 0x80000000, 0, 0, 1, 1,
                                 None, None, None, None)
        if not self.sprite:
            raise ct.WinError(ct.get_last_error())
        self.callback = win.proc_type(self.window_proc)
        self.previous = win.subclass(self.sprite, -4, ct.cast(self.callback, ct.c_void_p).value)
        if not self.previous:
            raise ct.WinError(ct.get_last_error())
        self.running = True

    def window_proc(self, hwnd, msg, wp, lp):
        if msg in (0x1A,0x15,0x31A,0x31E) and self.panel and self.refresh_job is None:
            # Settings/theme notifications are broadcast to top-level windows.
            self.refresh_job = self.root.after_idle(self.refresh_material)
        if msg == 0x21:  # WM_MOUSEACTIVATE
            return 3  # MA_NOACTIVATE: deliver the click without taking focus
        if msg == 0x84:
            return 1  # HTCLIENT on the nontransparent portion of the creature
        if msg in (0x202, 0x205):
            self.root.after_idle(self.controller.open)
            return 0
        return self.win.call(self.previous, hwnd, msg, wp, lp)

    def pointer(self):
        point = self.win.point()
        if point is None:
            return None
        area, scale = self.win.area(point)
        return point, area, max(28, min(round(50*scale), area[2]-area[0], area[3]-area[1]))

    def on_sprite(self, point):
        return self.win.window_at(point) == self.sprite

    def target_at(self, point):
        hwnd = self.win.window_at(point)
        pid = self.win.pid(hwnd)
        if hwnd and pid and pid != os.getpid():
            return Target(*point, hwnd, pid)
        return None

    def place(self, pos, size):
        if size != self.size:
            from PIL import Image
            self.win.upload(self.sprite, self.photo.resize((size, size), Image.Resampling.LANCZOS), pos)
            self.size = size
        if pos != self.last_pos:
            self.win.position(self.sprite, -1, *pos, size, size, 0x50)  # SHOWWINDOW | NOACTIVATE
            self.last_pos = pos

    def clear(self):
        self.win.show(self.sprite, 0)
        self.last_pos = self.decision = None
        if self.panel:
            self.panel.destroy()
            self.panel = None
            self.buttons.clear()
            self.entry = self.output = None

    def scrub(self):
        if self.panel:
            self.entry.state(["!disabled"])
            self.entry.delete(0, "end")
            self.output.configure(state="normal")
            self.output.delete("1.0", "end")
            self.output.configure(state="disabled")

    def quit(self):
        self.running = False
        self.root.quit()

    def close(self):
        self.clear()
        self.win.subclass(self.sprite, -4, self.previous)
        self.win.destroy(self.sprite)
        self.root.destroy()

    def hwnd(self):
        return self.win.ancestor(self.panel.winfo_id(), 2) if self.panel else None

    def show_panel(self, active):
        if not self.panel:
            return
        hwnd = self.hwnd()
        # Keep Tk's widget tree mapped during a capture handoff. Passive delivery
        # shows the native wrapper without activating it or changing keyboard focus.
        self.win.position(hwnd, -1, 0, 0, 0, 0, 0x53)
        if active:
            self.win.activate(hwnd)
            self.focus_question_or_response()

    def focus_question_or_response(self):
        if not self.entry.instate(["disabled"]):
            self.entry.focus_set()
        elif self.has_message:
            self.output.focus_set()

    def prepare(self, target):
        def matches(t):
            return self.win.window_at((t.x, t.y)) == t.hwnd and self.win.pid(t.hwnd) == t.pid
        if target and self.win.foreground() == self.hwnd() and self.return_hwnd != target.hwnd:
            return False
        return handoff(target, self.hwnd(), self.win.foreground, matches,
                       lambda: self.win.position(self.hwnd(), None, 0, 0, 0, 0, 0x97), self.win.activate)

    def style_panel(self, panel, scale, pref, appearance):
        from tkinter import ttk
        from PIL import Image, ImageDraw, ImageTk
        high, light, transparent = appearance
        palette = panel_palette(pref, high, light)
        self.colors = palette
        self.material = "contrast" if high else "opaque"
        styles = ttk.Style(panel)
        if high:
            panel.configure(background="SystemButtonFace")
            styles.theme_use(self.native_theme)
            self.names = {k:"" for k in ("shell","well","scroll","field","button","primary","quiet","menu","title","caption")}
            self.text_colors = dict(background="SystemWindow", foreground="SystemWindowText",
                                    selectbackground="SystemHighlight", selectforeground="SystemHighlightText")
            return
        styles.theme_use("clam")
        tag = f"G{round(scale*96)}{'D' if palette.body=='#252637' else 'L'}{'T' if transparent else 'O'}"
        if tag not in self.skin_cache:
            images = []
            def photo(image):
                ref = ImageTk.PhotoImage(image, master=panel)
                images.append(ref)
                return ref
            def element(kind, states):
                def skin(state):
                    img, border = glass_image(kind,palette,scale,transparent,state)
                    return photo(img), border
                normal, border = skin("normal")
                name = tag+"."+kind
                maps = [(state, skin(state)[0]) for state in states]
                styles.element_create(name,"image",normal,*maps,border=border,padding=0,width=1,height=1,sticky="nsew")
                return name
            def layout(suffix, skin, children=()):
                name = tag+"."+suffix
                opts = {"sticky":"nsew"}
                if children:
                    opts["children"] = children
                styles.layout(name,[(skin,opts)])
                return name
            def padded(padding, label):
                return [(padding,{"sticky":"nsew","children":[(label,{"sticky":"nsew"})]})]
            names = {}
            names["shell"] = layout("TFrame",element("shell",()))
            names["field"] = layout("TEntry",element("field",("focus",)),
                                    padded("Entry.padding","Entry.textarea"))
            px = lambda n: max(1,round(n*scale))
            styles.configure(names["field"], fieldbackground=palette.well,foreground=palette.text,
                             insertcolor=palette.text, selectbackground=palette.accent,
                             selectforeground=palette.on_accent,padding=(px(13),px(7)))
            for kind in ("button","primary","quiet"):
                skin = element(kind,("disabled","focus","active"))
                button = names[kind] = layout(kind+".TButton",skin,padded("Button.padding","Button.label"))
                fg = {"button":palette.text,"primary":palette.on_accent,"quiet":palette.muted}[kind]
                styles.configure(button, foreground=fg,background=palette.body,
                                 padding=(px(11) if kind!="quiet" else px(6),px(5)),anchor="center")
                styles.map(button, foreground=[("disabled",palette.muted)])
            names["well"] = layout("Well.TFrame",tag+".field")
            names["scroll"] = tag+".Vertical.TScrollbar"
            styles.configure(names["scroll"], background=palette.rim,troughcolor=palette.well,
                             bordercolor=palette.well,lightcolor=palette.rim,darkcolor=palette.rim,arrowsize=px(8))
            chevron = Image.new("RGBA",(px(14)*3,px(10)*3))
            ImageDraw.Draw(chevron).line([(px(x)*3,px(y)*3) for x,y in ((4,4),(7,7),(10,4))],
                                         fill=palette.muted,width=max(3,px(1.4)*3),joint="curve")
            arrow = photo(chevron.resize((px(14),px(10)),Image.Resampling.LANCZOS))
            styles.element_create(tag+".arrow","image",arrow,sticky="")
            names["menu"] = layout("TMenubutton",tag+".quiet", [("Menubutton.padding", {"sticky":"nsew",
                "children":[(tag+".arrow",{"side":"right"}),("Menubutton.label",{"side":"left"})]})])
            styles.configure(names["menu"],background=palette.body,foreground=palette.muted,
                             borderwidth=0,relief="flat",padding=(px(6),px(5)),arrowsize=px(9),arrowcolor=palette.muted)
            styles.map(names["menu"],background=[("active",palette.well)],bordercolor=[("focus",palette.accent)])
            for role, fg, font in (("title",palette.text,("Segoe UI Semibold",10)),
                                   ("caption",palette.muted,("Segoe UI",9))):
                name = names[role] = tag+"."+role+".TLabel"
                styles.configure(name,background=palette.body,foreground=fg,font=font)
            mark_img = Image.new("RGBA",(px(31),px(25)))
            mark_img.alpha_composite(self.photo.resize((px(25),px(25)),Image.Resampling.LANCZOS))
            mark = photo(mark_img)
            n = px(13)*3
            glyph = Image.new("RGBA",(n,n))
            d = ImageDraw.Draw(glyph)
            for first,last in (((.22,.22),(.78,.78)),((.78,.22),(.22,.78))):
                d.line((first[0]*n,first[1]*n,last[0]*n,last[1]*n),fill=palette.muted,width=max(2,round(n*.10)))
            close = photo(glyph.resize((px(13),px(13)),Image.Resampling.LANCZOS))
            self.skin_cache[tag] = names,mark,close,images
        self.names,self.mark_photo,self.cross_photo,_ = self.skin_cache[tag]
        self.text_colors = dict(background=palette.well,foreground=palette.text,
                                selectbackground=palette.accent,selectforeground=palette.on_accent)
        if transparent:
            self.material = "fallback"
        panel.configure(background=palette.body)

    def fit_panel(self):
        self.panel.update_idletasks()
        pt, area, scale = self.anchor
        w = min(max(round(372*scale), self.panel.winfo_reqwidth()), area[2]-area[0])
        h = min(self.panel.winfo_reqheight(), area[3]-area[1])
        x, y = anchored(pt, area, w, h, round(16*scale))
        self.win.position(self.hwnd(), -1, x, y, w, h, 0x10)
        if self.material == "acrylic":
            # Leave a real compositor rim behind the translucent control plate.
            round_window(self.panel.winfo_id(), w, h, round(17*scale), round(3*scale))
        elif self.material != "contrast":
            round_window(self.hwnd(), w, h, round(20*scale))

    def open_panel(self, target):
        import tkinter as tk
        self.return_hwnd = self.win.foreground()
        self.win.show(self.sprite, 0)
        self.last_pos = None
        panel = self.panel = tk.Toplevel(self.root)
        panel.withdraw()
        panel.overrideredirect(True)
        panel.title(TITLE)
        panel.iconbitmap(str(Path(__file__).with_name("assets") / "myrecall.ico"))
        pt = (target.x, target.y) if target else (self.win.point() or (0, 0))
        area, scale = self.win.area(pt)
        self.anchor = pt, area, scale
        self.root.tk.call("tk", "scaling", scale * 96 / 72)
        self.build_panel()
        panel.deiconify()
        panel.update_idletasks()
        self.finish_material()
        self.show_panel(True)

    def build_panel(self):
        import tkinter as tk
        from tkinter import ttk
        panel = self.panel
        scale = self.anchor[2]
        self.appearance = self.read_theme(), self.read_appearance()
        self.style_panel(panel, scale, *self.appearance)
        glass = self.colors is not None
        px = lambda n: max(1,round(n*scale))
        panel.bind("<Alt-F4>", lambda e: self.controller.action("dismiss"))
        panel.protocol("WM_DELETE_WINDOW", lambda: self.controller.action("dismiss"))
        panel.bind("<Escape>", lambda e: self.controller.action("dismiss"))
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(0, weight=1)
        frame = self.plate = ttk.Frame(panel, style=self.names["shell"], padding=(px(16),px(11),px(16),px(12)))
        frame.grid(sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(3, weight=1)
        self.label = ttk.Label(frame, text="Ask about what you pointed at", style=self.names["title"])
        if glass:
            self.label.configure(image=self.mark_photo,compound="left",padding=(0,0,px(5),0))
        self.label.grid(row=0,column=0,sticky="w")
        self.entry = ttk.Entry(frame, style=self.names["field"], font=("Segoe UI", 11))
        self.entry.grid(row=1,column=0,columnspan=2,sticky="ew",pady=(px(6),px(7)))
        frame.columnconfigure(1,weight=0)
        self.entry.bind("<Return>", lambda e: self.controller.action(
            "answer" if self.controller.pending else "ask", self.entry.get()))
        panel.bind("<Alt-q>", lambda e: self.focus_question_or_response())
        body = self.colors.body if glass else "SystemButtonFace"
        actions = tk.Frame(frame,background=body)
        actions.grid(row=4,column=0,sticky="w")
        self.result_label = ttk.Label(frame,text="Response",style=self.names["caption"])
        self.result_label.grid(row=2,column=0,columnspan=2,sticky="w",pady=(0,px(3)))
        result = self.result_frame = ttk.Frame(frame,style=self.names["well"],padding=(px(6),px(5)))
        result.grid(row=3,column=0,columnspan=2,sticky="nsew",pady=(0,px(9)))
        self.output = tk.Text(result, wrap="word", width=25, height=3, takefocus=1, state="disabled",
                              font="TkDefaultFont", padx=7, pady=5, relief="flat", **self.text_colors)
        result.columnconfigure(0,weight=1)
        result.rowconfigure(0,weight=1)
        scroll = ttk.Scrollbar(result,command=self.output.yview,style=self.names["scroll"])
        self.output.grid(row=0,column=0,sticky="nsew")
        def scroll_range(first, last):
            scroll.set(first,last)
            if float(first)>0 or float(last)<1:
                scroll.grid(row=0,column=1,sticky="ns")
            else:
                scroll.grid_remove()
        self.output.configure(yscrollcommand=scroll_range)
        self.output.bind("<Tab>", lambda e: (e.widget.tk_focusNext().focus_set(), "break")[1])
        self.output.bind("<Shift-Tab>", lambda e: (e.widget.tk_focusPrev().focus_set(), "break")[1])
        panel.bind("<Alt-s>", lambda e: self.output.focus_set() if self.has_message else None)
        bottom = tk.Frame(frame,background=body)
        bottom.grid(row=4,column=1,sticky="e")
        for kind, title in (("ask","Ask"), ("act","Act"), ("approve","Approve step"), ("skip","Skip"),
                            ("answer","Answer"), ("stop","Stop task"), ("dismiss","Dismiss"),
                            ("hide","Hide Capy")):
            parent = frame if kind == "dismiss" else (bottom if kind == "hide" else actions)
            role = "primary" if kind in ("ask","answer") else ("quiet" if kind in ("dismiss","hide") else "button")
            b = ttk.Button(parent,text=title,width=0,style=self.names[role],takefocus=True,
                           command=lambda k=kind: self.controller.action(k,self.entry.get()))
            self.buttons[kind] = b
            if kind == "dismiss":
                if glass:
                    b.configure(image=self.cross_photo,compound="none")
                b.grid(row=0,column=1,sticky="e")
            elif kind == "hide":
                b.configure(text="Hide")
                b.pack(side="left",padx=(0,px(3)))
        more = self.more = ttk.Menubutton(bottom,text="Full app",width=0,takefocus=True,style=self.names["menu"])
        menu = tk.Menu(more, tearoff=False)
        for label, kind in (("Home", "hub"), ("Full agent", "agent"), ("Settings", "prefs")):
            menu.add_command(label=label, command=lambda k=kind: self.controller.action(k))
        more.configure(menu=menu)
        more.pack(side="left")
        self.has_message = None
        self.controller.render()

    def finish_material(self):
        panel = self.panel
        if self.material == "fallback":
            # The mapped wrapper owns the backdrop. Clear its temporary fallback region.
            native(ct.windll.user32,"SetWindowRgn",ct.c_int,wt.HWND,wt.HANDLE,wt.BOOL)(self.hwnd(),None,True)
            if self.apply_backdrop(self.hwnd(),panel.winfo_id(),self.colors.body=="#252637"):
                self.material = "acrylic"
                gap = max(1,round(self.anchor[2]*3))
                self.plate.grid_configure(padx=gap,pady=gap)
        self.fit_panel()

    def refresh_material(self):
        self.refresh_job = None
        if not self.panel or (self.read_theme(), self.read_appearance()) == self.appearance:
            return
        # Keep the trusted wrapper, frozen target, and action/decision IDs intact.
        # Rebuild only child controls; this also works while the request is withdrawn.
        hwnd, client = self.hwnd(), self.panel.winfo_id()
        focus = self.panel.focus_get()
        controls = dict(self.buttons, entry=self.entry, output=self.output, menu=self.more)
        role = next((key for key,widget in controls.items() if widget == focus), None)
        draft = "" if self.controller.locked else self.entry.get()
        cursor = self.entry.index("insert")
        if self.material == "acrylic":
            user = ct.windll.user32
            get_style = native(user,"GetWindowLongPtrW",ct.c_ssize_t,wt.HWND,ct.c_int)
            native(user,"SetWindowLongPtrW",ct.c_ssize_t,wt.HWND,ct.c_int,ct.c_ssize_t)(
                client,-20,get_style(client,-20) & ~0x80000)
            dwm = ct.windll.dwmapi
            native(dwm,"DwmExtendFrameIntoClientArea",ct.c_long,wt.HWND,ct.c_void_p)(hwnd,(ct.c_int*4)())
            native(dwm,"DwmSetWindowAttribute",ct.c_long,wt.HWND,wt.DWORD,ct.c_void_p,wt.DWORD)(
                hwnd,38,ct.byref(ct.c_int(1)),4)
        reset = native(ct.windll.user32,"SetWindowRgn",ct.c_int,wt.HWND,wt.HANDLE,wt.BOOL)
        reset(client,None,False)
        reset(hwnd,None,False)
        self.plate.destroy()
        self.build_panel()
        disabled = self.entry.instate(["disabled"])
        self.entry.state(["!disabled"])
        self.entry.insert(0,draft)
        self.entry.icursor(cursor)
        if disabled:
            self.entry.state(["disabled"])
        self.finish_material()
        if role and self.win.foreground() == hwnd:
            dict(self.buttons, entry=self.entry, output=self.output, menu=self.more)[role].focus_set()

    def render(self, message, ready, pending, run, busy, focus):
        if not self.panel:
            return
        pid = pending.get("id") if pending else None
        question = pending and pending.get("kind") == "question"
        if pid != self.decision:
            self.decision = pid
            if question:
                self.entry.state(["!disabled"])
                self.entry.delete(0, "end")
        self.entry.state(["!disabled"] if ready or question else ["disabled"])
        self.label.configure(text="Answer the agent" if question else "Ask about what you pointed at")
        self.result_label.configure(text="Review step" if pending and not question else ("Status" if busy else "Response"))
        if self.output.get("1.0", "end-1c") != message:
            self.output.configure(state="normal")
            self.output.delete("1.0", "end")
            self.output.insert("1.0", message)
            self.output.configure(state="disabled")
        visible = (["answer"] if question else ["approve","skip"]) if pending else ([] if run else ["ask","act"])
        if run:
            visible.append("stop")
        for key in ("ask","act","approve","skip","answer","stop"):
            b = self.buttons[key]
            if key in visible:
                b.pack(side="left", padx=(0, 5))
                enabled = not busy and (ready or bool(run))
                b.state(["!disabled"] if enabled else ["disabled"])
            else:
                b.pack_forget()
        if bool(message) != self.has_message:
            self.has_message = bool(message)
            for section in (self.result_label, self.result_frame):
                section.grid() if message else section.grid_remove()
            self.fit_panel()
        if focus == "input":
            self.entry.focus_set()


def run(hub, pid):
    import tkinter as tk
    win = Windows()
    root = tk.Tk()
    root.withdraw()
    ui = Desktop(win, root)
    ui.read_theme = hub.preferred_theme
    replies = queue.SimpleQueue()
    closed = threading.Event()
    delivery = threading.Lock()
    timer = None
    quick_until = 0.0

    def call(path, body):
        try:
            return hub.request(path, body)
        except HubError as err:
            return HubError(err.code, str(err))
        except (OSError, ValueError, HTTPException):
            return HubError(0, "Capy Space could not be reached.")

    def send(generation, kind, path, body):
        nonlocal timer, quick_until
        if kind in ("ask", "act"):
            # Briefly check the local reply queue more often after submission.
            # Only the Tk thread owns this timer. Slow calls return to 80 ms.
            quick_until = time.monotonic() + .16
            if timer is not None:
                root.after_cancel(timer)
                timer = root.after(12, tick)

        def work():
            value = call(path, body)
            with delivery:
                if not closed.is_set():
                    replies.put((generation, kind, value))
                    return
            run_id = returned_run(value) if kind == "act" else None
            if run_id:
                call(AGENT+"stop", {"run_id": run_id})
        # Let an already-issued Act obtain its run ID and release it even if the
        # GUI exits. A stop request never relies on whatever task is current.
        threading.Thread(target=work, daemon=kind not in ("act", "release")).start()

    controller = ui.controller = Overlay(ui, send, pid)

    def watch():
        while not closed.is_set():
            replies.put((None, "status", call(BASE+"status", None)))
            closed.wait(.5)

    def tick():
        nonlocal timer
        timer = None
        while ui.running:
            try:
                generation, kind, value = replies.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                controller.status(value)
            else:
                controller.reply(generation, kind, value)
        if ui.running:
            now = time.monotonic()
            controller.tick(now)
            delay = 32 if controller.mode == "follow" else 80
            if now < quick_until and (controller.busy or controller.run and not controller.pending):
                delay = 12
            timer = root.after(delay, tick)

    try:
        threading.Thread(target=watch, daemon=True).start()
        root.after_idle(tick)
        root.mainloop()
    finally:
        with delivery:
            closed.set()
        if timer is not None:
            root.after_cancel(timer)
        controller.clear("hidden")
        while not replies.empty():
            _, kind, value = replies.get_nowait()
            if kind == "act":
                controller.cancel_owned(returned_run(value))
        ui.close()


def register(hub, secret, pid):
    if not secret:
        return False
    result = hub.request(BASE+"register", {"instance": secret, "pid": pid})
    return result.get("ok") is True


def acquire_instance(create, close, last_error, sleep=time.sleep):
    # On a rapid restart the old venv child may still be processing its final
    # status poll. A handle to its existing mutex must be closed between tries.
    for attempt in range(25):
        ct.set_last_error(0)
        handle = create(None, False, MUTEX_NAME)
        if not handle:
            return None
        if last_error() != 183:  # ERROR_ALREADY_EXISTS
            return handle
        close(handle)
        if attempt < 24:
            sleep(.1)
    return None


def main():
    secret = os.environ.pop("CAPY_OVERLAY_INSTANCE", "")
    if not secret or os.name != "nt":
        return 1
    k = ct.WinDLL("kernel32", use_last_error=True)
    mutex = native(k, "CreateMutexW", wt.HANDLE, ct.c_void_p, wt.BOOL, wt.LPCWSTR)
    close = native(k, "CloseHandle", wt.BOOL, wt.HANDLE)
    handle = acquire_instance(mutex, close, ct.get_last_error)
    if not handle:
        return 1
    try:
        root = Path(os.environ.get("MYRECALL_ROOT") or (Path(os.environ["LOCALAPPDATA"]) / "MyRecall"))
        hub = Hub(root)
        pid = os.getpid()
        if not register(hub, secret, pid):
            return 1
        del secret
        run(hub, pid)
        return 0
    except (OSError, ValueError, HubError):
        return 1
    finally:
        close(handle)


if __name__ == "__main__":
    raise SystemExit(main())
