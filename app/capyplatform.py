"""The platform layer: the OS services Capy Space needs, behind one interface per OS.

Everything above this module (the server, the web UI, search, memory) is portable Python. The pieces below are
not, so each OS supplies its own implementation (see PORTING.md):

| Service           | Windows (platform_windows.py)          | macOS (platform_macos.py)                          |
|-------------------|----------------------------------------|----------------------------------------------------|
| Screen capture    | DXGI/GDI via mss, Win32 window info    | ScreenCaptureKit, NSWorkspace + CGWindowList       |
| Screen text (OCR) | Windows.Media.Ocr (capy_vision.dll)    | Vision (VNRecognizeTextRequest)                    |
| Encryption        | DPAPI (capy_storage.dll or crypt32)    | AES-256-GCM, key kept in the login Keychain        |
| Unlock            | Windows Hello (hello.ps1, broker)      | Touch ID / account password (LocalAuthentication)  |

Callers use `current()` and never import an OS module directly. Implementations are loaded lazily, so this module
imports on any OS and tests can swap in a fake with `use()`.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from abc import ABC, abstractmethod
from contextlib import AbstractContextManager

# Encryption profiles. The values match nativestorage so Windows keeps passing them straight through.
HISTORY = 1          # screen history, meetings (Windows: DPAPI with entropy b"MyRecall-v1")
MEMORY_AND_SIM = 2   # Capy's memory; the name dates from when self-improvement data shared it (Windows: DPAPI without entropy)
PROFILES = (HISTORY, MEMORY_AND_SIM)

# Unlock results. These are the Windows UserConsentVerifier names that the web UI and settings already understand;
# every platform reports in this vocabulary.
AVAILABLE = "Available"
DEVICE_NOT_PRESENT = "DeviceNotPresent"
NOT_CONFIGURED = "NotConfiguredForUser"
DISABLED_BY_POLICY = "DisabledByPolicy"
DEVICE_BUSY = "DeviceBusy"
VERIFIED = "Verified"
CANCELED = "Canceled"
RETRIES_EXHAUSTED = "RetriesExhausted"
ERROR = "Error"
# Availability results that mean "this device can't protect Capy Space with a local check, so don't require one".
UNPROTECTABLE = frozenset({NOT_CONFIGURED, DEVICE_NOT_PRESENT, DISABLED_BY_POLICY})


class Grabber(AbstractContextManager):
    """An open capture session. Keep one open across a capture loop; open a fresh one for one-off grabs."""

    @abstractmethod
    def grab_display_at(self, x: int, y: int):
        """PIL RGB image of the whole display containing the point (from foreground_window's cx, cy).
        Falls back to the main display when no display contains it."""

    @abstractmethod
    def grab_main(self):
        """PIL RGB image of the main display."""

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        pass


class ScreenCapture(ABC):
    @abstractmethod
    def open(self) -> Grabber:
        ...

    @abstractmethod
    def foreground_window(self) -> dict | None:
        """{"hwnd", "title", "exe", "app", "cx", "cy"} for the frontmost window, or None (minimized / nothing).
        cx, cy are in the same coordinate space grab_display_at expects."""

    @abstractmethod
    def idle_seconds(self) -> float:
        """Seconds since the last keyboard or mouse input."""

    def window_state(self, window_id) -> dict | str | None:
        """One window by its hwnd, as foreground_window describes it; "away" while it can't be looked at (minimized, on
        another desktop, screen locked); None once it has closed."""
        return None

    def grab_window(self, window_id):
        """PIL RGB image of one window (foreground_window's hwnd), even if covered; None if unsupported or gone."""
        return None

    def window_text(self, window: dict) -> str:
        """The window's own text through the OS accessibility API, or "" (the caller then uses OCR)."""
        return ""

    def permitted(self) -> bool:
        """Whether the OS currently lets Capy Space see the screen (macOS: Screen Recording permission)."""
        return True

    def request_permission(self) -> bool:
        """Ask the OS for screen access if it needs asking. Returns permitted()."""
        return self.permitted()


class TextRecognizer(ABC):
    @abstractmethod
    def lines(self, img) -> list[dict]:
        """[{"text", "words": [{"text", "x", "y", "w", "h"}]}] in image pixels, top-left origin, reading order."""


class DataProtector(ABC):
    """Encryption at rest, bound to this OS user on this device. Output is opaque bytes; callers base64 it."""

    @abstractmethod
    def protect(self, data: bytes, profile: int) -> bytes:
        ...

    @abstractmethod
    def unprotect(self, data: bytes, profile: int) -> bytes:
        """Raises on tampered, foreign or truncated data. Never returns partial plaintext."""


class Unlocker(ABC):
    name = "device check"  # shown in logs and prompts: "Windows Hello", "Touch ID"

    @abstractmethod
    def check(self) -> str:
        """AVAILABLE or why not (one of the result names above). Never prompts."""

    @abstractmethod
    def verify(self, message: str) -> str:
        """Prompt now, independent of any session. VERIFIED or why not."""

    @abstractmethod
    def session_active(self) -> bool:
        """A prior session_unlock() currently permits access. Never prompts."""

    @abstractmethod
    def session_unlock(self) -> str:
        """Verify device ownership and start a grant for the current OS session."""

    @abstractmethod
    def session_revoke(self) -> None:
        ...

    @abstractmethod
    def session_grant(self) -> bytes | None:
        """An opaque id for the live session (changes with every unlock), or None. Never prompts."""


class Platform:
    def __init__(self, name: str, capture: ScreenCapture, ocr: TextRecognizer, crypto: DataProtector,
                 unlock: Unlocker):
        self.name, self.capture, self.ocr, self.crypto, self.unlock = name, capture, ocr, crypto, unlock

    def __repr__(self):
        return f"<Platform {self.name}>"


_current: Platform | None = None
_lock = threading.Lock()


def _load(os_name: str) -> Platform:
    if os_name == "win32":
        import platform_windows
        return platform_windows.create()
    if os_name == "darwin":
        import platform_macos
        return platform_macos.create()
    import platform_headless  # Linux and others: server and web UI only (see PORTING.md)
    return platform_headless.create()


def current() -> Platform:
    global _current
    if _current is None:
        with _lock:
            if _current is None:
                _current = _load(sys.platform)
    return _current


def use(platform: Platform | None) -> Platform | None:
    """Replace the active platform (tests, or None to reload on next use). Returns the previous one."""
    global _current
    with _lock:
        previous, _current = _current, platform
    return previous


# --------------------------------------------------------------------------- opening files and links

def _safe_target(target) -> str:
    text = str(target)
    if not text or "\x00" in text:
        raise ValueError("Invalid path or link")
    if text.startswith("-"):  # never let a name be read as an option of `open` / xdg-open
        text = "./" + text
    return text


def open_path(target) -> None:
    """Open a file or http(s) link with its default app (os.startfile on Windows, `open` on macOS)."""
    text = _safe_target(target)
    if sys.platform == "win32":
        os.startfile(text)
    elif sys.platform == "darwin":
        subprocess.Popen(["/usr/bin/open", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def reveal(path) -> None:
    """Show a file selected in Explorer / Finder (the folder, on Linux)."""
    text = _safe_target(path)
    if sys.platform == "win32":
        subprocess.Popen(["explorer.exe", "/select,", text])
    elif sys.platform == "darwin":
        subprocess.Popen(["/usr/bin/open", "-R", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(os.path.abspath(text)) or "."],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
