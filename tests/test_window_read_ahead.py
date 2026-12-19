"""Opening Capy reads the window underneath ahead of the question: once, in memory, for that window and unlock only."""
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import screenctx  # noqa: E402

ALLOW = lambda *_args, **_kwargs: None  # noqa: E731 - nothing is excluded
WINDOW = {"app": "Preview", "title": "Fixture.pdf", "hwnd": 17, "pid": 31}


class WindowReadAhead(unittest.TestCase):
    def setUp(self):
        screenctx.clear_prefetch()
        self.addCleanup(screenctx.clear_prefetch)
        self.reads = 0

    def ocr(self, _img):
        self.reads += 1
        return [{"text": f"Line read {self.reads}", "words": []}]

    def prefetch(self, cfg=None, grant=b"g", **kw):
        started = screenctx.prefetch({} if cfg is None else cfg, self.ocr, ALLOW, grant=grant, **kw)
        if started:
            screenctx._prefetch["done"].wait(5)
        return started

    def patched(self, window=WINDOW):
        return (patch.object(screenctx, "_window_for_use", return_value=window),
                patch.object(screenctx, "window_image", return_value=Image.new("RGB", (70, 80), "white")))

    def test_answer_uses_the_read_once(self):
        a, b = self.patched()
        with a, b as capture:
            self.assertTrue(self.prefetch())
            source = screenctx.source_preview({}, ALLOW, grant=b"g")["source"]
            first = screenctx.context("Summarize it", {}, self.ocr, ALLOW, source=source, grant=b"g")
            self.assertEqual((first["text"], first["read_ahead"]), ("Line read 1", True))
            self.assertEqual(capture.call_count, 1)
            source = screenctx.source_preview({}, ALLOW, grant=b"g")["source"]
            second = screenctx.context("Summarize it", {}, self.ocr, ALLOW, source=source, grant=b"g")
        self.assertEqual((second["text"], second["read_ahead"]), ("Line read 2", False))  # used up: read again

    def test_another_window_or_unlock_reads_again(self):
        a, b = self.patched()
        with a, b:
            self.prefetch(grant=b"old")
            result = screenctx.context("Summarize it", {}, self.ocr, ALLOW, grant=b"new")
        self.assertFalse(result["read_ahead"])
        a, b = self.patched()
        with a, b:
            self.prefetch()
        a, b = self.patched({**WINDOW, "title": "Other.pdf"})
        with a, b:
            self.assertFalse(screenctx.context("Summarize it", {}, self.ocr, ALLOW, grant=b"g")["read_ahead"])

    def test_lock_and_age_drop_the_read(self):
        a, b = self.patched()
        with a, b:
            self.prefetch()
            screenctx.revoke_sources()
            self.assertFalse(screenctx.context("Summarize it", {}, self.ocr, ALLOW, grant=b"g")["read_ahead"])
            screenctx.clear_prefetch()
            self.prefetch()
            screenctx._prefetch["at"] = time.monotonic() - screenctx.PREFETCH_AGE - 1
            self.assertFalse(screenctx.context("Summarize it", {}, self.ocr, ALLOW, grant=b"g")["read_ahead"])

    def test_nothing_is_read_when_off_private_or_locked(self):
        a, b = self.patched()
        with a, b as capture:
            self.assertFalse(screenctx.prefetch({"screen_aware": False}, self.ocr, ALLOW, grant=b"g"))
            self.assertFalse(screenctx.prefetch({"config_recovery_required": True}, self.ocr, ALLOW, grant=b"g"))
            self.assertFalse(screenctx.prefetch({}, self.ocr, lambda *_a, **_k: "private", grant=b"g"))
            self.assertFalse(screenctx.prefetch({}, self.ocr, ALLOW, grant=b"g", authorized=lambda: False))
        capture.assert_not_called()
        with patch.object(screenctx, "_window_for_use", return_value=None):
            self.assertFalse(screenctx.prefetch({}, self.ocr, ALLOW, grant=b"g"))

    def test_a_second_open_does_not_read_twice(self):
        a, b = self.patched()
        with a, b as capture:
            self.assertTrue(self.prefetch())
            self.assertFalse(self.prefetch())
        self.assertEqual(capture.call_count, 1)

    def test_secrets_are_redacted_before_the_read_is_kept(self):
        words = [{"text": "password:", "x": 2, "y": 5, "w": 25, "h": 12},
                 {"text": "fixture-secret", "x": 30, "y": 5, "w": 45, "h": 12}]
        a, b = self.patched()
        with a, b:
            screenctx.prefetch({}, lambda _img: [{"text": "password: fixture-secret", "words": words}], ALLOW, grant=b"g")
            screenctx._prefetch["done"].wait(5)
            self.assertNotIn("fixture-secret", screenctx._prefetch["result"][1])
            result = screenctx.context("Summarize it", {}, self.ocr, ALLOW, grant=b"g")
        self.assertTrue(result["read_ahead"])
        self.assertIn("[redacted password]", result["text"])


if __name__ == "__main__":
    unittest.main()
