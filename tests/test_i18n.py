"""UI text: the message catalog stays current, translations keep their placeholders, and the runtime translates."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "app" / "web"
NODE = shutil.which("node")

RUNTIME = r"""
const fs = require("fs"), vm = require("vm");
const store = {capyLang: process.argv[1]};
const context = vm.createContext({localStorage: {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; },
  removeItem: k => { delete store[k]; }}, navigator: {languages: ["en-US"]}, Intl});
context.globalThis = context;
vm.runInContext(fs.readFileSync(process.argv[2], "utf8") + "\n;globalThis.T=T;globalThis.Tn=Tn;globalThis.TH=TH;", context);
const run = code => vm.runInContext(code, context);
run(`CapyI18n.add("fr", {"Pause history": "Suspendre l’historique", "Unlock with {method}": "Déverrouiller avec {method}",
  "{count} tool": {"one": "{count} outil", "other": "{count} outils"}, "Save": ""});
  CapyI18n.add("ru", {"{count} tool": {"one": "{count} инструмент", "few": "{count} инструмента", "many": "{count} инструментов"}});`);
const out = {lang: run("CapyI18n.lang"), languages: run("CapyI18n.languages()")};
for (const [name, code] of Object.entries({
  pause: 'T("Pause history")', unlock: 'T("Unlock with {method}", {method: "Touch ID"})', missing: 'T("Not now")',
  empty: 'T("Save")', one: 'Tn(1, "{count} tool", "{count} tools")', many: 'Tn(5, "{count} tool", "{count} tools")',
  html: 'TH("Unlock with {method}", {method: "<b>"})', unknown: 'T("Shortcut {number}")',
})) out[name] = run(code);
run('CapyI18n.choose("ru")');
out.ru = [1, 3, 5].map(n => run(`Tn(${n}, "{count} tool", "{count} tools")`));
process.stdout.write(JSON.stringify(out));
"""

# Which translation each system language list picks, with the bundled translations.js loaded.
MATCH = r"""
const fs = require("fs"), vm = require("vm");
const [i18n, bundle, lists] = process.argv.slice(1);
process.stdout.write(JSON.stringify(JSON.parse(lists).map(languages => {
  const context = vm.createContext({localStorage: {getItem: () => null}, navigator: {languages}, Intl});
  context.globalThis = context;
  vm.runInContext(fs.readFileSync(i18n, "utf8") + "\n" + fs.readFileSync(bundle, "utf8"), context);
  return vm.runInContext("[CapyI18n.lang, T('Pause history')]", context);
})));
"""

PSEUDO_SHELL = r"""
const {chromium} = require("playwright"), fs = require("fs"), path = require("path"), assert = require("assert");
const [executablePath, web] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({executablePath, headless: true, args: ["--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const context = await browser.newContext({offline: true, serviceWorkers: "block"});
    const page = await context.newPage(), errors = [];
    page.on("pageerror", e => errors.push(String(e)));
    const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
    await context.route("**/*", route => {
      const url = new URL(route.request().url()), asset = url.pathname.slice(1);
      if (url.origin !== "https://shell.invalid") return route.abort();
      if (!asset) return route.fulfill({contentType: "text/html", body: html});
      if (fs.existsSync(path.join(web, asset))) return route.fulfill({path: path.join(web, asset)});
      return route.abort();
    });
    await page.addInitScript(() => {
      localStorage.capyLang = "qps-ploc"; localStorage.mrOnboarded = "1";
      Object.defineProperty(Navigator.prototype, "platform", {get: () => "Win32"});
      window.fetch = async (input, init = {}) => {
        const pathname = new URL(input, location.href).pathname;
        if (pathname === "/api/status") return Response.json({ui_version: 1, platform: "windows",
          lock: {locked: false, method: "Windows Hello"}, shield: {healthy: true, enabled: true}, frames: 0, power: {}});
        return Response.json(pathname === "/api/rewind" ? {frames: []} : pathname === "/api/hub/inbox" ? [] : {});
      };
    });
    await page.goto("https://shell.invalid/?view=tools");
    await page.locator("#toolsTitle").waitFor();
    const read = () => page.evaluate(() => ({
      lang: document.documentElement.lang,
      nav: document.querySelector('#appNav [data-nav="timeline"] .lbl').textContent,
      label: document.querySelector("#q").getAttribute("aria-label"),
      title: document.querySelector("#workspaceTitle").textContent,
      heading: document.querySelector("#toolsTitle").textContent,
      search: document.querySelector("#toolsSearch").placeholder,
    }));
    const seen = await read();
    assert.equal(seen.lang, "en");
    for (const [name, text] of Object.entries(seen))
      if (name !== "lang") assert.match(text, /^\[.*·+\]$/u, `${name} should be pseudo-translated: ${text}`);
    assert.match(seen.nav, /^\[Sçrééñ hístórý·+\]$/u);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def placeholders(text):
    return sorted(re.findall(r"\{(\w+)\}", text))


class Catalog(unittest.TestCase):
    def test_catalog_and_bundle_are_current(self):
        run = subprocess.run([sys.executable, str(ROOT / "tools" / "i18n_extract.py"), "--check"],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)

    def test_catalog_lists_shell_and_script_text(self):
        messages = json.loads((WEB / "locales" / "messages.json").read_text(encoding="utf-8"))["messages"]
        self.assertIn("index.html", messages["Screen history"]["where"])
        self.assertIn("ui.js", messages["Screen history"]["where"])
        self.assertEqual(messages["{count} tool"]["plural"], "{count} tools")
        self.assertNotIn("<", "".join(messages), "markup leaked into a message")

    def test_translations_keep_placeholders(self):
        messages = json.loads((WEB / "locales" / "messages.json").read_text(encoding="utf-8"))["messages"]
        for path in (WEB / "locales").glob("*.json"):
            if path.name == "messages.json":
                continue
            for source, translated in json.loads(path.read_text(encoding="utf-8")).items():
                with self.subTest(language=path.stem, message=source):
                    forms = translated.values() if isinstance(translated, dict) else [translated]
                    for form in filter(None, forms):
                        self.assertEqual(placeholders(form), placeholders(source))
                    if isinstance(translated, dict):
                        self.assertIn("plural", messages.get(source, {}), "plural forms for a message that has none")


@unittest.skipUnless(NODE, "Requires Node")
class Runtime(unittest.TestCase):
    def run_runtime(self, language):
        run = subprocess.run([NODE, "-e", RUNTIME, language, str(WEB / "i18n.js")],
                             capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_english_is_the_source_text(self):
        out = self.run_runtime("en")
        self.assertEqual(out["lang"], "en")
        self.assertEqual(out["pause"], "Pause history")
        self.assertEqual(out["unlock"], "Unlock with Touch ID")
        self.assertEqual((out["one"], out["many"]), ("1 tool", "5 tools"))
        self.assertEqual(out["unknown"], "Shortcut {number}")

    def test_translation_with_fallback_and_plurals(self):
        out = self.run_runtime("fr")
        self.assertEqual(out["lang"], "fr")
        self.assertEqual(out["pause"], "Suspendre l’historique")
        self.assertEqual(out["unlock"], "Déverrouiller avec Touch ID")
        self.assertEqual(out["missing"], "Not now")  # untranslated text falls back to English
        self.assertEqual(out["empty"], "Save")
        self.assertEqual((out["one"], out["many"]), ("1 outil", "5 outils"))
        self.assertEqual(out["html"], "Déverrouiller avec &lt;b&gt;")
        self.assertEqual(out["ru"], ["1 инструмент", "3 инструмента", "5 инструментов"])

    def test_system_language_picks_the_closest_translation(self):
        lists = [["de-DE"], ["pt-BR"], ["pt-PT"], ["zh-CN"], ["zh-Hans-CN"], ["zh-TW", "ja-JP"], ["ko-KR", "fr-CA"],
                 ["en-GB", "de-DE"], ["ko-KR"]]
        run = subprocess.run([NODE, "-e", MATCH, str(WEB / "i18n.js"), str(WEB / "translations.js"), json.dumps(lists)],
                             capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        picked = [lang for lang, _ in json.loads(run.stdout)]
        # pt-PT gets the Brazilian translation (closest there is); zh-TW skips Simplified Chinese for the next language.
        self.assertEqual(picked, ["de", "pt-BR", "pt-BR", "zh-Hans", "zh-Hans", "ja", "fr", "en", "en"])
        self.assertEqual(json.loads(run.stdout)[0][1], "Verlauf pausieren")

    def test_pseudo_language_marks_every_string(self):
        out = self.run_runtime("qps-ploc")
        self.assertEqual(out["lang"], "qps-ploc")
        self.assertRegex(out["pause"], r"^\[Páúsé híst.*·+\]$")
        self.assertRegex(out["unlock"], r"^\[Úñlóçk wíth Touch ID·+\]$")


class PseudoShell(unittest.TestCase):
    """The static shell and the scripts' text both go through the runtime, with no page errors."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(Path(__file__).parent))
        import test_capyplugins_ui as browser_fixture
        cls.runtime = browser_fixture.PluginsBrowserTests
        cls.runtime.setUpClass()

    def test_pseudo_language_reaches_shell_and_tools(self):
        run = subprocess.run([self.runtime.node, "-", self.runtime.config["browser"], str(WEB)], input=PSEUDO_SHELL,
                             env=self.runtime.env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
