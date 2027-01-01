"""Settings › Toolbox (app/web/toolbox.js) in a fresh, offline browser: switches, recording shortcuts, clashes."""
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "app" / "web"

BROWSER_TEST = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));

const STATE = platform => ({platform, target_ms: 100, failed: [], clashes: [],
  core: [{id: "mac_hotkey", name: "Open Capy Space", hotkey: platform === "mac" ? "option+space" : "copilot",
          label: platform === "mac" ? "⌥Space" : "Copilot key"}],
  tools: [
    {id: "clipboard", name: "Clipboard", summary: "Search everything you copied.", on: true,
     hotkey: platform === "mac" ? "ctrl+option+v" : "ctrl+shift+c", default: platform === "mac" ? "ctrl+option+v" : "ctrl+shift+c",
     label: "", managed: false, page: "clipboard", shortcuts: [], commands: []},
    {id: "snap", name: "Window snapping", summary: "Halves, thirds and corners.", on: true, hotkey: "off", default: "off",
     label: "Off", managed: true, page: "", shortcuts: [{id: "left", title: "Left half", hotkey: "ctrl+option+left",
     default: "ctrl+option+left", label: "⌃⌥←"}], commands: []},
    {id: "awake", name: "Keep awake", summary: "Stop the computer sleeping.", on: false, hotkey: "off", default: "off",
     label: "Off", managed: true, page: "", shortcuts: [], commands: []},
  ]});

(async () => {
  const browser = await chromium.launch({executablePath: cfg.browser, headless: true, args: ["--no-sandbox"]});
  try {
    for (const platform of ["mac", "win"]) {
      const page = await browser.newPage({colorScheme: cfg.dark ? "dark" : "light", deviceScaleFactor: cfg.shot ? 2 : 1,
                                          viewport: {width: 760, height: 720}});
      const errors = [];
      page.on("pageerror", e => errors.push(e.message));
      await page.setContent(`<main><section id="preferences"><div class="settings-layout"><div id="prefGroups">
        <section class="pref-group"><h2>Toolbox</h2><div class="pref-body" id="toolboxBox"></div></section>
        </div></div></section></main>`);
      await page.evaluate(dark => { document.documentElement.dataset.theme = dark ? "dark" : "light"; }, !!cfg.dark);
      await page.addStyleTag({content: cfg.css});
      await page.evaluate(({platform, state}) => {
        window.navRevision = 1;
        window.esc = s => String(s ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
        window.posts = [];
        window.state = state;
        window.reply = null;  // the next POST's reply, else the state with the change applied
        if (platform === "mac") {
          const bridge = new EventTarget();
          window.chrome = {webview: {platform: "macos", postMessage: m => {
            if (m === "reload-shortcuts") setTimeout(() => bridge.dispatchEvent(Object.assign(new Event("message"),
              {data: {type: "shortcuts-applied", failed: window.taken || []}})), 150);  // the app takes a moment to register keys
          }, addEventListener: (...a) => bridge.addEventListener(...a), removeEventListener: (...a) => bridge.removeEventListener(...a)}};
        }
        window.api = async (path, body) => {
          if (!body) return structuredClone(window.state);
          window.posts.push(body);
          if (window.reply) { const r = window.reply; window.reply = null; return r; }
          for (const [id, change] of Object.entries(body.tools)) {
            const tool = window.state.tools.find(t => t.id === id);
            if ("on" in change) tool.on = change.on;
            if ("hotkey" in change) tool.hotkey = change.hotkey;
            for (const [sid, spec] of Object.entries(change.shortcuts || {})) tool.shortcuts.find(s => s.id === sid).hotkey = spec;
          }
          return structuredClone(window.state);
        };
      }, {platform, state: STATE(platform)});
      await page.addScriptTag({content: 'window.T = text => text;'});
      await page.addScriptTag({path: require("path").join(require("path").dirname(cfg.script), "shortcutfield.js")});
      await page.addScriptTag({path: cfg.script});
      await page.evaluate(() => renderToolbox(document.querySelector("#toolboxBox"), 1));
      await page.waitForSelector("[data-toolbox-on=clipboard]");

      // Every tool is listed with its switch; a switched-off tool shows no shortcut.
      assert.equal(await page.locator("[data-toolbox-on]").count(), 3);
      assert.equal(await page.locator('[data-toolbox-key="awake"]').count(), 0);
      const clipLabel = await page.inputValue('[data-toolbox-key="clipboard"]');
      assert.equal(clipLabel, platform === "mac" ? "⌃⌥V" : "Ctrl+Shift+C");

      if (cfg.shot) {
        await page.locator('.toolbox-more summary').click();
        await page.screenshot({path: cfg.shot.replace(".png", `-${platform}.png`), fullPage: true});
        continue;
      }

      // Turning a tool on saves at once.
      await page.click("[data-toolbox-on=awake]");
      await page.waitForSelector('[data-toolbox-key="awake"]');
      assert.deepEqual(await page.evaluate(() => posts.at(-1)), {tools: {awake: {on: true}}});

      // Recording a shortcut sends the server's spelling for this platform.
      await page.click('[data-toolbox-key="awake"]');
      await page.keyboard.press("Control+Alt+K");
      await page.waitForFunction(() => posts.length === 2);
      assert.deepEqual(await page.evaluate(() => posts.at(-1)),
        {tools: {awake: {hotkey: platform === "mac" ? "ctrl+option+k" : "ctrl+alt+k"}}});
      await page.waitForFunction(() => /Keep awake:/.test(document.querySelector("#toolboxStatus").textContent));
      // It recorded one shortcut and stopped: the next keys are not recorded, though the field keeps the focus.
      assert.equal(await page.evaluate(() => document.activeElement.dataset.toolboxKey), "awake");
      await page.keyboard.press("Control+Alt+M");
      assert.equal(await page.evaluate(() => posts.length), 2);

      // A plain letter isn't a shortcut and saves nothing.
      await page.click('[data-toolbox-key="awake"]');
      await page.keyboard.press("K");
      assert.equal(await page.evaluate(() => posts.length), 2);
      assert.match(await page.textContent("#toolboxStatus"), /letter, number/);

      // Delete removes the shortcut.
      await page.keyboard.press("Delete");
      await page.waitForFunction(() => posts.length === 3);
      assert.deepEqual(await page.evaluate(() => posts.at(-1)), {tools: {awake: {hotkey: "off"}}});

      // Extra shortcuts are recorded under their own id.
      await page.locator(".toolbox-more summary").click();
      await page.click('[data-toolbox-key="snap.left"]');
      await page.keyboard.press("Control+Alt+ArrowUp");
      await page.waitForFunction(() => posts.length === 4);
      assert.deepEqual(await page.evaluate(() => posts.at(-1)),
        {tools: {snap: {shortcuts: {left: platform === "mac" ? "ctrl+option+up" : "ctrl+alt+up"}}}});

      // A clash the server refuses is shown, and the row keeps the saved keys.
      await page.evaluate(() => { const s = structuredClone(state);
        s.clashes = [{id: "clipboard", label: "X", with: "Spotlight"}];
        window.reply = {...s, error: "⌘Space is already used by Spotlight. Choose other keys."}; });
      await page.click('[data-toolbox-key="clipboard"]');
      // (Not ⌘Space or ⌃⌥Space: on a macOS runner the system takes those for Spotlight
      // and input-source switching before the page sees them.)
      await page.keyboard.press("Control+Alt+Y");
      await page.waitForFunction(() => /already used by Spotlight/.test(document.querySelector("#toolboxStatus").textContent));
      // An earlier save finishing late doesn't draw its message over this one.
      await page.waitForTimeout(400);
      assert.match(await page.textContent("#toolboxStatus"), /already used by Spotlight/);
      assert.equal(await page.inputValue('[data-toolbox-key="clipboard"]'), clipLabel);
      assert.match(await page.textContent('[data-tool="clipboard"]'), /also used by Spotlight/);

      if (platform === "mac") {
        // Keys another app holds are named on the tool's row.
        await page.evaluate(() => { window.taken = ["toolbox.awake"]; });
        await page.click('[data-toolbox-key="awake"]');
        await page.keyboard.press("Control+Alt+J");
        await page.waitForFunction(() => /Another app already uses/.test(document.querySelector('[data-tool="awake"]').textContent));
      }
      assert.deepEqual(errors, []);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def browser_config():
    node = shutil.which("node")
    browser = (os.getenv("CAPY_TEST_BROWSER") or shutil.which("chromium") or shutil.which("google-chrome")
               or ("/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else None))
    if not browser:
        edge = Path(os.getenv("ProgramFiles(x86)", ".")) / "Microsoft/Edge/Application/msedge.exe"
        browser = str(edge) if edge.is_file() else None
    if not node or not browser:
        raise unittest.SkipTest("Requires local Node and Chromium")
    env = os.environ.copy()
    modules = Path(node).parent.parent / "node_modules"
    env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), str(modules), str(modules / ".pnpm" / "node_modules")]))
    if subprocess.run([node, "-e", "require.resolve('playwright')"], env=env, capture_output=True).returncode:
        raise unittest.SkipTest("Requires an installed copy of Playwright")
    css = (WEB / "index.html").read_text(encoding="utf-8").split("<style>", 1)[1].split("</style>", 1)[0]
    for sheet in ("tokens.css", "settings-workspace.css", "theme.css"):
        css += "\n" + (WEB / sheet).read_text(encoding="utf-8")
    return node, env, dict(browser=browser, script=str(WEB / "toolbox.js"), css=css)


class ToolboxSettingsBrowserTest(unittest.TestCase):
    def test_switches_shortcuts_and_clashes(self):
        node, env, config = browser_config()
        result = subprocess.run([node, "-e", BROWSER_TEST], env=env, text=True, input=json.dumps(config),
                                capture_output=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
