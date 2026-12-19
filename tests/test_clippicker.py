"""The picker uses injected clipboard data. Native Tk runs only on a private test desktop."""
import ctypes as ct
import io
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import uuid

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "app"))
import clippicker as cp

TARGET = cp.Target(114, 9132456, 115)
PANEL = 220


class FakeWindows:
    def __init__(self):
        self.current = TARGET.window
        self.original = TARGET
        self.generation = 13
        self.activations, self.pastes, self.notices = [], [], []
        self.allowed = True
        self.supported = True

    def root(self, client, flag):
        return PANEL

    def foreground(self):
        return self.current

    def capture(self):
        return self.original if self.current == self.original.window else cp.Target(self.current, 707, 708)

    def valid(self, target):
        return self.allowed and target == self.original

    def sequence(self):
        return self.generation

    def protect(self, hwnd, flag):
        assert (hwnd, flag) == (PANEL, 0x11)
        return True

    def center(self, panel, target):
        assert (panel, target) == (PANEL, TARGET.window)

    def activate(self, hwnd):
        self.activations.append(hwnd)
        self.current = hwnd
        return True

    def paste_to(self, focus):
        self.pastes.append(focus)
        return True

    def can_paste(self, target):
        return self.supported

    def notice(self, panel, message):
        self.notices.append(message)


class TargetTests(unittest.TestCase):
    def test_paste_only_to_original_focused_control(self):
        win = FakeWindows()
        win.current = PANEL
        self.assertIsNone(cp.restore_and_paste(win, PANEL, TARGET, 13))
        self.assertEqual(win.activations, [TARGET.window])
        self.assertEqual(win.pastes, [TARGET.focus])

    def test_changed_foreground_identity_or_clipboard_never_activates_target(self):
        for change in ("other-app", "different-process", "lost-control", "replaced-copy"):
            with self.subTest(change=change):
                win = FakeWindows()
                win.current = 999 if change == "other-app" else PANEL
                if change == "different-process":
                    win.original = cp.Target(TARGET.window, TARGET.pid+1, TARGET.focus)
                if change == "lost-control":
                    win.allowed = False
                if change == "replaced-copy":
                    win.generation += 1
                self.assertIsInstance(cp.restore_and_paste(win, PANEL, TARGET, 13), str)
                self.assertEqual((win.activations, win.pastes), ([], []))

    def test_changed_target_after_restore_or_refused_activation_never_pastes(self):
        for change in ("foreground", "control", "pid", "clipboard", "refused"):
            with self.subTest(change=change):
                win = FakeWindows()
                win.current = PANEL
                def activate(hwnd):
                    win.current = hwnd
                    if change == "foreground":
                        win.current = 12345
                    elif change == "control":
                        win.original = cp.Target(TARGET.window, TARGET.pid, TARGET.focus+1)
                    elif change == "pid":
                        win.original = cp.Target(TARGET.window, TARGET.pid+1, TARGET.focus)
                    elif change == "clipboard":
                        win.generation += 1
                    return change != "refused"
                win.activate = activate
                self.assertIsInstance(cp.restore_and_paste(win, PANEL, TARGET, 13), str)
                self.assertEqual(win.pastes, [])

    def test_exact_publication_sequence_and_supported_control_required(self):
        win = FakeWindows()
        win.current = PANEL
        for sequence in (None, False, True, 0, -1, 2**32, "13", 13.0, 14):
            self.assertIn("unverified", cp.restore_and_paste(win, PANEL, TARGET, sequence))
        win.supported = False
        self.assertIn("Ctrl+V", cp.restore_and_paste(win, PANEL, TARGET, 13))
        self.assertEqual((win.activations, win.pastes), ([], []))

    def test_control_checks_reject_unknown_readonly_and_unsupported_formats(self):
        win = object.__new__(cp.Windows)
        win.enabled, win.style = Mock(return_value=True), Mock(return_value=0)
        win.has_format = Mock(return_value=True)
        def format_query(hwnd, message, wp, lp, flags, timeout, out):
            self.assertEqual((hwnd, message), (TARGET.focus, 0x0432))
            out._obj.value = 1
            return 1
        win.send = Mock(side_effect=format_query)
        for cls, expected in [("Edit", True), ("RichEdit50W", True), ("RichEditCustom", False),
                              ("Chrome_RenderWidgetHostHWND", False)]:
            def get_name(_, name, length):
                name.value = cls
                return len(cls)
            win.class_name = get_name
            self.assertEqual(win.can_paste(TARGET), expected)
        win.send.assert_called_once()
        win.has_format.assert_called_once_with(13)
        win.style.return_value = 0x0800
        win.class_name = Mock(side_effect=AssertionError("Readonly control"))
        self.assertFalse(win.can_paste(TARGET))

    def test_single_registered_thread_snapshots_origin_when_hotkey_arrives(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        win, events = Mock(), queue.Queue()
        win.capture.return_value = TARGET
        win.register.return_value = True
        def message(ptr, *_):
            msg = ptr._obj
            msg.message, msg.wParam = 0x0312, 1
            return 0 if win.capture.called else 1
        win.message.side_effect = message
        cp.listen(win, "alt+shift+f12", root, events)
        win.register.assert_called_once_with(None, 1, 0x4005, 0x7b)
        win.unregister.assert_called_once_with(None, 1)
        self.assertEqual(events.get_nowait(), ("show", TARGET))
        status = root / "data/clipboard-hotkey.json"
        self.assertEqual(json.loads(status.read_text()), {"failed": None})
        win.register.return_value = False
        cp.listen(win, "ctrl+shift+c", root, events)
        self.assertEqual(json.loads(status.read_text()), {"failed": "ctrl+shift+c"})

    def test_off_skips_port_hotkey_and_tk(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root/"config.json").write_text('{"clipboard_hotkey":"off"}')
        with patch.dict(os.environ, MYRECALL_ROOT=str(root)), patch.object(cp.socket, "socket") as lock, \
                patch.object(cp, "Windows") as win:
            cp.main()
        lock.assert_not_called()
        win.assert_not_called()

    def test_transport_uses_authenticated_direct_hub_client(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root/"data").mkdir()
        (root/"data/token.txt").write_text("synthetic")
        with patch.object(cp.hubipc, "open_request", return_value=io.BytesIO(b'{"ok":true}')) as open_req:
            self.assertEqual(cp.Hub(root, 18233)("/api/clips/7/copy", {"plain": True}), {"ok": True})
        self.assertEqual(open_req.call_args.kwargs["timeout"], 30)
        req = open_req.call_args.args[0]
        self.assertEqual(req.full_url, "http://127.0.0.1:18233/api/clips/7/copy")
        self.assertEqual(req.headers["X-myrecall-token"], "synthetic")
        self.assertEqual(req.headers["X-myrecall"], "1")
        self.assertEqual(json.loads(req.data), {"plain": True})


def private_tk():
    import tkinter as tk
    import nativeglass
    import native_smoke as ns
    name = os.environ["CAPY_PICKER_DESKTOP"]
    assert name.startswith("CapySmoke-") and ns.current_desktop() == name
    work = Path(os.environ["CAPY_PICKER_TEMP"])
    assert Path(os.environ["MYRECALL_ROOT"]).resolve().is_relative_to(work.resolve())
    win, calls, locked, stack = FakeWindows(), [], threading.Event(), []
    waiting, release = threading.Event(), threading.Event()
    items = [dict(id=n, ts=n, text=f"Synthetic note {n}", kind="text", app="Fixture",
                  pinned=n==2, pin_key="a" if n==2 else None) for n in range(1, 12)]
    auto = False

    def request(path, body=None):
        calls.append((path, body))
        if path == cp.LOCK_STATUS:
            return {"locked": locked.is_set()}
        if locked.is_set():
            raise HTTPError("fixture", 423, "locked", {}, None)
        url = urlsplit(path)
        if url.path == "/api/clips/stack":
            if body is not None:
                stack[:] = body["ids"]
            return {"ids": list(stack)}
        if url.path == "/api/clips/manager":
            query = parse_qs(url.query)
            term = query.get("q", [""])[0]
            if term == "delayed":
                waiting.set()
                assert release.wait(4)
                term = ""
            rows = [r.copy() for r in items if term in r["text"]]
            start, size = int(query["offset"][0]), int(query["limit"][0])
            return {"items": rows[start:start+size], "more": start+size < len(rows)}
        _, _, _, ident, action = url.path.split("/")
        row = next(r for r in items if r["id"] == int(ident))
        if action == "pin":
            row.update(pinned=body["pinned"], pin_key="b" if body["pinned"] else None)
        elif action == "delete":
            items.remove(row)
        else:
            assert action == "copy" and set(body) == {"plain"}
        return {"ok": True, "sequence": win.sequence()}

    root = tk.Tk()
    root.withdraw()
    picker = cp.Picker(root, win, request, lambda: {"theme":"dark", "clipboard_auto_paste":auto})
    def until(predicate):
        limit = time.monotonic()+4
        while not predicate():
            assert time.monotonic() < limit, "Timed out in synthetic Tk flow"
            root.update()
            time.sleep(.01)
        root.update()
    def open_picker():
        win.current = TARGET.window
        picker.toggle(TARGET)
        until(lambda: bool(picker.rows))
        return next(w for w in picker.window.winfo_children() if w.winfo_class() == "TEntry")
    def key(widget, sequence):
        widget.focus_force()  # This thread was launched on the noninteractive fixture desktop.
        root.update()
        widget.event_generate(sequence)
        root.update()

    with patch.object(nativeglass, "appearance", return_value=nativeglass.palette("dark",False,False,False)):
        try:
            entry = open_picker()
            assert len(picker.rows) == 9 and picker.more
            key(entry, "<Down>")
            key(entry, "<Return>")
            until(lambda: picker.window is None)
            assert ("/api/clips/2/copy", {"plain":False}) in calls and not win.pastes
            entry = open_picker()
            key(entry, "<Alt-Shift-Return>")
            until(lambda: picker.window is None)
            assert ("/api/clips/1/copy", {"plain":True}) in calls and win.pastes == [TARGET.focus]
            entry = open_picker()
            key(entry, "<Alt-p>")
            until(lambda: picker.rows and picker.rows[0].pinned)
            assert ("/api/clips/1/pin", {"pinned":True}) in calls
            key(entry, "<Alt-Delete>")
            until(lambda: picker.rows and picker.rows[0].id==2)
            assert ("/api/clips/1/delete", {}) in calls
            key(entry, "<Next>")
            until(lambda: picker.rows and picker.rows[0].id==11)
            key(entry, "<Control-Key-1>")  # Ctrl+1–9 paste, as in Maccy
            until(lambda: picker.window is None)
            assert ("/api/clips/11/copy", {"plain":False}) in calls and win.pastes == [TARGET.focus]*2
            entry = open_picker()
            first, second = picker.rows[0].id, picker.rows[1].id  # clip 1 was deleted above
            key(entry, "<Alt-s>")
            until(lambda: stack == [first])
            key(entry, "<Down>")
            key(entry, "<Alt-s>")
            until(lambda: stack == [first, second])
            until(lambda: "Paste stack: 2" in picker.message.get())
            assert picker.listbox.get(0).startswith("1   [1] ")
            key(entry, "<Up>")
            key(entry, "<Alt-s>")
            until(lambda: stack == [second])
            key(entry, "<Escape>")
            until(lambda: picker.window is None)
            entry = open_picker()
            picker.search.set("note 9")
            until(lambda: picker.rows and picker.rows[0].id==9)
            key(entry, "<Alt-Shift-Key-A>")
            until(lambda: picker.window is None)
            assert [body for path,body in calls if path.endswith("/2/copy")] == [{"plain":False}]*2
            auto = True
            entry = open_picker()
            key(entry, "<Return>")
            until(lambda: picker.window is None)
            assert win.pastes == [TARGET.focus]*3
            auto = False
            for alt in (False, True):
                open_picker()
                x, y, width, height = picker.listbox.bbox(0)
                event = "<Alt-ButtonRelease-1>" if alt else "<ButtonRelease-1>"
                picker.listbox.event_generate(event, x=x+1, y=y+1)
                until(lambda: picker.window is None)
            assert win.pastes == [TARGET.focus]*4
            for shortcut, index, plain in (("<Alt-Return>", 2, False), ("<Alt-Key-2>", 3, False),
                                            ("<Alt-Shift-Key-3>", 4, True)):
                entry = open_picker()
                key(entry, shortcut)
                until(lambda: picker.window is None)
                assert (f"/api/clips/{index}/copy", {"plain":plain}) in calls
            assert win.pastes == [TARGET.focus]*7
            win.supported = False
            entry = open_picker()
            key(entry, "<Alt-Return>")
            until(lambda: picker.window is None)
            assert "Ctrl+V" in win.notices[-1] and win.pastes == [TARGET.focus]*7
            win.supported = True
            entry = open_picker()
            picker.search.set("delayed")
            until(waiting.is_set)
            locked.set()
            notices = list(win.notices)
            until(lambda: picker.window is None)
            assert picker.search.get() == "" and not picker.rows and picker.target is None
            assert notices == win.notices
            release.set()
            win.current = TARGET.window
            picker.toggle(TARGET)
            until(lambda: picker.window is None)
            assert win.notices[-1] == "Clipboard is locked. Open Clipboard in Capy Space to unlock."
            assert not picker.rows and picker.search.get()==""
            locked.clear()
            entry = open_picker()
            key(entry, "<Escape>")
            assert picker.window is None and not picker.rows and picker.search.get()==""
            entry = open_picker()
            win.current = 999
            until(lambda: picker.window is None)
            assert not picker.rows and win.activations[-1] == PANEL
        finally:
            release.set()
            picker.hide()
            picker.pool.shutdown(wait=True, cancel_futures=True)
            root.destroy()

    # Run the actual helper event loop with an artificial hotkey producer. After
    # each dismissal the next producer event must wake Tk without a polling timer.
    closed = [threading.Event(), threading.Event()]
    count = []
    class ObservedPicker(cp.Picker):
        def render(self, rows, more):
            super().render(rows, more)
            self.root.after_idle(self.hide)

        def hide(self):
            was_open = self.window is not None
            super().hide()
            if was_open:
                count.append(len(self.root.tk.call("after", "info")))
                win.current = TARGET.window
                closed[len(count)-1].set()

    def producer(win, spec, directory, events):
        try:
            for signal in closed:
                events.put(("show", TARGET))
                if not signal.wait(4):
                    return
        finally:
            events.put(("quit", None))

    with patch.object(cp, "Windows", return_value=win), patch.object(cp, "Hub", return_value=request), \
            patch.object(cp, "config", return_value={"theme":"dark"}), patch.object(cp, "listen", producer), \
            patch.object(cp, "Picker", ObservedPicker), patch.object(cp.socket, "socket") as lock, \
            patch.object(nativeglass, "appearance", return_value=nativeglass.palette("dark",False,False,False)):
        win.current = TARGET.window
        cp.main()
        assert count == [0, 0], count
        sock = lock.return_value.__enter__.return_value
        sock.bind.assert_called_once_with(("127.0.0.1", 18206))
        sock.listen.assert_not_called()


class NativePickerTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Win32 window station")
    def test_real_edit_paste_on_private_window_station(self):
        with tempfile.TemporaryDirectory(prefix="capy-picker-station-") as tmp:
            run = subprocess.run([sys.executable, "-I", "-S", "-B", __file__, "--station-edit"], cwd=tmp,
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        if run.returncode == 77:
            self.skipTest(run.stdout.strip())
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Verified EDIT paste", run.stdout)

    @unittest.skipUnless(sys.platform == "win32", "Win32 private desktop")
    def test_private_desktop_shortcuts_lifecycle_and_stale_results(self):
        sys.path.insert(0, str(PROJECT / "qualification"))
        import native_smoke as ns
        with ns.fixture_directory() as tmp:
            desktop = "CapySmoke-" + uuid.uuid4().hex
            env = dict(ns.fixture_env(tmp), CAPY_PICKER_DESKTOP=desktop, CAPY_PICKER_TEMP=str(tmp))
            with ns.private_desktop(desktop), ns.component_process(
                    [sys.executable, "-I", "-B", __file__, "--private-tk"], env, tmp, desktop) as alive:
                limit = time.monotonic()+35
                done, error = tmp/"passed", tmp/"failure"
                while not done.exists():
                    if error.exists():
                        self.fail(error.read_text(encoding="utf-8"))
                    self.assertTrue(alive() and time.monotonic()<limit, "Private fixture exited or timed out")
                    time.sleep(.05)


def station_edit():
    sys.path.insert(0, str(PROJECT / "tests"))
    from test_clipboard_station import PrivateDesktop, StationClipboard, bind, checked, wide
    try:
        desktop = PrivateDesktop()
    except OSError as exc:
        if exc.errno == 5:
            print(f"{exc}. No clipboard access attempted.")
            return 77
        raise
    desktop.verify()
    clipboard = StationClipboard(desktop)
    win = cp.Windows()
    parent = checked(win.create(0, "STATIC", "Fixture", 0x90000000, 10, 10, 300, 100, None, None, None, None),
                     "Create isolated parent")
    try:
        edit = checked(win.create(0, "EDIT", "", 0x50000080, 0, 0, 250, 45, parent, None, None, None), "Create EDIT")
        label = checked(win.create(0, "STATIC", "", 0x50000000, 0, 55, 250, 35, parent, None, None, None), "Create label")
        target = cp.Target(parent, os.getpid(), edit)
        if not win.visible(parent):
            win.show(parent, 4)  # SW_SHOWNOACTIVATE
        if not win.visible(parent):
            # A non-interactive session (a CI service account) never shows a window; the picker only offers to
            # paste into visible ones, so there is nothing to exercise here.
            print("Windows stay hidden in this non-interactive session. No clipboard access attempted.")
            return 77
        assert win.valid(target), {"root": win.root(edit, 2), "parent": parent,
                                   "pids": (win.pid(parent)[1], win.pid(edit)[1], os.getpid())}
        clipboard.write({13: wide("Synthetic indigo note")})
        desktop.verify()
        assert win.can_paste(target)
        assert not win.can_paste(cp.Target(parent, os.getpid(), label))
        assert win.paste_to(edit)
        text = ct.create_unicode_buffer(100)
        get = bind(ct.WinDLL("user32"), "GetWindowTextW", ct.c_int, cp.wt.HWND, cp.wt.LPWSTR, ct.c_int)
        assert get(edit, text, len(text)) and text.value == "Synthetic indigo note"
        assert win.send(edit, 0x00CF, 1, 0, 2, 200, ct.byref(ct.c_size_t()))  # EM_SETREADONLY
        assert not win.can_paste(target)
        print("Verified EDIT paste, read-only refusal, and custom-control fallback")
    finally:
        win.destroy(parent)
        win.destroy(clipboard.hwnd)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--station-edit"]:
        sys.exit(station_edit())
    if sys.argv[1:] == ["--private-tk"]:
        sys.path.insert(0, str(PROJECT / "qualification"))
        temp = Path(os.environ["CAPY_PICKER_TEMP"])
        try:
            private_tk()
        except BaseException:
            import traceback
            (temp/"failure").write_text(traceback.format_exc(), encoding="utf-8")
            raise
        (temp/"passed").touch()
    else:
        unittest.main()
