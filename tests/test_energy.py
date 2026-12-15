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

    def test_battery_interval_unchanged(self):
        self.assertEqual(3, self.mr.capture_interval({"interval_seconds": 3}, "full"))
        self.assertEqual(6, self.mr.capture_interval({"interval_seconds": 3}, "battery"))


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
    def test_idle_skips_the_window_list(self):
        calls = []
        stop = threading.Event()

        def fg():
            calls.append(1)
            if len(calls) >= 1:
                stop.set()
            return {"title": "Doc", "app": "Pages"}
        screenctx.LAST.clear()
        with patch.object(screenctx, "TRACK_SECONDS", 0.01):
            screenctx.tracker(fg, stop, idle_seconds=lambda: 100)  # first look happens: nothing remembered yet
        self.assertEqual(1, len(calls))
        stop2 = threading.Event()
        timer = threading.Timer(0.1, stop2.set)
        timer.start()
        with patch.object(screenctx, "TRACK_SECONDS", 0.01):
            screenctx.tracker(fg, stop2, idle_seconds=lambda: 100)
        timer.join()
        self.assertEqual(1, len(calls))  # idle: never asked again
        screenctx.LAST.clear()


if __name__ == "__main__":
    unittest.main()
