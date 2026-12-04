"""Exercise the installed Python launch/return protocol using disposable named objects.

The fixture process is a synthetic issuer, regardless of which executable path
the launcher selects. Nothing in this suite opens the real installation namespace.
"""
import importlib.util
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[3] / "app"
PEER = Path(__file__).with_name("python_peer.py")
CHILD = """
import sys
nonce = sys.stdin.buffer.read(17)
assert len(nonce) == 16
sys.argv[3] = nonce.hex()
if sys.argv[4] == 'broker':
    exec(compile(open(sys.argv[0], encoding='utf-8').read(), sys.argv[0], 'exec'))
else:
    sys.exit(int(sys.argv[4]))
"""


@unittest.skipUnless(sys.platform == "win32", "requires Windows kernel objects")
class Launcher(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "bin").mkdir()
        self.exe = self.tmp / "bin/capy-session-broker.exe"
        self.name = r"Local\Capy.Session.Test." + secrets.token_hex(16)
        self.children = []
        self.commands = []
        self.mode = "broker"
        script = APP / "hello_session.py"
        spec = importlib.util.spec_from_file_location("fixture_launcher", script)
        self.h = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.h)
        self.h._namespace = lambda: self.name
        self.h._SCRIPT = self.tmp / "app/hello_session.py"
        real_spawn = subprocess.Popen

        def spawn(cmd, **kw):
            self.commands.append(cmd)
            child = real_spawn([sys.executable, "-I", "-B", "-c",
                                "import sys; sys.argv=sys.argv[1:]\n" + CHILD,
                                str(PEER), str(script), self.name, "", self.mode], **kw)
            self.children.append(child)
            return child

        self.enterContext(patch.object(self.h.subprocess, "Popen", spawn))
        self.addCleanup(self.close)

    def close(self):
        self.h.revoke()
        for child in self.children:
            try:
                child.wait(4)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(4)

    def test_install_and_removal_during_grant_never_change_holder_or_result(self):
        self.assertFalse(self.h.active())
        self.assertEqual(self.h.unlock(), "Verified")
        first = self.h.grant_id()
        self.assertIsNotNone(first)
        self.assertEqual(self.commands, [[sys.executable, "-I", "-B", str(self.h._SCRIPT), "--broker"]])
        self.exe.write_bytes(b"synthetic native broker selector")
        self.assertEqual(self.h.unlock(), "Verified")
        self.assertEqual(self.h.grant_id(), first)
        self.assertEqual(len(self.children), 1)
        self.h.revoke()
        self.assertIsNone(self.h.grant_id())
        self.assertEqual(self.h.unlock(), "Verified")
        second = self.h.grant_id()
        self.assertIsNotNone(second)
        self.assertNotEqual(first, second)
        self.assertEqual(self.commands[1], [str(self.exe), "--broker"])
        self.exe.unlink()  # The synthetic selector file created above.
        self.assertEqual(self.h.unlock(), "Verified")
        self.assertEqual(self.h.grant_id(), second)
        self.assertEqual(len(self.children), 2)

    def test_pending_attempt_and_status_checks_do_not_select_or_launch_a_helper(self):
        id_ = secrets.token_bytes(16)
        attempt = self.h._attempt(self.name, id_)
        self.exe.write_bytes(b"synthetic selector")
        with self.h._mapping(self.name) as m, self.h._event(attempt + ".cancel"):
            m[:16] = id_
            with patch.object(self.h, "_broker_command", side_effect=AssertionError("unrequested launch")):
                self.assertIsNone(self.h.grant_id())
                self.assertEqual(self.h.unlock(), "DeviceBusy")
            self.assertEqual(m[:16], id_)
        self.assertEqual(self.commands, [])

    def test_every_existing_failure_code_survives_without_retry_or_grant(self):
        self.exe.write_bytes(b"synthetic selector")
        for index, expected in enumerate(self.h._FAILURES, 1):
            self.mode = str(index)
            self.assertEqual(self.h.unlock(), expected)
            self.assertIsNone(self.h.grant_id())
            self.assertEqual(len(self.children), index)
            self.assertEqual(self.commands[-1], [str(self.exe), "--broker"])

    def test_invalid_staged_entry_fails_closed(self):
        self.exe.mkdir()
        self.assertEqual(self.h.unlock(), "Error")
        self.assertFalse(self.h.active())
        self.assertEqual(self.commands, [])


if __name__ == "__main__":
    unittest.main()
