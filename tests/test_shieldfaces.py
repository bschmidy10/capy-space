"""Offline checks. Run venv/Scripts/python.exe -B tests/test_shieldfaces.py."""
from importlib import metadata
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import shieldfaces as faces


def reply(*rects):
    return struct.pack("<H", len(rects)) + b"".join(struct.pack("<4H", *box) for box in rects)


class MappingTests(unittest.TestCase):
    def test_all_exif_orientations_with_asymmetric_marker(self):
        # Expected upright bounds of the same marker, calculated from its pixel edges.
        upright_boxes = [(2, 3, 7, 11), (24, 3, 29, 11), (24, 12, 29, 20), (2, 12, 7, 20),
                         (3, 2, 11, 7), (12, 2, 20, 7), (12, 24, 20, 29), (3, 24, 11, 29)]
        for orientation, expected in enumerate(upright_boxes, 1):
            with self.subTest(orientation=orientation), Image.new("RGB", (31, 23)) as pixels:
                pixels.paste("red", (2, 3, 7, 11))
                pixels.getexif()[274] = orientation
                pixels.getexif()[270] = "private synthetic caption"

                def detect_marker(packet):
                    size = struct.unpack_from("<2H", packet)
                    self.assertEqual(size, (23, 31) if orientation >= 5 else (31, 23))
                    self.assertEqual(len(packet), 4 + 31 * 23)
                    with Image.frombytes("L", size, packet[4:]) as gray:
                        self.assertEqual(gray.getextrema(), (0, 76))
                        self.assertEqual(gray.getbbox(), expected)
                    x, y, right, bottom = expected
                    return reply((x, y, right - x, bottom - y))

                with patch.object(faces, "_exchange", side_effect=detect_marker):
                    self.assertEqual(faces.detect_faces(pixels), [(2, 3, 7, 11)])
                self.assertEqual((pixels.size, pixels.getexif()[274]), ((31, 23), orientation))
                self.assertEqual(pixels.getpixel((2, 3)), (255, 0, 0))

    def test_odd_downscale_independent_axes_outer_rounding_and_edge(self):
        def detect(packet):
            self.assertEqual(struct.unpack_from("<2H", packet), (1280, 531))
            self.assertEqual(len(packet), 4 + 1280 * 531)
            return reply((1, 1, 1, 1), (1277, 527, 3, 4), (0, 0, 1280, 531))

        with Image.new("RGB", (3001, 1245)) as pixels, patch.object(faces, "_exchange", side_effect=detect):
            self.assertEqual(faces.detect_faces(pixels),
                             [(2, 2, 5, 5), (2993, 1235, 3001, 1245), (0, 0, 3001, 1245)])

    def test_rotated_downscale_uses_the_final_server_raster(self):
        # 2048 x 1024 -> 1280 x 640 -> upright 640 x 1280. Touch two borders.
        def detect(packet):
            self.assertEqual(struct.unpack_from("<2H", packet), (640, 1280))
            return reply((0, 1277, 3, 3))

        with Image.new("RGB", (2048, 1024)) as pixels, patch.object(faces, "_exchange", side_effect=detect):
            pixels.getexif()[274] = 6
            self.assertEqual(faces.detect_faces(pixels), [(2043, 1019, 2048, 1024)])

    def test_thin_image_clips_partial_hits_and_discards_only_padding(self):
        def detect(packet):
            self.assertEqual(struct.unpack_from("<2H", packet), (4, 1280))
            return reply((0, 0, 4, 2), (1, 10, 2, 2))

        with Image.new("RGB", (4096, 1)) as pixels, patch.object(faces, "_exchange", side_effect=detect):
            pixels.getexif()[274] = 6
            self.assertEqual(faces.detect_faces(pixels), [(0, 0, 7, 1)])

    def test_bad_input_rejected_before_launch(self):
        with patch.object(faces, "_exchange") as launch:
            for mode, size in [("L", (20, 20)), ("RGB", (0, 1)), ("RGB", (4097, 1)),
                               ("RGB", (2049, 2048))]:
                with self.subTest(mode=mode, size=size), Image.new(mode, size) as pixels:
                    with self.assertRaises(faces.FaceDetectionUnavailable):
                        faces.detect_faces(pixels)
            launch.assert_not_called()

    def test_rejects_missing_extra_partial_or_invalid_boxes_as_one_failure(self):
        cases = [b"", b"\0", reply() + b"x", struct.pack("<H", 1), reply((2, 3, 0, 2)),
                 reply((1, 1, 2, 2), (9, 0, 2, 1)), reply((0, 7, 1, 2)),
                 struct.pack("<H", 1025) + b"\0" * (8 * 1025)]
        with Image.new("RGB", (10, 8)) as pixels:
            for bad in cases:
                with self.subTest(length=len(bad)), patch.object(faces, "_exchange", return_value=bad):
                    with self.assertRaises(faces.FaceDetectionUnavailable):
                        faces.detect_faces(pixels)

    def test_launch_failure_is_safe_and_distinct_from_no_faces(self):
        with Image.new("RGB", (32, 16)) as pixels:
            with patch.object(faces, "_exchange", return_value=reply()):
                self.assertEqual(faces.detect_faces(pixels), [])
            with patch.object(faces, "_exchange", side_effect=OSError("private input path")):
                with self.assertRaises(faces.FaceDetectionUnavailable) as caught:
                    faces.detect_faces(pixels)
            self.assertIn("review faces manually", str(caught.exception))
            self.assertNotIn("private", str(caught.exception))
            self.assertIsNone(caught.exception.__context__)


@unittest.skipUnless(os.name == "nt", "requires Windows")
class WindowsTests(unittest.TestCase):
    def test_real_blank(self):
        for size in [(321, 197), (4096, 1), (1, 4096)]:
            with self.subTest(size=size), Image.new("RGB", size, "white") as pixels:
                self.assertEqual(faces.detect_faces(pixels), [])

    def test_real_helper_rejects_invalid_dimensions_truncation_and_trailing_input(self):
        for packet in [struct.pack("<2H", 1281, 1), struct.pack("<2H", 2, 2) + b"x",
                       struct.pack("<2H", 1, 1) + b"xx"]:
            with self.subTest(length=len(packet)), self.assertRaises(ValueError):
                faces._exchange(packet)

    def test_timeout_kills_and_reaps_child_even_when_input_pipe_is_full(self):
        command = [sys.executable, "-I", "-B", "-c", "import time; time.sleep(30)"]
        popen = subprocess.Popen
        children = []

        def launch(*args, **kwargs):
            child = popen(*args, **kwargs)
            children.append(child)
            self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
            return child

        with Image.new("RGB", (1024, 1024)) as pixels, patch.object(faces, "_command", return_value=command), \
                patch.object(faces, "_TIMEOUT", 0.3), patch.object(subprocess, "Popen", side_effect=launch):
            start = time.monotonic()
            with self.assertRaises(faces.FaceDetectionUnavailable):
                faces.detect_faces(pixels)
            self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)
        self.assertNotEqual(children[0].returncode, 0)
        self.assertTrue(children[0].stdin.closed and children[0].stdout.closed)

    def test_real_bundled_public_portrait_if_installed(self):
        # Only open a known, locally installed package fixture. Some dataset loader
        # functions download missing files, so never call them or scan user images.
        candidates = [("scikit-image", "skimage/data/astronaut.png", (224, 115)),
                      ("matplotlib", "matplotlib/mpl-data/sample_data/grace_hopper.jpg", (260, 185))]
        for package, name, center in candidates:
            try:
                dist = metadata.distribution(package)
            except metadata.PackageNotFoundError:
                continue
            if name not in {str(f).replace("\\", "/") for f in dist.files or ()}:
                continue
            path = dist.locate_file(name)
            if path.is_file():
                with Image.open(path) as source, source.convert("RGB") as pixels:
                    boxes = faces.detect_faces(pixels)
                    x, y = center
                    self.assertTrue(any(l <= x < r and t <= y < b for l, t, r, b in boxes),
                                    "Expected a face box over the known portrait")
                return
        self.skipTest("No identified public portrait fixture in installed packages")


if __name__ == "__main__":
    unittest.main(verbosity=2)
