"""Exercise the native component installer's Windows replacement and rollback path."""
import os
from pathlib import Path
import shutil
import subprocess
import struct
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == "nt", "Windows component installer")
class NativeStagingTests(unittest.TestCase):
    def test_locked_second_dll_rolls_back_first_then_clean_retry(self):
        script = Path(__file__).resolve().parents[1] / "native" / "stage.ps1"
        with tempfile.TemporaryDirectory(prefix="capy-stage-fixture-") as folder:
            root = Path(folder)
            install = root / "bin"
            release = root / "native/target/release"
            install.mkdir()
            release.mkdir(parents=True)
            (root / "myrecall.ps1").touch()
            shutil.copyfile(script, root / "native/stage.ps1")
            names = ["capy_pixels.dll", "capy_runtime.dll"]
            interpreter = root / "venv/Scripts/python.exe"
            interpreter.parent.mkdir(parents=True)
            shutil.copyfile(sys.executable, interpreter)
            candidate = interpreter.read_bytes()
            for name in names:
                (release / name).write_bytes(candidate)
                (install / name).write_bytes(b"incumbent")

            def run(command):
                result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                         "$ErrorActionPreference='Stop'; " + command],
                                        cwd=root, capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

            run("""
$lock=[IO.File]::Open((Resolve-Path bin/capy_runtime.dll),[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
try {
    $failed=$false
    try { & ./native/stage.ps1 -Component pixels,runtime }
    catch {
        if ($_.Exception.GetBaseException() -isnot [IO.IOException]) { throw }
        $failed=$true
    }
    if (-not $failed) { throw 'Expected the second DLL to be locked' }
} finally { $lock.Dispose() }
""")
            self.assertEqual(sorted(p.name for p in install.iterdir()), sorted(names))
            for name in names:
                self.assertEqual((install / name).read_bytes(), b"incumbent")
            run("& ./native/stage.ps1 -Component pixels,runtime")
            run("& ./native/stage.ps1 -Component pixels,runtime")
            self.assertEqual(sorted(p.name for p in install.iterdir()), sorted(names))
            for name in names:
                self.assertEqual((install / name).read_bytes(), candidate)

            damaged = bytearray(candidate)
            offset, = struct.unpack_from("<I", candidate, 0x3c)
            struct.pack_into("<H", damaged, offset + 4, 0x014c)
            (release / names[1]).write_bytes(damaged)
            run("""
$rejected=$false
try { & ./native/stage.ps1 -Component pixels,runtime }
catch { if ($_.Exception.Message -notlike 'Wrong architecture*') { throw }; $rejected=$true }
if (-not $rejected) { throw 'Expected mismatched architecture to be rejected' }
""")
            self.assertEqual((install / names[1]).read_bytes(), candidate)
