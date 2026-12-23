"""Platform layer: selection, and the OS-independent parts of the macOS implementation (runs on any OS)."""
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import capyplatform as cp  # noqa: E402
import platform_macos as mac  # noqa: E402


class MacBatterySource(unittest.TestCase):
    def test_discharging_takes_priority_over_the_ac_header(self):
        from types import SimpleNamespace
        import power
        report = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=4)\t100%; discharging; present: true\n"
        with patch.object(power.subprocess, "run", side_effect=[
            SimpleNamespace(stdout=report), SimpleNamespace(stdout="lowpowermode 0\n")
        ]):
            self.assertEqual(power._mac_status(), {"ac": False, "percent":100, "saver":False, "battery":True})

    def test_charged_on_ac_stays_in_full_power(self):
        from types import SimpleNamespace
        import power
        report = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=4)\t99%; charged; present: true\n"
        with patch.object(power.subprocess, "run", side_effect=[
            SimpleNamespace(stdout=report), SimpleNamespace(stdout="lowpowermode 0\n")
        ]):
            self.assertTrue(power._mac_status()["ac"])

HAVE_CRYPTOGRAPHY = importlib.util.find_spec("cryptography") is not None


class Selection(unittest.TestCase):
    def tearDown(self):
        cp.use(None)

    def test_each_os_loads_its_own_module(self):
        for os_name, module in (("win32", "platform_windows"), ("darwin", "platform_macos")):
            fake = types.ModuleType(module)
            fake.create = lambda name=module: cp.Platform(name, None, None, None, None)
            with self.subTest(os_name), patch.dict(sys.modules, {module: fake}), \
                    patch.object(cp.sys, "platform", os_name):
                cp.use(None)
                self.assertEqual(module, cp.current().name)
                self.assertIs(cp.current(), cp.current())

    def test_unported_os_runs_headless(self):
        with patch.object(cp.sys, "platform", "linux"):
            cp.use(None)
            platform = cp.current()
            self.assertEqual("headless", platform.name)
            self.assertIsNone(platform.capture.foreground_window())
            self.assertFalse(platform.capture.permitted())
            self.assertEqual(cp.DEVICE_NOT_PRESENT, platform.unlock.check())

    def test_use_swaps_and_returns_previous(self):
        first, second = (cp.Platform(n, None, None, None, None) for n in ("a", "b"))
        cp.use(first)
        self.assertIs(first, cp.use(second))
        self.assertIs(second, cp.current())

    def test_profiles_match_native_storage(self):
        source = (APP / "nativestorage.py").read_text(encoding="utf-8")
        self.assertIn(f"HISTORY = {cp.HISTORY}", source)
        self.assertIn(f"MEMORY_AND_SIM = {cp.MEMORY_AND_SIM}", source)

    def test_callers_go_through_the_platform_layer(self):
        for name in ("myrecall.py", "capymem.py", "sim.py"):
            source = (APP / name).read_text(encoding="utf-8")
            with self.subTest(name):
                for direct in ("CryptProtectData", "import mss", "winrt.windows.media.ocr", "hello.ps1"):
                    self.assertNotIn(direct, source)


class _MemoryStore:
    def __init__(self, key=b"k" * 32):
        self.key, self.calls = key, 0

    def get_or_create(self):
        self.calls += 1
        return self.key


@unittest.skipUnless(HAVE_CRYPTOGRAPHY, "needs the cryptography package (requirements-macos.txt)")
class KeychainEncryption(unittest.TestCase):
    def setUp(self):
        self.store = _MemoryStore()
        self.crypto = mac.KeychainAesGcm(self.store)

    def test_round_trip_per_profile_with_fresh_nonces(self):
        for profile in cp.PROFILES:
            sealed = self.crypto.protect(b"indigo notebooks", profile)
            self.assertTrue(sealed.startswith(mac.MAGIC))
            self.assertNotIn(b"indigo", sealed)
            self.assertNotEqual(sealed, self.crypto.protect(b"indigo notebooks", profile))
            self.assertEqual(b"indigo notebooks", self.crypto.unprotect(sealed, profile))
        self.assertEqual(b"", self.crypto.unprotect(self.crypto.protect(b"", cp.HISTORY), cp.HISTORY))

    def test_keychain_is_read_once_per_profile(self):
        for _ in range(3):
            self.crypto.protect(b"x", cp.HISTORY)
        self.assertEqual(1, self.store.calls)

    def test_profiles_are_separate(self):
        sealed = self.crypto.protect(b"secret", cp.HISTORY)
        with self.assertRaises(ValueError):
            self.crypto.unprotect(sealed, cp.MEMORY_AND_SIM)

    def test_tampered_truncated_foreign_and_other_key_fail(self):
        sealed = self.crypto.protect(b"secret", cp.HISTORY)
        flipped = sealed[:-1] + bytes([sealed[-1] ^ 1])
        for bad in (flipped, sealed[:20], b"\x01\x00\x00\x00" + sealed[4:], b"not ours at all, plain text"):
            with self.subTest(bad=bad[:8]), self.assertRaises(ValueError):
                self.crypto.unprotect(bad, cp.HISTORY)
        with self.assertRaises(ValueError):
            mac.KeychainAesGcm(_MemoryStore(b"z" * 32)).unprotect(sealed, cp.HISTORY)

    def test_rejects_unknown_profile_bad_key_and_non_bytes(self):
        with self.assertRaises(ValueError):
            self.crypto.protect(b"x", 99)
        with self.assertRaises(ValueError):
            mac.KeychainAesGcm(_MemoryStore(b"short")).protect(b"x", cp.HISTORY)
        with self.assertRaises(TypeError):
            self.crypto.protect("text", cp.HISTORY)


class TouchIdSession(unittest.TestCase):
    def setUp(self):
        self.screen_locked = False
        self.login = 42
        self.answer = cp.VERIFIED
        self.prompts = 0
        self.unlock = mac.TouchId(login_session=lambda: (self.login, not self.screen_locked))
        self.unlock.verify = self.verify

    def verify(self, message):
        self.prompts += 1
        return self.answer

    def test_screen_lock_suspends_access_until_the_same_login_resumes(self):
        self.assertFalse(self.unlock.session_active())
        self.assertEqual(cp.VERIFIED, self.unlock.session_unlock())
        grant = self.unlock.session_grant()
        self.assertEqual(16, len(grant))
        self.assertEqual(cp.VERIFIED, self.unlock.session_unlock())
        self.assertEqual(1, self.prompts)
        self.screen_locked = True
        self.assertFalse(self.unlock.session_active())
        self.assertEqual(cp.CANCELED, self.unlock.session_unlock())
        self.screen_locked = False
        self.assertTrue(self.unlock.session_active())
        self.assertNotEqual(grant, self.unlock.session_grant())
        self.assertEqual(cp.VERIFIED, self.unlock.session_unlock())
        self.assertEqual(1, self.prompts)

    def test_logout_and_process_restart_require_a_new_prompt(self):
        self.unlock.session_unlock()
        self.login = None
        self.assertIsNone(self.unlock.session_grant())
        self.login = 43
        self.assertFalse(self.unlock.session_active())
        self.assertEqual(cp.VERIFIED, self.unlock.session_unlock())
        restarted = mac.TouchId(login_session=lambda: (self.login, True))
        restarted.verify = self.verify
        self.assertFalse(restarted.session_active())
        self.assertEqual(cp.VERIFIED, restarted.session_unlock())
        self.assertEqual(3, self.prompts)

    def test_host_exit_revokes_access_even_if_its_server_is_alive(self):
        with patch.dict(os.environ, CAPY_HOST="mac-app"), patch.object(mac.os, "getppid", return_value=70) as parent:
            hosted = mac.TouchId(login_session=lambda: (self.login, True))
            hosted.verify = self.verify
            self.assertEqual(cp.VERIFIED, hosted.session_unlock())
            parent.return_value = 1
            self.assertIsNone(hosted.session_grant())
            self.assertEqual(cp.CANCELED, hosted.session_unlock())
            self.assertEqual(1, self.prompts)

    def test_verification_does_not_restore_a_revoked_grant(self):
        def verify_and_lock(_):
            self.unlock.session_revoke()
            return cp.VERIFIED
        self.unlock.verify = verify_and_lock
        self.assertEqual(cp.CANCELED, self.unlock.session_unlock())
        self.assertIsNone(self.unlock.session_grant())

    def test_mac_login_requires_the_active_console_user(self):
        console = {"kCGSSessionUserIDKey": 501, "kCGSessionLoginDoneKey": True,
                   "kCGSSessionOnConsoleKey": True}
        quartz = types.SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: console,
                                      kCGSessionUserIDKey="kCGSSessionUserIDKey",
                                      kCGSessionLoginDoneKey="kCGSessionLoginDoneKey",
                                      kCGSessionOnConsoleKey="kCGSSessionOnConsoleKey")
        security = types.SimpleNamespace(callerSecuritySession=-1, sessionHasGraphicAccess=16,
                                         SessionGetInfo=lambda *_: (0, 42, 16))
        with patch.dict(sys.modules, Quartz=quartz, Security=security), patch.object(mac.os, "getuid", return_value=501, create=True):
            self.assertEqual((42, True), mac._login_session())
            console["CGSSessionScreenIsLocked"] = True
            self.assertEqual((42, False), mac._login_session())
            console["CGSSessionScreenIsLocked"] = False
            console["kCGSSessionUserIDKey"] += 1
            self.assertEqual((42, False), mac._login_session())
            security.SessionGetInfo = lambda *_: (-1, None, None)
            self.assertEqual((None, False), mac._login_session())

    def test_revoke_and_failed_prompt_leave_no_grant(self):
        self.unlock.session_unlock()
        self.unlock.session_revoke()
        self.assertIsNone(self.unlock.session_grant())
        self.answer = cp.CANCELED
        self.assertEqual(cp.CANCELED, self.unlock.session_unlock())
        self.assertFalse(self.unlock.session_active())

    def test_local_authentication_errors_use_the_shared_names(self):
        error = lambda code: types.SimpleNamespace(code=lambda: code)
        self.assertEqual(cp.VERIFIED, mac.la_result(True, None))
        expected = {-1: cp.RETRIES_EXHAUSTED, -2: cp.CANCELED, -4: cp.CANCELED, -5: cp.NOT_CONFIGURED,
                    -6: cp.DEVICE_NOT_PRESENT, -7: cp.NOT_CONFIGURED, -8: cp.RETRIES_EXHAUSTED, -12345: cp.ERROR}
        for code, name in expected.items():
            self.assertEqual(name, mac.la_result(False, error(code)), code)
        self.assertEqual(cp.ERROR, mac.la_result(False, None))
        # A Mac without a passcode is treated like a PC without Hello: protection can't be required.
        self.assertIn(mac.la_result(False, error(-5)), cp.UNPROTECTABLE)


class VisionGeometry(unittest.TestCase):
    def test_normalized_bottom_left_to_pixels(self):
        self.assertEqual({"x": 250.0, "y": 250.0, "w": 500.0, "h": 250.0},
                         mac._to_pixels(((0.25, 0.5), (0.5, 0.25)), 1000, 1000))

    def test_utf16_offsets_for_ns_ranges(self):
        self.assertEqual([0, 1, 3, 4], mac._utf16_offsets("a\U0001F600b"))

    def test_reading_order(self):
        def line(text, x, y):
            return {"text": text, "words": [], "_top": {"x": x, "y": y, "w": 10, "h": 20}}
        ordered = mac._reading_order([line("second", 0, 60), line("right", 300, 2), line("left", 0, 5)])
        self.assertEqual(["left", "right", "second"], [ln["text"] for ln in ordered])
        self.assertNotIn("_top", ordered[0])


class FrontWindow(unittest.TestCase):
    WINDOWS = [
        {"kCGWindowOwnerPID": 7, "kCGWindowLayer": 25, "kCGWindowNumber": 1},  # menu bar extra, not a window
        {"kCGWindowOwnerPID": 9, "kCGWindowLayer": 0, "kCGWindowNumber": 2, "kCGWindowName": "Other"},
        {"kCGWindowOwnerPID": 7, "kCGWindowLayer": 0, "kCGWindowNumber": 3, "kCGWindowName": "Inbox",
         "kCGWindowBounds": {"X": 100, "Y": 50, "Width": 800, "Height": 600}},
    ]

    def test_topmost_normal_window_of_the_app(self):
        fg = mac._front_window(7, self.WINDOWS, "Mail", "/System/Applications/Mail.app/Contents/MacOS/Mail",
                               "com.apple.mail")
        self.assertEqual({"hwnd": 3, "title": "Inbox", "exe": "/System/Applications/Mail.app/Contents/MacOS/Mail",
                          "app": "Mail", "bundle": "com.apple.mail", "pid": 7, "cx": 500, "cy": 350}, fg)

    def test_installed_web_apps_use_their_own_name(self):
        shim = "/Users/a/Applications/Chrome Apps.localized/Mail.app/Contents/MacOS/app_mode_loader"
        fg = mac._front_window(7, self.WINDOWS, "Mail", shim, "com.google.Chrome.app.abc")
        self.assertEqual(("Mail", shim), (fg["app"], fg["exe"]))
        self.assertEqual("app_mode_loader", mac._front_window(7, self.WINDOWS, "", shim)["app"])

    def test_front_pid_skips_overlays_and_system_windows(self):
        windows = [
            {"kCGWindowOwnerPID": 1, "kCGWindowLayer": 0, "kCGWindowOwnerName": "Dock"},
            {"kCGWindowOwnerPID": 2, "kCGWindowLayer": 25, "kCGWindowOwnerName": "Capy Space"},
            {"kCGWindowOwnerPID": 3, "kCGWindowLayer": 0, "kCGWindowOwnerName": "Strip",
             "kCGWindowBounds": {"Height": 20}},
            *self.WINDOWS[1:],
        ]
        self.assertEqual(9, mac._front_pid(windows))
        self.assertIsNone(mac._front_pid([]))

    def test_no_window_and_no_title_permission(self):
        self.assertIsNone(mac._front_window(42, self.WINDOWS, "Finder", ""))
        untitled = [{"kCGWindowOwnerPID": 5, "kCGWindowLayer": 0, "kCGWindowNumber": 8}]
        self.assertEqual("Notes", mac._front_window(5, untitled, "Notes", "")["title"])

    def test_display_containment(self):
        bounds = ((-1440, 0), (1440, 900))
        self.assertTrue(mac._display_contains(bounds, -1, 10))
        self.assertFalse(mac._display_contains(bounds, 0, 10))


if __name__ == "__main__":
    unittest.main()
