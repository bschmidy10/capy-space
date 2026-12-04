"""In-process Rust helpers for fixed plugin request bytes and local Shield text review."""
import ctypes
from functools import lru_cache
import json
import os
from pathlib import Path
import unicodedata


_DLL = Path(__file__).resolve().parent.parent / "bin" / "capy_shield.dll"
_LIMIT = 4096  # Only fixed worksheet identifiers, their catalog text, and the resulting JSON.


class _NotStaged(Exception):
    pass


@lru_cache(maxsize=1)
def _load(path):
    try:
        path.stat()
    except FileNotFoundError:
        raise _NotStaged from None
    # Use only the absolute shipped DLL and its own directory / System32 for dependencies.
    return ctypes.CDLL(str(path), winmode=0x100 | 0x800)


@lru_cache(maxsize=1)
def _builder(path):
    fn = _load(path).capy_plugin_wire_v1
    fn.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
    fn.restype = ctypes.c_int32
    return fn


def try_plugin_wire(provider, model, plugin, request, expected_prompt):
    """None means unstaged. An installed builder error stops preview before token issuance."""
    if os.name != "nt":
        return None
    try:
        build = _builder(_DLL)
    except _NotStaged:
        return None
    except (OSError, AttributeError) as exc:
        raise ValueError("The installed public worksheet builder is unavailable.") from exc
    selection = json.dumps({"provider": provider, "model": model, "plugin": plugin,
                            "request": request, "expected_prompt": expected_prompt},
                           separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    output = ctypes.create_string_buffer(_LIMIT)
    count = build(selection, len(selection), output, len(output))
    if not 0 < count <= len(output):
        raise ValueError("The installed public worksheet builder could not verify this selection.")
    return output.raw[:count]


@lru_cache(maxsize=2)
def _text_redactor(path, complete=False):
    symbol = "capy_shield_review_ucd14_v2" if complete else "capy_shield_text_ucd14_v1"
    fn = getattr(_load(path), symbol, None)
    if fn is None:
        return None
    fn.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint32),
                   ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
    fn.restype = ctypes.c_int32

    def redact(text, spans):
        encoded = text.encode("utf-8")
        if (len(text) > 12000 or len(spans) > 48000
                or any(not 0 <= a <= b <= len(text) for a, b in spans)):
            raise ValueError("Invalid text review spans.")
        pairs = (ctypes.c_uint32 * (2 * len(spans)))(*(v for pair in spans for v in pair))
        # Every input scalar produces at most one ten-byte marker or one JSON escape.
        output = ctypes.create_string_buffer(64 + 10 * len(text))
        size = fn(encoded, len(encoded), pairs, len(spans), output, len(output))
        if not 0 < size <= len(output):
            raise ValueError("The installed text review could not finish.")
        try:
            result = json.loads(output.raw[:size].decode("utf-8"))
            if (type(result) is not dict or result.keys() != {"text", "count"}
                    or type(result["text"]) is not str or type(result["count"]) is not int
                    or not 0 <= result["count"] <= len(text)
                    or (result["count"] == 0 and result["text"] != text)
                    or result["text"].count("[redacted]") < result["count"]):
                raise ValueError
        except (UnicodeError, ValueError, RecursionError):
            raise ValueError("The installed text review returned an invalid result.") from None
        return result

    return redact


def typed_text_redactor(*, complete=False):
    """An absent/legacy DLL or different Python Unicode version uses the complete Python rules."""
    if os.name != "nt" or unicodedata.unidata_version != "14.0.0":
        return None
    try:
        return _text_redactor(_DLL, complete)
    except _NotStaged:
        return None
    except OSError:
        raise ValueError("The installed text review is unavailable.") from None
