"""Current-user DPAPI and streaming backup IO through the installed capy_storage.dll."""
import ctypes
from functools import lru_cache
from pathlib import Path
import sys

HISTORY = 1          # app/myrecall.py, entropy b"MyRecall-v1"
MEMORY_AND_SIM = 2   # app/capymem.py and app/sim.py, no optional entropy
_MAX_BLOB = min(0xFFFFFFFF, sys.maxsize)


class _Output(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("length", ctypes.c_size_t), ("owner", ctypes.c_void_p)]


class _Storage:
    def __init__(self, path):
        # Absolute path plus application-local and System32 dependency search only.
        self.dll = ctypes.CDLL(str(path.resolve(strict=True)), winmode=0x100 | 0x800)
        self.transform = self.dll.capy_dpapi_v1
        self.transform.argtypes = (ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p,
                                   ctypes.c_size_t, ctypes.POINTER(_Output))
        self.transform.restype = ctypes.c_uint32
        self.release = self.dll.capy_dpapi_release_v1
        self.release.argtypes = (ctypes.POINTER(_Output),)
        self.release.restype = None

    def dpapi(self, data, protect, profile):
        if not isinstance(data, bytes) or type(protect) is not bool:
            raise TypeError("DPAPI requires bytes and a boolean operation")
        if type(profile) is not int or profile not in (HISTORY, MEMORY_AND_SIM):
            raise ValueError("Unknown DPAPI profile")
        if len(data) > _MAX_BLOB:
            raise OverflowError("DPAPI input exceeds the Windows blob size")
        out = _Output()
        try:
            status = self.transform(profile, int(protect), data, len(data), ctypes.byref(out))
            if status:
                raise ctypes.WinError(ctypes.c_int32(status).value)
            if not out.owner or out.length > _MAX_BLOB or (out.length and not out.data):
                raise OSError("Invalid native DPAPI buffer")
            # This is the sole copy of the OS allocation into Python-owned memory.
            return ctypes.string_at(out.data, out.length) if out.length else b""
        finally:
            self.release(ctypes.byref(out))


@lru_cache(maxsize=1)
def _installed():
    path = Path(__file__).resolve().parent.parent / "bin" / "capy_storage.dll"
    try:
        path.stat()
    except FileNotFoundError:
        return None
    return _Storage(path)


def try_dpapi(data: bytes, protect: bool, *, profile=HISTORY) -> bytes | None:
    """None means the DLL has not been installed. Native validation/DPAPI errors propagate.
    On macOS there is no DPAPI: records are sealed by the platform layer (AES-256-GCM, key in the login Keychain,
    platform_macos.KeychainAesGcm). On Linux, app/keystore.py seals them with a per-user key file."""
    if sys.platform == "darwin":
        import capyplatform
        crypto = capyplatform.current().crypto
        return crypto.protect(data, profile) if protect else crypto.unprotect(data, profile)
    if sys.platform != "win32":
        import keystore
        return keystore.transform(data, protect, profile)
    bridge = _installed()
    return None if bridge is None else bridge.dpapi(data, protect, profile)



class _Span(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("size", ctypes.c_size_t)]

    @classmethod
    def of(cls, data):
        if not isinstance(data, bytes):
            raise TypeError("Archive buffers must be bytes")
        return cls(ctypes.cast(ctypes.c_char_p(data), ctypes.c_void_p), len(data))


class _ArchiveApi:
    def __init__(self, dll):
        slot = ctypes.POINTER(ctypes.c_void_p)
        spans = ctypes.POINTER(_Span)

        def bind(name, args, result=ctypes.c_uint32):
            fn = getattr(dll, "capy_archive_" + name + "_v1")
            fn.argtypes = args
            fn.restype = result
            return fn

        self.write = bind("writer", (ctypes.c_void_p, _Span, ctypes.c_uint64, ctypes.c_uint64, slot))
        self.read = bind("reader_after_header", (ctypes.c_void_p, _Span, _Span, slot))
        self.put = bind("put", (ctypes.c_void_p, _Span, spans, ctypes.c_size_t))
        self.next = bind("next", (ctypes.c_void_p, spans))
        self.finish = bind("finish", (ctypes.c_void_p,))
        self.close = bind("close", (slot,), None)

    def open(self, stream, passphrase, *, counts=None, header=None):
        """The caller exclusively owns this unbuffered file and the returned job."""
        import msvcrt
        handle = msvcrt.get_osfhandle(stream.fileno())
        pw = _Span.of(passphrase.encode("utf-8"))
        archive = _Archive(self)
        if counts is None:
            status = self.read(handle, pw, _Span.of(header), ctypes.byref(archive.handle))
        else:
            status = self.write(handle, pw, *counts, ctypes.byref(archive.handle))
        _archive_result(status)
        return archive


def _archive_result(status):
    if status == 13:
        raise ValueError("Invalid backup record, incomplete archive, or incorrect passphrase.")
    if status:
        raise ctypes.WinError(ctypes.c_int32(status).value)


class _Archive:
    def __init__(self, api):
        self.api = api
        self.handle = ctypes.c_void_p()

    def put(self, metadata, *blobs):
        import json
        meta = _Span.of(json.dumps(metadata, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        parts = (_Span * len(blobs))(*map(_Span.of, blobs))
        _archive_result(self.api.put(self.handle, meta, parts, len(parts)))

    def next_record(self):
        span = _Span()
        _archive_result(self.api.next(self.handle, ctypes.byref(span)))
        if not span.size and not span.data:
            return None
        if not span.data or not 4 <= span.size <= 128 * 1024 * 1024 - 28:
            raise OSError("Invalid native archive buffer")
        return ctypes.string_at(span.data, span.size)

    def finish(self):
        _archive_result(self.api.finish(self.handle))

    def close(self):
        self.api.close(ctypes.byref(self.handle))


@lru_cache(maxsize=1)
def _archive_api(bridge):
    symbols = ("writer", "reader_after_header", "put", "next", "finish", "close")
    if bridge is None or not any(hasattr(bridge.dll, f"capy_archive_{name}_v1") for name in symbols):
        return None  # An existing DPAPI-only release or an installation awaiting the DLL.
    # A partial ABI must fail binding instead of falling back on an apparent version mismatch.
    return _ArchiveApi(bridge.dll)


def archive_api():
    return _archive_api(_installed())

