"""Offline speech fixtures. The sole audio source is a locally synthesized WAV in memory."""
from contextlib import ExitStack
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import shieldpolicy
import shieldspeech
import voice

_NATIVE_BUILD = Path(__file__).resolve().parents[1] / "native/target/release/capy-speech.exe"


def _heard_before_pause(text: str) -> bool:
    """Windows free dictation often mishears the first synthetic sentence ("today the sun is shining" -> "to do this
    or is joining"), so require speech before the pause rather than exact words: at least two words ahead of the
    second sentence."""
    head = text.casefold().split("sky is blue")[0]
    return len(head.split()) >= 2


# Fixed public text and an inbox TTS voice. Never open a microphone, audio output or WAV file.
_SYNTHESIZE = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$m = [IO.MemoryStream]::new()
try {
    if ('Microsoft David Desktop' -notin $s.GetInstalledVoices().VoiceInfo.Name) { exit 2 }
    $s.SelectVoice('Microsoft David Desktop')
    $s.SetOutputToWaveStream($m)
    $prompt = [System.Speech.Synthesis.PromptBuilder]::new()
    $prompt.AppendText('Today the sun is shining.')
    $prompt.AppendBreak([TimeSpan]::FromSeconds(1.2))
    $prompt.AppendText('The sky is blue.')
    $s.Speak($prompt)
    $s.SetOutputToNull()
    $wave = $m.ToArray()
    [Console]::OpenStandardOutput().Write($wave, 0, $wave.Length)
} finally { $s.Dispose(); $m.Dispose() }
"""


@lru_cache(maxsize=1)
def synthetic_pcm():
    ps = shieldspeech._system_directory() / "WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(ps), "-NoLogo", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                             "-Command", _SYNTHESIZE], stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode == 2:
        raise unittest.SkipTest("Requires the installed Microsoft David Desktop synthesis voice")
    result.check_returncode()
    with wave.open(BytesIO(result.stdout), "rb") as wav:
        assert wav.getsampwidth() == 2 and wav.getnchannels() == 1 and wav.getcomptype() == "NONE"
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        rate = wav.getframerate()
    if rate == shieldspeech.RATE:
        return samples.tobytes()
    positions = np.arange(len(samples) * shieldspeech.RATE // rate) * (rate / shieldspeech.RATE)
    return np.interp(positions, np.arange(len(samples)), samples).astype("<i2").tobytes()


@unittest.skipUnless(os.name == "nt", "Windows desktop recognizer fixture")
class OfflineSpeechTests(unittest.TestCase):
    def setUp(self):
        self.ctx = ExitStack()
        self.addCleanup(self.ctx.close)
        self.protected = self.ctx.enter_context(patch.object(shieldpolicy, "enabled", return_value=True))
        self.revision = self.ctx.enter_context(patch.object(shieldpolicy, "revision", return_value="fixture-a"))
        self.foundry = self.ctx.enter_context(patch.object(voice.Voice, "_ensure_model",
                                                          side_effect=AssertionError("Unexpected Foundry use")))
        self.ctx.enter_context(patch.object(voice.Voice, "_idle_unload"))
        self.audio = voice.Voice()
        self.ctx.enter_context(patch("voiceinput._staged", return_value=False))
        self.device = Mock()
        self.device.query_hostapis.return_value = ()
        self.ctx.enter_context(patch.dict(sys.modules, {"sounddevice": self.device}))

    def test_real_shared_transcribe_recognizes_local_tts(self):
        import winreg
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, shieldspeech._TOKEN)
        except FileNotFoundError:
            self.skipTest("US English Windows Desktop Speech is not installed")
        key.Close()
        pcm = synthetic_pcm()
        text = self.audio.transcribe(pcm).casefold()
        # Free dictation varies by installed engine and profile. Check both sides of the pause.
        self.assertTrue(_heard_before_pause(text), text)  # the first sentence was captured (exact words vary by engine)
        self.assertIn("sky is blue", text, text)
        self.device.InputStream.assert_not_called()
        # Drive the same start/stop paths as the mic button with only the synthesizer's PCM.
        self.audio.start()
        cb = self.device.InputStream.call_args.kwargs["callback"]
        data = np.frombuffer(pcm, dtype="<i2").reshape(-1, 1)
        for offset in range(0, len(data), 1600):
            block = data[offset:offset + 1600]
            cb(block, len(block), None, None)
        self.assertEqual(self.audio.stop()["text"].casefold(), text)
        self.assertEqual(self.audio.chunks, [])
        self.foundry.assert_not_called()

    def test_press_and_release_keeps_private_audio_local_across_toggle(self):
        pcm = synthetic_pcm()
        stream = self.device.InputStream.return_value
        with patch.object(shieldspeech, "require_available"), patch.object(shieldspeech, "transcribe",
                return_value="fixture transcript") as transcribe:
            self.assertEqual(self.audio.start(), {"recording": True})
            cb = self.device.InputStream.call_args.kwargs["callback"]
            data = np.frombuffer(pcm, dtype="<i2").reshape(-1, 1)
            cb(data, len(data), None, None)
            self.protected.return_value = False
            self.revision.return_value = "fixture-b"
            result = self.audio.stop()
            transcribe.assert_called_once_with(pcm)
        self.assertEqual(result["text"], "fixture transcript")
        self.assertEqual(self.audio.chunks, [])
        self.assertFalse(self.audio.status()["recording"])
        stream.close.assert_called_once()
        self.foundry.assert_not_called()

    def test_changed_unprotected_revision_stays_offline_and_capture_is_bounded(self):
        self.protected.return_value = False
        data = np.frombuffer(synthetic_pcm(), dtype="<i2").reshape(-1, 1)
        with patch.object(self.audio, "_warm_foundry"), patch.object(shieldspeech, "transcribe", return_value="ok") as local:
            self.audio.start()
            cb = self.device.InputStream.call_args.kwargs["callback"]
            for _ in range(2 + shieldspeech.MAX_FRAMES // len(data)):
                cb(data, len(data), None, None)
            self.revision.return_value = "fixture-after-on-off"
            self.assertEqual(self.audio.stop()["text"], "ok")
        self.assertEqual(len(local.call_args.args[0]), 2 * shieldspeech.MAX_FRAMES)
        self.assertEqual(self.audio.chunks, [])
        self.foundry.assert_not_called()

    def test_missing_engine_fails_before_recording_and_never_falls_back(self):
        with patch("winreg.OpenKey", side_effect=FileNotFoundError), patch.object(subprocess, "Popen") as launch:
            with self.assertRaisesRegex(shieldspeech.OfflineSpeechError, "US English Windows Desktop Speech"):
                self.audio.start()
            with self.assertRaisesRegex(shieldspeech.OfflineSpeechError, "US English Windows Desktop Speech"):
                self.audio.transcribe(b"\x00\x00")
            launch.assert_not_called()
        self.device.InputStream.assert_not_called()
        self.device.query_hostapis.assert_not_called()
        self.foundry.assert_not_called()

    def test_voice_and_phrase_check_select_same_shared_default_or_fallback(self):
        import devicechecks
        self.ctx.enter_context(patch.object(shieldspeech, "require_available"))
        self.device.PortAudioError = RuntimeError
        mme = {"name": "MME", "default_input_device": 1}
        wasapi = {"name": "Windows WASAPI", "default_input_device": 0}
        # Query each time, since the user can change the system default between presses.
        for metadata, expected in [
            ((mme, wasapi), 0), ((mme, dict(wasapi, default_input_device=9)), 9),
            ((mme,), None), ((mme, dict(wasapi, default_input_device=-1)), None),
            (RuntimeError("Host lookup failed"), None)
        ]:
            with self.subTest(metadata=metadata):
                self.device.reset_mock()
                self.device.query_hostapis.side_effect = [metadata, metadata]
                devicechecks._mic_stream("raw callback")
                self.audio.start()
                self.audio.start()  # A repeated press keeps the already-open stream.
                self.audio.stop()
                self.assertEqual(self.device.query_hostapis.call_count, 2)
                self.device.RawInputStream.assert_called_once()
                self.device.InputStream.assert_called_once()
                stream = self.device.InputStream.return_value
                stream.start.assert_called_once_with()
                stream.close.assert_called_once_with()
                raw_options = dict(self.device.RawInputStream.call_args.kwargs)
                voice_options = dict(self.device.InputStream.call_args.kwargs)
                self.assertEqual(raw_options.pop("callback"), "raw callback")
                self.assertTrue(callable(voice_options.pop("callback")))
                options = {"samplerate": 16000, "dtype": "int16", "channels": 1, "blocksize": 1600}
                if expected is None:
                    self.device.WasapiSettings.assert_not_called()
                else:
                    options.update(device=expected, extra_settings=self.device.WasapiSettings.return_value)
                    self.assertEqual(self.device.WasapiSettings.call_count, 2)
                    for call in self.device.WasapiSettings.call_args_list:
                        self.assertEqual(call.kwargs, {"exclusive": False, "auto_convert": True})
                self.assertEqual(voice_options, options)
                self.assertEqual(raw_options, options)

    def test_selected_input_failures_never_open_a_second_capture(self):
        import devicechecks
        self.ctx.enter_context(patch.object(shieldspeech, "require_available"))
        self.device.query_hostapis.return_value = [{"name": "Windows WASAPI", "default_input_device": 7}]
        self.device.RawInputStream.side_effect = OSError("Raw input unavailable")
        with self.assertRaisesRegex(OSError, "Raw input unavailable"):
            devicechecks._mic_stream("callback")
        self.device.RawInputStream.assert_called_once()
        self.device.InputStream.assert_not_called()

        self.device.InputStream.side_effect = OSError("Microphone denied")
        with self.assertRaisesRegex(OSError, "Microphone denied"):
            self.audio.start()
        self.device.InputStream.assert_called_once()
        self.assertFalse(self.audio.status()["recording"])
        self.assertEqual(self.device.query_hostapis.call_count, 2)

        self.device.InputStream.reset_mock(side_effect=True)
        stream = self.device.InputStream.return_value
        stream.start.side_effect = OSError("Microphone busy")
        with self.assertRaisesRegex(OSError, "Microphone busy"):
            self.audio.start()
        self.device.InputStream.assert_called_once()
        stream.start.assert_called_once_with()
        stream.close.assert_called_once_with()
        self.assertFalse(self.audio.status()["recording"])
        self.assertEqual(self.audio.chunks, [])
        self.foundry.assert_not_called()

    def test_bad_pcm_never_starts_a_process(self):
        with patch.object(subprocess, "Popen") as launch:
            for pcm in [b"", b"x", bytes(2 * shieldspeech.MAX_FRAMES + 2), "filename.wav"]:
                with self.assertRaisesRegex(shieldspeech.OfflineSpeechError, "PCM16"):
                    shieldspeech.transcribe(pcm)
            launch.assert_not_called()

    @unittest.skipUnless(_NATIVE_BUILD.is_file(), "Build capy-speech --release to compare engines")
    def test_native_and_compatibility_consume_same_complete_stream(self):
        pcm = synthetic_pcm()
        missing = Path(self.enterContext(tempfile.TemporaryDirectory())) / "unstaged.exe"
        samples = {"native": [], "powershell": []}
        rounds = 5 if os.getenv("CAPY_SPEECH_BENCHMARK") == "1" else 1
        for i in range(rounds):
            replies = []
            variants = [("native", _NATIVE_BUILD), ("powershell", missing)]
            for name, path in variants[::1 if i % 2 == 0 else -1]:
                with patch.object(shieldspeech, "_NATIVE", path):
                    command = Path(shieldspeech._command()[0])
                    self.assertEqual(command.name, "capy-speech.exe" if name == "native" else "powershell.exe")
                    start = time.perf_counter()
                    replies.append(self.audio.transcribe(pcm))
                    samples[name].append(1000 * (time.perf_counter() - start))
            self.assertEqual(*replies)
            self.assertTrue(_heard_before_pause(replies[0].casefold()), replies[0])
            self.assertIn("sky is blue", replies[0].casefold())
        if rounds > 1:
            print("Synthetic utterance median ms", {k: round(statistics.median(v), 1) for k, v in samples.items()})
        self.device.InputStream.assert_not_called()
        self.foundry.assert_not_called()

    @unittest.skipUnless(_NATIVE_BUILD.is_file(), "Build capy-speech --release for worker IPC")
    def test_native_input_bounds_silence_and_explicit_process_cancel(self):
        for sample, expected in [(b"", 1), (b"x", 1), (bytes(2 * shieldspeech.MAX_FRAMES + 2), 1),
                                 (bytes(2 * shieldspeech.RATE), 0)]:
            res = subprocess.run([str(_NATIVE_BUILD)], input=sample, capture_output=True, timeout=10,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual((res.returncode, res.stdout, res.stderr), (expected, b"", b""))
        with subprocess.Popen([str(_NATIVE_BUILD)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
            proc.stdin.write(b"\0\0")
            proc.stdin.flush()
            proc.kill()  # The one child created above; its input has no end-of-stream yet.
            out, err = proc.communicate(timeout=5)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual((out, err), (b"", b""))

    @unittest.skipUnless(_NATIVE_BUILD.is_file(), "Build capy-speech --release for engine identity")
    def test_native_refuses_wrong_systemroot_expansion_before_input(self):
        with tempfile.TemporaryDirectory() as temp:
            env = dict(os.environ, SystemRoot=temp)
            with subprocess.Popen([str(_NATIVE_BUILD)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                try:
                    self.assertEqual(proc.wait(timeout=5), 2)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                self.assertEqual(proc.communicate(timeout=5), (b"", b""))

    def test_watchdog_reaps_child_with_blocked_stdin(self):
        pcm = synthetic_pcm()
        children = []
        popen = subprocess.Popen

        def launch(*args, **kwargs):
            self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
            self.assertIs(kwargs["stdin"], subprocess.PIPE)
            self.assertIs(kwargs["stderr"], subprocess.DEVNULL)
            child = popen(*args, **kwargs)
            children.append(child)
            return child

        sleeper = [sys.executable, "-I", "-B", "-c", "import time; time.sleep(30)"]
        with patch.object(shieldspeech, "_command", return_value=sleeper), patch.object(shieldspeech, "_TIMEOUT", 0.25), \
                patch.object(shieldspeech, "require_available"), patch.object(subprocess, "Popen", side_effect=launch):
            with self.assertRaises(shieldspeech.OfflineSpeechError):
                self.audio.transcribe(pcm)
        self.assertIsNotNone(children[0].returncode)
        self.assertTrue(children[0].stdin.closed and children[0].stdout.closed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
