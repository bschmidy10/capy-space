"""Photo search by look (EmbeddingGemma 2): request rules on the image port, the query guard, and the re-index pass.
Synthetic only: no model server, no real files.db, no user photos."""
import base64
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import threading
from unittest.mock import patch

import numpy as np
from PIL import Image

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import imagesearch
import shieldlocal

MARKER = "<__media_AbCdEf0123456789__>"


def jpeg_b64(color=(200, 30, 30)):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


def body(items):
    return shieldlocal._body(shieldlocal.VISION, json.dumps({"input": items}).encode())


class VisionPortRules(unittest.TestCase):
    def test_words_and_one_image_per_item_pass_through_unchanged(self):
        img = {"prompt_string": MARKER, "multimodal_data": [jpeg_b64()]}
        self.assertEqual(body(["task: search result | query: a dog", img]), {"input": ["task: search result | query: a dog", img]})

    def test_rejects_anything_else(self):
        good = jpeg_b64()
        bad_items = [
            {"prompt_string": "<__media__>", "multimodal_data": [good]},             # not the server's marker shape
            {"prompt_string": MARKER + " and text", "multimodal_data": [good]},      # text riding along with the image
            {"prompt_string": MARKER, "multimodal_data": [good, good]},              # two images in one item
            {"prompt_string": MARKER, "multimodal_data": [base64.b64encode(b"MZ\x90\x00" * 8).decode()]},  # not an image
            {"prompt_string": MARKER, "multimodal_data": [good], "extra": 1},        # unknown fields
            {"prompt_string": MARKER, "multimodal_data": ["not base64!"]},
            42,
        ]
        for item in bad_items:
            with self.subTest(item=str(item)[:60]), self.assertRaises(ValueError):
                body([item])
        with self.assertRaises(ValueError):
            body(["x"] * 65)
        with self.assertRaises(ValueError):
            body([])

    def test_props_only_readable_on_the_image_port(self):
        import urllib.request
        for port in (shieldlocal.EMBED, shieldlocal.CHAT):
            req = urllib.request.Request(f"http://127.0.0.1:{port}/props", method="GET")
            with self.subTest(port=port), self.assertRaises(PermissionError):
                with shieldlocal.open_model(req, timeout=1):
                    pass


class QueryGuard(unittest.TestCase):
    def test_no_photo_query_unless_photos_were_indexed_with_embeddinggemma_2(self):
        fake = type("V", (), {"queries": lambda self, t: np.ones((len(t), 768), np.float32)})()
        with patch.object(imagesearch, "vision", return_value=fake):
            with patch.object(imagesearch, "indexed_with", return_value=""):
                self.assertIsNone(imagesearch.query_vector("a dog"))   # nomic-vision vectors: words can't be compared
            with patch.object(imagesearch, "indexed_with", return_value=imagesearch.NAME):
                self.assertEqual(imagesearch.query_vector("a dog").shape, (768,))
        with patch.object(imagesearch, "vision", return_value=None):
            self.assertIsNone(imagesearch.query_vector("a dog"))


class Reindex(unittest.TestCase):
    def test_model_change_replaces_every_photo_vector_once(self):
        import fileindex
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            photos = []
            for i, color in enumerate([(255, 0, 0), (0, 255, 0)]):
                p = d / f"p{i}.jpg"
                Image.new("RGB", (40, 40), color).save(p)
                photos.append(p)
            c = sqlite3.connect(d / "files.db")
            c.row_factory = sqlite3.Row
            c.executescript("CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT, name TEXT, kind TEXT);"
                            "CREATE TABLE chunks(id INTEGER PRIMARY KEY, file_id INTEGER, idx INTEGER, space TEXT, text TEXT, emb BLOB);")
            for i, p in enumerate(photos, 1):
                c.execute("INSERT INTO files VALUES (?,?,?,'image')", (i, str(p), p.name))
                c.execute("INSERT INTO chunks(file_id, idx, space, text, emb) VALUES (?,-1,'image',?,?)",
                          (i, p.name, np.zeros(768, np.float32).tobytes()))  # old nomic-vision rows
            c.execute("INSERT INTO files VALUES (3, ?, 'gone.jpg', 'image')", (str(d / "gone.jpg"),))  # unreadable now
            c.commit()

            class Fake:
                name = imagesearch.NAME
                calls = 0
                def embed(self, imgs):
                    Fake.calls += 1
                    return np.ones((len(imgs), 768), np.float32) / np.sqrt(768)

            mark = d / "image_model.txt"
            with patch.object(imagesearch, "MARK", mark), patch.object(fileindex, "wait_for_power"), \
                    patch.object(fileindex, "write_status"):
                made = fileindex.refresh_image_vectors(c, {}, Fake(), threading.Event())
                again = fileindex.refresh_image_vectors(c, {}, Fake(), threading.Event())
            self.assertEqual(mark.read_text(), imagesearch.NAME)
            rows = c.execute("SELECT file_id, emb FROM chunks WHERE space='image' ORDER BY file_id").fetchall()
            self.assertEqual([r["file_id"] for r in rows], [1, 2, 3])
            self.assertTrue(all(np.frombuffer(r["emb"], np.float32).any() for r in rows[:2]))  # new vectors, not the old zeros
            self.assertIsNone(rows[2]["emb"])  # unreadable file: placeholder, not retried forever
            self.assertEqual((made, again, Fake.calls), (2, 0, 1))  # the unreadable photo gets a placeholder, not a vector
            c.close()


if __name__ == "__main__":
    unittest.main()
