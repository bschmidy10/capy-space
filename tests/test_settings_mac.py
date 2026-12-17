"""The Settings agent on macOS: settings_mac readers/writers and settings_agent's Mac dispatch.

Runs on any OS: commands, frameworks and the embedding model are mocked, and settings_agent is loaded a second time
as it loads on a Mac (sys.platform == "darwin") under its own module name.
"""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import settings_agent  # noqa: E402,F401  (loads its dependencies for this OS before the Mac copy below)
import settings_mac  # noqa: E402


def _load_mac_settings_agent():
    spec = importlib.util.spec_from_file_location("settings_agent_as_mac", APP / "settings_agent.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.object(sys, "platform", "darwin"):
        spec.loader.exec_module(mod)
    return mod


def _done(stdout="", code=0, stderr=""):
    return SimpleNamespace(stdout=stdout, returncode=code, stderr=stderr)


class SettingsMacTest(unittest.TestCase):
    def test_volume_settings_parse(self):
        self.assertEqual(settings_mac.parse_volume_settings(
            "output volume:37, input volume:75, alert volume:100, output muted:true"), (37, True))
        with self.assertRaises(ValueError):
            settings_mac.parse_volume_settings("output volume:missing value, input volume:missing value, "
                                               "alert volume:missing value, output muted:missing value")

    def test_volume_and_theme_commands(self):
        with patch.object(settings_mac, "_osascript", return_value="") as osa:
            settings_mac.set_volume(140)
            settings_mac.set_mute(True)
            settings_mac.set_mute(False)
            settings_mac.set_theme(True)
        self.assertEqual([c.args[0] for c in osa.call_args_list], [
            "set volume output volume 100", "set volume with output muted", "set volume without output muted",
            'tell application "System Events" to tell appearance preferences to set dark mode to true'])
        with patch.object(settings_mac, "_osascript", return_value="false"):
            self.assertFalse(settings_mac.theme_dark())
        with patch.object(settings_mac, "_osascript", return_value="maybe"), self.assertRaises(ValueError):
            settings_mac.theme_dark()

    def test_wifi(self):
        ports = "Hardware Port: Ethernet\nDevice: en1\n\nHardware Port: Wi-Fi\nDevice: en0\nEthernet Address: x\n"
        calls = []

        def run(args, timeout=10):
            calls.append(args)
            if args[1] == "-listallhardwareports":
                return _done(ports)
            return _done("Wi-Fi Power (en0): Off")
        with patch.object(settings_mac, "_run", side_effect=run):
            self.assertEqual(settings_mac.wifi_device(), "en0")
            self.assertIs(settings_mac.radio_state(settings_mac.WIFI), False)
            settings_mac.set_radio(settings_mac.WIFI, True)
        self.assertEqual(calls[-1], ["/usr/sbin/networksetup", "-setairportpower", "en0", "on"])
        with patch.object(settings_mac, "_run", return_value=_done("Hardware Port: Ethernet\nDevice: en1\n")):
            self.assertIsNone(settings_mac.wifi_on())
            with self.assertRaises(ValueError):
                settings_mac.set_wifi(True)

    def test_focus_state_from_database(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "Assertions.json"
            self.assertIsNone(settings_mac.focus_on(db))
            db.write_text(json.dumps({"data": [{"storeAssertionRecords": [{"assertionDetails": {}}]}]}))
            self.assertIs(settings_mac.focus_on(db), True)
            db.write_text(json.dumps({"data": [{}]}))
            self.assertIs(settings_mac.focus_on(db), False)

    def test_focus_runs_the_users_shortcut_or_explains_setup(self):
        with patch.object(settings_mac, "_run", return_value=_done("Some other shortcut\n")) as run:
            with self.assertRaises(ValueError) as e:
                settings_mac.set_focus(True)
        self.assertIn(settings_mac.FOCUS_ON, str(e.exception))
        self.assertEqual(run.call_count, 1)  # never ran anything
        listing = _done(f"{settings_mac.FOCUS_ON}\n{settings_mac.FOCUS_OFF}\n")
        with patch.object(settings_mac, "_run", side_effect=[listing, _done()]) as run:
            settings_mac.set_focus(False)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/shortcuts", "run", settings_mac.FOCUS_OFF])

    def test_pages_cover_the_catalog_with_mac_urls(self):
        agent = _load_mac_settings_agent()
        ids = {row[0] for row in agent.CATALOG}
        self.assertLessEqual(set(settings_mac.PAGES), ids)
        self.assertLessEqual(set(settings_mac.ACTIONS), set(settings_mac.PAGES))
        for url, _ in settings_mac.PAGES.values():
            self.assertTrue(url.startswith("x-apple.systempreferences:com.apple."), url)
        for gone in ("recall", "studio", "capypower", "airplane", "start"):
            self.assertNotIn(gone, settings_mac.PAGES)


class MacSettingsAgentTest(unittest.TestCase):
    def setUp(self):
        self.agent = _load_mac_settings_agent()
        on_mac = patch.object(sys, "platform", "darwin")  # apply() and search() check the platform when called
        on_mac.start()
        self.addCleanup(on_mac.stop)

    def test_search_returns_only_mac_pages(self):
        a = self.agent
        n = len(a.CATALOG)
        with patch.object(a, "index", return_value=np.eye(n, dtype=np.float32)), \
                patch.object(a, "_embed", return_value=np.ones((1, n), dtype=np.float32)), \
                patch.object(a, "_read", return_value=None):
            res = a.search({}, "turn on do not disturb recall snapshots", k=n)
        self.assertTrue(res)
        self.assertEqual(len(res), len(settings_mac.PAGES))
        self.assertTrue(all(r["uri"].startswith("x-apple.systempreferences:") for r in res))
        dnd = next(r for r in res if r["id"] == "dnd")
        self.assertEqual((dnd["action"], dnd["suggest"], dnd["title"]), ("dnd", True, "Do Not Disturb"))
        self.assertIsNone(next(r for r in res if r["id"] == "battery")["action"])
        self.assertFalse(a.suggest("dnd", "turn off do not disturb"))

    def test_apply_do_not_disturb_verifies(self):
        a = self.agent
        with patch.object(settings_mac, "set_focus") as write, patch.object(a.time, "sleep"), \
                patch.object(settings_mac, "focus_on", side_effect=[False, False, False, True]):
            r = a.apply("dnd", True)
        write.assert_called_once_with(True)
        self.assertEqual((r["before"], r["after"], r["outcome"]), (False, True, "verified"))
        with patch.object(settings_mac, "set_focus"), patch.object(a.time, "sleep"), \
                patch.object(settings_mac, "focus_on", return_value=None), self.assertRaises(ValueError) as e:
            a.apply("dnd", True)
        self.assertIn("Full Disk Access", str(e.exception))

    def test_apply_volume_uses_the_mac_writer(self):
        a = self.agent
        with patch.object(a, "_set_volume") as write, patch.object(a, "_read", side_effect=[30, 55]):
            r = a.apply("volume", 55)
        write.assert_called_once_with(55)
        self.assertEqual(r["after"], 55)
        self.assertIs(a._volume, settings_mac.volume)
        self.assertIs(a._set_theme, settings_mac.set_theme)

    def test_unsupported_on_mac(self):
        a = self.agent
        with self.assertRaises(ValueError):
            a.apply("power_mode", "saver")
        with patch.object(a, "_read", return_value=None), patch.object(a, "_set_brightness") as write, \
                self.assertRaises(ValueError) as e:
            a.apply("brightness", 40)
        write.assert_not_called()
        self.assertIn("built-in display", str(e.exception))

    def test_open_page_only_opens_known_mac_pages(self):
        a = self.agent
        with patch.object(settings_mac, "open_url") as opened:
            a.open_page(settings_mac.PAGES["focus"][0])
            with self.assertRaises(ValueError):
                a.open_page("ms-settings:display")
            with self.assertRaises(ValueError):
                a.open_page("x-apple.systempreferences:com.apple.evil")
        opened.assert_called_once_with(settings_mac.PAGES["focus"][0])


if __name__ == "__main__":
    unittest.main()
