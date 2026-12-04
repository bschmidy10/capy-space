"""Optional Windows release bridge for the local sports cache."""
import ctypes
from functools import lru_cache
import json
from pathlib import Path
import sys

_DLL = Path(__file__).resolve().parents[1] / "bin" / "capy_scorefeed.dll"


@lru_cache(maxsize=2)
def _library(path):
    if sys.platform != "win32" or not path.is_file():
        return None
    try:
        lib = ctypes.CDLL(str(path))
        ptr, size = ctypes.c_void_p, ctypes.c_size_t
        lib.capy_scorefeed_read_v1.argtypes = [ctypes.c_char_p, size, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_double]
        lib.capy_scorefeed_observe_v1.argtypes = [ctypes.c_char_p, size]
        lib.capy_scorefeed_bytes_v1.argtypes = [ptr, ctypes.POINTER(size)]
        for fn in (lib.capy_scorefeed_read_v1, lib.capy_scorefeed_observe_v1, lib.capy_scorefeed_bytes_v1):
            fn.restype = ptr
        lib.capy_scorefeed_free_v1.argtypes = [ptr]
        lib.capy_scorefeed_free_v1.restype = None
    except (AttributeError, OSError):
        return None
    return lib


def _answer(lib, handle):
    if not handle:
        raise ValueError("Native scoreboard lookup failed.")
    try:
        size = ctypes.c_size_t()
        ptr = lib.capy_scorefeed_bytes_v1(handle, ctypes.byref(size))
        if not ptr or size.value > 16 * 1024 * 1024:
            raise ValueError("Invalid native scoreboard result.")
        return json.loads(ctypes.string_at(ptr, size.value))
    finally:
        lib.capy_scorefeed_free_v1(handle)


def read(directory, games, today, now):
    lib = _library(_DLL)
    if lib is None:
        return None
    path = str(directory).encode("utf-8")
    return _answer(lib, lib.capy_scorefeed_read_v1(path, len(path), int(games), today.isoformat().encode("ascii"), now))


def observe(games, previous, league, now):
    lib = _library(_DLL)
    if lib is None:
        return None
    raw = json.dumps({"games": games, "previous": previous, "league": league, "now": now},
                     ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return _answer(lib, lib.capy_scorefeed_observe_v1(raw, len(raw)))
