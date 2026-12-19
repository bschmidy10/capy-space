"""Moving a Toolbox setup between a Mac and a PC (app/toolboxsetup.py): export, preview, import, and the routes."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import snippets  # noqa: E402
import toolbox  # noqa: E402
import toolboxsetup as ts  # noqa: E402
import windowlayouts as wl  # noqa: E402

MAC, WIN = toolbox.MAC, toolbox.WIN

# data/window-layouts.json as the Mac app writes it (Swift Codable: CGRect as [[x, y], [w, h]], ISO dates).
MAC_LAYOUTS = {"layouts": [{
    "id": "A1", "name": "Built-in Display + Studio Display", "displays": ["laptop-uuid", "studio-uuid"],
    "saved": "2026-12-01T09:30:00Z",
    "windows": [
        {"app": "com.google.Chrome", "appName": "Google Chrome", "title": "Inbox", "display": "studio-uuid",
         "frame": [[0, 0], [0.5, 1]]},
        {"app": "com.tinyspeck.slackmacgap", "appName": "Slack", "title": "", "display": "laptop-uuid",
         "frame": [[0, 0], [1, 1]]},
        {"app": "com.apple.Notes", "appName": "Notes", "title": "Groceries", "display": "laptop-uuid",
         "frame": [[0.1, 0.1], [0.3, 0.3]]},
    ]}]}


def persist(cfg, changes):
    cfg.update(json.loads(json.dumps(changes)))  # what myrecall._persist_prefs does, without the file


class TranslateTests(unittest.TestCase):
    def test_keys_pair_up_the_way_capys_defaults_do(self):
        self.assertEqual(ts.translate("ctrl+option+v", MAC, WIN), "ctrl+alt+v")
        self.assertEqual(ts.translate("cmd+shift+k", MAC, WIN), "shift+win+k")
        self.assertEqual(ts.translate("ctrl+alt+shift+v", WIN, MAC), "ctrl+option+shift+v")
        self.assertEqual(ts.translate("win+alt+j", WIN, MAC), "option+cmd+j")
        self.assertEqual(ts.translate("off", MAC, WIN), "off")
        self.assertIsNone(ts.translate("copilot", WIN, MAC))
        self.assertIsNone(ts.translate("nonsense", MAC, WIN))
        # Each direction undoes the other.
        for spec in ("ctrl+option+left", "option+cmd+f5", "ctrl+shift+cmd+return"):
            self.assertEqual(ts.translate(ts.translate(spec, MAC, WIN), WIN, MAC), spec)

    def test_apps_match_across_systems(self):
        self.assertEqual(ts.map_app("com.google.Chrome", MAC, WIN), "chrome.exe")
        self.assertEqual(ts.map_app("Chrome.EXE", WIN, MAC), "com.google.Chrome")
        self.assertIsNone(ts.map_app("com.apple.Notes", MAC, WIN))
        self.assertEqual(ts.map_app("com.apple.Notes", MAC, MAC), "com.apple.Notes")


class SetupTests(unittest.TestCase):
    def setUp(self):
        toolbox.load()
        self.enterContext(patch.object(tempfile, "tempdir", None))  # another suite may leave it pointing at a removed folder
        self.mac = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.win = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def mac_setup(self):
        cfg = {"mac_clipboard_hotkey": "ctrl+option+c",                       # a tool with its own config key
               "toolbox": {"screenshot": {}, "keep-awake": {"on": True, "mac": "ctrl+option+k"},
                           "snap": {"keys": {"left_half": {"mac": "ctrl+option+j"}}}},
               "mac_captions_hotkey": "ctrl+option+t"}                        # one of Capy's own
        store = snippets.Store(self.mac)
        store.save({"trigger": ";addr", "name": "Address", "body": "1 Main St"})
        store.save({**next(s for s in store.load()["snippets"] if s["trigger"] == ";sig"), "body": "Cheers,\nBrendan"})
        (self.mac / "window-layouts.json").write_text(json.dumps(MAC_LAYOUTS), encoding="utf-8")
        return cfg

    def test_export_holds_only_what_was_changed(self):
        doc = ts.export(self.mac_setup(), self.mac, MAC)
        self.assertEqual((doc["format"], doc["version"], doc["from"]), (ts.FORMAT, 1, MAC))
        tools = doc["shortcuts"]["tools"]
        self.assertEqual(tools["clipboard"], {"on": True, "mac": "ctrl+option+c"})
        self.assertEqual(tools["keep-awake"], {"on": True, "mac": "ctrl+option+k"})
        self.assertEqual(tools["snap"]["shortcuts"], {"left_half": {"mac": "ctrl+option+j"}})
        self.assertNotIn("window-layouts", tools)  # a Windows-only tool's switch means nothing on a Mac
        self.assertEqual(doc["shortcuts"]["core"], {MAC: {"mac_captions_hotkey": "ctrl+option+t"}})
        triggers = [s["trigger"] for s in doc["snippets"]["items"]]
        self.assertIn(";addr", triggers)
        self.assertNotIn("id", doc["snippets"]["items"][0])
        layout = doc["layouts"][0]
        self.assertEqual(layout["windows"][0]["frame"], [0, 0, 0.5, 1])
        self.assertTrue(layout["windows"][1]["maximized"])
        self.assertEqual(layout["windows"][0]["app_name"], "Google Chrome")
        json.dumps(doc)  # the file is plain JSON

    def test_mac_setup_imports_on_a_pc(self):
        doc = json.loads(json.dumps(ts.export(self.mac_setup(), self.mac, MAC)))
        cfg = {"toolbox": {"window-layouts": {"on": False}}}
        before = json.loads(json.dumps(cfg))
        preview = ts.preview(cfg, self.win, WIN, doc)
        self.assertEqual(cfg, before)  # a preview changes nothing
        self.assertFalse((self.win / "window-layouts.json").exists())
        self.assertTrue(preview["cross"])

        result = ts.apply(cfg, self.win, WIN, doc, persist)
        self.assertEqual(cfg["clipboard_hotkey"], "ctrl+alt+c")
        self.assertEqual(toolbox.hotkey(cfg, "keep-awake", WIN), "ctrl+alt+k")
        self.assertEqual(cfg["captions_hotkey"], "ctrl+alt+t")  # Capy's own, paired by name
        self.assertFalse(toolbox.is_on(cfg, "window-layouts"))  # the Mac file says nothing about it
        # The Mac's own choices ride along, so exporting from this PC carries them back exactly.
        self.assertEqual(cfg["mac_clipboard_hotkey"], "ctrl+option+c")
        self.assertEqual(ts.export(cfg, self.win, WIN)["shortcuts"]["tools"]["clipboard"],
                         {"on": True, "mac": "ctrl+option+c", "win": "ctrl+alt+c"})
        skipped = {s["id"]: s["reason"] for s in result["shortcuts"]["skipped"]}
        self.assertEqual(skipped, {"snap": "not available on this computer"})

        mine = {s["trigger"]: s for s in snippets.Store(self.win).load()["snippets"]}
        self.assertEqual(mine[";addr"]["body"], "1 Main St")
        self.assertEqual(mine[";sig"]["body"], "Cheers,\nBrendan")
        self.assertEqual((result["snippets"]["added"], result["snippets"]["replaced"]), (1, 1))

        layouts = wl.Store(self.win / "window-layouts.json").load()  # readable by the Windows app
        self.assertEqual(len(layouts), 1)
        self.assertEqual([w["app"] for w in layouts[0]["windows"]], ["chrome.exe", "slack.exe"])
        self.assertEqual(layouts[0]["windows"][0]["frame"], [0, 0, 0.5, 1])
        self.assertEqual(result["layouts"]["apps_missing"], ["Notes"])
        self.assertIn("Imported 3 shortcuts, 2 snippets and 1 window layout.", result["message"])

        # Importing the same file again changes nothing.
        again = ts.apply(cfg, self.win, WIN, doc, persist)
        self.assertEqual(again["message"].split(" Skipped")[0], "Imported 1 window layout.")
        self.assertEqual(len(wl.Store(self.win / "window-layouts.json").load()), 1)  # replaced, not doubled

    def test_a_shortcut_that_would_clash_is_skipped_not_forced(self):
        doc = {"format": ts.FORMAT, "version": 1, "from": MAC, "shortcuts": {"tools": {
            "keep-awake": {"mac": "ctrl+option+q"},    # Ctrl+Alt+Q is Click to Do on a PC
            "dropshelf": {"mac": "cmd+d"},             # Win+D shows the desktop
            "filefix": {"mac": "ctrl+option+y"}}}}
        cfg = {}
        result = ts.apply(cfg, self.win, WIN, doc, persist, parts=["shortcuts"])
        skipped = {s["id"]: s for s in result["shortcuts"]["skipped"]}
        self.assertEqual(skipped["keep-awake"]["reason"], "already used by Click to Do")
        self.assertEqual(skipped["dropshelf"]["reason"], "already used by Show desktop")
        self.assertEqual(toolbox.hotkey(cfg, "keep-awake", WIN), "off")
        self.assertEqual(toolbox.hotkey(cfg, "filefix", WIN), "ctrl+alt+y")
        self.assertEqual(toolbox.clashes(cfg, WIN), toolbox.clashes({}, WIN))  # nothing new
        self.assertIn("Skipped 2 shortcuts", result["message"])

    def test_pc_layouts_are_written_the_way_the_mac_app_reads_them(self):
        (self.win / "window-layouts.json").write_text(json.dumps({"layouts": [wl.capture(
            [{"app": "msedge.exe", "app_name": "msedge", "title": "News", "frame": [0, 0, 960, 1040], "maximized": False},
             {"app": "notepad.exe", "app_name": "notepad", "title": "x", "frame": [0, 0, 100, 100]}],
            [{"id": "DISPLAY1", "name": "Dell", "work": [0, 0, 1920, 1040]}])]}), encoding="utf-8")
        doc = ts.export({}, self.win, WIN)
        (self.mac / "window-layouts.json").write_text(json.dumps(MAC_LAYOUTS), encoding="utf-8")
        ts.apply({}, self.mac, MAC, doc, persist, parts=["layouts"])
        saved = json.loads((self.mac / "window-layouts.json").read_text(encoding="utf-8"))["layouts"]
        self.assertEqual(len(saved), 2)  # the Mac's own layout is kept
        mine = next(x for x in saved if x["displays"] == ["DISPLAY1"])
        self.assertEqual(mine["windows"], [{"app": "com.microsoft.edgemac", "appName": "msedge", "title": "News",
                                            "display": "DISPLAY1", "frame": [[0.0, 0.0], [0.5, 1.0]]}])
        self.assertRegex(mine["saved"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")  # Swift's .iso8601 strategy
        self.assertEqual(set(mine), {"id", "name", "displays", "windows", "saved"})
        kept = next(x for x in saved if x["id"] == "A1")
        self.assertEqual(kept["windows"][0]["frame"], [[0, 0], [0.5, 1]])

    def test_only_the_chosen_parts_are_imported(self):
        doc = ts.export(self.mac_setup(), self.mac, MAC)
        cfg = {}
        result = ts.apply(cfg, self.win, WIN, doc, persist, parts=["snippets"])
        self.assertEqual(cfg, {})
        self.assertFalse((self.win / "window-layouts.json").exists())
        self.assertEqual(result["message"], "Imported 2 snippets.")

    def test_files_that_arent_a_setup_are_refused(self):
        for doc, words in (({}, "isn’t a Capy Toolbox setup"), ([], "isn’t a Capy Toolbox setup"),
                           ({"format": ts.FORMAT, "version": 9, "from": MAC}, "newer Capy"),
                           ({"format": ts.FORMAT, "version": 1, "from": "linux"}, "which computer")):
            with self.assertRaisesRegex(ts.SetupError, words):
                ts.preview({}, self.win, WIN, doc)

    def test_damaged_parts_are_left_out(self):
        doc = {"format": ts.FORMAT, "version": 1, "from": MAC,
               "shortcuts": {"tools": {"clipboard": "x", "nope": {"mac": "ctrl+option+z"}}, "core": []},
               "snippets": {"items": [{"trigger": "x"}, "y", {"trigger": ";ok", "body": "fine"}]},
               "layouts": [{"displays": "x"}, {"displays": ["d"], "windows": [{"app": "com.google.Chrome", "frame": "x"}]}]}
        result = ts.apply({}, self.win, WIN, doc, persist)
        self.assertEqual(result["snippets"]["invalid"], 2)
        self.assertEqual(result["layouts"]["added"], 0)
        self.assertEqual(result["shortcuts"]["skipped"], [{"id": "nope", "name": "nope", "reason": "not in this version of Capy"}])

    def test_snippet_merge_keeps_ids_and_the_limit(self):
        store = snippets.Store(self.win)
        sig = next(s for s in store.load()["snippets"] if s["trigger"] == ";sig")
        with patch.object(snippets, "MAX_SNIPPETS", len(snippets.DEFAULTS) + 1):
            done = store.merge([{"trigger": ";sig", "body": "Thanks"}, {"trigger": ";a1", "body": "a"},
                                {"trigger": ";a2", "body": "b"}])
        self.assertEqual(done, 2)
        mine = {s["trigger"]: s for s in store.load()["snippets"]}
        self.assertEqual((mine[";sig"]["id"], mine[";sig"]["body"]), (sig["id"], "Thanks"))
        self.assertIn(";a1", mine)
        self.assertNotIn(";a2", mine)


class SetupRoutes(unittest.TestCase):
    def test_export_download_and_import_over_http(self):
        from test_toolbox_routes import ToolboxRoutes, mr

        class Routes(ToolboxRoutes):
            def runTest(inner):
                status, doc = inner.request("GET", "toolbox/export")
                inner.assertEqual(status, 200)
                inner.assertEqual(doc["from"], MAC)
                with __import__("contextlib").closing(__import__("http.client").client.HTTPConnection(*inner.addr, timeout=3)) as c:
                    c.request("GET", "/api/toolbox/export", headers=inner.headers)
                    response = c.getresponse()
                    response.read()
                    inner.assertRegex(response.getheader("Content-Disposition"), r'attachment; filename="capy-toolbox-\d{4}-\d\d-\d\d\.json"')

                doc["shortcuts"]["tools"]["keep-awake"] = {"win": "ctrl+alt+f9"}
                status, reply = inner.request("POST", "toolbox/import", {"setup": doc})
                inner.assertEqual(status, 200)
                inner.assertEqual(reply["preview"]["shortcuts"]["changed"][0]["keys"], "ctrl+option+f9")
                inner.assertEqual(inner.saved, {})

                status, reply = inner.request("POST", "toolbox/import", {"setup": doc, "apply": True, "parts": ["shortcuts"]})
                inner.assertEqual(status, 200)
                inner.assertEqual(inner.saved["toolbox"]["keep-awake"]["mac"], "ctrl+option+f9")
                tool = next(t for t in reply["toolbox"]["tools"] if t["id"] == "keep-awake")
                inner.assertEqual(tool["hotkey"], "ctrl+option+f9")
                published = json.loads((mr.DATA / "toolbox-mac.json").read_text(encoding="utf-8"))
                inner.assertIn("ctrl+option+f9", [b["keys"] for b in published["bindings"]])

                inner.assertEqual(inner.request("POST", "toolbox/import", {"setup": {"format": "x"}})[0], 400)
                inner.assertEqual(inner.request("POST", "toolbox/import", {"setup": doc, "parts": ["files"]})[0], 400)

        result = unittest.TestResult()
        with patch.object(tempfile, "tempdir", None):
            Routes().run(result)
        self.assertEqual(result.errors + result.failures, [])


if __name__ == "__main__":
    unittest.main()
