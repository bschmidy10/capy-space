"""Synthetic audio and session ownership checks. No endpoint is opened."""
import ctypes
import importlib.util
from pathlib import Path
from queue import Queue
import sys
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import meetings
import shieldpolicy
import voice
import voiceinput


class CallerTests(unittest.TestCase):
    def setUp(self):
        self.sd = Mock()
        self.enterContext(patch.dict(sys.modules, {"sounddevice": self.sd}))
        self.enterContext(patch.object(voiceinput, "_staged", return_value=True))
        self.current = "original"

        def authorize(revision=None):
            if revision is not None and self.current != revision:
                raise PermissionError("changed")
            return self.current

        self.enterContext(patch.object(shieldpolicy, "require_unprotected", side_effect=authorize))
        self.driver = self.enterContext(patch.object(voiceinput, "_caption_driver"))
        self.gate = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
        self.sink = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int)
        self.sd.query_devices.return_value = {"hostapi": 2, "index": 9}
        def hosts(index=None):
            if index is None:
                return [{"name": "Windows WASAPI", "default_input_device": 9}]
            return {"name": "Windows WASAPI"}
        self.sd.query_hostapis.side_effect = hosts
        self.enterContext(patch.object(voiceinput, "_wasapi_export", return_value=123))

    def install(self, fn):
        self.driver.return_value = fn, self.gate, self.sink

    def test_push_to_talk_matches_exact_input_waits_for_start_and_drains_once(self):
        delivered = threading.Event()
        stopped = threading.Event()
        received = []

        def driver(source, device, export, user, gate, ready, sink):
            received.append((source, device, export))
            if ready(None):
                for _ in range(4):
                    sink(None, (ctypes.c_int16 * 1600)(*([-32768] * 1600)), 1600, 0)
                delivered.set()
                while gate(None):
                    stopped.wait(0.005)
            stopped.set()
            return 0

        self.install(driver)
        with patch.object(voice.Voice, "_idle_unload"), patch.object(shieldpolicy, "revision", return_value="a"), \
             patch.object(shieldpolicy, "enabled", return_value=True), patch.object(voice.shieldspeech, "require_available"), \
             patch.object(voice.shieldspeech, "transcribe", return_value="fixture") as transcribe:
            controller = voice.Voice()
            self.assertTrue(controller.start()["recording"])
            self.assertTrue(controller.start()["recording"])
            self.assertTrue(delivered.wait(1))
            self.assertEqual(controller.status()["level"], 1)
            self.assertEqual(controller.stop()["text"], "fixture")
            transcribe.assert_called_once_with(b"\x00\x80" * 6400)
        self.assertTrue(stopped.is_set())
        self.assertEqual(received, [(0, 9, 123)])
        self.sd.InputStream.assert_not_called()

    def test_non_wasapi_selected_mic_does_not_open_default_native_mic(self):
        self.sd.query_hostapis.side_effect = lambda index: {"name": "MME"}
        chunks = []
        stream = self.sd.InputStream.return_value
        def deliver():
            self.sd.InputStream.call_args.kwargs["callback"](b"\x11\x00", 1, None, Mock(input_overflow=False))
            self.sd.InputStream.call_args.kwargs["finished_callback"]()
        stream.__enter__ = Mock(side_effect=deliver)
        stream.__exit__ = Mock(return_value=False)
        voiceinput.run_caption_capture("mic", permitted=lambda: True, on_chunk=lambda c, d: chunks.append(c))
        self.sd.query_devices.assert_called_once_with(None, kind="input")
        self.driver.assert_not_called()
        self.assertEqual(chunks, [b"\x11\x00"])

    def test_native_start_error_fails_once_and_never_changes_device(self):
        self.install(Mock(return_value=-2))
        stream = voiceinput.voice_stream(Mock())
        with self.assertRaisesRegex(OSError, "endpoint"):
            stream.start()
        stream.close()
        self.sd.InputStream.assert_not_called()

    def test_caption_original_owner_and_revision(self):
        spec = importlib.util.spec_from_file_location("fixture_captions", APP / "livecaptions.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"myrecall": Mock(), "clicktodo": Mock()}):
            spec.loader.exec_module(module)
        with patch.object(module.Engine, "translator", lambda self: None):
            engine = module.Engine({}, Queue())
        owner = engine.running
        owner.set()
        session = Mock()
        for source in ("mic", "system"):
            def driver(which, device, export, user, gate, ready, sink):
                self.assertEqual((which, device), (0, 9) if source == "mic" else (1, -1))
                self.assertTrue(sink(None, (ctypes.c_int16 * 1)(25), 1, 0))
                owner.clear()
                engine.running = threading.Event()
                engine.running.set()
                self.assertFalse(sink(None, (ctypes.c_int16 * 1)(26), 1, 0))
                return 0
            owner = engine.running
            owner.set()
            session.reset_mock()
            self.install(driver)
            engine.feed(session, owner, "original", source)
            session.append.assert_called_once_with(b"\x19\x00")
            session.stop.assert_called_once()
        self.current = "replaced"
        with self.assertLogs(module.log, level="ERROR"):
            engine.feed(session, engine.running, "original", "mic")
        self.assertEqual(session.append.call_count, 1)
        self.sd.InputStream.assert_not_called()

    def test_meeting_each_source_and_late_track_cannot_feed_new_meeting(self):
        rec = meetings.Recorder()
        rec.revision = "original"
        for source in ("mic", "system"):
            rec.current = {"id": "a", "segments": []}
            rec.recording.set()
            track = meetings.Track(rec, source, "Speaker")
            def driver(which, device, export, user, gate, ready, sink):
                self.assertEqual((which, device), (0, 9) if source == "mic" else (1, -1))
                self.assertTrue(sink(None, (ctypes.c_int16 * 1)(12), 1, 0))
                rec.recording.clear()
                self.assertFalse(sink(None, (ctypes.c_int16 * 1)(13), 1, 0))
                return 0
            self.install(driver)
            track._capture()
            self.assertEqual(list(track._queued()), [b"\x0c\x00"])
            track.q.put_nowait(b"old")
            rec.current = {"id": "b", "segments": []}
            rec.recording.set()
            self.assertEqual(list(track._queued()), [])
            rec.add("Speaker", 0, "late fixture", owner=track.owner, revision=track.revision)
            self.assertEqual(rec.current["segments"], [])

    @unittest.skipUnless(sys.platform == "win32", "requires Windows WASAPI bindings")
    def test_loopback_fallback_compares_fixed_tone_and_revocation(self):
        from wasapi_loopback import LoopbackRecorder
        legacy = LoopbackRecorder()
        legacy.rate = 48000
        legacy._carry = np.empty(0, dtype=np.float32)
        constant = np.full(4800, 0.25, dtype=np.float32)
        reference = legacy._resample(constant)
        self.assertEqual(len(reference), 1600)
        expected = np.rint(constant.reshape(1600, 3).mean(axis=1) * 32768).astype("<i2")
        original = (reference * 32767).astype("<i2")
        self.assertLessEqual(np.abs(original[1:].astype(int) - expected[1:]).max(), 1)
        chunks = []
        def read(_):
            self.current = "changed"
            return reference
        with patch.object(voiceinput, "_staged", return_value=False), patch("wasapi_loopback.LoopbackRecorder") as open_rec:
            open_rec.return_value.__enter__.return_value.read.side_effect = read
            with self.assertRaises(PermissionError):
                voiceinput.run_caption_capture("system", permitted=lambda: True, on_chunk=lambda c, d: chunks.append(c))
        self.assertEqual(chunks, [])
        self.driver.assert_not_called()
