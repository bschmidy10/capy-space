"""macOS: after a full walk, a pass looks only at the folders FSEvents named. These check that such a pass finds the
same files a full walk would (new, changed, deleted, copied-in trees, code projects, bundles), and that the event
watcher reports folders. All on a temporary folder; embeddings are faked."""
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import numpy as np  # noqa: E402

import fileindex  # noqa: E402
import power  # noqa: E402


class ChangedFolders(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.tmp / "docs"
        self.root.mkdir()
        dbfile = self.tmp / "files.db"
        opened = []

        def connect():
            c = sqlite3.connect(dbfile, check_same_thread=False)
            c.row_factory = sqlite3.Row
            opened.append(c)
            return c
        self.addCleanup(lambda: [c.close() for c in opened])
        self.enterContext(patch.object(fileindex, "files_db", connect))
        self.enterContext(patch.object(fileindex, "STATUS", self.tmp / "status.json"))
        self.enterContext(patch.object(power, "mode", return_value="full"))
        self.enterContext(patch.object(fileindex, "embed_texts",
                                       side_effect=lambda cfg, texts: [np.zeros(2, dtype=np.float32) for _ in texts]))
        fileindex.init_files_db()
        self.c = connect()
        self.cfg = {"files_roots": [str(self.root)]}
        self.write("a.txt", "b/c.txt", "proj/.git/HEAD", "proj/README.md", "proj/src/x.ts")
        fileindex.run_once(self.c, self.cfg, None, threading.Event())

    def write(self, *rels, text="hello there"):
        for rel in rels:
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)

    def indexed(self):
        return sorted(os.path.relpath(r[0], self.root) for r in self.c.execute("SELECT path FROM files"))

    def walked(self):
        return sorted(os.path.relpath(p, self.root) for p, _, _ in fileindex.scan([str(self.root)], 200))

    def changed(self, *rels):
        folders = [str(self.root / r) if r else str(self.root) for r in rels]
        return fileindex.run_changed(self.c, self.cfg, None, threading.Event(), folders)

    def test_new_and_deleted_files(self):
        self.write("b/new.txt")
        (self.root / "a.txt").unlink()
        self.assertEqual((1, 1), self.changed("", "b"))
        self.assertEqual(self.walked(), self.indexed())

    def test_a_copied_in_tree_is_indexed_whole(self):
        self.write("trip/day1/notes.txt", "trip/day2/notes.txt", "trip/app.app/Contents/x.txt")
        self.changed("")  # FSEvents may name only the parent of a tree moved in
        self.assertEqual(self.walked(), self.indexed())
        self.assertIn(os.path.join("trip", "day2", "notes.txt"), self.indexed())

    def test_a_deleted_folder_takes_its_files(self):
        for p in sorted((self.root / "b").rglob("*"), reverse=True):
            p.unlink()
        (self.root / "b").rmdir()
        self.changed("", "b")
        self.assertEqual(self.walked(), self.indexed())

    def test_code_projects_keep_only_documents(self):
        self.write("proj/src/y.ts", "proj/docs/guide.md", "proj/dist/out.md")
        self.changed("proj/src", "proj/docs", "proj/dist", "proj")
        self.assertEqual(self.walked(), self.indexed())
        self.assertIn(os.path.join("proj", "docs", "guide.md"), self.indexed())

    def test_changes_outside_the_roots_or_in_hidden_folders_are_ignored(self):
        self.write(".hidden/z.txt")
        self.assertEqual((0, 0), self.changed(".hidden"))
        self.assertEqual((0, 0), fileindex.run_changed(self.c, self.cfg, None, threading.Event(), [str(self.tmp)]))

    def test_a_modified_file_is_reindexed(self):
        p = self.root / "b" / "c.txt"
        p.write_text("changed words here")
        later = p.stat().st_mtime + 100
        os.utime(p, (later, later))
        self.assertEqual((1, 0), self.changed("b"))


class PassChoice(unittest.TestCase):
    """First pass walks everything; later passes only read the watcher; dropped events or an unfinished pass walk."""

    def run_loop(self, reads, completes):
        calls = []
        reads = list(reads)
        stop = threading.Event()

        class FakeWatch:
            roots = None

            def read(self):
                if not reads:
                    stop.set()
                    return set()
                return reads.pop(0)

            def close(self):
                calls.append("close")
        complete = list(completes)

        def full(c, cfg, vision, stop_):
            calls.append("walk")
            fileindex._PASS_COMPLETE[0] = complete.pop(0) if complete else True
            return 0, 0

        def partial(c, cfg, vision, stop_, folders):
            calls.append(("changed", tuple(sorted(folders))))
            fileindex._PASS_COMPLETE[0] = True
            return 0, 0
        watch = FakeWatch()
        cfg = {"files_roots": ["/r"], "files_rescan_minutes": 0, "files_captions": False, "embed_port": 1}

        def start(roots):
            watch.roots = roots
            return watch
        with patch.object(fileindex, "run_once", full), patch.object(fileindex, "run_changed", partial), \
                patch.object(fileindex, "_start_watch", start), patch.object(fileindex.mr, "_port_open", return_value=True), \
                patch.object(fileindex, "wait_for_power", return_value=True), \
                patch("imagesearch.vision", return_value=None), \
                patch.object(fileindex, "VisionEmbedder", side_effect=RuntimeError), \
                patch.object(fileindex, "STATUS", Path(tempfile.mkdtemp()) / "s.json"):
            fileindex._scan_loop(None, cfg, stop, False, None)
        return calls

    def test_walks_once_then_follows_events(self):
        calls = self.run_loop([{"/r/a"}, set(), {"/r/b"}, set(), set()], [True])
        self.assertEqual(calls[0], "walk")
        self.assertEqual(calls[1], ("changed", ("/r/a",)))
        self.assertEqual(calls[2], ("changed", ("/r/b",)))  # a pass with no changes does nothing at all
        self.assertEqual(calls[-1], "close")

    def test_dropped_events_or_an_unfinished_walk_walk_again(self):
        # 1: a walk that doesn't finish. 2: so walk again. 3: events were dropped (None), so walk again.
        calls = self.run_loop([set(), None], [False, True, True])
        self.assertEqual(["walk", "walk", "walk", "close"], calls)


@unittest.skipUnless(sys.platform == "darwin", "FSEvents is macOS only")
class LiveWatch(unittest.TestCase):
    def test_reports_the_folder_of_a_new_file_and_ignores_hidden_ones(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (root / "sub").mkdir()
        (root / ".git").mkdir()
        watch = fileindex.ChangeWatch([str(root)])
        self.addCleanup(watch.close)
        time.sleep(0.5)
        (root / "sub" / "n.txt").write_text("x")
        (root / ".git" / "index").write_text("x")
        folders = set()
        for _ in range(40):
            time.sleep(0.25)
            got = watch.read()
            self.assertIsNotNone(got)
            folders |= got
            if str(root / "sub") in folders:
                break
        self.assertIn(str(root / "sub"), folders)
        self.assertFalse(any(".git" in f for f in folders))


if __name__ == "__main__":
    unittest.main()
