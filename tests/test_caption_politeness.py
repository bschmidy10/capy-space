"""Background photo descriptions run the chat model flat out on the GPU, so they wait until the user is away, stop
when they come back, stay within a daily budget, and don't keep the chat model loaded as if it were in use."""
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import fileindex  # noqa: E402
import myrecall as mr  # noqa: E402
import power  # noqa: E402


class CaptionPoliteness(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(fileindex, "STATUS", self.root / "status.json"))
        self.enterContext(patch.object(fileindex, "CAPTION_BUDGET", self.root / "budget.json"))
        self.enterContext(patch.object(power, "mode", return_value="full"))
        self.enterContext(patch.object(fileindex.shieldpolicy, "require_local_path", return_value=None))
        self.enterContext(patch.object(fileindex, "embed_texts", side_effect=lambda cfg, t: [np.zeros(2, dtype=np.float32) for _ in t]))
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.db.row_factory = sqlite3.Row
        self.db.executescript("CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT, name TEXT, kind TEXT, mtime REAL);"
                              "CREATE TABLE chunks(id INTEGER PRIMARY KEY, file_id INT, idx INT, space TEXT, text TEXT, emb BLOB);"
                              "CREATE TABLE chunks_fts(rowid INTEGER PRIMARY KEY, text TEXT, name TEXT);")
        for i in range(5):
            p = self.root / f"p{i}.png"
            Image.new("RGB", (8, 8)).save(p)
            self.db.execute("INSERT INTO files(path, name, kind, mtime) VALUES (?,?, 'image', ?)", (str(p), p.name, i))
        self.cfg = {"llm_model": "m", "llm_url": "http://127.0.0.1:1/v1", "files_roots": [str(self.root)]}
        self.calls = 0

        def answer(req, timeout):
            self.calls += 1
            import io, json
            body = io.BytesIO(json.dumps({"choices": [{"message": {"content": "a photo"}}]}).encode())
            body.__enter__ = lambda *a: body
            body.__exit__ = lambda *a: None
            return body
        self.enterContext(patch.object(fileindex.shieldlocal, "open_model", side_effect=answer))
        self.enterContext(patch.object(mr, "ensure_llm", side_effect=lambda cfg: mr._llm_last.__setitem__(0, 999.0)))

    def captioned(self):
        return self.db.execute("SELECT COUNT(*) FROM chunks WHERE idx=-2").fetchone()[0]

    def test_waits_while_the_user_is_active(self):
        with patch.object(mr, "idle_seconds", return_value=30):
            self.assertEqual(0, fileindex.caption_images(self.db, self.cfg, stop=_never()))
        self.assertEqual(0, self.calls)

    def test_runs_when_away_and_stops_when_they_return(self):
        idle = iter([900, 900, 900, 5, 5, 5])
        with patch.object(mr, "idle_seconds", side_effect=lambda: next(idle)):
            done = fileindex.caption_images(self.db, self.cfg, stop=_never())
        self.assertEqual(2, done)
        self.assertEqual(2, self.captioned())

    def test_daily_budget(self):
        cfg = dict(self.cfg, files_captions_per_day=3)
        with patch.object(mr, "idle_seconds", return_value=900):
            self.assertEqual(3, fileindex.caption_images(self.db, cfg, stop=_never()))
            self.assertEqual(0, fileindex.caption_images(self.db, cfg, stop=_never()))
        self.assertEqual(3, fileindex._caption_budget_left(cfg, today="2000-01-01"))  # a new day, a new budget

    def test_background_work_does_not_count_as_using_the_model(self):
        mr._llm_last[0] = 100.0
        with patch.object(mr, "idle_seconds", return_value=900):
            fileindex.caption_images(self.db, self.cfg, stop=_never())
        self.assertEqual(100.0, mr._llm_last[0])

    def test_a_question_during_the_pass_keeps_its_time(self):
        mr._llm_last[0] = 100.0
        original = fileindex._caption_rows

        def with_question(*a):
            mr._llm_last[0] = 5000.0
            return original(*a)
        with patch.object(mr, "idle_seconds", return_value=900), patch.object(fileindex, "_caption_rows", with_question):
            fileindex.caption_images(self.db, self.cfg, stop=_never())
        self.assertEqual(5000.0, mr._llm_last[0])


def _never():
    import threading
    return threading.Event()


if __name__ == "__main__":
    unittest.main()
