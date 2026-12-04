"""Exercise the native clipboard exclusively on a new, noninteractive Windows station."""
import ctypes
from ctypes import wintypes as wt
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid


APP = Path(__file__).resolve().parents[1] / "app"


def bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = args
    return fn


def checked(value, action):
    if not value:
        error = ctypes.get_last_error()
        raise OSError(error, f"{action}: {ctypes.FormatError(error)}")
    return value


class UserObjectFlags(ctypes.Structure):
    _fields_ = [("inherit", wt.BOOL), ("reserved", wt.BOOL), ("flags", wt.DWORD)]


class PrivateDesktop:
    def __init__(self):
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.info = bind(u, "GetUserObjectInformationW", wt.BOOL, wt.HANDLE, ctypes.c_int,
                         ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD))
        self.station = bind(u, "GetProcessWindowStation", wt.HANDLE)
        self.desktop = bind(u, "GetThreadDesktop", wt.HANDLE, wt.DWORD)
        self.thread_id = bind(k, "GetCurrentThreadId", wt.DWORD)
        self.original = self.name(self.station())
        suffix = uuid.uuid4().hex
        self.station_name = "CapyClipStation-" + suffix
        self.desktop_name = "CapyClipDesktop-" + suffix
        create_station = bind(u, "CreateWindowStationW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p)
        set_station = bind(u, "SetProcessWindowStation", wt.BOOL, wt.HANDLE)
        create_desktop = bind(u, "CreateDesktopW", wt.HANDLE, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p,
                              wt.DWORD, wt.DWORD, ctypes.c_void_p)
        set_desktop = bind(u, "SetThreadDesktop", wt.BOOL, wt.HANDLE)
        # The handles are non-inheritable and stay bound until this worker terminates.
        # Never switch the visible desktop or switch back to the inherited station.
        station = checked(create_station(self.station_name, 1, 0x002F, None), "CreateWindowStationW")
        checked(set_station(station), "SetProcessWindowStation")
        self.check_station()
        desktop = checked(create_desktop(self.desktop_name, None, None, 0, 0x00C3, None), "CreateDesktopW")
        checked(set_desktop(desktop), "SetThreadDesktop")
        self.verify()

    def name(self, handle):
        buf = ctypes.create_unicode_buffer(256)
        needed = wt.DWORD()
        checked(self.info(handle, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)), "Get user object name")
        return buf.value

    def check_station(self):
        current = checked(self.station(), "GetProcessWindowStation")
        name = self.name(current)
        flags, needed = UserObjectFlags(), wt.DWORD()
        checked(self.info(current, 1, ctypes.byref(flags), ctypes.sizeof(flags), ctypes.byref(needed)),
                "Get window station flags")
        if (name != self.station_name or name.casefold() in (self.original.casefold(), "winsta0")
                or flags.flags & 1):  # WSF_VISIBLE
            raise RuntimeError("Refusing clipboard access outside the new noninteractive window station")

    def verify(self):
        self.check_station()
        if self.name(self.desktop(self.thread_id())) != self.desktop_name:
            raise RuntimeError("Refusing clipboard access outside the new worker desktop")


class StationClipboard:
    """Independent HWND/HGLOBAL fixture writer and inspector on the verified desktop."""
    def __init__(self, desktop):
        self.desktop = desktop
        desktop.verify()
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.register = bind(u, "RegisterClipboardFormatW", wt.UINT, wt.LPCWSTR)
        self.available = bind(u, "IsClipboardFormatAvailable", wt.BOOL, wt.UINT)
        self.open = bind(u, "OpenClipboard", wt.BOOL, wt.HWND)
        self.close = bind(u, "CloseClipboard", wt.BOOL)
        self.empty = bind(u, "EmptyClipboard", wt.BOOL)
        self.get = bind(u, "GetClipboardData", wt.HANDLE, wt.UINT)
        self.put = bind(u, "SetClipboardData", wt.HANDLE, wt.UINT, wt.HANDLE)
        self.alloc = bind(k, "GlobalAlloc", wt.HANDLE, wt.UINT, ctypes.c_size_t)
        self.size = bind(k, "GlobalSize", ctypes.c_size_t, wt.HANDLE)
        self.lock = bind(k, "GlobalLock", ctypes.c_void_p, wt.HANDLE)
        self.unlock = bind(k, "GlobalUnlock", wt.BOOL, wt.HANDLE)
        self.free = bind(k, "GlobalFree", wt.HANDLE, wt.HANDLE)
        self.destroy = bind(u, "DestroyWindow", wt.BOOL, wt.HWND)
        self.create = bind(u, "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU,
                           wt.HINSTANCE, ctypes.c_void_p)
        self.window_thread = bind(u, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
        self.send = bind(u, "SendMessageW", ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self.window_text = bind(u, "GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
        self.sequence = bind(u, "GetClipboardSequenceNumber", wt.DWORD)
        self.hwnd = checked(self.create(0, "STATIC", "Synthetic clipboard owner", 0, 0, 0, 0, 0,
                                        wt.HWND(-3), None, None, None), "Create message-only window")

    def paste_into_private_edit(self, expected_text, expected_sequence):
        self.desktop.verify()
        # WS_CHILD | ES_AUTOHSCROLL accepts the full line in a hidden message-only window.
        edit = checked(self.create(0, "EDIT", "", 0x40000080, 0, 0, 200, 30, self.hwnd,
                                   None, None, None), "Create private EDIT")
        try:
            pid = wt.DWORD()
            tid = self.window_thread(edit, ctypes.byref(pid))
            if tid != self.desktop.thread_id() or pid.value != os.getpid():
                raise RuntimeError("Refusing WM_PASTE outside the verified worker thread")
            # Win32 reports UTF-16 units, including both halves of the fixture emoji.
            units = len(expected_text.encode("utf-16-le")) // 2
            buf = ctypes.create_unicode_buffer(units + 2)
            if self.window_text(edit, buf, len(buf)) != 0:
                raise AssertionError("New private EDIT already contains text")
            self.desktop.verify()
            if not expected_sequence or self.sequence() != expected_sequence:
                raise AssertionError("Restored clipboard sequence changed before WM_PASTE")
            self.send(edit, 0x0302, 0, 0)  # WM_PASTE, synchronous to this HWND only
            copied = self.window_text(edit, buf, len(buf))
            if copied != units or buf.value != expected_text:
                raise AssertionError("Private EDIT did not paste the exact restored Unicode")
        finally:
            checked(self.destroy(edit), "Destroy private EDIT")

    @contextmanager
    def opened(self):
        self.desktop.verify()
        checked(self.open(self.hwnd), "Open private clipboard")
        try:
            yield
        finally:
            checked(self.close(), "Close private clipboard")

    def write(self, formats):
        with self.opened():
            checked(self.empty(), "Empty private clipboard")
            for fmt, data in formats.items():
                handle = checked(self.alloc(0x42, len(data)), "Allocate movable clipboard data")
                try:
                    p = checked(self.lock(handle), "Lock synthetic data")
                    try:
                        ctypes.memmove(p, data, len(data))
                    finally:
                        self.unlock(handle)
                    checked(self.put(fmt, handle), "Set synthetic clipboard data")
                    handle = None  # ownership transferred to Windows
                finally:
                    if handle:
                        self.free(handle)

    def unicode_text(self):
        raw = self.read(13)
        for end in range(0, len(raw) - 1, 2):
            if raw[end:end + 2] == b"\0\0":
                return raw[:end].decode("utf-16-le")
        raise AssertionError("Missing native Unicode text terminator")

    def read(self, fmt):
        handle = checked(self.get(fmt), f"Get private clipboard format {fmt}")
        size = checked(self.size(handle), "Get clipboard buffer size")
        if size > 1024 * 1024:
            raise AssertionError("Unexpected test clipboard allocation size")
        p = checked(self.lock(handle), "Lock returned data")
        try:
            return ctypes.string_at(p, size)
        finally:
            self.unlock(handle)


def cf_html(fragment):
    start = b"<html><body><!--StartFragment-->"
    end = b"<!--EndFragment--></body></html>"
    header = b"Version:1.0\r\nStartHTML:%010d\r\nEndHTML:%010d\r\nStartFragment:%010d\r\nEndFragment:%010d\r\n"
    base = len(header % (0, 0, 0, 0))
    first = base + len(start)
    last = first + len(fragment)
    return header % (base, last + len(end), first, last) + start + fragment + end + b"\0"


def html_fragment(raw):
    fields = {}
    for line in raw.splitlines():
        label, _, value = line.partition(b":")
        if label in (b"StartHTML", b"EndHTML", b"StartFragment", b"EndFragment"):
            fields[label] = int(value)
            if len(fields) == 4:
                break
    a, b = fields[b"StartFragment"], fields[b"EndFragment"]
    if not 0 <= fields[b"StartHTML"] <= a < b <= fields[b"EndHTML"] <= len(raw):
        raise AssertionError("Invalid native CF_HTML byte offsets")
    return raw[a:b].decode("utf-8")


def wide(value):
    return (value + "\0").encode("utf-16-le")


def dropfiles(paths):
    # DROPFILES followed by a double-NUL-terminated list of Unicode paths.
    return struct.pack("<IiiII", 20, 0, 0, 0, 1) + wide("\0".join(paths) + "\0")


def read_dropfiles(clip):
    query = bind(ctypes.WinDLL("shell32", use_last_error=True), "DragQueryFileW", wt.UINT,
                 wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT)
    handle = checked(clip.get(15), "Get native CF_HDROP")
    count = query(handle, 0xffffffff, None, 0)
    if count != 2:
        raise AssertionError(f"Expected two fixture paths, got {count}")
    paths = []
    for i in range(count):
        length = query(handle, i, None, 0)
        buf = ctypes.create_unicode_buffer(length + 1)
        if query(handle, i, buf, length + 1) != length:
            raise AssertionError("Incomplete native path")
        paths.append(buf.value)
    return paths


def exercise(desktop):
    # -I -S keeps project imports and site startup out of the isolation bootstrap.
    # Add only this interpreter's installed packages and the inspected app source now.
    desktop.verify()
    sys.path[:0] = [str(APP), str(Path(sys.executable).parent.parent / "Lib" / "site-packages")]
    import clipboard
    from PIL import Image

    case = unittest.TestCase()
    clip = StationClipboard(desktop)
    results = []
    try:
        html = checked(clip.register("HTML Format"), "Register HTML format")
        png_format = checked(clip.register("PNG"), "Register PNG format")
        markers = {
            checked(clip.register(name), "Register privacy marker"): value for name, value in (
                ("ExcludeClipboardContentFromMonitorProcessing", 1), ("Clipboard Viewer Ignore", 1),
                ("CanIncludeInClipboardHistory", 0), ("CanUploadToCloudClipboard", 0))
        }
        def capture(formats, kind):
            clip.write(formats)
            with clip.opened():
                for fmt in markers:
                    case.assertFalse(clip.available(fmt))
            desktop.verify()
            entry, reason = clipboard.read_entry()
            case.assertEqual(reason, "")
            actual_kind, text, payload = entry
            case.assertEqual(actual_kind, kind)
            return actual_kind, text, payload

        def restore(entry, plain=False):
            desktop.verify()
            case.assertIs(clipboard.restore_entry(*entry, plain=plain), True)
            with clip.opened():
                for fmt, expected in markers.items():
                    case.assertTrue(clip.available(fmt))
                    case.assertEqual(struct.unpack_from("<I", clip.read(fmt))[0], expected)
            ignored, reason = clipboard.read_entry()
            case.assertIsNone(ignored)
            case.assertEqual(reason, "app asked not to be recorded")

        sample = "Synthetic café · e\u0301 · 東京 · \U0001f98a"
        entry = capture({13: wide(sample)}, "text")
        case.assertEqual(entry, ("text", sample, b""))
        restore(entry)
        with clip.opened():
            case.assertEqual(clip.unicode_text(), sample)
        results.append("unicode")

        # Seed a different value so a no-op restore cannot satisfy the paste check.
        clip.write({13: wide("Synthetic sequence baseline")})
        before = checked(clip.sequence(), "Read baseline clipboard sequence")
        sequence = clipboard.restore_entry_with_sequence(*entry)
        case.assertIs(type(sequence), int)
        case.assertGreater(sequence, 0)
        case.assertLessEqual(sequence, 0xffffffff)
        case.assertNotEqual(sequence, before)
        case.assertEqual(sequence, clip.sequence())
        clip.paste_into_private_edit(sample, sequence)
        results.append("sequence and native EDIT paste")

        clip.write({13: wide("Synthetic replacement")})
        replacement = checked(clip.sequence(), "Read replacement clipboard sequence")
        case.assertNotEqual(replacement, sequence)
        with case.assertRaisesRegex(AssertionError, "sequence changed before WM_PASTE"):
            clip.paste_into_private_edit(sample, sequence)
        failed = clipboard.restore_entry_with_sequence("text", sample, b"invalid text payload")
        case.assertIs(type(failed), int)
        case.assertEqual(failed, 0)
        case.assertEqual(clip.sequence(), replacement)
        with clip.opened():
            case.assertEqual(clip.unicode_text(), "Synthetic replacement")
        results.append("sequence replacement and failure")

        fragment = ("<b>" + sample + "</b>").encode("utf-8")
        entry = capture({13: wide(sample), html: cf_html(fragment)}, "rich")
        _, rich_text, rich_payload = entry
        case.assertEqual(rich_text, sample)
        formatted = rich_payload.decode("utf-8")
        case.assertIn(sample, formatted)
        case.assertRegex(formatted, r"<(?:b|strong)>")
        restore(entry)
        with clip.opened():
            case.assertEqual(html_fragment(clip.read(html)), formatted)
            case.assertEqual(clip.unicode_text(), sample)
        results.append("rich")
        restore(entry, plain=True)
        with clip.opened():
            case.assertFalse(clip.available(html))
            case.assertEqual(clip.unicode_text(), sample)
        results.append("rich to plain")

        paths = [r"C:\Capy-Station-Fixture\Synthetic Ω.txt", r"C:\Capy-Station-Fixture\Synthetic 雪.txt"]
        entry = capture({15: dropfiles(paths)}, "files")
        _, file_text, file_payload = entry
        case.assertEqual(json.loads(file_payload), paths)
        case.assertEqual(file_text, "\n".join(paths))
        restore(entry)
        with clip.opened():
            case.assertEqual(read_dropfiles(clip), paths)
        results.append("two Unicode file paths")

        rgb = bytes([255,0,0, 0,255,0, 0,0,255, 255,255,0, 0,255,255, 255,0,255])
        with Image.frombytes("RGB", (3, 2), rgb) as source, io.BytesIO() as bmp:
            source.save(bmp, format="BMP")
            dib = bmp.getvalue()[14:]
        entry = capture({8: dib}, "image")
        _, _, png_payload = entry
        with Image.open(io.BytesIO(png_payload), formats=["PNG"]) as png:
            case.assertEqual(png.size, (3, 2))
            case.assertEqual(png.convert("RGB").tobytes(), rgb)
        restore(entry)
        with clip.opened():
            for fmt, decoder in ((8, "DIB"), (png_format, "PNG")):
                with Image.open(io.BytesIO(clip.read(fmt)), formats=[decoder]) as pixels:
                    case.assertEqual(pixels.size, (3, 2))
                    case.assertEqual(pixels.convert("RGB").tobytes(), rgb)
        results.append("six RGB pixels")
    finally:
        checked(clip.destroy(clip.hwnd), "Destroy fixture window")
    return results


def worker():
    # No clipboard imports, format registrations, HWND creation, or clipboard API
    # calls are allowed before BOTH identities and WSF_VISIBLE are checked.
    try:
        desktop = PrivateDesktop()
    except OSError as error:
        if error.errno == 5:
            print(json.dumps({"isolation": "denied", "error": str(error), "clipboard_calls": 0}))
            return 77
        raise
    print(json.dumps({"isolation": "verified", "station": desktop.station_name,
                      "desktop": desktop.desktop_name, "cases": exercise(desktop)}))
    return 0


@unittest.skipUnless(sys.platform == "win32", "Requires Windows window stations")
class ClipboardStationTests(unittest.TestCase):
    def test_native_round_trips_on_private_station(self):
        with tempfile.TemporaryDirectory(prefix="capy-clipboard-station-") as work:
            env = dict(os.environ)
            for key in ("USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA", "MYRECALL_ROOT", "TMP", "TEMP"):
                directory = Path(work, key)
                directory.mkdir()
                env[key] = str(directory)
            run = subprocess.run([sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), "--station-worker"],
                                 cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                 timeout=45, close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if run.returncode == 77:
            result = json.loads(run.stdout)
            self.assertEqual(result["isolation"], "denied")
            self.assertEqual(result["clipboard_calls"], 0)
            self.skipTest(result["error"] + "; station unavailable, zero clipboard calls")
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result["isolation"], "verified")
        self.assertEqual(result["cases"], [
            "unicode", "sequence and native EDIT paste", "sequence replacement and failure",
            "rich", "rich to plain", "two Unicode file paths", "six RGB pixels",
        ])


if __name__ == "__main__":
    if sys.argv[1:] == ["--station-worker"]:
        sys.exit(worker())
    unittest.main(verbosity=2)
