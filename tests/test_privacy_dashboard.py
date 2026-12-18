"""Privacy dashboard: recording state, exclusions, disk use per part and the log of web requests Shield allowed."""
import http.client
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch


APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


class AllowedRequestLogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=temp.name, USERPROFILE=temp.name,
                                     MYRECALL_ROOT=str(self.root / "MyRecall")))
        import shieldpolicy
        self.policy = shieldpolicy
        self.enterContext(patch.object(shieldpolicy, "_STATE_PATH", self.root / "MyRecall" / "data" / "shield-policy.json"))
        shieldpolicy.install()
        self.enterContext(patch.object(shieldpolicy._guard, "allowed", {}))

    def hosts(self):
        return [(row["host"], row["port"], row["reason"], row["count"]) for row in self.policy.allowed_requests()["requests"]]

    def test_shield_on_blocks_and_logs_nothing(self):
        self.assertTrue(self.policy.enabled())
        with self.assertRaises(PermissionError):
            sys.audit("socket.connect", object(), ("93.184.216.34", 443))
        self.assertEqual(self.hosts(), [])

    def test_shield_off_logs_the_looked_up_name_once_per_window(self):
        self.policy.set_enabled(False)
        for _ in range(3):
            sys.audit("socket.getaddrinfo", "example.com", 443, 0, 1, 6, 0)
            sys.audit("socket.connect", object(), ("93.184.216.34", 443))
        sys.audit("socket.connect", object(), ("127.0.0.1", 18200))  # this computer: never listed
        sys.audit("socket.connect", object(), ("198.51.100.7", 8080))  # no lookup: the address itself
        self.assertEqual(self.hosts(), [("198.51.100.7", 8080, self.policy.SHIELD_OFF, 1),
                                        ("example.com", 443, self.policy.SHIELD_OFF, 3)])

    def test_http_connection_records_the_proxy_target(self):
        self.policy.set_enabled(False)
        conn = http.client.HTTPSConnection("proxy.local", 3128)
        conn.set_tunnel("api.weather.gov", 443)
        sys.audit("http.client.connect", conn, "proxy.local", 3128)
        sys.audit("socket.connect", object(), ("10.0.0.9", 3128))
        self.assertEqual(self.hosts()[0][0], "api.weather.gov")

    def test_log_is_bounded_and_newest_first(self):
        self.policy.set_enabled(False)
        with patch.object(self.policy, "_ALLOWED_LIMIT", 5):
            for n in range(8):
                sys.audit("socket.connect", object(), (f"203.0.113.{n}", 443))
        rows = self.hosts()
        self.assertEqual([row[0] for row in rows], [f"203.0.113.{n}" for n in range(7, 2, -1)])

    def test_approved_grant_is_logged_with_its_purpose(self):
        conn = http.client.HTTPSConnection("site.api.espn.com", 443)
        grant = self.policy._ScoreboardGet(conn, lambda: None, "/x", ())
        sock = object()
        grant.connecting = (sock, ("23.1.2.3", 443))
        self.policy._local.provider = grant
        try:
            sys.audit("socket.connect", sock, ("23.1.2.3", 443))
        finally:
            self.policy._local.provider = None
        self.assertEqual(self.hosts(), [("site.api.espn.com", 443, "Sports scores", 1)])


class SummaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "MyRecall"
        data = self.root / "data"
        (data / "frames" / "2026-12-17").mkdir(parents=True)
        (data / "frames" / "2026-12-17" / "a.webp.enc").write_bytes(b"x" * 3000)
        (data / "myrecall.db").write_bytes(b"x" * 500)
        (data / "myrecall.db-wal").write_bytes(b"x" * 100)
        (data / "meetings").mkdir()
        (data / "meetings" / "m.json").write_bytes(b"x" * 70)
        (data / "myrecall.log").write_bytes(b"x" * 40)
        (data / "myrecall.log.1").write_bytes(b"x" * 10)
        (data / "state.json").write_bytes(b"x" * 5)
        (self.root / "models").mkdir()
        (self.root / "models" / "embed.gguf").write_bytes(b"x" * 9000)
        self.enterContext(patch.object(Path, "home", return_value=Path(temp.name)))
        import privacyreport
        self.report = privacyreport
        self.enterContext(patch.dict(privacyreport._cache, key=None))

    def test_storage_groups_parts(self):
        storage = self.report.storage(self.root)
        sizes = {part["id"]: part["bytes"] for part in storage["parts"]}
        self.assertEqual(sizes["snapshots"], 3000)
        self.assertEqual(sizes["history"], 600)
        self.assertEqual(sizes["meetings"], 70)
        self.assertEqual(sizes["logs"], 50)
        self.assertEqual(sizes["other"], 5)
        self.assertEqual(sizes["models"], 9000)
        self.assertNotIn("chat_models", sizes)
        self.assertEqual(storage["total"], 3000 + 600 + 70 + 50 + 5 + 9000)

    def test_symlinks_are_not_followed(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "big").write_bytes(b"x" * 100000)
        try:
            (self.root / "data" / "frames" / "link").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        sizes = {part["id"]: part["bytes"] for part in self.report.storage(self.root)["parts"]}
        self.assertEqual(sizes["snapshots"], 3000)

    def test_summary_reports_settings_not_content(self):
        cfg = {"interval_seconds": 5, "retention_days": 14, "clipboard_history": True, "clipboard_images": True,
               "fileindex": False, "meetings_detect": "ask", "wake_word": False, "capy_memory": True,
               "capy_learn": False, "screen_aware": True, "exclude_processes": ["com.1password.1password"],
               "exclude_title_keywords": ["Bank"], "exclude_sites": ["mybank.com"], "exclude_private": True,
               "redact_secrets": False, "web_auto": True, "model_updates": False}
        result = self.report.summary(cfg, root=self.root, paused=False, capture_available=True, mac=True)
        rows = {row["id"]: row for row in result["recording"]}
        self.assertTrue(rows["screen_history"]["on"])
        self.assertIn("every 5 seconds", rows["screen_history"]["detail"])
        self.assertIn("14 days", rows["screen_history"]["detail"])
        self.assertIn("images", rows["clipboard"]["detail"])
        self.assertFalse(rows["files"]["on"])
        self.assertTrue(rows["meetings"]["on"])
        self.assertIn("Mac", rows["wake_word"]["detail"])
        self.assertEqual(result["excluded"]["sites"], ["mybank.com"])
        self.assertFalse(result["excluded"]["redact_secrets"])
        self.assertFalse(result["network"]["model_update_checks"])
        self.assertIn("requests", result["network"])

    def test_paused_and_missing_permission(self):
        paused = self.report.recording({}, paused=True, capture_available=True, mac=True)[0]
        self.assertFalse(paused["on"])
        self.assertIn("Paused", paused["detail"])
        waiting = self.report.recording({}, paused=False, capture_available=False, mac=True)[0]
        self.assertFalse(waiting["on"])
        self.assertIn("Screen Recording", waiting["detail"])


if __name__ == "__main__":
    unittest.main()
