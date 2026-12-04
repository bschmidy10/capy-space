"""Push-to-talk, up to 60 seconds. Shield uses Windows Desktop Speech.
Foundry ASR is available with Shield off and unloads after ten idle minutes.
"""
from __future__ import annotations

import shieldpolicy
import shieldspeech
from voiceinput import voice_stream

import logging
import re
import sys
import threading
import time
import warnings

import numpy as np

warnings.filterwarnings("ignore", category=DeprecationWarning)
log = logging.getLogger("voice")
TAG = re.compile(r"\s*<[a-z]{2,3}(?:-[A-Za-z0-9]{2,4})?>\s*")
RATE = shieldspeech.RATE


class Voice:
    def __init__(self):
        self.lock = threading.Lock()
        self.stream = None
        self._foundry_revision = None
        self.chunks: list[bytes] = []
        self.level = 0.0
        self.started = 0.0
        self.model = None
        self.last_used = 0.0
        threading.Thread(target=self._idle_unload, daemon=True).start()

    # ---- recording
    def start(self) -> dict:
        with self.lock:
            if self.stream:
                return {"recording": True}
            revision = shieldpolicy.revision()
            foundry_revision = None if shieldpolicy.enabled() else revision
            if foundry_revision is None:
                shieldspeech.require_available()

            self.chunks, self.level, self.started = [], 0.0, time.time()
            remaining = shieldspeech.MAX_FRAMES

            def receive(data, discontinuity):
                nonlocal remaining
                count = min(remaining, len(data) // 2)
                if count:
                    chunk = data[:count * 2]
                    self.chunks.append(chunk)
                    remaining -= count
                    self.level = float(np.abs(np.frombuffer(chunk, np.int16).astype(np.int32)).mean() / 3000)

                return remaining > 0

            self.stream = voice_stream(receive)
            try:
                self.stream.start()
            except Exception:
                try:
                    self.stream.close()
                finally:
                    self.stream = None
                    self.chunks.clear()
                    self.level = 0.0
                raise
            self._foundry_revision = foundry_revision
            if foundry_revision is not None:
                threading.Thread(target=self._warm_foundry, args=(revision,), daemon=True).start()
        return {"recording": True}

    def stop(self) -> dict:
        with self.lock:
            if not self.stream:
                return {"text": "", "error": "not recording"}
            try:
                self.stream.stop()
                pcm = b"".join(self.chunks)
                revision = self._foundry_revision
            finally:
                try:
                    self.stream.close()
                finally:
                    self.stream = None
                    self._foundry_revision = None
                    self.chunks.clear()
                    self.level = 0.0
        dur = len(pcm) / 2 / RATE
        if dur < 0.3:
            return {"text": "", "seconds_audio": round(dur, 2), "error": "too short"}
        t = time.time()
        try:
            # Audio captured with Shield on stays on the desktop engine even after a toggle.
            text = shieldspeech.transcribe(pcm) if revision is None else self.transcribe(pcm, revision=revision)
        except shieldspeech.OfflineSpeechError as exc:
            return {"text": "", "seconds_audio": round(dur, 1), "error": str(exc)}
        return {"text": text, "seconds_audio": round(dur, 1), "seconds": round(time.time() - t, 2)}

    def status(self) -> dict:
        return {"recording": bool(self.stream), "level": round(min(1.0, self.level), 2),
                "elapsed": round(time.time() - self.started, 1) if self.stream else 0}

    # ---- speech to text
    def _warm_foundry(self, revision):
        try:
            self._ensure_model(revision)
        except PermissionError:
            return  # Shield changed while the warm-up was queued.

    def _ensure_model(self, revision=None):
        with self.lock:
            revision = shieldpolicy.require_unprotected(revision)
            if self.model is None and sys.platform == "darwin":
                # macOS: Apple's on-device recognizer streams like the Foundry model (speech_mac.LiveModel)
                import speech_mac
                self.model = speech_mac.LiveModel()
            if self.model is None:
                from foundry_local_sdk import Configuration, FoundryLocalManager
                try:
                    FoundryLocalManager.initialize(Configuration(app_name="MyRecall"))
                except Exception:
                    pass  # already initialised in this process
                shieldpolicy.require_unprotected(revision)
                m = FoundryLocalManager.instance.catalog.get_model("nemotron-3.5-asr-streaming-0.6b")
                shieldpolicy.require_unprotected(revision)
                m.load()
                self.model = m
            self.last_used = time.time()
            return self.model

    def transcribe(self, pcm: bytes, *, revision=None) -> str:
        current = shieldpolicy.revision()
        if shieldpolicy.enabled() or (revision is not None and revision != current) or sys.platform == "darwin":
            return shieldspeech.transcribe(pcm)  # on a Mac, always Apple's on-device recognizer
        revision = current
        model = self._ensure_model(revision)
        shieldpolicy.require_unprotected(revision)
        s = model.get_audio_client().create_live_transcription_session()
        s.settings.sample_rate, s.settings.channels = RATE, 1
        s.start()

        def feed():
            step = RATE // 5 * 2  # 200 ms chunks, as fast as the model takes them
            try:
                for i in range(0, len(pcm), step):
                    shieldpolicy.require_unprotected(revision)
                    s.append(pcm[i:i + step])
                shieldpolicy.require_unprotected(revision)
                s.append(b"\x00" * RATE * 2)  # 1 s of silence flushes the last words
                time.sleep(0.2)
            except PermissionError:
                pass
            finally:
                s.stop()

        threading.Thread(target=feed, daemon=True).start()
        out = "".join(r.content[0].text for r in s.get_stream() if not r.is_final)
        shieldpolicy.require_unprotected(revision)
        self.last_used = time.time()
        return " ".join(TAG.sub(" ", out).split())

    def _idle_unload(self):
        while True:
            time.sleep(60)
            with self.lock:
                if self.model is not None and not self.stream and time.time() - self.last_used > 600:
                    try:
                        self.model.unload()
                    except Exception:
                        pass
                    self.model = None
                    log.info("speech model unloaded (idle)")


VOICE = Voice()
