"""App uninstaller: which leftovers it finds, what it refuses, and that removal goes to the Trash and can be undone.
Runs on any OS against a fake home folder; the Trash move is faked."""
import os
import plistlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import appcleaner  # noqa: E402


def make_app(folder: Path, name: str, bundle_id: str, executable: str = "") -> Path:
    app = folder / f"{name}.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "MacOS" / (executable or name)).write_bytes(b"\0" * 2048)
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": bundle_id, "CFBundleName": name, "CFBundleExecutable": executable or name,
                       "CFBundleShortVersionString": "2.1"}, f)
    return app


class Cleaner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home, self.apps, self.trash = root / "home", root / "Applications", root / "home" / ".Trash"
        for d in (self.home / "Library", self.apps, self.trash):
            d.mkdir(parents=True)
        lib = self.home / "Library"
        self.app = make_app(self.apps, "Example", "com.example.App", "example")
        make_app(self.apps, "Example Two", "com.example.App2")
        self.leftovers = {
            lib / "Application Support" / "com.example.App": True,
            lib / "Application Support" / "Example": True,  # by name
            lib / "Caches" / "com.example.App": True,
            lib / "Caches" / "com.example.App.helper": True,  # child id
            lib / "Preferences" / "com.example.App.plist": True,
            lib / "Containers" / "com.example.App": True,
            lib / "Saved Application State" / "com.example.App.savedState": True,
            lib / "Group Containers" / "ABCDE12345.com.example.App": True,
            lib / "Group Containers" / "ABCDE12345.shared": False,  # shared group: left unchecked
            lib / "LaunchAgents" / "com.example.App.updater.plist": True,
            lib / "Logs" / "DiagnosticReports" / "example-2026-12-01-101010.ips": True,
        }
        self.unrelated = [lib / "Caches" / "com.example.App2", lib / "Preferences" / "com.example.Apple.plist",
                          lib / "Application Support" / "Examples", lib / "Logs" / "DiagnosticReports" / "examples-2026-12-01.ips"]
        for p in [*self.leftovers, *self.unrelated]:
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.suffix in (".plist", ".ips"):
                p.write_bytes(b"x" * 100)
            else:
                p.mkdir()
                (p / "data.bin").write_bytes(b"x" * 5000)
        self.patches = [patch.object(appcleaner, "home", return_value=self.home),
                        patch.object(appcleaner, "app_dirs", return_value=[self.apps]),
                        patch.object(appcleaner, "code_groups", return_value=["ABCDE12345.com.example.App", "ABCDE12345.shared"]),
                        patch.object(appcleaner, "is_running", return_value=False),
                        patch.object(appcleaner, "UNDO", root / "undo.json"),
                        patch.object(appcleaner, "_trash", side_effect=self.fake_trash)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def fake_trash(self, path):
        self.n = getattr(self, "n", 0) + 1
        dest = self.trash / f"{self.n}-{Path(path).name}"
        shutil.move(path, dest)
        return str(dest)

    def test_lists_installed_apps(self):
        apps = appcleaner.list_apps()
        self.assertEqual(["Example", "Example Two"], [a["name"] for a in apps])
        self.assertEqual("2.1", apps[0]["version"])

    def test_a_damaged_app_does_not_break_the_list(self):
        for name, data in (("Broken", b"<?xml version='1.0'?><plist><dict><key>a</key>"), ("Odd", plistlib.dumps(["a"]))):
            info = self.apps / f"{name}.app" / "Contents"
            info.mkdir(parents=True)
            (info / "Info.plist").write_bytes(data)
        self.assertEqual(["Example", "Example Two"], [a["name"] for a in appcleaner.list_apps()])

    def test_scan_finds_leftovers_and_nothing_else(self):
        r = appcleaner.scan(str(self.app))
        found = {i["path"]: i["checked"] for i in r["items"][1:]}
        self.assertEqual({str(p): c for p, c in self.leftovers.items()}, found)
        self.assertEqual("App", r["items"][0]["kind"])
        self.assertGreater(r["total_bytes"], 5000 * 7)
        by_name = next(i for i in r["items"] if Path(i["path"]).parts[-2:] == ("Application Support", "Example"))
        self.assertEqual("Matched by name", by_name["reason"])

    def test_refuses_system_and_capy(self):
        capy = make_app(self.apps, "Capy Space", "io.github.bschmidy10.capyspace")
        with self.assertRaises(PermissionError):
            appcleaner.scan(str(capy))
        self.assertIn("macOS", appcleaner.refusal({"path": "/System/Applications/Mail.app", "id": "com.apple.mail"}))
        with self.assertRaises(ValueError):
            appcleaner.read_app(str(self.home))

    def test_remove_only_scanned_paths_then_undo(self):
        r = appcleaner.scan(str(self.app))
        chosen = [i["path"] for i in r["items"] if i["checked"]]
        with self.assertRaises(ValueError):
            appcleaner.remove(str(self.app), chosen + [str(self.home / "Library" / "Caches" / "com.example.App2")])
        self.assertTrue(self.app.exists())
        res = appcleaner.remove(str(self.app), chosen)
        self.assertEqual((len(chosen), []), (res["moved"], res["failed"]))
        self.assertFalse(self.app.exists())
        self.assertTrue((self.home / "Library" / "Group Containers" / "ABCDE12345.shared").exists())
        self.assertTrue(all(p.exists() for p in self.unrelated))
        self.assertEqual("Example", appcleaner.last()["app"])
        back = appcleaner.undo()
        self.assertEqual(len(chosen), back["restored"])
        self.assertTrue(self.app.exists() and all(p.exists() for p, c in self.leftovers.items() if c))
        self.assertIsNone(appcleaner.last())

    def test_running_app_must_quit_first(self):
        appcleaner.is_running.return_value = True
        with self.assertRaises(PermissionError):
            appcleaner.remove(str(self.app), [str(self.app.resolve())])
        self.assertTrue(self.app.exists())

    def test_app_is_trashed_last(self):
        r = appcleaner.scan(str(self.app))
        order = []
        appcleaner._trash.side_effect = lambda p: order.append(p) or self.fake_trash(p)
        appcleaner.remove(str(self.app), [i["path"] for i in r["items"]])
        self.assertEqual(r["app"]["path"], order[-1])


if __name__ == "__main__":
    unittest.main()
