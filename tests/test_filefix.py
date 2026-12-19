"""Quick file fixes: shrink, resize, convert, combine and batch rename. Uses real files in a temporary folder."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import filefix  # noqa: E402
from PIL import Image  # noqa: E402


def photo(path: Path, size=(1600, 1200)):
    import numpy as np
    rng = np.random.default_rng(1)
    base = np.linspace(0, 255, size[0], dtype=np.uint8)[None, :, None].repeat(size[1], 0).repeat(3, 2)
    noise = rng.integers(0, 40, (size[1], size[0], 3), dtype=np.uint8)
    Image.fromarray(base // 2 + noise).save(path, quality=98)
    return path


class FileFixTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="capy-filefix-"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_kind_and_paths(self):
        self.assertEqual(filefix.kind("a.JPG"), "image")
        self.assertEqual(filefix.kind("a.mov"), "video")
        self.assertEqual(filefix.kind("a.pdf"), "pdf")
        self.assertEqual(filefix.kind("a.zip"), "other")
        f = photo(self.dir / "a.jpg", (40, 30))
        self.assertEqual(filefix.check_paths([str(f), str(f)]), [f])
        with self.assertRaises(ValueError):
            filefix.check_paths(["relative.jpg"])
        with self.assertRaises(LookupError):
            filefix.check_paths([str(self.dir / "missing.jpg")])
        with self.assertRaises(ValueError):
            filefix.check_paths([])

    def test_unique_paths_never_overwrite(self):
        (self.dir / "a (smaller).jpg").write_bytes(b"x")
        out = filefix.output_for(self.dir / "a.jpg", "smaller")
        self.assertEqual(out.name, "a (smaller) 2.jpg")

    def test_shrink_image_keeps_original(self):
        src = photo(self.dir / "big.jpg")
        before = src.read_bytes()
        view = filefix.run_now("shrink", [str(src)], {"level": "balanced"})
        self.assertEqual(view["state"], "done")
        out = Path(view["results"][0]["out"])
        self.assertEqual(out.name, "big (smaller).jpg")
        self.assertLess(out.stat().st_size, src.stat().st_size)
        self.assertEqual(src.read_bytes(), before)
        self.assertGreater(view["before"], view["after"])

    def test_shrink_small_level_caps_size(self):
        src = photo(self.dir / "huge.png", (3000, 1000))
        view = filefix.run_now("shrink", [str(src)], {"level": "small"})
        out = Path(view["results"][0]["out"])
        with Image.open(out) as img:
            self.assertEqual(max(img.size), 2048)

    def test_shrink_that_cannot_help_leaves_no_copy(self):
        src = self.dir / "tiny.png"
        Image.new("RGB", (4, 4), "white").save(src, optimize=True)
        view = filefix.run_now("shrink", [str(src)], {"level": "light"})
        self.assertIn("note", view["results"][0])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["tiny.png"])

    def test_resize_and_convert(self):
        src = photo(self.dir / "pic.jpg", (800, 400))
        view = filefix.run_now("resize", [str(src)], {"edge": 200})
        with Image.open(view["results"][0]["out"]) as img:
            self.assertEqual(img.size, (200, 100))
        view = filefix.run_now("resize", [str(src)], {"percent": 50})
        self.assertTrue(view["results"][0]["out"].endswith("pic (400×200).jpg"))
        view = filefix.run_now("convert", [str(src)], {"to": "webp"})
        self.assertEqual(Path(view["results"][0]["out"]).name, "pic.webp")
        view = filefix.run_now("convert", [str(src)], {"to": "jpg"})
        self.assertIn("already", view["results"][0]["error"])

    def test_transparent_png_to_jpg_is_flattened(self):
        src = self.dir / "logo.png"
        Image.new("RGBA", (50, 50), (255, 0, 0, 0)).save(src)
        view = filefix.run_now("convert", [str(src)], {"to": "jpg"})
        with Image.open(view["results"][0]["out"]) as img:
            self.assertEqual(img.mode, "RGB")
            self.assertEqual(img.getpixel((0, 0)), (255, 255, 255))

    def test_images_to_pdf_and_shrink_and_combine(self):
        a, b = photo(self.dir / "a.jpg"), photo(self.dir / "b.jpg")
        view = filefix.run_now("pdf", [str(a), str(b)])
        pdf = Path(view["results"][0]["out"])
        from pypdf import PdfReader
        self.assertEqual(len(PdfReader(pdf).pages), 2)
        view = filefix.run_now("shrink", [str(pdf)], {"level": "small"})
        result = view["results"][0]
        self.assertTrue(result.get("out") or result.get("note"), result)
        view = filefix.run_now("combine", [str(pdf), str(pdf)])
        self.assertIn("error", view["results"][0])  # the same file twice is one file, and one PDF is nothing to combine
        copy = self.dir / "c.pdf"
        shutil.copy(pdf, copy)
        view = filefix.run_now("combine", [str(pdf), str(copy)])
        self.assertEqual(len(PdfReader(view["results"][0]["out"]).pages), 4)

    def test_one_bad_file_does_not_stop_the_batch(self):
        bad = self.dir / "broken.jpg"
        bad.write_bytes(b"not a picture")
        good = photo(self.dir / "good.jpg")
        view = filefix.run_now("shrink", [str(bad), str(good)], {"level": "balanced"})
        self.assertIn("error", view["results"][0])
        self.assertIn("out", view["results"][1])

    def test_video_command_shapes(self):
        src, dst = Path("/v/in.mov"), Path("/v/in (smaller).mp4")
        with mock.patch.object(filefix, "ffmpeg", return_value="/bin/ffmpeg"):
            cmd = filefix.video_command(src, dst, "shrink", "small")
            self.assertEqual(cmd[0], "/bin/ffmpeg")
            self.assertIn("32", cmd)
            self.assertEqual(cmd[-1], str(dst))
            gif = filefix.video_command(src, Path("/v/in.gif"), "convert")
            self.assertIn("paletteuse", " ".join(gif))
        with mock.patch.object(filefix, "ffmpeg", return_value=None), \
                mock.patch.object(filefix, "avconvert", return_value="/usr/bin/avconvert"):
            cmd = filefix.video_command(src, Path("/v/out.mov"), "shrink", "balanced")
            self.assertIn("PresetHEVC1920x1080", cmd)
            with self.assertRaises(ValueError):
                filefix.video_command(src, Path("/v/out.gif"), "convert")

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_real_video_shrink(self):
        import subprocess
        src = self.dir / "clip.mov"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24",
                        "-t", "1", "-c:v", "mjpeg", "-q:v", "2", str(src)], check=True)
        view = filefix.run_now("shrink", [str(src)], {"level": "balanced"})
        self.assertTrue(view["results"][0]["out"].endswith("clip (smaller).mp4"), view)

    def test_pattern_names(self):
        files = [photo(self.dir / f"IMG_{i}.jpg", (8, 8)) for i in range(3)]
        names = filefix.pattern_names(files, "Trip {n:02}", start=1)
        self.assertEqual(names, ["Trip 01", "Trip 02", "Trip 03"])
        names = filefix.pattern_names(files, "{name}", find="IMG_", replace="photo-")
        self.assertEqual(names, ["photo-0", "photo-1", "photo-2"])
        names = filefix.pattern_names(files, "{name}", find=r"IMG_(\d)", replace=r"\1 pic", regex=True, case="title")
        self.assertEqual(names, ["0 Pic", "1 Pic", "2 Pic"])
        self.assertEqual(filefix.clean_name('a/b:c*?"'), "a b c")
        self.assertEqual(filefix.clean_name("CON"), "CON file")

    def test_rename_swap_and_undo(self):
        a, b = self.dir / "a.txt", self.dir / "b.txt"
        a.write_text("A")
        b.write_text("B")
        rows = filefix.plan_renames([a, b], ["b", "a"])
        self.assertEqual([r["status"] for r in rows], ["ok", "ok"])
        filefix.apply_renames(rows, self.dir)
        self.assertEqual(a.read_text(), "B")
        self.assertEqual(b.read_text(), "A")
        filefix.undo_renames(self.dir)
        self.assertEqual(a.read_text(), "A")
        with self.assertRaises(LookupError):
            filefix.undo_renames(self.dir)

    def test_rename_clashes_are_flagged(self):
        a, b, c = (self.dir / n for n in ("a.txt", "b.txt", "keep.txt"))
        for p in (a, b, c):
            p.write_text(p.stem)
        rows = filefix.plan_renames([a, b], ["keep", "same"])
        self.assertEqual(rows[0]["status"], "exists")
        rows = filefix.plan_renames([a, b], ["x", "x"])
        self.assertEqual([r["status"] for r in rows], ["ok", "duplicate"])
        rows = filefix.plan_renames([a], ["a"])
        self.assertEqual(rows[0]["status"], "same")

    def test_ai_names(self):
        a = self.dir / "scan0001.pdf"
        photo(self.dir / "x.jpg", (20, 20))
        filefix.images_to_pdf([self.dir / "x.jpg"]).rename(a)
        notes = self.dir / "untitled.txt"
        notes.write_text("Quarterly budget review for the design team, March")
        seen = []

        def llm(prompt):
            seen.append(prompt)
            return 'Sure: [{"i": 0, "name": "Scanned receipt.pdf"}, {"i": 1, "name": "Design team budget review"}]'
        names = filefix.ai_names([a, notes], llm, "kebab")
        self.assertEqual(names, ["scanned-receipt", "design-team-budget-review"])
        self.assertIn("Quarterly budget", seen[0])
        self.assertEqual(filefix.parse_ai("no json", 2), [None, None])
        self.assertEqual(filefix.ai_names([notes], lambda p: "[]"), ["untitled"])

    def test_dispatch_routes(self):
        src = photo(self.dir / "d.jpg", (300, 200))
        ctx = {"data": str(self.dir), "unlocked": lambda: False, "local_llm": lambda p: "[]"}
        self.assertIn("targets", filefix.dispatch("capabilities", {}, ctx))
        filefix.dispatch("stage", {"paths": [str(src)], "op": "shrink"}, ctx)
        filefix.dispatch("stage", {"paths": [str(src)]}, ctx)
        staged = filefix.dispatch("staged", {}, ctx)
        self.assertEqual(staged, {"paths": [str(src)], "op": "shrink"})
        self.assertEqual(filefix.dispatch("staged", {}, ctx)["paths"], [str(src)])  # opened twice for one hand-off
        filefix._LAST["t"] = 0
        self.assertEqual(filefix.dispatch("staged", {}, ctx)["paths"], [])
        with self.assertRaises(PermissionError):
            filefix.dispatch("rename-preview", {"paths": [str(src)], "ai": True}, ctx)
        rows = filefix.dispatch("rename-preview", {"paths": [str(src)], "pattern": "Photo {n}"}, ctx)["rows"]
        self.assertEqual(rows[0]["name"], "Photo 1.jpg")
        rows[0]["name"] = "Edited.jpg"  # the panel lets you edit a suggestion before applying
        filefix.dispatch("rename-apply", {"rows": rows}, ctx)
        self.assertTrue((self.dir / "Edited.jpg").exists())
        self.assertEqual(filefix.dispatch("rename-undo", {}, ctx)["restored"], 1)
        job = filefix.dispatch("start", {"op": "shrink", "paths": [str(src)]}, ctx)
        self.assertIn(filefix.dispatch("job", {"id": job["id"]}, ctx)["state"], ("queued", "running", "done"))
        with self.assertRaises(LookupError):
            filefix.dispatch("nope", {}, ctx)

    def test_http_handler_errors(self):
        import io

        class H:
            def __init__(self, body):
                self.headers = {"Content-Length": str(len(body))}
                self.rfile = io.BytesIO(body)
                self.sent = None

            def _json(self, obj, code=200):
                self.sent = (code, obj)

        h = H(json.dumps({"paths": ["nope.jpg"]}).encode())
        filefix.handle(h, "/api/filefix/stage", {})
        self.assertEqual(h.sent[0], 400)
        h = H(b"[")
        filefix.handle(h, "/api/filefix/stage", {})
        self.assertEqual(h.sent[0], 400)
        h = H(b"{}")
        filefix.handle(h, "/api/filefix/capabilities", {})
        self.assertEqual(h.sent[0], 200)


if __name__ == "__main__":
    unittest.main()
