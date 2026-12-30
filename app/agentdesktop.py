"""Desktop input for the agent module: safe file moves and Windows keyboard input.

This file is part of the agent module (see moduleparts). Names shared with agent are read through ``agent``, the
agent module that loaded this file, so a patch or assignment on agent reaches every caller, as when this was one file.
That includes this file's own functions and classes and the patched setting CURRENT; its other constants are used directly.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import errno
import os
import shutil
from pathlib import Path

import moduleparts
import shieldpolicy

agent = moduleparts.owner(__name__)
__all__ = ["VK", "_INPUT", "_KI", "_MAC_DESKTOP_TOOLS", "_key", "_move_no_replace", "_send_combo", "_send_text"]


_MAC_DESKTOP_TOOLS = frozenset({"list_windows", "focus_window", "read_window", "click", "type_text", "press_keys",
                                "open_app"})


def _move_no_replace(source: Path, dest: Path):
    """POSIX rename and replace would overwrite a file that appeared at the destination: refuse that, like Windows'
    MoveFileEx without REPLACE_EXISTING. Another volume: copy to a file that must not exist yet, then remove the source."""
    if agent.MAC:
        libc = ctypes.CDLL(None, use_errno=True)
        renamex = libc.renamex_np
        renamex.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        if renamex(os.fsencode(source), os.fsencode(dest), 0x4) == 0:  # RENAME_EXCL
            return
        err = ctypes.get_errno()
        if err != errno.EXDEV:
            raise OSError(err, os.strerror(err), str(dest))
    else:
        try:
            os.link(source, dest)  # fails if dest exists
            os.unlink(source)
            return
        except OSError as exc:
            if exc.errno not in (errno.EXDEV, errno.EPERM, errno.ENOTSUP):
                raise
    with open(source, "rb") as src, open(dest, "xb") as out:
        shutil.copyfileobj(src, out)
    shutil.copystat(source, dest)
    os.unlink(source)


# ---------------------------------------------------------------------- keyboard
class _KI(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KI), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _U)]


def _key(vk=0, scan=0, flags=0):
    i = agent._INPUT(type=1)
    i.ki = agent._KI(vk, scan, flags, 0, 0)
    agent.user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(agent._INPUT))


def _send_text(s: str):
    for ch in s:
        shieldpolicy.require_unprotected()
        agent._key(0, ord(ch), 4)
        agent._key(0, ord(ch), 6)


VK = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
      "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "home": 0x24, "end": 0x23, "up": 0x26, "down": 0x28,
      "left": 0x25, "right": 0x27, "pageup": 0x21, "pagedown": 0x22, **{f"f{i}": 0x6F + i for i in range(1, 13)}}


def _send_combo(keys: str):
    parts = [p.strip().lower() for p in keys.replace(" ", "+").split("+") if p.strip()]
    vks = [VK.get(p) or (ord(p.upper()) if len(p) == 1 else None) for p in parts]
    if None in vks or not vks:
        raise ValueError(f"unknown key in {keys}")
    shieldpolicy.require_unprotected()
    for v in vks:
        agent._key(v)
    for v in reversed(vks):
        agent._key(v, flags=2)
