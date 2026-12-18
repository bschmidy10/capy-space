"""Who said what in meeting notes: tell voices apart on one audio track, on this device.

A meeting track ("Others" on a call, or the microphone in an in-person meeting) can carry several people. Each
transcript line's audio is turned into a voice print by CAM++ (3D-Speaker, Apache-2.0, about 28 MB, CPU only), and
lines whose prints match get the same label: "Speaker 1", "Speaker 2"... Labels appear live and are settled once
more when the recording stops, with every line of the meeting in view.

Privacy: audio stays in memory only as long as the line it belongs to, and voice prints are never saved: they live
in RAM until the meeting stops, then only the labels are kept. Without the model file the feature is simply off and
the track keeps its single label.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np

log = logging.getLogger("speakers")
RATE = 16000
MODEL_DIR = "speaker-campplus"
MODEL_FILE = "campplus_sv_en_voxceleb_16k.onnx"
MIN_SECONDS = 0.8      # shorter lines say too little about the voice; they follow the nearest voice heard so far
MAX_SECONDS = 12.0     # longer lines: the last 12 s is plenty for a print and keeps each embedding quick
MAX_SPEAKERS = 8
SAME = 0.50            # cosine similarity above which a line joins a voice heard so far (live)
MERGE = 0.45           # average similarity above which two groups are one voice when the meeting is settled

_root: Path | None = None
_lock = threading.Lock()
_session = None
_failed = False


def configure(models_dir: Path):
    global _root
    _root = Path(models_dir)


def model_path() -> Path | None:
    return _root / MODEL_DIR / MODEL_FILE if _root else None


def available() -> bool:
    p = model_path()
    return bool(p and p.is_file() and not _failed)


def _model():
    global _session, _failed
    with _lock:
        if _session is None and not _failed:
            try:
                import onnxruntime as ort
                import shieldpolicy
                path = model_path()
                shieldpolicy.require_local_path(path)
                ort.disable_telemetry_events()
                so = ort.SessionOptions()
                so.intra_op_num_threads = 2
                _session = ort.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])
            except Exception as e:  # missing onnxruntime, unreadable model: run without voice labels
                log.warning("voice labels are off: %s", e)
                _failed = True
        return _session


# --------------------------------------------------------------------------- Kaldi-compatible log-mel filter bank

_FRAME, _SHIFT, _NFFT, _MELS = 400, 160, 512, 80


def _mel_bank() -> np.ndarray:
    mel = lambda f: 1127.0 * np.log(1.0 + f / 700.0)
    lo, hi = mel(20.0), mel(RATE / 2)
    edges = lo + (hi - lo) / (_MELS + 1) * np.arange(_MELS + 2)
    freqs = mel(np.arange(_NFFT // 2) * RATE / _NFFT)
    bank = np.zeros((_MELS, _NFFT // 2 + 1), np.float32)
    for i in range(_MELS):
        left, centre, right = edges[i], edges[i + 1], edges[i + 2]
        up = (freqs - left) / (centre - left)
        down = (right - freqs) / (right - centre)
        bank[i, :_NFFT // 2] = np.maximum(0.0, np.minimum(up, down))
    return bank


_BANK = _mel_bank()
_WINDOW = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(_FRAME) / (_FRAME - 1))) ** 0.85  # Povey window


def fbank(samples: np.ndarray) -> np.ndarray:
    """80 log-mel energies per 10 ms, as Kaldi computes them (no dither), with the mean taken off each bin."""
    x = np.asarray(samples, np.float32)
    n = 1 + (len(x) - _FRAME) // _SHIFT
    if n < 1:
        return np.zeros((0, _MELS), np.float32)
    idx = np.arange(_FRAME)[None, :] + _SHIFT * np.arange(n)[:, None]
    frames = x[idx].astype(np.float64)
    frames -= frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    frames[:, 0] -= 0.97 * frames[:, 0]
    frames *= _WINDOW
    power = np.abs(np.fft.rfft(frames, _NFFT)) ** 2
    feats = np.log(np.maximum(power.astype(np.float32) @ _BANK.T, np.finfo(np.float32).eps))
    return (feats - feats.mean(axis=0, keepdims=True)).astype(np.float32)


def voice_print(pcm: bytes) -> np.ndarray | None:
    """A unit-length voice print for 16 kHz mono int16 audio, or None if it's too short, silent or the model is off."""
    x = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
    if len(x) < MIN_SECONDS * RATE or float(np.abs(x).mean()) < 1e-4:
        return None
    x = x[-int(MAX_SECONDS * RATE):]
    session = _model() if available() else None
    if session is None:
        return None
    v = session.run(None, {"x": fbank(x)[None]})[0][0]
    norm = float(np.linalg.norm(v))
    return v / norm if norm > 0 else None


# --------------------------------------------------------------------------- grouping lines into voices


class Voices:
    """Live labels for one track: each new line joins the closest voice heard so far, or starts a new one."""

    def __init__(self, source: str, prefix: str = "Speaker"):
        self.source, self.prefix = source, prefix
        self.centroids: list[np.ndarray] = []
        self.counts: list[int] = []
        self.prints: list[tuple[dict, np.ndarray]] = []  # (segment, print), RAM only, for settle()
        self.last = 0

    def label(self, index: int) -> str:
        return f"{self.prefix} {index + 1}"

    def assign(self, v: np.ndarray | None) -> int:
        if v is None:  # too short to tell: most likely the voice that spoke last
            return self.last if self.centroids else 0
        if self.centroids:
            sims = np.array([float(c @ v) / max(float(np.linalg.norm(c)), 1e-6) for c in self.centroids])
            best = int(sims.argmax())
            if sims[best] >= SAME or len(self.centroids) >= MAX_SPEAKERS:
                self.centroids[best] = self.centroids[best] + v
                self.counts[best] += 1
                self.last = best
                return best
        self.centroids.append(v.copy())
        self.counts.append(1)
        self.last = len(self.centroids) - 1
        return self.last

    def remember(self, segment: dict, v: np.ndarray | None):
        if v is not None:
            self.prints.append((segment, v))

    def settle(self, segments: list[dict], fallback: str) -> int:
        """Regroup this track's lines with the whole meeting in view (average-linkage clustering). Lines too short
        to print take the label of the nearest printed line before them. One voice keeps the track's own label.
        Returns how many voices were found. Voice prints are dropped afterwards."""
        alive = {id(s) for s in segments}
        prints = [(s, v) for s, v in self.prints if id(s) in alive]
        self.prints = []
        mine = [s for s in segments if s.get("src") == self.source]
        if not mine:
            return 0
        if not prints:
            for s in mine:
                s["who"] = fallback
            return 1
        groups = cluster(np.stack([v for _, v in prints]))
        order: dict[int, int] = {}
        for g in groups:  # number voices in the order they first spoke
            order.setdefault(g, len(order))
        by_id = {id(s): order[g] for (s, _), g in zip(prints, groups)}
        voices = len(order)
        current = None
        for s in sorted(mine, key=lambda s: s["t"]):
            current = by_id.get(id(s), current if current is not None else 0)
            s["who"] = fallback if voices == 1 else self.label(current)
        return voices


def cluster(vectors: np.ndarray, threshold: float = MERGE, limit: int = MAX_SPEAKERS) -> list[int]:
    """Average-linkage agglomerative clustering on cosine similarity: merge the two most alike groups until none
    are alike enough (and there are at most `limit`). Returns a group number per row."""
    n = len(vectors)
    v = vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-6)
    sim = (v @ v.T).astype(np.float64)
    np.fill_diagonal(sim, -np.inf)
    size = np.ones(n)
    alive = np.ones(n, bool)
    owner = np.arange(n)
    while alive.sum() > 1:
        a, b = divmod(int(np.argmax(sim)), n)
        if sim[a, b] < threshold and alive.sum() <= limit:
            break
        merged = (size[a] * sim[a] + size[b] * sim[b]) / (size[a] + size[b])  # Lance-Williams, average linkage
        sim[a], sim[:, a] = merged, merged
        sim[a, a] = -np.inf
        sim[b], sim[:, b] = -np.inf, -np.inf
        size[a] += size[b]
        alive[b] = False
        owner[owner == b] = a
    _, out = np.unique(owner, return_inverse=True)
    return [int(x) for x in out]
