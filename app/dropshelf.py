"""Capy Space drop shelf for Windows (Toolbox item "dropshelf"): shake the pointer while dragging files and a small
shelf appears under it. Drop the files there, go wherever they need to be, then drag them out again (all of them from
the pile at the top, or the ones you select in the list). Quick fix hands them to Quick file fixes; Copy puts them on
the clipboard so Ctrl+V pastes them in Explorer.

Lives in the Click to Do helper (app/clicktodo.py), which owns Capy's Tk windows and hotkeys. The Mac version is
macos/Sources/CapySpace/DropShelf.swift; both use the same shake rule (app/shake.py).

* Watching costs almost nothing while the mouse is up: one GetAsyncKeyState check ten times a second. Only while
  the left button is held is the pointer sampled at 60 Hz.
* Files arrive with WM_DROPFILES (Explorer's drag falls back to it for a window that accepts files) and leave through
  the shell's own drag and drop (SHDoDragDrop), so any app that takes files from Explorer takes them from the shelf.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path

from shake import ShakeGesture

log = logging.getLogger("dropshelf")

WM_DROPFILES = 0x0233
GWLP_WNDPROC = -4
VK_LBUTTON = 0x01
DROPEFFECT_COPY, DROPEFFECT_MOVE, DROPEFFECT_LINK = 1, 2, 4
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(  # type: ignore[attr-defined]  # Windows only
    LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text: str) -> "_GUID":
        import uuid
        u = uuid.UUID(text)
        return cls(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))


IID_IDataObject = _GUID.parse("0000010e-0000-0000-C000-000000000046")
BHID_DataObject = _GUID.parse("B8C0BD9F-ED24-455C-83E6-D5390C4FE8C4")


def _win():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32")
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.GetParent.argtypes = [wt.HWND]
    user32.GetParent.restype = wt.HWND
    user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.CallWindowProcW.restype = LRESULT
    user32.GetDpiForWindow.argtypes = [wt.HWND]
    user32.GetDpiForWindow.restype = wt.UINT
    shell32.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wt.UINT, wt.LPWSTR, wt.UINT]
    shell32.DragQueryFileW.restype = wt.UINT
    shell32.DragFinish.argtypes = [ctypes.c_void_p]
    shell32.SHParseDisplayName.argtypes = [wt.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), wt.ULONG,
                                           ctypes.POINTER(wt.ULONG)]
    shell32.SHCreateShellItemArrayFromIDLists.argtypes = [wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                                          ctypes.POINTER(ctypes.c_void_p)]
    shell32.SHDoDragDrop.argtypes = [wt.HWND, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    ole32.OleInitialize.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    return user32, shell32, ole32


def _com_call(obj: ctypes.c_void_p, index: int, restype, *args_and_types):
    """Call method `index` of a COM interface pointer: args_and_types is (ctype, value) pairs."""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    types = [ctypes.c_void_p] + [t for t, _ in args_and_types]
    fn = ctypes.WINFUNCTYPE(restype, *types)(vtable[index])  # type: ignore[attr-defined]  # Windows only
    return fn(obj, *[v for _, v in args_and_types])


def _release(obj) -> None:
    if obj:
        _com_call(obj, 2, ctypes.c_ulong)


def switch(load_config, every: float = 5.0):
    """Settings › Toolbox's drop shelf switch, read from config.json at most every few seconds (the watcher asks
    60 times a second while the button is held)."""
    import toolbox
    cache = {"t": -every, "on": True}

    def enabled() -> bool:
        now = time.monotonic()
        on = cache["on"]
        if now - cache["t"] >= every:
            try:
                on = toolbox.is_on(load_config(), "dropshelf")
            except Exception:
                pass
            cache.update(t=now, on=on)
        return bool(on)
    return enabled


class ShakeWatcher(threading.Thread):
    """Calls `on_shake(x, y)` (from this thread) when the pointer is shaken while the left button is held."""

    def __init__(self, on_shake, enabled=lambda: True):
        super().__init__(daemon=True, name="dropshelf-shake")
        self.on_shake, self.enabled = on_shake, enabled
        self.stop = threading.Event()

    def run(self):
        user32, _, _ = _win()
        gesture, held, start = ShakeGesture(), False, None
        point = wt.POINT()
        while not self.stop.is_set():
            down = bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
            if not down or not self.enabled():
                held = False
                self.stop.wait(0.1)
                continue
            user32.GetCursorPos(ctypes.byref(point))
            if not held:
                held, start = True, (point.x, point.y)
                gesture.reset()
            # A drag, not a click: only count once the pointer has moved off where the button went down.
            elif abs(point.x - start[0]) + abs(point.y - start[1]) > 8:
                scale = 96 / max(96, user32.GetDpiForWindow(user32.GetForegroundWindow()) or 96)
                if gesture.feed(time.monotonic(), point.x * scale, point.y * scale):
                    try:
                        self.on_shake(point.x, point.y)
                    except Exception:
                        log.exception("drop shelf")
            self.stop.wait(1 / 60)


class Shelf:
    """The shelf window. Create it on the Tk thread; `q` is the helper's queue (("dropshelf", None) toggles it)."""

    def __init__(self, root: tk.Tk, open_fixes=None, enabled=lambda: True):
        import nativeglass
        import myrecall as mr
        self.root, self.open_fixes, self.enabled = root, open_fixes, enabled
        self.paths: list[str] = []
        self.by_shake = False
        self._hide_job = None
        self._procs: dict[int, tuple] = {}
        self._events: queue.Queue = queue.Queue()
        self.user32, self.shell32, self.ole32 = _win()
        self.ole32.OleInitialize(None)  # SHDoDragDrop needs OLE on this (the Tk) thread

        w = self.w = tk.Toplevel(root)
        w.withdraw()
        w.title("Capy Space Drop shelf")
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        skin = self.skin = nativeglass.Surface(w, lambda: nativeglass.saved_theme(mr.CONFIG_PATH))
        head = skin.paint(tk.Frame(w), bg="surface")
        head.pack(fill="x", padx=10, pady=(8, 4))
        self.pile = skin.paint(tk.Label(head, text="📥", font=("Segoe UI Emoji", 20), cursor="fleur"), bg="surface", fg="text")
        self.pile.pack(side="left")
        self.title = skin.paint(tk.Label(head, text="Drop shelf", font=("Segoe UI Semibold", 11), anchor="w"),
                                bg="surface", fg="text")
        self.title.pack(side="left", fill="x", expand=True, padx=(6, 6))
        skin.button(head, "✕", self.clear_and_hide, padx=6, pady=2).pack(side="right")
        self.copy_btn = skin.button(head, "Copy", self.copy, padx=8, pady=2)
        self.copy_btn.pack(side="right", padx=(4, 0))
        self.fix_btn = skin.button(head, "Quick fix", self.fix, primary=True, padx=8, pady=2)
        self.fix_btn.pack(side="right", padx=(4, 0))
        self.hint = skin.paint(tk.Label(w, text="Drop files here", font=("Segoe UI", 10), pady=18), bg="surface", fg="muted")
        self.hint.pack(fill="x", padx=10, pady=(0, 10))
        self.list = skin.field(tk.Listbox(w, height=6, width=34, activestyle="none", selectmode="extended",
                                          font=("Segoe UI", 10)))
        self.pile.bind("<ButtonPress-1>", lambda e: setattr(self, "_press", (e.x_root, e.y_root)))
        self.pile.bind("<B1-Motion>", lambda e: self._maybe_drag(e, all_files=True))
        self.list.bind("<ButtonPress-1>", lambda e: setattr(self, "_press", (e.x_root, e.y_root)))
        self.list.bind("<B1-Motion>", lambda e: self._maybe_drag(e, all_files=False))
        self.list.bind("<Double-Button-1>", self._open_selected)
        self.list.bind("<Delete>", self._remove_selected)
        for widget in (head, self.title, self.hint):
            widget.bind("<ButtonPress-1>", self._move_start)
            widget.bind("<B1-Motion>", self._move)
        w.update_idletasks()
        self._accept_files(w)
        self._refresh()
        self.root.after(100, self._drain)

    # ---- receiving files
    def _accept_files(self, widget):
        """WM_DROPFILES for the shelf's window and every window inside it (a drop lands on the one under the pointer)."""
        hwnds = {self.user32.GetParent(widget.winfo_id()) or widget.winfo_id()}
        stack = [widget]
        while stack:
            child = stack.pop()
            hwnds.add(child.winfo_id())
            stack.extend(child.winfo_children())
        for hwnd in hwnds:
            if hwnd in self._procs:
                continue
            self.shell32.DragAcceptFiles(hwnd, True)

            def proc(h, msg, wparam, lparam, _hwnd=hwnd):
                if msg == WM_DROPFILES:
                    self._dropped(wparam)
                    return 0
                return self.user32.CallWindowProcW(self._procs[_hwnd][1], h, msg, wparam, lparam)
            callback = WNDPROC(proc)
            old = self.user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(callback, ctypes.c_void_p))
            self._procs[hwnd] = (callback, old)

    def _dropped(self, hdrop):
        try:
            count = self.shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
            new = []
            for i in range(count):
                size = self.shell32.DragQueryFileW(hdrop, i, None, 0) + 1
                buf = ctypes.create_unicode_buffer(size)
                self.shell32.DragQueryFileW(hdrop, i, buf, size)
                new.append(buf.value)
        finally:
            self.shell32.DragFinish(hdrop)
        self.add(new)

    def add(self, paths):
        have = {os.path.normcase(p) for p in self.paths}
        for p in paths:
            if p and os.path.exists(p) and os.path.normcase(p) not in have:
                self.paths.append(p)
                have.add(os.path.normcase(p))
        if self.paths:
            self.by_shake = False
        self._refresh()
        if not self.w.winfo_viewable():
            self.show(*self.root.winfo_pointerxy())

    # ---- showing
    def toggle(self):
        if self.w.winfo_viewable():
            self.clear_and_hide()
        else:
            self.show(*self.root.winfo_pointerxy())

    def shaken(self, x, y):
        """From the watcher thread: hand over to the Tk thread."""
        self._events.put(("shake", (x, y)))

    def _drain(self):
        try:
            while True:
                kind, value = self._events.get_nowait()
                if kind == "shake" and not self.w.winfo_viewable() and self.enabled():
                    self.by_shake = True
                    self.show(*value)
                    self._watch_release()
        except queue.Empty:
            pass
        self.root.after(100, self._drain)

    def _watch_release(self):
        """Shaken open but nothing dropped by the time the button is up: tidy away."""
        if self.user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000:
            self.root.after(100, self._watch_release)
        elif self.by_shake and not self.paths:
            self.root.after(600, lambda: self.by_shake and not self.paths and self.clear_and_hide())

    def show(self, x, y):
        w = self.w
        w.update_idletasks()
        ww, wh = max(w.winfo_reqwidth(), 260), w.winfo_reqheight()
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        left = min(max(8, x - ww // 2), sw - ww - 8)
        top = y + 28 if y + 28 + wh < sh - 48 else max(8, y - wh - 28)
        w.geometry(f"{ww}x{wh}+{left}+{top}")
        w.deiconify()
        w.lift()

    def clear_and_hide(self):
        self.paths = []
        self.by_shake = False
        self._refresh()
        self.w.withdraw()

    def _refresh(self):
        n = len(self.paths)
        self.title.configure(text="Drop shelf" if not n else Path(self.paths[0]).name if n == 1 else f"{n} files")
        self.pile.configure(text="📥" if not n else "📄" if n == 1 else "🗂️")
        self.list.delete(0, "end")
        for p in self.paths:
            self.list.insert("end", Path(p).name)
        if n:
            self.hint.pack_forget()
            self.list.pack(fill="both", expand=True, padx=10, pady=(0, 10))
            self.list.configure(height=min(n, 8))
        else:
            self.list.pack_forget()
            self.hint.pack(fill="x", padx=10, pady=(0, 10))
        state = "normal" if n else "disabled"
        self.fix_btn.configure(state=state)
        self.copy_btn.configure(state=state)
        if self.w.winfo_viewable():
            self.w.update_idletasks()
            self.w.geometry(f"{max(self.w.winfo_reqwidth(), 260)}x{self.w.winfo_reqheight()}")

    # ---- moving the shelf
    def _move_start(self, e):
        self._grab = (e.x_root - self.w.winfo_x(), e.y_root - self.w.winfo_y())

    def _move(self, e):
        gx, gy = getattr(self, "_grab", (0, 0))
        self.w.geometry(f"+{e.x_root - gx}+{e.y_root - gy}")

    # ---- buttons
    def fix(self):
        if self.paths and self.open_fixes:
            threading.Thread(target=self.open_fixes, args=(list(self.paths),), daemon=True).start()

    def copy(self):
        """Put the files on the clipboard as Explorer does, so Ctrl+V pastes copies of them."""
        if not self.paths:
            return
        import subprocess
        ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        quoted = ",".join("'" + p.replace("'", "''") + "'" for p in self.paths)
        subprocess.Popen([str(ps), "-NoProfile", "-STA", "-Command", f"Set-Clipboard -LiteralPath {quoted}"],
                         creationflags=0x08000000)

    def _selected(self):
        return [self.paths[i] for i in self.list.curselection() if i < len(self.paths)]

    def _open_selected(self, _e=None):
        for p in self._selected()[:5]:
            try:
                os.startfile(p)  # type: ignore[attr-defined]  # Windows only
            except OSError:
                pass

    def _remove_selected(self, _e=None):
        gone = set(self._selected())
        self.paths = [p for p in self.paths if p not in gone]
        self._refresh()

    # ---- dragging files out
    def _maybe_drag(self, e, all_files):
        px, py = getattr(self, "_press", (e.x_root, e.y_root))
        if abs(e.x_root - px) + abs(e.y_root - py) < 6:
            return
        self._press = (10 ** 6, 10 ** 6)  # one drag per press
        files = list(self.paths) if all_files else self._selected()
        if not files:
            return
        effect = self.drag_out(files)
        # Delivered (copied, or moved so it's no longer here): it leaves the shelf. Dropped nowhere: it stays.
        delivered = {p for p in files if effect or not os.path.exists(p)}
        if delivered:
            self.paths = [p for p in self.paths if p not in delivered]
            self._refresh()
            if not self.paths:
                self.clear_and_hide()

    def drag_out(self, files) -> int:
        """The shell's own drag of these files. Returns the drop effect (0 when dropped nowhere)."""
        pidls = []
        items = ctypes.c_void_p()
        data = ctypes.c_void_p()
        try:
            for p in files:
                pidl = ctypes.c_void_p()
                if self.shell32.SHParseDisplayName(p, None, ctypes.byref(pidl), 0, None) == 0 and pidl:
                    pidls.append(pidl)
            if not pidls:
                return 0
            array = (ctypes.c_void_p * len(pidls))(*[p.value for p in pidls])
            if self.shell32.SHCreateShellItemArrayFromIDLists(len(pidls), array, ctypes.byref(items)) != 0:
                return 0
            # IShellItemArray::BindToHandler(pbc, BHID_DataObject, IID_IDataObject, &data) is vtable slot 3.
            hr = _com_call(items, 3, ctypes.c_long, (ctypes.c_void_p, None), (ctypes.POINTER(_GUID), ctypes.byref(BHID_DataObject)),
                           (ctypes.POINTER(_GUID), ctypes.byref(IID_IDataObject)), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(data)))
            if hr != 0 or not data:
                return 0
            effect = wt.DWORD(0)
            hwnd = self.user32.GetParent(self.w.winfo_id()) or self.w.winfo_id()
            self.shell32.SHDoDragDrop(hwnd, data, None, DROPEFFECT_COPY | DROPEFFECT_MOVE | DROPEFFECT_LINK,
                                      ctypes.byref(effect))
            return effect.value
        except OSError:
            log.exception("drop shelf drag")
            return 0
        finally:
            _release(data)
            _release(items)
            for pidl in pidls:
                self.ole32.CoTaskMemFree(pidl)
