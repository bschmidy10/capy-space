"""Windows broker tests. Only copied modules and disposable tokens/verifiers are used."""
import importlib.util
from pathlib import Path
import secrets
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest

APP = Path(__file__).resolve().parents[1] / "app"

_WATCHER = """
import os
from pathlib import Path
import time

root = Path(__file__).parent
interval = object()
other = object()

def request_stop(stop):
    stop.set()

def check_available():
    if (root / 'slow').exists():
        (root / 'probe-entered').touch()
        time.sleep(1.1)
    if (root / 'changed').exists():
        return other
    return None if (root / 'stale').exists() else interval

def watch(stop, on_revoke, on_ready):
    (root / ('broker-' + str(os.getpid()))).touch()
    if (root / 'registration-failed').exists():
        return
    (root / 'registered').touch()
    on_ready()
    while not stop.wait(0.01):
        if (root / 'die').exists():
            os._exit(76)  # This disposable broker exits itself.
        if (root / 'boundary').exists():
            on_revoke()
            return
"""

_POWERSHELL = """
param($Action, $Message)
$ErrorActionPreference = 'Stop'
if ($Action -cne 'verify' -or !(Test-Path -LiteralPath "$PSScriptRoot/registered")) { exit 3 }
[IO.File]::WriteAllText("$PSScriptRoot/verifier-$PID", '')
$until = [DateTime]::UtcNow.AddSeconds(15)
while ((Test-Path -LiteralPath "$PSScriptRoot/hold") -and [DateTime]::UtcNow -lt $until) {
    Start-Sleep -Milliseconds 25
}
[IO.File]::ReadAllText("$PSScriptRoot/result")
"""


def load_copy(script):
    spec = importlib.util.spec_from_file_location("disposable_hello_session", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(sys.platform == "win32", "Windows kernel objects")
class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = self.root / "app"
        self.app.mkdir()
        data = self.root / "data"
        data.mkdir()
        self.token = data / "token.txt"
        self.token.write_text(secrets.token_hex(32))
        self.script = self.app / "hello_session.py"
        shutil.copyfile(APP / "hello_session.py", self.script)
        (self.app / "winsession.py").write_text(_WATCHER)
        (self.app / "hello.ps1").write_text(_POWERSHELL)
        self.result = self.app / "result"
        self.result.write_text("Verified")
        self.h = load_copy(self.script)
        self.addCleanup(self.finish)

    def finish(self):
        self.h.revoke()
        for marker in self.app.glob("broker-*"):
            self.wait_exit(marker)
        for marker in self.app.glob("verifier-*"):
            self.wait_exit(marker)

    def wait_exit(self, marker):
        import _winapi
        try:
            handle = _winapi.OpenProcess(0x100000, False, int(marker.name.split("-")[1]))
        except OSError as exc:
            if exc.winerror == 87:  # No process has this PID.
                return
            raise
        try:
            self.assertEqual(_winapi.WaitForSingleObject(handle, 5000), 0, marker.name)
        finally:
            _winapi.CloseHandle(handle)

    def until(self, condition):
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.02)
        self.fail("Timed out waiting for " + str(condition))

    def client(self, statements="print(h.unlock())", windowless=False):
        exe = Path(sys.executable)
        if windowless:
            exe = exe.with_name("pythonw.exe")
        program = "import sys; sys.path.insert(0, sys.argv[1]); import hello_session as h\n" + statements
        return subprocess.Popen([str(exe), "-I", "-B", "-c", program, str(self.app)],
                                cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW)

    def answer(self, client):
        stdout, stderr = client.communicate(timeout=12)
        self.assertEqual(client.returncode, 0, stderr)
        return stdout.strip()

    def test_pythonw_restart_and_no_silent_authorization(self):
        self.assertFalse(self.h.active())
        # Include CR/LF, Ctrl-Z, NUL and a non-ASCII byte in the binary stdin handoff.
        client = self.client("real = h.secrets.token_bytes\n"
                             "first = [bytes([13, 10, 26, 0, 255] + list(range(11)))]\n"
                             "h.secrets.token_bytes = lambda n: first.pop() if first else real(n)\n"
                             "print(h.unlock())", windowless=True)
        self.assertEqual(self.answer(client), "Verified")
        self.assertEqual(self.answer(self.client("print(h.active(), h.unlock())", windowless=True)), "True Verified")
        times = []
        for _ in range(40):
            start = time.perf_counter()
            self.assertTrue(self.h.active())
            times.append((time.perf_counter() - start) * 1000)
        print(f"Disposable live-grant probe, 40 calls: median {statistics.median(times):.2f} ms, "
              f"p95 {sorted(times)[37]:.2f} ms")
        self.assertEqual(len(list(self.app.glob("verifier-*"))), 1)
        self.h.revoke()
        self.assertFalse(self.h.active())
        self.assertEqual(self.answer(self.client("print(h.active())")), "False")

    def test_installation_binding_and_missing_key(self):
        self.assertEqual(self.h.unlock(), "Verified")
        other = self.root / "other"
        (other / "app").mkdir(parents=True)
        (other / "data").mkdir()
        shutil.copyfile(self.token, other / "data/token.txt")
        script = other / "app/hello_session.py"
        shutil.copyfile(self.script, script)
        clone = load_copy(script)
        self.assertFalse(clone.active())
        clone.revoke()
        self.assertTrue(self.h.active())
        (other / "data/token.txt").unlink()
        self.assertFalse(clone.active())
        self.assertEqual(clone.unlock(), "Error")

    def test_unsolicited_broker_and_registration_failure(self):
        with subprocess.Popen([sys.executable, "-I", "-B", str(self.script), "--broker"],
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, cwd=self.root) as child:
            child.communicate(secrets.token_bytes(16), timeout=5)
        self.assertFalse(list(self.app.glob("broker-*")))
        (self.app / "registration-failed").touch()
        self.assertNotEqual(self.h.unlock(), "Verified")
        self.assertFalse(self.h.active())
        self.assertFalse(list(self.app.glob("verifier-*")))

    def test_failed_hello_preserves_windows_result(self):
        for result in ("Canceled", "RetriesExhausted", "DeviceNotPresent", "Verified plus other output"):
            with self.subTest(result=result):
                self.result.write_text(result)
                self.assertEqual(self.h.unlock(), "Error" if " " in result else result)
                self.assertFalse(self.h.active())

    def test_manual_revoke_fences_prompt_and_immediate_retry(self):
        hold = self.app / "hold"
        hold.touch()
        old = self.client()
        verifier = self.until(lambda: next(self.app.glob("verifier-*"), None))
        self.assertFalse(self.h.active())
        self.assertEqual(self.h.unlock(), "DeviceBusy")
        self.h.revoke()
        self.assertFalse(self.h.active())
        new = self.client()
        self.assertEqual(self.answer(old), "Canceled")
        self.wait_exit(verifier)  # Old synthetic verifier cannot wait on the new request.
        self.until(lambda: len(list(self.app.glob("verifier-*"))) == 2)
        self.result.write_text("RetriesExhausted")
        hold.unlink()
        self.assertEqual(self.answer(new), "RetriesExhausted")
        self.assertFalse(self.h.active())
        self.result.write_text("Verified")
        self.assertEqual(self.h.unlock(), "Verified")

    def test_boundary_during_verification(self):
        (self.app / "hold").touch()
        client = self.client()
        verifier = self.until(lambda: next(self.app.glob("verifier-*"), None))
        (self.app / "boundary").touch()
        self.assertEqual(self.answer(client), "Canceled")
        self.wait_exit(verifier)
        self.assertFalse(self.h.active())

    def test_helper_exit_reaps_verifier_and_requires_new_hello(self):
        hold = self.app / "hold"
        hold.touch()
        client = self.client()
        verifier = self.until(lambda: next(self.app.glob("verifier-*"), None))
        die = self.app / "die"
        die.touch()
        self.assertNotEqual(self.answer(client), "Verified")
        self.wait_exit(verifier)
        self.assertFalse(self.h.active())
        die.unlink()
        hold.unlink()
        self.assertEqual(self.h.unlock(), "Verified")
        self.assertEqual(len(list(self.app.glob("verifier-*"))), 2)
        die.touch()
        self.until(lambda: not self.h.active())

    def test_verifier_deadline(self):
        # Shorten the private deadline only in this test's disposable source copy.
        source = self.script.read_text()
        self.assertIn("_VERIFY_MS = 150_000", source)
        self.script.write_text(source.replace("_VERIFY_MS = 150_000", "_VERIFY_MS = 2500"))
        (self.app / "hold").touch()
        self.assertEqual(self.h.unlock(), "Error")
        self.wait_exit(next(self.app.glob("verifier-*")))
        self.assertFalse(self.h.active())

    def test_late_probe_and_stale_watcher(self):
        self.assertEqual(self.h.unlock(), "Verified")
        slow = self.app / "slow"
        slow.touch()
        self.assertFalse(self.h.active())
        slow.unlink()
        self.until(self.h.active)
        self.assertEqual(len(list(self.app.glob("verifier-*"))), 1)
        stale = self.app / "stale"
        stale.touch()
        self.assertFalse(self.h.active())
        stale.unlink()
        self.assertTrue(self.h.active())
        (self.app / "changed").touch()
        self.assertFalse(self.h.active())
        (self.app / "changed").unlink()
        self.assertFalse(self.h.active())

    def test_manual_lock_while_reusing_grant(self):
        self.assertEqual(self.h.unlock(), "Verified")
        (self.app / "slow").touch()
        client = self.client()
        self.until((self.app / "probe-entered").exists)
        self.h.revoke()
        self.assertEqual(self.answer(client), "Canceled")
        self.assertFalse(self.h.active())
        self.assertEqual(len(list(self.app.glob("verifier-*"))), 1)

    def test_native_wts_registration_and_loss(self):
        # Use actual WTS registration/unregistration on our disposable broker's
        # hidden windows. Only the session state sample is synthetic.
        watcher = (APP / "winsession.py").read_text(encoding="utf-8")
        (self.app / "winsession.py").write_text(watcher + """
from pathlib import Path
_test_root = Path(__file__).parent
_real_windows = _Windows

def _Windows():
    api = _real_windows()
    register = api.register
    primary = None
    def tracked(hwnd, flags):
        nonlocal primary
        ok = register(hwnd, flags)
        if ok and primary is None:
            primary = hwnd
            (_test_root / 'registered').touch()
        return ok
    def sample():
        removed = _test_root / 'registration-removed'
        if (_test_root / 'drop-registration').exists() and not removed.exists():
            if not api.unregister(primary):
                raise OSError('Could not remove test registration')
            removed.touch()
        return (1, 2, 3)
    api.register = tracked
    api.state = sample
    return api
_POLL = 0.1
_AUDIT = 0.5
""", encoding="utf-8")
        self.assertEqual(self.h.unlock(), "Verified")
        self.assertTrue((self.app / "registered").exists())
        self.assertTrue(self.h.active())
        (self.app / "drop-registration").touch()
        self.until((self.app / "registration-removed").exists)
        self.until(lambda: not self.h.active())
        self.assertEqual(len(list(self.app.glob("verifier-*"))), 1)


if __name__ == "__main__":
    unittest.main()
