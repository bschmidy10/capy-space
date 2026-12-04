"""Exercise start in Windows PowerShell with fixture files and fully mocked process and HTTP commands."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class LauncherStart(unittest.TestCase):
    def test_start_scenarios(self):
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = Path(__file__).with_name("capy_launcher_start_fixture.ps1")
        with tempfile.TemporaryDirectory(prefix="Capy launcher fixture ") as folder:
            result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                                     "Bypass", "-File", str(script), "-FixtureRoot", folder],
                                    capture_output=True, text=True, errors="replace", timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
