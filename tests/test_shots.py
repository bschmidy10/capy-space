"""Capy Screenshot's shared image work: scrolling-capture stitching, markup, measuring and saving."""
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import shots


def page(width=240, height=1400, seed=3):
    """A long 'web page': lines of text-like blocks on white, with blank gaps, like a real article."""
    rng = np.random.default_rng(seed)
    pixels = np.full((height, width, 3), 255, np.uint8)
    y = 4
    while y < height - 10:
        line = int(rng.integers(8, 16))
        x = 6
        while x < width - 20:
            word = int(rng.integers(8, 40))
            shade = int(rng.integers(0, 90))
            pixels[y:y + line, x:min(x + word, width - 6)] = shade
            x += word + int(rng.integers(4, 9))
        y += line + int(rng.integers(3, 14))
    return Image.fromarray(pixels)


def frames_of(content, offsets, view=300, header=0, footer=0):
    """What a scrolling window shows: a fixed header and footer around the content scrolled to each offset."""
    width = content.width
    head = Image.new("RGB", (width, header), (40, 90, 200))
    foot = Image.new("RGB", (width, footer), (30, 160, 80))
    if header:
        head.paste((250, 250, 250), (10, 10, 60, header - 10))
    if footer:
        foot.paste((10, 10, 10), (width - 80, 6, width - 10, footer - 6))
    shown = view - header - footer
    out = []
    for y in offsets:
        frame = Image.new("RGB", (width, view))
        frame.paste(head, (0, 0))
        frame.paste(content.crop((0, y, width, y + shown)), (0, header))
        frame.paste(foot, (0, view - footer))
        out.append(frame)
    return out, head, foot


class Stitch(unittest.TestCase):
    def test_plain_scroll_rebuilds_the_page(self):
        content = page()
        offsets = [0, 120, 240, 300, 410, 600, 780, 900]
        frames, _, _ = frames_of(content, offsets)
        result = shots.stitch(frames)
        expected = content.crop((0, 0, content.width, offsets[-1] + 300))
        self.assertEqual(result.image.size, expected.size)
        self.assertTrue(np.array_equal(np.asarray(result.image), np.asarray(expected)))
        self.assertEqual((result.used, result.skipped), (len(offsets), 0))

    def test_sticky_header_and_footer_appear_once(self):
        content = page(seed=9)
        offsets = [0, 90, 180, 250, 330, 500]
        frames, head, foot = frames_of(content, offsets, view=360, header=48, footer=36)
        result = shots.stitch(frames)
        shown = 360 - 48 - 36
        expected = Image.new("RGB", (content.width, 48 + offsets[-1] + shown + 36))
        expected.paste(head, (0, 0))
        expected.paste(content.crop((0, 0, content.width, offsets[-1] + shown)), (0, 48))
        expected.paste(foot, (0, expected.height - 36))
        self.assertTrue(np.array_equal(np.asarray(result.image), np.asarray(expected)))

    def test_a_moving_scroll_bar_does_not_break_matching(self):
        content = page(seed=11)
        offsets = [0, 140, 280, 420]
        frames, _, _ = frames_of(content, offsets)
        for frame, y in zip(frames, offsets):
            frame.paste((120, 120, 120), (frame.width - 10, 0, frame.width - 2, frame.height))
            frame.paste((20, 20, 20), (frame.width - 10, y // 5, frame.width - 2, y // 5 + 60))
        result = shots.stitch(frames)
        self.assertEqual((result.used, result.image.height), (4, 420 + 300))

    def test_skips_frames_that_did_not_move_or_moved_too_far(self):
        content = page(seed=5)
        frames, _, _ = frames_of(content, [0, 0, 150, 150, 1000, 260])
        result = shots.stitch(frames)
        # 0 → 150 → 260 stitch; the repeats and the jump to 1000 (no overlap) are skipped.
        self.assertEqual(result.used, 3)
        self.assertEqual(result.skipped, 3)
        self.assertEqual(result.image.height, 260 + 300)

    def test_one_frame_or_no_movement(self):
        content = page()
        frames, _, _ = frames_of(content, [0, 0, 0])
        result = shots.stitch(frames)
        self.assertEqual(result.image.size, frames[0].size)
        self.assertEqual(result.used, 1)

    def test_rejects_mixed_sizes_and_empty_lists(self):
        with self.assertRaises(ValueError):
            shots.stitch([])
        with self.assertRaises(ValueError):
            shots.stitch([Image.new("RGB", (10, 10)), Image.new("RGB", (10, 11))])

    def test_frame_packing_round_trip(self):
        frames, _, _ = frames_of(page(), [0, 100])
        body = shots.pack_frames([shots.png_bytes(f) for f in frames])
        back = shots.unpack_frames(body)
        self.assertEqual([f.size for f in back], [f.size for f in frames])
        with self.assertRaises(ValueError):
            shots.unpack_frames(body[:-3])
        with self.assertRaises(ValueError):
            shots.unpack_frames(b"\0\0\0\4abcd")


class Markup(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGB", (400, 300), (255, 255, 255))
        self.image.paste((0, 0, 0), (100, 100, 200, 140))

    def test_every_mark_draws(self):
        marks = [
            {"type": "arrow", "from": [10, 10], "to": [90, 90], "color": "#ff3b30", "width": 4},
            {"type": "rect", "box": [220, 20, 380, 80], "color": "#0a84ff"},
            {"type": "highlight", "box": [10, 200, 150, 230]},
            {"type": "blur", "box": [100, 100, 200, 140]},
            {"type": "text", "at": [230, 120], "text": "Click here", "color": "#ff3b30", "size": 18},
            {"type": "step", "at": [300, 250], "n": 3},
            {"type": "measure", "from": [20, 260], "to": [180, 260]},
        ]
        out = shots.render(self.image, shots.valid_marks(marks))
        a = np.asarray(out).astype(int)
        self.assertEqual(out.size, self.image.size)
        self.assertGreater(a[90, 90, 0] - a[90, 90, 2], 100)        # the arrow's red tip
        self.assertGreater(a[20, 300, 2], 200)                      # the blue box's top edge
        self.assertTrue(a[20, 300, 0] < 60)
        self.assertGreater(a[215, 80].sum(), 400)                   # highlight tints, doesn't cover
        self.assertLess(a[215, 80, 2], 200)
        self.assertEqual(tuple(a[250, 289]), (255, 59, 48))         # the step badge's fill, beside its number

    def test_blur_hides_text(self):
        text = Image.new("RGB", (120, 40), "white")
        rng = np.random.default_rng(1)
        arr = np.asarray(text).copy()
        arr[10:30, 10:110] = rng.integers(0, 2, (20, 100, 1)) * 255
        text = Image.fromarray(arr)
        out = np.asarray(shots.render(text, [{"type": "blur", "box": [0, 0, 120, 40]}])).astype(int)
        self.assertLess(np.abs(np.diff(out[10:30, 10:110, 0], axis=1)).mean(), 25)

    def test_marks_are_checked(self):
        for bad in ([{"type": "script"}], [{"type": "rect", "box": [0, 0, 1]}],
                    [{"type": "arrow", "from": [0, float("nan")], "to": [1, 1]}], {"type": "rect"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                shots.valid_marks(bad)


class Measure(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(shots.measure_label((0, 0), (240, 18)), "240 × 18 px")
        self.assertEqual(shots.measure_label((0, 0), (480, 36), scale=2), "240 × 18 px")
        self.assertEqual(shots.measure_label((10, 5), (10, 105)), "100 px")

    def test_edge_span_finds_the_box_around_a_point(self):
        image = Image.new("RGB", (200, 100), "white")
        image.paste((20, 120, 220), (40, 30, 160, 70))
        self.assertEqual(shots.edge_span(image, 100, 50, "x"), (40, 159))
        self.assertEqual(shots.edge_span(image, 100, 50, "y"), (30, 69))
        self.assertEqual(shots.edge_span(image, 10, 50, "x"), (0, 39))

    def test_colors(self):
        self.assertEqual(shots.hex_color((255, 59, 48, 255)), "#FF3B30")
        self.assertEqual(shots.parse_color("#0a84ff"), (10, 132, 255))
        self.assertEqual(shots.parse_color("nope"), (255, 59, 48))


class Saving(unittest.TestCase):
    def test_saves_without_overwriting(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = {"screenshot_folder": folder}
            png = shots.png_bytes(Image.new("RGB", (4, 4), "red"))
            first = shots.save(png, cfg, when=1_800_000_000)
            second = shots.save(png, cfg, when=1_800_000_000)
            self.assertNotEqual(first, second)
            self.assertTrue(first.name.startswith("Capy 20") and second.name.endswith("(2).png"))
            self.assertEqual(first.read_bytes(), png)
            self.assertEqual(sorted(p.suffix for p in Path(folder).iterdir()), [".png", ".png"])
            self.assertIsNone(shots.save(png, {**cfg, "screenshot_save": False}))

    def test_png_bytes_drop_metadata(self):
        image = Image.new("RGB", (3, 3))
        image.info["comment"] = "secret"
        self.assertNotIn(b"secret", shots.png_bytes(image))


if __name__ == "__main__":
    unittest.main()


class Routes(unittest.TestCase):
    """The hub's /api/shots routes, with a stand-in request handler."""

    def call(self, path, body, cfg=None):
        import io as _io
        import types
        from email.message import Message
        from unittest.mock import MagicMock
        import postroutes

        headers = Message()
        replies = []
        h = types.SimpleNamespace(
            headers=headers, rfile=_io.BytesIO(body),
            _json=lambda data, code=200: replies.append((code, data)),
            _send=lambda code, data, kind, extra=None: replies.append((code, data, kind, extra)),
            _deny_post=lambda code, data, kind: replies.append((code, data)))
        recorded = []
        app = types.SimpleNamespace(
            closing=__import__("contextlib").closing, db=lambda: MagicMock(), encrypt=lambda b: b,
            UnidentifiedImageError=OSError, Image=Image, log=MagicMock())
        state = MagicMock()
        env = types.SimpleNamespace(cfg=cfg or {}, state=state)
        url = __import__("urllib.parse").parse.urlparse(path)
        with unittest.mock.patch("clipstore.record", side_effect=lambda *a: recorded.append(a) or 7):
            postroutes.shot_post(h, url, len(body), env, app)
        return replies[0], recorded, state

    def test_save_writes_the_file_and_records_history(self):
        png = shots.png_bytes(Image.new("RGB", (30, 20), "blue"))
        with tempfile.TemporaryDirectory() as folder:
            (code, reply), recorded, state = self.call("/api/shots/save?source=window", png, {"screenshot_folder": folder})
            self.assertEqual(code, 200)
            self.assertTrue(Path(reply["path"]).read_bytes() == png)
            self.assertEqual(reply["clip"], 7)
            self.assertEqual(recorded[0][1:4], ("image", "Image · 30 × 20", png))
            state.skip_next_clip.assert_called_once()

    def test_save_respects_switches_and_rejects_non_png(self):
        png = shots.png_bytes(Image.new("RGB", (8, 8)))
        with tempfile.TemporaryDirectory() as folder:
            (code, reply), recorded, _ = self.call("/api/shots/save", png, {"screenshot_folder": folder, "screenshot_history": False})
            self.assertEqual((code, reply["clip"], recorded), (200, None, []))
        (code, _), _, _ = self.call("/api/shots/save", png, {"screenshots": False})
        self.assertEqual(code, 409)
        (code, _), _, _ = self.call("/api/shots/save", b"GIF89a....", {"screenshot_save": False})
        self.assertEqual(code, 400)

    def test_stitch_returns_a_png(self):
        frames, _, _ = frames_of(page(), [0, 120, 240])
        reply, _, _ = self.call("/api/shots/stitch", shots.pack_frames([shots.png_bytes(f) for f in frames]))
        code, data, kind, extra = reply
        self.assertEqual((code, kind, extra["X-Capy-Frames-Used"]), (200, "image/png", "3"))
        self.assertEqual(Image.open(__import__("io").BytesIO(data)).size, (240, 540))


@unittest.skipUnless(sys.platform == "win32", "the Windows screenshot UI needs Tk on Windows")
class WindowsUI(unittest.TestCase):
    def test_editor_preview_and_pin_build_and_render(self):
        import tkinter as tk
        import shotwin
        root = tk.Tk()
        root.withdraw()
        try:
            copied = []
            tool = shotwin.ScreenshotTool(root, api=lambda *a, **k: {}, copy_image=copied.append,
                                          copy_text=copied.append, ocr=lambda image: [{"text": "Hello"}])
            image = page(width=320, height=240)
            editor = shotwin.ShotEditor(tool, image)
            editor.marks += [{"type": "arrow", "from": [10, 10], "to": [80, 60], "color": "#ff3b30"},
                             {"type": "step", "at": [100, 100], "n": 1, "color": "#0a84ff"}]
            editor.redraw()
            self.assertEqual(editor.rendered().size, image.size)
            editor.undo()
            self.assertEqual(len(editor.marks), 1)
            tool.show_preview(image, "Copied and saved")
            tool.preview.close()
            tool.pin(image, (10, 10))
            tool.pins[0].close()
            self.assertEqual(tool.pins, [])
            root.update()
        finally:
            root.destroy()


class Toolbox(unittest.TestCase):
    def test_screenshot_tools_register_with_their_config_keys(self):
        import toolbox
        toolbox.load()
        self.assertEqual(toolbox.hotkey({}, "screenshot", "mac"), "shift+cmd+s")
        self.assertEqual(toolbox.hotkey({"scrollshot_hotkey": "ctrl+alt+9"}, "scrollshot", "win"), "ctrl+alt+9")
        self.assertEqual(toolbox.hotkey({"screenshots": False}, "screenshot", "win"), "off")
        for platform in ("mac", "win"):
            self.assertFalse([c for c in toolbox.clashes({}, platform) if c["id"].split(".")[0] in ("screenshot", "scrollshot")])

    def test_mac_defaults_are_shottrs_keys(self):
        import toolbox
        toolbox.load()
        self.assertEqual(toolbox.shortcuts({}, "screenshot", "mac"),
                         {"full": "shift+cmd+1", "text": "ctrl+option+cmd+o", "last": "ctrl+`"})
        self.assertEqual(set(toolbox.shortcuts({}, "screenshot", "win").values()), {"off"})
        rows = [b for b in toolbox.bindings({}, "mac") if b["tool"] == "screenshot"]
        self.assertEqual({b["shortcut"] for b in rows}, {"full", "text", "last"})  # ⇧⌘S itself is the app's own key
        self.assertIsNone(toolbox.reserved("shift+cmd+s", "mac"))
        self.assertEqual(toolbox.reserved("cmd+s", "mac"), "an everyday app command")
