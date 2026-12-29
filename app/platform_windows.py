"""Windows implementation of the platform layer (capyplatform.py).

This is the code that used to live inline in myrecall.py, capymem.py and sim.py, moved here unchanged in behaviour:
DPAPI keeps its flags and entropy so existing data stays readable, OCR prefers capy_vision.dll, and unlock uses the
same hello.ps1 / hello_session broker as before.
"""
from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as wt
import os
import subprocess
from pathlib import Path

import capyplatform as cp

_HERE = Path(__file__).resolve().parent
_kernel32 = ctypes.windll.kernel32
_user32 = ctypes.windll.user32
_crypt32 = ctypes.windll.crypt32


# --------------------------------------------------------------------------- screen capture (mss + Win32)

class _MssGrabber(cp.Grabber):
    def __init__(self):
        import mss
        self._sct = mss.MSS()

    @staticmethod
    def _image(shot):
        from PIL import Image
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    def grab_display_at(self, x, y):
        monitors = self._sct.monitors
        mon = next((m for m in monitors[1:]
                    if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]),
                   monitors[1])
        return self._image(self._sct.grab(mon))

    def grab_main(self):
        return self._image(self._sct.grab(self._sct.monitors[1]))

    def close(self):
        self._sct.close()


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


class WindowsCapture(cp.ScreenCapture):
    def __init__(self):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # physical pixels, so window rects match mss
        except Exception:
            pass

    def open(self):
        return _MssGrabber()

    def idle_seconds(self) -> float:
        lii = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO), 0)
        _user32.GetLastInputInfo(ctypes.byref(lii))
        return (_kernel32.GetTickCount() - lii.dwTime) / 1000.0

    def foreground_window(self) -> dict | None:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd or _user32.IsIconic(hwnd):
            return None
        return self._describe(hwnd)

    def window_state(self, window_id):
        if not _user32.IsWindow(window_id):
            return None
        if _user32.IsIconic(window_id) or not _user32.IsWindowVisible(window_id):
            return "away"
        front = self.foreground_window()
        if front and front["app"].lower() == "lockapp.exe":
            return "away"
        return self._describe(window_id)

    @staticmethod
    def _describe(hwnd) -> dict:
        n = _user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = ""
        h = _kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            size = wt.DWORD(1024)
            pbuf = ctypes.create_unicode_buffer(1024)
            if _kernel32.QueryFullProcessImageNameW(h, 0, pbuf, ctypes.byref(size)):
                exe = pbuf.value
            _kernel32.CloseHandle(h)
        rect = wt.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
        return {
            "hwnd": hwnd,
            "title": buf.value,
            "exe": exe,
            "app": Path(exe).name if exe else "",
            "cx": (rect.left + rect.right) // 2,
            "cy": (rect.top + rect.bottom) // 2,
        }


# --------------------------------------------------------------------------- OCR (Windows.Media.Ocr)

class WindowsOcr(cp.TextRecognizer):
    def __init__(self):
        self._engine = None

    async def _recognize(self, img):
        from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter
        from PIL import Image

        if self._engine is None:
            self._engine = OcrEngine.try_create_from_user_profile_languages()
        r, g, b = img.convert("RGB").split()
        a = Image.new("L", img.size, 255)
        bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()
        w = DataWriter()
        w.write_bytes(bgra)
        sb = SoftwareBitmap.create_copy_from_buffer(
            w.detach_buffer(), BitmapPixelFormat.BGRA8, img.width, img.height, BitmapAlphaMode.PREMULTIPLIED
        )
        res = await self._engine.recognize_async(sb)
        lines = []
        for line in res.lines:
            words = []
            for word in line.words:
                r = word.bounding_rect
                words.append({"text": word.text, "x": r.x, "y": r.y, "w": r.width, "h": r.height})
            lines.append({"text": line.text, "words": words})
        return lines

    def lines(self, img):
        import nativevision
        result = nativevision.lines(img)
        return result if result is not None else asyncio.run(self._recognize(img))


# --------------------------------------------------------------------------- encryption (DPAPI)

class _BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


_ENTROPY = {cp.HISTORY: b"MyRecall-v1", cp.MEMORY_AND_SIM: None}


def _python_dpapi(data: bytes, protect: bool, entropy: bytes | None) -> bytes:
    # keep the source buffers referenced until the call returns
    in_buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _BLOB(len(data), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    blob_ent = None
    if entropy is not None:
        ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
        blob_ent = _BLOB(len(entropy), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))
    out = _BLOB()
    fn = _crypt32.CryptProtectData if protect else _crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(blob_in), None, ctypes.byref(blob_ent) if blob_ent is not None else None,
            None, None, 0x1, ctypes.byref(out))  # CRYPTPROTECT_UI_FORBIDDEN
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _kernel32.LocalFree(out.pbData)


class Dpapi(cp.DataProtector):
    @staticmethod
    def _transform(data, protect, profile):
        if profile not in _ENTROPY:
            raise ValueError("Unknown DPAPI profile")
        import nativestorage
        result = nativestorage.try_dpapi(data, protect, profile=profile)
        if result is None:  # The native DLL has not been staged for this installation.
            return _python_dpapi(data, protect, _ENTROPY[profile])
        return result

    def protect(self, data, profile):
        return self._transform(data, True, profile)

    def unprotect(self, data, profile):
        return self._transform(data, False, profile)


# --------------------------------------------------------------------------- unlock (Windows Hello)

class WindowsHello(cp.Unlocker):
    name = "Windows Hello"
    PS = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"

    def _ps(self, *args, timeout=150) -> str:
        r = subprocess.run([str(self.PS), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                            str(_HERE / "hello.ps1"), *args],
                           capture_output=True, text=True, timeout=timeout, creationflags=0x08000000)
        return (r.stdout or "").strip().splitlines()[-1] if r.stdout.strip() else (r.stderr or "error").strip()[:120]

    def check(self):
        return self._ps("check", timeout=30)

    def verify(self, message):
        return self._ps("verify", message)

    def session_active(self):
        import hello_session
        return hello_session.active()

    def session_unlock(self):
        import hello_session
        return hello_session.unlock()

    def session_revoke(self):
        import hello_session
        hello_session.revoke()

    def session_grant(self):
        import hello_session
        return hello_session.grant_id()


def create() -> cp.Platform:
    return cp.Platform("windows", WindowsCapture(), WindowsOcr(), Dpapi(), WindowsHello())
