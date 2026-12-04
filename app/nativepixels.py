"""Bridge for the Rust diagram labeler during the native migration."""
import ctypes
from functools import lru_cache
import os
from pathlib import Path

import numpy as np


@lru_cache(maxsize=1)
def _labeler():
    if os.name != "nt":
        return None
    path = Path(__file__).resolve().parent.parent / "bin" / "capy_pixels.dll"
    try:
        # Resolve dependencies only alongside the shipped DLL or in System32.
        dll = ctypes.CDLL(str(path), winmode=0x100 | 0x800)
        label = dll.capy_label_components_v1
    except (AttributeError, OSError):
        return None
    size, pointer = ctypes.c_size_t, ctypes.c_void_p
    label.argtypes = [size, size, pointer, size, pointer, size, pointer, size]
    label.restype = ctypes.c_int32
    return label


def ink_components(mask):
    """None selects the Python implementation. An empty list is a valid native result."""
    label = _labeler()
    if label is None or mask.ndim != 2 or mask.dtype != np.bool_:
        return None
    height, width = mask.shape
    if min(width, height) == 0 or max(width, height) > 640:
        return None
    mask = np.ascontiguousarray(mask)
    indices = np.empty(max(1, np.count_nonzero(mask)), dtype=np.uint32)
    offsets = np.empty(97, dtype=np.uint32)
    count = label(width, height, mask.ctypes.data, mask.size,
                  indices.ctypes.data, indices.size, offsets.ctypes.data, offsets.size)
    if count == -2:
        return []
    if not 0 <= count <= 96:
        return None
    components = []
    for start, end in zip(offsets[:count], offsets[1:count + 1]):
        y, x = np.divmod(indices[start:end].astype(np.intp), width)
        components.append(np.column_stack((x, y)))
    return components
