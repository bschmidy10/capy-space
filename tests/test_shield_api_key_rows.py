"""The empty-key exception only applies to a visibly separate version field."""
import base64
from functools import wraps
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import shieldocr
import shieldredaction


def row(y, tokens, x=12, gap=10):
    words = []
    for token in tokens:
        width = len(token) * 6
        words.append({"text": token, "x": x, "y": y, "w": width, "h": 12})
        x += width + gap
    return {"words": words, "text": " ".join(tokens)}


def card(value, turn):
    """A sideways fixture and independent glyph masks for the value and public field."""
    image = Image.new("RGB", (760, 260), "#192737")
    font = ImageFont.truetype("consola.ttf", 28)
    ink = "#e9eff5"
    draw = ImageDraw.Draw(image)
    draw.text((32, 12), "Build monitor", font=font, fill=ink)
    draw.text((32, 70), "api_key:", font=font, fill=ink)
    key_mask = Image.new("L", image.size)
    if value:
        draw.text((54, 125), value, font=font, fill=ink)
        ImageDraw.Draw(key_mask).text((54, 125), value, font=font, fill=255)
    version_mask = Image.new("L", image.size)
    for x, value_text in [(32, "version"), (224, "7.4.1.2")]:
        draw.text((x, 196), value_text, font=font, fill=ink)
        ImageDraw.Draw(version_mask).text((x, 196), value_text, font=font, fill=255)
    return tuple(im.transpose(turn) for im in (image, key_mask, version_mask))


def windows_ocr_test(check):
    """Keep real WinRT/COM objects out of the shared test runner's apartment."""
    if __name__ == "__main__":
        return unittest.skipUnless(sys.platform == "win32", "requires Windows OCR")(check)

    @wraps(check)
    @unittest.skipUnless(sys.platform == "win32", "requires Windows OCR")
    def isolated(self):
        name = f"{type(self).__name__}.{check.__name__}"
        with tempfile.TemporaryDirectory() as root:
            result = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), name],
                                    env={**os.environ, "MYRECALL_ROOT": root}, capture_output=True,
                                    timeout=90, text=True, errors="replace")
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
    return isolated


class ApiKeyRows(unittest.TestCase):
    def test_only_complete_separately_printed_aligned_field_is_public(self):
        examples = [
            (["version", "7.4.1.2"], 12, 10, True),
            (["Version:", "v2.0.11"], 13, 10, True),
            (["version"], 12, 10, False),
            (["version:7.4.1.2"], 12, 10, False),
            (["version", "7.4.1.2"], 12, 0, False),
            (["version", "7.4.1.2"], 42, 10, False),
            (["version", "7.4.1.2", "QX74"], 12, 10, False),
            (["version-key-R84Q"], 12, 10, False),
            (["Cedar", "-", "6YH92", "Z"], 12, 10, False),
        ]
        for heading in (["api_key", ":"], ["API", "key:"], ["API-KEY", "="]):
            for tokens, x, gap, public in examples:
                with self.subTest(heading=heading, tokens=tokens, x=x, gap=gap):
                    lines = shieldocr._mark_fields([row(10, heading), row(48, tokens, x, gap)])
                    self.assertFalse(any(w.get("shield_field") for w in lines[0]["words"]))
                    words = lines[1]["words"]
                    self.assertEqual(bool(words[0].get("shield_version_heading")), public)
                    self.assertEqual([bool(w.get("shield_field")) for w in words], [not public] * len(words))

    @windows_ocr_test
    def test_late_discovery_withholds_approval(self):
        import capyshield
        import myrecall

        image, _, _ = card("F8jTVn3Dy9QpL7cz42", Image.Transpose.ROTATE_90)
        raw = BytesIO()
        image.save(raw, "PNG")
        # Simulate one missed initial OCR pass. Perform the final scan normally.
        calls = iter((lambda *_: [], shieldocr.read))
        ctx = {"data": Path("synthetic"), "unlocked": lambda: True, "grant_id": lambda: b"fixture",
               "shield_status": lambda: {"enabled": False, "healthy": True}, "shield_revision": lambda: "v1",
               "ocr_lines": myrecall.ocr_lines, "local_llm": lambda _: "[]"}
        with patch.object(shieldocr, "read", side_effect=lambda *args: next(calls)(*args)), \
             patch("shieldfaces.detect_faces", return_value=[]), patch.object(capyshield, "_connection") as transport:
            preview = capyshield.dispatch("custom-preview", {"provider": "openai", "text": "Review",
                "image": base64.b64encode(raw.getvalue()).decode()}, ctx)
            self.assertEqual(preview["image_verification"], "unverified")
            self.assertIn("identifying detail", preview["image_notice"])
            self.assertEqual((preview["confirmable"], preview["send_allowed"], preview["token"]), (False, False, None))
            transport.assert_not_called()

    @windows_ocr_test
    def test_rotated_original_and_wrapped_key_pixels(self):
        import myrecall
        import numpy as np
        from shieldimage import inspect_pixels
        read = myrecall.ocr_lines
        model = lambda prompt: "[]"
        def final(raw):
            editor = inspect_pixels(raw, read)
            reviewed = shieldredaction.prepare_image(editor["png_b64"], read, local_llm=model)
            self.assertEqual(reviewed["verification"], "checked", reviewed["notice"])
            return Image.open(BytesIO(base64.b64decode(reviewed["png_b64"]))).convert("RGB")
        archived = ROOT / "qualification/shield_orientation/results"
        if not (archived / "original-screen-sideways-input.png").is_file():  # kept on the release machine, not in git
            self.skipTest("needs the archived screenshots in qualification/shield_orientation/results")
        with patch("shieldfaces.detect_faces", return_value=[]):
            final((archived / "original-screen-sideways-input.png").read_bytes())
            self.assertEqual(shieldredaction._verify_png(
                (archived / "original-screen-sideways-review.png").read_bytes(), read, model, None), "")
            # An ordinary opaque identifier exercises label-based detection: it
            # has no provider prefix or separators that a standalone rule needs.
            for turn in (Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_270):
                for secret in ("", "F8jTVn3Dy9QpL7cz42", "sk-proj-Fake09Shield47Local21Test83"):
                    with self.subTest(turn=turn, filled=bool(secret)):
                        original, key, version = card(secret, turn)
                        raw = BytesIO()
                        original.save(raw, "PNG")
                        residual = shieldredaction._verify_png(raw.getvalue(), read, model, None)
                        if secret:
                            self.assertIn("identifying detail", residual)
                        else:
                            self.assertEqual(residual, "")
                        result = np.asarray(final(raw.getvalue()))
                        public = np.asarray(version) > 0
                        self.assertTrue((result[public] == np.asarray(original)[public]).all())
                        if secret:
                            private = np.asarray(key) > 0
                            self.assertTrue(private.any())
                            self.assertTrue((result[private] == 0).all())
                        else:
                            self.assertTrue((result == np.asarray(original)).all())


if __name__ == "__main__":
    unittest.main()
