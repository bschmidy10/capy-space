"""Window snapping's registration in the Toolbox, and saved window layouts (app/windowlayouts.py).

The Mac geometry is tested in Swift (macos/Tests/CapyCoreTests/WindowSnapTests.swift); this covers the parts the
server owns: the shortcuts the Mac app is told to register, and Windows' saved layouts and their matching rules.
"""
import importlib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import toolbox  # noqa: E402
import windowlayouts as wl  # noqa: E402

MAC, WIN = toolbox.MAC, toolbox.WIN
SWIFT = (APP.parent / "macos/Sources/CapyCore/WindowSnap.swift").read_text(encoding="utf-8")
SNAPPER = (APP.parent / "macos/Sources/CapySpace/WindowSnapper.swift").read_text(encoding="utf-8")

LAPTOP = {"id": "laptop", "name": "Built-in Display", "work": [0, 25, 1512, 920]}
STUDIO = {"id": "studio", "name": "Studio Display", "work": [1512, 0, 2560, 1415]}


class SnapRegistration(unittest.TestCase):
    def setUp(self):
        toolbox.load()
        import toolbox_tools.snap
        importlib.reload(toolbox_tools.snap)  # another test may have replaced "snap" with its own

    def test_mac_snap_shortcuts_are_registered_without_clashes(self):
        snap = toolbox.get("snap")
        self.assertEqual(snap.platforms, (MAC,))
        keys = toolbox.shortcuts({}, "snap", MAC)
        self.assertEqual(keys["left_half"], "ctrl+option+left")
        self.assertEqual(keys["maximize"], "ctrl+option+return")
        self.assertEqual(keys["next_display"], "ctrl+option+cmd+right")
        self.assertEqual(keys["save_layout"], "off")
        self.assertEqual(toolbox.clashes({}, MAC), [])
        bound = {b["shortcut"]: b["keys"] for b in toolbox.bindings({}, MAC) if b["tool"] == "snap"}
        self.assertEqual(len(bound), 18)  # every snap with a default key; almost-maximize and layouts start off

    def test_every_shortcut_id_has_a_swift_action(self):
        # SnapAction.shortcutID turns leftHalf into left_half: each Python id must name a case in WindowSnap.swift.
        cases = set(re.findall(r"\b([a-z][A-Za-z]+)\b", SWIFT.split("public enum SnapAction")[1].split("public var title")[0]))
        snake = {re.sub(r"([A-Z])", lambda m: "_" + m[1].lower(), c) for c in cases}
        snap_ids = {s.id for s in toolbox.get("snap").shortcuts} - {"save_layout", "restore_layout"}
        self.assertEqual(snap_ids, snake - {"case"})
        self.assertIn('"snap.save_layout"', SNAPPER)
        self.assertIn('"snap.restore_layout"', SNAPPER)

    def test_switch_is_the_key_the_mac_app_reads(self):
        self.assertIn('"mac_window_snapping"', SWIFT)
        self.assertFalse(toolbox.is_on({"mac_window_snapping": False}, "snap"))
        self.assertFalse([b for b in toolbox.bindings({"mac_window_snapping": False}, MAC) if b["tool"] == "snap"])

    def test_windows_gets_layouts_only(self):
        tool = toolbox.get("window-layouts")
        self.assertEqual(tool.platforms, (WIN,))
        self.assertEqual(toolbox.shortcuts({}, tool, WIN), {"save_layout": "off", "restore_layout": "off"})
        self.assertNotIn("snap", [t.id for t in toolbox.tools(WIN)])

    def test_windows_opener_runs_layout_actions(self):
        class Fake:
            def save(self):
                return "saved"

            def restore(self, layout_id=None):
                return "restored"
        with patch.object(wl, "_INSTANCE", Fake()):
            self.assertEqual(toolbox.open_tool({}, "window-layouts", "save_layout")["message"], "saved")
            self.assertEqual(toolbox.open_tool({}, "window-layouts", "restore_layout")["message"], "restored")
        self.assertEqual(toolbox.open_tool({}, "snap", "left_half"), {"ok": True, "native": "snap", "shortcut": "left_half"})


class Geometry(unittest.TestCase):
    def test_relative_and_back(self):
        work = (1512, 0, 2560, 1415)
        frame = (1512 + 1280, 0, 1280, 1415)
        self.assertEqual(wl.absolute(wl.relative(frame, work), work), frame)

    def test_absolute_keeps_the_window_on_screen(self):
        x, y, w, h = wl.absolute((0.9, 0.9, 0.5, 0.5), (0, 0, 1000, 800))
        self.assertLessEqual(x + w, 1000)
        self.assertLessEqual(y + h, 800)
        self.assertEqual(wl.absolute((-1, -1, 2, 2), (0, 0, 1000, 800)), (0, 0, 1000, 800))

    def test_monitor_for_picks_the_larger_overlap(self):
        self.assertEqual(wl.monitor_for((1400, 100, 400, 400), [LAPTOP, STUDIO])["id"], "studio")
        self.assertEqual(wl.monitor_for((-5000, 0, 10, 10), [LAPTOP, STUDIO])["id"], "laptop")
        self.assertIsNone(wl.monitor_for((0, 0, 1, 1), []))


class Matching(unittest.TestCase):
    def layout(self):
        windows = [
            {"app": "code.exe", "app_name": "Code", "title": "capy - Code", "frame": [1512, 0, 1280, 1415]},
            {"app": "code.exe", "app_name": "Code", "title": "notes - Code", "frame": [2792, 0, 1280, 1415]},
            {"app": "slack.exe", "app_name": "Slack", "title": "Slack", "frame": [0, 25, 1512, 920], "maximized": True},
        ]
        return wl.capture(windows, [LAPTOP, STUDIO])

    def test_capture_records_monitors_and_fractions(self):
        layout = self.layout()
        self.assertEqual(layout["displays"], ["laptop", "studio"])
        self.assertEqual(layout["name"], "Built-in Display + Studio Display")
        self.assertEqual(layout["windows"][0]["display"], "studio")
        self.assertEqual(layout["windows"][0]["frame"], [0.0, 0.0, 0.5, 1.0])
        self.assertTrue(layout["windows"][2]["maximized"])
        self.assertEqual(wl.summary(layout), "3 windows in 2 apps, 2 displays")

    def test_plan_matches_titles_first_then_order_and_skips_what_fits(self):
        layout = self.layout()
        live = [
            {"app": "code.exe", "title": "notes - Code", "frame": [0, 25, 800, 600]},
            {"app": "code.exe", "title": "capy - Code", "frame": [1512, 0, 1280, 1415]},  # already in place
            {"app": "slack.exe", "title": "Slack — Capy", "frame": [100, 100, 600, 500]},  # title changed
            {"app": "notepad.exe", "title": "Untitled", "frame": [10, 10, 300, 300]},  # not in the layout
        ]
        moves = wl.plan(layout, live, [LAPTOP, STUDIO])
        self.assertEqual(moves, [(0, (2792, 0, 1280, 1415), False), (2, (0, 25, 1512, 920), True)])

    def test_missing_monitor_maps_to_the_first(self):
        layout = self.layout()
        live = [{"app": "code.exe", "title": "capy - Code", "frame": [0, 25, 300, 300]}]
        moves = wl.plan(layout, live, [LAPTOP])
        self.assertEqual(moves, [(0, (0, 25, 756, 920), False)])
        self.assertEqual(wl.plan(layout, live, []), [])


class StoreTest(unittest.TestCase):
    def test_one_layout_per_set_of_displays_newest_first(self):
        with tempfile.TemporaryDirectory() as d:
            store = wl.Store(Path(d) / "window-layouts.json")
            first = store.save(wl.capture([], [LAPTOP]))
            store.save(wl.capture([], [LAPTOP, STUDIO]))
            again = store.save(wl.capture([], [LAPTOP], name="Desk"))
            self.assertEqual(again["id"], first["id"])  # replaced, not added
            layouts = store.load()
            self.assertEqual([x["name"] for x in layouts], ["Desk", "Built-in Display + Studio Display"])
            self.assertEqual(store.for_displays(["laptop"])["name"], "Desk")
            self.assertTrue(store.remove(first["id"]))
            self.assertFalse(store.remove(first["id"]))
            self.assertEqual(len(json.loads((Path(d) / "window-layouts.json").read_text())["layouts"]), 1)

    def test_corrupt_file_reads_as_empty(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "window-layouts.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(wl.Store(path).load(), [])


class Routes(unittest.TestCase):
    def test_options_are_saved_and_reported(self):
        import myrecall as mr
        cfg = {}
        with patch.object(mr, "_persist_prefs", side_effect=lambda c, ch: c.update(ch)):
            report = mr.window_layouts_action(cfg, {"action": "options", "mac_window_drag_snap": False,
                                                    "window_layouts_autorestore": "yes", "other": True})
        self.assertEqual(cfg, {"mac_window_drag_snap": False})
        self.assertFalse(report["mac_window_drag_snap"])
        self.assertTrue(report["window_layouts_autorestore"])
        self.assertFalse(mr.window_layouts_autorestore({"window_layouts_autorestore": False}))

    def test_window_switcher_options_are_saved_and_reported(self):
        import myrecall as mr
        cfg = {}
        with patch.object(mr, "_persist_prefs", side_effect=lambda c, ch: c.update(ch)):
            report = mr.window_layouts_action(cfg, {"action": "options", "mac_switcher_previews": False})
        self.assertEqual(cfg, {"mac_switcher_previews": False})
        self.assertFalse(report["mac_switcher_previews"])
        self.assertTrue(report["mac_switcher_offscreen"])


if __name__ == "__main__":
    unittest.main()
