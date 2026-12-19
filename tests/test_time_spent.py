"""Where my time went: a week of active time per day, app and website, from a disposable History database."""
from contextlib import closing
from datetime import date, datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import getroutes
import history
import timereport

MONDAY = date(2026, 12, 14)


def at(day, hour, minute=0, second=0):
    return datetime(2026, 12, day, hour, minute, second).timestamp()


class SummarizeTests(unittest.TestCase):
    def test_gaps_are_capped_and_the_week_starts_on_monday(self):
        self.assertEqual(timereport.week_start(date(2026, 12, 20)), MONDAY)
        self.assertEqual(timereport.week_start(MONDAY), MONDAY)
        bounds = timereport.day_bounds(MONDAY)
        rows = [("chrome.exe", "github.com", at(14, 9)),
                ("chrome.exe", "github.com", at(14, 9, 5)),    # 5 min, then a 2 hour gap counts 10 min
                ("Code.exe", None, at(14, 11, 5)),             # 8 min
                ("LockApp.exe", None, at(14, 11, 13)),         # the lock screen is not time spent
                ("Safari", "docs.github.com", at(16, 8)),      # last row of the week: 1 min
                ]
        s = timereport.summarize(rows, bounds)
        self.assertEqual(round(s["total"]), 5 * 60 + 600 + 8 * 60 + 60)
        self.assertEqual(round(s["days"][0]), 23 * 60)
        self.assertEqual(round(s["days"][2]), 60)
        self.assertEqual(round(s["apps"]["chrome"]["seconds"]), 15 * 60)
        self.assertEqual(s["apps"]["chrome"]["name"], "Chrome")
        self.assertEqual(round(s["apps"]["vs code"]["seconds"]), 8 * 60)
        self.assertNotIn("lockapp", s["apps"])
        self.assertEqual(dict(s["sites"]), {"github.com": 900.0, "docs.github.com": 60.0})

    def test_empty_week(self):
        s = timereport.summarize([], timereport.day_bounds(MONDAY))
        self.assertEqual((s["total"], s["days"]), (0.0, [0.0] * 7))


class WeekRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        profile = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="capy-week-env-"))
        cls.enterClassContext(patch.dict(os.environ, MYRECALL_ROOT=profile, LOCALAPPDATA=profile,
                                         APPDATA=profile, USERPROFILE=profile))
        import myrecall
        cls.mr = myrecall

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="capy-week-db-")))
        self.enterContext(patch.object(self.mr, "DB_PATH", root / "fixture.db"))
        self.enterContext(patch.object(history, "_installed", return_value=None))
        self.enterContext(patch.object(self.mr.clipstore, "initialize"))
        self.mr.init_db()
        self.db = self.enterContext(closing(self.mr.db()))
        rows = [(at(7, 10), "Safari", "github.com"), (at(7, 10, 30), "Safari", "github.com"),   # the week before
                (at(14, 9), "Safari", "github.com"), (at(14, 9, 6), "Notes", None), (at(14, 9, 10), "Safari", "news.ycombinator.com"),
                (at(17, 13), "Notes", None), (at(17, 13, 9), "Notes", None)]
        self.db.executemany("INSERT INTO frames(ts,app,title,path,site) VALUES(?,?,'t','p',?)", rows)
        self.db.commit()

    def get(self, query=""):
        h = Mock()
        h._json = lambda body, status=200: (status, json.loads(json.dumps(body)))
        u = urllib.parse.urlparse("/api/history/week" + query)
        return getroutes.get(h, self.db, u, urllib.parse.parse_qs(u.query), Mock(), self.mr)

    def test_week_totals_apps_sites_and_last_week(self):
        status, r = self.get("?week=2026-12-16")
        self.assertEqual(status, 200)
        self.assertEqual((r["start"], r["end"]), ("2026-12-14", "2026-12-20"))
        self.assertEqual([d["minutes"] for d in r["days"]], [20, 0, 0, 10, 0, 0, 0])
        self.assertEqual(r["minutes"], 30)
        self.assertEqual(r["previous_minutes"], 11)
        self.assertEqual([(a["name"], a["app"], a["minutes"]) for a in r["apps"]], [("Safari", "Safari", 16), ("Notes", "Notes", 14)])
        self.assertEqual(r["apps"][1]["days"], [4, 0, 0, 10, 0, 0, 0])
        # A long gap after the last Monday snapshot counts 10 minutes at most.
        self.assertEqual(r["sites"], [{"site": "news.ycombinator.com", "minutes": 10}, {"site": "github.com", "minutes": 6}])
        self.assertEqual(r["this_week"], timereport.week_start(date.today()) == MONDAY)

    def test_bad_weeks_are_refused(self):
        for bad in ("nope", "2026-13-01", "20261214", "1900-01-01"):
            with self.subTest(bad=bad):
                self.assertEqual(self.get("?week=" + bad)[0], 400)

    def test_the_week_needs_history_unlocked(self):
        self.assertTrue(history.private_get("/api/history/week"))
        self.assertTrue(self.mr.LOCKED_PATHS.match("/api/history/week"))
        self.assertTrue(self.mr.LOCKED_PATHS.match("/api/history/apps"))


if __name__ == "__main__":
    unittest.main()
