"""Offline dictation on macOS: Apple's on-device speech recognizer (Speech framework), the Mac counterpart of the
Windows Desktop Speech engine that Shield uses on Windows.

Recognition is forced on-device (requiresOnDeviceRecognition), so audio never leaves the Mac; if this Mac can't
recognise offline (no on-device model for the language yet), it says so instead of falling back to Apple's servers.
macOS asks once for Speech Recognition permission (for "Capy Space", whose Info.plist explains why).
"""
from __future__ import annotations

import os
import tempfile
import threading
import wave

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
