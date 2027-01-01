"""The mini bar's launcher (app/launcher.py): math, units, currencies, ranking, scopes and the Ask Capy fallback.
No network, desktop or database: every source is a fake."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import launcher as L
import toolbox

APPS = [{"name": "Safari", "path": "/Applications/Safari.app"},
        {"name": "Calculator", "path": "/System/Applications/Calculator.app"},
        {"name": "Visual Studio Code", "path": "/Applications/Visual Studio Code.app"},
        {"name": "Terminal", "path": "/System/Applications/Utilities/Terminal.app"}]


def sources(**kw):
    apps = L.Apps(scan=lambda: list(APPS))
    rates = L.Rates(None, fetch=lambda: {"USD": 1.1, "GBP": 0.85, "JPY": 160.0})
    rates.rates, rates.at = {"EUR": 1.0, "USD": 1.1, "GBP": 0.85, "JPY": 160.0}, time.time()
    return L.Sources(apps=apps, rates=rates, **kw)


class Math(unittest.TestCase):
    def test_arithmetic(self):
        cases = {"2+2": "4", "15% of 80": "12", "sqrt(16)*3": "12", "1,000 * 1.5": "1,500", "2^10": "1,024",
                 "10/3": "3.3333333333", "3 x 4": "12", "(1+2)*3=": "9", "pi*2": "6.2831853072", "50%": "0.5"}
        for q, want in cases.items():
            with self.subTest(q=q):
                self.assertEqual(L.calculate(q), want)

    def test_not_math(self):
        for q in ("42", "hello", "", "safari", "__import__('os')", "2**99999", "1/0", "a" * 500,
                  "().__class__", "open('x')"):
            with self.subTest(q=q):
                self.assertIsNone(L.calculate(q))


class Units(unittest.TestCase):
    def test_conversions(self):
        self.assertEqual(L.convert_units("5 km to miles"), ("3.1069 miles", "5 km"))
        self.assertEqual(L.convert_units("72 f to c"), ("22.22 °C", "72 °F"))
        self.assertEqual(L.convert_units("100 c in f"), ("212 °F", "100 °C"))
        self.assertEqual(L.convert_units("10 lbs in kg")[0], "4.5359 kg")
        self.assertEqual(L.convert_units("1 gib in mb")[0], "1,073.7418 mb")
        self.assertEqual(L.convert_units("2 hours to minutes")[0], "120 minutes")

    def test_mismatched_or_unknown(self):
        for q in ("5 km to kg", "5 bananas to apples", "km to miles", "100 usd to eur"):
            with self.subTest(q=q):
                self.assertIsNone(L.convert_units(q))

    def test_currency_parsing(self):
        self.assertEqual(L.parse_currency("100 usd in eur"), (100.0, "USD", "EUR"))
        self.assertEqual(L.parse_currency("$100 to €"), (100.0, "USD", "EUR"))
        self.assertEqual(L.parse_currency("50 euros to dollars"), (50.0, "EUR", "USD"))
        self.assertIsNone(L.parse_currency("5 km to miles"))
        self.assertIsNone(L.parse_currency("5 usd to usd"))


class Rates(unittest.TestCase):
    def test_fetches_in_background_and_caches(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "rates.json"
            r = L.Rates(path, fetch=lambda: {"USD": 1.25})
            r.get(wait=True)
            self.assertAlmostEqual(r.convert(125, "USD", "EUR"), 100)
            self.assertEqual(json.loads(path.read_text())["rates"]["USD"], 1.25)
            again = L.Rates(path, fetch=lambda: self.fail("cached rates are still fresh"))
            self.assertAlmostEqual(again.convert(1, "EUR", "USD"), 1.25)

    def test_never_fetches_while_shield_is_on(self):
        r = L.Rates(None, allowed=lambda: False, fetch=lambda: self.fail("fetched with Shield on"))
        self.assertIsNone(r.convert(1, "USD", "EUR"))
        item = L.search("100 usd to eur", L.Sources(rates=r))["items"][0]
        self.assertEqual(item["action"], {"type": "none"})
        self.assertIn("Capy Shield", item["title"])

    def test_converted_answer_comes_first(self):
        item = L.search("$110 to eur", sources())["items"][0]
        self.assertEqual((item["kind"], item["title"], item["action"]["text"]), ("calc", "100.00 EUR", "100.00"))


class Ranking(unittest.TestCase):
    def test_match_order(self):
        self.assertGreater(L.match_score("saf", "Safari"), L.match_score("code", "Visual Studio Code"))
        self.assertGreater(L.match_score("code", "Visual Studio Code"), L.match_score("vsc", "Visual Studio Code"))
        self.assertGreater(L.match_score("vsc", "Visual Studio Code"), L.match_score("isu", "Visual Studio Code"))
        self.assertEqual(L.match_score("xyz", "Safari"), 0)

    def test_apps_then_ask(self):
        items = L.search("calc", sources())["items"]
        self.assertEqual(items[0]["title"], "Calculator")
        self.assertEqual(items[0]["action"], {"type": "open", "path": "/System/Applications/Calculator.app"})
        self.assertEqual(items[-1]["kind"], "ask")
        self.assertEqual(items[-1]["action"], {"type": "ask", "q": "calc"})

    def test_math_beats_apps(self):
        items = L.search("2*21", sources())["items"]
        self.assertEqual((items[0]["title"], items[0]["action"]), ("42", {"type": "copy", "text": "42"}))

    def test_unknown_text_falls_through_to_ask(self):
        items = L.search("why is my wifi slow", sources())["items"]
        self.assertEqual([i["kind"] for i in items], ["ask"])

    def test_usage_lifts_what_you_pick(self):
        with tempfile.TemporaryDirectory() as d:
            usage = L.Usage(Path(d) / "usage.json")
            src = sources(usage=usage)
            self.assertEqual(L.search("t", src)["items"][0]["title"], "Terminal")
            for _ in range(5):
                usage.record("app:/Applications/Safari.app")
            self.assertEqual(L.Usage(Path(d) / "usage.json").data["app:/Applications/Safari.app"][0], 5)
            self.assertEqual(L.search("", src)["items"][0]["title"], "Safari")

    def test_at_most_nine_rows(self):
        many = [{"name": f"App {i}", "path": f"/Applications/App {i}.app"} for i in range(40)]
        src = L.Sources(apps=L.Apps(scan=lambda: many))
        items = L.search("app", src)["items"]
        self.assertEqual(len(items), L.MAX_ITEMS)
        self.assertEqual(items[-1]["kind"], "ask")


class Scopes(unittest.TestCase):
    def setUp(self):
        # Only the test tools below: real ones (window snapping's own "Fill the screen" command) would also match.
        toolbox.load()
        for tool in toolbox.tools():
            if tool.id not in ("clipboard", "launcher"):
                toolbox.unregister(tool.id)
                self.addCleanup(toolbox.register, tool)
        toolbox.register(toolbox.Tool(id="windows-test", name="Window snapping", commands=(
            toolbox.Command("windows-test.left", "Left Half", ("snap",), "left"),
            toolbox.Command("windows-test.max", "Maximize", (), "maximize"))))
        toolbox.register(toolbox.Tool(id="snippets-test", name="Snippets", commands=(
            toolbox.Command("snippets-test.sig", "Email signature", (";sig",), "sig"),)))
        toolbox.register(toolbox.Tool(id="off-test", name="Switched off", commands=(
            toolbox.Command("off-test.x", "Left Hidden", (), "x"),)))
        self.addCleanup(toolbox.unregister, "windows-test")
        self.addCleanup(toolbox.unregister, "snippets-test")
        self.addCleanup(toolbox.unregister, "off-test")
        self.cfg = {"toolbox": {"off-test": {"on": False}}}

    def test_keywords_narrow_the_list(self):
        self.assertEqual(L.split_scope("clip invoice"), ("clipboard", "invoice"))
        self.assertEqual(L.split_scope("f budget"), ("files", "budget"))
        self.assertEqual(L.split_scope("?weather"), ("ask", "weather"))
        self.assertEqual(L.split_scope("clip"), (None, "clip"))  # alone, it's just a word to match

    def test_tool_commands(self):
        items = L.search("left", sources(cfg=self.cfg))["items"]
        self.assertEqual(items[0]["action"], {"type": "tool", "tool": "windows-test", "command": "left"})
        self.assertEqual(items[0]["subtitle"], "Window snapping")
        self.assertNotIn("Left Hidden", [i["title"] for i in items])  # its tool is switched off
        win = L.search("win max", sources(cfg=self.cfg))["items"]
        self.assertEqual([i["title"] for i in win if i["kind"] == "command"], ["Maximize"])
        snip = L.search("snip sig", sources(cfg=self.cfg))["items"]
        self.assertEqual(snip[0]["action"]["tool"], "snippets-test")

    def test_launcher_is_a_toolbox_tool_on_the_mini_bar_keys(self):
        tool = toolbox.get("launcher")
        self.assertEqual(tool.config_keys, {"mac": "mac_minibar_hotkey", "win": "minibar_hotkey"})
        self.assertFalse(tool.managed)
        # Not ⌃⌥Space, which is macOS's "Select next source in Input menu".
        self.assertEqual(toolbox.hotkey({}, "launcher", toolbox.MAC), "ctrl+option+a")
        self.assertEqual(toolbox.hotkey({"mac_minibar_hotkey": "ctrl+option+space"}, "launcher", toolbox.MAC),
                         "ctrl+option+space")
        self.assertEqual(toolbox.hotkey({"minibar_hotkey": "ctrl+alt+k"}, "launcher", toolbox.WIN), "ctrl+alt+k")
        for platform in toolbox.PLATFORMS:  # listed once, as a tool, not again among the core shortcuts
            self.assertNotIn("mac_minibar_hotkey", toolbox.CORE[platform])
            self.assertNotIn("minibar_hotkey", toolbox.CORE[platform])

    def test_clipboard_only_when_given(self):
        clips = lambda q, n: [{"id": 7, "text": "invoice  2231\n total", "kind": "text", "app": "Mail"}]  # noqa: E731
        items = L.search("clip inv", sources(clips=clips))["items"]
        self.assertEqual(items, [{"id": "clip:7", "kind": "clip", "title": "invoice 2231 total",
                                  "subtitle": "Clipboard · Mail", "action": {"type": "clip", "id": 7}, "score": 0.9}])
        locked = L.search("clip inv", sources())["items"]
        self.assertEqual([i["kind"] for i in locked], ["ask"])

    def test_snippets_by_trigger_name_or_text(self):
        rows = [{"id": "a", "trigger": ";sig", "typed": ";sig", "name": "Email signature", "body": "Best,\nAlex", "uses": 1},
                {"id": "b", "trigger": ";home", "typed": ";home", "name": ";home", "body": "1 Main Street", "uses": 9}]
        find = lambda q: [i for i in L.search(q, sources(snippets=lambda: rows))["items"] if i["kind"] == "snippet"]  # noqa: E731
        self.assertEqual(find(";sig")[0]["action"], {"type": "snippet", "trigger": ";sig"})
        self.assertEqual(find("signature")[0]["title"], "Email signature")
        self.assertEqual(find("signature")[0]["subtitle"], "Snippet ;sig · Best, Alex")
        self.assertEqual([i["title"] for i in find("main street")], ["1 Main Street"])
        self.assertEqual(find("snip alex")[0]["id"], "snippet:a")
        self.assertEqual(find("clip sig"), [])
        self.assertEqual(find("budget"), [])

    def test_shots_of_the_same_window_are_told_apart_by_time(self):
        when = time.mktime((2027, 1, 1, 15, 42, 7, 0, 0, -1))
        rows = [{"id": str(i), "name": f"{i}.png", "path": f"/{i}.png", "snippet": "Mail Inbox [[invoice]]", "mtime": t}
                for i, t in enumerate((when, when + 9, when - 3600))]
        found = [i["subtitle"] for i in L.search("shot invoice", sources(shots=lambda q, n: rows))["items"]]
        self.assertEqual(sorted(found), ["Screenshot · Jan 1, 2027 at 2:42 PM", "Screenshot · Jan 1, 2027 at 3:42:07 PM",
                                         "Screenshot · Jan 1, 2027 at 3:42:16 PM"])

    def test_screenshots_by_their_words(self):
        asked = []
        path = "/Users/me/Pictures/Capy Screenshots/1.png"

        def shots(q, n):
            asked.append(q)
            return [{"id": 4, "name": "1.png", "snippet": "Your [[tracking]] number", "mtime": 0, "path": path}]
        row = next(i for i in L.search("tracking", sources(shots=shots))["items"] if i["kind"] == "shot")
        self.assertEqual((row["title"], row["action"]), ("Your tracking number", {"type": "open", "path": path}))
        self.assertEqual([i["kind"] for i in L.search("shot tracking", sources(shots=shots))["items"]], ["shot"])
        self.assertEqual(asked[-1], "tracking")
        path = None  # Capy Shield is on: it opens inside Capy
        row = L.search("shot tracking", sources(shots=shots))["items"][0]
        self.assertEqual(row["action"], {"type": "hub", "q": 'find the screenshot with "1"'})

    def test_files(self):
        files = lambda q, n: [{"name": "budget 2027.xlsx", "path": "/Users/me/Documents/budget 2027.xlsx"}]  # noqa: E731
        items = L.search("budget", sources(files=files))["items"]
        self.assertEqual(items[0]["action"], {"type": "open", "path": "/Users/me/Documents/budget 2027.xlsx"})

    def test_launcher_server_hides_private_sources_when_locked(self):
        with tempfile.TemporaryDirectory() as d:
            launch = L.Launcher(Path(d), shield_on=lambda: True)
            launch.apps = L.Apps(scan=lambda: list(APPS))
            clips = lambda q, n: [{"id": 1, "text": "secret", "kind": "text", "app": ""}]  # noqa: E731
            items = launch.search("clip secret", {}, unlocked=False, clips=clips)["items"]
            self.assertNotIn("clip", [i["kind"] for i in items])
            items = launch.search("clip secret", {}, unlocked=True, clips=clips)["items"]
            self.assertEqual(items[0]["kind"], "clip")


class LauncherRoute(unittest.TestCase):
    """GET /api/launcher over a real snippet file, with screenshots faked."""

    def ask(self, query, grant="g", shield=False):
        import getroutes
        import screenshots
        import shieldpolicy
        import snippetroutes
        with tempfile.TemporaryDirectory() as d:
            data, shot = Path(d), Path(d) / "shot.png"
            shot.write_bytes(b"x")
            box = snippetroutes.store(data)
            box.save({"trigger": ";mine", "name": "Quarterly signature", "body": "Best, {{Alex}}", "kind": "text", "enabled": True})
            hits = [{"id": 1, "name": "a.png", "snippet": "[[signature]] page", "mtime": 0, "match": "all"},
                    {"id": 2, "name": "b.png", "snippet": "other", "mtime": 0, "match": "some"}]
            env = SimpleNamespace(cfg={"screenshot_search": True}, utilities={"grant_id": lambda: grant})
            app = SimpleNamespace(DATA=data, closing=lambda c: c, db=lambda: self.fail("clips are covered above"))
            bar = L.Launcher(data, shield_on=lambda: True)
            bar.apps = L.Apps(scan=lambda: [])
            with patch.object(L, "instance", return_value=bar), patch.object(L, "mac_files", return_value=[]), \
                    patch.object(L, "settings_matches", return_value=[]), \
                    patch.object(screenshots, "enabled", return_value=True), \
                    patch.object(screenshots, "search", return_value=hits), \
                    patch.object(screenshots, "path_of", return_value=str(shot)), \
                    patch.object(shieldpolicy, "enabled", return_value=shield):
                return getroutes.launcher_search(query, env, app)["items"], str(shot)

    def test_finds_snippets_and_whole_matches_in_screenshots(self):
        items, shot = self.ask("snip quarterly")
        self.assertEqual(items[0]["action"], {"type": "snippet", "trigger": ";mine"})
        self.assertIn("Best, {Alex}", items[0]["subtitle"])  # as it will be typed, not {{Alex}}
        items, shot = self.ask("shot signature")
        self.assertEqual([i["action"] for i in items], [{"type": "open", "path": shot}])
        self.assertEqual(self.ask("shot signature", shield=True)[0][0]["action"]["type"], "hub")

    def test_locked_shows_neither(self):
        for query in ("snip signature", "shot signature"):
            self.assertFalse({"snippet", "shot"} & {i["kind"] for i in self.ask(query, grant=None)[0]})


class AppScan(unittest.TestCase):
    def test_finds_apps_and_skips_uninstallers(self):
        ext = ".app" if sys.platform == "darwin" else ".lnk" if sys.platform == "win32" else ".desktop"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "Tools").mkdir()
            for name in ("Notes", "Tools/Deep Tool", "Uninstall Notes"):
                p = root / (name + ext)
                p.mkdir() if ext == ".app" else p.write_text("")
            apps = L.scan_apps([(root, 2)])
            self.assertEqual([a["name"] for a in apps], ["Deep Tool", "Notes"])


class MacFiles(unittest.TestCase):
    def search(self, query, lines=()):
        with patch.object(L.subprocess, "run", return_value=SimpleNamespace(stdout="\n".join(lines))) as run:
            return L.mac_files(query, 2), run

    def test_asks_spotlight_for_word_starts(self):
        _, run = self.search('lease "24')
        self.assertEqual('kMDItemFSName == "lease*"cdw && kMDItemFSName == "\\"24*"cdw', run.call_args.args[0][-1])

    def test_blank_or_wildcard_only_runs_nothing(self):
        for q in ("", "  ", "**"):
            found, run = self.search(q)
            self.assertEqual([], found)
            run.assert_not_called()

    def test_skips_hidden_and_library_files_and_stops_at_the_limit(self):
        home = Path.home()
        found, _ = self.search("lease", [str(home / p) for p in
                                         ("Library/lease.txt", ".x/lease.txt", "a/lease.pdf", "lease 2.pdf", "lease 3.pdf")])
        self.assertEqual(["lease.pdf", "lease 2.pdf"], [f["name"] for f in found])


if __name__ == "__main__":
    unittest.main()
