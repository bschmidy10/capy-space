"""Lifecycle and hotkey messages for the optional cursor companion."""
import os
import sys
import secrets
import subprocess
import threading


class Companion:
    def __init__(self):
        self._lock = threading.Lock()
        self._process = None
        self._secret = ""
        self._pid = 0
        self._sequence = 0
        self._command = "idle"

    def open(self, root, command="idle"):
        if command not in ("idle", "prompt", "toggle"):
            raise ValueError("Unknown companion command.")
        with self._lock:
            if not self._process or self._process.poll() is not None:
                secret = secrets.token_urlsafe(32)
                self._process = subprocess.Popen(
                    [str(root / "venv" / "Scripts" / "pythonw.exe"),
                     str(root / "app" / "activeoverlay.py")],
                    cwd=root, creationflags=subprocess.CREATE_NO_WINDOW,
                    env={**os.environ, "CAPY_OVERLAY_INSTANCE": secret})
                self._secret, self._pid = secret, 0
            self._sequence += 1
            self._command = command

    def register(self, secret, pid):
        with self._lock:
            if (not self._secret or not isinstance(secret, str) or not secret.isascii()
                    or not secrets.compare_digest(secret, self._secret)
                    or type(pid) is not int or not 0 < pid < 2**32
                    or not self._process or self._process.poll() is not None):
                raise PermissionError("The companion session has expired.")
            self._pid = pid
            self._secret = ""

    def state(self):
        with self._lock:
            alive = self._process and self._process.poll() is None
            return {"helper_pid": self._pid if alive else 0, "command": self._command,
                    "command_id": self._sequence}

    def close(self):
        with self._lock:
            process, self._process = self._process, None
            self._pid, self._secret, self._command = 0, "", "idle"
            self._sequence += 1
            if process and process.poll() is None:
                process.terminate()



class MacCompanion:
    """On a Mac the companion is the menu-bar app that runs this server (macos/.../ActiveCompanion.swift), so there
    is no helper to spawn or register: the helper is this process's parent. The app is told over its control
    socket that something changed, then reads /api/active-overlay/status as the Windows helper does."""

    def __init__(self, notify=None, parent=os.getppid):
        self._lock = threading.Lock()
        self._sequence = 0
        self._command = "idle"
        self._open = False
        self._notify = notify
        self._parent = parent

    def _tell_app(self):
        notify = self._notify
        if notify is None:
            import hubmac
            notify = lambda: hubmac.overlay_cmd("companion")
        threading.Thread(target=notify, daemon=True).start()

    def open(self, root=None, command="idle"):
        if command not in ("idle", "prompt", "toggle"):
            raise ValueError("Unknown companion command.")
        with self._lock:
            self._open = True
            self._sequence += 1
            self._command = command
        self._tell_app()

    def register(self, secret, pid):
        raise PermissionError("The Mac companion is the menu-bar app; it doesn't register.")

    def state(self):
        with self._lock:
            parent = self._parent() if self._open else 0
            return {"helper_pid": parent if parent > 1 else 0, "command": self._command,
                    "command_id": self._sequence}

    def close(self):
        with self._lock:
            self._open = False
            self._command = "idle"
            self._sequence += 1
        self._tell_app()


COMPANION = MacCompanion() if sys.platform == "darwin" else Companion()
