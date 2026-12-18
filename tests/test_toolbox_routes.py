"""Settings › Toolbox over HTTP: read, save with a clash check, publish the shortcuts file, and open a tool."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_clipstack_routes import PasteStackRoutes, mr  # noqa: E402

import toolbox  # noqa: E402


class ToolboxRoutes(PasteStackRoutes):
    def setUp(self):
        super().setUp()
        self.saved = {}
        self.enterContext(patch.object(mr, "_persist_prefs", side_effect=lambda cfg, ch: (cfg.update(ch), self.saved.update(ch))))
        self.enterContext(patch.object(mr, "IS_WINDOWS", False))
        self.enterContext(patch.object(toolbox, "platform_name", return_value=toolbox.MAC))

    def test_paste_stack_is_per_unlock_and_pops_in_order(self):
        pass  # covered by the parent class

    def test_read_save_and_open(self):
        status, state = self.request("GET", "toolbox")
        self.assertEqual(status, 200)
        clip = next(t for t in state["tools"] if t["id"] == "clipboard")
        self.assertEqual((clip["hotkey"], clip["label"]), ("ctrl+option+v", "⌃⌥V"))

        status, state = self.request("POST", "toolbox", {"tools": {"clipboard": {"hotkey": "cmd+space"}}})
        self.assertIn("Spotlight", state["error"])
        self.assertEqual(self.saved, {})

        status, state = self.request("POST", "toolbox", {"tools": {"clipboard": {"hotkey": "ctrl+option+c",
                                                                                 "shortcuts": {"next": "off"}}}})
        self.assertNotIn("error", state)
        self.assertEqual(self.saved["mac_clipboard_hotkey"], "ctrl+option+c")  # its existing key
        published = json.loads((mr.DATA / "toolbox-mac.json").read_text(encoding="utf-8"))
        self.assertEqual([b for b in published["bindings"] if b["tool"] == "clipboard"], [])

        self.assertEqual(self.request("POST", "toolbox/clipboard/open", {}), (200, {"ok": True, "page": "clipboard"}))
        self.assertEqual(self.request("POST", "toolbox/nope/open", {})[0], 404)
        self.assertEqual(self.request("POST", "toolbox/Bad!/open", {})[0], 404)
        self.request("POST", "toolbox", {"tools": {"clipboard": {"on": False}}})
        self.assertEqual(self.request("POST", "toolbox/clipboard/open", {})[0], 409)
