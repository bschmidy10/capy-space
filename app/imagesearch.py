"""Photo search by look: EmbeddingGemma 2 puts photos and typed words in one meaning space.

A/B 2026-12-03 (22 everyday queries over 24 public/synthetic images): EmbeddingGemma 2 found the right photo first
for 100%, nomic-vision + nomic text 95%, and nomic-vision queried with the EmbeddingGemma text model (what ran after
the Nov 27 text-model switch) 5%. Indexing is slower (~2 s per photo on the CPU vs ~0.1 s), searching is instant.

The model runs in llama.cpp's server on shieldlocal.VISION with its image projector. Every request goes through
shieldlocal.open_model, which checks the server's executable and only forwards words or one JPEG/PNG per item.
The server marks where an image goes with a random per-start marker (GET /props), so it is re-read after a restart.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

import shieldlocal
from osenv import data_root

log = logging.getLogger("imagesearch")

ROOT = data_root(Path(__file__).absolute().parents[1])  # models/ and data/ (the Mac app runs code from its bundle)
MODEL = ROOT / "models" / "embeddinggemma-2-Q8_0.gguf"
MMPROJ = ROOT / "models" / "mmproj-embeddinggemma-2-Q8_0.gguf"
NAME = "embeddinggemma-2"  # what data/image_model.txt records for vectors made here
QUERY = "task: search result | query: "
URL = f"http://127.0.0.1:{shieldlocal.VISION}"
MARK = ROOT / "data" / "image_model.txt"
# A loaded photo model idles at about 1% CPU with a few wakeups a second and holds ~1 GB: stop the server Capy
# started once nothing has used it for this long. The next photo or "looks like" search starts it again.
IDLE_UNLOAD_SECONDS = 600


def available() -> bool:
    return MODEL.is_file() and MMPROJ.is_file()


def indexed_with() -> str:
    """Which model made the photo vectors in the file index ('' = the original nomic-vision ones)."""
    try:
        return MARK.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


class GemmaVision:
    name = NAME

    def __init__(self):
        self.proc = None
        self._marker = None
        self._lock = threading.Lock()
        self._last = time.monotonic()
        self._busy = 0
        self._watching = False

    def _use(self):
        vision = self

        class Use:
            def __enter__(self):
                with vision._lock:
                    vision._busy += 1
                    vision._last = time.monotonic()

            def __exit__(self, *exc):
                with vision._lock:
                    vision._busy -= 1
                    vision._last = time.monotonic()
        return Use()

    def unload_if_idle(self, idle: float = IDLE_UNLOAD_SECONDS, now: float | None = None) -> bool:
        """Stop the server this process started after `idle` seconds unused. Never one in use, or one it didn't start."""
        now = time.monotonic() if now is None else now
        with self._lock:
            proc = self.proc
            if proc is None or proc.poll() is not None or self._busy or now - self._last < idle:
                return False
            log.info("photo model idle for %d min: unloading it", idle // 60)
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            self.proc = None
            self._marker = None
            return True

    def _watch(self):
        while True:
            time.sleep(60)
            with self._lock:
                if self.proc is None or self.proc.poll() is not None:
                    self._watching = False
                    return
            try:
                self.unload_if_idle()
            except Exception:
                log.exception("photo model idle unload")

    def start(self, wait: float = 90) -> None:
        with self._lock:
            if not _open(shieldlocal.VISION):
                shieldlocal.engine(shieldlocal.CPU, shieldlocal.VISION)
                shieldlocal.model_file(MODEL)
                shieldlocal.model_file(MMPROJ)
                self.proc = subprocess.Popen(
                    [str(shieldlocal.CPU), "-m", str(MODEL), "--mmproj", str(MMPROJ), "--embedding", "--host", "127.0.0.1",
                     "--port", str(shieldlocal.VISION), "-c", "4096", "-b", "4096", "-ub", "4096", "--threads", "4"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=0x08000000 | 0x00004000)  # no window, below-normal priority
                self._marker = None
                self._last = time.monotonic()
                if not self._watching:
                    self._watching = True
                    threading.Thread(target=self._watch, name="photo-model-idle", daemon=True).start()
            end = time.time() + wait
            while time.time() < end:
                try:
                    self.marker(refresh=True)
                    return
                except Exception:
                    time.sleep(1)
            raise TimeoutError("The photo search model didn't start.")

    def marker(self, refresh: bool = False) -> str:
        if self._marker is None or refresh:
            req = urllib.request.Request(URL + shieldlocal.PROPS_PATH, method="GET")
            with shieldlocal.open_model(req, timeout=10) as r:
                m = json.loads(r.read()).get("media_marker", "")
            if not shieldlocal.MEDIA_MARKER.fullmatch(m):
                raise RuntimeError("The photo search model has no image support.")
            self._marker = m
        return self._marker

    def _post(self, items: list) -> np.ndarray:
        body = json.dumps({"input": items}).encode()
        req = urllib.request.Request(URL + shieldlocal.EMBED_PATH, body, {"Content-Type": "application/json"})
        with shieldlocal.open_model(req, timeout=600) as r:
            data = json.loads(r.read())["data"]
        v = np.array([d["embedding"] for d in sorted(data, key=lambda d: d["index"])], dtype=np.float32)
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-6)

    def embed(self, images) -> np.ndarray:
        """PIL images -> unit vectors (same call shape as fileindex.VisionEmbedder)."""
        with self._use():
            if not _open(shieldlocal.VISION):
                self.start()
        jpegs = []
        for im in images:
            im = im.convert("RGB")
            im.thumbnail((768, 768))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90)
            jpegs.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        with self._use():
            for attempt in (0, 1):
                try:
                    m = self.marker(refresh=attempt > 0)
                    return self._post([{"prompt_string": m, "multimodal_data": [j]} for j in jpegs])
                except ValueError:  # HTTP 500 "failed to tokenize": the server restarted with a new marker
                    if attempt:
                        raise

    def queries(self, texts: list[str]) -> np.ndarray:
        with self._use():
            if not _open(shieldlocal.VISION):
                self.start()
            return self._post([QUERY + t for t in texts])


_vision: GemmaVision | None = None


def vision() -> GemmaVision | None:
    """The shared photo model, or None when EmbeddingGemma 2 isn't installed."""
    global _vision
    if not available():
        return None
    if _vision is None:
        _vision = GemmaVision()
    return _vision


def query_vector(q: str):
    """A typed query in the photo vectors' space, or None when photos can't be compared to words right now
    (better no 'looks like' results than random ones)."""
    v = vision()
    if v is None or indexed_with() != NAME:
        return None
    try:
        return v.queries([q])[0]
    except Exception as e:
        log.info("photo query unavailable: %s", type(e).__name__)
        return None
