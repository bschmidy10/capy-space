"""Synthetic captions/meeting audio bridge. The native endpoint driver is always replaced."""
import ctypes
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import shieldpolicy
import voiceinput


class NativeInputTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(voiceinput, "_staged", return_value=True))
        self.enterContext(patch.dict(sys.modules, {"sounddevice": Mock()}))
        self.enterContext(patch.object(voiceinput, "_microphone", return_value=(7, 42)))
        self.revision = "fixture-a"
        self.allowed = True
        def authorize(expected=None):
            if not self.allowed or (expected is not None and expected != self.revision):
                raise PermissionError("fixture policy changed")
            return self.revision
        self.policy = self.enterContext(patch.object(shieldpolicy, "require_unprotected", side_effect=authorize))
        self.load = self.enterContext(patch.object(voiceinput, "_caption_driver"))

    def driver(self, run):
        gate = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
        sink = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int)
        self.load.return_value = run, gate, sink

    def test_no_start_without_owned_recording_and_allowed_policy(self):
        consume = Mock()
        voiceinput.run_caption_capture("mic", permitted=lambda: False, on_chunk=consume)
        self.policy.assert_not_called()
        self.allowed = False
        with self.assertRaises(PermissionError):
            voiceinput.run_caption_capture("loopback", permitted=lambda: True, on_chunk=consume)
        self.load.assert_not_called()
        consume.assert_not_called()

    def test_single_selected_source_receives_bounded_pcm_and_stop_latches(self):
        for name, code in (("mic", 0), ("system", 1), ("loopback", 1)):
            consume = Mock(return_value=False)
            def run(source, index, export, user, gate, ready, sink):
                self.assertEqual(source, code)
                self.assertEqual((index, export), (7, 42) if code == 0 else (-1, None))
                self.assertEqual(gate(user), 1)
                samples = (ctypes.c_int16 * 2)(-32768, 32767)
                self.assertEqual(sink(user, samples, 2, 1), 0)
                self.assertEqual(sink(user, samples, 2, 0), 0)
                self.assertEqual(gate(user), 0)
                return 0
            self.driver(run)
            voiceinput.run_caption_capture(name, permitted=lambda: True, on_chunk=consume)
            consume.assert_called_once_with(b"\x00\x80\xff\x7f", True)

    def test_revision_or_optin_loss_after_packet_discards_it(self):
        for change in ("policy", "owner"):
            with self.subTest(change=change):
                owner = [True]
                consume = Mock()
                def run(_, index, export, user, gate, ready, sink):
                    self.assertEqual(gate(user), 1)
                    if change == "policy":
                        self.revision += "-replaced"
                    else:
                        owner[0] = False
                    self.assertEqual(sink(user, (ctypes.c_int16 * 1)(12), 1, 0), 0)
                    owner[0] = True
                    self.assertEqual(gate(user), 0)
                    return 0
                self.driver(run)
                if change == "policy":
                    with self.assertRaises(PermissionError):
                        voiceinput.run_caption_capture("mic", permitted=lambda: owner[0], on_chunk=consume)
                else:
                    voiceinput.run_caption_capture("mic", permitted=lambda: owner[0], on_chunk=consume)
                consume.assert_not_called()

    def test_bad_callback_buffer_or_endpoint_error_never_reopens(self):
        for malformed in (False, True):
            def run(_, index, export, user, gate, ready, sink):
                if malformed:
                    self.assertEqual(sink(user, None, 1601, 0), 0)
                    return 0
                return -2
            once = Mock(side_effect=run)
            self.driver(once)
            with self.assertRaises(OSError):
                voiceinput.run_caption_capture("loopback", permitted=lambda: True, on_chunk=Mock())
            once.assert_called_once()


@unittest.skipUnless(sys.platform == "win32", "Windows audio DLL loader")
class AudioLoaderTests(unittest.TestCase):
    def test_release_export_loads_without_starting_capture(self):
        built = Path(__file__).resolve().parents[1] / "native/target/release/capy_audio.dll"
        if not built.is_file():
            self.skipTest("Build capy-audio --release for ABI qualification")
        load = ctypes.CDLL
        def release(path, *, winmode):
            self.assertEqual(Path(path).parts[-2:], ("bin", "capy_audio.dll"))
            self.assertEqual(winmode, 0x900)
            return load(str(built), winmode=winmode)
        with patch.object(ctypes, "CDLL", side_effect=release):
            driver, gate, sink = voiceinput._caption_driver()
        self.assertEqual(driver.argtypes, (ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, gate, gate, sink))
        self.assertIs(driver.restype, ctypes.c_int)
