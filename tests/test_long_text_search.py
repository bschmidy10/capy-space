"""Snapshots, clips and files with more tokens than the search model takes still get into search by meaning."""
from contextlib import closing
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import clipstore
import embedfmt
import myrecall as mr
import shieldlocal

LIMIT = 1000  # characters the made-up model takes per text


class Model:
    """Refuses a whole request when one text is too long, as llama-server does. A text's vector counts its a's and b's."""

    def __init__(self):
        self.sent, self.bad, self.down = [], None, False

    def post(self, texts):
        self.sent.append(list(texts))
        if self.down or (self.bad and any(self.bad in t for t in texts)):
            raise ValueError("Local model returned HTTP 500.")
        if any(len(t) > LIMIT for t in texts):
            raise shieldlocal.TooLong("The text is too long for the local model.")
        return [[t.count("a") + .001, t.count("b")] for t in texts]

    def embed(self, texts):
        return embedfmt.vectors(texts, self.post)


class Vectors(unittest.TestCase):
    def test_texts_that_fit_go_in_one_request(self):
        model = Model()
        self.assertEqual(model.embed(["search_query: b", "search_query: bb"]).shape, (2, 2))
        self.assertEqual(len(model.sent), 1)

    def test_a_long_text_keeps_its_order_its_end_and_its_prefix(self):
        model = Model()
        long = "search_document: " + "z" * 3000 + "b" * 500
        got = model.embed(["a", long, "a", "b"])
        self.assertEqual(got.shape, (4, 2))
        np.testing.assert_allclose(np.linalg.norm(got, axis=1), 1, rtol=1e-5)
        self.assertGreater(got[1][1], .3)  # only its end says "b": cutting the text short would give 0
        self.assertGreater(got[0][0], .9)
        self.assertGreater(got[2][0], .5)
        self.assertGreater(got[3][1], .9)
        pieces = [t for sent in model.sent for t in sent if "z" in t]
        self.assertTrue(all(t.startswith("search_document: ") for t in pieces))

    def test_halves_lose_nothing(self):
        for body in ("one two three four", "x" * 401, "今天" * 200, " " * 300):
            left, right = embedfmt._halves("search_document: " + body)
            self.assertEqual(left + right.removeprefix("search_document: "), "search_document: " + body)
            self.assertTrue(right.removeprefix("search_document: "))

    def test_a_short_text_that_is_refused_is_an_error(self):
        with self.assertRaises(shieldlocal.TooLong):
            embedfmt.vectors(["short"], Mock(side_effect=shieldlocal.TooLong("no")))


class Worker(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(mr, "DB_PATH", root / "fixture.sqlite"))
        self.enterContext(patch.object(mr, "DATA", root))
        self.enterContext(patch.object(mr.power, "mode", return_value="ac"))
        mr.init_db()
        self.addCleanup(mr.VEC.invalidate)
        self.model = Model()

    def save(self, frames=(), clips=()):
        with closing(mr.db()) as c:
            for text in frames:
                c.execute("INSERT INTO frames(ts, app, title, path, width, height, text) VALUES (1,'Demo','Demo','x',1,1,?)", (text,))
            c.commit()
            for text in clips:
                clipstore.record(c, "text", text, None, 1, "Demo", "Demo", mr.encrypt)

    def run_worker(self, rounds):
        stop = Mock()
        stop.is_set.side_effect = [False] * rounds + [True]
        with patch.object(mr, "EMBED_WAKE", Mock()):
            mr.embed_worker({}, self.model, stop)
        return stop

    def missing(self, table):
        with closing(mr.db()) as c:
            return [r["text"] for r in c.execute(f"SELECT text FROM {table} WHERE emb IS NULL")]

    def test_items_missed_earlier_are_added_with_the_rest(self):
        self.save(["1" * 3400, *["note"] * 20], ["2" * 2900, "clip"])
        self.run_worker(3)
        self.assertEqual((self.missing("frames"), self.missing("clips")), ([], []))

    def test_a_refused_item_does_not_hold_up_the_others(self):
        self.model.bad = "BROKEN"
        self.save([*["older"] * 10, "BROKEN"], ["older clip", "BROKEN"])
        with self.assertLogs(mr.log, "WARNING") as logs:
            self.run_worker(4)
        self.assertEqual((self.missing("frames"), self.missing("clips")), (["BROKEN"], ["BROKEN"]))
        self.assertEqual(len(logs.output), 2)  # once each, not every round
        self.assertNotIn("BROKEN", "".join(logs.output))

    def test_a_failing_server_skips_nothing(self):
        self.save(["one", "two"])
        self.model.down = True
        with self.assertLogs(mr.log, "ERROR"):
            stop = self.run_worker(1)
        stop.wait.assert_called_once_with(10)
        self.model.down = False
        self.run_worker(1)
        self.assertEqual(self.missing("frames"), [])


if __name__ == "__main__":
    unittest.main()
