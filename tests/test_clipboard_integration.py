"""Clipboard shortcut ownership and skip-once behavior, using synthetic Windows events."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import myrecall as mr


@unittest.skipUnless(sys.platform == "win32", "Windows clipboard listener and global hotkeys; test_mac_shortcuts.py covers the Mac")
class ClipboardIntegration(unittest.TestCase):
    def test_duplicate_notifications_cannot_store_the_skipped_copy(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(mr, "STATE_PATH", Path(folder) / "state.json"):
            state = mr.State()
        with patch.object(mr.ctypes.windll.user32, "GetClipboardSequenceNumber", return_value=100) as sequence:
            self.assertFalse(state.ignore_clipboard_notification())
            state.skip_next_clip()
            self.assertTrue(state.ignore_clipboard_notification())  # old notification queued before the click
            sequence.return_value = 101
            with ThreadPoolExecutor(2) as workers:
                self.assertTrue(all(workers.map(lambda _: state.ignore_clipboard_notification(), range(4))))
            sequence.return_value = 102
            self.assertFalse(state.ignore_clipboard_notification())

    def test_picker_can_be_remapped_or_disabled_independently(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config_file = root / "config.json"
            config_file.write_text('{"clicktodo": false}', encoding="utf-8")
            cfg = {**mr.DEFAULT_CONFIG, "clicktodo": False}
            with patch.object(mr, "DATA", root), patch.object(mr, "CONFIG_PATH", config_file), \
                    patch.object(mr, "start_helper") as start, patch.object(mr.time, "sleep"):
                self.assertTrue(mr.helper_enabled("clippicker", cfg))
                for value in ("ctrl+shift+j", "off"):
                    mr.save_prefs(cfg, {"clipboard_hotkey": value})
                    start.assert_called_once_with("clippicker", cfg)
                    start.reset_mock()
                    self.assertEqual(json.loads(config_file.read_text())["clipboard_hotkey"], value)
                self.assertFalse(mr.helper_enabled("clippicker", cfg))

    def test_hotkey_conflict_matches_the_current_binding(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(mr, "DATA", Path(folder)):
            (Path(folder) / "clipboard-hotkey.json").write_text('{"failed":"ctrl+shift+c"}', encoding="utf-8")
            self.assertEqual(mr.hotkey_report({"clipboard_hotkey":"ctrl+shift+c"})["failed"], ["ctrl+shift+c"])
            self.assertEqual(mr.hotkey_report({"clipboard_hotkey":"off"})["failed"], [])
            self.assertEqual(mr.hotkey_report({"clipboard_hotkey":"ctrl+shift+j"})["failed"], [])

