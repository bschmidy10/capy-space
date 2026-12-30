"""Exercise storage failures, retry and authenticated merges with disposable files."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import backup


def fixture(root):
    root.mkdir()
    with closing(sqlite3.connect(root / "frames.db")) as conn:
        conn.execute("CREATE TABLE frames(id INTEGER PRIMARY KEY, ts REAL, app TEXT, title TEXT, "
                     "path TEXT, width INTEGER, height INTEGER, text TEXT, emb BLOB)")
    (root / "frames").mkdir()
    (root / "meetings").mkdir()
    return dict(DATA=root, DB_PATH=root / "frames.db", CONFIG_PATH=root / "settings.json",
                FRAMES=root / "frames", meetings_dir=root / "meetings", encrypt=bytes, decrypt=bytes)


class BackupRecovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src, self.dst = (fixture(self.root / name) for name in ("orig", "dest"))
        self.rel = "2026-01-12/1768231327123"
        with closing(sqlite3.connect(self.src["DB_PATH"])) as conn:
            conn.execute("INSERT INTO frames VALUES(1,17,'demo','fixture',?,20,20,'blue',?)", (self.rel,b"vector"))
            conn.commit()
        frame = self.src["FRAMES"] / (self.rel + ".bin")
        frame.parent.mkdir()
        frame.write_bytes(b"synthetic pixels")
        (self.src["meetings_dir"] / "123456789abc.mtg").write_bytes(b"synthetic transcript")
        self.src["CONFIG_PATH"].write_text('{"theme":"dark","llm_url":"source"}')
        self.dst["CONFIG_PATH"].write_text('{"theme":"light","llm_url":"dest"}')
        self.phrase = "fixture phrasal key"

    def wait(self):
        deadline = time.monotonic() + 12
        while backup._lock.locked() and time.monotonic() < deadline:
            time.sleep(.015)
        self.assertFalse(backup._lock.locked())
        return dict(backup.JOB)

    def create(self):
        backup.create(self.src, self.phrase, str(self.root))
        job = self.wait()
        self.assertEqual(job["state"], "done", job.get("error"))
        return Path(job["path"])

    def merge(self, archive, phrase=None):
        backup.restore(self.dst, str(archive), phrase or self.phrase, settings=True)
        return self.wait()

    def assert_pristine(self):
        with closing(sqlite3.connect(self.dst["DB_PATH"])) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0], 0)
        self.assertFalse(any(self.dst["meetings_dir"].iterdir()))
        self.assertFalse(any(p.is_file() for p in self.dst["FRAMES"].rglob("*")))
        self.assertEqual(json.loads(self.dst["CONFIG_PATH"].read_text()), {"theme":"light","llm_url":"dest"})
        self.assertFalse(list(self.dst["DATA"].glob("restore-*")))

    def test_workspace_round_trip_keeps_existing_libraries(self):
        import base64
        import chatarchive
        import backup_workspace
        root = self.src["DATA"]
        target = self.dst["DATA"]
        chatarchive.save_chat(root, "Launch", [{"role": "user", "content": "Test plan"}], bytes, lambda: None)
        (root / "projects.dat").write_bytes(base64.b64encode(b'{"projects":[{"id":"123456789abc","name":"Launch","items":[]}]}'))
        (root / "promises.dat").write_bytes(base64.b64encode(b'{"items":[]}'))
        (root / "snippets.json").write_bytes(b'{"snippets":[]}')
        (root / "recipes.bin").write_bytes(b'[]')
        (target / "recipes.bin").write_bytes(b'["keep this"]')
        from unittest.mock import patch
        with patch.object(backup_workspace, "STORES", (*backup_workspace.STORES, "promises.dat")):
            path = self.create()  # as an older version wrote it, with a store this one no longer has
        self.assertTrue(backup.JOB["verified"])
        self.assertNotIn(b"Test plan", path.read_bytes())
        self.assertEqual(self.merge(path)["state"], "done")
        self.assertEqual((target / "recipes.bin").read_bytes(), b'["keep this"]')
        self.assertEqual(json.loads(base64.b64decode((target / "projects.dat").read_bytes()))["projects"][0]["name"], "Launch")
        self.assertTrue((target / "snippets.json").is_file())
        self.assertFalse((target / "promises.dat").exists())
        self.assertEqual(len(list((target / "saved-chats").glob("*.chat"))), 1)
        self.assertEqual(self.merge(path)["added"], 0)
        self.assertNotIn("workspace_v1", self.dst["CONFIG_PATH"].read_text())
        with self.assertRaises(ValueError):
            backup_workspace.target(target, "../bad.chat")

    def test_schedule_needs_grant_and_only_repeats_after_a_day(self):
        import backup_schedule
        from unittest.mock import Mock
        grant = Mock(return_value=b"test")
        ctx = dict(self.src, grant_id=grant)
        backup_schedule.configure(ctx, True, self.phrase, self.root)
        grant.return_value = None
        backup_schedule.tick(ctx, self.root)
        self.assertFalse(list(self.root.glob("*.mrbak")))
        grant.return_value = b"test2"
        backup_schedule.tick(ctx, self.root)
        self.assertEqual(self.wait()["state"], "done")
        backup_schedule.tick(ctx, self.root)
        self.assertEqual(len(list(self.root.glob("*.mrbak"))), 1)
        self.assertFalse(backup._lock.locked())
        backup_schedule.configure(ctx, False, "", self.root)
        self.assertFalse(backup_schedule._path(ctx).exists())

    def test_truncation_wrong_password_then_valid_retry(self):
        valid = self.create()
        damaged = self.root / "incomplete.mrbak"
        damaged.write_bytes(valid.read_bytes()[:-10])
        for path,phrase in [(damaged,self.phrase), (valid,"wrong fixture key")]:
            self.assertEqual(self.merge(path,phrase)["state"], "error")
            self.assert_pristine()
        result = self.merge(valid)
        self.assertEqual((result["state"],result["added"]), ("done",2), result.get("error"))
        with closing(sqlite3.connect(self.dst["DB_PATH"])) as conn:
            self.assertEqual(conn.execute("SELECT text,emb FROM frames").fetchone(), ("blue",b"vector"))
        self.assertEqual((self.dst["FRAMES"] / (self.rel+".bin")).read_bytes(), b"synthetic pixels")
        self.assertEqual((self.dst["meetings_dir"] / "123456789abc.mtg").read_bytes(), b"synthetic transcript")
        self.assertEqual(json.loads(self.dst["CONFIG_PATH"].read_text()), {"theme":"dark","llm_url":"dest"})
        result = self.merge(valid)
        self.assertEqual((result["state"],result["added"],result["skipped"]), ("done",0,2))

    def test_damaged_header_has_a_recoverable_error(self):
        valid = self.create()
        path = self.root / "damaged-header.mrbak"
        for field, bad_value in (("counts", None), ("kdf", []), ("counts", {"meetings": -3})):
            header = backup.read_header(valid)
            header[field] = bad_value
            raw = json.dumps(header).encode()
            path.write_bytes(backup.MAGIC + len(raw).to_bytes(4, "little") + raw)
            with self.assertRaises(ValueError):
                backup.restore(self.dst, str(path), self.phrase)
            self.assertFalse(backup._lock.locked())
            self.assert_pristine()

    def test_bad_destination_releases_slot_and_two_backups_survive(self):
        bad = self.root / "ordinary-file"
        bad.touch()
        with self.assertRaises(OSError):
            backup.create(self.src,self.phrase,str(bad))
        self.assertFalse(backup._lock.locked())
        first = self.create()
        frozen = first.read_bytes()
        second = self.create()
        self.assertNotEqual(first,second)
        self.assertEqual(first.read_bytes(),frozen)

    def test_publish_conflict_keeps_existing_content_and_rolls_back(self):
        f = self.dst["FRAMES"] / (self.rel + "_t.bin")
        f.parent.mkdir()
        f.write_bytes(b"existing thumbnail")
        (self.src["FRAMES"] / (self.rel + "_t.bin")).write_bytes(b"incoming thumbnail")
        result = self.merge(self.create())
        self.assertEqual(result["state"], "error")
        self.assertEqual(f.read_bytes(), b"existing thumbnail")
        self.assertFalse((self.dst["FRAMES"] / (self.rel + ".bin")).exists())
        self.assertFalse(list(self.dst["meetings_dir"].iterdir()))
        with closing(sqlite3.connect(self.dst["DB_PATH"])) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0],0)
