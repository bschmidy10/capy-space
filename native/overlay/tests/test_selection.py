"""Host selection and immutable package fixtures. No window discovery on the user desktop."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "native/overlay")]
import hubwin
import nativeplatform as bridge
import stage_candidate as stage


class Selection(unittest.TestCase):
    def test_explicit_opt_in_only(self):
        for value in (None, "csharp", "Rust", "../rust", "rust"):
            with self.subTest(value=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop("CAPY_OVERLAY_HOST", None)
                else:
                    os.environ["CAPY_OVERLAY_HOST"] = value
                self.assertEqual(bridge.rust_selected(), value == "rust")

    def test_terminal_rust_error_does_not_cross_to_csharp_or_classic(self):
        with (patch.object(hubwin, "_RUST", True), patch.object(hubwin, "hub_style", return_value="overlay"),
              patch.object(bridge, "rust_command", side_effect=OSError("ambiguous")) as cmd,
              patch.object(bridge, "try_send", side_effect=AssertionError("wrong host")),
              patch.object(hubwin, "open_window", side_effect=AssertionError("unexpected fallback"))):
            with self.assertRaises(OSError):
                hubwin.show_hub({}, "files")
            with self.assertRaises(OSError):
                hubwin.toggle_hub({})
            self.assertEqual([c.args[0] for c in cmd.call_args_list], ["show files", "toggle"])

    def test_default_command_targets_csharp_only(self):
        with (patch.object(hubwin, "_RUST", False), patch.object(bridge, "try_send", return_value=0) as send,
              patch.object(bridge, "rust_command", side_effect=AssertionError("wrong host"))):
            hubwin.overlay_cmd("show prefs", {})
            send.assert_called_once_with("show prefs")

    def test_install_and_tamper(self):
        files = stage.image_pair(bridge.RUST_EXE)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "overlay").mkdir()
            exe = root / "overlay/rust" / bridge._BUNDLE / bridge.RUST_EXE.name
            with patch.object(stage, "ROOT", root), patch.object(bridge, "RUST_EXE", exe):
                self.assertEqual(stage.install(files), exe)
                identity = exe.stat().st_ino
                self.assertEqual(stage.install(files).stat().st_ino, identity)
                with bridge.rust_package(), self.assertRaises(PermissionError):
                    exe.open("r+b")
                extra = exe.with_name("unlisted.dll")
                extra.touch()
                with self.assertRaises(OSError):
                    with bridge.rust_package():
                        self.fail("unexpected DLL accepted")
                extra.unlink()
                for name in files:
                    file = exe.with_name(name)
                    file.write_bytes(b"wrong image")
                    with self.assertRaises(OSError):
                        stage.install(files)
                    self.assertEqual(file.read_bytes(), b"wrong image")
                    file.write_bytes(files[name])
                with self.assertRaises(ValueError):
                    stage.install(dict(files, **{"capy-overlay.exe": b"wrong"}))
                exe.unlink()
                with self.assertRaises(OSError), patch.object(bridge, "rust_window", side_effect=AssertionError):
                    bridge.rust_command("show", Mock(side_effect=AssertionError))


if __name__ == "__main__":
    unittest.main()
