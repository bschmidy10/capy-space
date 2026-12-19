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
        # The mini bar and captions have no shortcut by default, so giving them one is a change.
        self.assertEqual(saved, [{"mac_hotkey": "shift+cmd+k", "mac_captions_hotkey": "ctrl+option+l",
                                  "mac_clipboard_hotkey": "off", "mac_minibar_hotkey": "ctrl+option+a"}])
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

    def test_new_installs_ship_three_global_shortcuts(self):
        on = {k: v for k, v in mr.MAC_HOTKEY_DEFAULTS.items() if v != "off"}
        self.assertEqual(on, {"mac_hotkey": "option+space", "mac_clipboard_hotkey": "ctrl+option+v",
                              "mac_screenshot_hotkey": "ctrl+option+s"})
        report = mr.mac_hotkey_report({})
        self.assertEqual(report["mac_minibar_hotkey"], "off")  # ⌃⌥Space is macOS's input-source switch


class LegacyMacShortcuts(unittest.TestCase):
    """An install from before the three-shortcut defaults keeps the shortcuts it had; a new one doesn't get them."""

    def test_upgraded_config_keeps_old_defaults_it_never_changed(self):
        kept = mr.legacy_mac_shortcuts({"web_port": 18200, "mac_clicktodo_hotkey": "off"})
        self.assertEqual(kept, {"mac_minibar_hotkey": "ctrl+option+space", "mac_captions_hotkey": "ctrl+option+l",
                                "mac_scrollshot_hotkey": "ctrl+option+r", mr.MAC_SHORTCUT_DEFAULTS_KEY: 2})

    def test_new_or_already_kept_config_is_left_alone(self):
        self.assertEqual(mr.legacy_mac_shortcuts({mr.MAC_SHORTCUT_DEFAULTS_KEY: 2}), {})

    def test_load_config_writes_them_once_on_a_mac(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.json"
            path.write_text(json.dumps({"mac_captions_hotkey": "cmd+shift+l"}), encoding="utf-8")
            with patch.object(mr, "CONFIG_PATH", path), patch.object(mr.sys, "platform", "darwin"):
                cfg = mr.load_config()
                disk = json.loads(path.read_text(encoding="utf-8"))
                again = mr.load_config()
        self.assertEqual(cfg["mac_captions_hotkey"], "cmd+shift+l")  # a choice is never replaced
        self.assertEqual(cfg["mac_clicktodo_hotkey"], "ctrl+option+q")
        self.assertEqual(disk["mac_minibar_hotkey"], "ctrl+option+space")
        self.assertEqual(disk[mr.MAC_SHORTCUT_DEFAULTS_KEY], 2)
        self.assertEqual(again["mac_scrollshot_hotkey"], "ctrl+option+r")
        self.assertEqual(mr.mac_hotkey_report(again)["mac_clicktodo_hotkey"], "ctrl+option+q")

    def test_a_new_config_has_the_marker_and_no_old_defaults(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.json"
            with patch.object(mr, "CONFIG_PATH", path), patch.object(mr.sys, "platform", "darwin"), \
                    patch.dict(mr.DEFAULT_CONFIG, {mr.MAC_SHORTCUT_DEFAULTS_KEY: 2}):
                cfg = mr.load_config()
                again = mr.load_config()
            disk = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(disk[mr.MAC_SHORTCUT_DEFAULTS_KEY], 2)
        self.assertNotIn("mac_clicktodo_hotkey", disk)
        self.assertEqual(mr.mac_hotkey_report(again)["mac_clicktodo_hotkey"], "off")
        self.assertNotIn("mac_minibar_hotkey", cfg)


if __name__ == "__main__":
    unittest.main()
