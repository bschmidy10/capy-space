"""Hub launcher and DLL fixtures. Build capy-platform first, then run with python -I -B."""
import ctypes as ct
from ctypes import wintypes as wt
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "qualification")]
import hubwin
import nativeplatform as bridge
import native_smoke as smoke
from winsession import _WindowClass

BUILT_DLL = ROOT / "native/target/debug/capy_platform.dll"


@contextmanager
def private_thread_desktop():
    name = "CapyPlatformBridge-" + uuid4().hex
    with smoke.private_desktop(name):
        tid = smoke.winfn("kernel32", "GetCurrentThreadId", wt.DWORD)()
        original = smoke.required(smoke.winfn("user32", "GetThreadDesktop", wt.HANDLE, wt.DWORD)(tid))
        desk = smoke.required(smoke.winfn("user32", "OpenDesktopW", wt.HANDLE, wt.LPCWSTR,
                                          wt.DWORD, wt.BOOL, wt.DWORD)(name, 0, False, 0x00c3))
        set_desktop = smoke.winfn("user32", "SetThreadDesktop", wt.BOOL, wt.HANDLE)
        try:
            smoke.required(set_desktop(desk))
            if smoke.current_desktop() != name:
                raise AssertionError("private desktop required before any native discovery")
            yield
        finally:
            smoke.required(set_desktop(original))
            smoke.required(smoke.winfn("user32", "CloseDesktop", wt.BOOL, wt.HANDLE)(desk))


@contextmanager
def lookalike():
    """Only on the verified, never-displayed fixture desktop."""
    if not smoke.current_desktop().startswith("CapyPlatformBridge-"):
        raise AssertionError("private desktop required")
    instance = smoke.required(smoke.winfn("kernel32", "GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)(None))
    cls = "WindowsForms10.CapyFixture" + uuid4().hex
    default = smoke.winfn("user32", "DefWindowProcW", ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    packets = []

    @ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    def proc(hwnd, message, wp, lp):
        if message == 0x004a:
            packets.append(message)
            return 1
        return default(hwnd, message, wp, lp)

    wc = _WindowClass(proc=ct.cast(proc, ct.c_void_p), instance=instance, name=cls)
    smoke.required(smoke.winfn("user32", "RegisterClassW", wt.ATOM, ct.POINTER(_WindowClass))(ct.byref(wc)))
    try:
        create = smoke.winfn("user32", "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR,
                             wt.DWORD, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.HWND, wt.HMENU,
                             wt.HINSTANCE, ct.c_void_p)
        hwnd = smoke.required(create(0, cls, "Capy Space", 0, 0, 0, 1, 1, None, None, instance, None))
        try:
            yield packets
        finally:
            smoke.required(smoke.winfn("user32", "DestroyWindow", wt.BOOL, wt.HWND)(hwnd))
    finally:
        smoke.required(smoke.winfn("user32", "UnregisterClassW", wt.BOOL, wt.LPCWSTR, wt.HINSTANCE)(cls, instance))


class HubOverlayTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "data").mkdir()
        (self.root / "data/token.txt").write_text("fixture-token", encoding="ascii")
        self.exe = self.root / "MyRecallOverlay.exe"
        self.exe.touch()
        self.enterContext(patch.object(hubwin, "ROOT", self.root))
        self.enterContext(patch.object(hubwin, "OVERLAY_EXE", self.exe))
        self.enterContext(patch.object(bridge, "_DLL", self.root / "capy_platform.dll"))
        self.popen = self.enterContext(patch.object(hubwin.subprocess, "Popen", autospec=True))
        self.windows = self.enterContext(patch.object(hubwin, "_windows", side_effect=AssertionError("legacy lookup")))
        self.user32 = self.enterContext(patch.object(hubwin, "user32"))
        self.cfg = {"web_port": 18678}

    def check_launch(self, *args):
        self.popen.assert_called_once_with([str(self.exe), "--url=http://127.0.0.1:18678/?t=fixture-token", *args],
                                           creationflags=0x08000000)
        self.popen.reset_mock()

    def test_absent_preserves_startup_for_each_command(self):
        with patch.object(bridge, "_sender", return_value=Mock(return_value=bridge.ABSENT)):
            for cmd in ["", "prep", "show", "show agent", "show home"]:
                hubwin.overlay_cmd(cmd, self.cfg)
                self.check_launch(*cmd.split())
            # None config still takes the launcher's config-loading path.
            mr = Mock()
            mr.load_config.return_value = self.cfg
            with patch.dict(sys.modules, myrecall=mr):
                hubwin.overlay_cmd("show prefs")
                self.check_launch("show", "prefs")
            mr.load_config.assert_called_once_with()
            for cmd in ["hide", "quit"]:
                hubwin.overlay_cmd(cmd)
            self.exe.unlink()
            hubwin.overlay_cmd("show")
        self.popen.assert_not_called()
        self.windows.assert_not_called()

    def test_single_dispatch_for_success_and_every_terminal_error(self):
        for result in [0, 2, 3, 4, 5, 6, 7, 8, 9, 17]:
            with self.subTest(result=result):
                send = Mock(return_value=result)
                with patch.object(bridge, "_sender", return_value=send):
                    if result:
                        with self.assertLogs(bridge.__name__):
                            hubwin.overlay_cmd("show tools", self.cfg)
                    else:
                        hubwin.overlay_cmd("show tools", self.cfg)
                send.assert_called_once_with(b"show tools", 10)
        self.windows.assert_not_called()
        self.popen.assert_not_called()
        self.user32.SendMessageTimeoutW.assert_not_called()

    def test_unstaged_legacy_lookup_and_wire(self):
        self.windows.side_effect = None
        self.windows.return_value = {"overlay": None}
        hubwin.overlay_cmd("show files", self.cfg)
        self.check_launch("show", "files")
        self.windows.return_value = {"overlay": 42}
        packets = []

        def receive(hwnd, msg, wp, packet, flags, timeout, result):
            record = ct.cast(packet, ct.POINTER(hubwin.COPYDATASTRUCT)).contents
            units = ct.wstring_at(record.lpData, record.cbData // 2)
            packets.append((hwnd.value, msg, wp, record.dwData, units, flags, timeout))
            return 1

        self.user32.SendMessageTimeoutW.side_effect = receive
        hubwin.overlay_cmd("hide")
        self.assertEqual(packets, [(42, 0x4a, 0, 0, "hide\0", 2, 3000)])
        self.popen.assert_not_called()

    def test_missing_stage_can_appear_and_broken_stage_is_terminal(self):
        self.assertIsNone(bridge.try_send("hide"))
        bridge._DLL.touch()
        for failure in [OSError("missing dependency"), AttributeError("missing export")]:
            with patch.object(bridge.ctypes, "CDLL", side_effect=failure), self.assertLogs(bridge.__name__):
                hubwin.overlay_cmd("show")
        library = Mock()
        library.capy_overlay_send_v1.return_value = 0
        with patch.object(bridge.ctypes, "CDLL", return_value=library) as load:
            hubwin.overlay_cmd("prep")
            hubwin.overlay_cmd("quit")
        load.assert_called_once_with(str(bridge._DLL), winmode=0x900)
        self.assertEqual(library.capy_overlay_send_v1.call_count, 2)
        self.windows.assert_not_called()
        self.popen.assert_not_called()

    def test_built_dll_and_real_entry_on_private_desktop(self):
        self.assertTrue(BUILT_DLL.is_file(), "build the debug capy-platform DLL first")

        def exercise():
            with private_thread_desktop(), patch.object(bridge, "_DLL", BUILT_DLL):
                # Real C ABI returns absent before the original cold-start code.
                hubwin._overlay_show(self.cfg, "files")
                self.check_launch("show", "files")
                hubwin.overlay_cmd("hide")
                self.popen.assert_not_called()
                # Exact Capy title and WinForms class, but an unrelated fixture image.
                with lookalike() as packets, self.assertLogs(bridge.__name__) as messages:
                    for cmd in ("", "show", "prep", "quit"):
                        hubwin.overlay_cmd(cmd, self.cfg)
                    self.assertEqual(packets, [])
                self.assertEqual(len(messages.output), 4)
                self.assertTrue(all("unverified host" in msg for msg in messages.output))
                self.popen.assert_not_called()
                self.windows.assert_not_called()
                self.user32.SendMessageTimeoutW.assert_not_called()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(exercise).result()


if __name__ == "__main__":
    unittest.main()
