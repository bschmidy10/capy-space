"""Settings saves the Mac app's global shortcuts in the spelling HotkeySpec.swift reads."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import myrecall as mr


class MacShortcutPrefs(unittest.TestCase):
    def save(self, cfg, body):
        with patch.object(mr, "_persist_prefs") as persist:
            result = mr.save_mac_prefs(cfg, body)
        return result, [call.args[1] for call in persist.call_args_list]

    def test_report_uses_defaults_for_missing_or_invalid_values(self):
        report = mr.mac_hotkey_report({"mac_hotkey": "nonsense", "mac_clipboard_hotkey": "off"})
        self.assertEqual(report["platform"], "macos")
        self.assertEqual(report["mac_hotkey"], "option+space")
        self.assertEqual(report["mac_clipboard_hotkey"], "off")
        self.assertEqual(report["defaults"], mr.MAC_HOTKEY_DEFAULTS)

    def test_saves_normalized_changes_only(self):
        cfg = {}
        result, saved = self.save(cfg, {"mac_hotkey": "CMD+Shift+K", "mac_captions_hotkey": "ctrl+option+l",
                                        "mac_clipboard_hotkey": "off", "mac_minibar_hotkey": "Option+Ctrl+A", "unrelated": "x"})
        # The mini bar has no shortcut by default, so giving it one is a change.
        self.assertEqual(saved, [{"mac_hotkey": "shift+cmd+k", "mac_clipboard_hotkey": "off", "mac_minibar_hotkey": "ctrl+option+a"}])
        self.assertEqual(result["mac_hotkey"], "shift+cmd+k")
        self.assertNotIn("error", result)

    def test_refuses_plain_keys_turning_off_the_main_shortcut_and_clashes(self):
        for body in ({"mac_hotkey": "k"}, {"mac_hotkey": "shift+k"}, {"mac_hotkey": "off"},
                     {"mac_captions_hotkey": "cmd+cmd+l"}, {"mac_captions_hotkey": "ctrl+option+v"}):
            with self.subTest(body=body):
                result, saved = self.save({}, body)
                self.assertIn("error", result)
                self.assertEqual(saved, [])

    def test_function_keys_need_no_modifier(self):
        result, saved = self.save({}, {"mac_captions_hotkey": "f13"})
        self.assertEqual(saved, [{"mac_captions_hotkey": "f13"}])


if __name__ == "__main__":
    unittest.main()
