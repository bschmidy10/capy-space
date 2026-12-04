"""Listener, rendering, and bitmap fixtures. Native Win32 tests use owned handles only."""
import ctypes
from ctypes import wintypes as wt
import io
import os
from pathlib import Path
import random
import struct
import sys
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

def _private_station_worker():
    """This subprocess can consume fixture data only after verifying both new Windows objects."""
    import sys
    tests = Path(__file__).resolve().parent
    sys.path.insert(0, str(tests))
    from test_clipboard_station import PrivateDesktop, StationClipboard
    try:
        desktop = PrivateDesktop()
    except OSError as exc:
        if exc.errno == 5:
            return 77  # Station access denied before any clipboard call.
        raise
    desktop.verify()
    root = tests.parent
    sys.path[:0] = [str(root / "app"), str(root / "venv/Lib/site-packages")]
    import clipboard
    fixture = StationClipboard(desktop)
    received = []
    stop = threading.Event()
    def accept(text):
        desktop.verify()
        received.append(text)
        stop.set()
    watcher = clipboard.ClipWatcher(accept)
    register = clipboard.user32.AddClipboardFormatListener
    def register_and_copy(hwnd):
        desktop.verify()
        if not register(hwnd):
            return False
        fixture.write({13: "Owned listener fixture\0".encode("utf-16-le")})
        return True
    def source():
        # Noninteractive stations have no user foreground. Supply the known fixture source.
        desktop.verify()
        return fixture.hwnd, os.getpid(), fixture.sequence()
    timer = threading.Timer(3, stop.set)
    timer.start()
    try:
        with patch.object(clipboard.user32, "AddClipboardFormatListener", side_effect=register_and_copy), \
                patch.object(clipboard, "_foreground_stamp", side_effect=source):
            watcher._listen(stop)
        if received != ["Owned listener fixture"] or watcher.listening:
            raise AssertionError("Native clipboard notification or cleanup failed")
    finally:
        timer.cancel()
        timer.join()
        fixture.destroy(fixture.hwnd)
    return 0


if __name__ == "__main__" and sys.argv[1:] == ["--private-station"]:
    sys.exit(_private_station_worker())




from PIL import Image
from test_clipboard_native_formats import ClipboardFixture, sample_png


@unittest.skipUnless(sys.platform == "win32", "Windows clipboard bindings")
class ClipboardListenerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "app"), *sys.path]))
        import clipboard
        cls.clip = clipboard

    def setUp(self):
        self.f = ClipboardFixture(self.clip)
        self.enterContext(patch.object(self.clip, "user32", self.f.user))
        self.enterContext(patch.object(self.clip, "kernel32", self.f.kernel))
        self.text, self.item, self.image = Mock(), Mock(), Mock()

    def notify(self, watcher):
        watcher._wndproc(37, self.clip.WM_CLIPBOARDUPDATE, 0, 0)
        self.assertIn(watcher.skipped, self.clip.SKIP_REASONS)

    def image_watcher(self, **opts):
        return self.clip.ClipWatcher(self.text, self.item, lambda: False,
                                     allow_text=lambda: False, allow_images=lambda: True,
                                     on_image=self.image, **opts)

    def test_image_only_does_not_fetch_text_files_or_html_on_their_own(self):
        self.f.plain("sample")
        self.f.put("HTML Format", self.clip._windows_html(b"sample"))
        watcher = self.image_watcher()
        self.notify(watcher)
        self.f.put(self.clip.CF_HDROP, b"opaque")
        self.f.put("PNG", sample_png())  # Explorer selection thumbnail
        self.notify(watcher)
        self.f.user.GetClipboardData.assert_not_called()
        self.text.assert_not_called()
        self.item.assert_not_called()
        self.image.assert_not_called()

    def test_independent_and_history_image_sinks_share_one_decode(self):
        self.f.put("image/png", sample_png())
        watcher = self.clip.ClipWatcher(self.text, self.item, lambda: True, on_image=self.image,
                                        allow_images=lambda: True)
        with patch.object(self.clip, "_capture_image", wraps=self.clip._capture_image) as decode:
            self.notify(watcher)
        decode.assert_called_once()
        self.assertEqual(self.image.call_args.args, self.item.call_args.args[1:])
        self.assertIs(self.image.call_args.args[1], self.item.call_args.args[2])
        self.text.assert_not_called()

    def test_single_sink_independent_setting_and_legacy_default(self):
        self.f.put("PNG", sample_png())
        for media, images, expected in ((True, None, True), (True, lambda: False, False),
                                        (False, lambda: True, True), (False, lambda: False, False)):
            self.item.reset_mock()
            self.notify(self.clip.ClipWatcher(None, self.item, lambda: media, allow_images=images))
            self.assertEqual(self.item.called, expected)

    def test_image_only_applies_markers_coformatted_secrets_and_late_revocation(self):
        self.f.put("PNG", sample_png())
        self.f.put("Clipboard Viewer Ignore", bytes(4))
        watcher = self.image_watcher()
        self.notify(watcher)
        self.f.user.GetClipboardData.assert_not_called()
        self.f.empty()
        self.f.put("PNG", sample_png())
        self.f.plain("password: synthetic-only")
        self.notify(watcher)
        self.assertEqual(watcher.skipped, "sensitive content")
        self.f.empty()
        self.f.put("PNG", sample_png())
        watcher.allow_images = Mock(side_effect=[True, False])
        self.notify(watcher)
        self.image.assert_not_called()
        self.assertEqual(watcher.skipped, "media capture disabled")

    def test_mixed_copy_delivers_independent_image_and_plain_history_once(self):
        self.f.put("PNG", sample_png())
        self.f.plain("caption")
        watcher = self.clip.ClipWatcher(self.text, on_image=self.image, allow_images=lambda: True)
        self.notify(watcher)
        self.assertEqual(self.f.user.OpenClipboard.call_count, 1)
        self.text.assert_called_once_with("caption")
        self.image.assert_called_once()

    def test_contention_retries_and_stale_wait_never_fetches_replacement(self):
        self.f.plain("sample")
        watcher = self.clip.ClipWatcher(self.text)
        self.f.user.OpenClipboard.side_effect = [False] * 9 + [True]
        with patch.object(self.clip.time, "sleep") as sleep:
            self.notify(watcher)
        self.assertGreater(sum(args.args[0] for args in sleep.call_args_list), 0.5)
        self.text.assert_called_once_with("sample")
        self.f.user.OpenClipboard.side_effect = [False, True]
        self.f.user.GetClipboardData.reset_mock()
        def replaced(_):
            self.f.pid += 1
        with patch.object(self.clip.time, "sleep", side_effect=replaced):
            self.notify(watcher)
        self.f.user.GetClipboardData.assert_not_called()
        self.assertEqual(watcher.skipped, "foreground or clipboard changed")

    def delayed(self, *, change=None, repeat=False):
        self.f.plain("initial data")
        self.reads = 0
        def render(fmt):
            handle = self.f.data.get(fmt)
            if fmt == 13:
                self.reads += 1
                if self.reads == 1 or repeat:
                    self.f.user.GetClipboardSequenceNumber.return_value += 1
                    self.f.plain("fresh render")
                    if change:
                        change()
            return handle
        self.f.user.GetClipboardData.side_effect = render

    def test_delayed_renderer_rechecks_policy_discards_old_bytes_and_suppresses_duplicate(self):
        self.delayed()
        skip = Mock(return_value=False)
        watcher = self.clip.ClipWatcher(self.text, ignore_next=skip)
        self.notify(watcher)
        self.assertEqual((self.reads, skip.call_count), (2, 2))
        self.text.assert_called_once_with("fresh render")
        self.notify(watcher)
        self.assertEqual((self.reads, skip.call_count, self.text.call_count), (2, 3, 1))

    def test_delayed_renderer_honors_skip_next_on_new_sequence(self):
        self.delayed()
        watcher = self.clip.ClipWatcher(self.text, ignore_next=Mock(side_effect=[False, True]))
        self.notify(watcher)
        self.text.assert_not_called()
        self.assertEqual((watcher.skipped, self.reads), ("ignored copy", 1))

    def test_delayed_renderer_does_not_retry_on_new_owner_or_foreground(self):
        for api, new in ((self.f.user.GetClipboardOwner, 222), (self.f.user.GetForegroundWindow, 333)):
            with self.subTest(api=api):
                self.delayed(change=lambda: setattr(api, "return_value", new))
                watcher = self.clip.ClipWatcher(self.text)
                self.notify(watcher)
                self.assertEqual((watcher.skipped, self.reads), ("foreground or clipboard changed", 1))
                self.text.assert_not_called()

    def test_sequence_churn_is_bounded_to_one_fresh_read(self):
        self.delayed(repeat=True)
        watcher = self.clip.ClipWatcher(self.text)
        self.notify(watcher)
        self.assertEqual((watcher.skipped, self.reads), ("clipboard changed", 2))
        self.text.assert_not_called()

    def test_unusable_preferred_format_uses_same_copy_jpeg_fallback(self):
        self.f.put("PNG", b"broken preferred format")
        jpeg = io.BytesIO()
        Image.new("RGB", (8, 5), "navy").save(jpeg, format="JPEG", comment=b"synthetic metadata")
        self.f.put("JFIF", jpeg.getvalue())
        self.notify(self.image_watcher())
        label, payload = self.image.call_args.args
        self.assertEqual(label, "Image · 8 × 5")
        with Image.open(io.BytesIO(payload)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.info, {})
            self.assertGreater(image.getpixel((2, 2))[2], 100)

    def test_photographic_png_over_four_mib_preserves_every_pixel(self):
        size = (1400, 1100)
        raw = random.Random(37).randbytes(size[0] * size[1] * 3)
        out = io.BytesIO()
        with Image.frombytes("RGB", size, raw) as image:
            image.save(out, format="PNG")
        self.assertGreater(out.tell(), 4 * 1024 * 1024)
        self.f.put("PNG", out.getvalue())
        self.notify(self.image_watcher())
        label, result = self.image.call_args.args
        self.assertEqual(label, "Image · 1400 × 1100")
        self.assertGreater(len(result), 4 * 1024 * 1024)
        with Image.open(io.BytesIO(result)) as stored:
            self.assertEqual((stored.size, stored.tobytes()), (size, raw))

    def test_single_history_sink_picks_one_representation_of_mixed_copy(self):
        self.f.put("PNG", sample_png())
        self.f.plain("caption")
        self.notify(self.clip.ClipWatcher(self.text, self.item, lambda: False, allow_images=lambda: True))
        self.item.assert_called_once()
        self.text.assert_not_called()

    def test_image_consumer_failure_preserves_history_and_origin_change_blocks_it(self):
        self.f.put("PNG", sample_png())
        watcher = self.clip.ClipWatcher(None, self.item, lambda: True, on_image=self.image, allow_images=lambda: True)
        self.image.side_effect = ValueError("private fixture should not be logged")
        with self.assertLogs("clipboard", level="WARNING") as messages:
            self.notify(watcher)
        self.assertNotIn("private fixture", str(messages.output))
        self.item.assert_called_once()
        self.item.reset_mock()
        self.image.side_effect = lambda *_: setattr(self.f.user.GetForegroundWindow, "return_value", 333)
        self.notify(watcher)
        self.item.assert_not_called()

    def test_high_resolution_screenshot_keeps_full_dimensions(self):
        size = (5120, 2880)
        out = io.BytesIO()
        with Image.new("RGB", size, (37, 85, 127)) as img:
            img.putpixel((5119, 2879), (4, 5, 6))
            img.save(out, format="PNG")
        self.f.put("PNG", out.getvalue())
        self.notify(self.image_watcher())
        label, image = self.image.call_args.args
        self.assertEqual(label, "Image · 5120 × 2880")
        with Image.open(io.BytesIO(image)) as stored:
            self.assertEqual(stored.size, size)
            self.assertEqual(stored.getpixel((5119, 2879)), (4, 5, 6))

    def test_bmp_mime_with_file_header(self):
        buf = io.BytesIO()
        with Image.new("RGB", (9, 5), "teal") as img:
            img.save(buf, format="BMP")
        self.f.put("image/bmp", buf.getvalue())
        self.notify(self.image_watcher())
        label, png = self.image.call_args.args
        self.assertEqual(label, "Image · 9 × 5")
        with Image.open(io.BytesIO(png)) as stored:
            self.assertEqual(stored.getpixel((0, 0)), (0, 128, 128))

    def test_exceptional_size_reduction_is_labeled_and_restorable(self):
        size = (240, 160)
        raw = random.Random(38).randbytes(size[0] * size[1] * 3)
        bmp = io.BytesIO()
        with Image.frombytes("RGB", size, raw) as image:
            image.save(bmp, format="BMP")
        self.f.put(self.clip.CF_DIB, bmp.getvalue()[14:])
        with patch.object(self.clip, "MAX_PNG", 32 * 1024):
            self.notify(self.image_watcher())
            label, result = self.image.call_args.args
            self.assertLessEqual(len(result), self.clip.MAX_PNG)
            with Image.open(io.BytesIO(result)) as stored:
                self.assertLess(stored.width, size[0])
                self.assertEqual(label, f"Image · {stored.width} × {stored.height} (from 240 × 160)")
            self.assertTrue(self.clip.restore_entry("image", label, result))
            self.assertFalse(self.clip.restore_entry("image", label.replace("240", "2"), result))

    def test_real_gdi_hbitmap_converts_owned_synthetic_pixels(self):
        # Both the DIB section and its pixels belong to this test. The clipboard handle lookup is fake.
        gdi = ctypes.WinDLL("gdi32")
        create = gdi.CreateDIBSection
        create.argtypes = (wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
        create.restype = wt.HBITMAP
        gdi.DeleteObject.argtypes = (wt.HANDLE,)
        info = ctypes.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, 2, -2, 1, 24, 0, 16, 0, 0, 0, 0))
        address = ctypes.c_void_p()
        bitmap = create(None, info, 0, ctypes.byref(address), None, 0)
        self.assertTrue(bitmap)
        self.addCleanup(gdi.DeleteObject, bitmap)
        bgr = bytes([0, 0, 255, 0, 255, 0, 0, 0, 255, 0, 0, 255, 255, 255, 0, 0])
        ctypes.memmove(address, bgr, len(bgr))
        self.f.data[self.clip.CF_BITMAP] = bitmap
        self.notify(self.image_watcher())
        with Image.open(io.BytesIO(self.image.call_args.args[1])) as image:
            self.assertEqual(image.tobytes(), bytes.fromhex("ff0000 00ff00 0000ff ffffff"))

    def test_registration_failure_cleans_window_and_retries(self):
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.side_effect = [False, True]
        self.f.user.AddClipboardFormatListener.return_value = False
        watcher = self.image_watcher()
        watcher.run(stop)
        self.assertFalse(watcher.listening)
        self.assertEqual(watcher.skipped, "listener unavailable")
        self.assertEqual(self.f.user.DestroyWindow.call_count, 2)
        self.f.user.RemoveClipboardFormatListener.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Windows message pump")
class NativeListenerPumpTests(unittest.TestCase):
    def test_real_hwnd_dispatch_with_posted_fixture_notification(self):
        # The HWND, queue and PostMessageW are native. Registration is substituted so
        # this process never subscribes to or reads the current station's clipboard.
        app = str(Path(__file__).resolve().parents[1] / "app")
        with patch.object(sys, "path", [app, *sys.path]):
            import clipboard
        native = ctypes.WinDLL("user32")
        native.PostMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        native.IsWindow.argtypes = (wt.HWND,)
        seen = []
        stop = threading.Event()
        watcher = clipboard.ClipWatcher(None)
        def registered(hwnd):
            self.assertTrue(native.IsWindow(hwnd))
            seen.append(hwnd)
            return native.PostMessageW(hwnd, clipboard.WM_CLIPBOARDUPDATE, 0, 0)
        def delivered():
            self.assertTrue(watcher.listening)
            stop.set()
        timer = threading.Timer(3, stop.set)
        timer.start()
        try:
            with patch.object(clipboard.user32, "AddClipboardFormatListener", side_effect=registered), \
                    patch.object(clipboard.user32, "RemoveClipboardFormatListener", return_value=True) as remove, \
                    patch.object(watcher, "_update", side_effect=delivered) as dispatch:
                watcher._listen(stop)
        finally:
            timer.cancel()
            timer.join()
        dispatch.assert_called_once_with()
        remove.assert_called_once_with(seen[0])
        self.assertFalse(native.IsWindow(seen[0]))
        self.assertFalse(watcher.listening)


    def test_os_notification_on_verified_private_window_station(self):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ)
            for name in ("USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA", "MYRECALL_ROOT", "TMP", "TEMP"):
                path = Path(folder, name)
                path.mkdir()
                env[name] = str(path)
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), "--private-station"],
                cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=15, close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode == 77:
            self.skipTest("Windows denied private-station access (5), zero clipboard calls")
        self.assertEqual(result.returncode, 0, result.stderr)
