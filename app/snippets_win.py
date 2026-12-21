"""Windows text snippet watcher: a small helper process that replaces a typed trigger (;sig) with its snippet.

It runs on its own so a busy Capy never slows typing: the keyboard hook does a few dictionary lookups per key and
hands any match to a worker thread. Typed characters only live in the matcher's short buffer (snippets.MAX_TRIGGER
characters) and are never logged, stored or sent. Only a matched trigger goes to Capy (/api/snippets/expand), which
renders the text; this process then erases the trigger and types the text with SendInput.

It never expands in a password field: the focused control is checked (a Win32 ES_PASSWORD edit, or UI Automation's
IsPassword) before anything is typed, and when that check can't be made, nothing is typed. Newlines are typed as
Shift+Enter so chat apps don't send a half-written message. The clipboard is read only for {clipboard} or an AI
snippet, by Capy, and never written.
"""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import json
import logging
import os
from pathlib import Path
import queue
import socket
import threading
import time
from urllib.request import Request

import hubipc
import snippets

log = logging.getLogger("snippets")

LOCK_PORT = 18217
MAGIC = 0xCA9E5717  # dwExtraInfo on the keys this helper sends, so its own hook ignores them
REFRESH_SECONDS = 2.0

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_SYSKEYDOWN = 0x100, 0x104
WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_XBUTTONDOWN = 0x201, 0x204, 0x207, 0x20B
WM_APP_HOOK, WM_APP_UNHOOK, WM_QUIT = 0x8001, 0x8002, 0x0012
VK_BACK, VK_TAB, VK_RETURN, VK_SHIFT, VK_CONTROL, VK_MENU, VK_CAPITAL, VK_ESCAPE = 8, 9, 13, 16, 17, 18, 20, 27
VK_LEFT, VK_DELETE, VK_LWIN, VK_RWIN = 0x25, 0x2E, 0x5B, 0x5C
VK_LSHIFT, VK_RSHIFT, VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU = 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5
MODIFIERS = frozenset({VK_SHIFT, VK_CONTROL, VK_MENU, VK_CAPITAL, VK_LWIN, VK_RWIN, VK_LSHIFT, VK_RSHIFT,
                       VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU, 0x90, 0x91})  # + Num Lock, Scroll Lock
# Keys that move the caret or leave the field: what was typed before them no longer ends at the caret.
RESET_KEYS = frozenset({VK_TAB, VK_RETURN, VK_ESCAPE, VK_DELETE, *range(0x21, 0x29)})  # PgUp…Down arrows
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, INPUT_KEYBOARD = 0x2, 0x4, 1
ES_PASSWORD, GWL_STYLE = 0x20, -16
TOUNICODE_NO_STATE_CHANGE = 0x4  # Windows 10 1607+: translating a key here leaves dead-key state to the app


class KBDLLHOOKSTRUCT(ct.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ct.c_size_t)]


class KEYBDINPUT(ct.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ct.c_size_t)]


class MOUSEINPUT(ct.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ct.c_size_t)]


class _INPUTUNION(ct.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ct.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


class GUITHREADINFO(ct.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD), ("hwndActive", wt.HWND), ("hwndFocus", wt.HWND),
                ("hwndCapture", wt.HWND), ("hwndMenuOwner", wt.HWND), ("hwndMoveSize", wt.HWND),
                ("hwndCaret", wt.HWND), ("rcCaret", wt.RECT)]


def key_events(erase: int, text: str, back: int) -> list[tuple[int, int, int]]:
    """(virtual key, UTF-16 unit, flags) for: erase the trigger, type the text, step the caret back.
    Newlines go in as Shift+Enter; every other character as a Unicode key."""
    out: list[tuple[int, int, int]] = []

    def tap(vk):
        out.extend(((vk, 0, 0), (vk, 0, KEYEVENTF_KEYUP)))
    for _ in range(erase):
        tap(VK_BACK)
    for ch in text.replace("\r\n", "\n").replace("\r", "\n"):
        if ch == "\n":
            out.extend(((VK_SHIFT, 0, 0), (VK_RETURN, 0, 0), (VK_RETURN, 0, KEYEVENTF_KEYUP),
                        (VK_SHIFT, 0, KEYEVENTF_KEYUP)))
            continue
        if ch == "\t":
            tap(VK_TAB)
            continue
        data = ch.encode("utf-16-le")
        for i in range(0, len(data), 2):
            unit = int.from_bytes(data[i:i + 2], "little")
            out.extend(((0, unit, KEYEVENTF_UNICODE), (0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)))
    for _ in range(back):
        tap(VK_LEFT)
    return out


def erase_count(trigger: str) -> int:
    """Backspaces that remove a typed trigger: one per character a person sees."""
    return snippets.caret_steps(trigger)


class Hub:
    def __init__(self, root: Path, port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid port")
        self.base = f"http://127.0.0.1:{port}"
        self.token = root / "data/token.txt"

    def __call__(self, path, body, timeout=5):
        headers = {"Content-Type": "application/json", "X-MyRecall": "1",
                   "X-MyRecall-Token": self.token.read_text(encoding="utf-8").strip()}
        req = Request(self.base + path, json.dumps(body).encode(), headers)
        with hubipc.open_request(req, timeout=timeout) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise ValueError("Snippet reply too large")
            return json.loads(raw)


class Watcher:  # pragma: no cover - needs a Windows desktop
    def __init__(self, root, hub):  # unannotated: Win32-only ctypes names don't exist for type checks elsewhere
        self.user32 = ct.WinDLL("user32", use_last_error=True)
        self.kernel32 = ct.WinDLL("kernel32", use_last_error=True)
        self._types()
        self.root = root
        self.store = snippets.Store(root / "data")
        self.hub = hub
        self.matcher = snippets.TriggerMatcher()
        self.version = None
        self.jobs: queue.SimpleQueue = queue.SimpleQueue()
        self.fg = None
        self.thread_id = None
        self.hooks: list = []
        self.busy = threading.Event()  # typing: our own keys must not feed the matcher, nor queue a second job
        self._uia = None
        proc = ct.WINFUNCTYPE(ct.c_ssize_t, ct.c_int, wt.WPARAM, wt.LPARAM)
        self._key_cb = proc(self._key_proc)
        self._mouse_cb = proc(self._mouse_proc)

    def _types(self):
        u, k = self.user32, self.kernel32
        u.CallNextHookEx.argtypes = [ct.c_void_p, ct.c_int, wt.WPARAM, wt.LPARAM]
        u.CallNextHookEx.restype = ct.c_ssize_t
        u.SetWindowsHookExW.argtypes = [ct.c_int, ct.c_void_p, ct.c_void_p, wt.DWORD]
        u.SetWindowsHookExW.restype = ct.c_void_p
        u.UnhookWindowsHookEx.argtypes = [ct.c_void_p]
        u.GetForegroundWindow.restype = wt.HWND
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
        u.GetKeyboardLayout.restype = ct.c_void_p
        u.ToUnicodeEx.argtypes = [wt.UINT, wt.UINT, ct.POINTER(ct.c_ubyte), wt.LPWSTR, ct.c_int, wt.UINT, ct.c_void_p]
        u.GetGUIThreadInfo.argtypes = [wt.DWORD, ct.POINTER(GUITHREADINFO)]
        u.GetWindowLongW.argtypes = [wt.HWND, ct.c_int]
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
        u.SendInput.argtypes = [wt.UINT, ct.POINTER(INPUT), ct.c_int]
        u.SetForegroundWindow.argtypes = [wt.HWND]
        u.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
        k.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        k.GetModuleHandleW.restype = ct.c_void_p

    # ---- the hook thread: keep it quick

    def _down(self, vk) -> bool:
        return bool(self.user32.GetAsyncKeyState(vk) & 0x8000)

    def _key_proc(self, code, wparam, lparam):
        if code == 0 and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
            info = ct.cast(lparam, ct.POINTER(KBDLLHOOKSTRUCT)).contents
            if info.dwExtraInfo != MAGIC and not self.busy.is_set():
                try:
                    self._key(info.vkCode, info.scanCode)
                except Exception:
                    self.matcher.reset()
        return self.user32.CallNextHookEx(None, code, wparam, lparam)

    def _mouse_proc(self, code, wparam, lparam):
        if code == 0 and wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_XBUTTONDOWN):
            self.matcher.reset()  # a click can move the caret
        return self.user32.CallNextHookEx(None, code, wparam, lparam)

    def _key(self, vk, scan):
        fg = self.user32.GetForegroundWindow()
        if fg != self.fg:
            self.fg = fg
            self.matcher.reset()
        if vk in MODIFIERS:
            return
        if vk == VK_BACK:
            self.matcher.backspace()
            return
        if vk in RESET_KEYS:
            self.matcher.reset()
            return
        ctrl, alt = self._down(VK_CONTROL), self._down(VK_MENU)
        if self._down(VK_LWIN) or self._down(VK_RWIN) or ctrl != alt:  # a shortcut (AltGr is Ctrl+Alt)
            self.matcher.reset()
            return
        text = self._translate(vk, scan, fg)
        if text is None:  # a dead key: the next key makes the character
            return
        hit = self.matcher.feed(text) if text else self.matcher.reset()
        if hit:
            self.busy.set()
            self.jobs.put((hit, fg))

    def _translate(self, vk, scan, fg) -> str | None:
        state = (ct.c_ubyte * 256)()
        for key in (VK_SHIFT, VK_LSHIFT, VK_RSHIFT, VK_CONTROL, VK_LCONTROL, VK_RCONTROL, VK_MENU, VK_LMENU, VK_RMENU):
            if self._down(key):
                state[key] = 0x80
        if self.user32.GetKeyState(VK_CAPITAL) & 1:
            state[VK_CAPITAL] = 1
        layout = self.user32.GetKeyboardLayout(self.user32.GetWindowThreadProcessId(fg, None))
        buf = ct.create_unicode_buffer(8)
        n = self.user32.ToUnicodeEx(vk, scan, state, buf, 8, TOUNICODE_NO_STATE_CHANGE, layout)
        if n < 0:
            return None
        return buf.value[:n] if n else ""

    def _hook(self):
        if self.hooks:
            return
        module = self.kernel32.GetModuleHandleW(None)
        for kind, cb in ((WH_KEYBOARD_LL, self._key_cb), (WH_MOUSE_LL, self._mouse_cb)):
            handle = self.user32.SetWindowsHookExW(kind, ct.cast(cb, ct.c_void_p), module, 0)
            if handle:
                self.hooks.append(handle)
            else:
                log.warning("snippets: hook %d failed (%d)", kind, ct.get_last_error())

    def _unhook(self):
        while self.hooks:
            self.user32.UnhookWindowsHookEx(self.hooks.pop())
        self.matcher.reset()

    def run_hooks(self, stop: threading.Event):
        self.thread_id = self.kernel32.GetCurrentThreadId()
        msg = wt.MSG()
        try:
            while not stop.is_set() and self.user32.GetMessageW(ct.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_APP_HOOK:
                    self._hook()
                elif msg.message == WM_APP_UNHOOK:
                    self._unhook()
                else:
                    self.user32.TranslateMessage(ct.byref(msg))
                    self.user32.DispatchMessageW(ct.byref(msg))
        finally:
            self._unhook()

    # ---- keeping the trigger list current

    def refresh(self, stop: threading.Event):
        """The hook is only installed while Snippets is on and has a trigger."""
        while not stop.is_set():
            try:
                live = self.store.triggers(config(self.root))
                if live["version"] != self.version or (bool(live["triggers"]) != bool(self.hooks)):
                    self.version = live["version"]
                    self.matcher.set_triggers(live["triggers"])
                    if self.thread_id:
                        on = bool(live["triggers"])
                        self.user32.PostThreadMessageW(self.thread_id, WM_APP_HOOK if on else WM_APP_UNHOOK, 0, 0)
            except Exception:
                log.exception("snippets: refresh")
            stop.wait(REFRESH_SECONDS)

    # ---- the worker: everything slow happens here

    def work(self, stop: threading.Event):
        while not stop.is_set():
            trigger, fg = self.jobs.get()
            if trigger is None:
                return
            try:
                self._expand(trigger, fg)
            except Exception:
                log.exception("snippets: expand")
            finally:
                time.sleep(0.03)  # let the last injected key clear the hook before typing counts again
                self.matcher.reset()
                self.busy.clear()

    def _focused_password(self, fg) -> bool:
        """True when the focused control is a password box, or when we can't tell."""
        tid = self.user32.GetWindowThreadProcessId(fg, None)
        info = GUITHREADINFO(cbSize=ct.sizeof(GUITHREADINFO))
        focus = info.hwndFocus if self.user32.GetGUIThreadInfo(tid, ct.byref(info)) and info.hwndFocus else fg
        name = ct.create_unicode_buffer(64)
        self.user32.GetClassNameW(focus, name, 64)
        if "edit" in name.value.lower() and self.user32.GetWindowLongW(focus, GWL_STYLE) & ES_PASSWORD:
            return True
        uia = self._automation()
        if uia is None:
            return False  # no UI Automation on this install: the Win32 check above is all there is
        try:
            return bool(uia.GetFocusedElement().CurrentIsPassword)
        except Exception:
            return True

    def _automation(self):
        if self._uia is False:
            return None
        if self._uia is None:
            try:
                import comtypes
                import comtypes.client
                comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
                api = comtypes.client.GetModule("UIAutomationCore.dll")
                self._uia = comtypes.client.CreateObject(api.CUIAutomation8, interface=api.IUIAutomation2)
                self._uia.ConnectionTimeout = 800
                self._uia.TransactionTimeout = 800
            except Exception:
                log.warning("snippets: UI Automation unavailable; password check uses Win32 styles only")
                self._uia = False
                return None
        return self._uia

    def _safe(self, fg) -> bool:
        return self.user32.GetForegroundWindow() == fg and not self._focused_password(fg)

    def _expand(self, trigger, fg):
        if not self._safe(fg):
            return
        import capyplatform
        target = capyplatform.current().capture.foreground_window() or {}
        if target.get("hwnd") != fg:
            return
        app = target.get("app") or ""
        request = {"trigger": trigger, "applications": [app, Path(app).stem]}
        reply = self.hub("/api/snippets/expand", request, timeout=5)
        erased = False
        if reply.get("status") == "fields":
            if not self._safe(fg):
                return
            self._send(key_events(erase_count(trigger), "", 0))
            erased = True
            values = ask_fields(reply.get("name") or trigger, reply.get("fields") or [])
            self.user32.SetForegroundWindow(fg)
            time.sleep(0.12)
            if values is None:
                if self._safe(fg):
                    self._send(key_events(0, trigger, 0))  # cancelled: put the trigger back
                return
            reply = self.hub("/api/snippets/expand", dict(request, values=values), timeout=120)
        elif reply.get("status") == "error":
            self.user32.MessageBeep(0x30)
            return
        if reply.get("status") != "ok":
            if reply.get("status") == "error":
                self.user32.MessageBeep(0x30)
            if erased and self._safe(fg):
                self._send(key_events(0, trigger, 0))
            return
        if not self._safe(fg):  # the person moved on (or into a password box) while Capy worked
            return
        self._send(key_events(0 if erased else erase_count(trigger), reply.get("text", ""),
                              int(reply.get("cursor_back") or 0)))

    def _send(self, events):
        if not events:
            return
        inputs = (INPUT * len(events))()
        for i, (vk, scan, flags) in enumerate(events):
            inputs[i].type = INPUT_KEYBOARD
            inputs[i].u.ki = KEYBDINPUT(vk, scan, flags, 0, MAGIC)
        self.user32.SendInput(len(events), inputs, ct.sizeof(INPUT))


def ask_fields(name: str, asks: list[dict]) -> dict | None:  # pragma: no cover - needs a desktop
    """A small always-on-top form for a snippet's fill-ins. Enter fills, Escape cancels (None)."""
    import tkinter as tk
    from tkinter import ttk
    root = tk.Tk()
    root.title(f"Capy snippet: {name}")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    from tkinter import messagebox
    canvas = tk.Canvas(root, highlightthickness=0)
    canvas.grid(row=0, column=0)
    frame = ttk.Frame(canvas, padding=14)
    canvas.create_window(0, 0, window=frame, anchor="nw")
    from collections.abc import Callable
    from functools import partial

    def read_date(parts):
        return snippets.valid_date("-".join(w.get() for w in parts))

    readers: dict[str, Callable[[], str]] = {}
    widgets, result = {}, {"values": None}
    toggles = []
    for row, ask in enumerate(asks[:12]):
        ttk.Label(frame, text=ask["name"]).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=3)
        widget: tk.Widget
        key = ask["name"]
        value = ask.get("default") or ""
        if ask.get("kind") == "multiline":
            text = tk.Text(frame, width=36, height=4, wrap="word")
            text.insert("1.0", value)
            widget = text
            readers[key] = partial(text.get, "1.0", "end-1c")
        elif ask.get("kind") == "optional":
            flag = tk.StringVar(root, value=value)
            toggles.append(flag)
            widget = ttk.Checkbutton(frame, variable=flag, text="Include", onvalue="yes", offvalue="no")
            readers[key] = flag.get
        elif ask.get("kind") == "pickdate":
            widget = ttk.Frame(frame)
            parts = []
            for v, limit in zip(value.split("-"), (9999, 12, 31)):
                spin = ttk.Spinbox(widget, width=6, from_=1, to=limit, format="%04.0f" if limit == 9999 else "%02.0f")
                spin.set(v)
                spin.pack(side="left", padx=2)
                parts.append(spin)
            readers[key] = partial(read_date, parts)
        elif "options" in ask:
            widget = ttk.Combobox(frame, values=ask["options"], state="readonly", width=34)
            widget.current(0)
            readers[key] = widget.get
        else:
            widget = ttk.Entry(frame, width=36)
            widget.insert(0, value)
            readers[key] = widget.get
        widget.grid(row=row, column=1, pady=3)
        widgets[ask["name"]] = widget

    def done(event=None):
        if event is not None and isinstance(event.widget, tk.Text):
            return
        try:
            result["values"] = {k: read() for k, read in readers.items()}
        except snippets.SnippetError as exc:
            messagebox.showerror("Check the date", str(exc), parent=root)
            return
        root.destroy()
    buttons = ttk.Frame(frame)
    buttons.grid(row=len(widgets), column=0, columnspan=2, sticky="e", pady=(10, 0))
    ttk.Button(buttons, text="Cancel", command=root.destroy).grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="Insert", command=done).grid(row=0, column=1)
    root.bind("<Return>", done)
    root.bind("<Escape>", lambda _: root.destroy())
    root.update_idletasks()
    height = min(frame.winfo_reqheight(), int(root.winfo_screenheight() * 0.7))
    canvas.configure(width=frame.winfo_reqwidth(), height=height, scrollregion=canvas.bbox("all"))
    if frame.winfo_reqheight() > height:
        bar = ttk.Scrollbar(root, orient="vertical", command=canvas.yview)
        bar.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=bar.set)
        root.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-int(e.delta/120), "units"))
    root.update_idletasks()
    x = (root.winfo_screenwidth() - root.winfo_width()) // 2
    y = (root.winfo_screenheight() - root.winfo_height()) // 3
    root.geometry(f"+{x}+{y}")
    root.lift()
    root.focus_force()
    first = next(iter(widgets.values()), None)
    if first is not None:
        first.focus_set()
    root.mainloop()
    return result["values"]


def config(root: Path) -> dict:
    try:
        value = json.loads((root / "config.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    return value if isinstance(value, dict) else {}


def main():  # pragma: no cover - needs a Windows desktop
    root = Path(os.environ.get("MYRECALL_ROOT") or Path(os.environ["LOCALAPPDATA"]) / "MyRecall")
    with socket.socket() as lock:
        lock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            lock.bind(("127.0.0.1", LOCK_PORT))  # one watcher per sign-in
        except OSError:
            return
        watcher = Watcher(root, Hub(root, config(root).get("web_port", 18200)))
        stop = threading.Event()
        threading.Thread(target=watcher.work, args=(stop,), name="snippet-worker", daemon=True).start()
        threading.Thread(target=watcher.refresh, args=(stop,), name="snippet-refresh", daemon=True).start()
        watcher.run_hooks(stop)


if __name__ == "__main__":
    main()
