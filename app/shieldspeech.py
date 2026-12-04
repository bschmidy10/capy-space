"""Offline dictation: the inbox US English Windows Desktop Speech engine; on macOS, Apple's on-device recognizer
(speech_mac.py)."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import stat
import sys
import threading

import shieldpolicy


RATE = 16000
MAX_FRAMES = 60 * RATE
_MAX_TEXT_BYTES = 16384
_TIMEOUT = 75
_NATIVE = Path(__file__).absolute().parents[1] / "bin" / "capy-speech.exe"
_TOKEN = r"SOFTWARE\Microsoft\Speech\Recognizers\Tokens\MS-1033-80-DESK"
_ENGINE = "{DAC9F469-0C67-4643-9258-87EC128C5941}"
_MISSING = "The US English Windows Desktop Speech recognizer is unavailable. Offline dictation requires it."
_FAILED = "Windows Desktop Speech could not transcribe this recording."


class OfflineSpeechError(RuntimeError):
    pass


def _system_directory():
    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    if not 0 < size < len(buffer):
        raise OfflineSpeechError(_MISSING)
    return Path(buffer.value)


def require_available():
    """Check the specific machine-installed engine before opening a microphone."""
    if sys.platform == "darwin":  # Apple's on-device recognizer
        import speech_mac
        try:
            return speech_mac.require_available()
        except speech_mac.Unavailable as exc:
            raise OfflineSpeechError(str(exc)) from None
    if os.name != "nt":
        raise OfflineSpeechError(_MISSING)
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _TOKEN) as token:
            clsid = winreg.QueryValueEx(token, "CLSID")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{_ENGINE}\InprocServer32") as server:
            value, kind = winreg.QueryValueEx(server, "")
            dll = Path(winreg.ExpandEnvironmentStrings(value) if kind == winreg.REG_EXPAND_SZ else value)
        expected = _system_directory() / "Speech/Engines/SR/spsreng.dll"
        if clsid.upper() != _ENGINE or dll != expected:
            raise OfflineSpeechError(_MISSING)
        shieldpolicy.require_local_storage_path(dll)
        if not dll.is_file():
            raise OfflineSpeechError(_MISSING)
    except (OSError, TypeError, AttributeError):
        raise OfflineSpeechError(_MISSING) from None


def _command():
    shieldpolicy.require_local_storage_path(_NATIVE)
    try:
        info = _NATIVE.lstat()
    except FileNotFoundError:
        pass  # Compatibility with installations that have not staged the worker.
    else:
        if not stat.S_ISREG(info.st_mode):
            raise OfflineSpeechError(_FAILED)
        return [str(_NATIVE)]
    powershell = _system_directory() / "WindowsPowerShell/v1.0/powershell.exe"
    helper = Path(__file__).absolute().with_suffix(".ps1")
    for path in (powershell, helper):
        shieldpolicy.require_local_storage_path(path)
    return [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
            "-File", str(helper)]


# Released dictation-only worker. Its no-argument dictation ABI remains supported.
_DICTATION_ONLY = "9dc938007aa89c670d1b9be44c44d8ebb20c58c525dcf7359d5032aaf16a8149"


def _dictation_only(path):
    import hashlib
    with Path(path).open("rb") as image:
        return hashlib.file_digest(image, "sha256").hexdigest() == _DICTATION_ONLY


def start_wake_listener(*, permitted=lambda: True):
    """Start only after the wake supervisor's opt-in and power checks. Caller owns the child."""
    if not permitted():
        raise PermissionError("Wake listening stopped.")
    if sys.platform == "darwin":  # Apple's on-device recognizer in a small listener process (wake_mac.py)
        import speech_mac
        try:
            speech_mac.require_available()
        except speech_mac.Unavailable as exc:
            raise OfflineSpeechError(str(exc)) from None
        helper = Path(__file__).absolute().with_name("wake_mac.py")
        proc = subprocess.Popen([sys.executable, str(helper)], cwd=str(helper.parent), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            proc.stdin.write("LISTEN\n")
            proc.stdin.flush()
        except OSError:
            proc.kill()
            proc.wait()
            raise
        return proc
    command = _command()
    native = len(command) == 1 and not _dictation_only(command[0])
    if native:
        command.append("--wake")
    else:
        helper = Path(__file__).absolute().with_name("wakeword.ps1")
        shieldpolicy.require_local_storage_path(helper)
        ps = _system_directory() / "WindowsPowerShell/v1.0/powershell.exe"
        shieldpolicy.require_local_storage_path(ps)
        command = [str(ps), "-NoLogo", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File", str(helper)]
    if not permitted():
        raise PermissionError("Wake listening stopped.")
    proc = subprocess.Popen(command, cwd=Path(command[0]).parent,
                            stdin=subprocess.PIPE if native else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    if native:
        try:
            if not permitted():
                raise PermissionError("Wake listening stopped.")
            # Binary protocol is LF on all systems (TextIOWrapper would expand it to CRLF).
            proc.stdin.buffer.write(b"LISTEN\n")
            proc.stdin.buffer.flush()
        except BaseException:
            proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()
            raise
    return proc


def transcribe(pcm: bytes) -> str:
    """Accept up to 60 s of mono, signed little-endian PCM16 at 16 kHz."""
    if type(pcm) is not bytes or not 0 < len(pcm) <= 2 * MAX_FRAMES or len(pcm) % 2:
        raise OfflineSpeechError("Offline dictation requires up to 60 seconds of 16 kHz mono PCM16 audio.")
    if sys.platform == "darwin":
        import speech_mac
        try:
            return speech_mac.transcribe(pcm, RATE)
        except speech_mac.Unavailable as exc:
            raise OfflineSpeechError(str(exc)) from None
    require_available()
    try:
        cmd = _command()
        with subprocess.Popen(cmd, cwd=Path(cmd[0]).parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
            # A Windows pipe write can block during child startup, before a timed wait.
            watchdog = threading.Timer(_TIMEOUT, proc.kill)
            watchdog.daemon = True
            try:
                watchdog.start()
                try:
                    with proc.stdin:
                        proc.stdin.write(pcm)
                    wrote_input = True
                except OSError:
                    # An identity failure can close stdin before a large write completes.
                    wrote_input = False
                reply = proc.stdout.read(_MAX_TEXT_BYTES + 1)
                if len(reply) > _MAX_TEXT_BYTES:
                    raise OfflineSpeechError(_FAILED)
                code = proc.wait()
                if code == 2:
                    raise OfflineSpeechError(_MISSING)
                if code or not wrote_input:
                    raise OfflineSpeechError(_FAILED)
                return reply.decode("utf-8").strip()
            finally:
                watchdog.cancel()
                if proc.poll() is None:
                    proc.kill()
                watchdog.join()
    except (OSError, UnicodeError):
        raise OfflineSpeechError(_FAILED) from None
