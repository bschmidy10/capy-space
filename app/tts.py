"""Capy Space natural voice: Kokoro-82M (Apache-2.0) on the CPU via onnxruntime - ~3x faster than real time with 8 threads.

Speaker.say(text) speaks sentence by sentence (the first words start while later sentences are still being made);
Speaker.stop() cuts it off at once (barge-in). wav_bytes(text) returns audio for the hub to play in the browser.
"""
from __future__ import annotations

import importlib.util
import io
import queue
import re
import sys
import threading
import time
import wave
from osenv import profile_root

import numpy as np

ROOT = profile_root()
MODEL = ROOT / "models" / "kokoro" / "kokoro-v1.0.onnx"
VOICES = ROOT / "models" / "kokoro" / "voices-v1.0.bin"
_k = None
_klock = threading.Lock()


def available() -> bool:
    """The voice files are installed and so is kokoro-onnx (requirements-macos.txt on a Mac; set up by hand on Windows)."""
    if not (MODEL.exists() and VOICES.exists()):
        return False
    try:
        return importlib.util.find_spec("kokoro_onnx") is not None
    except (ImportError, ValueError):
        return False


def _kokoro():
    global _k
    with _klock:
        if _k is None:
            import onnxruntime as ort
            from kokoro_onnx import Kokoro
            so = ort.SessionOptions()
            if sys.platform != "darwin":
                so.intra_op_num_threads = 8  # measured: 8 threads ~3x real time on Snapdragon X Elite; 12 was slower
            # A Mac keeps onnxruntime's default: 5.9x real time on an M3 Pro vs 5.4x with 8 threads and 4.8x with
            # CoreML, which takes under half the graph and loads ten times slower.
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            sess = ort.InferenceSession(str(MODEL), so, providers=["CPUExecutionProvider"])
            _k = Kokoro.from_session(sess, str(VOICES))
            _k.create("Ready.", voice="af_heart", lang="en-us")  # warm-up
        return _k


def voices() -> list[str]:
    return _kokoro().get_voices() if available() else []


def clean(text: str) -> str:
    text = re.sub(r"\[\d+(?:\s*,\s*\d+)*\]|\[\\?#\d+\]", "", text)          # citations
    text = re.sub(r"```.*?```", " (code omitted) ", text, flags=re.S)
    text = re.sub(r"[*_`#>|]+", " ", text)
    text = re.sub(r"https?://\S+", "a link", text)
    return re.sub(r"\s+", " ", text).strip()


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", clean(text))
    out, cur = [], ""
    for p in parts:  # merge very short bits so the voice doesn't sound choppy
        cur = f"{cur} {p}".strip()
        if len(cur) > 40:
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def synth(text: str, voice: str = "af_heart", speed: float = 1.0, lang: str = "en-us"):
    samples, sr = _kokoro().create(text[:600], voice=voice, speed=speed, lang=lang)
    return samples.astype(np.float32), sr


def wav_bytes(text: str, voice: str = "af_heart", speed: float = 1.0) -> bytes:
    s, sr = synth(clean(text), voice, speed)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(s, -1, 1) * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


class Speaker:
    """Pipelined: one thread makes audio, another plays it; stop() empties both at once."""

    def __init__(self):
        self.voice, self.speed = "af_heart", 1.0
        self._gen = 0
        self.speaking = False
        self._q: queue.Queue = queue.Queue()
        threading.Thread(target=self._player, daemon=True, name="tts-play").start()

    def say(self, text: str, gen: int | None = None):
        """Queue text; returns the generation id (stop() bumps it and drops anything older)."""
        g = self._gen if gen is None else gen
        for s in sentences(text):
            if g != self._gen:
                break
            try:
                audio, sr = synth(s, self.voice, self.speed)
            except Exception:
                continue
            self._q.put((g, audio, sr))
        return g

    def stop(self):
        self._gen += 1
        import sounddevice as sd
        try:
            sd.stop()
        except Exception:
            pass

    def busy(self) -> bool:
        return self.speaking or not self._q.empty()

    def _player(self):
        import sounddevice as sd
        while True:
            g, audio, sr = self._q.get()
            if g != self._gen:
                continue
            self.speaking = True
            try:
                sd.play(audio, sr)
                dur = len(audio) / sr
                t0 = time.time()
                while time.time() - t0 < dur + 0.05:
                    if g != self._gen:
                        sd.stop()
                        break
                    time.sleep(0.03)
            finally:
                self.speaking = not self._q.empty()


SPEAKER: Speaker | None = None


def speaker() -> Speaker:
    global SPEAKER
    if SPEAKER is None:
        SPEAKER = Speaker()
    return SPEAKER
