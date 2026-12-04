"""The macOS port's OS-independent pieces: hub control socket, exclusions by bundle id, clipboard listener,
browser checks and portable backups. Native calls are faked, so this runs on any OS."""
import os
import socket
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


class HubControlSocket(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir="/tmp")
        self.path = Path(self.dir) / "overlay.sock"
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


class FakeBoard:
    def __init__(self):
        self.count, self.items = 0, {}

    def changeCount(self):
        return self.count

    def types(self):
        return list(self.items)

    def stringForType_(self, kind):
        return self.items.get(kind)

    def clearContents(self):
        self.items = {}
        self.count += 1

    def setString_forType_(self, text, kind):
        self.items[kind] = text
        return True

    def copy(self, text, *extra):
        self.items = {clipboard_mac._TEXT: text, **{k: "" for k in extra}}
        self.count += 1


class MacClipboard(unittest.TestCase):
    def setUp(self):
        self.board = FakeBoard()
        patcher = patch.object(clipboard_mac, "_board", lambda: self.board)
        patcher.start()
        self.addCleanup(patcher.stop)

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

    def test_restore_marks_transient_and_returns_sequence(self):
        seq = clipboard_mac.restore_entry_with_sequence("text", "again", None)
        self.assertEqual(self.board.count, seq)
        self.assertEqual("again", self.board.items[clipboard_mac._TEXT])
        self.assertIn("org.nspasteboard.TransientType", self.board.items)
        self.assertEqual(0, clipboard_mac.restore_entry_with_sequence("text", "x", None, allowed=lambda: False))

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


if __name__ == "__main__":
    unittest.main()
