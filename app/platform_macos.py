"""macOS implementation of the platform layer (capyplatform.py).

* Screen capture: ScreenCaptureKit (SCScreenshotManager, macOS 14+), needs Screen Recording permission.
  Frontmost window from NSWorkspace + CGWindowList; idle time from CGEventSource.
* OCR: Vision's VNRecognizeTextRequest (accurate, language correction, automatic language), with per-word boxes.
* Encryption: AES-256-GCM. One random 256-bit key lives in the login Keychain as a generic password (see
  KeychainKeyStore for exactly what that protects against). Each profile gets its own
  subkey via HKDF, and the profile is bound as associated data, the same separation DPAPI entropy gives on Windows.
* Unlock: LocalAuthentication with LAPolicyDeviceOwnerAuthentication, including Touch ID and the Mac password.
  Authentication lasts for the running app and macOS login, and access pauses whenever the login is inactive.

Native frameworks come from PyObjC (requirements-macos.txt) and are imported only when used, so this module
imports anywhere and its pure parts are unit tested on any OS.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

import capyplatform as cp
from macpool import input_idle_seconds, pooled

log = logging.getLogger("myrecall")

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


_CONTENT_REFRESH = 30  # seconds between SCShareableContent queries


def capture_scale(points_wide, native_scale, max_width=None):
    """Pixels per point to capture at. Full Retina resolution unless max_width asks for less, and never below one
    pixel per point, so text stays as sharp as the display draws it for OCR. A 1512-point MacBook display at
    max_width 1920 is captured 1920 pixels wide instead of 3024 (likewise for a window): 2.5x fewer pixels to copy, compare and read."""
    if not max_width or points_wide <= 0:
        return native_scale
    return max(1.0, min(native_scale, max_width / points_wide)) if native_scale >= 1 else native_scale


def _display_contains(bounds, x, y):
    """bounds: ((left, top), (width, height)) in global points, top-left origin (CGDisplayBounds)."""
    (left, top), (width, height) = bounds
    return left <= x < left + width and top <= y < top + height


def _bounds(display_id):
    import Quartz
    r = Quartz.CGDisplayBounds(display_id)
    return (r.origin.x, r.origin.y), (r.size.width, r.size.height)


APP_BUNDLE_ID = "io.github.bschmidy10.capyspace"  # macos/Resources/Info.plist


def _is_capy(app) -> bool:
    return app is not None and (app.processID() == os.getpid() or app.bundleIdentifier() == APP_BUNDLE_ID)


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

    @pooled
    def permitted(self):
        import Quartz
        return bool(Quartz.CGPreflightScreenCaptureAccess())

    @pooled
    def request_permission(self):
        import Quartz
        return bool(Quartz.CGRequestScreenCaptureAccess())

    def open(self):
        return _SckGrabber(self)

    @pooled
    def _shareable(self):
        # Displays and apps change rarely, and asking for the list wakes the window server for every window on
        # screen: refresh it every half minute, not on every frame. grab_window refreshes early when a window is new.
        if self._content is None or time.monotonic() - self._content_at > _CONTENT_REFRESH:
            import ScreenCaptureKit as SCK
            content, error = _call_async(
                lambda h: SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                    True, True, h), _WAIT)
            if content is None:
                raise PermissionError(f"Screen Recording permission is needed ({error})")
            self._content, self._content_at = content, time.monotonic()
        return self._content

    @pooled
    def grab(self, point):
        import Quartz
        import ScreenCaptureKit as SCK

        if not hasattr(SCK, "SCScreenshotManager"):
            raise PermissionError("Screen history needs macOS 14 (Sonoma) or later")
        content = self._shareable()
        displays = list(content.displays())
        if not displays:
            raise OSError("No display to capture")
        main_id = Quartz.CGMainDisplayID()
        display = next((d for d in displays if point and _display_contains(_bounds(d.displayID()), *point)), None)
        display = display or next((d for d in displays if d.displayID() == main_id), displays[0])
        # Capy's own windows (the hub panel of the menu-bar app, the mini bar) never end up in your history. Excluding
        # the apps (not a window list) also covers windows opened after the cached list was taken.
        own = [a for a in content.applications() if _is_capy(a)]
        content_filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
            display, own, [])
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

    def window_text(self, window):
        return window_text(window.get("pid") or 0)

    @pooled
    def grab_window(self, window_id, max_width=None):
        """One window's own pixels, even when another window (Capy's panel) covers it. None if it's gone.
        max_width (screen history passes image_max_width) caps the capture, never below one pixel per point."""
        import ScreenCaptureKit as SCK

        win = next((w for w in self._shareable().windows() if int(w.windowID()) == int(window_id)), None)
        if win is None:
            self._content = None  # the list may be stale: refresh once
            win = next((w for w in self._shareable().windows() if int(w.windowID()) == int(window_id)), None)
        if win is None or _is_capy(win.owningApplication()):
            return None
        content_filter = SCK.SCContentFilter.alloc().initWithDesktopIndependentWindow_(win)
        native = float(content_filter.pointPixelScale()) if hasattr(content_filter, "pointPixelScale") else 2.0
        frame = win.frame()
        scale = capture_scale(frame.size.width, native, max_width)
        if frame.size.width < 50 or frame.size.height < 50:
            return None
        config = SCK.SCStreamConfiguration.alloc().init()
        config.setWidth_(int(frame.size.width * scale))
        config.setHeight_(int(frame.size.height * scale))
        config.setShowsCursor_(False)
        image, error = _call_async(
            lambda h: SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                content_filter, config, h), _WAIT)
        return _cgimage_to_pil(image) if image is not None else None

    @pooled
    def idle_seconds(self):
        return input_idle_seconds()

    @pooled
    def window_state(self, window_id):
        import AppKit
        import Quartz

        if not _login_session()[1]:
            return "away"
        found = [w for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, int(window_id)) or []
                 if int(w.get("kCGWindowNumber", 0)) == int(window_id)]
        if not found:
            return None
        if not found[0].get("kCGWindowIsOnscreen"):
            return "away"
        pid = int(found[0].get("kCGWindowOwnerPID", 0))
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is None:
            return None
        return _front_window(pid, found, app.localizedName() or "",
                             app.executableURL().path() if app.executableURL() else "", app.bundleIdentifier() or "")

    @pooled
    def foreground_window(self):
        import AppKit
        import Quartz

        windows = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        # NSWorkspace.frontmostApplication only updates in a process with a running main run loop, which this
        # server doesn't have; the window list is always current, front to back.
        pid = _front_pid(windows)
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid) if pid else None
        if app is None:
            return None
        return _front_window(pid, windows, app.localizedName() or "",
                             app.executableURL().path() if app.executableURL() else "",
                             app.bundleIdentifier() or "")


def _front_pid(windows):
    """Owner of the frontmost normal (layer 0) window, skipping macOS's own overlays. Pure, for tests."""
    skip = {"Window Server", "Dock", "Control Center", "Notification Center", "SystemUIServer"}
    for w in windows:
        if w.get("kCGWindowLayer", 0) == 0 and w.get("kCGWindowOwnerName") not in skip \
                and float((w.get("kCGWindowBounds") or {}).get("Height", 100)) > 40:
            return int(w.get("kCGWindowOwnerPID", 0)) or None
    return None


# Web apps installed from Chrome, Edge or Brave all run this same small program: use the app's own name instead.
_SHARED_EXECUTABLES = {"app_mode_loader"}


def _front_window(pid, windows, name, exe, bundle=""):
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
        "app": name if name and Path(exe).name in _SHARED_EXECUTABLES or not exe else Path(exe).name,
        "bundle": bundle,  # e.g. com.1password.1password: what exclude_processes matches on a Mac
        "pid": pid,
        "cx": int(x + w / 2),  # global display points, the space grab_display_at uses
        "cy": int(y + h / 2),
    }


@pooled
def context_window_matches(expected):
    """Confirm the selected window is still the top normal window of the same app."""
    import Quartz

    if not _login_session()[1]:
        return False
    windows = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID) or []
    pid = expected.get("pid")
    front = _front_pid(windows)
    if front != pid:
        import AppKit
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(front) if front else None
        if app is None or app.bundleIdentifier() != "io.github.bschmidy10.capyspace":
            return False
    win = next((w for w in windows if w.get("kCGWindowOwnerPID") == pid
                and w.get("kCGWindowLayer", 0) == 0), None)
    return bool(win and win.get("kCGWindowNumber") == expected.get("hwnd")
                and win.get("kCGWindowName") == expected.get("title"))


# --------------------------------------------------------------------------- window text (Accessibility API)

_AX_TEXT_ROLES = {"AXStaticText", "AXTextArea", "AXTextField", "AXHeading", "AXLink", "AXCell"}
_AX_SKIP_ROLES = {"AXSecureTextField", "AXMenuBar", "AXMenu", "AXToolbar", "AXScrollBar"}


def app_control_name(version: str | None = None) -> str:
    """What this macOS calls the permission to read and control other apps (the same as AppControlPermission in
    macos/Sources/CapyCore/MacPermission.swift)."""
    if version is None:
        try:  # from the kernel: platform.mac_ver() can give an older number to a Python built with an older SDK
            version = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.osproductversion"], capture_output=True, text=True,
                                     timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            version = ""
    numbers = re.findall(r"\d+", version)[:2]
    mac = (int(numbers[0]), int(numbers[1]) if len(numbers) > 1 else 0) if numbers else (0, 0)
    return ("System & App Protection Override" if mac >= (27, 3) else
            "Device Control and Data Access" if mac[0] == 27 else "Accessibility")


def app_control_steps(version: str | None = None) -> str:
    """How to allow Capy to read and control other apps."""
    name = app_control_name(version)
    return (f"allow Capy Space in System Settings › Privacy & Security › {name}"
            + (": click + and choose Capy Space" if name.startswith("System & App") else ""))


@pooled
def accessibility_trusted(prompt: bool = False) -> bool:
    """Whether macOS lets Capy read other apps' text (System Settings > Privacy & Security > Accessibility)."""
    try:
        import ApplicationServices as AS
        if prompt:
            return bool(AS.AXIsProcessTrustedWithOptions({AS.kAXTrustedCheckOptionPrompt: True}))
        return bool(AS.AXIsProcessTrusted())
    except Exception:
        return False


def _ax(element, attribute):
    import ApplicationServices as AS
    err, value = AS.AXUIElementCopyAttributeValue(element, attribute, None)
    return value if err == 0 else None


@pooled
def window_text(pid: int, limit: int = 12000, budget: float = 1.2) -> str:
    """The focused window's real text through the Accessibility API (the UI Automation counterpart): exact, unlike
    OCR. Password fields are never read. Empty when Capy isn't trusted for Accessibility or the app exposes nothing;
    the caller falls back to OCR."""
    if not pid or not accessibility_trusted():
        return ""
    import ApplicationServices as AS
    deadline = time.monotonic() + budget
    app = AS.AXUIElementCreateApplication(int(pid))
    AS.AXUIElementSetMessagingTimeout(app, 0.25)
    root = _ax(app, "AXFocusedWindow")
    if root is None:
        return ""
    parts, size, queue, seen = [], 0, [root], 0
    while queue and size < limit and seen < 4000 and time.monotonic() < deadline:
        el = queue.pop(0)
        seen += 1
        role = str(_ax(el, "AXRole") or "")
        if role in _AX_SKIP_ROLES:
            continue
        if role in _AX_TEXT_ROLES:
            value = _ax(el, "AXValue")
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
                size += len(value)
                if role in ("AXTextArea",):
                    continue  # a document body: its children repeat it
        children = _ax(el, "AXChildren")
        if children:
            queue.extend(children)
    return "\n".join(parts)[:limit]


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


def read_text(data, width, height, cpu=False):
    """Vision's lines for one TIFF image. `cpu` asks it to stay off the Neural Engine and the GPU."""
    import Foundation
    import Vision

    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)
    if hasattr(request, "setAutomaticallyDetectsLanguage_"):  # macOS 13+
        request.setAutomaticallyDetectsLanguage_(True)
    if cpu and hasattr(request, "setComputeDevice_forComputeStage_"):  # macOS 14+
        stages, _ = request.supportedComputeStageDevicesAndReturnError_(None)
        for stage, devices in (stages or {}).items():
            device = next((d for d in devices if "CPU" in type(d).__name__), None)
            if device is not None:
                request.setComputeDevice_forComputeStage_(device, stage)
    data = Foundation.NSData.dataWithBytes_length_(data, len(data))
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
            words.append({"text": m.group(), **_to_pixels((tuple(bb.origin), tuple(bb.size)), width, height)})
        bb = obs.boundingBox()
        lines.append({"text": text, "words": words,
                      "_top": _to_pixels((tuple(bb.origin), tuple(bb.size)), width, height)})
    return _reading_order(lines)


def _read_text_apart(data, width, height):
    """read_text in a new process (visionocr.py). The image goes through a pipe and is never written to disk."""
    done = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("visionocr.py")), str(width), str(height)],
                          input=data, capture_output=True, timeout=_APART_WAIT)
    if done.returncode:
        raise OSError(f"Vision text recognition failed in a new process too ({done.stderr[-300:].decode('utf-8', 'replace')})")
    return json.loads(done.stdout)


_APART_WAIT = 90     # seconds: macOS may prepare its text model again, which took 34 s once
_APART_FOR = 600     # seconds to keep using a new process before trying this one again


class VisionOcr(cp.TextRecognizer):
    """Vision fails now and then for a single image, and can get stuck in a long-running process: one run failed every
    time for two days until Capy restarted. So a failure is tried again, then handed to a new process."""

    def __init__(self):
        self._apart_until = 0.0

    @pooled
    def lines(self, img):
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "TIFF")
        image = buf.getvalue(), img.width, img.height
        if time.monotonic() >= self._apart_until:
            for cpu in (False, True):
                try:
                    return read_text(*image, cpu=cpu)
                except OSError as e:
                    log.warning("reading screen text%s: %s", " again" if cpu else "", e)
        lines = _read_text_apart(*image)
        if time.monotonic() >= self._apart_until:
            log.warning("reading screen text in a new process for %d minutes", _APART_FOR // 60)
            self._apart_until = time.monotonic() + _APART_FOR
        return lines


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


_ERR_INTERACTION_NOT_ALLOWED, _ERR_USER_CANCELED, _ERR_AUTH_FAILED = -25308, -128, -25293
_KEYCHAIN_WAIT = 90  # seconds: long enough to answer a Keychain prompt, short enough to never hang the server


def _keychain_error(status: int, action: str) -> OSError:
    if status == _ERR_INTERACTION_NOT_ALLOWED:
        return OSError(f"Keychain {action} needs your approval, but macOS can't show the prompt here "
                       "(errSecInteractionNotAllowed). Start Capy Space from the menu-bar app while you're logged in.")
    if status in (_ERR_USER_CANCELED, _ERR_AUTH_FAILED):
        return OSError(f"Keychain {action} was denied. Open Capy Space again and choose Always Allow.")
    return OSError(f"Keychain {action} failed ({status})")


_HANDED_KEY: dict[str, bytes | None] = {"key": None}


def accept_handed_key(stdin=None) -> bool:
    """The Mac app holds the data key in the Keychain (macos/Sources/CapySpace/DataKey.swift, item data-key-v2) and
    writes it as one hex line on the server's standard input. Read it once, at startup, before any helper process could
    inherit stdin, then point stdin at /dev/null. True when a key was handed over."""
    if os.environ.pop("CAPY_DATA_KEY_ON_STDIN", "") != "1":
        return False
    import sys
    stream = stdin if stdin is not None else sys.stdin.buffer
    try:
        line = stream.readline(200)
    except (OSError, ValueError):
        line = b""
    finally:
        if stdin is None:
            try:
                devnull = os.open(os.devnull, os.O_RDONLY)
                os.dup2(devnull, 0)
                os.close(devnull)
            except OSError:
                pass
    try:
        key = bytes.fromhex(line.strip().decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        key = b""
    _HANDED_KEY["key"] = key if len(key) == 32 else None
    return _HANDED_KEY["key"] is not None


class KeychainKeyStore:
    """The 256-bit master key, created on first use, kept as a generic password in the login Keychain.

    What this protects, honestly: the item lives in the file-based login keychain, so it is encrypted at rest with
    your login password and readable only while you're logged in. With the Mac app (the usual case) the key is
    data-key-v2, created by Capy Space.app itself and handed to this server on stdin (accept_handed_key), so only that
    app reads it without a prompt. Without the app (./myrecall.sh from a clone) this class reads or creates
    data-key-v1, whose access list trusts the Python executable that created it: another script run with that same
    Python can read it without a prompt; a different program gets a Keychain prompt. (kSecAttrAccessibleWhenUnlockedThisDeviceOnly is requested, but macOS only enforces it in
    the data-protection keychain, which needs a signed app with an access group.) After a Python upgrade the
    executable changes and macOS asks once again; every call here is bounded so the server never hangs on that
    prompt."""
    SERVICE = "Capy Space"
    ACCOUNT = "data-key-v1"
    APP_ACCOUNT = "data-key-v2"  # created and held by Capy Space.app (DataKey.swift)

    def _query(self, account=None, **extra):
        import Security
        q = {Security.kSecClass: Security.kSecClassGenericPassword,
             Security.kSecAttrService: self.SERVICE, Security.kSecAttrAccount: account or self.ACCOUNT}
        q.update({getattr(Security, k): v for k, v in extra.items()})
        return q

    @staticmethod
    def _bounded(call, action):
        done, box = threading.Event(), {}

        def run():
            try:
                box["result"] = call()
            except BaseException as e:  # noqa: BLE001 - re-raised on the caller's thread
                box["error"] = e
            done.set()
        threading.Thread(target=run, name="keychain", daemon=True).start()
        if not done.wait(_KEYCHAIN_WAIT):
            raise OSError(f"Keychain {action} is waiting for approval: look for a Keychain prompt and choose "
                          "Always Allow, then open Capy Space again.")
        if "error" in box:
            raise box["error"]
        return box["result"]

    def _read(self):
        import Security

        status, data = self._bounded(lambda: Security.SecItemCopyMatching(
            self._query(kSecReturnData=True, kSecMatchLimit=Security.kSecMatchLimitOne), None), "read")
        if status == _ERR_NOT_FOUND:
            return None
        if status != 0:
            raise _keychain_error(status, "read")
        return bytes(data)

    def _app_key_exists(self) -> bool:
        """Whether the app's own key (v2) exists. Attributes can be read without approval, so this never prompts."""
        import Security
        status, _ = self._bounded(lambda: Security.SecItemCopyMatching(
            self._query(self.APP_ACCOUNT, kSecReturnAttributes=True, kSecMatchLimit=Security.kSecMatchLimitOne),
            None), "check")
        return status == 0

    def get_or_create(self) -> bytes:
        if _HANDED_KEY["key"] is not None:
            return _HANDED_KEY["key"]
        key = self._read()
        if key is not None:
            return key
        if self._app_key_exists():  # never make a second key: everything so far is sealed with the app's
            raise OSError("Capy Space's data key is held by the Capy Space app. Open Capy Space from Applications "
                          "(it starts this service and hands the key over).")
        import Foundation
        import Security
        key = secrets.token_bytes(32)
        status, _ = self._bounded(lambda: Security.SecItemAdd(self._query(
            kSecValueData=Foundation.NSData.dataWithBytes_length_(key, len(key)),
            kSecAttrAccessible=Security.kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            kSecAttrLabel="Capy Space data key"), None), "write")
        if status == _ERR_DUPLICATE:  # another Capy process created it first: use theirs
            return self._read()
        if status != 0:
            raise _keychain_error(status, "write")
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

_HOST_AUTH = None
_UNLOCK_REASON = "unlock Capy Space to see your screen history, meeting notes and files"
_HOST_PURPOSES = {
    _UNLOCK_REASON: "unlock",
    "Confirm with Touch ID to turn off Capy Space protection": "protection",
    "Verify your identity for the Capy Space device check": "device-check",
}


def start_host_channel():
    from mac_host import HostChannel

    global _HOST_AUTH
    _HOST_AUTH = HostChannel.open()
    return _HOST_AUTH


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


@pooled
def _login_session() -> tuple[int | None, bool]:
    import Quartz
    import Security

    # PyObjC can expose callerSecuritySession as a signed -1.
    status, uid_session, flags = Security.SessionGetInfo(Security.callerSecuritySession & 0xffffffff, None, None)
    if status or uid_session in (0, 0xffffffff) or not flags & Security.sessionHasGraphicAccess:
        return None, False
    info = Quartz.CGSessionCopyCurrentDictionary()
    active = bool(info and info.get(Quartz.kCGSessionUserIDKey) == os.getuid()
                  and info.get(Quartz.kCGSessionLoginDoneKey) and info.get(Quartz.kCGSessionOnConsoleKey)
                  and not info.get("CGSSessionScreenIsLocked"))
    return uid_session, active


class TouchId(cp.Unlocker):
    """Touch ID, falling back to the account password (as Hello falls back to the PIN).

    Authentication lasts for this Capy process and macOS login. A locked or
    inactive desktop suspends access and retires the current attachment grant."""
    name = "Touch ID"

    def __init__(self, login_session=_login_session):
        self._login_session = login_session
        self._host_pid = os.getppid() if os.environ.get("CAPY_HOST") == "mac-app" else None
        self._login: int | None = None
        self._grant: bytes | None = None
        self._revision = 0
        self._lock = threading.Lock()

    def _console(self):
        if self._host_pid is not None and (self._host_pid <= 1 or os.getppid() != self._host_pid):
            return None, False
        try:
            return self._login_session()
        except Exception:
            return None, False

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
        if self._host_pid is not None:
            purpose = _HOST_PURPOSES.get(message)
            console = self._console()
            if _HOST_AUTH is None or purpose is None or not console[1]:
                return cp.ERROR
            result = _HOST_AUTH.authenticate(purpose, _VERIFY_WAIT)
            if result == 0:
                return cp.VERIFIED if self._console() == console else cp.CANCELED
            return _LA_RESULTS.get(result, cp.ERROR)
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
            if self._login is None:
                return None
            login, active = self._console()
            if login != self._login:
                self._login = None
                self._grant = None
                self._revision += 1
            elif not active:
                self._grant = None
            elif self._grant is None:
                self._grant = secrets.token_bytes(16)
            return self._grant

    def session_active(self):
        return self.session_grant() is not None

    def session_unlock(self):
        if self.session_active():
            return cp.VERIFIED
        with self._lock:
            login, active = self._console()
            if login is None or not active:
                return cp.CANCELED
            revision = self._revision
        result = self.verify(_UNLOCK_REASON)
        if result != cp.VERIFIED:
            return result
        with self._lock:
            if revision != self._revision or self._console() != (login, True):
                return cp.CANCELED
            self._login = login
            self._grant = secrets.token_bytes(16)
            return cp.VERIFIED

    def session_revoke(self):
        with self._lock:
            self._revision += 1
            self._login = None
            self._grant = None


def create() -> cp.Platform:
    return cp.Platform("macos", MacCapture(), VisionOcr(), KeychainAesGcm(), TouchId())
