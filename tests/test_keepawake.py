"""Keep awake: sessions, rules and the power limits that override them. The hold itself is faked."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import keepawake  # noqa: E402

PLUGGED = {"ac": True, "percent": 80, "battery": True, "saver": False}
BATTERY = {"ac": False, "percent": 50, "battery": True, "saver": False}
NONE = {"downloads": "", "apps": [], "presenting": ""}


class FakeHold(keepawake._Hold):
    def __init__(self):
        super().__init__()
        self.calls = []

    def _apply(self, level):
        self.calls.append(level)


def state(**kw):
    s = {**keepawake.DEFAULT, **kw}
    s["rules"] = {**keepawake.DEFAULT["rules"], **kw.get("rules", {})}
    return s


class Evaluate(unittest.TestCase):
    now = 1_800_000_000.0

    def test_off_by_default(self):
        r = keepawake.evaluate(state(), PLUGGED, False, self.now, NONE)
        self.assertFalse(r["active"])

    def test_manual_session_keeps_screen_on_unless_asked(self):
        r = keepawake.evaluate(state(manual={"until": 0, "display": True}), PLUGGED, False, self.now, NONE)
        self.assertTrue(r["active"] and r["display"])
        r = keepawake.evaluate(state(manual={"until": 0, "display": False}), PLUGGED, False, self.now, NONE)
        self.assertTrue(r["active"])
        self.assertFalse(r["display"])

    def test_timed_session_ends(self):
        s = state(manual={"until": self.now - 1, "display": True})
        self.assertFalse(keepawake.evaluate(s, PLUGGED, False, self.now, NONE)["active"])

    def test_battery_floor_beats_everything(self):
        s = state(manual={"until": 0, "display": True}, rules={"presenting": True}, battery_floor=20)
        r = keepawake.evaluate(s, {**BATTERY, "percent": 15}, False, self.now, {**NONE, "presenting": "Keynote slideshow"})
        self.assertFalse(r["active"])
        self.assertIn("15%", r["blocked"])
        self.assertTrue(keepawake.evaluate(s, {**PLUGGED, "percent": 5}, False, self.now, NONE)["active"])

    def test_download_keeps_system_but_not_screen(self):
        r = keepawake.evaluate(state(rules={"downloads": True}), PLUGGED, False, self.now, {**NONE, "downloads": "big.iso"})
        self.assertEqual((True, False, ["Downloading big.iso"]), (r["active"], r["display"], r["reasons"]))

    def test_apps_and_presenting_keep_screen_on(self):
        r = keepawake.evaluate(state(rules={"apps": True}), PLUGGED, False, self.now, {**NONE, "apps": ["Zoom"]})
        self.assertEqual(["Zoom is open"], r["reasons"])
        self.assertTrue(r["display"])
        r = keepawake.evaluate(state(rules={"presenting": True}), PLUGGED, False, self.now, {**NONE, "presenting": "Displays are mirrored"})
        self.assertTrue(r["display"])

    def test_rules_can_wait_for_the_charger(self):
        s = state(rules={"apps": True}, rules_on_battery=False)
        r = keepawake.evaluate(s, BATTERY, False, self.now, {**NONE, "apps": ["Zoom"]})
        self.assertFalse(r["active"])
        self.assertIn("charger", r["blocked"])

    def test_low_power_pauses_rules_not_your_session(self):
        s = state(rules={"apps": True}, manual={"until": 0, "display": False})
        r = keepawake.evaluate(s, BATTERY, True, self.now, {**NONE, "apps": ["Zoom"]})
        self.assertEqual(["Turned on by you"], r["reasons"])
        self.assertIn("low-power", r["blocked"])
        s["pause_rules_in_low_power"] = False
        self.assertEqual(2, len(keepawake.evaluate(s, BATTERY, True, self.now, {**NONE, "apps": ["Zoom"]})["reasons"]))


class Detectors(unittest.TestCase):
    def test_partial_download_in_progress(self):
        with tempfile.TemporaryDirectory() as d:
            now = time.time()
            old = Path(d, "done.pdf")
            old.write_bytes(b"x")
            os.utime(old, (now - 3600, now - 3600))
            self.assertEqual("", keepawake.active_download([Path(d)], now))
            part = Path(d, "movie.mkv.crdownload")
            part.write_bytes(b"x")
            os.utime(part, (now - 120, now - 120))  # older than ANY_FRESH_S, inside PARTIAL_FRESH_S
            self.assertEqual("movie.mkv", keepawake.active_download([Path(d)], now))
            os.utime(part, (now - 3600, now - 3600))  # a stalled download stops counting
            self.assertEqual("", keepawake.active_download([Path(d)], now))

    def test_safari_download_folder_uses_its_newest_file(self):
        with tempfile.TemporaryDirectory() as d:
            now = time.time()
            bundle = Path(d, "setup.dmg.download")
            bundle.mkdir()
            inner = bundle / "setup.dmg"
            inner.write_bytes(b"x")
            os.utime(bundle, (now - 3600, now - 3600))
            self.assertEqual("setup.dmg", keepawake.active_download([Path(d)], now))

    def test_file_written_straight_to_its_name(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "report.zip").write_bytes(b"x")
            self.assertEqual("report.zip", keepawake.active_download([Path(d)]))

    def test_open_apps_by_catalog_and_typed_name(self):
        with patch.object(keepawake, "IS_WINDOWS", False):
            running = {"zoom.us", "slack", "figma"}
            self.assertEqual(["Zoom", "Figma"], keepawake.open_apps(["Zoom", "Figma", "Microsoft Teams"], running))
        with patch.object(keepawake, "IS_WINDOWS", True):
            self.assertEqual(["Zoom", "Notion"], keepawake.open_apps(["Zoom", "Notion"], {"zoom.exe", "notion.exe"}))


class Sessions(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patches = [patch.object(keepawake, "STATE", Path(self.dir.name, "keep_awake.json")),
                        patch.object(keepawake, "_hold", FakeHold()),
                        patch("power.status", return_value=dict(PLUGGED)),
                        patch("power.mode", return_value="full")]
        for p in self.patches:
            p.start()
        self.hold = keepawake._hold

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.dir.cleanup()

    def test_start_hold_and_stop(self):
        r = keepawake.start(60, display=False)
        self.assertTrue(r["active"])
        self.assertGreater(r["manual"]["until"], time.time() + 3500)
        self.assertEqual("system", self.hold.level)
        r = keepawake.stop()
        self.assertFalse(r["active"])
        self.assertIsNone(self.hold.level)

    def test_toggle_and_expiry(self):
        self.assertTrue(keepawake.toggle()["active"])
        self.assertEqual("display", self.hold.level)
        self.assertFalse(keepawake.toggle()["active"])
        keepawake.start(1, now=time.time() - 120)
        self.assertFalse(keepawake.tick()["active"])
        self.assertIsNone(keepawake.load()["manual"])

    def test_configure_validates(self):
        r = keepawake.configure({"rules": {"apps": True}, "apps": [" Zoom ", "zoom", "Figma"], "battery_floor": 15})
        self.assertEqual((True, ["Zoom", "Figma"], 15), (r["rules"]["apps"], r["apps"], r["battery_floor"]))
        for bad in ({"rules": {"apps": "yes"}}, {"battery_floor": 95}, {"apps": "Zoom"}, {"rules_on_battery": 1}):
            with self.assertRaises(ValueError):
                keepawake.configure(bad)

    def test_post_actions(self):
        self.assertTrue(keepawake.dispatch_post("start", {"minutes": 30, "display": True})["active"])
        with self.assertRaises(ValueError):
            keepawake.dispatch_post("start", {"minutes": "30"})
        with self.assertRaises(ValueError):
            keepawake.dispatch_post("start", {"minutes": 99999})
        with self.assertRaises(LookupError):
            keepawake.dispatch_post("explode", {})
        self.assertFalse(keepawake.dispatch_post("stop", {})["active"])

    def test_toolbox_switch_lets_go(self):
        keepawake.start(None)
        with patch.object(keepawake, "switched_off", return_value=True):
            r = keepawake.tick({})
        self.assertFalse(r["active"])
        self.assertIn("Toolbox", r["blocked"])
        self.assertIsNone(self.hold.level)


@unittest.skipUnless(sys.platform == "darwin", "IOKit")
class MacHold(unittest.TestCase):
    def test_assertion_taken_and_released(self):
        hold = keepawake._MacHold()
        hold.set("system")
        self.assertIsNotNone(hold._id)
        hold.set(None)
        self.assertIsNone(hold._id)


if __name__ == "__main__":
    unittest.main()
