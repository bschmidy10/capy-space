"""The Toolbox registry: registration, shortcuts, clash checks, saving and what the native side registers."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import toolbox  # noqa: E402

MAC, WIN = toolbox.MAC, toolbox.WIN


def persist(cfg, changes):
    cfg.update(json.loads(json.dumps(changes)))  # what myrecall._persist_prefs does, without the file


class ToolboxTest(unittest.TestCase):
    def setUp(self):
        toolbox.load()
        # Set the real tools aside (all but the clipboard), so their shortcuts can't clash with the test tools.
        real = dict(toolbox._TOOLS)
        for tool_id in real:
            if tool_id != "clipboard":
                toolbox.unregister(tool_id)
        self.addCleanup(lambda: [toolbox.register(t) for t in real.values()])
        self.addCleanup(toolbox.unregister, "test-demo")
        self.addCleanup(toolbox.unregister, "test-snap")
        toolbox.register(toolbox.Tool(
            id="test-demo", name="Demo", summary="A test tool", mac_hotkey="ctrl+option+d", win_hotkey="ctrl+alt+d",
            commands=(toolbox.Command("test-demo.open", "Open demo", ("test",)),)))
        toolbox.register(toolbox.Tool(
            id="test-snap", name="Window snapping", platforms=(MAC,), enabled=False,
            shortcuts=(toolbox.Shortcut("left", "Left half", mac="ctrl+option+left"),
                       toolbox.Shortcut("right", "Right half", mac="ctrl+option+right"))))

    def test_builtin_clipboard_is_registered_on_its_existing_keys(self):
        clip = toolbox.get("clipboard")
        self.assertIsNotNone(clip)
        self.assertFalse(clip.managed)
        self.assertEqual(toolbox.hotkey({}, "clipboard", MAC), "ctrl+option+v")
        self.assertEqual(toolbox.hotkey({"clipboard_hotkey": "ctrl+alt+v"}, "clipboard", WIN), "ctrl+alt+v")
        self.assertEqual(toolbox.hotkey({"toolbox": {"clipboard": {"on": False}}}, "clipboard", MAC), "off")

    def test_bad_registrations_are_refused(self):
        for bad in (dict(id="Bad Id", name="x"), dict(id="ok", name=" "), dict(id="ok", name="x", mac_hotkey="v"),
                    dict(id="ok", name="x", platforms=("linux",))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                toolbox.register(toolbox.Tool(**bad))
        self.assertIsNone(toolbox.get("ok"))

    def test_normalize_and_label(self):
        self.assertEqual(toolbox.normalize("Cmd+Shift+K", MAC), "shift+cmd+k")
        self.assertEqual(toolbox.normalize("alt+ctrl+Enter", WIN), "ctrl+alt+return")
        self.assertEqual(toolbox.normalize("", MAC), "off")
        self.assertIsNone(toolbox.normalize("shift+a", MAC))  # would take over typing
        self.assertIsNone(toolbox.normalize("hyper+a", WIN))
        self.assertEqual(toolbox.normalize("shift+f5", WIN), "shift+f5")
        self.assertEqual(toolbox.label("ctrl+option+v", MAC), "⌃⌥V")
        self.assertEqual(toolbox.label("ctrl+option+left", MAC), "⌃⌥←")
        self.assertEqual(toolbox.label("ctrl+shift+c", WIN), "Ctrl+Shift+C")
        self.assertEqual(toolbox.label("off", WIN), "Off")

    def test_reserved_shortcuts(self):
        self.assertEqual(toolbox.reserved("cmd+space", MAC), "Spotlight")
        self.assertEqual(toolbox.reserved("cmd+v", MAC), "an everyday app command")
        self.assertEqual(toolbox.reserved("win+v", WIN), "Windows clipboard history")
        self.assertIsNone(toolbox.reserved("ctrl+option+v", MAC))

    def test_switched_off_tool_has_no_shortcuts_and_no_commands(self):
        cfg = {}
        self.assertEqual(toolbox.shortcuts(cfg, "test-snap", MAC), {"left": "off", "right": "off"})
        self.assertNotIn("test-snap", [t.id for t in toolbox.enabled(cfg)])
        self.assertIn(("test-demo", "test-demo.open"), [(t.id, c.id) for t, c in toolbox.commands(cfg)])
        self.assertNotIn("test-snap", [t.id for t in toolbox.tools(WIN)])

    def test_save_switches_and_shortcuts(self):
        cfg = {}
        result = toolbox.save(cfg, {"tools": {"test-snap": {"on": True, "shortcuts": {"left": "ctrl+option+shift+left"}},
                                              "test-demo": {"hotkey": "ctrl+option+shift+d"}}}, MAC, persist)
        self.assertNotIn("error", result)
        self.assertTrue(toolbox.is_on(cfg, "test-snap"))
        self.assertEqual(toolbox.shortcuts(cfg, "test-snap", MAC)["left"], "ctrl+option+shift+left")
        self.assertEqual(toolbox.hotkey(cfg, "test-demo", MAC), "ctrl+option+shift+d")
        self.assertEqual(toolbox.hotkey(cfg, "test-demo", WIN), "ctrl+alt+d")  # the other platform is untouched
        demo = next(r for r in result["tools"] if r["id"] == "test-demo")
        self.assertEqual(demo["label"], "⌃⌥⇧D")

    def test_save_refuses_clashes_and_saves_nothing(self):
        cfg = {}
        for change, needle in (({"test-demo": {"hotkey": "ctrl+option+v"}}, "Clipboard"),
                               ({"test-demo": {"hotkey": "option+space"}}, "Open Capy Space"),
                               ({"test-demo": {"hotkey": "cmd+space"}}, "Spotlight"),
                               ({"test-demo": {"hotkey": "nope+q"}}, "can’t be used")):
            with self.subTest(change=change):
                result = toolbox.save(cfg, {"tools": change}, MAC, persist)
                self.assertIn(needle, result["error"])
                self.assertEqual(cfg, {})
        # A core shortcut that's off by default (Click to Do) clashes once it's chosen.
        chosen = {"mac_clicktodo_hotkey": "ctrl+option+q"}
        result = toolbox.save(chosen, {"tools": {"test-demo": {"hotkey": "ctrl+option+q"}}}, MAC, persist)
        self.assertIn("Click to Do", result["error"])
        self.assertEqual(chosen, {"mac_clicktodo_hotkey": "ctrl+option+q"})
        # Two tools swapping into each other's keys in one save is checked as a whole.
        result = toolbox.save(cfg, {"tools": {"test-snap": {"on": True, "shortcuts": {"left": "ctrl+option+d"}}}}, MAC, persist)
        self.assertIn("Demo", result["error"])

    def test_turning_a_tool_off_frees_its_keys(self):
        cfg = {}
        self.assertNotIn("error", toolbox.save(cfg, {"tools": {"test-demo": {"on": False}}}, MAC, persist))
        result = toolbox.save(cfg, {"tools": {"test-snap": {"on": True, "shortcuts": {"left": "ctrl+option+d"}}}}, MAC, persist)
        self.assertNotIn("error", result)

    def test_existing_clash_is_reported_but_doesnt_block_other_saves(self):
        cfg = {"mac_captions_hotkey": "ctrl+option+d"}  # set before Demo existed
        self.assertEqual(toolbox.clashes(cfg, MAC)[0]["with"], "Live Captions")
        self.assertNotIn("error", toolbox.save(cfg, {"tools": {"test-snap": {"on": True}}}, MAC, persist))

    def test_bindings_and_publish(self):
        cfg = {"toolbox": {"test-snap": {"on": True}}}
        rows = toolbox.bindings(cfg, MAC)
        self.assertIn({"tool": "test-demo", "shortcut": "", "keys": "ctrl+option+d", "page": ""}, rows)
        self.assertIn({"tool": "test-snap", "shortcut": "left", "keys": "ctrl+option+left", "page": ""}, rows)
        # The clipboard registers its own opening shortcut; only its paste-stack shortcut is registered here.
        self.assertEqual([r for r in rows if r["tool"] == "clipboard"],
                         [{"tool": "clipboard", "shortcut": "next", "keys": "ctrl+option+shift+v", "page": "clipboard"}])
        with tempfile.TemporaryDirectory() as d:
            toolbox.publish(cfg, d, MAC)
            published = json.loads((Path(d) / "toolbox-mac.json").read_text(encoding="utf-8"))
        self.assertEqual(published["bindings"], rows)

    def test_win_hotkey_codes(self):
        self.assertEqual(toolbox.win_hotkey("ctrl+alt+d"), (0x4003, ord("D")))
        self.assertEqual(toolbox.win_hotkey("win+shift+left"), (0x400C, 0x25))
        self.assertEqual(toolbox.win_hotkey("ctrl+f12"), (0x4002, 0x7B))
        self.assertIsNone(toolbox.win_hotkey("off"))

    def test_open_tool(self):
        calls = []
        toolbox.register(toolbox.Tool(id="test-demo", name="Demo", opener=lambda cfg, action: calls.append(action)))
        self.assertEqual(toolbox.open_tool({}, "test-demo", "stack"), {"ok": True})
        self.assertEqual(calls, ["stack"])
        self.assertEqual(toolbox.open_tool({}, "clipboard"), {"ok": True, "page": "clipboard"})
        self.assertFalse(toolbox.open_tool({}, "test-snap")["ok"])  # off
        self.assertEqual(toolbox.open_tool({}, "missing")["error"], "Unknown tool.")

    def test_state_lists_core_shortcuts(self):
        state = toolbox.state({}, WIN)
        self.assertEqual(state["target_ms"], 100)
        self.assertIn("Open Capy Space", [c["name"] for c in state["core"]])
        clip = next(r for r in state["tools"] if r["id"] == "clipboard")
        self.assertEqual(clip["label"], "Ctrl+Shift+C")
        # The Mac menu-bar hub orders its tool grid by this, with Capy's own features in between.
        self.assertEqual(clip["order"], 10)
        orders = [r["order"] for r in state["tools"]]
        self.assertEqual(orders, sorted(orders))


if __name__ == "__main__":
    unittest.main()
