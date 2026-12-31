"""Offering to save text that keeps being copied (app/clipsuggest.py)."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import clipstore  # noqa: E402
import clipsuggest  # noqa: E402

ADDRESS = "1 Main Street\nSpringfield"
DAY = 86400


class ClipSuggestTests(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.addCleanup(self.c.close)
        clipstore.initialize(self.c)

    def copy(self, text, *times, kind="text"):
        for ts in times:
            cid = clipstore.record(self.c, kind, text, b"<b>x</b>" if kind == "rich" else None, ts, "Mail", None, bytes)
            with self.c:
                clipsuggest.note(self.c, cid, ts)
        return cid

    def offer(self, snippets=(), now=3 * DAY):
        return clipsuggest.suggestion(self.c, list(snippets), now)

    def test_third_separate_copy_makes_an_offer(self):
        cid = self.copy(ADDRESS, 1000, 1010, 1020, DAY)
        self.assertIsNone(self.offer())  # three quick copies are one occasion
        self.copy(ADDRESS, 2 * DAY)
        self.assertEqual(self.offer(), {"id": cid, "text": ADDRESS, "copies": 3})
        self.assertIsNone(self.offer(now=20 * DAY))  # not lately

    def test_a_snippet_or_a_no_ends_the_offer(self):
        text = "Use {name} here please"
        cid = self.copy(text, 0, DAY, 2 * DAY)
        self.assertIsNotNone(self.offer())
        self.assertIsNone(self.offer([{"body": "Use {{name}} here please"}]))
        with self.c:
            clipsuggest.decline(self.c, cid)
        self.assertIsNone(self.offer())
        self.copy(text, 3 * DAY)
        self.assertIsNone(self.offer(now=4 * DAY))

    def test_counts_go_with_the_clip(self):
        cid = self.copy(ADDRESS, 0, DAY)
        with closing(self.c.execute("DELETE FROM clips WHERE id=?", (cid,))):
            self.assertEqual(self.c.execute("SELECT count(*) FROM clip_repeats").fetchone()[0], 0)

    def test_what_is_worth_offering(self):
        for text in ("ann@example.com", "https://example.com/book", "Thanks, talk soon!", ADDRESS):
            self.assertTrue(clipsuggest.worth_offering(text), text)
        for text in ("hunter2pass", "Tr0ub4dor&3", "short", "4111 1111 1111 1111", "password: opensesame now", "x y" * 900,
                     "12 34 56 78 90"):
            self.assertFalse(clipsuggest.worth_offering(text), text)

    def test_an_existing_database_gains_the_table(self):
        self.c.execute("DROP TRIGGER clip_repeat_delete")
        self.c.execute("DROP TABLE clip_repeats")
        self.c.commit()
        clipstore.initialize(self.c)
        self.copy(ADDRESS, 0)


if __name__ == "__main__":
    unittest.main()
