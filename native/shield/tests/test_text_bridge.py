"""Qualification against the release DLL, synthetic input, and the original Python detectors."""
import itertools
import os
import json
from pathlib import Path
import random
import re
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app"))
import capyshield
import nativeshield
import shieldredaction as sr


def reference(text):
    spans = [(a, b) for a, b, _ in sr.redact.find(text)]
    spans.extend(sr._patterns(text))
    return sr._mask(text, spans)


def structured(text):
    rules = (("email", sr._EMAIL), ("private_key", sr._PEM), ("authorization", sr._AUTH),
             ("home_path", sr._HOME), ("quoted_secret", sr._QUOTED_SECRET))
    hits = []
    for kind, rx in rules:
        for match in rx.finditer(text):
            a, b = (match.start(2)-1, match.end(2)+1) if kind == "quoted_secret" else match.span()
            hits.append({"kind": kind, "start": a, "end": b})
    return hits


@unittest.skipUnless(sys.platform == "win32", "requires the Windows release DLL")
class TextBridgeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dll = Path(os.environ.get("CAPY_SHIELD_QUALIFICATION_DLL", ROOT / "native/target/release/capy_shield.dll"))
        self.enterContext(patch.object(nativeshield, "_DLL", dll))
        self.native = nativeshield.typed_text_redactor()
        self.assertIsNotNone(self.native, "build capy-shield --release and use the project's Unicode 14 Python")
        self.enterContext(patch("socket.socket", side_effect=AssertionError("unexpected socket")))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")))
        self.enterContext(patch.object(capyshield, "getenv", side_effect=AssertionError("unexpected credentials")))
        self.enterContext(patch.object(capyshield, "_connection", side_effect=AssertionError("unexpected transport")))

    def test_golden_spans_still_match_production_python(self):
        cases = json.loads(Path(__file__).with_name("text_spans.json").read_text(encoding="utf-8"))
        for v in cases:
            with self.subTest(case=v["case"]):
                hits = structured(v["text"])
                self.assertEqual(hits, v["hits"])
                spans = [(h["start"], h["end"]) for h in hits] + list(map(tuple, v["extra"]))
                self.assertEqual(sr._mask(v["text"], spans), v["result"])
                self.assertEqual(self.native(v["text"], v["extra"]), v["result"])

    def test_word_table_matches_every_python_non_ascii_codepoint(self):
        data = (ROOT / "native/shield/src/word_ranges.rs").read_text(encoding="ascii")
        actual = [(int(a, 16), int(b, 16)) for a, b in re.findall(r"\(0x([0-9a-f]+), 0x([0-9a-f]+)\)", data)]
        expected = []
        for word, group in itertools.groupby(range(128, 0x110000), key=lambda i: chr(i).isalnum()):
            if word:
                span = list(group)
                expected.append((span[0], span[-1]))
        self.assertEqual(actual, expected)

    def test_seeded_mixed_passages_and_overlaps(self):
        r = random.Random(0x51E1D)
        atoms = ["🪐", "👩🏽‍💻", "漢", "á", "e\u0301", "Ⅷ²", "\u05b0", "\U00011f02", "_",
                 " ", "\n", "\t", "\r\n", "\u00a0", ":", "'", '"', "[redacted]!?", "@", "x.y", "A"*74,
                 "a@x.y@q.z", "a+++@仮.test", "Basic", "BeArEr", "ſecret", "pwd", "api-key",
                 " PWD = 'two words'", " access_token: \"Bearer token123\"",
                 " Bearer\u3000ıKſ234", r"K:\Uſers\Éli\x", "/home/雪/🦦", "/Users/🍃",
                 "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----", "-----END EC PRIVATE KEY-----",
                 "4111 1111 1111 1111", " Full name:\nMaple\nFinch", "Address: 32 Amber Lane.",
                 "Email: tess at maple dot org.", "10.20.30.40", "Version 10.20.30.40",
                 "+1 (202) 555-0108", " https://public.example/page?q=sample ", "synthetic"]
        for n in range(1024):
            text = "".join(r.choices(atoms, k=r.randint(2, 26)))
            hits = structured(text)
            a = r.randrange(len(text))
            b = r.randrange(a, len(text) + 1)
            spans = [(h["start"], h["end"]) for h in hits] + [(a, b)]
            self.assertEqual(self.native(text, [(a, b)]), sr._mask(text, spans), f"structured case {n}")
            self.assertEqual(sr.sanitize_text(text), reference(text), f"integrated case {n}")

    def test_production_draft_runs_native_and_supplemental_rules_before_model(self):
        text = "🧭 Full name: Maple Finch. Reply to 聯絡@試.test; password='two words'. Version 1.2.3.4."
        expected = reference(text)
        model = Mock(return_value="[]")
        # Any use of the Python counterparts here would be a silent fallback.
        for key in ["_EMAIL", "_PEM", "_AUTH", "_HOME", "_QUOTED_SECRET"]:
            self.enterContext(patch.object(sr, key, Mock(finditer=Mock(side_effect=AssertionError(key)))))
        self.assertEqual(sr.sanitize_text(text), expected)
        result = sr.draft({"text": text, "smart": True}, {"unlocked": lambda: True, "local_llm": model})
        self.assertEqual((result["text"], result["count"], result["method"]),
                         (expected["text"], expected["count"], "rules+local-model"))
        self.assertNotIn("Maple Finch", model.call_args.args[0])
        self.assertNotIn("試.test", model.call_args.args[0])
        self.assertNotIn("two words", model.call_args.args[0])

    def test_complete_release_uses_no_python_detector_and_matches_project_corpus(self):
        self.assertIsNotNone(nativeshield.typed_text_redactor(complete=True))
        for module, name in [(sr, "_patterns"), (sr.redact, "find")]:
            self.enterContext(patch.object(module, name, side_effect=AssertionError("Python detector used")))
        cases = json.loads(Path(__file__).with_name("full_text_corpus.json").read_text(encoding="utf-8"))
        for case in cases:
            with self.subTest(case=case["case"]):
                self.assertEqual(sr.sanitize_text(case["text"]), case["expected"])

    def test_unstaged_legacy_and_different_unicode_keep_full_reference(self):
        text = "🪐: μ@lab.dev, Bearer xxxxxx; secret='two words'"
        expected = reference(text)
        with patch.object(nativeshield, "_DLL", self.root / "missing.dll"):
            self.assertIsNone(nativeshield.typed_text_redactor())
            self.assertEqual(sr.sanitize_text(text), expected)
        with patch.object(nativeshield, "_DLL", self.root / "legacy.dll"), patch.object(nativeshield, "_load", return_value=object()):
            self.assertIsNone(nativeshield.typed_text_redactor())
            self.assertEqual(sr.sanitize_text(text), expected)
        with patch.object(nativeshield.unicodedata, "unidata_version", "other"):
            self.assertIsNone(nativeshield.typed_text_redactor())
            self.assertEqual(sr.sanitize_text(text), expected)

    def test_native_review_cannot_grant_custom_send_or_override_image_veto(self):
        ctx = {"data": self.root, "unlocked": lambda: True, "grant_id": lambda: bytes(range(16)),
               "shield_status": lambda: {"healthy": True, "enabled": True},
               "shield_revision": lambda: "1"*32, "ocr_lines": Mock()}
        body = {"provider": "openai", "text": "🧭 Reply to user@lab.dev."}
        self.enterContext(patch.object(capyshield, "_store_preview", side_effect=AssertionError("created grant")))
        preview = capyshield.dispatch("custom-preview", body, ctx)
        self.assertIn("[redacted]", preview["body"])
        self.assertNotIn("user@", preview["body"])
        self.assertFalse(preview["send_allowed"])
        self.assertFalse(preview["confirmable"])
        self.assertIsNone(preview["token"])
        ctx["shield_status"] = lambda: {"healthy": True, "enabled": False}
        image = {"width": 32, "height": 32, "png_b64": "fixture", "verification": "unverified",
                 "notice": "Synthetic final scan unavailable.", "face_count": 0}
        with patch.object(sr, "prepare_image", return_value=image) as final_scan:
            veto = capyshield.dispatch("custom-preview", {**body, "image": "fixture"}, ctx)
        final_scan.assert_called_once()
        self.assertEqual(veto["image_verification"], "unverified")
        self.assertFalse(veto["send_allowed"])
        self.assertIsNone(veto["token"])
        with patch.object(nativeshield, "typed_text_redactor", return_value=Mock(side_effect=ValueError("scan failed"))):
            with self.assertRaisesRegex(ValueError, "scan failed"):
                capyshield.dispatch("custom-preview", body, ctx)
        with patch.object(nativeshield, "typed_text_redactor", side_effect=AssertionError("reached detector")):
            with self.assertRaises(ValueError):
                capyshield.dispatch("custom-preview", {**body, "text": "data:image/png;base64,AA"}, ctx)
            with self.assertRaises(PermissionError):
                capyshield.dispatch("custom-preview", body, {**ctx, "unlocked": lambda: False})


if __name__ == "__main__":
    unittest.main(verbosity=2)
