"""Screen text on a Mac: a failed read is tried again, and a stuck process hands the image to a new one."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import platform_macos as mac

LINES = [{"text": "Hello", "words": []}]


class Recovery(unittest.TestCase):
    def setUp(self):
        self.ocr, self.image, self.now = mac.VisionOcr(), Image.new("RGB", (40, 20)), 1000.0
        self.enterContext(patch.object(mac.time, "monotonic", lambda: self.now))
        self.enterContext(patch.object(mac.log, "warning"))

    def run_with(self, here, apart=None):
        with patch.object(mac, "read_text", side_effect=here) as read, \
                patch.object(mac, "_read_text_apart", side_effect=apart or AssertionError("new process")) as new:
            try:
                return self.ocr.lines(self.image), read, new
            except OSError as e:
                return e, read, new

    def test_a_single_failure_is_tried_again_on_the_cpu(self):
        lines, read, _ = self.run_with([OSError("e5rt"), LINES])
        self.assertEqual(LINES, lines)
        self.assertEqual([False, True], [c.kwargs["cpu"] for c in read.call_args_list])
        self.assertEqual((40, 20), read.call_args.args[1:])

    def test_a_stuck_process_uses_a_new_one_for_a_while(self):
        lines, read, new = self.run_with(OSError("e5rt"), [LINES])
        self.assertEqual((LINES, 2, 1), (lines, read.call_count, new.call_count))
        self.now += mac._APART_FOR - 1
        lines, read, new = self.run_with([], [LINES])
        self.assertEqual((LINES, 0, 1), (lines, read.call_count, new.call_count))
        self.now += 2
        lines, read, new = self.run_with([LINES])
        self.assertEqual((LINES, 1, 0), (lines, read.call_count, new.call_count))

    def test_a_failure_everywhere_is_reported_and_tried_in_full_next_time(self):
        error, _, _ = self.run_with(OSError("e5rt"), OSError("new process too"))
        self.assertIsInstance(error, OSError)
        self.assertEqual(LINES, self.run_with([LINES])[0])

    def test_the_new_process_gets_the_image_on_stdin_only(self):
        done = SimpleNamespace(returncode=0, stdout=json.dumps(LINES).encode(), stderr=b"")
        with patch.object(subprocess, "run", return_value=done) as run:
            self.assertEqual(LINES, mac._read_text_apart(b"tiff", 40, 20))
        self.assertEqual(b"tiff", run.call_args.kwargs["input"])
        self.assertEqual(["40", "20"], run.call_args.args[0][-2:])
        with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout=b"", stderr=b"no")):
            self.assertRaises(OSError, mac._read_text_apart, b"tiff", 40, 20)


if __name__ == "__main__":
    unittest.main()
