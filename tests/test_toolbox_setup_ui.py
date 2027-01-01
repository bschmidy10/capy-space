"""Settings › Toolbox › Move your setup (app/web/toolbox.js) in a fresh, offline browser: choose a file, see what
it would change, pick parts, import. CAPY_SHOT=<path>.png also saves screenshots of the preview, light and dark."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_toolbox_ui import browser_config  # noqa: E402

BROWSER_TEST = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));

const STATE = {platform: "win", target_ms: 100, failed: [], clashes: [], core: [], tools: [
  {id: "clipboard", name: "Clipboard", summary: "Search everything you copied.", on: true, hotkey: "ctrl+shift+c",
   default: "ctrl+shift+c", label: "", managed: false, page: "clipboard", shortcuts: [], commands: []}]};
const PREVIEW = {from: "mac", to: "win", cross: true, parts: ["shortcuts", "snippets", "layouts"],
  shortcuts: {changed: [{id: "clipboard", name: "Clipboard", keys: "ctrl+alt+c", label: "Ctrl+Alt+C"},
                        {id: "keep-awake", name: "Keep awake", on: true}],
              skipped: [{id: "dropshelf", name: "Drop shelf", keys: "win+d", label: "Win+D", reason: "already used by Show desktop"}]},
  snippets: {added: 3, replaced: 1, same: 6, invalid: 0},
  layouts: {added: 1, replaced: 0, windows: 4, dropped: 1, apps_missing: ["Notes"]}};
const SETUP = {format: "capy-toolbox-setup", version: 1, from: "mac", shortcuts: {}, snippets: {items: []}, layouts: []};

(async () => {
  const browser = await chromium.launch({executablePath: cfg.browser, headless: true, args: ["--no-sandbox"]});
  try {
    for (const dark of cfg.shot ? [false, true] : [false]) {
      const page = await browser.newPage({colorScheme: dark ? "dark" : "light", deviceScaleFactor: cfg.shot ? 2 : 1,
                                          viewport: {width: 760, height: 900}});
      const errors = [];
      page.on("pageerror", e => errors.push(e.message));
      await page.setContent(`<main><section id="preferences"><div class="settings-layout"><div id="prefGroups">
        <section class="pref-group"><h2>Toolbox</h2><div class="pref-body" id="toolboxBox"></div></section>
        </div></div></section></main>`);
      await page.evaluate(dark => { document.documentElement.dataset.theme = dark ? "dark" : "light"; }, dark);
      await page.addStyleTag({content: cfg.css});
      await page.evaluate(({state, preview}) => {
        window.navRevision = 1;
        window.esc = s => String(s ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
        window.api = async () => structuredClone(state);
        window.imports = [];
        window.fetch = async (path, opt) => {
          const body = JSON.parse(opt.body);
          window.imports.push({path, body});
          const reply = !body.setup?.format ? {error: "That file isn’t a Capy Toolbox setup. Export one from Settings › Toolbox."}
            : body.apply ? {import: {message: "Imported 1 shortcut and 4 snippets."}, toolbox: structuredClone(state)}
            : {preview};
          return {ok: !reply.error, json: async () => reply};
        };
      }, {state: STATE, preview: PREVIEW});
      await page.addScriptTag({content: 'window.T = text => text;'});
      await page.addScriptTag({path: require("path").join(require("path").dirname(cfg.script), "shortcutfield.js")});
      await page.addScriptTag({path: cfg.script});
      await page.evaluate(() => renderToolbox(document.querySelector("#toolboxBox"), 1));
      await page.waitForSelector("#toolboxImportPick", {state: "attached"});

      // Export is a plain download of the server's file.
      assert.equal(await page.getAttribute("#toolboxExport", "href"), "/api/toolbox/export");
      assert.notEqual(await page.getAttribute("#toolboxExport", "download"), null);
      await page.locator(".toolbox-move summary").click();
      assert.match(await page.textContent(".toolbox-move"), /your Mac/);

      // A file that isn't JSON is refused in the page.
      await page.setInputFiles("#toolboxImportFile", {name: "notes.json", mimeType: "application/json", buffer: Buffer.from("hello")});
      await page.waitForFunction(() => /isn’t a Capy Toolbox setup/.test(document.querySelector("#toolboxStatus").textContent));
      assert.equal(await page.evaluate(() => imports.length), 0);

      // A setup shows what would change, and nothing is imported yet.
      await page.setInputFiles("#toolboxImportFile", {name: "capy-toolbox.json", mimeType: "application/json",
                                                      buffer: Buffer.from(JSON.stringify(SETUP))});
      await page.waitForSelector("#toolboxImportGo");
      assert.deepEqual(await page.evaluate(() => imports.map(i => [i.path, !!i.body.apply])), [["/api/toolbox/import", false]]);
      const text = await page.textContent(".toolbox-import");
      assert.match(text, /From your Mac/);
      assert.match(text, /1 shortcut, 1 tool switched \(⌥ becomes Alt, ⌘ becomes Win\)/);
      assert.match(text, /3 new, 1 replace yours/);
      assert.match(text, /1 layout, 4 windows/);
      assert.match(text, /Left out of layouts: Notes/);
      assert.match(text, /1 shortcut stays as it is/);

      if (cfg.shot) {
        await page.locator(".toolbox-import details summary").click();
        await page.locator(".toolbox-move").screenshot({path: cfg.shot.replace(".png", `-${dark ? "dark" : "light"}.png`)});
        await page.close();
        continue;
      }

      // Only the checked parts are imported.
      await page.click('[data-import-part="layouts"]');
      await page.click("#toolboxImportGo");
      await page.waitForFunction(() => /Imported 1 shortcut and 4 snippets/.test(document.querySelector("#toolboxStatus").textContent));
      assert.deepEqual(await page.evaluate(() => imports.at(-1).body.parts), ["shortcuts", "snippets"]);
      assert.equal(await page.locator(".toolbox-import").count(), 0);

      // Cancel drops the preview.
      await page.setInputFiles("#toolboxImportFile", {name: "capy-toolbox.json", mimeType: "application/json",
                                                      buffer: Buffer.from(JSON.stringify(SETUP))});
      await page.waitForSelector("#toolboxImportCancel");
      await page.click("#toolboxImportCancel");
      await page.waitForFunction(() => /Nothing was imported/.test(document.querySelector("#toolboxStatus").textContent));
      assert.equal(await page.evaluate(() => imports.filter(i => i.body.apply).length), 1);
      assert.deepEqual(errors, []);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


class MoveSetupBrowserTest(unittest.TestCase):
    def test_preview_then_import_the_chosen_parts(self):
        node, env, config = browser_config()
        if os.getenv("CAPY_SHOT"):
            config["shot"] = os.environ["CAPY_SHOT"]
        result = subprocess.run([node, "-e", BROWSER_TEST], env=env, text=True, input=json.dumps(config),
                                capture_output=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
