"""Self-monitoring of the Capy service's memory, so a leak can never take the whole Mac down again.

Every MINUTE seconds the guard reads the process's own memory footprint (on macOS the same "Memory" number
Activity Monitor shows: phys_footprint, which counts compressed and swapped pages too, so swap can't hide growth).

* Above the soft limit it runs the garbage collector, asks registered caches to let go (`on_pressure`), and logs
  the footprint of each model server Capy started, once per climb.
* Above the hard limit for HARD_STRIKES checks in a row it logs why and asks the process to shut down cleanly
  (the same path as Quit: model servers and meeting notes are stopped and saved). Under the menu-bar app the
  supervisor then starts a fresh service a few seconds later, so the user sees at most a short reconnect.
  Without a supervisor (a terminal run) it only logs.

The hard limit is memory_limit_mb in config.json, or automatically a quarter of physical memory, between 3 and
8 GB. A healthy service on a 16 GB Mac uses well under 1.5 GB; the model servers are separate processes and are
reported, not counted.
"""
from __future__ import annotations

import ctypes
import gc
import logging
import os
import sys
import threading
import time

log = logging.getLogger("memguard")

MB = 1024 * 1024
MINUTE = 60
HARD_STRIKES = 3

_pressure_callbacks: list = []
_libproc = None


def on_pressure(callback):
    """Register a function that drops caches; called (without arguments) when memory runs high."""
    _pressure_callbacks.append(callback)
    return callback


def _mac_footprint(pid: int) -> int | None:
    global _libproc
    try:
        if _libproc is None:
            _libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
            _libproc.proc_pid_rusage.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
            _libproc.proc_pid_rusage.restype = ctypes.c_int
        # rusage_info_v2: 16-byte uuid, then uint64s: user_time, system_time, pkg_idle_wkups, interrupt_wkups,
        # pageins, wired_size, resident_size, phys_footprint (offset 72), ... The buffer is larger than any version.
        buf = ctypes.create_string_buffer(512)
        if _libproc.proc_pid_rusage(int(pid), 2, buf) != 0:
            return None
        return int.from_bytes(buf.raw[72:80], sys.byteorder)
    except (OSError, AttributeError):
        return None


def _linux_rss(pid: int) -> int | None:
    try:
        with open(f"/proc/{int(pid)}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _windows_private(pid: int) -> int | None:
    if pid != os.getpid():
        return None
    try:
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                        ("PrivateUsage", ctypes.c_size_t)]
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        query = kernel.K32GetProcessMemoryInfo
        query.argtypes = (wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD)
        query.restype = wintypes.BOOL
        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        if not query(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return None
        return int(counters.PrivateUsage)
    except (OSError, AttributeError):
        return None


def footprint(pid: int | None = None) -> int | None:
    """Bytes of memory the process is charged for, or None when unknown."""
    pid = os.getpid() if pid is None else pid
    if sys.platform == "darwin":
        return _mac_footprint(pid)
    if sys.platform.startswith("linux"):
        return _linux_rss(pid)
    if sys.platform == "win32":
        return _windows_private(pid)
    return None


def total_memory() -> int:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return 16 * 1024 * MB


def limits(cfg: dict) -> tuple[int, int]:
    """(soft, hard) in bytes."""
    configured = int(cfg.get("memory_limit_mb") or 0)
    hard = configured * MB if configured > 0 else min(max(total_memory() // 4, 3 * 1024 * MB), 8 * 1024 * MB)
    return int(hard * 0.6), hard


class Guard:
    def __init__(self, cfg: dict, *, supervised: bool, children=lambda: {}, request_exit=None,
                 measure=footprint, clock=time.monotonic):
        self.cfg = cfg
        self.supervised = supervised
        self.children = children  # {name: pid} of model servers Capy started, for the log
        self.request_exit = request_exit
        self.measure = measure
        self.clock = clock
        self.strikes = 0
        self.warned_at = 0
        self.peak = 0
        self.last = None
        self.exiting = False

    def status(self) -> dict:
        soft, hard = limits(self.cfg)
        return {"footprint_mb": None if self.last is None else round(self.last / MB),
                "peak_mb": round(self.peak / MB), "soft_mb": round(soft / MB), "hard_mb": round(hard / MB),
                "engines_mb": {name: (round(b / MB) if (b := footprint(pid)) else None)
                               for name, pid in self.children().items()}}

    def check(self) -> str:
        """One measurement. Returns "ok", "soft", "hard" or "restart"."""
        used = self.measure()
        if used is None:
            return "ok"
        self.last = used
        self.peak = max(self.peak, used)
        soft, hard = limits(self.cfg)
        if used < soft:
            self.strikes = 0
            if used < self.warned_at * 0.8:
                self.warned_at = 0
            return "ok"
        gc.collect()
        for callback in list(_pressure_callbacks):
            try:
                callback()
            except Exception:
                log.exception("memory pressure callback")
        if used >= hard:
            self.strikes += 1
            if self.strikes >= HARD_STRIKES and not self.exiting:
                self.exiting = True
                log.error("Capy service is using %d MB (limit %d MB) for %d minutes: %s", used // MB, hard // MB,
                          self.strikes, "restarting it" if self.supervised else "restart Capy Space to free it")
                self._log_engines()
                if self.supervised and self.request_exit is not None:
                    self.request_exit()
                    return "restart"
            return "hard"
        self.strikes = 0
        if used > self.warned_at * 1.25:
            self.warned_at = used
            log.warning("Capy service memory is high: %d MB (restarts above %d MB)", used // MB, hard // MB)
            self._log_engines()
        return "soft"

    def _log_engines(self):
        for name, pid in self.children().items():
            size = footprint(pid)
            if size:
                log.warning("  %s (pid %d): %d MB", name, pid, size // MB)

    def run(self, stop: threading.Event):
        while not stop.wait(MINUTE):
            try:
                if self.check() == "restart":
                    return
            except Exception:
                log.exception("memory guard")


GUARD: Guard | None = None


def start(cfg: dict, stop: threading.Event, *, supervised: bool, children=lambda: {}, request_exit=None) -> Guard:
    global GUARD
    GUARD = Guard(cfg, supervised=supervised, children=children, request_exit=request_exit)
    threading.Thread(target=GUARD.run, args=(stop,), name="memguard", daemon=True).start()
    return GUARD
