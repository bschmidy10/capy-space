"""Ask Capy's Today strip, past chats sidebar and window chip in offline Chromium (ask_capy_home.cjs)."""
import os
from pathlib import Path
import subprocess
import unittest

import browser_fixture

WEB = Path(__file__).resolve().parents[1] / "app" / "web"


class AskCapyHomeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = browser_fixture.BrowserFixture
        cls.runtime.setUpClass()

    def exercise(self, case):
        run = subprocess.run([self.runtime.node, str(Path(__file__).with_name("ask_capy_home.cjs")),
                              self.runtime.config["browser"], str(WEB), case, os.environ.get("CAPY_SHELL_PROOF_DIR", "")],
                             env=self.runtime.env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_public_search_globe_placement_permission_and_focus(self):
        self.exercise("globe")

    def test_search_meeting_prep_and_evidence(self):
        self.exercise("assist")

    def test_one_search_finds_saved_items_and_waits_for_unlock(self):
        self.exercise("search")

    def test_home_layout_pins_and_privacy(self):
        self.exercise("layout")

    def test_today_strip_lists_the_day_and_asks_about_the_window(self):
        self.exercise("today")

    def test_window_chip_goes_with_screen_questions_until_removed(self):
        self.exercise("chip")

    def test_temporary_chat_rejects_stale_window_suggestions(self):
        self.exercise("privacy")

    def test_reopening_refreshes_previews_and_lock_revokes_inflight_reads(self):
        self.exercise("resume")

    def test_repeated_navigation_cleans_up_and_searches_the_active_page(self):
        self.exercise("navigation")

    def test_past_chats_are_kept_searched_pinned_renamed_and_reopened(self):
        self.exercise("history")


if __name__ == "__main__":
    unittest.main()
