"""Exercise the production jobs against an explicit build DLL, with disposable databases."""
from contextlib import closing
from pathlib import Path
import sqlite3
import struct
import sys
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / "app"), str(REPO / "tests")]
import backup
import nativestorage
import test_backup_recovery as regression


class NativeJobs(regression.BackupRecovery):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(nativestorage, "_installed", return_value=DLL))
        self.assertIsNotNone(nativestorage.archive_api())
        self.enterContext(patch.object(backup, "Gcm", side_effect=AssertionError("unexpected Python archive path")))

    def test_revoked_grant_aborts_create_and_releases_job_slot(self):
        entered, resume = threading.Event(), threading.Event()
        grant = [b"fixture-session"]
        self.src["grant_id"] = lambda: grant[0]

        def slow_decrypt(blob):
            entered.set()
            if not resume.wait(5):
                raise AssertionError("fixture timeout")
            return blob

        self.src["decrypt"] = slow_decrypt
        backup.create(self.src, self.phrase, str(self.root))
        try:
            self.assertTrue(entered.wait(5))
            with self.assertRaisesRegex(ValueError, "already running"):
                backup.create(self.src, self.phrase, str(self.root))
            grant[0] = b"new-unlock"
        finally:
            resume.set()
        self.assertIn("expired", self.wait().get("error", ""))
        self.assertFalse(list(self.root.glob("*.partial")))
        self.assertFalse(list(self.root.glob("*.mrbak")))
        self.create()

    def test_path_policy_rechecked_before_final_rename(self):
        allowed = [True]
        actual_sync = backup.os.fsync

        def path_check(selected):
            self.assertEqual(Path(selected), self.root)
            if not allowed[0]:
                raise PermissionError("fixture path policy changed")

        def revoke_after_flush(fd):
            actual_sync(fd)
            allowed[0] = False

        self.src["check_path"] = path_check
        with patch.object(backup.os, "fsync", side_effect=revoke_after_flush):
            backup.create(self.src, self.phrase, str(self.root))
            self.assertIn("policy changed", self.wait()["error"])
        self.assertFalse(list(self.root.glob("*.partial")))
        self.assertFalse(list(self.root.glob("*.mrbak")))

    def test_cancellation_during_staging_never_publishes(self):
        path = self.create()
        cancelled = threading.Event()
        self.dst["cancelled"] = cancelled.is_set

        def cancel_on_first_blob(data):
            cancelled.set()
            return bytes(data)

        self.dst["encrypt"] = cancel_on_first_blob
        self.assertIn("cancelled", self.merge(path)["error"])
        self.assert_pristine()

    def test_worker_start_failure_and_partial_dll_do_not_silently_fall_back(self):
        from types import SimpleNamespace
        with patch.object(backup.threading.Thread, "start", side_effect=RuntimeError("fixture spawn failure")):
            with self.assertRaisesRegex(RuntimeError, "spawn failure"):
                backup.create(self.src, self.phrase, str(self.root))
        self.assertFalse(backup._lock.locked())
        class Release:
            dll = SimpleNamespace()
        self.assertIsNone(nativestorage._archive_api(Release()))
        Release.dll.capy_archive_next_v1 = object()
        with self.assertRaises(AttributeError):
            nativestorage._archive_api(Release())

    def test_revocation_after_settings_replace_rolls_back_files_database_and_settings(self):
        path = self.create()
        token = [b"fixture-grant"]
        self.dst["grant_id"] = lambda: token[0]
        actual_write = backup._write_config

        def revoke_after_write(target, content):
            actual_write(target, content)
            token[0] = None

        with patch.object(backup, "_write_config", side_effect=revoke_after_write):
            result = self.merge(path)
        self.assertIn("expired", result.get("error", ""))
        self.assert_pristine()
        with self.assertRaises(PermissionError):
            self.merge(path)
        token[0] = b"fresh-grant"
        self.assertEqual(self.merge(path)["added"], 2)

    def test_oversized_sealed_declaration_cannot_publish_prior_records(self):
        path = self.create()
        raw = bytearray(path.read_bytes())
        header_end = 12 + struct.unpack_from("<I", raw, 8)[0]
        offset = header_end
        for _ in range(4):  # password check, settings, frame, meeting
            offset += 4 + struct.unpack_from("<I", raw, offset)[0]
        struct.pack_into("<I", raw, offset, 0xffffffff)
        path.write_bytes(raw)
        result = self.merge(path)
        self.assertEqual(result["state"], "error")
        self.assert_pristine()

    def test_native_reader_validates_original_header_bytes(self):
        path = self.create()
        raw = path.read_bytes()
        length = int.from_bytes(raw[8:12], "little")
        header = raw[12:12 + length]
        self.assertTrue(header.startswith(b"{"))
        duplicate = b'{"v":1,' + header[1:]
        path.write_bytes(raw[:8] + len(duplicate).to_bytes(4, "little") + duplicate + raw[12 + length:])
        # The advisory listing can still decode JSON. The native restore rejects duplicate fields.
        self.assertEqual(backup.read_header(path)["v"], 1)
        self.assertEqual(self.merge(path)["state"], "error")
        self.assert_pristine()

    def test_traversal_source_refused_before_decryption(self):
        with closing(sqlite3.connect(self.src["DB_PATH"])) as db:
            db.execute("UPDATE frames SET path='../outside'")
            db.commit()
        self.src["decrypt"] = lambda _: self.fail("unsafe source was opened")
        backup.create(self.src, self.phrase, str(self.root))
        self.assertIn("path", self.wait()["error"])
        self.assertFalse(list(self.root.glob("*.partial")))
        self.assertFalse(list(self.root.glob("*.mrbak")))

    def test_python_archive_restored_by_native_job(self):
        # The old writer and new reader must agree at the application's entry point.
        with patch.object(nativestorage, "archive_api", return_value=None):
            with patch.object(backup, "Gcm", PYTHON_GCM):
                path = self.create()
        result = self.merge(path)
        self.assertEqual((result["state"], result["added"]), ("done", 2), result)
        self.assertEqual((self.dst["FRAMES"] / (self.rel + ".bin")).read_bytes(), b"synthetic pixels")

    def test_native_archive_restored_by_legacy_job(self):
        path = self.create()
        with patch.object(nativestorage, "archive_api", return_value=None):
            with patch.object(backup, "Gcm", PYTHON_GCM):
                result = self.merge(path)
        self.assertEqual((result["state"], result["added"]), ("done", 2), result)
        self.assertEqual((self.dst["meetings_dir"] / "123456789abc.mtg").read_bytes(), b"synthetic transcript")



if __name__ == "__main__":
    path = Path(sys.argv.pop(1))
    if not path.is_absolute() or path.name.lower() != "capy_storage.dll":
        raise ValueError("Provide the absolute build output path")
    DLL = nativestorage._Storage(path)
    PYTHON_GCM = backup.Gcm
    unittest.main()

