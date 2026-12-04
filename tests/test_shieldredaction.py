"""Privacy review of synthetic text and final outbound pixels, without a provider."""
import base64
from io import BytesIO
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

from PIL import Image, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import shieldredaction as sr


class RedactionTests(unittest.TestCase):
    def test_text_deterministic_and_idempotent(self):
        question = ('Why did the upload to https://files.example.invalid/a?key=abcd fail?\n'
                    'Reply to x@example.invalid or +1 (202) 555-0180. The password="spaced synthetic secret". '
                    'Check 192.168.1.140 or C:\\Users\\Synthetic\\Logs. Do we need a retry?')
        result = sr.sanitize_text(question)
        self.assertGreaterEqual(result["count"], 6)
        for secret in ("example.invalid", "0180", "spaced", "192.168", "Synthetic"):
            self.assertNotIn(secret, result["text"])
        self.assertIn("Do we need a retry?", result["text"])
        self.assertEqual(sr.sanitize_text(result["text"])["text"], result["text"])

    def test_public_reference_path_survives_without_signed_url_parameters(self):
        result = sr.sanitize_text("Compare https://docs.python.org/3/library/json.html?user=mira with https://intra.local/mira.")
        self.assertIn("https://docs.python.org/3/library/json.html", result["text"])
        self.assertNotIn("mira", result["text"])
        self.assertNotIn("intra.local", result["text"])

    def test_model_can_only_remove_grounded_spans(self):
        ctx = {"unlocked": lambda: True, "local_llm": Mock(return_value='["Avery Finch","Juniper"]')}
        result = sr.draft({"text": "Should Avery Finch invoice Juniper? Contact a@example.invalid."}, ctx)
        self.assertEqual(result["method"], "rules+local-model")
        self.assertEqual(result["text"], "Should [redacted] invoice [redacted]? Contact [redacted].")
        self.assertNotIn("example.invalid", ctx["local_llm"].call_args.args[0])
        ctx["local_llm"].return_value = '["utterly invented instructions"]'
        rejected = sr.draft({"text": "Help a@example.invalid"}, ctx)
        self.assertTrue(rejected["notice"])
        self.assertEqual(rejected["text"], "Help [redacted]")

    def test_quick_scan_and_lock(self):
        ctx = {"unlocked": lambda: True, "local_llm": Mock()}
        self.assertEqual(sr.draft({"text": "How does this work?", "smart": False}, ctx)["method"], "rules")
        ctx["local_llm"].assert_not_called()
        for bad in ("bad\u202etext", "data:image/png;base64,AAAA", "x"*12001):
            with self.assertRaises(ValueError):
                sr.sanitize_text(bad)
        unlocked = [True]
        ctx = {"unlocked": lambda: unlocked[0], "local_llm": lambda _: unlocked.clear() or unlocked.append(False) or "[]"}
        with self.assertRaises(PermissionError):
            sr.draft({"text":"Question?"}, ctx)

    @staticmethod
    def data():
        f = BytesIO()
        tags = PngImagePlugin.PngInfo()
        tags.add_text("Comment", "hidden-original-metadata")
        im = Image.new("RGBA", (320, 100), (150, 100, 200, 255))
        im.putpixel((310, 99), (200, 1, 1, 0))
        im.save(f, "PNG", pnginfo=tags)
        return base64.b64encode(f.getvalue()).decode()

    def test_visible_payload_contains_only_flattened_masked_pixels(self):
        lines = [{"words":[{"text":"Avery","x":12,"y":20,"w":22,"h":12}]},
                 {"words":[{"text":"Finch","x":12,"y":39,"w":22,"h":12},
                           {"text":"x@example.invalid","x":44,"y":42,"w":80,"h":12}]}]
        faces = types.SimpleNamespace(detect_faces=lambda _: [(210, 40, 225, 65)])
        with patch.dict(sys.modules, {"shieldfaces": faces}):
            result = sr.prepare_image(self.data(), lambda _: lines, local_llm=lambda _: '["Avery Finch"]', unlocked=lambda: True)
        raw = base64.b64decode(result["png_b64"])
        self.assertNotIn(b"hidden-original-metadata", raw)
        with Image.open(BytesIO(raw)) as p:
            self.assertEqual(p.mode, "RGB")
            self.assertEqual(p.info, {})
            for point in ((18,24),(19,43),(58,47),(215,50)):
                self.assertEqual(p.getpixel(point), (0,0,0))
            self.assertEqual(p.getpixel((310,99)), (255,255,255))
            self.assertEqual(p.getpixel((150,29)), (150,100,200))
        self.assertEqual(result["face_count"], 1)

    def test_scan_failures_and_invalid_images(self):
        faces = types.SimpleNamespace(detect_faces=Mock(side_effect=RuntimeError()))
        with patch.dict(sys.modules, {"shieldfaces": faces}):
            self.assertIn("unavailable", sr.prepare_image(self.data(), lambda _: [])["notice"])
            result = sr.prepare_image(self.data(), Mock(side_effect=RuntimeError()))
            self.assertEqual(result["verification"], "unverified")
            self.assertIn("unavailable", result["notice"])
        for bad in ("https://example.invalid/picture", self.data()[:-2], base64.b64encode(b"not PNG").decode()):
            with self.assertRaises(ValueError):
                sr.prepare_image(bad, lambda _: [])
