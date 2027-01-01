"""Files "By meaning" on a Mac, where files.db is encrypted and Find's own index isn't."""
import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import capydb  # noqa: E402
import capyfind  # noqa: E402

VECTOR = np.array([1, 0, 0, 0], dtype=np.float32)


class EncryptedFileIndex(unittest.TestCase):
    def search(self, encrypt):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()
            data, doc = tmp / "data", tmp / "Documents" / "garden.txt"
            data.mkdir()
            doc.parent.mkdir()
            doc.write_text("rakes")
            (data / "embed_model.txt").write_text("test-model")
            with closing(sqlite3.connect(data / "files.db")) as c, c:
                c.execute("CREATE TABLE files(id INTEGER PRIMARY KEY,path TEXT)")
                c.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY,file_id INT,space TEXT,emb BLOB)")
                c.execute("INSERT INTO files VALUES(1,?)", (str(doc),))
                c.execute("INSERT INTO chunks VALUES(1,1,'text',?)", (VECTOR.tobytes(),))
            index = data / "capyfind.sqlite3"
            with closing(sqlite3.connect(index)) as c, c:
                c.execute("CREATE TABLE entries(path TEXT,path_key TEXT,root TEXT,kind TEXT)")
                c.execute("INSERT INTO entries VALUES(?,?,?,'file')",
                          (str(doc), str(doc).replace("/", "\\").casefold(), str(doc.parent)))
            with patch.object(capydb, "_keys", {}), patch.object(capydb, "_driver", None), patch.object(capydb, "_lease", None):
                try:
                    if encrypt:
                        capydb.configure(data, b"k" * 32)
                        self.assertNotEqual((data / "files.db").read_bytes()[:6], b"SQLite")
                    self.assertEqual(index.read_bytes()[:6], b"SQLite")
                    with patch("imagesearch.query_vector", return_value=None):
                        found = capyfind.scoped_semantic(
                            "garden tools", 5, index, files_db=lambda: capydb.connect(data / "files.db"),
                            file_vectors=object(), private_vectors=lambda texts: [VECTOR], model="test-model", unlocked=lambda: True)
                finally:
                    if capydb._lease:
                        capydb._lease.close()
            return [Path(r["path"]).name for r in found]

    def test_plain_index(self):
        self.assertEqual(self.search(False), ["garden.txt"])

    @unittest.skipUnless(importlib.util.find_spec("sqlcipher3") and sys.platform != "win32", "needs SQLCipher")
    def test_encrypted_index(self):
        self.assertEqual(self.search(True), ["garden.txt"])


if __name__ == "__main__":
    unittest.main()
