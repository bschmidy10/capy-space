"""The window switcher's Toolbox entry (app/toolbox_tools/switcher.py). The switcher itself is the Mac app's
(WindowSwitcher.swift); its list, selection and layout rules are tested in macos/Tests/CapyCoreTests."""
import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import toolbox  # noqa: E402

MAC, WIN = toolbox.MAC, toolbox.WIN


class WindowSwitcherTool(unittest.TestCase):
    def setUp(self):
        toolbox.load()

    def test_registered_for_the_mac_only_on_option_tab(self):
        tool = toolbox.get("switcher")
        self.assertIsNotNone(tool)
        self.assertEqual(tool.platforms, (MAC,))
        self.assertNotIn("switcher", [t.id for t in toolbox.tools(WIN)])
        self.assertEqual(toolbox.hotkey({}, "switcher", MAC), "option+tab")
        self.assertEqual(toolbox.label("option+tab", MAC), "⌥Tab")
        self.assertEqual(toolbox.shortcuts({}, "switcher", MAC),
                         {"previous": "option+shift+tab", "app_windows": "option+`"})

    def test_default_keys_clash_with_nothing(self):
        mine = [c for c in toolbox.clashes({}, MAC) if c["id"] == "switcher" or c.get("with_id") == "switcher"]
        self.assertEqual(mine, [])
        self.assertIsNone(toolbox.reserved("option+tab", MAC))

    def test_the_app_registers_all_three_and_none_when_off(self):
        rows = [b for b in toolbox.bindings({}, MAC) if b["tool"] == "switcher"]
        self.assertEqual({(b["shortcut"], b["keys"]) for b in rows},
                         {("", "option+tab"), ("previous", "option+shift+tab"), ("app_windows", "option+`")})
        off = {"toolbox": {"switcher": {"on": False}}}
        self.assertEqual([b for b in toolbox.bindings(off, MAC) if b["tool"] == "switcher"], [])

    def test_launcher_opens_it_in_the_app(self):
        self.assertEqual(toolbox.open_tool({}, "switcher"), {"ok": True, "native": "switcher", "shortcut": ""})
        titles = [c.title for t, c in toolbox.commands({}, MAC) if t.id == "switcher"]
        self.assertEqual(titles, ["Switch windows"])


if __name__ == "__main__":
    unittest.main()
