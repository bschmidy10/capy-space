"""The Windows installer's copy of app/ (minus installer/dev-only.txt) has every module the app imports."""
import fnmatch
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(ROOT / "tools"))

import check_shipped_imports as check  # noqa: E402


def dev_only() -> list[str]:
    lines = (ROOT / "installer" / "dev-only.txt").read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def stage(dest: Path, patterns: list[str]) -> Path:
    """app/ as the installer workflow stages it: every file, then the dev-only names removed at any depth."""
    shipped = dest / "app"
    shutil.copytree(APP, shipped, ignore=shutil.ignore_patterns("__pycache__"))
    for path in list(shipped.rglob("*")):
        if path.is_file() and any(fnmatch.fnmatch(path.name.lower(), p.lower()) for p in patterns):
            path.unlink()
    return shipped


class ShippedApp(unittest.TestCase):
    def test_every_imported_app_module_is_shipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            shipped = stage(Path(tmp), dev_only())
            self.assertEqual(check.missing(APP, shipped), [])
            self.assertTrue((shipped / "sim.py").is_file(), "myrecall.main starts SIM, so sim.py ships")

    def test_the_check_catches_a_stripped_startup_module(self):
        # What shipped before: sim.py was stripped while myrecall.py still imported it at startup.
        with tempfile.TemporaryDirectory() as tmp:
            shipped = stage(Path(tmp), dev_only() + ["sim.py"])
            self.assertIn("myrecall.py imports sim, which is not shipped", check.missing(APP, shipped))

    def test_dev_only_files_exist(self):
        # A pattern that matches nothing is a typo or a leftover; drop it from installer/dev-only.txt.
        for pattern in dev_only():
            self.assertTrue(any(fnmatch.fnmatch(p.name, pattern) for p in APP.rglob("*")), pattern)


if __name__ == "__main__":
    unittest.main()
