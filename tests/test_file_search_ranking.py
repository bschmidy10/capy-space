"""File search over the in-memory vectors: which files and passages come back, and in what order."""
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import filesearch
import fileindex


def vector(similarity):
    v = np.zeros(768, np.float32)
    v[0], v[1] = similarity, (1 - similarity ** 2) ** 0.5
    return v


class Embedder:
    def embed(self, texts):
        return np.stack([vector(1.0) for _ in texts])


class Ranking(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "files.db"
        db = self.open()
        db.executescript(fileindex.SCHEMA)
        # 200 unrelated files, then a close match, a near one, and a keyword hit with a middling meaning score
        for n in range(200):
            self.add(db, f"noise {n}.txt", f"Nothing of interest {n}. " * 8, 0.3)
        self.add(db, "lease.txt", "The apartment agreement for next year. " * 5, 0.90)
        self.add(db, "deposit.txt", "Money held by the landlord. " * 6, 0.85)
        self.add(db, "parking.txt", "Zanzibar parking permit and garage rules. " * 5, 0.78)
        db.commit()
        db.close()
        for name, value in (("DATA", Path(tmp.name)), ("files_db", self.open), ("FILEVEC", filesearch.FileVectors())):
            self.enterContext(patch.object(filesearch, name, value))

    def open(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def add(self, db, name, text, similarity):
        fid = db.execute("INSERT INTO files (path, name, ext, kind, size, mtime) VALUES (?, ?, 'txt', 'text', 1, 1)",
                         (f"/tmp/{name}", name)).lastrowid
        cid = db.execute("INSERT INTO chunks (file_id, idx, text, space, emb) VALUES (?, 1, ?, 'text', ?)",
                         (fid, text, vector(similarity).tobytes())).lastrowid
        db.execute("INSERT INTO chunks_fts (rowid, text, name) VALUES (?, ?, ?)", (cid, text, name))

    def test_passages_by_meaning_drop_far_ones(self):
        found = filesearch.files_passages(Embedder(), "apartment")
        self.assertEqual("lease.txt", found[0]["name"])
        self.assertNotIn("noise", " ".join(f["name"] for f in found))
        self.assertAlmostEqual(0.90, found[0]["similarity"], 2)

    def test_a_keyword_hit_ranks_with_its_own_meaning_score(self):
        found = filesearch.files_passages(Embedder(), "zanzibar parking")
        self.assertEqual("parking.txt", found[0]["name"])
        self.assertEqual("both", found[0]["match"])
        self.assertAlmostEqual(0.78, found[0]["similarity"], 2)

    def test_files_by_meaning_drop_far_ones(self):
        names = [f["name"] for f in filesearch.files_search(Embedder(), "apartment")["files"]]
        self.assertEqual("lease.txt", names[0])
        self.assertIn("deposit.txt", names)
        self.assertNotIn("noise", " ".join(names))


if __name__ == "__main__":
    unittest.main()
