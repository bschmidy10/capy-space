"""Run with the installed project Python and an explicit release DLL. Scratch SQLite only."""
import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app"))
import nativescorefeed as bridge
import scorefeed as feed


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tests" / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fixtures = module("test_scorefeed")


class Differential(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(feed, "_DATA", self.directory))
        self.enterContext(patch.object(feed.shieldpolicy, "_fetch_scoreboard", side_effect=AssertionError("network")))

    def compare(self, day, now):
        class FixtureDay(date):
            @classmethod
            def today(cls):
                return day
        with patch.object(feed, "date", FixtureDay), patch.object(feed.time, "time", return_value=now):
            for call in (feed.status, feed.snapshot):
                with patch.object(bridge, "_library", return_value=None):
                    expected = call()
                with patch.object(feed, "_database", side_effect=AssertionError("used Python SQLite")):
                    result = call()
                self.assertEqual(result, expected)
        return result

    def test_timezone_midnight_dst_leap_and_year_boundaries(self):
        dates = ("2024-01-01T00:15:00+05:45", "2024-02-29T23:40:00-03:30",
                 "2024-03-10T01:55:00-06:00", "2024-03-10T03:05:00-05:00",
                 "2024-11-03T01:30:00-05:00", "2024-11-03T01:30:00-06:00",
                 "2024-12-31T23:50:00-08:00")
        for stamp in dates:
            with self.subTest(stamp=stamp):
                start = datetime.fromisoformat(stamp)
                day = start.astimezone().date()
                now = int(start.timestamp()) + 15
                feed.configure(["nhl", "nba"])
                event = fixtures.event(day, "post", start=start)
                game, = feed._games(fixtures.board("nba", day, [event]), "nba", day)
                game["date"] = stamp
                with feed._database("rw") as db:
                    db.execute("DELETE FROM score_pages")
                    for offset in range(-2, 3):
                        source = day + timedelta(days=offset)
                        rows = [game] if source == day else []
                        db.execute("INSERT INTO score_pages(league,source_day,fetched_at,games) VALUES(?,?,?,?)",
                                   ("nba", source.isoformat(), now, json.dumps(rows)))
                shot = self.compare(day, now)
                self.assertEqual(shot["games"][0]["local_date"], day.isoformat())
                self.assertFalse(shot["feeds"]["nba"]["stale"])
                self.assertTrue(shot["feeds"]["nhl"]["stale"])
                self.assertEqual(self.compare(day, now + 3*86400+1)["games"], [])

    def test_equal_timestamp_disputes_records_and_newer_observation(self):
        day = date(2025, 4, 7)
        start = datetime(2025, 4, 7, 16, tzinfo=timezone.utc)
        at = int(start.timestamp())
        feed.configure(["nba"])
        item = fixtures.event(day, "post", start=start)
        game, = feed._games(fixtures.board("nba", day, [item]), "nba", day)
        key = day - timedelta(days=1)
        def put(a, b, stamp):
            with feed._database("rw") as db:
                for source, row, when in ((key, a, at), (day, b, stamp)):
                    db.execute("INSERT OR REPLACE INTO score_pages(league,source_day,fetched_at,games) VALUES(?,?,?,?)",
                               ("nba", source.isoformat(), when, json.dumps([row])))
        other = json.loads(json.dumps(game))
        other["home"]["record"] = "6-3"
        put(game, other, at)
        merged, = self.compare(day, at)["games"]
        self.assertIsNone(merged["home"]["record"])
        self.assertEqual(merged["away"]["score"], "17")
        other["away"]["score"] = "21"
        for first, second in ((game, other), (other, game)):
            put(first, second, at)
            disputed, = self.compare(day, at)["games"]
            self.assertTrue(disputed["result_conflict"])
            self.assertIsNone(disputed["away"]["score"])
        put(game, other, at+1)
        corrected, = self.compare(day, at+1)["games"]
        self.assertEqual(corrected["away"]["score"], "21")

    def test_missing_damaged_cache_and_read_only_hash(self):
        day = date(2024, 5, 1)
        self.assertTrue(self.compare(day, 1000)["healthy"])
        self.assertFalse(feed._path().exists())
        feed.configure(["wnba", "nhl"])
        with feed._database("rw") as db:
            for league, pages in (("nhl", "[{}]"), ("wnba", "[]")):
                db.execute("INSERT INTO score_pages(league,source_day,games,fetched_at) VALUES(?,?,?,?)",
                           (league, day.isoformat(), pages, 1000))
        fingerprint = lambda: hashlib.sha256(feed._path().read_bytes()).digest()
        before = fingerprint()
        shot = self.compare(day, 1000)
        self.assertTrue(shot["feeds"]["nhl"]["error"])
        self.assertIsNone(shot["feeds"]["wnba"]["error"])
        self.assertEqual(fingerprint(), before)
        self.assertEqual(list(self.directory.iterdir()), [feed._path()])
        with feed._database("rw") as db:
            db.execute("INSERT INTO subscriptions VALUES ('unknown')")
        self.assertFalse(self.compare(day, 1000)["healthy"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dll", type=Path)
    dll = parser.parse_args().dll.resolve(strict=True)
    assert bridge._library(dll) is not None
    print("DLL", dll, hashlib.sha256(dll.read_bytes()).hexdigest(), flush=True)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Differential)
    originals = unittest.TestSuite()
    transports = ("test_exact_public_wire", "test_revoke_after_tls", "test_refuse_changed_headers", "test_reject_redirect")
    for name in unittest.defaultTestLoader.getTestCaseNames(fixtures.FeedTests):
        if not name.startswith(transports):
            originals.addTest(fixtures.FeedTests(name))
    originals.addTests(unittest.defaultTestLoader.loadTestsFromModule(module("test_scoreanswers")))
    plugins = module("test_capyplugins")
    for case in vars(plugins).values():
        if isinstance(case, type) and hasattr(case, "test_sports_registry_and_routes_use_only_fixture_subscriptions"):
            originals.addTest(case("test_sports_registry_and_routes_use_only_fixture_subscriptions"))
    with patch.object(bridge, "_DLL", dll), patch("socket.socket", side_effect=AssertionError("socket")), \
            patch("socket.getaddrinfo", side_effect=AssertionError("DNS")):
        parity = unittest.TextTestRunner(verbosity=2).run(suite)
        with patch.object(feed, "_public_game", side_effect=AssertionError("used Python cache projection")), \
                patch.object(feed, "_observe_final", side_effect=AssertionError("used Python transition")):
            regressions = unittest.TextTestRunner(verbosity=1).run(originals)
    return parity.wasSuccessful() and regressions.wasSuccessful()


if __name__ == "__main__":
    sys.exit(not main())
