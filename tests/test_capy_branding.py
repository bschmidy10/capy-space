"""Capy Space branding, stored identities and Windows shortcut migration."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import quote
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


def setUpModule():
    if sys.platform not in ("win32", "darwin"):
        raise unittest.SkipTest("the hub window finder (hubwin/hubmac) exists on Windows and macOS")
    global mr, branding, briefing, hubwin, launch, screenctx, shieldredaction
    profile = tempfile.TemporaryDirectory(prefix="Capy branding fixture ")
    unittest.addModuleCleanup(profile.cleanup)
    env = patch.dict(os.environ, LOCALAPPDATA=profile.name, USERPROFILE=profile.name)
    env.start()
    unittest.addModuleCleanup(env.stop)
    os.environ.pop("MYRECALL_ROOT", None)
    modules = patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    # hubwin.py is the Win32 hub finder; on a Mac osenv maps the name to hubmac, so leave that mapping alone.
    for name in ("myrecall", "launch", "briefing", "websearch") + (("hubwin",) if sys.platform == "win32" else ()):
        sys.modules.pop(name, None)
    path = list(sys.path)
    unittest.addModuleCleanup(sys.path.__setitem__, slice(None), path)
    sys.path.insert(0, str(APP))
    import myrecall as mr
    import branding
    import briefing
    import hubwin  # hubmac on a Mac
    import launch
    import screenctx
    import shieldredaction
    if "websearch" in sys.modules:
        unittest.addModuleCleanup(sys.modules["websearch"].STORE.c.close)


class AppBrand(unittest.TestCase):
    def test_custom_capture_exclusions_and_redaction(self):
        saved = ["Fixture confidential", "Capy Here"]
        cfg = dict(mr.DEFAULT_CONFIG, exclude_title_keywords=saved.copy())
        for title in ("CAPY SPACE", "Capy Here", "Fixture confidential notes"):
            self.assertTrue(mr.excluded(cfg, {"app": "fixture.exe", "title": title}))
        self.assertIsNone(mr.excluded(cfg, {"app": "fixture.exe", "title": "Weekly quote"}))
        self.assertEqual(saved, cfg["exclude_title_keywords"])
        self.assertEqual({"text": "[redacted] + [redacted] + Capy Spaceship", "count": 2},
                         shieldredaction.sanitize_text("Capy Here + CAPY SPACE + Capy Spaceship"))

    def test_overlapping_credential_masks_the_whole_name(self):
        import redact
        text = "password: Capy Space"
        self.assertEqual([(10, len(text), "password")], redact.find(text))
        self.assertEqual("password: [redacted]", shieldredaction.sanitize_text(text)["text"])

    def test_only_the_original_power_plan_label_is_migrated_on_apply(self):
        import powermodes
        guid = powermodes.CAPY_PLAN
        for name, expected_calls in (("Capy Here", 2), ("Capy Space", 1), ("My custom plan", 1)):
            with self.subTest(name=name), patch.object(powermodes, "_pc", return_value=f"{guid} ({name}) *") as pc:
                self.assertEqual(guid, powermodes.ensure_capy_plan())
                self.assertEqual(expected_calls, pc.call_count)
                if name == "Capy Here":
                    self.assertEqual(("/changename", guid, "Capy Space"), pc.call_args.args[:3])

    @unittest.skipUnless(sys.platform == "win32", "Win32 window titles (hubwin)")
    def test_recognizes_current_and_legacy_hubs(self):
        self.assertEqual("Capy Space", hubwin.TITLE)
        for name in ("Capy Space", "Capy Here", "MyRecall"):
            with self.subTest(name=name), patch.object(hubwin, "user32") as api:
                self.assertIn(name, screenctx.OURS)
                api.EnumWindows.side_effect = lambda cb, unused: [cb(hwnd, 0) for hwnd in (1, 2, 3)]
                api.GetWindowTextLengthW.return_value = len(name)
                api.GetWindowTextW.side_effect = lambda hwnd, buf, n: setattr(buf, "value", name)
                classes = {1: "OtherClass", 2: "WindowsForms10.Window", 3: "Chrome_WidgetWin_1"}
                api.GetClassNameW.side_effect = lambda hwnd, buf, n: setattr(buf, "value", classes[hwnd])
                api.IsWindowVisible.return_value = True
                self.assertEqual({"overlay": 2, "edge": 3}, hubwin._windows())

    def test_voice_persona_and_storage_identity(self):
        self.assertIn("assistant in Capy Space", mr.CAPY_CORE)
        wake = (APP / "wakeword.ps1").read_text(encoding="utf-8-sig")
        for phrase in ("hey capy", "hey capy space", "hey recall"):
            self.assertIn(f"'{phrase}'", wake)
        for prefix in ("Hey Capy", "Hey Capy Space"):
            self.assertTrue(briefing.is_request(prefix + ", good morning"))
        self.assertEqual(Path(os.environ["LOCALAPPDATA"]) / "MyRecall" / "data" / "myrecall.db", mr.DB_PATH)
        if sys.platform == "win32":  # DPAPI entropy for screen history; changing it would orphan existing snapshots
            import capyplatform
            import platform_windows
            self.assertEqual(b"MyRecall-v1", platform_windows._ENTROPY[capyplatform.HISTORY])
        import backup
        self.assertEqual(b"MyRecall backup passphrase check", backup.CHECK)

    def test_protocol_aliases_open_same_local_question(self):
        data = launch.ROOT / "data"
        data.mkdir(exist_ok=True, parents=True)
        (data / "token.txt").write_text("fixture", encoding="ascii")
        question = "where is A/B & C?"
        for scheme in ("capy", "myrecall"):
            with self.subTest(scheme=scheme), patch.object(launch, "_up", return_value=True), \
                    patch.object(hubwin, "show_hub") as show, patch.object(launch.hubipc, "open_request") as send, \
                    patch.object(sys, "argv", ["launch.py", scheme + ":" + quote(question, safe="")]):
                launch.main()
                req = send.call_args.args[0]
                self.assertEqual("http://127.0.0.1:18200/api/hub/inject", req.full_url)
                self.assertEqual({"text": question, "link": True}, json.loads(req.data))
                self.assertEqual("fixture", req.get_header("X-myrecall-token"))
                show.assert_called_once_with({}, "home")

    def test_cmdpal_keeps_family_activation_and_fallback(self):
        project = ROOT / "cmdpal" / "MyRecallCmdPal"
        manifest = ET.parse(project / "Package.appxmanifest")
        self.assertEqual({"Name": "MyRecall.CommandPalette", "Publisher": "CN=MyRecall Local",
                          "ProcessorArchitecture": "arm64", "Version": "1.0.2.0"},
                         manifest.find("{*}Identity").attrib)
        self.assertEqual("Capy Space", manifest.findtext("{*}Properties/{*}DisplayName"))
        app = manifest.find(".//{*}Application")
        self.assertEqual("MyRecallCmdPal.exe", app.get("Executable"))
        self.assertEqual("MyRecall", app.find(".//{*}AppExtension").get("Id"))
        clsid = "01A21B7B-0359-75AF-9F2E-438A551A4B14"
        self.assertEqual(clsid, app.find(".//{*}CreateInstance").get("ClassId"))
        ext = (project / "MyRecallExtension.cs").read_text(encoding="utf-8-sig")
        for identity in (clsid, '"myrecall.ask.fallback"', '"myrecall:" + Uri.EscapeDataString(q.Trim())'):
            self.assertIn(identity, ext)

    @unittest.skipUnless(sys.platform == "win32", "Windows Start menu shortcuts")
    def test_per_user_windows_shortcuts(self):
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        with tempfile.TemporaryDirectory(prefix="Capy link fixture ") as folder:
            fixture = Path(__file__).with_name("capy_shortcuts_fixture.ps1")
            result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                     "-File", str(fixture), "-FixtureRoot", folder], capture_output=True, text=True,
                                    errors="replace", timeout=60)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)



def tearDownModule():
    # pytest never runs unittest's module cleanups on its own; without this, the patches above leak into later files.
    unittest.case.doModuleCleanups()

if __name__ == "__main__":
    unittest.main()
