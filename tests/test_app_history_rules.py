"""Each app or website can keep its screen history for its own number of days."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import myrecall as app  # noqa: E402
import historyrules  # noqa: E402
import privacyreport  # noqa: E402

DAY = 86400
NOW = 1_800_000_000.0


class Rules(unittest.TestCase):
    def test_seconds_can_be_left_blank(self):
        rules = historyrules.app_history_rules({"app_history_rules": [
            "Slack | | 7", "Safari | 10 | 90", "slack.com |  | 3", "Bad | 0 | 5", "Worse | 5 | 0", "no pipes"]})
        self.assertEqual(rules, {"slack": (None, 7), "safari": (10, 90), "slack.com": (None, 3)})

    def test_save_accepts_days_only_rules_and_rejects_bad_ones(self):
        self.assertEqual(len(historyrules.app_history_rules({"app_history_rules": ["Slack | | 7"]})), 1)
        self.assertEqual(historyrules.app_history_rules({"app_history_rules": ["Slack | 61 | 7"]}), {})

    def test_website_rule_beats_app_rule(self):
        rules = historyrules.app_history_rules({"app_history_rules": [
            "Google Chrome | | 90", "slack.com | 20 | 7", "eng.slack.com | | 3"]})
        self.assertEqual(historyrules.history_rule_for(rules, "Google Chrome", "app.slack.com"), ("slack.com", (20, 7)))
        self.assertEqual(historyrules.history_rule_for(rules, "Google Chrome", "eng.slack.com"), ("eng.slack.com", (None, 3)))
        self.assertEqual(historyrules.history_rule_for(rules, "Google Chrome", "github.com"), ("google chrome", (None, 90)))
        self.assertEqual(historyrules.history_rule_for(rules, "Notes", None), (None, None))
        # "notslack.com" is a different site, not a subdomain.
        self.assertEqual(historyrules.history_rule_for(rules, "Safari", "notslack.com"), (None, None))

    def test_privacy_summary_names_the_rules(self):
        cfg = {"retention_days": 30, "app_history_rules": ["Slack | | 7", "Safari | 10 | 30", "Arc | | 1"]}
        self.assertEqual(historyrules.history_rules_summary(cfg), "Slack 7 days, Arc 1 day")
        rows = privacyreport.recording({"interval_seconds": 3, **cfg}, paused=False, capture_available=True, mac=True)
        self.assertIn("Kept for their own time: Slack 7 days, Arc 1 day.", rows[0]["detail"])


class Expiry(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "FRAMES", self.root))
        self.enterContext(patch.object(app.VEC, "invalidate"))
        self.addCleanup(app.invalidate_frame_usage)
        self.db = self.enterContext(closing(sqlite3.connect(self.root / "fixture.db")))
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE frames(id INTEGER PRIMARY KEY, ts REAL, app TEXT, site TEXT, path TEXT)")

    def add(self, name, days_old, app_name, site=None):
        (self.root / f"{name}.bin").write_bytes(b"x")
        (self.root / f"{name}_t.bin").write_bytes(b"t")
        self.db.execute("INSERT INTO frames(ts, app, site, path) VALUES(?,?,?,?)",
                        (NOW - days_old * DAY, app_name, site, name))
        self.db.commit()

    def kept(self):
        return sorted(r[0] for r in self.db.execute("SELECT path FROM frames"))

    def test_each_app_and_site_keeps_its_own_days(self):
        self.add("slack_new", 5, "Slack")
        self.add("slack_old", 8, "Slack")
        self.add("chrome_mid", 60, "Google Chrome", "github.com")
        self.add("chrome_old", 100, "Google Chrome", "github.com")
        self.add("chrome_slack", 4, "Google Chrome", "app.slack.com")
        self.add("chrome_eng", 2, "Google Chrome", "eng.slack.com")
        self.add("notes_new", 20, "Notes")
        self.add("notes_old", 40, "Notes")
        cfg = {"retention_days": 30, "app_history_rules": [
            "slack | | 7", "Google Chrome | | 90", "slack.com | | 3", "eng.slack.com | | 7"]}
        self.assertEqual(app.expire_history(self.db, cfg, now=NOW), 4)
        self.assertEqual(self.kept(), ["chrome_eng", "chrome_mid", "notes_new", "slack_new"])
        self.assertFalse((self.root / "slack_old.bin").exists())
        self.assertFalse((self.root / "chrome_slack_t.bin").exists())

    def test_without_rules_everything_uses_the_main_setting(self):
        self.add("a", 10, "Slack")
        self.add("b", 40, "Notes", "x.com")
        self.assertEqual(app.expire_history(self.db, {"retention_days": 30}, now=NOW), 1)
        self.assertEqual(self.kept(), ["a"])


if __name__ == "__main__":
    unittest.main()
