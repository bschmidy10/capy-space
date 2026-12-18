"""The desktop half of "Do it for me" (agent.py) on macOS, through the Accessibility API.

agent.py keeps the planning, approvals and hard rails (no passwords or secrets typed, no Escape, every change shown
first); this module only does what Windows UI Automation does there: list windows, read a window's controls, bring a
window to the front, press a control, put text into a field, type, press keys and open an app.

It needs the Accessibility permission for Capy Space (System Settings › Privacy & Security › Accessibility). Calls
to an app that stops responding give up after a second instead of hanging the agent.
"""
from __future__ import annotations

import os
import subprocess
import time

ROLES = {
    "AXButton": "button", "AXMenuButton": "button", "AXDisclosureTriangle": "button",
    "AXTextField": "field", "AXTextArea": "field", "AXSearchField": "field", "AXSecureTextField": "field",
    "AXComboBox": "dropdown", "AXPopUpButton": "dropdown",
    "AXMenuItem": "menu item", "AXMenuBarItem": "menu item",
    "AXLink": "link", "AXCheckBox": "checkbox", "AXRadioButton": "option",
    "AXRow": "list item", "AXOutlineRow": "tree item", "AXTab": "tab",
    "AXWebArea": "document", "AXStaticText": "text",
}
VALUE_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXWebArea"}
MAX_VISITED, MAX_LISTED = 1500, 140
TIMEOUT = 1.0

# Carbon virtual key codes (HIToolbox/Events.h, ANSI layout), as in macos/Sources/CapyCore/HotkeySpec.swift.
KEYS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 117, "del": 117,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111,
}
# CGEventFlags. The model learned Windows shortcuts too: "win" is Command here.
MODIFIERS = {"cmd": 1 << 20, "command": 1 << 20, "win": 1 << 20, "ctrl": 1 << 18, "control": 1 << 18,
             "alt": 1 << 19, "option": 1 << 19, "opt": 1 << 19, "shift": 1 << 17}


def parse_combo(keys: str) -> tuple[int, int]:
    """'cmd+shift+s' -> (key code, CGEvent flags). Exactly one non-modifier key."""
    parts = [p.strip().lower() for p in str(keys).replace(" ", "+").split("+") if p.strip()]
    flags, codes = 0, []
    for part in parts:
        if part in MODIFIERS:
            flags |= MODIFIERS[part]
        elif part in KEYS:
            codes.append(KEYS[part])
        else:
            raise ValueError(f"unknown key in {keys}")
    if len(codes) != 1:
        raise ValueError(f"press one key at a time, with modifiers (got {keys})")
    return codes[0], flags


class Window:
    """A top-level window: its app's pid, the AX element, title and app name."""

    def __init__(self, pid: int, element, title: str, app: str):
        self.pid, self.element, self.title, self.app = pid, element, title, app

    def __eq__(self, other):
        return isinstance(other, Window) and other.pid == self.pid and other.element == self.element

    def __hash__(self):
        return hash(self.pid)


class Element:
    """One control from read(): the AX element plus what the approval card shows."""

    def __init__(self, element, role: str, label: str, secure: bool):
        self.element, self.role, self.label, self.secure = element, role, label, secure


class Desktop:
    def __init__(self):
        import AppKit
        import ApplicationServices as AX
        import Quartz

        self.AX, self.AppKit, self.Quartz = AX, AppKit, Quartz
        if not AX.AXIsProcessTrustedWithOptions({AX.kAXTrustedCheckOptionPrompt: True}):
            raise PermissionError("Capy Space needs the Accessibility permission to work other apps: System Settings › "
                                  "Privacy & Security › Accessibility, turn on Capy Space, then try again.")

    # ---- AX helpers
    def _get(self, element, name):
        err, value = self.AX.AXUIElementCopyAttributeValue(element, name, None)
        return value if err == 0 else None

    def _set(self, element, name, value) -> bool:
        return self.AX.AXUIElementSetAttributeValue(element, name, value) == 0

    def _app(self, pid: int):
        app = self.AX.AXUIElementCreateApplication(pid)
        self.AX.AXUIElementSetMessagingTimeout(app, TIMEOUT)
        return app

    # ---- windows
    def windows(self) -> list[Window]:
        AppKit = self.AppKit
        out = []
        own = os.getpid(), os.getppid()  # the server, and Capy Space.app that runs it
        for running in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
            if running.activationPolicy() != AppKit.NSApplicationActivationPolicyRegular:
                continue
            pid = int(running.processIdentifier())
            if pid in own:
                continue
            app = self._app(pid)
            for window in self._get(app, "AXWindows") or []:
                title = str(self._get(window, "AXTitle") or "")
                if title and not self._get(window, "AXMinimized"):
                    out.append(Window(pid, window, title, str(running.localizedName() or "")))
                elif title:
                    out.append(Window(pid, window, title + " (minimized)", str(running.localizedName() or "")))
        return out[:60]

    def frontmost(self) -> Window | None:
        running = self.AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if running is None:
            return None
        pid = int(running.processIdentifier())
        window = self._get(self._app(pid), "AXFocusedWindow")
        if window is None:
            return None
        return Window(pid, window, str(self._get(window, "AXTitle") or ""), str(running.localizedName() or ""))

    def is_front(self, window: Window) -> bool:
        front = self.frontmost()
        return front is not None and front == window

    def focus(self, window: Window) -> bool:
        AppKit = self.AppKit
        if self._get(window.element, "AXMinimized"):
            self._set(window.element, "AXMinimized", False)
        self._set(self._app(window.pid), "AXFrontmost", True)
        running = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(window.pid)
        if running is not None:
            running.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
        self.AX.AXUIElementPerformAction(window.element, "AXRaise")
        self._set(window.element, "AXMain", True)
        for _ in range(10):
            time.sleep(0.1)
            if self.is_front(window):
                return True
        return False

    # ---- controls
    def read(self, window: Window) -> list[tuple[Element, str]]:
        """Visible controls, breadth first: (element, "role: label [= value] [(disabled)]")."""
        out, queue, visited = [], [window.element], 0
        while queue and visited < MAX_VISITED and len(out) < MAX_LISTED:
            element = queue.pop(0)
            visited += 1
            role = str(self._get(element, "AXRole") or "")
            subrole = str(self._get(element, "AXSubrole") or "")
            kind = ROLES.get(role)
            if kind:
                label = self.label(element, role)
                secure = role == "AXSecureTextField" or subrole == "AXSecureTextField"
                if label or kind not in ("text", "list item"):
                    value = ""
                    if role in VALUE_ROLES and not secure:
                        raw = self._get(element, "AXValue")
                        value = str(raw)[:120] if isinstance(raw, str) else ""
                    enabled = self._get(element, "AXEnabled")
                    line = f"{kind}: {label}" + (f" = “{value}”" if value and value != label else "")
                    line += " (password field)" if secure else ""
                    line += " (disabled)" if enabled is False else ""
                    out.append((Element(element, role, label, secure), line))
            if role == "AXStaticText":
                continue
            queue.extend(self._get(element, "AXChildren") or [])
        return out

    def label(self, element, role: str = "") -> str:
        for name in ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp", "AXIdentifier"):
            value = self._get(element, name)
            if isinstance(value, str) and value.strip():
                return value.strip()[:80]
        if role == "AXStaticText":
            value = self._get(element, "AXValue")
            if isinstance(value, str):
                return value.strip()[:80]
        title = self._get(element, "AXTitleUIElement")
        if title is not None:
            value = self._get(title, "AXValue")
            if isinstance(value, str):
                return value.strip()[:80]
        return ""

    def alive(self, el: Element) -> bool:
        return self._get(el.element, "AXRole") is not None

    def is_secure(self, el: Element) -> bool:
        return el.secure or self._get(el.element, "AXSubrole") == "AXSecureTextField"

    def press(self, el: Element, check) -> str:
        actions = self._actions(el.element)
        for action in ("AXPress", "AXPick", "AXConfirm", "AXOpen"):
            if action in actions:
                check()
                if self.AX.AXUIElementPerformAction(el.element, action) == 0:
                    time.sleep(0.6)
                    return f"clicked {el.label}"
        x, y = self.center(el)  # no press action: a real click in the middle of the control
        check()
        self.click_at(x, y)
        time.sleep(0.6)
        return f"clicked {el.label} at {int(x)},{int(y)}"

    def _actions(self, element) -> list[str]:
        err, names = self.AX.AXUIElementCopyActionNames(element, None)
        return [str(n) for n in names or []] if err == 0 else []

    def center(self, el: Element) -> tuple[float, float]:
        AX = self.AX
        position, size = self._get(el.element, "AXPosition"), self._get(el.element, "AXSize")
        if position is None or size is None:
            raise ValueError("this control has no position on screen")
        _, point = AX.AXValueGetValue(position, AX.kAXValueCGPointType, None)
        _, extent = AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)
        return point.x + extent.width / 2, point.y + extent.height / 2

    def click_at(self, x: float, y: float):
        Q = self.Quartz
        for kind in (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp):
            event = Q.CGEventCreateMouseEvent(None, kind, (x, y), Q.kCGMouseButtonLeft)
            Q.CGEventPost(Q.kCGHIDEventTap, event)
            time.sleep(0.03)

    def set_value(self, el: Element, text: str, check) -> bool:
        """Put text straight into a field (AXValue), like UIA's ValuePattern. False when the field won't take it."""
        settable = self.AX.AXUIElementIsAttributeSettable(el.element, "AXValue", None)
        if not (isinstance(settable, tuple) and settable[0] == 0 and settable[1]):
            return False
        check()
        if not self._set(el.element, "AXValue", text):
            return False
        return self._get(el.element, "AXValue") == text

    def focus_element(self, el: Element):
        self._set(el.element, "AXFocused", True)
        time.sleep(0.2)

    # ---- keyboard
    def type_text(self, text: str, check):
        Q = self.Quartz
        for piece in _pieces(text):
            check()
            if piece in ("\n", "\t"):
                self._key(KEYS["return" if piece == "\n" else "tab"], 0)
                continue
            for down in (True, False):
                event = Q.CGEventCreateKeyboardEvent(None, 0, down)
                Q.CGEventSetFlags(event, 0)
                Q.CGEventKeyboardSetUnicodeString(event, len(piece.encode("utf-16-le")) // 2, piece)
                Q.CGEventPost(Q.kCGHIDEventTap, event)
            time.sleep(0.01)

    def press_keys(self, keys: str, check):
        code, flags = parse_combo(keys)
        check()
        self._key(code, flags)

    def _key(self, code: int, flags: int):
        Q = self.Quartz
        for down in (True, False):
            event = Q.CGEventCreateKeyboardEvent(None, code, down)
            Q.CGEventSetFlags(event, flags)
            Q.CGEventPost(Q.kCGHIDEventTap, event)
            time.sleep(0.02)

    # ---- apps
    def open_app(self, name: str, check) -> str:
        check()
        # The name is one argument to `open -a`, never shell text.
        result = subprocess.run(["/usr/bin/open", "-a", str(name)[:60]], capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            raise ValueError(f"no app called {name} in Applications")
        time.sleep(2.0)
        return f"opened {name}"


def _pieces(text: str, size: int = 16):
    """Text in short runs for CGEventKeyboardSetUnicodeString; Return and Tab become their own key presses."""
    run = ""
    for ch in text.replace("\r\n", "\n"):
        if ch in "\n\t":
            if run:
                yield run
                run = ""
            yield ch
            continue
        run += ch
        if len(run) >= size:
            yield run
            run = ""
    if run:
        yield run


class PointedControl:
    """One approved operation on the control the Active Overlay bound (agent._MacPointedAction). Semantic
    Accessibility calls only: no synthetic clicks or keystrokes, nothing outside the original control."""

    CLICK_ROLES = {"AXButton", "AXCheckBox", "AXMenuButton", "AXPopUpButton"}
    SELECT_ROLES = {"AXRow", "AXOutlineRow", "AXCell", "AXRadioButton", "AXTab"}
    EXPAND_ROLES = {"AXDisclosureTriangle", "AXOutlineRow"}
    TEXT_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}

    def __init__(self, ax=None, appkit=None, front_pid=None):
        if ax is None:
            import ApplicationServices as ax
        self.AX = ax
        self._appkit = appkit
        self._front = front_pid

    def get(self, element, name):
        err, value = self.AX.AXUIElementCopyAttributeValue(element, name, None)
        return value if err == 0 else None

    def pid_of(self, element):
        err, pid = self.AX.AXUIElementGetPid(element, None)
        return int(pid) if err == 0 else None

    def front_pid(self):
        if self._front is not None:
            return self._front()
        import Quartz
        import platform_macos
        windows = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        return platform_macos._front_pid(windows)

    def bring_forward(self, pid):
        """The target app back in front (it normally still is: the overlay panel never activates Capy)."""
        if self.front_pid() == pid:
            return True
        appkit = self._appkit
        if appkit is None:
            import AppKit as appkit
        running = appkit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if running is None:
            return False
        running.activateWithOptions_(appkit.NSApplicationActivateIgnoringOtherApps)
        for _ in range(10):
            time.sleep(0.1)
            if self.front_pid() == pid:
                return True
        return False

    def refusal(self, element, tool):
        """None when the tool fits this control, else the fixed reason to show."""
        role, subrole = str(self.get(element, "AXRole") or ""), str(self.get(element, "AXSubrole") or "")
        if "AXSecureTextField" in (role, subrole):
            return "The pointed control is private, hidden, or disabled."
        if self.get(element, "AXEnabled") is False:
            return "The pointed control is private, hidden, or disabled."
        if role == "AXLink":
            return "Links cannot be opened in a pointed session."
        if tool == "click" and role not in self.CLICK_ROLES:
            return "Click requires a pointed button or checkbox."
        if tool == "select" and role not in self.SELECT_ROLES:
            return "Select requires a pointed row, cell, tab or option."
        if tool in ("expand", "collapse") and role not in self.EXPAND_ROLES:
            return "The pointed item has no expandable content."
        if tool == "type_text":
            if role not in self.TEXT_ROLES:
                return "Text replacement requires a pointed edit field."
            settable = self.AX.AXUIElementIsAttributeSettable(element, "AXValue", None)
            if not (isinstance(settable, tuple) and settable[0] == 0 and settable[1]):
                return "The pointed edit field is read-only."
        if tool == "scroll" and self.scroll_bar(element, "up") is None and self.scroll_bar(element, "left") is None:
            return "The pointed control cannot scroll."
        return None

    # The pointed control's own scroll view: the control itself when it is one, else the scroll area that directly
    # holds it (a text view, list, table or web page sits one or two levels inside its AXScrollArea). Never further
    # out, so a pointed session can't scroll a different part of the window.
    SCROLL_DEPTH = 3
    SCROLL_STEP = 0.1  # of the scroll range when the visible part can't be measured

    def scroll_area(self, element):
        node = element
        for _ in range(self.SCROLL_DEPTH + 1):
            if node is None:
                return None
            if str(self.get(node, "AXRole") or "") == "AXScrollArea":
                return node
            node = self.get(node, "AXParent")
        return None

    def scroll_bar(self, element, direction):
        """The pointed scroll view's scroll bar for that direction, if it has a settable position."""
        area = self.scroll_area(element)
        if area is None:
            return None
        bar = self.get(area, "AXVerticalScrollBar" if direction in ("up", "down") else "AXHorizontalScrollBar")
        if bar is None or not isinstance(self.get(bar, "AXValue"), (int, float)):
            return None
        settable = self.AX.AXUIElementIsAttributeSettable(bar, "AXValue", None)
        return bar if isinstance(settable, tuple) and settable[0] == 0 and settable[1] else None

    def _size(self, element):
        """(width, height) of an element, or None."""
        value = self.get(element, "AXSize")
        if value is None:
            return None
        if isinstance(value, tuple) and len(value) == 2:
            return value
        ok, size = self.AX.AXValueGetValue(value, self.AX.kAXValueCGSizeType, None)
        return (size.width, size.height) if ok else None

    def scroll_step(self, area, vertical):
        """About one screenful less a little overlap, as a share of the scroll range (like Page Down)."""
        view, contents = self._size(area), self.get(area, "AXContents") or []
        content = self._size(contents[0]) if contents else None
        axis = 1 if vertical else 0
        if view and content and content[axis] > view[axis] > 0:
            return min(1.0, max(0.02, 0.85 * view[axis] / (content[axis] - view[axis])))
        return self.SCROLL_STEP

    def operation(self, element, tool, args):
        """(dispatch, verify or None). Call refusal() first."""
        AX = self.AX
        role = str(self.get(element, "AXRole") or "")
        press = lambda: AX.AXUIElementPerformAction(element, "AXPress") == 0 or _raise()
        if tool == "click":
            if role == "AXCheckBox":
                before = self.get(element, "AXValue")
                return press, lambda: self.get(element, "AXValue") not in (before, None)
            return press, None
        if tool == "select":
            if role in ("AXRadioButton", "AXTab"):
                return press, lambda: self.get(element, "AXValue") in (1, True)
            set_selected = lambda: AX.AXUIElementSetAttributeValue(element, "AXSelected", True) == 0 or _raise()
            return set_selected, lambda: self.get(element, "AXSelected") is True or self.get(element, "AXSelected") == 1
        if tool in ("expand", "collapse"):
            want = tool == "expand"
            if role == "AXOutlineRow":
                change = lambda: AX.AXUIElementSetAttributeValue(element, "AXDisclosing", want) == 0 or _raise()
                return change, lambda: bool(self.get(element, "AXDisclosing")) == want
            if bool(self.get(element, "AXValue")) == want:
                raise ValueError("The pointed item is already " + ("expanded." if want else "collapsed."))
            return press, lambda: bool(self.get(element, "AXValue")) == want
        if tool == "type_text":
            text = args["text"]
            put = lambda: AX.AXUIElementSetAttributeValue(element, "AXValue", text) == 0 or _raise()
            return put, lambda: self.get(element, "AXValue") == text
        if tool == "scroll":
            direction = args["direction"]
            bar = self.scroll_bar(element, direction)
            if bar is None:
                raise ValueError("The pointed control cannot scroll in that direction.")
            before = float(self.get(bar, "AXValue"))
            forward = direction in ("down", "right")
            if not 0 <= before <= 1 or (before >= 1 if forward else before <= 0):
                raise ValueError("The pointed control is already at the " + {
                    "down": "bottom.", "up": "top.", "right": "right edge.", "left": "left edge."}[direction])
            step = self.scroll_step(self.scroll_area(element), direction in ("up", "down"))
            target = min(1.0, before + step) if forward else max(0.0, before - step)
            move = lambda: AX.AXUIElementSetAttributeValue(bar, "AXValue", target) == 0 or _raise()

            def moved():
                after = self.get(bar, "AXValue")
                return isinstance(after, (int, float)) and (after > before if forward else after < before)
            return move, moved
        raise ValueError("That operation is outside the pointed session.")


def _raise():
    raise OSError("The control refused the operation.")
