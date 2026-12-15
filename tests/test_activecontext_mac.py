"""Active Overlay window context on macOS. The window list, the app and the Accessibility tree are synthetic."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import activecontext as shared  # noqa: E402
import activecontext_mac as active  # noqa: E402
import activemode  # noqa: E402


class Node:
    def __init__(self, role, parent=None, frame=(0, 0, 400, 300), subrole="", **attrs):
        self.role, self.parent, self.frame, self.subrole, self.attrs = role, parent, frame, subrole, attrs


class FakeMac:
    def __init__(self):
        self.window = Node("AXWindow", frame=(100, 50, 800, 600))
        self.leaf = Node("AXButton", Node("AXGroup", self.window), frame=(140, 90, 60, 20), AXTitle="Send invoice")
        self.list = [
            {"kCGWindowLayer": 25, "kCGWindowOwnerPID": 4242, "kCGWindowNumber": 1,
             "kCGWindowBounds": {"X": 150, "Y": 90, "Width": 44, "Height": 44}},  # Capy's sprite: status bar level
            {"kCGWindowLayer": 0, "kCGWindowOwnerPID": 900, "kCGWindowNumber": 80, "kCGWindowName": "Invoices",
             "kCGWindowBounds": {"X": 100, "Y": 50, "Width": 800, "Height": 600}},
            {"kCGWindowLayer": 0, "kCGWindowOwnerPID": 901, "kCGWindowNumber": 81,
             "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1400, "Height": 900}},
        ]
        self.apps = {900: {"name": "Ledger", "exe": "/Applications/Ledger.app/Contents/MacOS/Ledger",
                           "bundle": "com.example.ledger"},
                     901: {"name": "Finder", "exe": "/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder",
                           "bundle": "com.apple.finder"}}
        self.is_trusted = True
        self.picture = None
        self.line = "Total due: 120"

    def windows(self):
        return [dict(w) for w in self.list]

    def app(self, pid):
        return self.apps.get(pid)

    def trusted(self):
        return self.is_trusted

    def element_at(self, x, y):
        return self.leaf

    def pid_of(self, element):
        return 900

    def attr(self, element, name):
        if name == "AXRole":
            return element.role
        if name == "AXSubrole":
            return element.subrole
        if name == "AXParent":
            return element.parent
        return element.attrs.get(name)

    def frame(self, element):
        return element.frame

    def line_at(self, element, x, y):
        return self.line

    def grab_window(self, hwnd):
        return self.picture


class MacContextTests(unittest.TestCase):
    def setUp(self):
        self.mac = FakeMac()
        self.enterContext(patch.object(shared.shieldpolicy, "status", return_value={"enabled": False, "healthy": True}))
        self.enterContext(patch.object(shared.shieldpolicy, "revision", return_value="fixture"))
        self.enterContext(patch("shieldredaction.sanitize_text", side_effect=lambda text: {"text": text}))
        self.cfg = {"hub_style": "active", "screen_aware": True}
        self.target = {"x": 150, "y": 100, "hwnd": 80, "pid": 900}
        self.excluded = Mock(return_value=None)
        self.locked = Mock(return_value=False)
        self.policy = {"excluded": self.excluded, "locked": self.locked, "helper_pid": 4242,
                       "grant_id": Mock(return_value=b"grant")}

    def capture(self, **kw):
        return active.capture(self.cfg, dict(self.target), **self.policy, mac=self.mac, **kw)

    def test_reads_only_the_labelled_control_under_the_point(self):
        result = self.capture()
        self.assertEqual("Send invoice", result["text"])
        self.assertEqual("ax", result["source"])
        self.assertIs(type(result["target"]), shared._Binding)
        self.assertEqual(self.target, dict(result["target"]))
        _, metadata = self.excluded.call_args[0]
        self.assertEqual(("Invoices", "com.example.ledger", "Ledger"),
                         (metadata["title"], metadata["bundle"], metadata["app"]))
        self.assertEqual({"capture": True}, self.excluded.call_args[1])
        messages = active.question_messages("What does this do?", result)
        self.assertIn("Send invoice", messages[1]["content"][0]["text"])

    def test_text_fields_give_only_the_line_under_the_pointer(self):
        self.mac.leaf.role = "AXTextArea"
        self.assertEqual("Total due: 120", self.capture()["text"])
        self.mac.line = ""
        with self.assertRaises(PermissionError):
            self.capture()

    def test_password_fields_are_never_read_or_pictured(self):
        from PIL import Image
        self.mac.picture = Image.new("RGB", (40, 30))
        self.mac.leaf.parent.subrole = "AXSecureTextField"
        with self.assertRaises(PermissionError):
            self.capture(want_image=True)

    def test_whole_panes_and_web_areas_are_refused(self):
        self.mac.leaf.role = "AXWebArea"
        with self.assertRaises(PermissionError):
            self.capture()

    def test_target_must_be_the_front_window_under_the_point(self):
        for change in ({"hwnd": 81}, {"pid": 901}, {"x": 20, "y": 20}):
            with self.subTest(change=change), self.assertRaises(PermissionError):
                active.capture(self.cfg, {**self.target, **change}, **self.policy, mac=self.mac)
        self.mac.list[1], self.mac.list[2] = self.mac.list[2], self.mac.list[1]  # another app came forward
        with self.assertRaises(PermissionError):
            self.capture()

    def test_private_apps_and_locked_or_off_policies(self):
        self.mac.apps[900]["bundle"] = "com.1password.1password"
        with self.assertRaises(PermissionError):
            self.capture()
        self.mac.apps[900]["bundle"] = "com.example.ledger"
        self.locked.return_value = True
        with self.assertRaises(PermissionError):
            self.capture()
        self.locked.return_value = False
        self.cfg["screen_aware"] = False
        with self.assertRaises(PermissionError):
            self.capture()

    def test_browser_reasons_become_fixed_messages(self):
        for reason, message in (("private browsing window", active._MODE_UNKNOWN),
                                ("couldn't read the website address", active._ORIGIN_UNKNOWN),
                                ("excluded website bank.example", active._SITE_EXCLUDED)):
            self.excluded.return_value = reason
            with self.subTest(reason=reason), self.assertRaises(active.BrowserUnavailable) as caught:
                self.capture()
            self.assertEqual(message, str(caught.exception))
        self.excluded.return_value = "excluded app Ledger"
        with self.assertRaises(PermissionError) as caught:
            self.capture()
        self.assertNotIsInstance(caught.exception, active.BrowserUnavailable)

    def test_ask_without_accessibility_uses_the_window_picture(self):
        from PIL import Image
        self.mac.is_trusted = False
        with self.assertRaises(active.BrowserUnavailable) as caught:
            self.capture()
        self.assertEqual(active._NEEDS_ACCESSIBILITY, str(caught.exception))
        with self.assertRaises(active.BrowserUnavailable):
            self.capture(want_image=True)  # no picture either (no Screen Recording)
        self.mac.picture = Image.new("RGB", (3200, 1600))
        result = self.capture(want_image=True)
        self.assertEqual("", result["text"])
        self.assertTrue(result["image"].startswith("data:image/jpeg;base64,"))
        with self.assertRaises(PermissionError):
            result["resolve_element"]()  # Do it never acts on a picture

    def test_verify_fails_once_the_control_changes(self):
        result = self.capture()
        result["verify"]()
        self.mac.leaf.attrs["AXTitle"] = "Delete invoice"
        with self.assertRaises(PermissionError):
            result["verify"]()

    def test_target_shape(self):
        for bad in ({"x": 1, "y": 2, "hwnd": 0, "pid": 3}, {"x": 1, "y": 2, "hwnd": 2**32, "pid": 3},
                    {"x": 1.5, "y": 2, "hwnd": 1, "pid": 3}, {"x": 1, "y": 2, "hwnd": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                active.capture(self.cfg, bad, **self.policy, mac=self.mac)


class MacCompanionTests(unittest.TestCase):
    def test_parent_app_is_the_helper_while_open(self):
        notify = Mock()
        companion = activemode.MacCompanion(notify=notify, parent=lambda: 4242)
        self.assertEqual(0, companion.state()["helper_pid"])
        companion.open(None, "toggle")
        state = companion.state()
        self.assertEqual((4242, "toggle", 1), (state["helper_pid"], state["command"], state["command_id"]))
        companion.close()
        self.assertEqual((0, "idle", 2), tuple(companion.state()[k] for k in ("helper_pid", "command", "command_id")))
        with self.assertRaises(ValueError):
            companion.open(None, "launch")
        with self.assertRaises(PermissionError):
            companion.register("secret", 4242)

    def test_orphaned_server_has_no_helper(self):
        companion = activemode.MacCompanion(notify=Mock(), parent=lambda: 1)
        companion.open()
        self.assertEqual(0, companion.state()["helper_pid"])


if __name__ == "__main__":
    unittest.main()
