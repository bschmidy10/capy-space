"""Versioned local Capy Send validation. Only an unstaged DLL selects the Python path."""
from contextlib import contextmanager
import ctypes
from functools import lru_cache
import hashlib
import hmac
import os
import unicodedata
from pathlib import Path

_DLL = Path(__file__).resolve().parent.parent / "bin" / "capy_send.dll"


class _NotStaged(Exception):
    pass


class _Api:
    def __init__(self, path):
        self.dll = ctypes.CDLL(str(path), winmode=0x100 | 0x800)
        handle, data, size = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t

        def bind(name, args, result=ctypes.c_uint32):
            fn = getattr(self.dll, "capy_send_" + name + "_v1")
            fn.argtypes, fn.restype = args, result
            return fn

        self.address = bind("address", (data, size))
        self.port = bind("port", (data, size))
        self.same_peer = bind("same_peer", (data, size, data, size))
        self.name_key = bind("name_key", (data, size, ctypes.c_void_p, size), ctypes.c_int32)
        self.start = bind("stream_new", (ctypes.c_uint64, data, size, ctypes.POINTER(handle)))
        self.update = bind("stream_update", (handle, data, size))
        self.finish = bind("stream_finish", (handle,))
        self.free = bind("stream_free", (handle,), None)


@lru_cache(maxsize=1)
def _load(path):
    try:
        path.stat()
    except FileNotFoundError:
        raise _NotStaged from None
    return _Api(path)


def _installed():
    if os.name == "nt":
        try:
            return _load(_DLL)
        except _NotStaged:
            pass
    return None


def address_status(value):
    api = _installed()
    if api is None:
        return None
    if not value.isascii() or len(value) > 15:
        return 1
    code = api.address(value.encode("ascii"), len(value))
    if code not in (0, 1, 2):
        raise OSError("Native address validation unavailable.")
    return code


def port_value(value):
    api = _installed()
    if api is None:
        return None
    if not value.isascii() or len(value) > 5:
        return 0
    port = api.port(value.encode("ascii"), len(value))
    if port > 65535:
        raise OSError("Native port validation unavailable.")
    return port


def same_peer(expected_ip, expected_pin, actual_ip, actual_pin):
    """Both pins must come from negotiated TLS connections, never an offered JSON field."""
    api = _installed()
    if api is None:
        return (expected_ip, expected_pin) == (actual_ip, actual_pin)
    # capysend_tls supplies lowercase SHA-256 on both paths.
    if any(len(ip) > 15 or not ip.isascii() for ip in (expected_ip, actual_ip)) or any(
            len(pin) != 64 or not pin.isascii() or pin != pin.lower() for pin in (expected_pin, actual_pin)):
        return False
    expected = (expected_ip + "\0" + expected_pin).encode("ascii")
    actual = (actual_ip + "\0" + actual_pin).encode("ascii")
    code = api.same_peer(expected, len(expected), actual, len(actual))
    if code not in (0, 1):
        raise OSError("Native peer validation unavailable.")
    return bool(code)


def filename_key(name):
    # A different host Unicode database must keep its own normalization and casefold semantics.
    api = _installed() if unicodedata.unidata_version == "14.0.0" else None
    if api is None:
        return unicodedata.normalize("NFC", name).casefold()
    raw = name.encode("utf-8")
    out = ctypes.create_string_buffer(4096)
    count = api.name_key(raw, len(raw), out, len(out))
    if count == -1:
        raise ValueError("Choose a regular file with a safe, plain filename.")
    if not 0 < count <= len(out):
        raise OSError("Native filename validation unavailable.")
    return out.raw[:count].decode("utf-8")


class _PythonStream:
    def __init__(self, size, expected):
        self.remaining, self.expected = size, expected
        self.hash = hashlib.sha256()
        self.ended = False

    def update(self, data):
        if self.ended or len(data) > self.remaining:
            self.ended = True
            return 400
        self.remaining -= len(data)
        self.hash.update(data)
        return 0

    def finish(self):
        if self.ended or self.remaining:
            self.ended = True
            return 400
        self.ended = True
        return 422 if self.expected and not hmac.compare_digest(self.expected, self.hash.digest()) else 0


class _NativeStream:
    def __init__(self, api, size, expected):
        self.api, self.handle = api, ctypes.c_void_p()
        if api.start(size, expected, len(expected), ctypes.byref(self.handle)) or not self.handle:
            raise OSError("Native receive verifier unavailable.")

    def update(self, data):
        code = self.api.update(self.handle, data, len(data))
        if code not in (0, 400):
            raise OSError("Native receive verifier unavailable.")
        return code

    def finish(self):
        code = self.api.finish(self.handle)
        if code not in (0, 400, 422):
            raise OSError("Native receive verifier unavailable.")
        return code


@contextmanager
def stream(size, digest):
    if type(size) is not int or not 0 <= size <= 256 * 1024**2:
        raise ValueError("Invalid receive size.")
    expected = bytes.fromhex(digest)
    if digest and (len(digest) != 64 or len(expected) != 32):
        raise ValueError("Invalid receive digest.")
    api = _installed()
    if api is None:
        yield _PythonStream(size, expected)
        return
    verifier = _NativeStream(api, size, expected)
    try:
        yield verifier
    finally:
        api.free(verifier.handle)
        verifier.handle = None
