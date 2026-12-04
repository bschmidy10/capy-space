"""Compare the pinned SAPI wake grammar with the shipped System.Speech grammar on memory streams."""
import base64
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch, Mock
import wave

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import shieldspeech

WORKER = APP.parent / "native/target/release/capy-speech.exe"


def powershell(code, data=b""):
    command = base64.b64encode(("$ErrorActionPreference='Stop'\nAdd-Type -AssemblyName System.Speech\n" + code)
                               .encode("utf-16-le")).decode("ascii")
    ps = shieldspeech._system_directory() / "WindowsPowerShell/v1.0/powershell.exe"
    return subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                          input=data, capture_output=True, check=True, timeout=25,
                          creationflags=subprocess.CREATE_NO_WINDOW).stdout


def synthetic(text):
    assert text in ("hey recall", "okay recall", "hey cappy space", "the sun is shining today", "open the blue folder")
    script = r"""
$m=[IO.MemoryStream]::new()
$s=[System.Speech.Synthesis.SpeechSynthesizer]::new()
try {
    $s.SelectVoice('Microsoft Zira Desktop')
    $fmt=[System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000,16,1)
    $s.SetOutputToAudioStream($m,$fmt)
    $s.Speak('PHRASE')
    $s.SetOutputToNull()
    $buf=$m.ToArray()
    [Console]::OpenStandardOutput().Write($buf,0,$buf.Length)
} finally { $s.Dispose(); $m.Dispose() }
"""
    return powershell(script.replace("PHRASE", text)) + bytes(32000)


def original(pcm):
    # Reuse the shipped grammar construction only. The explicit wave stream is the sole input.
    legacy = (APP / "wakeword.ps1").read_text(encoding="utf-8-sig")
    grammar = legacy[legacy.index("$c = New-Object"):legacy.index("$r.SetInputToDefaultAudioDevice()")]
    header = r"""
$r = New-Object System.Speech.Recognition.SpeechRecognitionEngine ([Globalization.CultureInfo]'en-US')
$r.UpdateRecognizerSetting('AdaptationOn',0)
"""
    recognize = r"""
$m=[IO.MemoryStream]::new()
try {
    [Console]::OpenStandardInput().CopyTo($m)
    $m.Position=0
    $r.SetInputToWaveStream($m)
    while ($res=$r.Recognize()) {
        if ($res.Grammar.Name -eq 'wake' -and $res.Confidence -ge 0.80) {
            [Console]::Out.WriteLine($res.Text.ToLowerInvariant())
        }
    }
} finally { $r.Dispose(); $m.Dispose() }
"""
    memory = BytesIO()
    with wave.open(memory, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(pcm)
    return powershell(header + grammar + recognize, memory.getvalue()).decode().splitlines()


@unittest.skipUnless(sys.platform == "win32" and WORKER.is_file(), "Build the ARM64 capy-speech worker")
class WakeTests(unittest.TestCase):
    def native(self, pcm):
        result = subprocess.run([str(WORKER), "--wake-pcm"], input=pcm, capture_output=True, timeout=25,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.decode("ascii").splitlines()
        self.assertEqual(lines[0], "READY")
        words = []
        for line in lines[1:]:
            marker, confidence, phrase = line.split(" ", 2)
            self.assertEqual(marker, "WAKE")
            self.assertGreaterEqual(float(confidence), 0.80)
            words.append(phrase)
        return words

    def test_wake_phrases_and_ordinary_speech_match_compatibility(self):
        positives = []
        for phrase in ("hey recall", "okay recall", "hey cappy space", "the sun is shining today", "open the blue folder"):
            with self.subTest(phrase=phrase):
                pcm = synthetic(phrase)
                legacy = original(pcm)
                actual = self.native(pcm)
                self.assertEqual(actual, legacy)
                if phrase.startswith(("hey", "okay")):
                    positives.extend(actual)
                else:
                    self.assertEqual(actual, [])
        self.assertGreaterEqual(len(positives), 2)

    def test_launch_supervisor_retains_pipe_and_failure_never_opens_compatibility(self):
        self.enterContext(patch.object(shieldspeech, "_dictation_only", return_value=False))
        for native in (True, False):
            command = ["fixture-worker.exe"] if native else ["fixture-powershell.exe", "-File", "fixture-utterance.ps1"]
            child = Mock()
            with patch.object(shieldspeech, "_command", return_value=command), \
                 patch.object(shieldspeech.shieldpolicy, "require_local_storage_path"), \
                 patch.object(subprocess, "Popen", return_value=child) as start:
                self.assertIs(shieldspeech.start_wake_listener(), child)
            args, kwargs = start.call_args
            if native:
                self.assertEqual(args[0], ["fixture-worker.exe", "--wake"])
                self.assertEqual(kwargs["stdin"], subprocess.PIPE)
                child.stdin.buffer.write.assert_called_once_with(b"LISTEN\n")
                child.stdin.close.assert_not_called()
            else:
                self.assertEqual(Path(args[0][-1]).name, "wakeword.ps1")
                self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        with patch.object(shieldspeech, "_command", return_value=["fixture-worker.exe"]), \
             patch.object(subprocess, "Popen", return_value=child) as start:
            child.stdin.buffer.write.side_effect = BrokenPipeError()
            with self.assertRaises(BrokenPipeError):
                shieldspeech.start_wake_listener()
            start.assert_called_once()
            child.kill.assert_called_once()
            child.wait.assert_called_once()

    def test_silence_rejection_and_closed_supervisor_do_not_request_a_device(self):
        self.assertEqual(self.native(bytes(32000)), [])
        for args, data in [(["--wake-pcm"], b"\x00"), (["--wake"], b""), (["--wake"], b"INVALID"),
                           (["--wake", "--unexpected"], b"")]:
            result = subprocess.run([str(WORKER), *args], input=data, capture_output=True, timeout=5,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
