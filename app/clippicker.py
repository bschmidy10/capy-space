"""On-demand native clipboard history picker. Clipboard ownership stays with the hub."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import re
import socket
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

import hubipc


PAGE = 9
LOCK_PORT = 18206
DEFAULT_HOTKEY = "ctrl+shift+c"
LOCK_STATUS = "/api/lock/status"


class Locked(Exception):
    pass


def config(root):
    try:
        value = json.loads((root / "config.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Invalid configuration")
    return value


class Hub:
    def __init__(self, root, port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid port")
        self.base = f"http://127.0.0.1:{port}"
        self.token = root / "data/token.txt"

    def __call__(self, path, body=None):
        headers = {"Content-Type": "application/json", "X-MyRecall": "1",
                   "X-MyRecall-Token": self.token.read_text(encoding="utf-8").strip()}
        req = Request(self.base + path, None if body is None else json.dumps(body).encode(), headers)
        # Restoring a large screenshot decodes PNG and prepares the native bitmap before replying.
        copying = body is not None and path.endswith("/copy")
        with hubipc.open_request(req, timeout=30 if copying else 3) as response:
            raw = response.read(4_000_001)
            if len(raw) > 4_000_000:
                raise ValueError("Clipboard reply too large")
            return json.loads(raw)


@dataclass(frozen=True)
class Row:
    id: int
    label: str
    pinned: bool
    key: str


def listing(reply, limit):
    items = reply["items"]
    if not isinstance(items, list) or len(items) > limit or type(reply["more"]) is not bool:
        raise ValueError("Invalid clipboard page")
    rows = []
    for item in items:
        if type(item["id"]) is not int or item["id"] < 1 or type(item["pinned"]) is not bool:
            raise ValueError("Invalid clipboard item")
        text = " ".join(item["text"][:180].split()) if isinstance(item["text"], str) else ""
        app = " ".join(str(item.get("app") or "")[:40].split())
        title = text or ("Image" if item["kind"] == "image" else "Clipboard item")
        key = item.get("pin_key") or ""
        key = key.lower() if isinstance(key, str) and len(key) == 1 and key.lower() in "abcdefghijklmnopqrstuvwxyz[];',./-=\\" else ""
        prefix = (f"★ {key.upper()}  " if key else "★  ") if item["pinned"] else ""
        rows.append(Row(item["id"], prefix + title + ("  ·  " + app if app else ""), item["pinned"], key))
    return rows, reply["more"]


@dataclass(frozen=True)
class Target:
    window: int
    pid: int
    focus: int


class GUIThreadInfo(ct.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD)] + [
        (field, wt.HWND) for field in ("active", "focus", "capture", "menu", "move", "caret")
    ] + [("rcCaret", wt.RECT)]


class MonitorInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("bounds", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]


class Windows:
    def __init__(self):
        user = ct.WinDLL("user32", use_last_error=True)
        def bind(name, result, *args):
            fn = getattr(user, name)
            fn.argtypes, fn.restype = args, result
            return fn
        self.foreground = bind("GetForegroundWindow", wt.HWND)
        self.root = bind("GetAncestor", wt.HWND, wt.HWND, wt.UINT)
        self.thread = bind("GetWindowThreadProcessId", wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD))
        self.gui = bind("GetGUIThreadInfo", wt.BOOL, wt.DWORD, ct.POINTER(GUIThreadInfo))
        self.activate = bind("SetForegroundWindow", wt.BOOL, wt.HWND)
        self.visible = bind("IsWindowVisible", wt.BOOL, wt.HWND)
        self.protect = bind("SetWindowDisplayAffinity", wt.BOOL, wt.HWND, wt.DWORD)
        self.sequence = bind("GetClipboardSequenceNumber", wt.DWORD)
        self.send = bind("SendMessageTimeoutW", ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM,
                         wt.LPARAM, wt.UINT, wt.UINT, ct.POINTER(ct.c_size_t))
        self.register = bind("RegisterHotKey", wt.BOOL, wt.HWND, ct.c_int, wt.UINT, wt.UINT)
        self.unregister = bind("UnregisterHotKey", wt.BOOL, wt.HWND, ct.c_int)
        self.message = bind("GetMessageW", ct.c_int, ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
        self.monitor = bind("MonitorFromWindow", wt.HANDLE, wt.HWND, wt.DWORD)
        self.monitor_info = bind("GetMonitorInfoW", wt.BOOL, wt.HANDLE, ct.POINTER(MonitorInfo))
        self.rect = bind("GetWindowRect", wt.BOOL, wt.HWND, ct.POINTER(wt.RECT))
        self.move = bind("SetWindowPos", wt.BOOL, wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT)
        self.class_name = bind("RealGetWindowClassW", wt.UINT, wt.HWND, wt.LPWSTR, wt.UINT)
        self.style = bind("GetWindowLongW", wt.LONG, wt.HWND, ct.c_int)
        self.enabled = bind("IsWindowEnabled", wt.BOOL, wt.HWND)
        self.has_format = bind("IsClipboardFormatAvailable", wt.BOOL, wt.UINT)
        self.create = bind("CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                           ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, ct.c_void_p)
        self.destroy = bind("DestroyWindow", wt.BOOL, wt.HWND)
        self.show = bind("ShowWindow", wt.BOOL, wt.HWND, ct.c_int)

    def notice(self, panel, message):
        rect = wt.RECT()
        if not self.rect(panel, ct.byref(rect)):
            return None
        # An opaque, nonactivating system label containing no history data.
        width = max(360, rect.right - rect.left)
        hwnd = self.create(0x080000A8, "STATIC", message, 0x80800201, rect.left, rect.top,
                           width, 42, None, None, None, None)
        if hwnd:
            self.show(hwnd, 4)  # SW_SHOWNOACTIVATE
        return hwnd

    def center(self, panel, target):
        info = MonitorInfo(size=ct.sizeof(MonitorInfo))
        r = wt.RECT()
        if self.monitor_info(self.monitor(target, 2), ct.byref(info)) and self.rect(panel, ct.byref(r)):
            area = info.work
            x = area.left + max(0, (area.right-area.left-r.right+r.left) // 2)
            y = area.top + max(0, (area.bottom-area.top-r.bottom+r.top) // 2)
            self.move(panel, None, x, y, 0, 0, 0x0015)  # NOSIZE | NOZORDER | NOACTIVATE

    def pid(self, hwnd):
        owner = wt.DWORD()
        tid = self.thread(hwnd, ct.byref(owner))
        return tid, owner.value

    def capture(self):
        hwnd = self.foreground()
        if not hwnd:
            return None
        tid, pid = self.pid(hwnd)
        if not tid or not pid:
            return None
        info = GUIThreadInfo(cbSize=ct.sizeof(GUIThreadInfo))
        focus = info.focus if self.gui(tid, ct.byref(info)) and info.active == hwnd else 0
        bound = Target(hwnd, pid, focus or 0)
        if focus and not self.valid(bound):
            bound = Target(hwnd, pid, 0)
        return bound if self.foreground() == hwnd else None

    def valid(self, target):
        return bool(target and target.focus and self.visible(target.window)
                    and self.root(target.focus, 2) == target.window
                    and self.pid(target.window)[1] == target.pid and self.pid(target.focus)[1] == target.pid)

    def paste_to(self, focus):
        # WM_PASTE goes to this control. Never send a system-wide keystroke.
        return bool(self.send(focus, 0x0302, 0, 0, 0x0022, 350, ct.byref(ct.c_size_t())))

    def can_paste(self, target):
        name = ct.create_unicode_buffer(128)
        if (not self.enabled(target.window) or not self.enabled(target.focus)
                or self.style(target.focus, -16) & 0x0800  # ES_READONLY
                or not self.class_name(target.focus, name, len(name))):
            return False
        cls = name.value.casefold()
        if cls == "edit":
            return bool(self.has_format(13))  # CF_UNICODETEXT
        if cls in ("richedit", "richedit20a", "richedit20w", "richedit50w", "richeditd2dpt"):
            can = ct.c_size_t()
            return bool(self.send(target.focus, 0x0432, 0, 0, 0x0022, 150, ct.byref(can)) and can.value)
        return False


def restore_and_paste(win, panel, target, sequence):
    if type(sequence) is not int or not 0 < sequence <= 0xffffffff or win.sequence() != sequence:
        return "Clipboard changed or unverified. Choose the item again."
    manual = "Copied. Press Ctrl+V in the destination to paste."
    if (not target or target.pid == os.getpid() or not win.valid(target) or win.foreground() != panel
            or not win.can_paste(target) or win.foreground() != panel):
        return manual
    restored = win.activate(target.window)
    if not restored or win.capture() != target or not win.can_paste(target):
        return manual
    if win.capture() != target:
        return manual
    if win.sequence() != sequence:
        return "Clipboard changed. Choose the item again."
    if not win.paste_to(target.focus):
        return "Copied. Check the destination before pasting manually."
    return None


class Picker:
    def __init__(self, root, win, request, prefs):
        self.root, self.win, self.request, self.prefs = root, win, request, prefs
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="clip-picker")
        self.window = self.target = self.panel = None
        self.rows, self.tasks = [], {}
        self.after = None

    def toggle(self, target):
        if self.window:
            self.hide()
            return
        if not target or self.win.capture() != target:
            return
        import tkinter as tk
        import nativeglass
        prefs = self.prefs()
        self.auto = prefs.get("clipboard_auto_paste") is True
        w = self.window = tk.Toplevel(self.root)
        w.withdraw()
        w.title("Capy Space Clipboard")
        w.attributes("-toolwindow", True)
        w.attributes("-topmost", True)
        w.protocol("WM_DELETE_WINDOW", self.hide)
        self.target, self.closed = target, threading.Event()
        self.revealed = False
        self.offset, self.more, self.revision = 0, False, 0
        self.stack = []  # clip ids queued for "Paste next" (Alt+S), shared with the hub (/api/clips/stack)
        self.due = self.probe = time.monotonic()
        skin = nativeglass.Surface(w, lambda: prefs.get("theme", "auto"))
        self.search = tk.StringVar(w)
        skin.paint(tk.Label(w, text="Search clipboard", anchor="w"), bg="surface", fg="text").pack(fill="x", padx=10)
        entry = skin.entry(w, textvariable=self.search, width=48)
        entry.pack(fill="x", padx=10, pady=(0, 6))
        self.listbox = skin.paint(tk.Listbox(w, height=PAGE, width=52, exportselection=False,
                                  activestyle="underline", selectmode="browse"), bg="inset", fg="text",
                                  selectbackground="accent", selectforeground="accent_text")
        self.listbox.pack(fill="both", expand=True, padx=10)
        line = skin.paint(tk.Frame(w), bg="surface")
        line.pack(fill="x", padx=10, pady=5)
        self.pin_btn = skin.button(line, "Pin", lambda: self.act("pin"))
        self.pin_btn.pack(side="left")
        skin.button(line, "Delete", lambda: self.act("delete")).pack(side="left")
        self.next_btn = skin.button(line, "Next", lambda: self.page(1))
        self.next_btn.pack(side="right")
        self.prev_btn = skin.button(line, "Previous", lambda: self.page(-1))
        self.prev_btn.pack(side="right")
        self.message = tk.StringVar(w)
        skin.paint(tk.Label(w, textvariable=self.message, anchor="w"), bg="surface", fg="muted").pack(fill="x", padx=10, pady=(0,5))
        self.search.trace_add("write", self.changed)
        def bind(widget, spec, action):
            def run(event):
                action(event)
                return "break"
            widget.bind(spec, run)
        bind(w, "<Escape>", lambda _: self.hide())
        for widget in (entry, self.listbox):
            for spec, action in [("<Return>", "choose"), ("<Alt-Return>", "paste"),
                                 ("<Alt-Shift-Return>", "plain"), ("<Alt-p>", "pin"),
                                 ("<Alt-Delete>", "delete"), ("<Control-p>", "pin"),
                                 ("<Control-Delete>", "delete"), ("<Alt-s>", "stack")]:
                bind(widget, spec, lambda _, a=action: self.act(a))
            for n in range(1, PAGE+1):
                bind(widget, f"<Control-Key-{n}>", lambda _, i=n-1: self.act("paste", i))
                bind(widget, f"<Alt-Key-{n}>", lambda _, i=n-1: self.act("paste", i))
                bind(widget, f"<Alt-Shift-Key-{n}>", lambda _, i=n-1: self.act("plain", i))
            bind(widget, "<Alt-Shift-KeyPress>", self.shift_shortcut)
            bind(widget, "<Prior>", lambda _: self.page(-1))
            bind(widget, "<Next>", lambda _: self.page(1))
        bind(entry, "<Down>", lambda _: self.step(1))
        bind(entry, "<Up>", lambda _: self.step(-1))
        for spec, action in [("<ButtonRelease-1>", "choose"), ("<Alt-ButtonRelease-1>", "paste"),
                             ("<Alt-Shift-ButtonRelease-1>", "plain")]:
            bind(self.listbox, spec, lambda event, a=action: self.click(event, a))
        self.listbox.bind("<<ListboxSelect>>", lambda _: self.selection_label())
        w.bind("<FocusOut>", lambda _: w.after_idle(self.check_focus) if self.window is w else None)
        w.bind("<Deactivate>", lambda e: self.hide() if e.widget is w and self.window is w else None)
        w.bind("<Unmap>", lambda e: self.hide() if e.widget is w and self.window is w else None)
        w.update_idletasks()
        if self.win.capture() != target:
            self.hide()
            return
        w.deiconify()
        w.update_idletasks()
        self.panel = self.win.root(w.winfo_id(), 2)
        if self.panel:
            self.win.center(self.panel, target.window)
        if (not self.panel or not self.win.protect(self.panel, 0x11) or
                self.win.foreground() not in (self.panel, target.window) or not self.win.activate(self.panel)):
            self.hide()
            return
        entry.focus_set()
        self.refresh(0)  # the first page loads at once; typing waits a moment for the next key
        self.submit("stack", "/api/clips/stack", None, ("stack", None))
        self.tick()

    def check_focus(self):
        if self.window and self.panel and self.win.foreground() != self.panel:
            self.hide()

    def hide(self):
        w, self.window = self.window, None
        if not w:
            return
        self.closed.set()
        if self.after:
            self.root.after_cancel(self.after)
        self.after = None
        for future, _ in self.tasks.values():
            future.cancel()
        self.tasks.clear()
        self.target = self.panel = None
        self.rows.clear()
        self.listbox.delete(0, "end")
        self.search.set("")
        self.message.set("")
        w.destroy()

    def notice(self, text):
        hwnd = self.win.notice(self.panel, text)
        if hwnd:
            self.root.after(2200, self.win.destroy, hwnd)

    def locked(self):
        if not self.revealed:
            self.notice("Clipboard is locked. Open Clipboard in Capy Space to unlock.")
        self.hide()

    def changed(self, *_):
        if self.window:
            self.offset = 0
            self.refresh()

    def refresh(self, delay=.10):
        self.rows.clear()
        self.listbox.delete(0, "end")
        self.more = False
        self.next_btn.state(["disabled"])
        self.prev_btn.state(["!disabled" if self.offset else "disabled"])
        self.revision += 1
        self.due = time.monotonic() + delay
        self.message.set("Searching…")

    def page(self, direction):
        if "action" in self.tasks or (direction > 0 and not self.more) or (direction < 0 and not self.offset):
            return
        self.offset += direction * PAGE
        self.refresh()

    def selection_label(self):
        i = self.selected()
        self.pin_btn.configure(text="Unpin" if i is not None and self.rows[i].pinned else "Pin")

    def selected(self):
        indices = self.listbox.curselection()
        return indices[0] if indices and indices[0] < len(self.rows) else None

    def select(self, index):
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(index)
        self.listbox.activate(index)
        self.listbox.see(index)
        self.selection_label()

    def step(self, direction):
        if self.rows:
            self.select(max(0, min(len(self.rows)-1, (self.selected() or 0) + direction)))

    def click(self, event, action):
        i = self.listbox.nearest(event.y)
        bounds = self.listbox.bbox(i) if self.rows and i >= 0 else None
        if bounds and bounds[1] <= event.y < bounds[1] + bounds[3]:
            self.act(action, i)

    def shift_shortcut(self, event):
        # Shifted number keys may have punctuation keysyms on the current layout.
        if 0x31 <= event.keycode <= 0x39:
            self.act("plain", event.keycode - 0x31)
            return
        key = event.keysym.lower()
        key = {186:";",187:"=",188:",",189:"-",190:".",191:"/",219:"[",220:"\\",221:"]",222:"'"}.get(event.keycode, key)
        if len(key) != 1 or key not in "abcdefghijklmnopqrstuvwxyz[];',./-=\\" or "action" in self.tasks:
            return
        for i, row in enumerate(self.rows):
            if row.pinned and row.key == key:
                self.act("choose", i)
                return
        self.find_pin(key, 0)

    def find_pin(self, key, offset):
        self.submit("action", f"/api/clips/manager?limit=26&offset={offset}&q=", None,
                    ("key", (key, offset, self.revision)), 26)

    def act(self, action, index=None):
        if not self.window or self.win.foreground() != self.panel or "action" in self.tasks:
            return
        i = self.selected() if index is None else index
        if i is None or not 0 <= i < len(self.rows):
            return
        self.act_row(action, self.rows[i])

    def act_row(self, action, row):
        if action == "stack":
            ids = [i for i in self.stack if i != row.id] if row.id in self.stack else [*self.stack, row.id]
            # Show the change now, so a quick second Alt+S builds on it rather than on a reply still in flight.
            self.stack = ids
            self.label_rows()
            self.hint()
            self.submit("stack", "/api/clips/stack", {"ids": ids}, ("stack", None))
            return
        if action == "pin":
            route, body = "pin", {"pinned": not row.pinned}
        elif action == "delete":
            route, body = "delete", {}
        else:
            self.message.set("Copying…")
            route, body = "copy", {"plain": action == "plain"}
            action = "paste" if action in ("paste", "plain") or self.auto else "copy"
        self.submit("action", f"/api/clips/{row.id}/{route}", body, (action, self.revision))

    def submit(self, slot, path, body=None, tag=None, limit=0):
        closed = self.closed
        def run():
            if closed.is_set():
                return None
            try:
                reply = self.request(path, body)
                if path == LOCK_STATUS:
                    if reply.get("locked") is True:
                        raise Locked
                    return reply.get("locked") is False
                if closed.is_set():
                    return None
                access = self.request(LOCK_STATUS)
                if access.get("locked") is True:
                    raise Locked
                if access.get("locked") is not False:
                    raise PermissionError
                return listing(reply, limit) if limit else reply
            except HTTPError as exc:
                with exc:
                    if exc.code == 423:
                        raise Locked from None
                    if exc.code in (401, 403):
                        raise PermissionError from None
                    raise
        self.tasks[slot] = self.pool.submit(run), tag

    def tick(self):
        self.after = None
        self.check_focus()
        for slot in ("lock", "list", "action", "stack"):
            if not self.window:
                return
            task = self.tasks.get(slot)
            if not task or not task[0].done():
                continue
            del self.tasks[slot]
            future, tag = task
            try:
                result = future.result()
                if slot == "lock":
                    if not result:
                        self.hide()
                elif slot == "list":
                    if tag == self.revision:
                        self.render(*result)
                else:
                    self.applied(tag, result)
            except Locked:
                self.locked()
            except PermissionError:
                self.hide()
            except Exception:
                if slot == "lock":
                    self.hide()
                elif slot == "stack":
                    self.message.set("Couldn’t change the paste stack. Try again.")
                elif self.window:
                    self.refresh()
                    self.due = None
                    self.message.set("Clipboard unavailable. Search again or reopen the picker.")
        if not self.window:
            return
        now = time.monotonic()
        if now >= self.probe and "lock" not in self.tasks:
            self.submit("lock", LOCK_STATUS)
            self.probe = now + .4
        if self.due is not None and now >= self.due and "list" not in self.tasks:
            params = urlencode({"q": self.search.get()[:256], "limit": PAGE, "offset": self.offset})
            self.submit("list", "/api/clips/manager?" + params, tag=self.revision, limit=PAGE)
            self.due = None
        self.after = self.root.after(45, self.tick)

    def render(self, rows, more):
        self.revealed = True
        self.rows, self.more = rows, more
        self.label_rows()
        self.next_btn.state(["!disabled" if more else "disabled"])
        if rows:
            self.select(0)
        self.hint()

    def label_rows(self):
        keep = self.selected()
        self.listbox.delete(0, "end")
        for n, row in enumerate(self.rows, 1):
            queued = f"[{self.stack.index(row.id) + 1}] " if row.id in self.stack else ""
            self.listbox.insert("end", f"{n}   {queued}{row.label}")
        if keep is not None and keep < len(self.rows):
            self.select(keep)

    def hint(self):
        if not self.rows:
            self.message.set("No matching items")
        elif self.stack:
            key = stack_label(self.prefs())
            self.message.set(f"Paste stack: {len(self.stack)}   ·   {key} pastes the next" if key
                             else f"Paste stack: {len(self.stack)}   ·   turn on Paste next in Settings › Toolbox")
        else:
            hint = "Enter to paste" if self.auto else "Enter to copy"
            self.message.set(hint + "   ·   Ctrl+1–9 to paste   ·   Alt+S to stack")

    def applied(self, tag, result):
        action, value = tag
        if action == "stack":
            ids = result.get("ids") if isinstance(result, dict) else None
            if isinstance(ids, list) and all(type(i) is int for i in ids):
                self.stack = ids
                self.label_rows()
                self.hint()
            return
        if action == "key":
            key, offset, rev = value
            if rev != self.revision or self.win.foreground() != self.panel:
                return
            rows, more = result
            row = next((r for r in rows if r.pinned and r.key == key), None)
            if row:
                self.act_row("choose", row)
            elif more and rows and all(r.pinned for r in rows):
                self.find_pin(key, offset + len(rows))
            return
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ValueError("Clipboard action failed")
        if action == "paste" and value == self.revision:
            message = restore_and_paste(self.win, self.panel, self.target, result.get("sequence"))
            if message:
                self.notice(message)
            self.hide()
        elif action in ("paste", "copy"):
            self.hide()
        else:
            self.refresh()


def stack_label(prefs):
    """How the picker names the "Paste next" shortcut, or "" when it is off."""
    import toolbox
    spec = toolbox.shortcuts(prefs, "clipboard", toolbox.WIN).get("next", "off")
    return "" if spec == "off" else toolbox.label(spec, toolbox.WIN)


def hotkey(spec):
    if spec == "copilot":
        return 0x400c, 0x86  # Win+Shift+F23
    parts = spec.split("+")
    mods = {"ctrl": 2, "alt": 1, "shift": 4, "win": 8}
    if len(parts) < 2 or any(m not in mods for m in parts[:-1]):
        raise ValueError("Invalid clipboard shortcut")
    key = parts[-1]
    if re.fullmatch("[a-z0-9]", key):
        vk = ord(key.upper())
    elif key == "space":
        vk = 32
    elif re.fullmatch(r"f(?:[1-9]|1[0-9]|2[0-4])", key):
        vk = 0x6f + int(key[1:])
    else:
        raise ValueError("Invalid clipboard shortcut")
    return 0x4000 | sum(mods[m] for m in set(parts[:-1])), vk


def report(root, failed):
    path = root / "data/clipboard-hotkey.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"failed": failed}), encoding="utf-8")
    os.replace(tmp, path)


class HotkeyEvents(queue.SimpleQueue):
    wake = None

    def put(self, value):
        super().put(value)
        wake = self.wake
        if wake:
            wake()


def listen(win, spec, root, events):
    registered = False
    try:
        try:
            registered = win.register(None, 1, *hotkey(spec))
        except ValueError:
            pass
        report(root, None if registered else spec)
        if not registered:
            return
        msg = wt.MSG()
        while win.message(ct.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312 and msg.wParam == 1:
                events.put(("show", win.capture()))
    finally:
        if registered:
            win.unregister(None, 1)
        events.put(("quit", None))


def main():
    root = Path(os.environ.get("MYRECALL_ROOT") or Path(os.environ["LOCALAPPDATA"]) / "MyRecall")
    prefs = config(root)
    spec = str(prefs.get("clipboard_hotkey", DEFAULT_HOTKEY)).strip().lower()
    if spec == "off":
        return
    with socket.socket() as lock:
        lock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            lock.bind(("127.0.0.1", LOCK_PORT))  # Lifetime sentinel only.
        except OSError:
            return
        events = HotkeyEvents()
        win = Windows()
        threading.Thread(target=listen, args=(win, spec, root, events), daemon=True).start()
        first, target = events.get()
        if first == "quit":
            return
        import tkinter as tk
        shell = tk.Tk()
        shell.withdraw()
        picker = Picker(shell, win, Hub(root, prefs.get("web_port", 18200)), lambda: config(root))
        def dispatch(_=None):
            while not events.empty():
                kind, target = events.get_nowait()
                if kind == "quit":
                    picker.hide()
                    shell.quit()
                    return
                picker.toggle(target)
        def wake():
            try:
                shell.event_generate("<<ClipboardHotkey>>", when="tail")
            except (RuntimeError, tk.TclError):
                pass  # Interpreter is shutting down.
        def ready():
            events.wake = wake
            picker.toggle(target)
            dispatch()
        try:
            shell.bind("<<ClipboardHotkey>>", dispatch)
            shell.after_idle(ready)
            shell.mainloop()
        finally:
            events.wake = None
            picker.hide()
            picker.pool.shutdown(wait=False, cancel_futures=True)
            shell.destroy()


if __name__ == "__main__":
    main()
