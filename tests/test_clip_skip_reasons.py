"""A copy from a window that merely mentions Capy Space is saved; a skipped copy says why, without naming the app."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import myrecall as mr  # noqa: E402

CFG = {"exclude_processes": ["Vault"], "exclude_title_keywords": ["Secret"], "exclude_private": False}


class ClipSkipTests(unittest.TestCase):
    def test_title_mentioning_capy_is_skipped_for_capture_only(self):
        fg = {"app": "Google Chrome", "title": "bschmidy10/capy-space: Capy Space – GitHub"}
        self.assertIsNone(mr.excluded(CFG, dict(fg), clip=True))
        self.assertIsNotNone(mr.excluded(CFG, dict(fg)))
        self.assertIsNotNone(mr.excluded(CFG, {"app": "Capy Space", "title": "Clipboard"}, clip=True))
        # The person's own keywords and apps still apply to copies.
        self.assertIsNotNone(mr.excluded(CFG, {"app": "Notes", "title": "Secret plans"}, clip=True))
        self.assertIsNotNone(mr.excluded(CFG, {"app": "Vault", "title": "x"}, clip=True))

    def test_descriptions_never_name_the_app(self):
        for why in ("excluded app Vault", "excluded title keyword 'Secret'", "private browsing window",
                    "can't confirm Google Chrome isn't a private window", "excluded website example.com", "other"):
            text = mr.clip_skip_description(why)
            self.assertTrue(text.startswith("The last copy"), why)
            for name in ("Vault", "Secret", "Chrome", "example.com"):
                self.assertNotIn(name, text)

    def test_status_reports_the_remembered_reason(self):
        state = SimpleNamespace(clipboard_watcher=SimpleNamespace(listening=True, skipped="ignored copy"),
                                get=lambda key, default=None: default,
                                clip_skip_detail="The last copy came from a private browsing window, so it wasn’t saved.")
        status = mr.clip_capture_status({"clipboard_history": True}, state)
        self.assertIn("private browsing", status["reason"])


if __name__ == "__main__":
    unittest.main()
