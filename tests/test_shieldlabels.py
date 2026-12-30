"""Labels for personal details: stable, reversible, and driven by your own names and Always hide list."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import shieldlabels
import shieldredaction as sr


def restore(out):
    return shieldlabels.LABEL.sub(lambda m: out["replaced"].get(m[0], m[0]), out["text"])


class LabelTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(shieldlabels, "_store", None))
        self.ctx = {"unlocked": lambda: True, "local_llm": Mock(return_value="[]"),
                    "known_names": lambda: ["Dana Lee", "Will Ortiz", "Al"]}

    def test_one_person_keeps_one_label_and_the_text_can_be_restored(self):
        text = "Dana Lee will call. Dana's file is dana_lee-notes.pdf; Will will reply to d@example.com, not Alan."
        out = sr.prepare_text(text, self.ctx)
        self.assertEqual(out["text"], "[NAME_1] will call. [NAME_1]'s file is [NAME_1]-notes.pdf; "
                                      "[NAME_2] will reply to [EMAIL_1], not Alan.")
        self.assertTrue(out["checked"])
        text = "Card 4111 1111 1111 1111, password: hunter22 and 12 Elm Road?"
        self.assertEqual(restore(sr.prepare_text(text, self.ctx)), text)

    def test_labels_already_in_the_text_are_kept_and_never_reused(self):
        out = sr.prepare_text("Ask [NAME_3] or a@example.com. password: [PASSWORD_1]", self.ctx)
        self.assertEqual(out["text"], "Ask [NAME_3] or [EMAIL_4]. password: [PASSWORD_1]")
        self.assertEqual(out["replaced"], {"[EMAIL_4]": "a@example.com"})

    def test_model_phrases_match_despite_case_but_never_inside_a_word(self):
        self.ctx["local_llm"].return_value = '["ann"]'
        out = sr.prepare_text("Ann planned the annual party.", self.ctx)
        self.assertEqual(out["text"], "[PRIVATE_1] planned the annual party.")
        self.assertTrue(out["checked"])

    def test_checked_text_is_not_sent_through_the_model_twice(self):
        first = sr.prepare_text("Reviewed once: b@example.com", self.ctx)
        self.assertTrue(sr.prepare_text(first["text"], self.ctx)["checked"])
        self.ctx["local_llm"].assert_called_once()
        self.assertFalse(sr.prepare_text("Rules only", self.ctx, smart=False)["checked"])


class AlwaysHideTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(shieldlabels, "_store", None))
        shieldlabels.configure(self.data, lambda b: b[::-1], lambda b: b[::-1])
        self.ctx = {"unlocked": lambda: True, "local_llm": Mock(return_value="[]")}

    def test_saved_encrypted_and_hidden_in_any_spelling(self):
        self.assertEqual(shieldlabels.always_hide(), [])
        self.assertEqual(shieldlabels.save_always_hide(["Project Heron", "", "project  heron", "Acme"]),
                         ["Project Heron", "Acme"])
        self.assertNotIn(b"Acme", next(self.data.iterdir()).read_bytes())
        out = sr.prepare_text("ACME's project-heron deck. Acmex is fine.", self.ctx)
        self.assertEqual(out["text"], "[PRIVATE_1]'s [PRIVATE_2] deck. Acmex is fine.")

    def test_an_unreadable_list_stops_preparation(self):
        shieldlabels.save_always_hide(["Acme"])
        next(self.data.iterdir()).write_bytes(b"damaged")
        with self.assertRaisesRegex(ValueError, "Always hide"):
            sr.prepare_text("Anything", self.ctx)

    def test_rejects_unusable_lists(self):
        for bad in ("Acme", [1], ["x"], ["y" * 101], [f"term {n}" for n in range(101)]):
            with self.subTest(bad=str(bad)[:20]), self.assertRaises(ValueError):
                shieldlabels.save_always_hide(bad)


if __name__ == "__main__":
    unittest.main()
