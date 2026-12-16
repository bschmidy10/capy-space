"""Transient, point-bound window context for the Active Overlay on macOS (the activecontext.py contract).

The Swift companion in the menu-bar app sends the point (global display points, top-left origin, as Quartz and the
Accessibility API use), the CGWindowID of the window under it and the owning process id. This module checks that
the same window is still the front-most normal window at that point and that its app is still frontmost, applies
the recording exclusions (with a fresh browser address and private-mode check), and reads only the control at the
point through the Accessibility API: a labelled control's name, or the one line of a text field under the pointer.
Password fields, password managers, the login window and Capy itself are refused. For Ask it can add a picture of
that one window (ScreenCaptureKit), which is never stored.

Without the Accessibility permission Ask still works from the picture alone; Do it needs the control.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import io
import os

import activecontext as _shared
from macpool import pooled

_DENIED = _shared._DENIED
_LIMIT = _shared._LIMIT
question_messages = _shared.question_messages

_MODE_UNKNOWN = _shared._MODE_UNKNOWN
_ORIGIN_UNKNOWN = _shared._ORIGIN_UNKNOWN
_SITE_EXCLUDED = _shared._SITE_EXCLUDED
_NEEDS_ACCESS = ("Capy needs Accessibility or Screen Recording to read this window. Turn them on in System Settings "
                 "› Privacy & Security.")
_NEEDS_ACCESSIBILITY = ("Do it needs the Accessibility permission: System Settings › Privacy & Security › "
                        "Accessibility, then turn on Capy Space.")

APP_BUNDLE_ID = "io.github.bschmidy10.capyspace"
PRIVATE_BUNDLES = frozenset({
    APP_BUNDLE_ID, "com.apple.loginwindow", "com.apple.SecurityAgent", "com.apple.keychainaccess",
    "com.apple.Passwords", "com.1password.1password", "com.agilebits.onepassword7", "com.agilebits.onepassword-osx",
    "com.bitwarden.desktop", "org.keepassxc.keepassxc", "com.dashlane.dashlanephonefinal", "com.lastpass.LastPass",
    "com.apple.ScreenSharing", "com.apple.systempreferences.SecurityPrivacyExtension",
})
SKIP_OWNERS = frozenset({"Window Server", "Dock", "Control Center", "Notification Center", "SystemUIServer"})
TEXT_ROLES = frozenset({"AXTextArea", "AXTextField", "AXSearchField", "AXComboBox"})
LABELED_ROLES = frozenset({
    "AXButton", "AXMenuButton", "AXPopUpButton", "AXCheckBox", "AXRadioButton", "AXLink", "AXMenuItem",
    "AXMenuBarItem", "AXStaticText", "AXHeading", "AXCell", "AXRow", "AXOutlineRow", "AXTab", "AXImage",
    "AXDisclosureTriangle", "AXSlider", "AXIncrementor", "AXColorWell",
})
SECURE = "AXSecureTextField"
MAX_DEPTH = 64


class BrowserUnavailable(_shared.BrowserUnavailable):
    """The fixed messages the HTTP route may return to the companion."""

    def __init__(self, message):
        allowed = (_MODE_UNKNOWN, _ORIGIN_UNKNOWN, _SITE_EXCLUDED, _NEEDS_ACCESS, _NEEDS_ACCESSIBILITY)
        PermissionError.__init__(self, message if message in allowed else _ORIGIN_UNKNOWN)


class _Secure(PermissionError):
    """A password field at or around the point: nothing from this window is read, not even its picture."""


def _require(ok):
    if not ok:
        raise PermissionError(_DENIED)


@dataclass(frozen=True)
class _Target:
    x: int
    y: int
    hwnd: int
    pid: int

    @classmethod
    def parse(cls, raw):
        if (type(raw) is not dict or raw.keys() != {"x", "y", "hwnd", "pid"}
                or any(type(v) is not int for v in raw.values())
                or any(not -2**31 <= raw[k] < 2**31 for k in ("x", "y"))
                or not 0 < raw["hwnd"] < 2**32 or not 0 < raw["pid"] < 2**32):
            raise ValueError("Expected a screen point and a window and process ID.")
        return cls(**raw)


@dataclass(frozen=True)
class _Window:
    hwnd: int
    pid: int
    exe: str
    app: str
    bundle: str
    title: str
    bounds: tuple


class Mac:
    """The native calls, kept small so the rules above them can be tested with a fake."""

    def __init__(self):
        import ApplicationServices as AX
        import AppKit
        import Quartz
        self.AX, self.AppKit, self.Quartz = AX, AppKit, Quartz

    def windows(self):
        Q = self.Quartz
        return list(Q.CGWindowListCopyWindowInfo(
            Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements, Q.kCGNullWindowID) or [])

    def app(self, pid):
        running = self.AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if running is None or running.isTerminated():
            return None
        url = running.executableURL()
        return {"name": str(running.localizedName() or ""), "exe": str(url.path()) if url else "",
                "bundle": str(running.bundleIdentifier() or "")}

    def trusted(self):
        return bool(self.AX.AXIsProcessTrusted())

    def element_at(self, x, y):
        system = self.AX.AXUIElementCreateSystemWide()
        self.AX.AXUIElementSetMessagingTimeout(system, 1.0)
        err, element = self.AX.AXUIElementCopyElementAtPosition(system, float(x), float(y), None)
        return element if err == 0 else None

    def attr(self, element, name):
        err, value = self.AX.AXUIElementCopyAttributeValue(element, name, None)
        return value if err == 0 else None

    def pid_of(self, element):
        err, pid = self.AX.AXUIElementGetPid(element, None)
        return int(pid) if err == 0 else None

    def frame(self, element):
        AX = self.AX
        position, size = self.attr(element, "AXPosition"), self.attr(element, "AXSize")
        if position is None or size is None:
            return None
        ok_p, p = AX.AXValueGetValue(position, AX.kAXValueCGPointType, None)
        ok_s, s = AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)
        return (round(p.x), round(p.y), round(s.width), round(s.height)) if ok_p and ok_s else None

    def line_at(self, element, x, y):
        """The one line of a text control under the point, through the parameterized text attributes."""
        AX = self.AX

        def param(name, argument):
            err, value = AX.AXUIElementCopyParameterizedAttributeValue(element, name, argument, None)
            return value if err == 0 else None

        point = AX.AXValueCreate(AX.kAXValueCGPointType, self.Quartz.CGPointMake(float(x), float(y)))
        hit = param("AXRangeForPosition", point)
        if hit is None:
            return None
        ok, found = AX.AXValueGetValue(hit, AX.kAXValueCFRangeType, None)
        if not ok:
            return None
        line = param("AXLineForIndex", int(found.location))
        line_range = param("AXRangeForLine", line) if line is not None else None
        text = param("AXStringForRange", line_range) if line_range is not None else None
        return str(text) if text is not None else None

    def grab_window(self, hwnd):
        import platform_macos
        return platform_macos.MacCapture().grab_window(hwnd)


def _contains(bounds, x, y):
    left, top, width, height = bounds
    return left <= x < left + width and top <= y < top + height


def _bounds(entry):
    b = entry.get("kCGWindowBounds") or {}
    return tuple(round(float(b.get(k, 0))) for k in ("X", "Y", "Width", "Height"))


def _normal(entry):
    return (entry.get("kCGWindowLayer", 0) == 0 and entry.get("kCGWindowOwnerName") not in SKIP_OWNERS
            and float(entry.get("kCGWindowAlpha", 1) or 0) > 0)


def _own(helper_pid):
    return {os.getpid(), os.getppid(), *((helper_pid,) if helper_pid else ())}


def _window(mac, t, helper_pid):
    """The front-most normal window at the point must be the target, and its app must be frontmost."""
    own = _own(helper_pid)
    listed = [w for w in mac.windows() if _normal(w) and int(w.get("kCGWindowOwnerPID", 0)) not in own]
    _require(listed)
    hit = next((w for w in listed if _contains(_bounds(w), t.x, t.y)), None)
    _require(hit is not None and int(hit.get("kCGWindowNumber", 0)) == t.hwnd
             and int(hit.get("kCGWindowOwnerPID", 0)) == t.pid)
    front = next((w for w in listed if float(_bounds(w)[3]) > 40), None)
    _require(front is not None and int(front.get("kCGWindowOwnerPID", 0)) == t.pid)
    info = mac.app(t.pid)
    _require(info is not None and info["bundle"] not in PRIVATE_BUNDLES and (info["exe"] or info["name"]))
    app = os.path.basename(info["exe"]) if info["exe"] else info["name"]
    return _Window(t.hwnd, t.pid, info["exe"], app, info["bundle"],
                   str(hit.get("kCGWindowName") or info["name"]), _bounds(hit))


def _excluded(exclusion, settings, window):
    metadata = {"hwnd": window.hwnd, "pid": window.pid, "exe": window.exe, "app": window.app,
                "bundle": window.bundle, "title": window.title}
    reason = exclusion(settings, metadata, capture=True)
    if reason is None:
        return
    if "private" in reason:
        raise BrowserUnavailable(_MODE_UNKNOWN)
    if "website address" in reason:
        raise BrowserUnavailable(_ORIGIN_UNKNOWN)
    if reason.startswith("excluded website"):
        raise BrowserUnavailable(_SITE_EXCLUDED)
    raise PermissionError(_DENIED)


def _element(mac, t, window):
    """The control at the point, its ancestry up to its window, and that window's frame."""
    element = mac.element_at(t.x, t.y)
    _require(element is not None and mac.pid_of(element) == t.pid)
    path, current = [], element
    for _ in range(MAX_DEPTH):
        role = str(mac.attr(current, "AXRole") or "")
        subrole = str(mac.attr(current, "AXSubrole") or "")
        if SECURE in (role, subrole):
            raise _Secure(_DENIED)
        path.append(role)
        if role == "AXWindow":
            break
        current = mac.attr(current, "AXParent")
        _require(current is not None)
    else:
        raise PermissionError(_DENIED)
    frame = mac.frame(current)
    _require(frame is not None and _contains(frame, t.x, t.y))
    return element, tuple(path), mac.frame(element)


def _read(mac, element, path, t):
    role = path[0]
    if role in TEXT_ROLES:
        value = mac.line_at(element, t.x, t.y)
    else:
        _require(role in LABELED_ROLES)  # labelled controls, never whole panes, web areas or windows
        value = next((v for v in (mac.attr(element, "AXTitle"), mac.attr(element, "AXDescription"),
                                  mac.attr(element, "AXValue")) if isinstance(v, str) and v.strip()), None)
        if role == "AXImage" and not value:
            return "Image"
    _require(isinstance(value, str) and 0 < len(value.strip()) and len(value) <= _LIMIT)
    return value.strip()


def _picture(mac, hwnd):
    from PIL import Image
    image = mac.grab_window(hwnd)
    if image is None:
        return None
    image = image.convert("RGB")
    image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


@pooled
def capture(cfg, target, *, excluded, locked, helper_foreground=None, helper_pid=None, grant_id=None,
            want_image=False, mac=None):
    """Bind the control at the point. Same contract and result shape as activecontext.capture."""
    t = _Target.parse(target)
    if type(want_image) is not bool:
        raise ValueError("want_image must be a boolean.")
    try:
        mac = mac or Mac()

        def snapshot(settings, exclusion, is_locked, registered, generation):
            policy = _shared._policy(settings, is_locked, generation)
            window = _window(mac, t, registered)
            _excluded(exclusion, settings, window)
            return policy, window

        original = (cfg, excluded, locked, helper_pid, grant_id)
        bound = snapshot(*original)
        from shieldredaction import sanitize_text

        text, path, digest, frame = "", None, None, None
        if mac.trusted():
            try:
                element, path, frame = _element(mac, t, bound[1])
                raw = _read(mac, element, path, t)
                digest = hashlib.sha256(raw.encode()).digest()
                text = sanitize_text(raw)["text"]
            except _Secure:
                raise
            except PermissionError:
                if not want_image:  # Do it needs a control; Ask can still use the picture of the window
                    raise
                text, path, digest, frame = "", None, None, None
        elif not want_image:
            raise BrowserUnavailable(_NEEDS_ACCESSIBILITY)
        image = _picture(mac, t.hwnd) if want_image else None
        if not text and not image:
            raise BrowserUnavailable(_NEEDS_ACCESS)
        _require(snapshot(*original) == bound)

        binding = _shared._Binding(vars(t))

        def resolve(policy):
            _require(dict(binding) == vars(t) and snapshot(*policy) == bound)
            if path is None:
                return None
            element, current_path, current_frame = _element(mac, t, bound[1])
            _require(current_path == path and current_frame == frame)
            current = _read(mac, element, current_path, t)
            _require(hashlib.sha256(current.encode()).digest() == digest and snapshot(*policy) == bound)
            return element

        def check_binding(cfg_now, exclusion, is_locked, registered=None, helper=None, generation=None):
            try:
                resolve((cfg_now, exclusion, is_locked, registered, generation))
            except BrowserUnavailable:
                raise
            except Exception:
                raise PermissionError(_DENIED) from None

        def resolve_element():
            try:
                _require(path is not None)
                return resolve((cfg, excluded, locked, helper_pid, grant_id))
            except Exception:
                raise PermissionError(_DENIED) from None

        binding.check = check_binding
        binding.text = text
        binding.image = image

        def verify_original():
            check_binding(cfg, excluded, locked, helper_pid, None, grant_id)
        verify_original()
        source = "ax" if text else "image"
        result = {"target": binding, "source": source, "text": text, "verify": verify_original,
                  "observation": {"source": source, "text": text}, "resolve_element": resolve_element}
        if image:
            result["image"] = image
        return result
    except BrowserUnavailable:
        raise
    except Exception:
        raise PermissionError(_DENIED) from None


@pooled
def verify(cfg, binding, *, excluded, locked, helper_pid=None, helper_foreground=None, grant_id=None):
    _require(type(binding) is _shared._Binding)
    binding.check(cfg, excluded, locked, helper_pid, helper_foreground, grant_id)
    return True
