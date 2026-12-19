"""The Windows tray's Tools submenu: every switched-on Toolbox tool, from GET /api/toolbox (app/tray.py)."""
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


def _load_tray():
    menu = types.SimpleNamespace(SEPARATOR="-")
    fake = types.SimpleNamespace(Menu=menu, MenuItem=lambda text, action, **kw: (text, action, kw), Icon=object)
    with mock.patch.dict(sys.modules, {"pystray": fake}), mock.patch.dict(os.environ, {"LOCALAPPDATA": "/tmp"}):
        sys.modules.pop("tray", None)
        import tray
        return tray


class TrayToolsTests(unittest.TestCase):
    def test_rows_keep_switched_on_tools_in_order(self):
        tray = _load_tray()
        reply = {"tools": [
            {"id": "launcher", "name": "Launcher", "on": True, "label": "Ctrl+Alt+A"},
            {"id": "clipboard", "name": "Clipboard", "on": True, "label": "Ctrl+Shift+C"},
            {"id": "dropshelf", "name": "Drop shelf", "on": False, "label": "Off"},
            {"id": "keep-awake", "name": "Keep awake", "on": True, "label": "Off"},
            "junk", {"name": "no id", "on": True},
        ]}
        rows = tray.Supervisor.tool_rows(reply)
        self.assertEqual([r["id"] for r in rows], ["launcher", "keep-awake"])
        self.assertEqual(tray.Supervisor.tool_rows(None), [])
        self.assertEqual(tray.Supervisor.tool_rows({"error": "locked"}), [])
        self.assertEqual(tray.Supervisor.tool_title(rows[0]), "Launcher\tCtrl+Alt+A")
        self.assertEqual(tray.Supervisor.tool_title(rows[1]), "Keep awake")
        self.assertEqual(tray.Supervisor.tool_title({"id": "x", "name": "Fix & convert"}), "Fix && convert")

    def test_items_wait_for_the_service_then_list_tools(self):
        tray = _load_tray()
        sup = tray.Supervisor()
        self.assertFalse(sup.tool_items()[0][2]["enabled"])
        sup.tools = [{"id": "snippets", "name": "Text snippets", "on": True, "label": "Off"}]
        items = sup.tool_items()
        self.assertEqual(items[0][0], "Text snippets")
        self.assertEqual(items[-1][0], "Customize tools…")


if __name__ == "__main__":
    unittest.main()
