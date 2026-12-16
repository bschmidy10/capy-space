"""Stop local model servers that an earlier Capy run left behind (macOS and Linux).

Capy starts llama-server children for chat, embeddings and deep think. If the server process dies without a
clean shutdown (the menu-bar app had to SIGKILL it, it crashed, or macOS ran out of memory), those children keep
running with launchd as their parent. They are invisible to the user, keep many GB of model weights in memory,
and hold Capy's ports, so the next run either reuses an engine it cannot verify (after an update replaced the
binary) or cannot start its own. On a MacBook this held 11 GB for ten days after the app was quit.

`reap(ports)` finds the process listening on each of Capy's model ports and stops it only when every check
passes: it belongs to this user, its parent is gone (adopted by launchd/init), and it is a llama-server from a
Capy install. Anything else on those ports is left alone.
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger("enginereaper")

ENGINE_NAMES = ("llama-server", "geniex")
# Where Capy's own engines live: the signed app (any version), an install-mac.sh clone, or a dev checkout's bin.
CAPY_MARKERS = ("/Capy Space.app/Contents/", "/MyRecall/bin/", "/capy-space/bin/")


def _lsof():
    return next((p for p in ("/usr/sbin/lsof", "/usr/bin/lsof") if Path(p).is_file()), None)


def listeners(port: int, run=subprocess.run) -> list[int]:
    """PIDs with a TCP socket listening on 127.0.0.1:port (or *:port)."""
    lsof = _lsof()
    if lsof is None:
        return []
    try:
        out = run([lsof, "-nP", "-w", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-Fp"],
                  capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted({int(line[1:]) for line in out.splitlines() if line.startswith("p") and line[1:].isdecimal()})


def describe(pid: int, run=subprocess.run) -> dict | None:
    """{pid, ppid, uid, command} from ps, or None if the process is gone."""
    try:
        out = run(["ps", "-o", "ppid=", "-o", "uid=", "-o", "command=", "-p", str(int(pid))],
                  capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    parts = out.split(None, 2)
    if len(parts) < 3 or not parts[0].isdecimal() or not parts[1].isdecimal():
        return None
    return {"pid": int(pid), "ppid": int(parts[0]), "uid": int(parts[1]), "command": parts[2]}


def _program(command: str) -> str:
    """The executable path at the start of a ps command line. Paths may contain spaces ("Capy Space.app"), so
    take everything up to the first " -" option, which every engine launch has."""
    head = command.split(" -", 1)[0].strip()
    return head


def is_stale_capy_engine(info: dict | None, *, uid: int | None = None, bin_dir: str | Path | None = None) -> bool:
    """Pure check, for tests: orphaned, ours, and a Capy model server."""
    if not info:
        return False
    if info["uid"] != (_my_uid() if uid is None else uid):
        return False
    if info["ppid"] != 1:  # still has a living parent: someone (maybe another Capy) owns it
        return False
    program = _program(info["command"])
    if Path(program).name not in ENGINE_NAMES:
        return False
    if bin_dir is not None and str(Path(program).parent) == str(Path(bin_dir)):
        return True
    return any(marker in program for marker in CAPY_MARKERS)


def _my_uid() -> int:
    return os.getuid() if hasattr(os, "getuid") else -1


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def stop(pid: int, grace: float = 5.0) -> bool:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    time.sleep(0.2)
    return not _alive(pid)


def reap(ports, bin_dir=None) -> list[dict]:
    """Stop stale Capy engines on these ports. Returns what was stopped."""
    if sys.platform == "win32":
        return []
    stopped = []
    for port in sorted({int(p) for p in ports if p}):
        for pid in listeners(port):
            info = describe(pid)
            if not is_stale_capy_engine(info, bin_dir=bin_dir):
                continue
            ok = stop(pid)
            log.warning("stopped a model server left behind by an earlier run (pid %d, port %d): %s",
                        pid, port, "ok" if ok else "could not stop it")
            if ok:
                stopped.append(dict(info, port=port))
    return stopped
