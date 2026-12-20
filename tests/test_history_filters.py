"""Screen history search and browsing narrowed by app, website and date range, on a disposable database."""
from contextlib import closing
import os
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import urlparse
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import getroutes
import history
import workspaces

DAY = 86400.0
START = 1_765_000_000.0


class HistoryFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        profile = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="capy-filter-env-"))
        cls.enterClassContext(patch.dict(os.environ, MYRECALL_ROOT=profile, LOCALAPPDATA=profile,
                                         APPDATA=profile, USERPROFILE=profile))
        import myrecall
        cls.mr = myrecall

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="capy-filter-db-")))
        self.enterContext(patch.object(self.mr, "DB_PATH", root / "fixture.db"))
        self.enterContext(patch.object(self.mr, "VEC", self.mr.VectorCache()))
        self.enterContext(patch.object(history, "_installed", return_value=None))
        self.enterContext(patch.object(self.mr.clipstore, "initialize"))
        self.mr.init_db()
        self.db = self.enterContext(closing(self.mr.db()))
        self.db.executemany("INSERT INTO frames(id,ts,app,title,path,text,site) VALUES(?,?,?,?,?,?,?)", [
            (1, START, "Safari", "Pull request", "a", "invoice total for the canoe order", "github.com"),
            (2, START + DAY, "Safari", "Docs", "b", "invoice reference for the canoe", "docs.github.com"),
            (3, START + 2 * DAY, "Google Chrome", "Mail", "c", "invoice from the canoe shop", "mail.google.com"),
            (4, START + 3 * DAY, "Notes", "Canoe", "d", "invoice draft about the canoe", None),
            (5, START + 4 * DAY, "Safari", "Not github", "e", "invoice canoe", "notgithub.com"),
        ])
        self.db.commit()
        self.embedder = Mock(cfg={})

    def search(self, **narrow):
        return [r["id"] for r in self.mr.search(self.db, self.embedder, "invoice canoe", **narrow)]

    def test_upgrade_adds_the_website_column_once(self):
        columns = [row[1] for row in self.db.execute("PRAGMA table_info(frames)")]
        self.assertEqual(columns.count("site"), 1)
        self.mr.init_db()
        self.assertEqual([row[1] for row in self.db.execute("PRAGMA table_info(frames)")].count("site"), 1)

    def test_website_suggestions_require_unlock_and_a_history_connection(self):
        path = "/api/history/sites"
        self.assertTrue(self.mr.LOCKED_PATHS.match(path))
        self.assertTrue(history.private_get(path))
        handler = Mock()
        handler._json = lambda body: body
        with patch("getroutes.time.time", return_value=START + 91 * DAY):
            sites = getroutes.get(handler, self.db, urlparse(path), {}, Mock(), self.mr)
        self.assertEqual(sites, ["notgithub.com", "mail.google.com", "docs.github.com"])

    def test_search_narrows_by_app_website_and_dates(self):
        self.assertEqual(sorted(self.search()), [1, 2, 3, 4, 5])
        self.assertEqual(sorted(self.search(app="safari")), [1, 2, 5])
        # A website includes its subdomains, never a look-alike name.
        self.assertEqual(sorted(self.search(site="github.com")), [1, 2])
        self.assertEqual(self.search(site="docs.github.com"), [2])
        self.assertEqual(sorted(self.search(since=START + DAY, until=START + 3 * DAY)), [2, 3])
        self.assertEqual(self.search(app="Safari", site="github.com", since=START + 0.5 * DAY), [2])
        self.assertEqual(self.search(app="Preview"), [])

    def test_browsing_with_a_filter_is_newest_first_and_pages(self):
        rows = history.filtered(self.db, START + 10 * DAY, site="github.com")
        self.assertEqual([r["id"] for r in rows], [2, 1])
        rows = history.filtered(self.db, START + 10 * DAY, app="SAFARI", until=START + 4 * DAY, limit=1)
        self.assertEqual([r["id"] for r in rows], [2])
        rows = history.filtered(self.db, rows[-1]["ts"], app="Safari", until=START + 4 * DAY)
        self.assertEqual([r["id"] for r in rows], [1])

    def test_meaning_matches_obey_the_filter(self):
        np = self.mr.np
        unit = np.zeros(4, dtype=np.float32)
        unit[0] = 1
        self.db.executemany("UPDATE frames SET emb=? WHERE id=?", [(unit.tobytes(), i) for i in range(1, 6)])
        self.db.commit()
        self.embedder.embed.return_value = [unit]
        with patch.object(self.mr, "_fts_query", return_value=None):
            self.assertEqual(sorted(self.search()), [1, 2, 3, 4, 5])
            self.assertEqual(sorted(self.search(site="google.com")), [3])
            self.assertEqual(sorted(self.search(app="safari", until=START + 2 * DAY)), [1, 2])

    def test_query_string_filter(self):
        parse = lambda **q: getroutes.history_filter({k: [str(v)] for k, v in q.items()}, now=START)
        self.assertEqual(parse(), {"since": None, "until": None, "app": None, "site": None})
        self.assertEqual(parse(app=" Safari ", site="https://www.GitHub.com/pulls", days=7),
                         {"since": START - 7 * DAY, "until": None, "app": "Safari", "site": "github.com"})
        self.assertEqual(parse(days=7, since=START, until=START + DAY)["since"], START)
        for bad in ({"site": "not a site"}, {"days": 3}, {"since": "nan"}, {"since": START, "until": START},
                    {"until": "-1"}):
            with self.assertRaises(ValueError, msg=bad):
                parse(**bad)

    def test_website_names(self):
        for raw, key in (("GitHub.com", "github.com"), ("www.example.co.uk.", "example.co.uk"),
                         ("http://user@www.example.com:8080/a?b#c", "example.com"), ("localhost", "localhost"),
                         ("ex ample.com", None), ("%.com", None), ("[::1]", None), ("", None), (None, None)):
            self.assertEqual(history.site_key(raw), key, raw)

    def test_capture_records_the_website_of_a_browser_window(self):
        cfg = {"exclude_processes": [], "exclude_title_keywords": [], "exclude_sites": [], "exclude_private": False}
        fg = {"hwnd": 7, "app": "Safari", "title": "Docs"}
        seen = {"browser": True, "private": False, "url": "https://www.github.com/x", "host": "www.github.com"}
        with patch("browser.inspect", return_value=seen):
            self.assertIsNone(self.mr.excluded(cfg, fg, capture=True))
        self.assertEqual(fg["site"], "github.com")
        fg = {"hwnd": 8, "app": "Notes", "title": "List"}
        with patch("browser.inspect", return_value={"browser": False, "private": False, "url": None, "host": None}):
            self.assertIsNone(self.mr.excluded(cfg, fg, capture=True))
        self.assertIsNone(fg["site"])

    def test_saved_filters_keep_website_and_dates(self):
        check = workspaces._filter
        self.assertEqual(check("history", {"app": "Fixture", "days": 7}), {"app": "Fixture", "days": 7})
        self.assertEqual(check("history", {"app": "", "site": "WWW.GitHub.com", "days": 7,
                                           "from": "2026-12-01", "to": "2026-12-05"}),
                         {"app": "", "days": 0, "site": "github.com", "from": "2026-12-01", "to": "2026-12-05"})
        for bad in ({"site": "bad site"}, {"from": "2026-02-30"}, {"from": "2026-12-05", "to": "2026-12-01"},
                    {"to": "12/05/2026"}):
            with self.assertRaises(ValueError, msg=bad):
                check("history", {"app": "", "days": 0, **bad})


if __name__ == "__main__":
    unittest.main()
