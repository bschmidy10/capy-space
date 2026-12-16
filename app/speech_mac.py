"""Offline dictation on macOS: Apple's on-device speech recognizer (Speech framework), the Mac counterpart of the
Windows Desktop Speech engine that Shield uses on Windows.

Recognition is forced on-device (requiresOnDeviceRecognition), so audio never leaves the Mac; if this Mac can't
recognise offline (no on-device model for the language yet), it says so instead of falling back to Apple's servers.
macOS asks once for Speech Recognition permission (for "Capy Space", whose Info.plist explains why).
"""
from __future__ import annotations

import os
import queue
import tempfile
import threading
import time
import wave
from macpool import pooled

_WAIT = 75
_LOCALE = "en-US"


class Unavailable(RuntimeError):
    pass


def _recognizer():
    try:
        import Foundation
        import Speech
    except ImportError:
        raise Unavailable("Offline dictation needs the Speech framework bindings (pyobjc-framework-Speech).") from None
    recognizer = Speech.SFSpeechRecognizer.alloc().initWithLocale_(Foundation.NSLocale.localeWithLocaleIdentifier_(_LOCALE))
    if recognizer is None or not recognizer.supportsOnDeviceRecognition():
        raise Unavailable("This Mac has no on-device speech model for English yet. Download it in System Settings > "
                          "Keyboard > Dictation, or turn Shield off to use Capy's own speech model.")
    # Results arrive on this queue; the default (the main queue) never runs in Capy's server process.
    recognizer.setQueue_(Foundation.NSOperationQueue.alloc().init())
    return Speech, recognizer


def _authorized(Speech) -> bool:
    status = Speech.SFSpeechRecognizer.authorizationStatus()
    if status == Speech.SFSpeechRecognizerAuthorizationStatusAuthorized:
        return True
    if status != Speech.SFSpeechRecognizerAuthorizationStatusNotDetermined:
        return False
    done, box = threading.Event(), {}

    def answered(result):
        box["status"] = result
        done.set()
    Speech.SFSpeechRecognizer.requestAuthorization_(answered)
    done.wait(120)
    return box.get("status") == Speech.SFSpeechRecognizerAuthorizationStatusAuthorized


def require_available():
    Speech, _ = _recognizer()
    if not _authorized(Speech):
        raise Unavailable("Capy Space isn't allowed to use Speech Recognition. Turn it on in System Settings > "
                          "Privacy & Security > Speech Recognition.")


@pooled
def transcribe(pcm: bytes, rate: int = 16000) -> str:
    """Mono PCM16 little-endian -> text, on this Mac only."""
    import Foundation

    Speech, recognizer = _recognizer()
    if not _authorized(Speech):
        raise Unavailable("Capy Space isn't allowed to use Speech Recognition.")
    fd, path = tempfile.mkstemp(suffix=".wav")  # mkstemp: 0600, in the user's private temp folder
    try:
        with os.fdopen(fd, "wb") as raw, wave.open(raw, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(pcm)
        request = Speech.SFSpeechURLRecognitionRequest.alloc().initWithURL_(Foundation.NSURL.fileURLWithPath_(path))
        request.setRequiresOnDeviceRecognition_(True)
        request.setShouldReportPartialResults_(False)
        done, box = threading.Event(), {}

        def handler(result, error):
            if error is not None:
                box["error"] = str(error.localizedDescription())
                done.set()
            elif result is not None and result.isFinal():
                box["text"] = str(result.bestTranscription().formattedString())
                done.set()
        task = recognizer.recognitionTaskWithRequest_resultHandler_(request, handler)
        if not done.wait(_WAIT):
            task.cancel()
            raise Unavailable("Speech recognition took too long.")
        if "error" in box and "text" not in box:
            # "No speech detected" is an error in the Speech framework; treat it as an empty transcript.
            if "no speech" in box["error"].lower():
                return ""
            raise Unavailable(f"Speech recognition failed: {box['error']}")
        return box.get("text", "").strip()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# --------------------------------------------------------------------------- live (streaming) recognition

def _bare(word: str) -> str:
    return "".join(c for c in word.lower() if c.isalnum())


class _Result:
    """The shape meetings.py and voice.py read from a Foundry Local live session: is_final, content[0].text."""
    def __init__(self, text: str, final: bool = False):
        self.is_final = final
        self.content = [type("Part", (), {"text": text})()]


class LiveSession:
    """On-device streaming recognition with the same calls as Foundry Local's live transcription session:
    settings.sample_rate / channels / language, start(), append(pcm16 bytes), get_stream(), stop().

    get_stream() yields text as it becomes stable (the newest two words can still change, so they're held back
    until the next result or the end), each piece starting with a space."""

    HOLD_BACK = 2

    def __init__(self):
        self.settings = type("Settings", (), {"sample_rate": 16000, "channels": 1, "language": None})()
        self._results = None
        self._request = None
        self._task = None
        self._format = None
        self._emitted = 0
        self._said: list[str] = []
        self._ended = threading.Event()

    def start(self):
        import queue

        import AVFoundation
        import Foundation
        import Speech

        language = self.settings.language or _LOCALE
        recognizer = Speech.SFSpeechRecognizer.alloc().initWithLocale_(
            Foundation.NSLocale.localeWithLocaleIdentifier_(language))
        if recognizer is None or not recognizer.supportsOnDeviceRecognition():
            raise Unavailable(f"This Mac has no on-device speech model for {language}.")
        recognizer.setQueue_(Foundation.NSOperationQueue.alloc().init())
        if not _authorized(Speech):
            raise Unavailable("Capy Space isn't allowed to use Speech Recognition.")
        self._results = queue.Queue()
        self._format = AVFoundation.AVAudioFormat.alloc().initWithCommonFormat_sampleRate_channels_interleaved_(
            AVFoundation.AVAudioPCMFormatFloat32, float(self.settings.sample_rate), 1, False)
        request = Speech.SFSpeechAudioBufferRecognitionRequest.alloc().init()
        request.setRequiresOnDeviceRecognition_(True)
        request.setShouldReportPartialResults_(True)
        if hasattr(request, "setAddsPunctuation_"):
            request.setAddsPunctuation_(True)
        self._request = request

        def handler(result, error):
            if result is not None:
                self._deliver(str(result.bestTranscription().formattedString()), bool(result.isFinal()))
            if error is not None or (result is not None and result.isFinal()):
                self._ended.set()
                self._results.put(None)
        self._task = recognizer.recognitionTaskWithRequest_resultHandler_(request, handler)

    def _deliver(self, text: str, final: bool):
        words = text.split()
        # After a long pause some macOS versions start the transcript over: a shorter text that no longer begins with
        # what was already said is new speech, not a correction.
        if self._said and words and len(words) < len(self._said) and _bare(words[0]) != _bare(self._said[0]):
            self._said, self._emitted = [], 0
        stable = words if final else words[:max(0, len(words) - self.HOLD_BACK)]
        if len(stable) > self._emitted:
            self._results.put(_Result(" " + " ".join(stable[self._emitted:])))
            self._emitted = len(stable)
            self._said = stable

    @pooled
    def append(self, pcm: bytes):
        import AVFoundation
        import numpy as np

        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if not len(samples) or self._request is None:
            return
        buffer = AVFoundation.AVAudioPCMBuffer.alloc().initWithPCMFormat_frameCapacity_(self._format, len(samples))
        buffer.setFrameLength_(len(samples))
        channel = buffer.floatChannelData()[0]
        try:
            np.frombuffer(channel.as_buffer(len(samples)), dtype=np.float32)[:] = samples
        except (AttributeError, TypeError, ValueError):  # older PyObjC: no writable buffer view
            for i, value in enumerate(samples.tolist()):
                channel[i] = value
        self._request.appendAudioPCMBuffer_(buffer)

    def get_stream(self):
        while True:
            item = self._results.get()
            if item is None:
                return
            yield item

    def stop(self):
        if self._request is not None:
            self._request.endAudio()
        if not self._ended.wait(5) and self._task is not None:
            self._task.cancel()
            self._results.put(None)


class RollingSession:
    """A LiveSession that hands over to a fresh one every ROLL_SECONDS, so meetings and captions can run for hours
    without the recognizer holding one ever-growing transcript. Same calls as LiveSession; one result stream."""

    ROLL_SECONDS = 55

    def __init__(self, factory=None):
        self._factory = factory or LiveSession
        self.settings = type("Settings", (), {"sample_rate": 16000, "channels": 1, "language": None})()
        self._out: "queue.Queue" = queue.Queue()
        self._lock = threading.Lock()
        self._inner = None
        self._opened = 0.0
        self._pumps: list[threading.Thread] = []
        self._stopped = False

    def _open(self):
        session = self._factory()
        session.settings = self.settings
        session.start()
        pump = threading.Thread(target=self._pump, args=(session,), daemon=True, name="speech-pump")
        pump.start()
        self._pumps.append(pump)
        self._inner, self._opened = session, time.monotonic()

    def _pump(self, session):
        for result in session.get_stream():
            self._out.put(result)

    def start(self):
        with self._lock:
            self._open()

    def append(self, pcm: bytes):
        with self._lock:
            if self._stopped or self._inner is None:
                return
            if time.monotonic() - self._opened > self.ROLL_SECONDS:
                old = self._inner
                self._open()
                threading.Thread(target=old.stop, daemon=True).start()  # its last words still arrive
            self._inner.append(pcm)

    def get_stream(self):
        while True:
            try:
                item = self._out.get(timeout=0.2)
            except queue.Empty:
                if self._stopped and not any(p.is_alive() for p in self._pumps):
                    return
                continue
            yield item

    def stop(self):
        with self._lock:
            self._stopped = True
            inner = self._inner
        if inner is not None:
            inner.stop()


class LiveModel:
    """Stands in for the Foundry Local speech model on a Mac (voice.py, meetings.py, live captions)."""

    def get_audio_client(self):
        return self

    def create_live_transcription_session(self):
        return RollingSession()

    def unload(self):
        pass
