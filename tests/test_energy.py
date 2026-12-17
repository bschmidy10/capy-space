"""Battery and idle-wakeup behaviour that runs on any OS: when screen history skips a screenshot, how wide a Mac
capture is, how long power status is cached, and the foreground tracker's idle skip. Native calls are faked."""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import platform_macos  # noqa: E402
import power  # noqa: E402
import screenctx  # noqa: E402


class CaptureScale(unittest.TestCase):
    def test_full_retina_without_a_limit(self):
        self.assertEqual(2.0, platform_macos.capture_scale(1512, 2.0))

    def test_laptop_display_is_captured_at_history_width(self):
        scale = platform_macos.capture_scale(1512, 2.0, 1920)
        self.assertEqual(1920, round(1512 * scale))

    def test_never_below_one_pixel_per_point(self):
        self.assertEqual(1.0, platform_macos.capture_scale(2560, 2.0, 1920))
        self.assertEqual(1.0, platform_macos.capture_scale(2560, 1.0, 1920))

    def test_never_above_native(self):
        self.assertEqual(1.0, platform_macos.capture_scale(1280, 1.0, 1920))


class NothingNew(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(APP))
        import myrecall
        self.mr = myrecall
        self.cfg = {"input_free_recheck_seconds": 60}

    def test_skips_when_no_input_since_last_check(self):
        self.assertTrue(self.mr.nothing_new(idle=10, since_check=3, since_grab=10, cfg=self.cfg))

    def test_grabs_after_input(self):
        self.assertFalse(self.mr.nothing_new(idle=1, since_check=3, since_grab=10, cfg=self.cfg))

    def test_still_looks_now_and_then(self):
        self.assertFalse(self.mr.nothing_new(idle=100, since_check=3, since_grab=61, cfg=self.cfg))

    def test_zero_turns_it_off(self):
        self.assertFalse(self.mr.nothing_new(idle=100, since_check=3, since_grab=1, cfg={"input_free_recheck_seconds": 0}))


class PowerStatusCache(unittest.TestCase):
    def tearDown(self):
        power._cache.update(t=0.0, v=None)

    def test_mac_status_reads_pmset_once(self):
        batt = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t85%; discharging;"
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return type("R", (), {"stdout": batt})()
        with patch.object(power.subprocess, "run", run), patch.object(power, "_mac_low_power", lambda: False):
            self.assertEqual({"ac": False, "percent": 85, "saver": False, "battery": True}, power._mac_status())
        self.assertEqual([["/usr/bin/pmset", "-g", "batt"]], calls)

    def test_status_is_cached(self):
        n = []
        with patch.object(power.sys, "platform", "linux"), patch.object(power, "_TTL", 30), \
                patch.object(power, "_linux_status", lambda: n.append(1) or {"ac": True, "percent": None,
                                                                              "saver": False, "battery": False}):
            power._cache.update(t=0.0, v=None)
            for _ in range(5):
                power.status()
        self.assertEqual(1, len(n))


class ForegroundTracker(unittest.TestCase):
    def run_tracker(self, calls, seconds=0.1):
        stop = threading.Event()
        timer = threading.Timer(seconds, stop.set)
        timer.start()

        def fg():
            calls.append(1)
            return {"title": "Doc", "app": "Pages", "hwnd": 1}
        with patch.object(screenctx, "TRACK_SECONDS", 0.01):
            screenctx.tracker(fg, stop, idle_seconds=lambda: 100)
        timer.join()

    def test_idle_skips_the_window_list_while_fresh(self):
        calls = []
        screenctx.LAST = {}
        self.addCleanup(setattr, screenctx, "LAST", {})
        self.run_tracker(calls)
        self.assertEqual(1, len(calls))  # first look happens, then idle: not asked again while it's fresh
        screenctx.LAST = {**screenctx.LAST, "ts": 0}
        self.run_tracker(calls)
        self.assertEqual(2, len(calls))  # stale: looks once more


class WakeVoiceGate(unittest.TestCase):
    def test_rms(self):
        import wake_mac
        from array import array
        self.assertEqual(0.0, wake_mac.rms(b""))
        self.assertAlmostEqual(1000.0, wake_mac.rms(array("h", [1000, -1000] * 800).tobytes()))

    def test_quiet_room_stays_closed_and_speech_opens(self):
        import wake_mac
        gate = wake_mac.VoiceGate()
        self.assertFalse(any(gate.voice(80) for _ in range(50)))
        self.assertTrue(gate.voice(1500))

    def test_noisy_room_raises_the_bar(self):
        import wake_mac
        gate = wake_mac.VoiceGate()
        for _ in range(200):
            gate.voice(190)  # a fan, just under the minimum
        self.assertFalse(gate.voice(400))
        self.assertTrue(gate.voice(900))


class ChatModelIdleUnload(unittest.TestCase):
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

    def unload(self, mode, idle_minutes, cfg=None):
        self.mr._llm_last[0] = 10_000 - idle_minutes * 60
        with patch.object(self.mr.power, "mode", return_value=mode), patch.object(self.mr.time, "time", return_value=10_000):
            return self.mr.llm_idle_unload(cfg or {}, now=10_000)

    def test_unloads_after_5_idle_minutes_on_battery(self):
        self.assertTrue(self.unload("battery", 6))
        self.assertTrue(self.proc.terminated)
        self.assertIsNone(self.mr._llm_proc)

    def test_keeps_it_when_plugged_in_recent_or_turned_off(self):
        self.assertFalse(self.unload("full", 60))
        self.assertFalse(self.unload("battery", 3))
        self.assertFalse(self.unload("battery", 60, {"llm_unload_on_battery_minutes": 0}))
        self.assertFalse(self.proc.terminated)

    def test_leaves_geniex_alone(self):
        self.mr._llm_engine[0] = "geniex"
        self.assertFalse(self.unload("battery", 60))


class PhotoModelIdle(unittest.TestCase):
    def setUp(self):
        import imagesearch
        self.v = imagesearch.GemmaVision()

        class Proc:
            terminated = False

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0
        self.proc = self.v.proc = Proc()
        self.v._last = 1000.0

    def test_unloads_after_ten_idle_minutes(self):
        self.assertFalse(self.v.unload_if_idle(now=1000.0 + 599))
        self.assertTrue(self.v.unload_if_idle(now=1000.0 + 601))
        self.assertTrue(self.proc.terminated)
        self.assertIsNone(self.v.proc)

    def test_never_while_a_request_is_running(self):
        with self.v._use():
            self.v._last = 0.0
            self.assertFalse(self.v.unload_if_idle(now=10_000.0))
        self.assertFalse(self.proc.terminated)

    def test_leaves_a_server_it_did_not_start(self):
        self.v.proc = None
        self.assertFalse(self.v.unload_if_idle(now=10_000.0))


if __name__ == "__main__":
    unittest.main()
