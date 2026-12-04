"""macOS implementation of the platform layer (capyplatform.py).

* Screen capture: ScreenCaptureKit (SCScreenshotManager, macOS 14+), needs Screen Recording permission.
  Frontmost window from NSWorkspace + CGWindowList; idle time from CGEventSource.
* OCR: Vision's VNRecognizeTextRequest (accurate, language correction, automatic language), with per-word boxes.
* Encryption: AES-256-GCM. One random 256-bit key lives in the login Keychain as a generic password that is
  this-device-only and readable only while the Mac is unlocked (never synced to iCloud). Each profile gets its own
  subkey via HKDF, and the profile is bound as associated data, the same separation DPAPI entropy gives on Windows.
* Unlock: LocalAuthentication with LAPolicyDeviceOwnerAuthentication, i.e. Touch ID with the account password as
  the fallback, like Windows Hello with its PIN. A session lasts until the screen locks or the user switches away.

Native frameworks come from PyObjC (requirements-macos.txt) and are imported only when used, so this module
imports anywhere and its pure parts are unit tested on any OS.
"""
from __future__ import annotations

import io
import os
import re
import secrets
import threading
import time
from pathlib import Path

import capyplatform as cp

_WAIT = 15  # seconds to wait for a ScreenCaptureKit callback
_VERIFY_WAIT = 150  # seconds, same as Windows Hello


def _call_async(start, timeout):
    """Run an Objective-C API that reports through a completion handler and wait for it."""
    done, box = threading.Event(), {}

    def handler(result, error):  # every API used here reports (result-or-success, NSError)
        box["args"] = (result, error)
        done.set()

    start(handler)
    if not done.wait(timeout):
        raise TimeoutError("macOS did not answer in time")
    return box["args"]


# --------------------------------------------------------------------------- screen capture (ScreenCaptureKit)

def _cgimage_to_pil(cgimage):
    """Redraw into a bitmap with a known RGBX layout so the pixel format of the source never matters."""
    import Quartz
    from PIL import Image

    w, h = Quartz.CGImageGetWidth(cgimage), Quartz.CGImageGetHeight(cgimage)
    ctx = Quartz.CGBitmapContextCreate(None, w, h, 8, w * 4, Quartz.CGColorSpaceCreateDeviceRGB(),
                                       Quartz.kCGImageAlphaNoneSkipLast | Quartz.kCGBitmapByteOrder32Big)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, w, h), cgimage)
    flat = Quartz.CGBitmapContextCreateImage(ctx)
    data = bytes(Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(flat)))
    return Image.frombuffer("RGBA", (w, h), data, "raw", "RGBX", w * 4, 1).convert("RGB")


def _display_contains(bounds, x, y):
    """bounds: ((left, top), (width, height)) in global points, top-left origin (CGDisplayBounds)."""
    (left, top), (width, height) = bounds
    return left <= x < left + width and top <= y < top + height


def _bounds(display_id):
    import Quartz
    r = Quartz.CGDisplayBounds(display_id)
    return (r.origin.x, r.origin.y), (r.size.width, r.size.height)


class _SckGrabber(cp.Grabber):
    def __init__(self, capture):
        self._capture = capture

    def grab_display_at(self, x, y):
        return self._capture.grab(point=(x, y))

    def grab_main(self):
        return self._capture.grab(point=None)


class MacCapture(cp.ScreenCapture):
    def __init__(self):
        self._content = None
        self._content_at = 0.0

    def permitted(self):
        import Quartz
        return bool(Quartz.CGPreflightScreenCaptureAccess())

    def request_permission(self):
        import Quartz
        return bool(Quartz.CGRequestScreenCaptureAccess())

    def open(self):
        return _SckGrabber(self)

    def _shareable(self):
        # Display and window lists change rarely; refresh every few seconds, not on every frame.
        if self._content is None or time.monotonic() - self._content_at > 5:
            import ScreenCaptureKit as SCK
            content, error = _call_async(
                lambda h: SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                    True, True, h), _WAIT)
            if content is None:
                raise PermissionError(f"Screen Recording permission is needed ({error})")
            self._content, self._content_at = content, time.monotonic()
        return self._content

    def grab(self, point):
        import Quartz
        import ScreenCaptureKit as SCK

        content = self._shareable()
        displays = list(content.displays())
        if not displays:
            raise OSError("No display to capture")
        main_id = Quartz.CGMainDisplayID()
        display = next((d for d in displays if point and _display_contains(_bounds(d.displayID()), *point)), None)
        display = display or next((d for d in displays if d.displayID() == main_id), displays[0])
        # Capy's own windows (the hub, the mini bar) never end up in your history.
        own = [w for w in content.windows()
               if w.owningApplication() is not None and w.owningApplication().processID() == os.getpid()]
        content_filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, own)
        mode = Quartz.CGDisplayCopyDisplayMode(display.displayID())
        scale = (Quartz.CGDisplayModeGetPixelWidth(mode) / Quartz.CGDisplayModeGetWidth(mode)) if mode else 1
        config = SCK.SCStreamConfiguration.alloc().init()
        config.setWidth_(int(display.width() * scale))
        config.setHeight_(int(display.height() * scale))
        config.setShowsCursor_(False)
        image, error = _call_async(
            lambda h: SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                content_filter, config, h), _WAIT)
        if image is None:
            raise OSError(f"Screen capture failed ({error})")
        return _cgimage_to_pil(image)

    def idle_seconds(self):
        import Quartz
        return float(Quartz.CGEventSourceSecondsSinceLastEventType(
            Quartz.kCGEventSourceStateCombinedSessionState, Quartz.kCGAnyInputEventType))

    def foreground_window(self):
        import AppKit
        import Quartz

        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None or app.isHidden():
            return None
        pid = app.processIdentifier()
        windows = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        return _front_window(pid, windows, app.localizedName() or "",
                             app.executableURL().path() if app.executableURL() else "")


def _front_window(pid, windows, name, exe):
    """Pick the app's topmost normal window from CGWindowList entries (front to back). Pure, for tests."""
    win = next((w for w in windows if w.get("kCGWindowOwnerPID") == pid and w.get("kCGWindowLayer", 0) == 0), None)
    if win is None:
        return None
    b = win.get("kCGWindowBounds") or {}
    x, y, w, h = (float(b.get(k, 0)) for k in ("X", "Y", "Width", "Height"))
    return {
        "hwnd": int(win.get("kCGWindowNumber", 0)),
        # Window titles need Screen Recording permission; without it macOS returns none.
        "title": str(win.get("kCGWindowName") or name),
        "exe": exe,
        "app": Path(exe).name if exe else name,
        "cx": int(x + w / 2),  # global display points, the space grab_display_at uses
        "cy": int(y + h / 2),
    }


# --------------------------------------------------------------------------- OCR (Vision)

def _utf16_offsets(text):
    """Python index -> UTF-16 index (NSRange units) for every position in text, including the end."""
    out, n = [], 0
    for ch in text:
        out.append(n)
        n += 2 if ord(ch) > 0xFFFF else 1
    out.append(n)
    return out


def _to_pixels(box, width, height):
    """Vision's normalized, bottom-left-origin rect -> image pixels with a top-left origin."""
    (x, y), (w, h) = box
    return {"x": x * width, "y": (1 - y - h) * height, "w": w * width, "h": h * height}


class VisionOcr(cp.TextRecognizer):
    def lines(self, img):
        import Foundation
        import Vision

        buf = io.BytesIO()
        img.convert("RGB").save(buf, "TIFF")
        data = Foundation.NSData.dataWithBytes_length_(buf.getvalue(), buf.tell())
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(True)
        if hasattr(request, "setAutomaticallyDetectsLanguage_"):  # macOS 13+
            request.setAutomaticallyDetectsLanguage_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise OSError(f"Vision text recognition failed ({error})")
        lines = []
        for obs in request.results() or []:
            candidates = obs.topCandidates_(1)
            if not candidates:
                continue
            cand = candidates[0]
            text = str(cand.string())
            offsets = _utf16_offsets(text)
            words = []
            for m in re.finditer(r"\S+", text):
                start, end = offsets[m.start()], offsets[m.end()]
                rect, _ = cand.boundingBoxForRange_error_(Foundation.NSMakeRange(start, end - start), None)
                if rect is None:
                    continue
                bb = rect.boundingBox()
                words.append({"text": m.group(), **_to_pixels(
                    (tuple(bb.origin), tuple(bb.size)), img.width, img.height)})
            bb = obs.boundingBox()
            lines.append({"text": text, "words": words,
                          "_top": _to_pixels((tuple(bb.origin), tuple(bb.size)), img.width, img.height)})
        return _reading_order(lines)


def _reading_order(lines):
    """Top to bottom, then left to right (Vision's own order is not guaranteed)."""
    lines.sort(key=lambda ln: (round(ln["_top"]["y"] / max(ln["_top"]["h"], 1)), ln["_top"]["x"]))
    for ln in lines:
        del ln["_top"]
    return lines


# --------------------------------------------------------------------------- encryption (Keychain + AES-GCM)

MAGIC = b"CSK1"  # Capy Space Keychain envelope, version 1: MAGIC | 12-byte nonce | ciphertext+tag
_NONCE = 12
_INFO = {cp.HISTORY: b"capy-space/history/v1", cp.MEMORY_AND_SIM: b"capy-space/memory-and-sim/v1"}
_ERR_NOT_FOUND, _ERR_DUPLICATE = -25300, -25299


class KeychainKeyStore:
    """The 256-bit master key, created on first use, kept as a this-device-only generic password."""
    SERVICE = "Capy Space"
    ACCOUNT = "data-key-v1"

    def _query(self, **extra):
        import Security
        q = {Security.kSecClass: Security.kSecClassGenericPassword,
             Security.kSecAttrService: self.SERVICE, Security.kSecAttrAccount: self.ACCOUNT}
        q.update({getattr(Security, k): v for k, v in extra.items()})
        return q

    def _read(self):
        import Security
        status, data = Security.SecItemCopyMatching(
            self._query(kSecReturnData=True, kSecMatchLimit=Security.kSecMatchLimitOne), None)
        if status == _ERR_NOT_FOUND:
            return None
        if status != 0:
            raise OSError(f"Keychain read failed ({status})")
        return bytes(data)

    def get_or_create(self) -> bytes:
        import Foundation
        import Security
        key = self._read()
        if key is not None:
            return key
        key = secrets.token_bytes(32)
        status, _ = Security.SecItemAdd(self._query(
            kSecValueData=Foundation.NSData.dataWithBytes_length_(key, len(key)),
            kSecAttrAccessible=Security.kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            kSecAttrLabel="Capy Space data key"), None)
        if status == _ERR_DUPLICATE:  # another Capy process created it first: use theirs
            return self._read()
        if status != 0:
            raise OSError(f"Keychain write failed ({status})")
        return key


class KeychainAesGcm(cp.DataProtector):
    def __init__(self, store=None):
        self._store = store or KeychainKeyStore()
        self._keys: dict[int, bytes] = {}
        self._lock = threading.Lock()

    def _key(self, profile):
        if profile not in _INFO:
            raise ValueError("Unknown encryption profile")
        with self._lock:
            if profile not in self._keys:
                from cryptography.hazmat.primitives import hashes
                from cryptography.hazmat.primitives.kdf.hkdf import HKDF
                master = self._store.get_or_create()
                if len(master) != 32:
                    raise ValueError("Invalid Capy Space data key in the Keychain")
                self._keys[profile] = HKDF(hashes.SHA256(), 32, None, _INFO[profile]).derive(master)
            return self._keys[profile]

    def protect(self, data, profile):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if not isinstance(data, bytes):
            raise TypeError("protect requires bytes")
        nonce = secrets.token_bytes(_NONCE)
        return MAGIC + nonce + AESGCM(self._key(profile)).encrypt(nonce, data, _INFO[profile])

    def unprotect(self, data, profile):
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if not isinstance(data, bytes):
            raise TypeError("unprotect requires bytes")
        if len(data) < len(MAGIC) + _NONCE + 16 or not data.startswith(MAGIC):
            raise ValueError("Not Capy Space encrypted data")
        nonce, body = data[len(MAGIC):len(MAGIC) + _NONCE], data[len(MAGIC) + _NONCE:]
        try:
            return AESGCM(self._key(profile)).decrypt(nonce, body, _INFO[profile])
        except InvalidTag:
            raise ValueError("Capy Space data failed its integrity check (wrong key, profile or tampered)") from None


# --------------------------------------------------------------------------- unlock (Touch ID)

# LAError codes -> the shared result vocabulary
_LA_RESULTS = {
    -1: cp.RETRIES_EXHAUSTED,   # authenticationFailed
    -2: cp.CANCELED,            # userCancel
    -3: cp.CANCELED,            # userFallback
    -4: cp.CANCELED,            # systemCancel
    -5: cp.NOT_CONFIGURED,      # passcodeNotSet
    -6: cp.DEVICE_NOT_PRESENT,  # biometryNotAvailable
    -7: cp.NOT_CONFIGURED,      # biometryNotEnrolled
    -8: cp.RETRIES_EXHAUSTED,   # biometryLockout
    -9: cp.CANCELED,            # appCancel
    -10: cp.ERROR,              # invalidContext
    -1004: cp.DEVICE_BUSY,      # notInteractive
}


def la_result(success, error) -> str:
    if success:
        return cp.VERIFIED
    return _LA_RESULTS.get(int(error.code()) if error is not None else 0, cp.ERROR)


def _screen_locked() -> bool:
    import Quartz
    info = Quartz.CGSessionCopyCurrentDictionary() or {}
    return bool(info.get("CGSSessionScreenIsLocked")) or not info.get("kCGSSessionOnConsoleKey", True)


class TouchId(cp.Unlocker):
    """Touch ID, falling back to the account password (as Hello falls back to the PIN).

    The session is held by this process (Capy Space's server); it ends when the screen locks, the user switches
    away (fast user switching) or session_revoke() is called."""
    name = "Touch ID"

    def __init__(self, screen_locked=_screen_locked):
        self._screen_locked = screen_locked
        self._grant: bytes | None = None
        self._lock = threading.Lock()

    @staticmethod
    def _policy():
        import LocalAuthentication as LA
        return LA, LA.LAPolicyDeviceOwnerAuthentication

    def check(self):
        try:
            LA, policy = self._policy()
            ok, error = LA.LAContext.alloc().init().canEvaluatePolicy_error_(policy, None)
            return cp.AVAILABLE if ok else la_result(False, error)
        except ImportError:
            return cp.DEVICE_NOT_PRESENT

    def verify(self, message):
        LA, policy = self._policy()
        ctx = LA.LAContext.alloc().init()
        try:
            success, error = _call_async(
                lambda h: ctx.evaluatePolicy_localizedReason_reply_(policy, message, h), _VERIFY_WAIT)
        except TimeoutError:
            ctx.invalidate()
            return cp.CANCELED
        return la_result(success, error)

    def session_grant(self):
        with self._lock:
            if self._grant is not None and self._screen_locked():
                self._grant = None
            return self._grant

    def session_active(self):
        return self.session_grant() is not None

    def session_unlock(self):
        if self.session_active():
            return cp.VERIFIED
        result = self.verify("unlock Capy Space to see your screen history, meeting notes and files")
        with self._lock:
            self._grant = secrets.token_bytes(16) if result == cp.VERIFIED else None
        return result

    def session_revoke(self):
        with self._lock:
            self._grant = None


def create() -> cp.Platform:
    return cp.Platform("macos", MacCapture(), VisionOcr(), KeychainAesGcm(), TouchId())
