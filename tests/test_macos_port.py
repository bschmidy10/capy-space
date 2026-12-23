"""The macOS port's OS-independent pieces: hub control socket, exclusions by bundle id, clipboard listener,
browser checks and portable backups. Native calls are faked, so this runs on any OS."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import backup  # noqa: E402
import browser  # noqa: E402
import clipboard_mac  # noqa: E402
import hubmac  # noqa: E402


class ScreenHistoryStatus(unittest.TestCase):
    def test_permission_failure_takes_precedence_over_paused(self):
        import myrecall

        with tempfile.TemporaryDirectory() as folder, \
             patch.object(myrecall.sys, "platform", "darwin"), \
             patch.object(myrecall, "STATE_PATH", Path(folder) / "state.json"), \
             patch.object(myrecall, "CAPTURE_OS", True), \
             patch.object(myrecall, "capture_available", return_value=False):
            state = myrecall.State()
            self.assertEqual(myrecall.screen_history_status({}, state, 123.0), {
                "paused": True, "capture_available": False, "capture_state": "permission", "last_saved": 123.0,
            })

    def test_menubar_state_for_the_icon(self):
        import myrecall

        with tempfile.TemporaryDirectory() as folder, \
             patch.object(myrecall.sys, "platform", "darwin"), \
             patch.object(myrecall, "STATE_PATH", Path(folder) / "state.json"), \
             patch.object(myrecall, "CAPTURE_OS", True), \
             patch.object(myrecall.meetings.REC, "current", None), \
             patch.object(myrecall, "capture_available", return_value=False):
            state = myrecall.State()
            self.assertEqual(myrecall.menubar_state({}, state),
                             {"history": "paused", "permission": "missing", "notes": "off"})
            with patch.object(myrecall, "capture_available", return_value=True), \
                 patch.object(myrecall.meetings.REC, "current", object()):
                state.set("paused", False)
                self.assertEqual(myrecall.menubar_state({}, state),
                                 {"history": "on", "permission": "granted", "notes": "on"})

    def test_relaunch_preserves_recording_and_most_recent_saved_time(self):
        import myrecall

        with tempfile.TemporaryDirectory() as folder, \
             patch.object(myrecall.sys, "platform", "darwin"), \
             patch.object(myrecall, "STATE_PATH", Path(folder) / "state.json"), \
             patch.object(myrecall, "CAPTURE_OS", True), \
             patch.object(myrecall, "capture_available", return_value=True):
            myrecall.State().set("paused", False)
            state = myrecall.State()
            status = myrecall.screen_history_status({}, state, 123.0)
            self.assertEqual(status["capture_state"], "waiting")
            self.assertEqual(status["last_saved"], 123.0)
            self.assertFalse(status["paused"])

            state.last_skip_reason = "idle"
            self.assertEqual(myrecall.screen_history_status({}, state, 123.0)["capture_state"], "idle")
            state.set("paused", True)
            self.assertEqual(myrecall.screen_history_status({}, myrecall.State(), 123.0)["capture_state"], "paused")


class WindowContextPrivacy(unittest.TestCase):
    def setUp(self):
        self.window = {"app": "Preview", "title": "Fixture.pdf", "hwnd": 17, "pid": 31}

    def test_metadata_preview_waits_for_a_question_to_capture(self):
        import screenctx

        with patch.object(screenctx, "_window_for_use", return_value=self.window), \
             patch.object(screenctx, "window_image") as capture:
            result = screenctx.source_preview({}, lambda *_args, **_kwargs: None)
            self.assertEqual(result["title"], "Fixture.pdf")
            self.assertEqual(len(result["source"]), 32)
            capture.assert_not_called()

    def test_capture_rechecks_window_before_returning_evidence(self):
        from PIL import Image
        import screenctx

        moved = {**self.window, "hwnd": 18}
        check = lambda *_args, **_kwargs: None
        with patch.object(screenctx, "_window_for_use", side_effect=[self.window, self.window, moved]), \
             patch.object(screenctx, "window_image", return_value=Image.new("RGB", (70, 80))), \
             patch.object(screenctx, "uia_text") as read:
            source = screenctx.source_preview({}, check)["source"]
            result = screenctx.context("Summarize it", {}, read, check, source=source)
        self.assertIn("none", result)
        self.assertNotIn("text", result)
        read.assert_not_called()

    def test_source_is_single_use_and_bound_to_unlock_grant(self):
        from PIL import Image
        import screenctx

        check = lambda *_args, **_kwargs: None
        with patch.object(screenctx, "_window_for_use", return_value=self.window), \
             patch.object(screenctx, "window_image", return_value=Image.new("RGB", (70, 80))) as capture:
            source = screenctx.source_preview({}, check, grant=b"present")["source"]
            self.assertIn("none", screenctx.context("Summarize it", {}, lambda _img: [], check, source=source, grant=b"new"))
            source = screenctx.source_preview({}, check, grant=b"present")["source"]
            self.assertIn("text", screenctx.context("Summarize it", {}, lambda _img: [], check, source=source, grant=b"present"))
            self.assertIn("none", screenctx.context("Summarize it", {}, lambda _img: [], check, source=source, grant=b"present"))
            capture.assert_called_once()

    def test_recognized_secrets_are_redacted_in_the_window_preview(self):
        from PIL import Image
        import screenctx

        check = lambda *_args, **_kwargs: None
        words = [{"text": "password:", "x": 2, "y": 5, "w": 25, "h": 12},
                 {"text": "fixture-secret", "x": 30, "y": 5, "w": 45, "h": 12}]
        with patch.object(screenctx, "_window_for_use", return_value=self.window), \
             patch.object(screenctx, "window_image", return_value=Image.new("RGB", (70, 80), "white")), \
             patch.object(screenctx, "_data_url", side_effect=lambda img, *_args: img.getpixel((40, 10))):
            result = screenctx.context("Describe this image", {}, lambda _img: [{"text": "password: fixture-secret", "words": words}], check)
        self.assertIn("[redacted password]", result["text"])
        self.assertNotIn("fixture-secret", result["text"])
        self.assertEqual(result["thumb"], (32, 34, 40))


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "the Mac app's control socket is a Unix-domain socket")
class HubControlSocket(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir="/tmp")
        self.path = Path(self.dir) / "overlay.sock"
        # With Shield on (the default) the server may reach only <data folder>/overlay.sock. Put this fixture's
        # socket there, so it passes Shield's guard whether or not an earlier test installed it.
        import shieldpolicy
        self.enterContext(patch.object(shieldpolicy, "_STATE_PATH", Path(self.dir) / "shield-policy.json"))
        self.got = []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(self.path))
        self.server.listen(4)

        def serve():
            while True:
                try:
                    conn, _ = self.server.accept()
                except OSError:
                    return
                with conn:
                    self.got.append(conn.recv(64).decode())
                    conn.sendall(b"ok\n")
        threading.Thread(target=serve, daemon=True).start()

    def tearDown(self):
        self.server.close()

    def test_commands_reach_the_app(self):
        with patch.object(hubmac, "SOCKET", self.path), patch.object(hubmac.subprocess, "Popen") as popen:
            hubmac.show_hub({}, "prefs")
            hubmac.toggle_hub({})
            hubmac.hide_hub()
        self.assertEqual(["show prefs\n", "toggle\n", "hide\n"], self.got)
        popen.assert_not_called()

    def test_dock_toggles_the_side_panel(self):
        with patch.object(hubmac, "_send", return_value=True) as send, \
                patch.object(hubmac.subprocess, "Popen") as popen:
            self.assertEqual("toggled", hubmac.toggle_dock())
        send.assert_called_once_with("dock")
        popen.assert_not_called()

    def test_dock_without_the_app_reports_it(self):
        with patch.object(hubmac, "_send", return_value=False), patch.object(hubmac.subprocess, "Popen"), \
                patch.object(hubmac.time, "sleep"):
            with self.assertRaises(LookupError):
                hubmac.toggle_dock()

    def test_unknown_views_are_dropped(self):
        with patch.object(hubmac, "SOCKET", self.path):
            hubmac.overlay_cmd("show https://example.com")
        self.assertEqual([], self.got)

    def test_launches_the_app_when_nothing_listens(self):
        missing = Path(self.dir) / "none.sock"
        with patch.object(hubmac, "SOCKET", missing), patch.object(hubmac.subprocess, "Popen") as popen, \
                patch.object(hubmac.time, "sleep"):
            hubmac.overlay_cmd("show")
            hubmac.overlay_cmd("hide")  # never launches just to hide
        self.assertEqual(1, popen.call_count)
        self.assertIn(hubmac.BUNDLE_ID, popen.call_args[0][0])

    def test_active_overlay_toggles_the_companion(self):
        posted = []
        with patch.object(hubmac, "SOCKET", self.path), \
                patch.object(hubmac, "_post_to_hub", lambda cfg, path, body: posted.append((path, body))):
            hubmac.toggle_hub({"hub_style": "active"})
            hubmac.toggle_hub({"hub_style": "active"}, "files")  # other views still open the hub
            hubmac.companion_command({}, "prompt")
        self.assertEqual([("/api/active-overlay/open", {"command": "toggle"}),
                          ("/api/active-overlay/open", {"command": "prompt"})], posted)
        self.assertEqual(["toggle files\n"], self.got)

    def test_active_overlay_falls_back_to_settings(self):
        def refuse(cfg, path, body):
            raise OSError("Active Overlay is off")
        with patch.object(hubmac, "SOCKET", self.path), patch.object(hubmac, "_post_to_hub", refuse):
            hubmac.toggle_hub({"hub_style": "active"})
        self.assertEqual(["show prefs\n"], self.got)


class Exclusions(unittest.TestCase):
    def test_bundle_id_or_name(self):
        import myrecall
        cfg = dict(myrecall.DEFAULT_CONFIG, exclude_processes=["com.1password.1password", "Passwords"],
                   exclude_sites=[], exclude_private=False)
        fg = {"app": "1Password", "bundle": "com.1password.1password", "title": "Vault", "hwnd": 1}
        self.assertIn("excluded app", myrecall.excluded(cfg, fg))
        fg = {"app": "Passwords", "bundle": "com.apple.Passwords", "title": "All", "hwnd": 2}
        self.assertIn("excluded app", myrecall.excluded(cfg, fg))
        fg = {"app": "Mail", "bundle": "com.apple.mail", "title": "Inbox", "hwnd": 3}
        self.assertIsNone(myrecall.excluded(cfg, fg))

    def test_program_name_still_excludes_installed_web_apps(self):
        import myrecall
        cfg = dict(myrecall.DEFAULT_CONFIG, exclude_processes=["app_mode_loader"], exclude_sites=[], exclude_private=False)
        fg = {"app": "Mail", "bundle": "com.google.Chrome.app.abc", "title": "Inbox", "hwnd": 1,
              "exe": "/Users/a/Applications/Mail.app/Contents/MacOS/app_mode_loader"}
        self.assertIn("excluded app", myrecall.excluded(cfg, fg))


class FakeBoard:
    def __init__(self):
        self.count, self.items = 0, {}

    def changeCount(self):
        return self.count

    def types(self):
        return list(self.items)

    def stringForType_(self, kind):
        return self.items.get(kind)

    def dataForType_(self, kind):
        return self.items.get(kind)

    def clearContents(self):
        self.items = {}
        self.count += 1

    def setString_forType_(self, text, kind):
        self.items[kind] = text
        return True

    def writeObjects_(self, items):
        self.items = items[0].items.copy()
        self.written = [item.items.copy() for item in items]
        return True

    def copy(self, text, *extra):
        self.items = {clipboard_mac._TEXT: text, **{k: "" for k in extra}}
        self.count += 1


class MacClipboard(unittest.TestCase):
    def test_custom_privacy_and_poll_rate(self):
        saved = []
        watcher = clipboard_mac.ClipWatcher(saved.append)
        watcher.settings = {"clipboard_skip_types": ["com.example.private"], "clipboard_poll_ms": 1}
        self.assertEqual(watcher.interval(), .1)
        self.assertEqual(watcher.interval(True), 1)
        self.board.copy("sample", "com.example.private")
        watcher._update()
        self.assertEqual(saved, [])
        watcher.settings.clear()
        self.board.copy("protected", "org.nspasteboard.ConcealedType")
        watcher._update()
        self.assertEqual(saved, [])
        self.board.copy("ordinary")
        watcher._update()
        self.assertEqual(saved, ["ordinary"])


    def setUp(self):
        self.board = FakeBoard()
        patcher = patch.object(clipboard_mac, "_board", lambda: self.board)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.enterContext(patch.object(clipboard_mac, "_pasteboard_item", FakeBoard))

    def test_text_is_delivered_and_concealed_copies_are_not(self):
        got = []
        watcher = clipboard_mac.ClipWatcher(got.append)
        self.board.copy("hello")
        watcher._update()
        self.board.copy("hunter2", "org.nspasteboard.ConcealedType")
        watcher._update()
        self.assertEqual(["hello"], got)
        self.assertEqual("marked private by the app", watcher.skipped)

    def test_ignore_next_and_disabled(self):
        got = []
        clipboard_mac.ClipWatcher(got.append, ignore_next=lambda: True)._update()
        clipboard_mac.ClipWatcher(got.append, allow_text=lambda: False)._update()
        self.assertEqual([], got)

    def test_discards_text_when_the_pasteboard_changes_during_read(self):
        self.board.copy("public text")

        def next_copy(_):
            self.board.copy("private text", "org.nspasteboard.ConcealedType")
            return "private text"

        with patch.object(self.board, "stringForType_", next_copy):
            self.assertEqual(clipboard_mac.read_text(), (None, "clipboard changed"))

    def test_restore_marks_transient_and_returns_sequence(self):
        seq = clipboard_mac.restore_entry_with_sequence("text", "again", None)
        self.assertEqual(self.board.count, seq)
        self.assertEqual("again", self.board.items[clipboard_mac._TEXT])
        self.assertIn("org.nspasteboard.TransientType", self.board.items)
        self.assertEqual(0, clipboard_mac.restore_entry_with_sequence("text", "x", None, allowed=lambda: False))

    def test_optional_images_and_formatting_use_private_type_checks(self):
        from io import BytesIO
        from PIL import Image
        image = BytesIO()
        Image.new("RGB", (3, 2), "blue").save(image, format="PNG")
        text, items = [], []
        on_item = lambda *entry: items.append(entry)
        self.board.items = {"public.png": image.getvalue()}
        clipboard_mac.ClipWatcher(text.append, on_item=on_item)._update()
        self.assertEqual(items, [])
        watcher = clipboard_mac.ClipWatcher(text.append, on_item=on_item,
                                            allow_media=lambda: True, allow_images=lambda: True)
        watcher._update()
        self.assertEqual(items[0][:2], ("image", "Image · 3 × 2"))
        self.assertTrue(items[0][2].startswith(b"\x89PNG"))
        self.board.copy("Hello")
        self.board.items["public.html"] = b'<b style="color:red">Hello</b>'
        watcher._update()
        self.assertEqual(items[1], ("rich", "Hello", b"<b>Hello</b>"))
        self.board.copy("Hello", "org.nspasteboard.ConcealedType")
        self.board.items["public.png"] = image.getvalue()
        watcher._update()
        self.assertEqual(len(items), 2)

    def test_finder_file_copies_are_opt_in_and_paste_back_as_files(self):
        text, items = [], []
        paths = ["/Users/test/Documents/Q3 report.pdf", "/Users/test/Pictures/cat #1.png"]
        self.board.copy("Q3 report.pdf", "public.file-url")
        self.enterContext(patch.object(clipboard_mac, "_copied_paths", lambda board: paths))
        clipboard_mac.ClipWatcher(text.append, on_item=lambda *e: items.append(e), allow_media=lambda: False)._update()
        self.assertEqual((text, items), (["Q3 report.pdf"], []))  # without the opt-in: just Finder's file name
        watcher = clipboard_mac.ClipWatcher(text.append, on_item=lambda *e: items.append(e), allow_media=lambda: True,
                                            allow_images=lambda: True)
        watcher._update()
        self.assertEqual(len(text), 1)
        kind, label, payload = items[0]
        self.assertEqual((kind, label), ("files", "\n".join(paths)))
        self.assertEqual(json.loads(payload), paths)

        seq = clipboard_mac.restore_entry_with_sequence(kind, label, payload)
        self.assertEqual(self.board.count, seq)
        self.assertEqual([w["public.file-url"] for w in self.board.written],
                         ["file:///Users/test/Documents/Q3%20report.pdf", "file:///Users/test/Pictures/cat%20%231.png"])
        self.assertTrue(all("org.nspasteboard.TransientType" in w for w in self.board.written))
        clipboard_mac.restore_entry_with_sequence(kind, label, payload, plain=True)
        self.assertEqual(self.board.items[clipboard_mac._TEXT], label)
        self.assertNotIn("public.file-url", self.board.items)
        self.assertEqual(0, clipboard_mac.restore_entry_with_sequence(kind, "other.pdf", payload))

    def test_odd_or_secret_file_paths_are_not_recorded(self):
        items = []
        watcher = clipboard_mac.ClipWatcher(lambda t: None, on_item=lambda *e: items.append(e), allow_media=lambda: True)
        for paths in (["relative.txt"], ["/a/../etc/passwd"], ["/tmp/x\ny"], [], None, ["/x"] * 129):
            with self.subTest(paths=paths), patch.object(clipboard_mac, "_copied_paths", lambda board: paths):
                self.board.copy("x", "public.file-url")
                watcher._update()
                self.assertEqual(items, [])
                self.assertEqual(watcher.skipped, "invalid or unsupported clipboard format")

    def test_listener_polls_change_count(self):
        got, stop = [], threading.Event()
        watcher = clipboard_mac.ClipWatcher(got.append)
        with patch.object(clipboard_mac, "POLL_SECONDS", 0.01):
            thread = threading.Thread(target=watcher.run, args=(stop,))
            thread.start()
            while not watcher.listening:
                pass
            self.board.copy("polled")
            for _ in range(200):
                if got:
                    break
                threading.Event().wait(0.01)
            stop.set()
            thread.join()
        self.assertEqual(["polled"], got)


class MacBrowser(unittest.TestCase):
    def test_chrome_incognito_and_safari_url(self):
        answers = {'tell application "Google Chrome" to get mode of front window': "incognito"}
        with patch.object(browser.sys, "platform", "darwin"), \
                patch.object(browser, "_osascript", lambda s: answers.get(s, "https://bank.example.com/x")):
            browser._cache.clear()
            self.assertTrue(browser.inspect(1, "Google Chrome", "t", True, True)["private"])
            safari = browser.inspect(2, "Safari", "t", True, False)
            self.assertEqual("bank.example.com", safari["host"])
            self.assertFalse(browser.inspect(3, "Mail", "t", True, True)["browser"])


class MacBrowserFailsClosed(unittest.TestCase):
    def inspect(self, app, answers, url=True, private=True):
        with patch.object(browser.sys, "platform", "darwin"), \
                patch.object(browser, "_osascript", lambda s: answers.get(s, "")):
            browser._cache.clear()
            return browser.inspect(9, app, "t", url, private)

    def test_denied_automation_counts_as_private(self):
        b = self.inspect("Google Chrome", {})  # permission denied / timeout: osascript prints nothing
        self.assertTrue(b["private_unknown"])
        self.assertIsNone(b["url"])

    def test_normal_chrome_window_is_confirmed(self):
        b = self.inspect("Google Chrome", {'tell application "Google Chrome" to get mode of front window': "normal",
                                           'tell application "Google Chrome" to get URL of active tab of front window':
                                               "https://example.com/"})
        self.assertFalse(b["private"] or b["private_unknown"] or b["url_unknown"])
        self.assertEqual("example.com", b["host"])

    def test_safari_and_firefox_cannot_be_confirmed(self):
        for app in ("Safari", "firefox"):
            self.assertTrue(self.inspect(app, {}, url=False)["private_unknown"])

    def test_excluded_skips_unconfirmed_windows_and_unknown_sites(self):
        import myrecall
        cfg = dict(myrecall.DEFAULT_CONFIG, exclude_processes=[], exclude_title_keywords=[])
        fg = {"app": "Safari", "bundle": "com.apple.Safari", "title": "News", "hwnd": 5}
        with patch.object(browser.sys, "platform", "darwin"), patch.object(browser, "_osascript", lambda s: ""):
            browser._cache.clear()
            self.assertIn("private window", myrecall.excluded(dict(cfg, exclude_private=True, exclude_sites=[]), fg))
            browser._cache.clear()
            self.assertEqual("couldn't read the website address",
                             myrecall.excluded(dict(cfg, exclude_private=False, exclude_sites=["bank.com"]), fg))
            browser._cache.clear()
            self.assertIsNone(myrecall.excluded(dict(cfg, exclude_private=False, exclude_sites=[]), fg))


class OpenAndReveal(unittest.TestCase):
    def test_commands_per_os(self):
        import capyplatform as cp
        with patch.object(cp.subprocess, "Popen") as popen, patch.object(cp.sys, "platform", "darwin"):
            cp.open_path("/tmp/a.pdf")
            cp.reveal("-x.txt")
        self.assertEqual(["/usr/bin/open", "/tmp/a.pdf"], popen.call_args_list[0][0][0])
        self.assertEqual(["/usr/bin/open", "-R", "./-x.txt"], popen.call_args_list[1][0][0])
        with self.assertRaises(ValueError):
            cp.open_path("")

    def test_native_picker_accepts_paths_and_cancellation(self):
        import subprocess
        import myrecall
        with patch.object(myrecall.sys, "platform", "darwin"), patch.object(subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "/Users/Test/Some Backups/\n", "")
            self.assertEqual(myrecall.pick_path("folder"), "/Users/Test/Some Backups/")
            command = run.call_args.args[0]
            self.assertEqual(command[0], "/usr/bin/osascript")
            self.assertIn("chooseFolder", command[-1])
            run.return_value = subprocess.CompletedProcess([], 1, "", "User canceled. (-128)")
            self.assertIsNone(myrecall.pick_path("file"))
            self.assertIn('ofType: ["mrbak"]', run.call_args.args[0][-1])
            run.return_value = subprocess.CompletedProcess([], 1, "", "File picker unavailable.")
            with self.assertRaisesRegex(ValueError, "could not open"):
                myrecall.pick_path("send-file")


class KeyFile(unittest.TestCase):
    def test_race_and_damage(self):
        import keystore
        folder = Path(tempfile.mkdtemp()) / "MyRecall" / "data"
        folder.mkdir(parents=True)
        key_path = folder / ".storage-key"
        with patch.dict(os.environ, LOCALAPPDATA=str(folder.parents[1])):
            real_open = os.open

            def racing_open(path, flags, mode=0o777):  # another process wins the O_EXCL create
                if str(path) == str(key_path) and not key_path.exists():
                    key_path.write_text("ab" * 32)
                    raise FileExistsError(path)
                return real_open(path, flags, mode)
            with patch.object(keystore.os, "open", racing_open):
                self.assertEqual(bytes.fromhex("ab" * 32), keystore._file_key())
            key_path.write_text("not a key")
            with self.assertRaisesRegex(OSError, "damaged"):
                keystore._file_key()
            self.assertEqual("not a key", key_path.read_text())  # never silently replaced


class SmartChatModel(unittest.TestCase):
    """The smarter chat model on Apple silicon: Gemma 4 26B A4B with 32 GB or more, Qwen4-35B-A3B with 48 GB or more,
    used once every file is installed unless turned off. A Gemma 4 12B from an earlier version still works."""

    def setUp(self):
        import llmbackend
        self.llm = llmbackend
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.tiers = {t["folder"]: dict(t, min_bytes=4) for t in llmbackend.SMART_TIERS}
        for target in (patch.object(llmbackend, "SMART_ROOT", self.root),
                       patch.object(llmbackend, "SMART_TIERS", tuple(self.tiers.values())),
                       patch.object(llmbackend, "metal", return_value=True)):
            target.start()
            self.addCleanup(target.stop)

    def install(self, folder):
        t = self.tiers[folder]
        (self.root / folder).mkdir(exist_ok=True)
        for name in (t["model"], t["mmproj"], *t["parts"]):
            (self.root / folder / name).write_bytes(b"GGUF")
        return self.root / folder / t["model"], self.root / folder / t["mmproj"]

    def test_tier_offered_by_memory(self):
        with patch.object(self.llm, "total_ram", return_value=36 * 2**30):
            self.assertEqual(self.llm.smart_offer()["folder"], "chat-26b")
        with patch.object(self.llm, "total_ram", return_value=48 * 2**30):
            self.assertEqual(self.llm.smart_offer()["folder"], "chat-35b")
        with patch.object(self.llm, "total_ram", return_value=24 * 2**30):
            self.assertIsNone(self.llm.smart_offer())

    def test_used_once_installed_on_a_32_gb_mac(self):
        paths = self.install("chat-26b")
        with patch.object(self.llm, "total_ram", return_value=36 * 2**30):
            self.assertEqual(self.llm.gguf_paths({}), paths)
            self.assertTrue(self.llm.smart_active({"llm_smart": True}))
            cmd, _ = self.llm.command({}, 18181)
            self.assertNotIn("--presence-penalty", cmd)

    def test_qwen_on_48_gb_with_its_settings_and_both_parts(self):
        self.install("chat-26b")
        paths = self.install("chat-35b")
        with patch.object(self.llm, "total_ram", return_value=36 * 2**30):  # can't hold it: the 26B instead
            self.assertEqual(self.llm.smart_tier()["folder"], "chat-26b")
        with patch.object(self.llm, "total_ram", return_value=64 * 2**30):
            self.assertEqual(self.llm.gguf_paths({}), paths)
            cmd, _ = self.llm.command({}, 18181)
            self.assertEqual(cmd[cmd.index("--presence-penalty") + 1], "1.5")
            (self.root / "chat-35b" / self.tiers["chat-35b"]["parts"][0]).unlink()  # second part missing
            self.assertEqual(self.llm.smart_tier()["folder"], "chat-26b")

    def test_legacy_12b_still_used_until_replaced(self):
        old = self.install("chat-12b")
        with patch.object(self.llm, "total_ram", return_value=36 * 2**30):
            self.assertEqual(self.llm.gguf_paths({}), old)
            self.assertTrue(self.llm.smart_tier().get("legacy"))
            new = self.install("chat-26b")
            self.assertEqual(self.llm.gguf_paths({}), new)

    def test_not_used_below_32_gb_off_partial_or_downloading(self):
        with patch.object(self.llm, "total_ram", return_value=36 * 2**30):
            self.assertFalse(self.llm.smart_active({}))  # nothing installed
            model, proj = self.install("chat-26b")
            model.write_bytes(b"GG")  # a partial download
            self.assertFalse(self.llm.smart_active({}))
            self.install("chat-26b")
            (self.root / "chat-26b" / "downloading").touch()
            self.assertFalse(self.llm.smart_active({}))
            (self.root / "chat-26b" / "downloading").unlink()
            self.assertTrue(self.llm.smart_active({}))
            self.assertFalse(self.llm.smart_active({"llm_smart": False}))
            self.assertFalse(self.llm.smart_active({"llm_gguf": "/elsewhere/custom.gguf"}))
        with patch.object(self.llm, "total_ram", return_value=24 * 2**30):
            self.assertFalse(self.llm.smart_active({}))
        with patch.object(self.llm, "total_ram", return_value=64 * 2**30), patch.object(self.llm, "metal", return_value=False):
            self.assertFalse(self.llm.smart_active({}))

    def test_installer_pins_every_file_and_matches_the_tiers(self):
        script = (APP.parent / "install-mac.sh").read_text(encoding="utf-8")
        swift = (APP.parent / "macos/Sources/CapySpace/ModelSetup.swift").read_text(encoding="utf-8")
        self.assertIn("--smart-model-only) SMART_ONLY=1", script)
        for name in ("SMART26_SHA", "SMART26_PROJ_SHA", "SMART35_SHA", "SMART35_PART2_SHA", "SMART35_PROJ_SHA"):
            self.assertRegex(script, name + r'="[0-9a-f]{64}"')
        for t in self.tiers.values():
            if t.get("legacy"):
                continue
            for name in (t["model"], t["mmproj"], *t["parts"]):
                self.assertIn(name, script)
                self.assertIn(f'{t["folder"]}/{name}', swift)
        self.assertIn('[ "$RAM_GB" -ge 32 ]', script)
        self.assertIn('[ "$RAM_GB" -ge 48 ]', script)


class DeepThink(unittest.TestCase):
    """Inkling 2 Mini: on the CPU on Windows (48 GB), on the GPU through Metal on a Mac with 36 GB or more."""

    def setUp(self):
        import llmbackend
        self.llm = llmbackend
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.dir = Path(self.folder.name)
        for name in ("model", "mmproj", "draft"):
            (self.dir / llmbackend.DEEP[name]).write_bytes(b"GGUF")

    def arg(self, cmd, flag):
        return cmd[cmd.index(flag) + 1] if flag in cmd else None

    def test_mac_offloads_model_and_drafter_to_metal(self):
        with patch.object(self.llm, "metal", return_value=True), patch.object(self.llm, "IS_MAC", True):
            cmd = self.llm.deep_command(self.dir, 18192, {}, 36 * 2**30)
            self.assertEqual("99", self.arg(cmd, "-ngl"))
            self.assertEqual("99", self.arg(cmd, "--n-gpu-layers-draft"))
            self.assertEqual(str(self.llm.deep_context(36 * 2**30)), self.arg(cmd, "-c"))
            self.assertEqual("32768", self.arg(self.llm.deep_command(self.dir, 18192, {}, 64 * 2**30), "-c"))
            self.assertEqual("draft-dspark", self.arg(cmd, "--spec-type"))
            self.assertEqual(str(self.dir / self.llm.DEEP["mmproj"]), self.arg(cmd, "--mmproj"))
            self.assertEqual(self.llm.DEEP["alias"], self.arg(cmd, "--alias"))
            self.assertNotIn("-t", cmd)

    def test_windows_keeps_the_cpu_command(self):
        with patch.object(self.llm, "metal", return_value=False), patch.object(self.llm, "IS_MAC", False):
            cmd = self.llm.deep_command(self.dir, 18192, {"deep_draft": False}, 64 * 2**30)
            self.assertEqual("10", self.arg(cmd, "-t"))
            self.assertEqual("32768", self.arg(cmd, "-c"))
            self.assertNotIn("-ngl", cmd)
            self.assertNotIn("--model-draft", cmd)
            self.assertEqual(["--temp", "1.0", "--top-p", "1.0", "--top-k", "0", "--min-p", "0.0"],
                             cmd[cmd.index("--temp"):cmd.index("--temp") + 8])

    def test_offered_on_apple_silicon_with_36_gb(self):
        with patch.object(self.llm, "metal", return_value=True):
            with patch.object(self.llm, "total_ram", return_value=36 * 2**30):
                self.assertTrue(self.llm.deep_supported_mac())
            with patch.object(self.llm, "total_ram", return_value=32 * 2**30):
                self.assertFalse(self.llm.deep_supported_mac())
        with patch.object(self.llm, "metal", return_value=False), patch.object(self.llm, "total_ram", return_value=64 * 2**30):
            self.assertFalse(self.llm.deep_supported_mac())

    def test_installer_pins_every_file_the_app_uses(self):
        script = (APP.parent / "install-mac.sh").read_text(encoding="utf-8")
        self.assertIn("--deep-model-only) DEEP_ONLY=1", script)
        for name in ("DEEP_SHA", "DEEP_PROJ_SHA", "DEEP_DRAFT_SHA", "KOKORO_SHA", "KOKORO_VOICES_SHA"):
            self.assertRegex(script, rf'\b{name}="[0-9a-f]{{64}}"')
        self.assertRegex(script, r'DEEP_REV="[0-9a-f]{40}"')
        self.assertIn(f'deep_dir="$MODELS/{self.llm.DEEP["folder"]}"', script)
        for name in ("model", "mmproj", "draft"):
            self.assertIn(self.llm.DEEP[name], script)
        self.assertIn("DEEP_MIN_GB=%d" % (self.llm.DEEP_MIN_RAM_MAC // 2**30), script)
        swift = (APP.parent / "macos/Sources/CapySpace/ModelSetup.swift").read_text(encoding="utf-8")
        self.assertIn("physicalMemory >= %d << 30" % (self.llm.DEEP_MIN_RAM_MAC // 2**30), swift)
        self.assertNotIn("@", "".join(line for line in script.splitlines() if "DEEP" in line or "KOKORO" in line))


class NaturalVoice(unittest.TestCase):
    def test_installer_and_app_use_the_same_files(self):
        import tts
        script = (APP.parent / "install-mac.sh").read_text(encoding="utf-8")
        self.assertIn("--voice-only) VOICE_ONLY=1", script)
        self.assertIn(tts.MODEL.name, script)
        self.assertIn(tts.VOICES.name, script)
        self.assertIn('VOICE_DIR="$MODELS/kokoro"', script)
        self.assertEqual("kokoro", tts.MODEL.parent.name)
        swift = (APP.parent / "macos/Sources/CapySpace/ModelSetup.swift").read_text(encoding="utf-8")
        self.assertIn(f"kokoro/{tts.MODEL.name}", swift)
        self.assertIn(f"kokoro/{tts.VOICES.name}", swift)

    def test_needs_the_package_as_well_as_the_files(self):
        import tts
        with tempfile.TemporaryDirectory() as folder:
            model, voices = Path(folder) / "m.onnx", Path(folder) / "v.bin"
            with patch.object(tts, "MODEL", model), patch.object(tts, "VOICES", voices):
                self.assertFalse(tts.available())
                model.write_bytes(b"x")
                voices.write_bytes(b"x")
                with patch("importlib.util.find_spec", return_value=None):
                    self.assertFalse(tts.available())
                with patch("importlib.util.find_spec", return_value=object()):
                    self.assertTrue(tts.available())

    def test_mac_requirements_carry_kokoro(self):
        req = (APP.parent / "requirements-macos.txt").read_text(encoding="utf-8")
        for package in ("kokoro-onnx==", "espeakng-loader==", "phonemizer=="):
            self.assertIn(package, req)


class MacSettings(unittest.TestCase):
    def test_deep_think_needs_memory(self):
        import myrecall
        with patch.object(myrecall, "total_ram", return_value=16 * 2**30):
            self.assertFalse(myrecall.deep_ram_ok())
        with patch.object(myrecall, "total_ram", return_value=64 * 2**30):
            self.assertTrue(myrecall.deep_ram_ok())
        with patch.object(myrecall, "total_ram", return_value=36 * 2**30), patch.object(myrecall.sys, "platform", "darwin"):
            self.assertTrue(myrecall.deep_ram_ok())
        with patch.object(myrecall, "total_ram", return_value=36 * 2**30), patch.object(myrecall.sys, "platform", "win32"):
            self.assertFalse(myrecall.deep_ram_ok())

    def test_no_active_overlay_on_linux(self):
        import myrecall
        if sys.platform in ("win32", "darwin"):
            self.skipTest("Windows and macOS offer it")
        self.assertNotIn("active", myrecall.PREF_CHOICES["hub_style"])
        result, status = myrecall.active_overlay_request("toggle-mode", {}, {}, None, threading.Event(), None)
        self.assertEqual(409, status)


    def test_active_overlay_asks_through_the_mac_context(self):
        import activecontext_mac
        import myrecall
        cfg = {"hub_style": "active", "screen_aware": True}
        body = {"question": "What is this?", "x": 1, "y": 2, "hwnd": 3, "pid": 4}
        captured = {"target": {}, "verify": lambda: None}
        with patch.object(myrecall, "ACTIVE_OVERLAY_OS", True), patch.object(myrecall, "IS_WINDOWS", False), \
                patch.object(myrecall.COMPANION, "state", return_value={"helper_pid": 77}), \
                patch.object(activecontext_mac, "capture", return_value=captured) as capture, \
                patch.object(activecontext_mac, "question_messages", return_value=[]), \
                patch.object(myrecall.trustedlocal, "chat", return_value="A send button."):
            result, status = myrecall.active_overlay_request("ask", dict(body), cfg, None, threading.Event(), lambda: b"g")
        self.assertEqual((200, {"answer": "A send button."}), (status, result))
        self.assertEqual({"x": 1, "y": 2, "hwnd": 3, "pid": 4}, capture.call_args[0][1])
        self.assertEqual(77, capture.call_args[1]["helper_pid"])
        self.assertTrue(capture.call_args[1]["want_image"])

    def test_mini_bar_settings_route_on_windows_and_mac(self):
        import myrecall
        for question in ("turn on dark mode", "turn on do not disturb"):
            with patch.object(myrecall, "IS_WINDOWS", True):
                self.assertEqual("settings", myrecall.quick_route(question, allow_web=False))
            with patch.object(myrecall, "IS_WINDOWS", False), patch.object(myrecall.sys, "platform", "darwin"):
                self.assertEqual("settings", myrecall.quick_route(question, allow_web=False))
            with patch.object(myrecall, "IS_WINDOWS", False), patch.object(myrecall.sys, "platform", "linux"):
                self.assertNotEqual("settings", myrecall.quick_route(question, allow_web=False))

class PortableBackup(unittest.TestCase):
    def test_same_record_format_as_windows(self):
        if backup._bc is not None:
            self.skipTest("Windows uses CNG")
        key = backup.derive_key("correct horse", b"s" * 16, 1000)
        gcm = backup.Gcm(key)
        sealed = gcm.seal(b"record", b"\x00" * 8)
        self.assertEqual(12 + len(b"record") + 16, len(sealed))  # nonce | ciphertext | tag
        self.assertEqual(b"record", gcm.open(sealed, b"\x00" * 8))
        with self.assertRaisesRegex(ValueError, "wrong passphrase"):
            backup.Gcm(backup.derive_key("wrong", b"s" * 16, 1000)).open(sealed, b"\x00" * 8)



class MacSpeechPieces(unittest.TestCase):
    """Pure-Python parts of the on-device speech, wake word and meeting audio modules."""

    def test_wake_phrase(self):
        import wake_mac
        for heard in ("hey capy", "Okay Cappy space", "hi kappy what's up"):
            self.assertTrue(wake_mac.PHRASE.search(heard), heard)
        for heard in ("happy days", "hey copy that", "capybara"):
            self.assertFalse(wake_mac.PHRASE.search(heard), heard)

    def test_live_session_emits_stable_words_once(self):
        import queue

        import speech_mac
        s = speech_mac.LiveSession()
        s._results = queue.Queue()
        s._deliver("one two three", False)
        s._deliver("one two three four", False)
        s._deliver("one two three four five", True)
        s._results.put(None)
        pieces = [r.content[0].text for r in s.get_stream()]
        self.assertEqual("".join(pieces), " one two three four five")
        self.assertTrue(all(p.startswith(" ") for p in pieces))
        self.assertFalse(any(r for r in pieces if not r.strip()))

    def test_resample(self):
        import numpy as np

        import audio_mac
        x = np.sin(np.linspace(0, 20, 48000)).astype(np.float32)
        y = audio_mac.resample(x, 48000, 16000)
        self.assertEqual(len(y), 16000)
        self.assertEqual(y.dtype, np.float32)
        self.assertEqual(len(audio_mac.resample(x, 16000, 16000)), len(x))


class MacLiveCaptions(unittest.TestCase):
    def test_service_renders_engine_events(self):
        import captions_mac

        class FakeEngine:
            def __init__(self, cfg, ui_q):
                self.ui_q, self.started, self.stopped = ui_q, 0, 0

            def start(self):
                self.started += 1
                self.ui_q.put(("status", "live"))

            def stop(self):
                self.stopped += 1

        cfg = {"captions_translate_to": "English", "captions_source": "system", "captions_show_original": True}
        service = captions_mac.CaptionService(cfg, engine_factory=FakeEngine)
        state = service.start()
        self.assertTrue(state["live"])
        self.assertIn("Mac audio", state["label"])
        self.assertTrue(state["hint"])
        q = service.ui_q
        q.put(("final", 1, "hola a todos", "es"))
        q.put(("final", 2, "good morning", None))
        q.put(("same", 2))
        q.put(("translated", 1, "hello everyone"))
        q.put(("partial", "and wel"))
        state = service.state()
        self.assertEqual(state["lines"], [{"text": "hello everyone", "sub": "hola a todos"},
                                          {"text": "good morning", "sub": ""}])
        self.assertEqual(state["partial"], "and wel")
        version = state["version"]
        self.assertEqual(service.state()["version"], version)  # nothing new
        q.put(("final", 3, "queued before close", None))
        stopped = service.stop()
        self.assertEqual(service._engine.stopped, 1)
        self.assertEqual(stopped["lines"], [])
        self.assertEqual(stopped["status"], "off")
        q.put(("partial", "delivered after close"))
        self.assertEqual(service.state()["partial"], "")
        q.put(("final", 4, "queued before reopening", None))
        self.assertEqual(service.start()["lines"], [])

    def test_untranslated_line_waits(self):
        import captions_mac
        out = captions_mac.render({"captions_translate_to": "French"}, "live", [{"orig": "hi", "lang": None, "trans": None}], "")
        self.assertEqual(out["lines"], [{"text": "hi", "sub": "translating…"}])
        out = captions_mac.render({"captions_translate_to": "Off"}, "live", [{"orig": "hi", "lang": None}], "")
        self.assertEqual(out["lines"], [{"text": "hi", "sub": ""}])

    def test_transcript_restart_after_pause(self):
        import queue

        import speech_mac
        s = speech_mac.LiveSession()
        s._results = queue.Queue()
        s._deliver("the first sentence is long enough", True)
        s._deliver("Next one", True)  # the recognizer started over after a pause
        s._results.put(None)
        self.assertEqual("".join(r.content[0].text for r in s.get_stream()),
                         " the first sentence is long enough Next one")

    def test_rolling_session_hands_over(self):
        import speech_mac

        made = []

        class Inner:
            def __init__(self):
                import queue
                self.q, self.audio, self.settings = queue.Queue(), [], None
                made.append(self)

            def start(self):
                pass

            def append(self, pcm):
                self.audio.append(pcm)
                self.q.put(speech_mac._Result(f" w{len(made)}"))

            def get_stream(self):
                while (item := self.q.get()) is not None:
                    yield item

            def stop(self):
                self.q.put(None)

        rolling = speech_mac.RollingSession(factory=Inner)
        rolling.start()
        rolling.append(b"a")
        rolling._opened -= rolling.ROLL_SECONDS + 1
        rolling.append(b"b")
        rolling.stop()
        self.assertEqual(len(made), 2)
        self.assertEqual([m.audio for m in made], [[b"a"], [b"b"]])
        self.assertIs(made[1].settings, rolling.settings)
        self.assertEqual(sorted(r.content[0].text for r in rolling.get_stream()), [" w1", " w2"])


class MacDoItForMe(unittest.TestCase):
    def test_key_combos(self):
        import agent_mac
        self.assertEqual(agent_mac.parse_combo("cmd+s"), (1, 1 << 20))
        self.assertEqual(agent_mac.parse_combo("ctrl+shift+Tab"), (48, (1 << 18) | (1 << 17)))
        self.assertEqual(agent_mac.parse_combo("Enter"), (36, 0))
        for bad in ("cmd", "cmd+a+b", "hyper+k", ""):
            with self.assertRaises(ValueError):
                agent_mac.parse_combo(bad)

    def test_text_pieces(self):
        import agent_mac
        self.assertEqual(list(agent_mac._pieces("hello\nworld\tx", size=3)), ["hel", "lo", "\n", "wor", "ld", "\t", "x"])
        self.assertEqual("".join(agent_mac._pieces("é😀" * 20)), "é😀" * 20)

    def test_move_never_replaces(self):
        import agent
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d, "a.txt"), Path(d, "b.txt")
            a.write_text("one")
            b.write_text("two")
            with self.assertRaises(OSError):
                agent._move_no_replace(a, b)
            self.assertEqual(b.read_text(), "two")
            c = Path(d, "c.txt")
            agent._move_no_replace(a, c)
            self.assertFalse(a.exists())
            self.assertEqual(c.read_text(), "one")

    def test_mac_prompt(self):
        import agent
        with patch.object(agent, "MAC", True):
            prompt = agent._platform_prompt()
        self.assertIn("on the user's Mac", prompt)
        self.assertIn("cmd+s", prompt)
        self.assertNotIn("Start menu", prompt)

    def test_tools_route_to_the_mac_desktop(self):
        import agent
        import agent_mac

        class FakeDesktop:
            def __init__(self):
                self.win = agent_mac.Window(42, "W", "Notes — Shopping", "Notes")
                self.calls = []
                self.front = None

            def windows(self):
                return [self.win]

            def frontmost(self):
                return self.front

            def is_front(self, w):
                return self.front == w

            def focus(self, w):
                self.front = w
                return True

            def read(self, w):
                return [(agent_mac.Element("B", "AXButton", "Save", False), "button: Save"),
                        (agent_mac.Element("F", "AXTextField", "Password", True), "field: Password (password field)")]

            def alive(self, el):
                return True

            def is_secure(self, el):
                return el.secure

            def press(self, el, check):
                check()
                self.calls.append(("press", el.label))
                return f"clicked {el.label}"

            def set_value(self, el, text, check):
                self.calls.append(("set", el.label, text))
                return True

            def type_text(self, text, check):
                self.calls.append(("type", text))

            def press_keys(self, keys, check):
                self.calls.append(("keys", keys))

        run = object.__new__(agent.AgentRun)
        run.elements, run._next_element = {}, 0
        run.mac = FakeDesktop()
        with patch.object(agent, "MAC", True), patch.object(agent.shieldpolicy, "require_unprotected", lambda *a: None), \
             patch.object(agent.shieldpolicy, "enabled", lambda: False):
            self.assertIn("Notes — Shopping  (Notes)", run.t_list_windows())
            self.assertEqual(run.t_focus_window("shopping"), "focused Notes — Shopping")
            listing = run.t_read_window("Shopping")
            self.assertIn("e1 button: Save", listing)
            self.assertIn("e2 field: Password (password field)", listing)
            self.assertEqual(run._blocked("type_text", {"id": "e2", "text": "milk"}),
                             "that is a password field - please type it yourself")
            args = {"id": "e1"}
            self.assertIsNone(run._blocked("click", args))
            self.assertEqual(args["_label"], "Save")
            self.assertEqual(run.t_click("e1"), "clicked Save")
            run.t_type_text("milk", id="e1")
            run.t_press_keys("cmd+s")
            self.assertEqual(run.t_type_text("eggs"), "typed")
        self.assertEqual(run.mac.calls, [("press", "Save"), ("set", "Save", "milk"), ("keys", "cmd+s"), ("type", "eggs")])


class BundledAppRuntime(unittest.TestCase):
    """The disk-image app runs code and llama.cpp from its bundle and hands the data key over on stdin."""

    def test_bin_dir_follows_the_app(self):
        import osenv
        with patch.dict(os.environ, {"CAPY_BIN_DIR": "/Applications/Capy Space.app/Contents/Resources/capy/bin"}):
            self.assertEqual(osenv.bin_dir("/data"), Path("/Applications/Capy Space.app/Contents/Resources/capy/bin"))
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CAPY_BIN_DIR", None)
            self.assertEqual(osenv.bin_dir("/data"), Path("/data/bin"))

    def test_data_root(self):
        import osenv
        with patch.dict(os.environ, {"MYRECALL_ROOT": "/data"}):
            self.assertEqual(osenv.data_root("/code"), Path("/data"))
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MYRECALL_ROOT", None)
            self.assertEqual(osenv.data_root("/code"), Path("/code"))

    def test_profile_paths_do_not_fall_back_to_another_profiles_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            env = dict(os.environ, LOCALAPPDATA=str(base / "default"),
                       MYRECALL_ROOT=str(base / "preview"), PYTHONDONTWRITEBYTECODE="1")
            probe = """
from pathlib import Path
import os
import briefing
import capymem
import powermodes
import settings_agent
import sim
import websearch

root = Path(os.environ["MYRECALL_ROOT"])
assert capymem.PATH == root / "data/capy_memory.dat"
assert briefing.STATE == root / "data/nudges.json"
assert powermodes.STATE == root / "data/power_modes.json"
assert settings_agent.ROOT == sim.ROOT == websearch.ROOT == root
"""
            result = subprocess.run([sys.executable, "-B", "-c", probe], cwd=APP, env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_handed_key(self):
        import io
        import platform_macos
        key = bytes(range(32))
        try:
            with patch.dict(os.environ, {"CAPY_DATA_KEY_ON_STDIN": "1"}):
                self.assertTrue(platform_macos.accept_handed_key(io.BytesIO(key.hex().encode() + b"\n")))
                self.assertNotIn("CAPY_DATA_KEY_ON_STDIN", os.environ)  # helpers started later don't look for it
            self.assertEqual(platform_macos.KeychainKeyStore().get_or_create(), key)
            with patch.dict(os.environ, {"CAPY_DATA_KEY_ON_STDIN": "1"}):
                self.assertFalse(platform_macos.accept_handed_key(io.BytesIO(b"\n")))  # the app had no key
            with patch.dict(os.environ, {"CAPY_DATA_KEY_ON_STDIN": "1"}):
                self.assertFalse(platform_macos.accept_handed_key(io.BytesIO(b"abcd\n")))  # wrong length
            self.assertFalse(platform_macos.accept_handed_key(io.BytesIO(key.hex().encode())))  # not asked to read
        finally:
            platform_macos._HANDED_KEY["key"] = None

    def test_no_second_key_when_the_app_holds_one(self):
        import platform_macos
        store = platform_macos.KeychainKeyStore()
        with patch.object(store, "_read", lambda: None), patch.object(store, "_app_key_exists", lambda: True):
            with self.assertRaises(OSError):
                store.get_or_create()

    @unittest.skipUnless(sys.platform == "darwin", "macOS bundled TLS runtime")
    def test_capy_send_exchanges_data_with_pinned_certificates(self):
        from concurrent.futures import ThreadPoolExecutor
        import hashlib
        import ssl
        import capysend_tls

        with tempfile.TemporaryDirectory() as work, ThreadPoolExecutor(max_workers=1) as pool:
            folder = Path(work)
            server_pem, server_pin, _ = capysend_tls.identity(folder / "server")
            _, client_pin, client_context = capysend_tls.identity(folder / "client")
            self.assertEqual(capysend_tls.identity(folder / "client")[1], client_pin)
            server = capysend_tls.ServerTLS(server_pem)

            def exchange(sock):
                with sock:
                    stream = server.accept(sock, threading.Event())
                    with stream.makefile("rb") as reader:
                        payload = reader.read(4)
                        stream.sendall(b"pong")
                    return stream.pin, payload

            receiver, sender = socket.socketpair()
            peer = pool.submit(exchange, receiver)
            with sender:
                sender.settimeout(3)
                with client_context.wrap_socket(sender, server_hostname="localhost") as client:
                    self.assertEqual(hashlib.sha256(client.getpeercert(binary_form=True)).hexdigest(), server_pin)
                    self.assertIn(client.version(), ("TLSv1.2", "TLSv1.3"))
                    client.sendall(b"ping")
                    with client.makefile("rb") as reader:
                        self.assertEqual(reader.read(4), b"pong")
            self.assertEqual(peer.result(timeout=3), (client_pin, b"ping"))

            # The receiving end must still reject peers without a client certificate.
            receiver, sender = socket.socketpair()
            peer = pool.submit(exchange, receiver)
            anonymous = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            anonymous.check_hostname = False
            anonymous.verify_mode = ssl.CERT_NONE
            with sender, self.assertRaises(ssl.SSLError):
                sender.settimeout(3)
                with anonymous.wrap_socket(sender, server_hostname="localhost") as client:
                    client.recv(1)
            with self.assertRaises(ConnectionError):
                peer.result(timeout=3)


class LaunchCodes(unittest.TestCase):
    def test_one_time(self):
        import launchcodes
        code = launchcodes.mint()
        self.assertNotEqual(code, launchcodes.mint())
        self.assertTrue(launchcodes.consume(code))
        self.assertFalse(launchcodes.consume(code))
        self.assertFalse(launchcodes.consume("nope"))
        self.assertFalse(launchcodes.consume(None))

    def test_expires(self):
        import launchcodes
        code = launchcodes.mint(ttl=-1)
        self.assertFalse(launchcodes.consume(code))

    def test_open_window_never_puts_the_token_in_the_address(self):
        opened = []
        with patch.object(hubmac.subprocess, "Popen", lambda args, **kw: opened.append(args)):
            hubmac.open_window({"web_port": 18200}, "prefs")
        url = opened[0][-1]
        self.assertTrue(url.startswith("http://127.0.0.1:18200/?c="), url)
        self.assertNotIn("t=", url)
        self.assertTrue(url.endswith("&view=prefs"))

if __name__ == "__main__":
    unittest.main()
