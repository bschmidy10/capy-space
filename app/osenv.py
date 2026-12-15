"""Which OS Capy Space is running on, and where its files live there.

Windows keeps everything under %LOCALAPPDATA%\\MyRecall. Most modules build that path from os.environ["LOCALAPPDATA"],
so on macOS and Linux this module fills LOCALAPPDATA with the OS's per-user app data folder on import:

  macOS   ~/Library/Application Support   (so Capy's files are in ~/Library/Application Support/MyRecall)
  Linux   $XDG_DATA_HOME or ~/.local/share

USERPROFILE (the home folder on Windows) is set to the home folder. Child processes inherit both. Import this module before any other Capy module that reads LOCALAPPDATA.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
EXE = ".exe" if IS_WINDOWS else ""  # suffix of native executables such as llama-server


def bin_dir(root) -> Path:
    """Where llama.cpp lives: <root>/bin, except in the Mac disk-image app, which runs it from inside its own signed
    bundle (CAPY_BIN_DIR, set by Capy Space.app) so nothing it executes sits in a folder other apps can change."""
    override = os.environ.get("CAPY_BIN_DIR")
    return Path(override) if override else Path(root) / "bin"


def data_root(code_root) -> Path:
    """The folder with config.json, data/ and models/: MYRECALL_ROOT when set (the Mac app always sets it, because its
    code runs from the app bundle), else the folder the code is in (the Windows install and a clone)."""
    override = os.environ.get("MYRECALL_ROOT")
    return Path(override) if override else Path(code_root)


def profile_root() -> Path:
    """The selected Capy profile, or the platform’s default app-data directory."""
    return data_root(Path(os.environ["LOCALAPPDATA"]) / "MyRecall")


def app_data() -> Path:
    if IS_WINDOWS:
        return Path(os.environ["LOCALAPPDATA"])
    if IS_MAC:
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


if not IS_WINDOWS:
    os.environ.setdefault("LOCALAPPDATA", str(app_data()))
    os.environ.setdefault("USERPROFILE", str(Path.home()))  # Documents, Pictures, ~/.cache/geniex: same layout


if not IS_WINDOWS:
    # Many call sites pass Windows-only process flags (CREATE_NO_WINDOW, BELOW_NORMAL_PRIORITY_CLASS, ...).
    # POSIX Popen rejects any non-zero creationflags, and they have no meaning there: drop them in one place
    # instead of branching at every call site.
    import subprocess as _subprocess

    class _PosixPopen(_subprocess.Popen):
        def __init__(self, *args, creationflags=0, **kwargs):
            super().__init__(*args, **kwargs)

    _subprocess.Popen = _PosixPopen


if IS_MAC:
    # The hub window on a Mac is the menu-bar app's panel; hubmac drives it with the same functions hubwin offers
    # on Windows, so `import hubwin` anywhere gets the Mac version.
    import importlib as _importlib
    sys.modules.setdefault("hubwin", _importlib.import_module("hubmac"))
