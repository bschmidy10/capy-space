"""Release scripts must run in Windows PowerShell 5.1 (what new users have), not only PowerShell 7.
Regression: install.ps1 used ConvertFrom-Json -AsHashtable, which 5.1 lacks, and failed on first run (2026-12-03)."""
import os
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PS51 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
SCRIPTS = ["install.ps1", "update.ps1", "myrecall.ps1", "uninstall.ps1", "tools/package_native.ps1", "tools/ship.ps1", "native/stage.ps1",
           "native/build.ps1"]
PS7_ONLY = re.compile(r"-AsHashtable|-AsByteStream|-SkipCertificateCheck|ForEach-Object\s+-Parallel|-ResponseHeadersVariable|"
                      r"utf8NoBOM|\$PSStyle|\?\?|\?\.\w|\bTest-Json\b|\bGet-Error\b")


class WindowsPowerShell51(unittest.TestCase):
    def test_no_powershell_7_only_options(self):
        for name in SCRIPTS:
            text = (ROOT / name).read_text(encoding="utf-8-sig")
            code = "\n".join(line.split("#")[0] for line in text.splitlines())  # ignore comments
            with self.subTest(script=name):
                self.assertIsNone(PS7_ONLY.search(code), PS7_ONLY.search(code) and PS7_ONLY.search(code).group(0))

    def test_non_ascii_scripts_carry_a_utf8_bom(self):
        for name in SCRIPTS:
            data = (ROOT / name).read_bytes()
            if any(b > 127 for b in data):
                with self.subTest(script=name):
                    self.assertTrue(data.startswith(b"\xef\xbb\xbf"), "5.1 would read it in the ANSI code page")

    @unittest.skipUnless(PS51.is_file(), "Windows PowerShell 5.1 isn't available")
    def test_scripts_parse_in_windows_powershell_51(self):
        for name in SCRIPTS:
            path = str(ROOT / name).replace("'", "''")
            r = subprocess.run([str(PS51), "-NoProfile", "-Command",
                                f"$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile('{path}',[ref]$null,[ref]$e); "
                                "$e | ForEach-Object { $_.Message }"], capture_output=True, text=True, timeout=120,
                               creationflags=0x08000000)
            with self.subTest(script=name):
                self.assertEqual(r.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
