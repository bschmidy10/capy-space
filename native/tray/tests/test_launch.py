"""Fixture launch paths and dispatch only. All OS and network actions are mocked."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app"))
import launch


class TrayLaunch(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(launch, "ROOT", self.root))
        self.spawn = self.enterContext(patch.object(launch.subprocess, "Popen", autospec=True))
        self.hub = Mock()
        self.enterContext(patch.dict(sys.modules, hubwin=self.hub))

    def test_process_local_selection(self):
        for selected in ("", "other", "rust"):
            with self.subTest(selected=selected), patch.dict(os.environ, CAPY_TRAY_HOST=selected):
                launch._start_tray()
                expected = ([self.root / "bin/capy-tray.exe"] if selected == "rust" else
                            [self.root / "venv/Scripts/pythonw.exe", self.root / "app/tray.py"])
                self.spawn.assert_called_once_with(list(map(str, expected)), cwd=str(self.root), creationflags=0x08000000)
                self.spawn.reset_mock()

    def test_standalone_tray_actions_do_not_start_the_service(self):
        cfg = {"web_port": 49123}
        (self.root / "config.json").write_text(json.dumps(cfg))
        with patch.object(launch, "_up", side_effect=AssertionError):
            for action in ("home", "clipboard", "meetings", "prefs", "quit"):
                with patch.object(sys, "argv", ["launch.py", "--tray-action", action]):
                    launch.main()
        self.hub.overlay_cmd.assert_called_once_with("quit", cfg)
        self.hub._post_to_hub.assert_called_once_with(cfg, "/api/hub/inject", {"nav": "meetings"})
        self.hub.show_hub.assert_any_call(cfg, "clipboard")
        self.hub.show_hub.assert_any_call(cfg, "meetings")
        self.hub.toggle_hub.assert_any_call(cfg, "home")
        self.hub.toggle_hub.assert_any_call(cfg, "prefs")
        self.spawn.assert_not_called()
        with self.assertRaises(ValueError):
            launch._tray_action(cfg, "unknown")


if __name__ == "__main__":
    unittest.main()
