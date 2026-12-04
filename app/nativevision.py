"""In-memory bridge to the Windows inbox OCR engine in Capy's Rust library."""
import ctypes
from functools import lru_cache
import json
import os
from pathlib import Path


_SINK = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t)
_LIBRARY = Path(__file__).resolve().parents[1] / "bin" / "capy_vision.dll"


def _load(path):
    dll = ctypes.CDLL(str(path), winmode=0x100 | 0x800)
    recognize = dll.capy_ocr_bgra_v1
    recognize.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32,
                          ctypes.c_uint32, _SINK, ctypes.c_void_p]
    recognize.restype = ctypes.c_int
    return recognize


@lru_cache(maxsize=1)
def engine():
    if os.name == "nt" and _LIBRARY.is_file():
        return _load(_LIBRARY)
    return None


def lines(image):
    """None selects the previous engine for an unstaged library or an oversized raster."""
    if image.width * image.height > 16 * 1024 * 1024:
        return None
    recognize = engine()
    if recognize is None:
        return None
    pixels = image.convert("RGB").convert("RGBA").tobytes("raw", "BGRA")
    output = []

    @_SINK
    def receive(_context, address, length):
        try:
            if length > 8 * 1024 * 1024:
                return 1
            output.append(ctypes.string_at(address, length))
            return 0
        except Exception:
            return 1

    if recognize(pixels, len(pixels), image.width, image.height, receive, None) or len(output) != 1:
        raise RuntimeError("The local Windows OCR engine could not read this image.")
    return json.loads(output[0])


def selection_lines(rows):
    """Adapt history OCR geometry to Click to Do's existing selection format."""
    selected = []
    for row in rows:
        words = [{"t": w["text"], "x": w["x"], "y": w["y"], "w": w["w"], "h": w["h"]}
                 for w in row["words"]]
        if words:
            box = (min(w["x"] for w in words), min(w["y"] for w in words),
                   max(w["x"] + w["w"] for w in words), max(w["y"] + w["h"] for w in words))
            selected.append({"text": row["text"], "words": words, "box": box})
    return selected
