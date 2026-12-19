"""Exercise the Home, Settings and tool entry points in an isolated browser."""
import json
from pathlib import Path
import subprocess
import unittest

import test_capyplugins_ui as plugins_ui


class HubQualityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = plugins_ui.PluginsBrowserTests
        cls.runtime.setUpClass()

    def exercise(self, case):
        config = dict(self.runtime.config, web=str(plugins_ui.WEB), case=case)
        result = subprocess.run(
            [self.runtime.node, str(Path(__file__).with_name("hub_quality.cjs"))],
            input=json.dumps(config), env=self.runtime.env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_composer_attachments_recent_and_retries(self):
        self.exercise("home")

    def test_streaming_and_conversation_setting_receipts(self):
        self.exercise("conversation")

    def test_temporary_chat_and_conversation_branches(self):
        self.exercise("temporaryAndBranches")

    def test_lock_discards_private_chat_and_late_replies(self):
        self.exercise("chatLifecycle")

    def test_markdown_replies_stop_and_partial_failures_keep_sources(self):
        self.exercise("replies")

    def test_source_cards_open_the_moment_and_next_steps_act_on_the_answer(self):
        self.exercise("sourcesAndActions")

    def test_long_chat_keeps_composer_visible_and_respects_scroll_position(self):
        self.exercise("chatLayout")

    def test_screenshot_results_in_the_launcher(self):
        self.exercise("screenshots")

    def test_preference_save_races_and_responsive_power(self):
        self.exercise("settings")

    def test_macos_settings_load_without_windows_power_modes(self):
        self.exercise("macSettings")

    def test_navigation_and_tool_retry(self):
        self.exercise("tools")

    def test_queued_cancelled_failed_and_partial_image_jobs(self):
        self.exercise("jobs")

