"""Memory guardrails: autorelease pools around Cocoa calls, model servers left behind by an earlier run, the
service's own memory guard, the file-vector cache, the chat model's idle unload, and the file indexer pausing
instead of failing file after file. Native calls are faked, so this runs on any OS."""
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import enginereaper  # noqa: E402
import macpool  # noqa: E402
import memguard  # noqa: E402

MB = 1024 * 1024
BUNDLE = "/Applications/Capy Space.app/Contents/Resources/capy/bin/llama-server"


class AutoreleasePools(unittest.TestCase):
    def test_pooled_returns_the_value_and_keeps_the_name(self):
        @macpool.pooled
        def grab(x, *, y=1):
            return x + y
        self.assertEqual(3, grab(2))
        self.assertEqual("grab", grab.__name__)

    def test_pooled_wraps_each_call_in_a_pool(self):
        entered = []

        class FakeObjc:
            @staticmethod
            def autorelease_pool():
                import contextlib
                return contextlib.nullcontext(entered.append(1))
        with patch.object(macpool, "_module", return_value=FakeObjc):
            macpool.pooled(lambda: None)()
            with macpool.pool():
                pass
        self.assertEqual(2, len(entered))

    def test_every_cocoa_entry_point_is_pooled(self):
        """The screen history loop, the file indexer and the clipboard watcher run for days on threads that never
        drain an autorelease pool: each of these must drain its own."""
        wanted = {
            "platform_macos.py": ["def _shareable", "def grab(", "def grab_window", "def idle_seconds",
                                  "def foreground_window", "def window_text(pid", "def lines(", "def _login_session",
                                  "def context_window_matches", "def accessibility_trusted"],
            "clipboard_mac.py": ["def sequence", "def _idle_seconds", "def _update", "def restore_entry_with_sequence"],
            "calls_mac.py": ["def running_apps", "def mic_users"],
            "speech_mac.py": ["def transcribe"],
            "activecontext_mac.py": ["def capture(", "def verify("],
        }
        for name, defs in wanted.items():
            lines = (APP / name).read_text(encoding="utf-8").splitlines()
            for d in defs:
                at = next(i for i, line in enumerate(lines) if line.strip().startswith(d))
                self.assertEqual("@pooled", lines[at - 1].strip(), f"{name}: {d} is not @pooled")
        self.assertIn("macpool.pool()", (APP / "fileindex.py").read_text(encoding="utf-8"))


class LeftoverEngines(unittest.TestCase):
    def info(self, **kw):
        base = {"pid": 4242, "ppid": 1, "uid": 501,
                "command": f"{BUNDLE} -m /Users/me/models/capy-chat.gguf --host 127.0.0.1 --port 18181"}
        return {**base, **kw}

    def test_an_orphaned_capy_llama_server_is_stale(self):
        self.assertTrue(enginereaper.is_stale_capy_engine(self.info(), uid=501))

    def test_path_with_spaces_is_parsed(self):
        self.assertEqual(BUNDLE, enginereaper._program(self.info()["command"]))

    def test_one_with_a_living_parent_is_left_alone(self):
        self.assertFalse(enginereaper.is_stale_capy_engine(self.info(ppid=777), uid=501))

    def test_someone_elses_or_another_program_is_left_alone(self):
        self.assertFalse(enginereaper.is_stale_capy_engine(self.info(uid=502), uid=501))
        self.assertFalse(enginereaper.is_stale_capy_engine(
            self.info(command="/opt/homebrew/bin/llama-server -m x.gguf --port 18181"), uid=501))
        self.assertFalse(enginereaper.is_stale_capy_engine(
            self.info(command="/Applications/Capy Space.app/Contents/MacOS/Capy Space --flag"), uid=501))
        self.assertFalse(enginereaper.is_stale_capy_engine(None, uid=501))

    def test_this_installs_bin_dir_counts(self):
        info = self.info(command="/home/me/dev/bin/llama-server -m x.gguf --port 18190")
        self.assertTrue(enginereaper.is_stale_capy_engine(info, uid=501, bin_dir="/home/me/dev/bin"))

    def test_reap_stops_only_stale_engines(self):
        me = enginereaper._my_uid()
        infos = {11: self.info(pid=11, uid=me), 12: self.info(pid=12, ppid=99, uid=me)}
        stopped = []
        with patch.object(enginereaper.sys, "platform", "darwin"), \
                patch.object(enginereaper, "listeners", side_effect=lambda port: [11] if port == 18181 else [12]), \
                patch.object(enginereaper, "describe", side_effect=lambda pid: infos[pid]), \
                patch.object(enginereaper, "stop", side_effect=lambda pid: stopped.append(pid) or True):
            out = enginereaper.reap([18181, 18190])
        self.assertEqual([11], stopped)
        self.assertEqual(18181, out[0]["port"])

    def test_listeners_parses_lsof(self):
        fake = type("R", (), {"stdout": "p85363\nf12\nn127.0.0.1:18190\np86582\n"})()
        with patch.object(enginereaper, "_lsof", return_value="/usr/sbin/lsof"):
            self.assertEqual([85363, 86582], enginereaper.listeners(18190, run=lambda *a, **k: fake))

    def test_describe_parses_ps(self):
        fake = type("R", (), {"stdout": f"    1   501 {BUNDLE} -m model.gguf --port 18181\n"})()
        info = enginereaper.describe(86582, run=lambda *a, **k: fake)
        self.assertEqual((1, 501), (info["ppid"], info["uid"]))
        self.assertTrue(info["command"].startswith(BUNDLE))


class MemoryGuard(unittest.TestCase):
    def guard(self, readings, *, supervised=True, limit_mb=1000):
        exits = []
        values = iter(readings)
        g = memguard.Guard({"memory_limit_mb": limit_mb}, supervised=supervised,
                           request_exit=lambda: exits.append(1), measure=lambda: next(values) * MB)
        return g, exits

    def test_limits_default_to_a_quarter_of_memory_within_bounds(self):
        with patch.object(memguard, "total_memory", return_value=16 * 1024 * MB):
            self.assertEqual(4096 * MB, memguard.limits({})[1])
        with patch.object(memguard, "total_memory", return_value=8 * 1024 * MB):
            self.assertEqual(3072 * MB, memguard.limits({})[1])
        with patch.object(memguard, "total_memory", return_value=128 * 1024 * MB):
            self.assertEqual(8192 * MB, memguard.limits({})[1])
        self.assertEqual(1500 * MB, memguard.limits({"memory_limit_mb": 1500})[1])

    def test_normal_use_is_left_alone(self):
        g, exits = self.guard([300, 400, 500])
        self.assertEqual(["ok"] * 3, [g.check() for _ in range(3)])
        self.assertEqual([], exits)

    def test_high_use_drops_caches(self):
        dropped = []
        memguard.on_pressure(lambda: dropped.append(1))
        try:
            g, exits = self.guard([700])
            self.assertEqual("soft", g.check())
            self.assertEqual([1], dropped)
            self.assertEqual([], exits)
        finally:
            memguard._pressure_callbacks.pop()

    def test_restarts_after_three_minutes_over_the_limit(self):
        g, exits = self.guard([1200, 1300, 1400])
        self.assertEqual(["hard", "hard", "restart"], [g.check() for _ in range(3)])
        self.assertEqual([1], exits)
        self.assertEqual(1400, g.status()["peak_mb"])

    def test_a_spike_does_not_restart(self):
        g, exits = self.guard([1200, 500, 1200, 1300])
        [g.check() for _ in range(4)]
        self.assertEqual([], exits)

    def test_unsupervised_only_logs(self):
        g, exits = self.guard([1200] * 5, supervised=False)
        [g.check() for _ in range(5)]
        self.assertEqual([], exits)

    def test_reads_this_process(self):
        used = memguard.footprint()
        if sys.platform in ("darwin", "win32") or sys.platform.startswith("linux"):
            self.assertIsNotNone(used)
            self.assertGreater(used, 5 * MB)


class FileVectorCache(unittest.TestCase):
    def setUp(self):
        import myrecall
        self.mr = myrecall
        self.fc = sqlite3.connect(":memory:")
        self.fc.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, file_id INTEGER, space TEXT, emb BLOB)")
        self.cache = myrecall.FileVectors()

    def add(self, fid, space="text", value=None):
        emb = None if value is None else np.full(768, value, np.float32).tobytes()
        self.fc.execute("INSERT INTO chunks (file_id, space, emb) VALUES (?, ?, ?)", (fid, space, emb))

    def test_loads_appends_and_reloads_after_deletes(self):
        self.add(1, value=1.0)
        self.add(2, value=2.0)
        self.add(3, "image", 3.0)
        self.add(4, value=None)
        (tids, tmat), (iids, imat) = self.cache.get(self.fc)
        self.assertEqual([1, 2], tids.tolist())
        self.assertEqual([1, 2], self.cache.text_cids.tolist())
        self.assertEqual([3], iids.tolist())
        self.assertEqual((2, 768), tmat.shape)

        self.add(5, value=5.0)  # only new chunks: appended
        with patch.object(self.cache, "_rows", wraps=self.cache._rows) as rows:
            (tids, tmat), _ = self.cache.get(self.fc)
        self.assertEqual([1, 2, 5], tids.tolist())
        self.assertEqual(4, rows.call_args_list[0].args[2])
        self.assertEqual(5.0, float(tmat[2, 0]))
        self.assertEqual([1, 2, 5], self.cache.text_cids.tolist())

        self.fc.execute("DELETE FROM chunks WHERE file_id=1")
        self.add(6, value=6.0)  # a delete and an add: full reload
        (tids, _), _ = self.cache.get(self.fc)
        self.assertEqual([2, 5, 6], tids.tolist())

    def test_skips_odd_sized_vectors_and_releases(self):
        self.add(1, value=1.0)
        self.fc.execute("INSERT INTO chunks (file_id, space, emb) VALUES (9, 'text', ?)", (b"\0" * 12,))
        (tids, _), _ = self.cache.get(self.fc)
        self.assertEqual([1], tids.tolist())
        self.cache.release()
        self.assertEqual(0, len(self.cache.text[0]))
        (tids, _), _ = self.cache.get(self.fc)
        self.assertEqual([1], tids.tolist())


class ChatModelIdleWhenPluggedIn(unittest.TestCase):
    def setUp(self):
        import myrecall
        self.mr = myrecall
        self.proc = type("P", (), {"terminated": False, "poll": lambda self: None,
                                   "terminate": lambda self: setattr(self, "terminated", True),
                                   "wait": lambda self, timeout=None: 0, "kill": lambda self: None})()
        self.enterContext(patch.object(myrecall, "_llm_proc", self.proc))
        self.enterContext(patch.object(myrecall, "_llm_engine", ["llamacpp"]))
        self.enterContext(patch.object(myrecall, "_llm_power", [None]))
        self.enterContext(patch.object(myrecall, "_llm_last", [0.0]))

    def unload(self, idle_minutes, cfg):
        self.mr._llm_last[0] = 10_000 - idle_minutes * 60
        with patch.object(self.mr.power, "mode", return_value="full"), \
                patch.object(self.mr.time, "time", return_value=10_000):
            return self.mr.llm_idle_unload(cfg, now=10_000)

    def test_unloads_after_the_plugged_in_idle_time(self):
        self.assertFalse(self.unload(30, {"llm_unload_idle_minutes": 60}))
        self.assertTrue(self.unload(61, {"llm_unload_idle_minutes": 60}))
        self.assertTrue(self.proc.terminated)

    def test_zero_keeps_it_loaded(self):
        self.assertFalse(self.unload(600, {"llm_unload_idle_minutes": 0}))

    def test_default_is_an_hour(self):
        self.assertEqual(60, self.mr.DEFAULT_CONFIG["llm_unload_idle_minutes"])


class FileIndexPausesWithoutAModel(unittest.TestCase):
    def test_stops_the_pass_after_three_model_failures(self):
        import fileindex
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, size INTEGER, mtime REAL, sha TEXT)")
        files = [(f"/tmp/f{i}.txt", 10, 1.0) for i in range(50)]
        calls = []

        def failing(*args):
            calls.append(args[3])
            raise fileindex.ModelUnavailable("The local model executable could not be verified.")
        with patch.object(fileindex, "configured_roots", return_value=["/tmp"]), \
                patch.object(fileindex, "scan", return_value=files), \
                patch.object(fileindex, "wait_for_power", return_value=True), \
                patch.object(fileindex, "write_status"), \
                patch.object(fileindex, "index_file", side_effect=failing):
            done, _ = fileindex.run_once(c, {"fileindex": True}, None, threading.Event())
        self.assertEqual(3, len(calls))
        self.assertEqual(2, done)


class ServiceProcessGroup(unittest.TestCase):
    def test_server_leads_a_group_and_the_app_sweeps_it(self):
        server = (APP / "myrecall.py").read_text(encoding="utf-8")
        self.assertIn("os.setpgid(0, 0)", server)
        self.assertIn("enginereaper.reap(", server)
        swift = (APP.parent / "macos" / "Sources" / "CapySpace" / "ServiceSupervisor.swift").read_text(encoding="utf-8")
        self.assertIn("kill(-pid, SIGTERM)", swift)
        self.assertIn("Self.stopProcessGroup(child.processIdentifier)", swift)

    def test_log_is_bounded(self):
        self.assertIn("RotatingFileHandler(DATA / \"myrecall.log\"", (APP / "myrecall.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
