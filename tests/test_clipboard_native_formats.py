"""Native clipboard formats using synthetic HGLOBALs. No OS clipboard or windows are opened."""
import ctypes
import io
import json
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import Mock, patch

from PIL import Image, PngImagePlugin


class ClipboardFixture:
    """Win32 calls on an in-memory clipboard, with distinct caller/system handle ownership."""

    def __init__(self, clip):
        self.clip = clip
        self.formats = {}
        self.data = {}
        self.memory = {}
        self.owned = set()
        self.user = Mock()
        self.kernel = Mock()
        self.user.RegisterClipboardFormatW.side_effect = self.format
        self.user.IsClipboardFormatAvailable.side_effect = self.data.__contains__
        self.user.GetClipboardData.side_effect = self.data.get
        self.user.GetForegroundWindow.return_value = 101
        self.user.GetWindowThreadProcessId.side_effect = self.foreground_pid
        self.user.GetClipboardSequenceNumber.return_value = 17
        self.user.OpenClipboard.return_value = True
        self.user.CreateWindowExW.return_value = 123
        self.user.GetClipboardOwner.return_value = 123
        self.user.EmptyClipboard.side_effect = self.empty
        self.user.SetClipboardData.side_effect = self.publish
        self.kernel.GlobalAlloc.side_effect = self.alloc
        self.kernel.GlobalLock.side_effect = lambda h: ctypes.addressof(self.memory[h])
        self.kernel.GlobalSize.side_effect = lambda h: ctypes.sizeof(self.memory[h])
        self.kernel.GlobalFree.side_effect = self.free
        self.next_handle = 1 << 33
        self.failure_format = None
        self.pid = 321

    def foreground_pid(self, hwnd, ptr):
        ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32))[0] = self.pid
        return 24

    def format(self, name):
        return self.formats.setdefault(name, 0xc000 + len(self.formats))

    def alloc(self, flags, size):
        self.next_handle += 1
        self.memory[self.next_handle] = ctypes.create_string_buffer(size)
        self.owned.add(self.next_handle)
        return self.next_handle

    def free(self, handle):
        self.owned.remove(handle)
        del self.memory[handle]

    def publish(self, fmt, handle):
        if fmt == self.failure_format:
            return 0
        self.owned.remove(handle)
        self.data[fmt] = handle
        return handle

    def empty(self):
        for h in self.data.values():
            del self.memory[h]
        self.data.clear()
        return True

    def put(self, fmt, data):
        if isinstance(fmt, str):
            fmt = self.format(fmt)
        handle = self.alloc(0, len(data))
        self.memory[handle].raw = data
        self.publish(fmt, handle)

    def get(self, fmt):
        if isinstance(fmt, str):
            fmt = self.format(fmt)
        return self.memory[self.data[fmt]].raw

    def plain(self, text):
        self.put(self.clip.CF_UNICODETEXT, text.encode("utf-16-le") + b"\0\0")


def sample_png():
    out = io.BytesIO()
    comment = PngImagePlugin.PngInfo()
    comment.add_text("Comment", "password: synthetic-only", zip=True)
    Image.new("RGBA", (3, 2), (20, 80, 150, 128)).save(out, format="PNG", pnginfo=comment)
    return out.getvalue()


@unittest.skipUnless(sys.platform == "win32", "Win32 clipboard format bindings")
class NativeClipboardFormats(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = str(Path(__file__).resolve().parents[1] / "app")
        cls.enterClassContext(patch.object(sys, "path", [app, *sys.path]))
        import clipboard
        cls.clip = clipboard

    def setUp(self):
        self.f = ClipboardFixture(self.clip)
        self.enterContext(patch.object(self.clip, "user32", self.f.user))
        self.enterContext(patch.object(self.clip, "kernel32", self.f.kernel))
        self.text, self.item = Mock(), Mock()

    def notify(self, watcher):
        return watcher._wndproc(23, self.clip.WM_CLIPBOARDUPDATE, 0, 0)

    def read(self):
        item, reason = self.clip.read_entry()
        self.assertEqual(reason, "")
        return item

    def assert_private(self):
        for name, expected in self.clip.PRIVACY_FLAGS:
            self.assertEqual(self.f.get(name), struct.pack("<I", expected))
        self.assertEqual(self.clip.read_entry(), (None, "app asked not to be recorded"))
        self.assertFalse(self.f.owned)

    def test_text_and_plain_rich_restore(self):
        text = "Résumé 🎨"
        self.assertTrue(self.clip.restore_entry("text", text, None))
        self.assertEqual(self.f.get(13).decode("utf-16-le"), text + "\0")
        self.assert_private()
        rich = f"<b>{text}</b>".encode()
        self.assertTrue(self.clip.restore_entry("rich", text, rich, plain=True))
        self.assertNotIn(self.f.format("HTML Format"), self.f.data)
        self.assertEqual(self.f.get(13).decode("utf-16-le"), text + "\0")
        self.assert_private()

    def test_fragment_offsets_and_formatting_survive_without_attributes_or_links(self):
        text = "Crème 🦫 & toast"
        self.f.plain(text)
        html = '<b lang="fr">Crème 🦫</b> &amp; <a href="https://fixture.invalid/">toast</a>'
        self.f.put("HTML Format", self.clip._windows_html(html.encode()))
        kind, label, payload = self.read()
        self.assertEqual((kind, label), ("rich", text))
        self.assertEqual(payload, "<b>Crème 🦫</b> &amp; toast".encode())
        self.assertTrue(self.clip.restore_entry(kind, label, payload))
        native = self.f.get("HTML Format")
        offsets = dict(line.split(b":", 1) for line in native.split(b"<", 1)[0].splitlines())
        self.assertEqual(native[int(offsets[b"StartFragment"]):int(offsets[b"EndFragment"])], payload)
        self.assertEqual(native[int(offsets[b"EndHTML"]):], b"\0")
        self.assert_private()

    def test_html_without_plain_requires_inert_content(self):
        self.f.put("HTML Format", self.clip._windows_html(b"<p>Simple <i>notes</i></p>"))
        self.assertEqual(self.read(), ("rich", "Simple notes", b"<p>Simple <i>notes</i></p>"))
        self.f.put("HTML Format", self.clip._windows_html(b'<span hidden>hidden</span>'))
        self.assertIsNone(self.clip.read_entry()[0])

    def test_rich_mismatch_falls_back_but_secret_metadata_skips_whole_item(self):
        self.f.plain("Safe notes")
        self.f.put("HTML Format", self.clip._windows_html(b"<b>unexpected hidden words</b>"))
        self.assertEqual(self.read(), ("text", "Safe notes", b""))
        self.f.put("HTML Format", self.clip._windows_html(b'<b title="password: synthetic-marker">Safe notes</b>'))
        self.assertEqual(self.clip.read_entry(), (None, "sensitive content"))

    def test_file_drop_round_trip_keeps_paths_only(self):
        paths = [r"C:\fixture\Crème.txt", r"\\synthetic.invalid\fixture\notes.md"]
        native = struct.pack("<IiiII", 20, 0, 0, 0, 1) + ("\0".join(paths) + "\0\0").encode("utf-16-le")
        self.f.put(self.clip.CF_HDROP, native)
        kind, text, payload = self.read()
        self.assertEqual((kind, text, json.loads(payload)), ("files", "\n".join(paths), paths))
        self.assertTrue(self.clip.restore_entry(kind, text, payload))
        self.assertEqual(self.f.get(self.clip.CF_HDROP), native)
        self.assert_private()
        self.assertTrue(self.clip.restore_entry(kind, text, payload, plain=True))
        self.assertNotIn(self.clip.CF_HDROP, self.f.data)
        self.assertEqual(self.f.get(13).decode("utf-16-le"), text + "\0")

    def test_invalid_or_sensitive_paths_never_publish(self):
        for paths in (["relative.txt"], [r"C:\folder\..\escape"], [r"\\?\C:\device"], [r"C:\a.txt:stream"],
                      [r"C:\fixture\password=synthetic.txt"], ["C:\\foo\0bar"], [r"C:\a"] * 129):
            with self.subTest(paths=paths[:1]):
                self.assertFalse(self.clip.restore_entry("files", "\n".join(paths), json.dumps(paths).encode()))
        self.assertFalse(self.clip.restore_entry("files", "inconsistent", b'["C:/fixture/doc"]'))
        self.f.user.OpenClipboard.assert_not_called()

    def test_png_and_dib_round_trip_strip_metadata(self):
        self.f.put("PNG", sample_png())
        kind, text, data = self.read()
        self.assertEqual((kind, text), ("image", "Image · 3 × 2"))
        with Image.open(io.BytesIO(data)) as im:
            self.assertEqual(im.getpixel((0, 0)), (20, 80, 150, 128))
            self.assertNotIn("Comment", im.info)
        self.assertTrue(self.clip.restore_entry(kind, text, data))
        dib = self.f.get(self.clip.CF_DIB)
        self.assertEqual(self.f.get("PNG"), data)
        self.assert_private()
        self.f.empty()
        self.f.put(self.clip.CF_DIB, dib)
        self.assertEqual(self.read()[:2], (kind, text))
        with Image.open(io.BytesIO(self.read()[2])) as im:
            self.assertEqual(im.getpixel((0, 0)), (137, 167, 202))
        self.assertTrue(self.clip.restore_entry(kind, text, data, plain=True))
        self.assertEqual(self.f.get(13).decode("utf-16-le"), text + "\0")
        self.assertNotIn(self.clip.CF_DIB, self.f.data)

    def test_oversized_or_truncated_images_are_rejected_before_pixel_decode(self):
        png = bytearray(sample_png())
        png[16:24] = struct.pack(">II", 4096, 4096)
        self.f.put("PNG", bytes(png))
        with patch.object(Image, "open", side_effect=AssertionError) as decoder:
            self.assertIsNone(self.clip.read_entry()[0])
            self.assertFalse(self.clip.restore_entry("image", "Image · 1 × 1", bytes(png)))
            decoder.assert_not_called()
        self.assertFalse(self.clip.restore_entry("image", "Image · 1 × 1", sample_png()[:-8]))
        self.assertFalse(self.clip.restore_entry("image", "Image · 1 × 1", bytes(self.clip.MAX_PNG + 1)))
        self.f.empty()
        self.f.put(self.clip.CF_DIB, bytes(40))
        self.assertIsNone(self.clip.read_entry()[0])
        self.f.user.EmptyClipboard.assert_not_called()

    def test_privacy_markers_checked_before_fetching_image(self):
        self.f.put("PNG", sample_png())
        for name, value in self.clip.PRIVACY_FLAGS[:3]:
            with self.subTest(name=name):
                self.f.put(name, struct.pack("<I", value))
                self.f.user.GetClipboardData.reset_mock()
                self.assertIsNone(self.clip.read_entry()[0])
                self.assertNotIn(unittest.mock.call(self.f.format("PNG")), self.f.user.GetClipboardData.call_args_list)
                self.f.data.pop(self.f.format(name))

    def test_failed_publication_cleans_partial_entry_and_untransferred_handles(self):
        self.f.failure_format = self.f.format("HTML Format")
        self.assertFalse(self.clip.restore_entry("rich", "safe", b"<b>safe</b>"))
        self.assertFalse(self.f.data)
        self.assertFalse(self.f.memory)
        self.assertFalse(self.f.owned)
        self.assertEqual(self.f.user.EmptyClipboard.call_count, 2)
        self.f.user.CloseClipboard.assert_called_once_with()
        self.f.user.DestroyWindow.assert_called_once_with(123)

    def test_initial_allocation_failure_preserves_existing_clip(self):
        self.f.plain("original fixture")
        self.f.kernel.GlobalAlloc.side_effect = [self.f.alloc(0, 4), 0]
        self.assertFalse(self.clip.restore_entry("text", "sample", b""))
        self.assertFalse(self.f.owned)
        self.f.user.OpenClipboard.assert_not_called()
        self.assertEqual(self.f.get(13).decode("utf-16-le"), "original fixture\0")

    def test_ignored_new_sequence_and_duplicates_never_open_clipboard(self):
        self.f.plain("sample")
        self.f.user.GetClipboardSequenceNumber.return_value = 51
        # State and sequence persistence belong to the caller. An unchanged sequence is still suppressed.
        ignore = lambda: self.f.user.GetClipboardSequenceNumber() == 51
        watcher = self.clip.ClipWatcher(self.text, self.item, lambda: True, ignore)
        for _ in range(2):
            self.notify(watcher)
        self.f.user.OpenClipboard.assert_not_called()
        self.f.user.GetForegroundWindow.assert_not_called()
        self.f.user.RegisterClipboardFormatW.assert_not_called()
        self.f.user.GetClipboardSequenceNumber.return_value = 52
        self.notify(watcher)
        self.text.assert_called_once_with("sample")

    def test_media_requires_both_opt_ins_and_checks_again_at_dispatch(self):
        self.f.put("PNG", sample_png())
        for item, consent in ((self.item, None), (None, lambda: True), (self.item, lambda: False)):
            self.notify(self.clip.ClipWatcher(self.text, item, consent))
        self.f.user.GetClipboardData.assert_not_called()
        self.notify(self.clip.ClipWatcher(self.text, self.item, Mock(side_effect=[True, False])))
        self.item.assert_not_called()
        self.notify(self.clip.ClipWatcher(self.text, self.item, lambda: True))
        self.assertEqual(self.item.call_args.args[:2], ("image", "Image · 3 × 2"))
        self.text.assert_not_called()

    def test_focus_pid_or_clipboard_change_drops_candidate_before_callback(self):
        clip = self.clip
        self.f.plain("sample")
        watch = clip.ClipWatcher(self.text)
        self.f.user.GetForegroundWindow.side_effect = [101, 102]
        self.notify(watch)
        self.assertEqual(watch.skipped, "foreground or clipboard changed")
        self.f.user.GetForegroundWindow.side_effect = None
        self.f.user.GetClipboardSequenceNumber.side_effect = [17, 18]
        self.notify(watch)
        self.text.assert_not_called()
        self.f.user.GetClipboardSequenceNumber.side_effect = None
        self.f.put("PNG", sample_png())
        def consent():
            self.f.pid += 1
            return True
        self.notify(clip.ClipWatcher(self.text, self.item, consent))
        self.item.assert_not_called()
        self.f.user.GetForegroundWindow.return_value = 0
        self.f.user.OpenClipboard.reset_mock()
        self.notify(watch)
        self.f.user.OpenClipboard.assert_not_called()
        self.assertEqual(watch.skipped, "foreground unavailable")


    def test_sequence_finalized_at_close_and_validated_again_after_owner_destruction(self):
        def close():
            self.f.user.GetClipboardSequenceNumber.return_value = 42
            return True
        self.f.user.CloseClipboard.side_effect = close
        self.assertEqual(self.clip.restore_entry_with_sequence("text", "sample", None), 42)
        self.f.user.DestroyWindow.side_effect = lambda owner: setattr(
            self.f.user.GetClipboardSequenceNumber, "return_value", 43)
        self.assertEqual(self.clip.restore_entry_with_sequence("text", "sample", None), 0)

    def test_replacement_before_owner_check_or_during_sequence_check_cannot_bind_paste(self):
        self.f.user.GetClipboardOwner.return_value = 555
        self.assertEqual(self.clip.restore_entry_with_sequence("text", "sample", None), 0)
        self.f.user.GetClipboardOwner.return_value = 123
        self.f.user.GetClipboardSequenceNumber.side_effect = [81, 82]
        self.assertEqual(self.clip.restore_entry_with_sequence("text", "sample", None), 0)
        self.f.user.GetClipboardSequenceNumber.side_effect = None
        self.f.user.GetClipboardSequenceNumber.return_value = 0
        self.assertIs(self.clip.restore_entry("text", "sample", None), False)
        self.assertFalse(self.f.owned)

    def test_grant_revoked_during_clipboard_open_leaves_existing_copy_untouched(self):
        self.f.plain("prior fixture")
        grant = {"valid": True}
        def acquired(owner):
            grant["valid"] = False
            return True
        self.f.user.OpenClipboard.side_effect = acquired
        self.assertEqual(self.clip.restore_entry_with_sequence(
            "text", "sample", None, allowed=lambda: grant["valid"]), 0)
        self.f.user.EmptyClipboard.assert_not_called()
        self.assertEqual(self.f.get(13).decode("utf-16-le"), "prior fixture\0")
        self.assertFalse(self.f.owned)

    def test_close_failure_never_issues_a_paste_sequence(self):
        self.f.user.CloseClipboard.return_value = False
        self.assertEqual(self.clip.restore_entry_with_sequence("text", "sample", None), 0)
        self.f.user.GetClipboardSequenceNumber.assert_not_called()
        self.assertFalse(self.f.owned)

    def test_block_boundaries_survive_an_inline_prefix_and_two_divs(self):
        self.f.plain("first\nsecond\nthird")
        self.f.put("HTML Format", self.clip._windows_html(b"first<div>second</div><div>third</div>"))
        entry = self.read()
        self.assertEqual(entry[0], "rich")
        self.assertTrue(self.clip.restore_entry(*entry))

    def test_new_copy_during_notification_policy_waits_for_its_own_decision(self):
        self.f.plain("next fixture")
        def policy():
            self.f.user.GetClipboardSequenceNumber.return_value = 18
            return False
        watcher = self.clip.ClipWatcher(self.text, ignore_next=policy)
        self.notify(watcher)
        self.f.user.OpenClipboard.assert_not_called()
        self.text.assert_not_called()
        self.assertEqual(watcher.skipped, "clipboard changed")
        self.notify(watcher)
        self.text.assert_called_once_with("next fixture")
