"""Exercise the native authentication handoff with disposable pipes and replies."""
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import capyplatform as cp
from mac_host import HostChannel
import platform_macos as mac


class NativeAuthenticationTests(unittest.TestCase):
    def test_hosted_unlock_only_accepts_the_native_result(self):
        channel = Mock(spec=HostChannel)
        channel.authenticate.side_effect = [-2, 0]
        with patch.dict(os.environ, CAPY_HOST="mac-app"), patch.object(mac, "_HOST_AUTH", channel), \
                patch.object(mac.TouchId, "_policy", side_effect=AssertionError("Python prompted")):
            unlock = mac.TouchId(login_session=lambda: (42, True))
            self.assertEqual(cp.CANCELED, unlock.session_unlock())
            self.assertIsNone(unlock.session_grant())
            self.assertEqual(cp.VERIFIED, unlock.session_unlock())
            self.assertIsNotNone(unlock.session_grant())
            self.assertEqual(cp.VERIFIED, unlock.session_unlock())
        self.assertEqual(2, channel.authenticate.call_count)
        channel.authenticate.assert_called_with("unlock", mac._VERIFY_WAIT)

    def test_unavailable_native_channel_does_not_fall_back_to_python(self):
        with patch.dict(os.environ, CAPY_HOST="mac-app"), patch.object(mac, "_HOST_AUTH", None), \
                patch.object(mac.TouchId, "_policy", side_effect=AssertionError("Python prompted")):
            unlock = mac.TouchId(login_session=lambda: (42, True))
            self.assertEqual(cp.ERROR, unlock.session_unlock())
            self.assertFalse(unlock.session_active())

    def test_verified_reply_after_screen_lock_does_not_grant_access(self):
        console = Mock(side_effect=[(42, True), (42, True), (42, False)])
        channel = Mock(spec=HostChannel)
        channel.authenticate.return_value = 0
        with patch.dict(os.environ, CAPY_HOST="mac-app"), patch.object(mac, "_HOST_AUTH", channel):
            unlock = mac.TouchId(login_session=console)
            self.assertEqual(cp.CANCELED, unlock.session_unlock())
            self.assertIsNone(unlock.session_grant())

    @unittest.skipIf(sys.platform == "win32", "macOS host pipes use POSIX descriptors")
    def test_stale_reply_cannot_approve_current_request(self):
        in_read, in_write = os.pipe()
        out_read, out_write = os.pipe()
        with ExitStack() as cleanup:
            reader = cleanup.enter_context(os.fdopen(in_read, "rb", buffering=0))
            replies = cleanup.enter_context(os.fdopen(in_write, "wb", buffering=0))
            requests = cleanup.enter_context(os.fdopen(out_read, "rb", buffering=0))
            writer = cleanup.enter_context(os.fdopen(out_write, "wb", buffering=0))
            replies.write(b"CAPY_AUTH_RESULT " + b"b" * 32 + b" 0\n")
            replies.write(b"CAPY_AUTH_RESULT " + b"a" * 32 + b" -2\n")
            channel = HostChannel(reader, writer)
            with patch("mac_host.secrets.token_hex", return_value="a" * 32):
                self.assertEqual(-2, channel.authenticate("unlock", 1))
            self.assertEqual(b"CAPY_AUTH " + b"a" * 32 + b" unlock\n", requests.readline())
            self.assertEqual(-9, channel.authenticate("unlock", 0.01))

    @unittest.skipIf(sys.platform == "win32", "macOS host pipes use POSIX descriptors")
    def test_helpers_do_not_inherit_the_authentication_streams(self):
        harness = """
import os
import subprocess
import sys
sys.path.insert(0, sys.argv[1])
from mac_host import HostChannel
channel = HostChannel.open()
assert not os.get_inheritable(channel.reader.fileno())
assert channel.reader.readline() == b"first line\\n"
helper = 'import sys; assert not sys.stdin.buffer.read(); print("ordinary helper output")'
subprocess.run([sys.executable, "-c", helper], check=True)
channel.send("private host message")
"""
        result = subprocess.run([sys.executable, "-B", "-c", harness, str(APP)],
                                input=b"first line\n", capture_output=True, timeout=5, check=True)
        self.assertEqual(b"private host message\n", result.stdout)
        self.assertEqual(b"ordinary helper output\n", result.stderr)
