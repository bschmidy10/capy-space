"""FSEvents adapter for Capy Find's macOS directory monitor."""

import ctypes as C
from functools import lru_cache
import os
from pathlib import Path
import threading


_POINTER = C.c_void_p
_EVENTS = C.CFUNCTYPE(None, _POINTER, _POINTER, C.c_size_t,
                       C.POINTER(C.c_char_p), C.POINTER(C.c_uint32), C.POINTER(C.c_uint64))
_TASK = C.CFUNCTYPE(None, _POINTER)
_DRAIN = _TASK(lambda _: None)
_RESCAN = 0x01 | 0x02 | 0x04 | 0x08  # MustScanSubDirs, dropped events, or wrapped IDs.
_REPLACED = 0x20 | 0x80  # Watch root changed or volume unmounted.


def _declare(lib, name, restype, *args):
    method = getattr(lib, name)
    method.restype = restype
    method.argtypes = args


@lru_cache(maxsize=1)
def _frameworks():
    fs = C.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    dispatch = C.CDLL("/usr/lib/system/libdispatch.dylib")
    _declare(cf, "CFStringCreateWithCString", _POINTER, _POINTER, C.c_char_p, C.c_uint32)
    _declare(cf, "CFArrayCreate", _POINTER, _POINTER, C.POINTER(_POINTER), C.c_long, _POINTER)
    _declare(cf, "CFRelease", None, _POINTER)
    _declare(fs, "FSEventStreamCreate", _POINTER, _POINTER, _EVENTS, _POINTER, _POINTER,
             C.c_uint64, C.c_double, C.c_uint32)
    _declare(fs, "FSEventStreamSetDispatchQueue", None, _POINTER, _POINTER)
    _declare(fs, "FSEventStreamStart", C.c_bool, _POINTER)
    for name in ("FSEventStreamStop", "FSEventStreamInvalidate", "FSEventStreamRelease"):
        _declare(fs, name, None, _POINTER)
    _declare(dispatch, "dispatch_queue_create", _POINTER, C.c_char_p, _POINTER)
    _declare(dispatch, "dispatch_sync_f", None, _POINTER, _POINTER, _TASK)
    _declare(dispatch, "dispatch_release", None, _POINTER)
    callbacks = C.c_byte.in_dll(cf, "kCFTypeArrayCallBacks")
    return fs, cf, dispatch, callbacks


class MacFindWatch:
    def __init__(self, path, identity):
        self.identity = identity
        self._fs, cf, self._dispatch, callbacks = _frameworks()
        self._lock = threading.Lock()
        self._paths = set()
        self._rescan = self._replaced = False
        self._callback = _EVENTS(self._receive)
        self._stream = self._queue = None
        self._started = False
        root = cf.CFStringCreateWithCString(None, os.fsencode(path), 0x08000100)
        if not root:
            raise OSError("Couldn’t watch the folder name.")
        try:
            paths = cf.CFArrayCreate(None, (_POINTER * 1)(root), 1, C.byref(callbacks))
            if not paths:
                raise OSError("Couldn’t create an FSEvents path list.")
            try:
                # Since now, with file-level events, faster delivery and notification if the root moves.
                self._stream = self._fs.FSEventStreamCreate(None, self._callback, None, paths,
                                                            0xFFFFFFFFFFFFFFFF, 0.3, 0x02 | 0x04 | 0x10)
            finally:
                cf.CFRelease(paths)
        finally:
            cf.CFRelease(root)
        if not self._stream:
            raise OSError("FSEvents is unavailable.")
        try:
            self._queue = self._dispatch.dispatch_queue_create(b"capy.find.fsevents", None)
            if not self._queue:
                raise OSError("FSEvents queue is unavailable.")
            self._fs.FSEventStreamSetDispatchQueue(self._stream, self._queue)
            self._started = self._fs.FSEventStreamStart(self._stream)
            if not self._started:
                raise OSError("FSEvents couldn’t start.")
        except BaseException:
            self.close()
            raise

    def _receive(self, _stream, _info, count, paths, flags, _ids):
        with self._lock:
            for i in range(count):
                if flags[i] & _REPLACED:
                    self._replaced = True
                if flags[i] & _RESCAN or not paths[i] or len(self._paths) >= 256:
                    self._rescan = True
                elif not self._rescan:
                    self._paths.add(Path(os.fsdecode(paths[i])))

    def read(self):
        with self._lock:
            if self._replaced:
                raise OSError("Watched macOS folder moved.")
            paths, self._paths = self._paths, set()
            if self._rescan:
                self._rescan = False
                return None
            return paths

    def close(self):
        if self._stream:
            if self._started:
                self._fs.FSEventStreamStop(self._stream)
            if self._queue:
                self._fs.FSEventStreamInvalidate(self._stream)
                self._dispatch.dispatch_sync_f(self._queue, None, _DRAIN)
            self._fs.FSEventStreamRelease(self._stream)
            self._stream = None
        if self._queue:
            self._dispatch.dispatch_release(self._queue)
            self._queue = None
