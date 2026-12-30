"""Offline source-span regressions. The holdouts below are independent of the original qualification set."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT)]
import shieldredaction as sr
from qualification.shield_e2e_fresh.fixtures import text_cases


def expected(text, private):
    for value in private:
        if text.count(value) != 1:
            raise AssertionError("Fixture annotations must be unique")
        text = text.replace(value, "[redacted]")
    return text


class OriginalQualification(unittest.TestCase):
    def test_original_linebreak_and_dictation(self):
        # The private project in the dictation fixture is outside the deterministic contact rules.
        for name, text, labels in text_cases():
            if name in ("linebreak", "dictation"):
                private = [value for kind, value, _, _, _ in labels if kind in ("name", "address", "obfuscated email")]
                with self.subTest(case=name):
                    self.assertEqual(sr.sanitize_text(text)["text"], expected(text, private))

    def test_original_public_annotations_and_internal_ip(self):
        for name, text, labels in text_cases():
            output = sr.sanitize_text(text)["text"]
            for _, value, public, _, _ in labels:
                if public:
                    with self.subTest(case=name, public=value):
                        self.assertIn(value, output)
            if name == "devlog":
                self.assertNotIn("10.61.3.28", output)


# Expected masks use exact source substrings. Comparing the complete output checks
# that labels, public text, spacing and punctuation elsewhere survive unchanged.
HOLDOUTS = (
    ("Full name:\r\nÉlodie\r\nO’Dell-Snow; Mailing address: 517 Cedar Ridge\r\nRoad, Suite 8B. Keep Import Settings.",
     ("Élodie\r\nO’Dell-Snow", "517 Cedar Ridge\r\nRoad, Suite 8B")),
    ("Recipient: Meera de\nSilva\nStreet address:\n102 North Glass\nLane\nApt 7\nPort Linden, OR 97000\n"
     "Volunteer shift begins at 08:30.", ("Meera de\nSilva", "102 North Glass\nLane\nApt 7\nPort Linden, OR 97000")),
    ("Attention: Oren Lake.\nShe lives at 92 Wisteria\nCircle. Print Page 2.",
     ("Oren Lake", "92 Wisteria\nCircle")),
    ("Reply to otto underscore grain at lab hyphen forge dot co dot uk. Use HTTP 304.",
     ("otto underscore grain at lab hyphen forge dot co dot uk",)),
    ("Email: sena at iris dot org, after 13:10; backup e-mail is lio.plus at sign leaf dot dev.",
     ("sena at iris dot org", "lio.plus at sign leaf dot dev")),
    ("Contact: tess plus noon at ops dot\nmeridian dot test. Keep the review title.",
     ("tess plus noon at ops dot\nmeridian dot test",)),
    ("Email me at jia dot li at inland dot com. Retry at 09:00.",
     ("jia dot li at inland dot com",)),
    ("Contact: Inez J.\nMerrow. Her street address is 68 Driftwood\nCourt NW. Unit tests pass.",
     ("Inez J.\nMerrow", "68 Driftwood\nCourt NW")),
    ("For delivery, reply to cora at maple dot solutions. Name: Jude Frost: pickup tomorrow.",
     ("cora at maple dot solutions", "Jude Frost")),
)


class IndependentHoldouts(unittest.TestCase):
    def test_exact_source_spans_and_repeat_scan(self):
        for text, private in HOLDOUTS:
            with self.subTest(text=text):
                out = sr.sanitize_text(text)
                self.assertEqual(out, {"text": expected(text, private), "count": len(private)})
                self.assertEqual(sr.sanitize_text(out["text"]), {"text": out["text"], "count": 0})

    def test_model_unavailable_or_invalid_keeps_the_rule_masks(self):
        text, private = HOLDOUTS[0]
        mail_text, mail_private = HOLDOUTS[3]
        text += "\n" + mail_text
        private += mail_private
        for model in (Mock(side_effect=RuntimeError("fixture failure")), Mock(return_value="invalid JSON"),
                      Mock(side_effect=PermissionError("fixture model unavailable"))):
            out = sr.draft({"text": text}, {"unlocked": lambda: True, "local_llm": model})
            self.assertEqual(out["method"], "rules")
            self.assertTrue(out["notice"])
            for label, value in out["replaced"].items():
                self.assertIn(value, private)
                out["text"] = out["text"].replace(label, "[redacted]")
            self.assertEqual(out["text"], expected(text, private))
            for part in private:
                self.assertNotIn(part.split()[0], model.call_args.args[0])

    def test_public_prose_technical_terms_and_versions_survive(self):
        public = (
            "Please look at example dot org. Meet at noon. Use the dot product.",
            "File name: Linear Search. Template name: Spring Garden.",
            "Recipient: Forecast\nRelease Notes: weekly forecast. Address: the audience.",
            "Record build 11.23.7.9, release 2.3.4.5, version: 10.4.3.2, and v1.2.3.4.",
            "Version number is 8.3.4.1. Find Python 3.12 at docs.python.org.",
            "Public notes: the country road is open. Run 24 tests. Keep size 1024 bytes.",
            "Use https://docs.python.org/3/library/json.html and explain binary search.",
        )
        for text in public:
            with self.subTest(text=text):
                self.assertEqual(sr.sanitize_text(text), {"text": text, "count": 0})

    def test_version_exception_is_local_to_the_number_it_labels(self):
        text = "Version 10.2.3.4, server 10.2.3.4. Release 1.4.7.8; IP: 192.168.4.8."
        self.assertEqual(sr.sanitize_text(text)["text"], "Version 10.2.3.4, server [redacted]. Release 1.4.7.8; IP: [redacted].")

    def test_unit_tests_on_the_next_line_are_public(self):
        text = "Address: 13 Blue Road\nUnit tests run on release 9.1.1.3."
        self.assertEqual(sr.sanitize_text(text)["text"], expected(text, ("13 Blue Road",)))


if __name__ == "__main__":
    unittest.main()

