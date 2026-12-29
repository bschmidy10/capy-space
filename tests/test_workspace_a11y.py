"""Every workspace page, in light and dark: no WCAG 2.2 AA findings from axe, and a keyboard-only pass in which each
Tab stop is on screen, has a name, and shows where focus is. Offline Chromium with a synthetic app transport."""
from pathlib import Path
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture


WEB = Path(__file__).resolve().parents[1] / "app" / "web"
VIEWS = ("home", "timeline", "files", "clipboard", "tools", "meetings", "prefs", "capyplugins", "capyshield", "capysend", "alerts")

DRIVER = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const {chromium} = require("playwright");
const [executablePath, web, view] = process.argv.slice(2);
const axePath = process.env.CAPY_AXE_SOURCE || require.resolve("axe-core/axe.min.js");

// Where focus shows: the focused control's own outline or ring, or a solid outline on the field box around it (the
// composer and search fields draw theirs on the box, theme.css).
function focusShown() {
  const e = document.activeElement;
  const drawn = el => { const s = getComputedStyle(el);
    return (s.outlineStyle !== "none" && parseFloat(s.outlineWidth) >= 1) || s.boxShadow !== "none"; };
  if (drawn(e)) return true;
  for (let box = e.parentElement; box && box !== document.body; box = box.parentElement) {
    const s = getComputedStyle(box);
    if (s.outlineStyle !== "none" && parseFloat(s.outlineWidth) >= 2) return true;
  }
  return false;
}

function stop() {
  const e = document.activeElement;
  if (!e || e === document.body) return null;
  const r = e.getBoundingClientRect(), s = getComputedStyle(e);
  const ref = e.getAttribute("aria-labelledby");
  const name = (e.getAttribute("aria-label") || (ref && ref.split(/\s+/).map(id => document.getElementById(id)?.textContent || "").join(" "))
    || e.labels?.[0]?.textContent || e.getAttribute("title") || e.innerText || e.getAttribute("alt")
    || (e.tagName === "INPUT" ? e.placeholder : "") || "").trim();
  const id = e.tagName.toLowerCase() + (e.id ? "#" + e.id : "") + (e.dataset.nav ? `[data-nav=${e.dataset.nav}]` : "");
  const at = [...document.querySelectorAll("*")].indexOf(e);
  return {id, name, at, shown: r.width > 0 && r.height > 0 && s.visibility !== "hidden"};
}

(async () => {
  const browser = await chromium.launch({executablePath, headless:true, args:[
    "--disable-background-networking","--disable-component-update","--disable-sync","--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
    const assets = new Set([...html.matchAll(/(?:src|href)="\/([\w.-]+\.(?:js|css|png))"/g)].map(m => m[1]));
    const findings = [];
    for (const theme of ["light", "dark"]) {
      const context = await browser.newContext({offline:true, serviceWorkers:"block", viewport:{width:1280, height:800},
                                                colorScheme:theme, reducedMotion:"reduce"});
      const page = await context.newPage(), errors = [];
      page.setDefaultTimeout(4000);
      page.on("pageerror", e => errors.push(String(e)));
      await context.route("**/*", route => {
        const url = new URL(route.request().url()), asset = url.pathname.slice(1);
        if (url.origin === "https://shell.invalid") {
          if (!asset) return route.fulfill({contentType:"text/html", body:html});
          if (assets.has(asset)) return route.fulfill({path:path.join(web, asset)});
        }
        return route.abort();
      });
      await page.addInitScript(() => {
        localStorage.mrOnboarded = "1";
        const shield = {healthy:true, enabled:false};
        window.fetch = async input => {
          const pathname = new URL(input, location.href).pathname;
          if (pathname === "/api/status")
            return Response.json({ui_version:1, platform:"windows", lock:{locked:false, method:"Windows Hello"}, shield,
                                  frames:0, power:{}});
          const replies = {"/api/shield/status":shield, "/api/rewind":{frames:[]}, "/api/hub/inbox":[],
            "/api/hub/prefs":{briefing_auto:false}, "/api/alerts":{alerts:[], max:20}, "/api/meetings":[], "/api/create/recent":[], "/api/clips":[],
            "/api/create/info":{engines:{best:true}, fast_supported:false},
            "/api/utilities/plugins/status":{plugins:[], local_plugins:[], providers:[], protection:shield}};
          return Response.json(replies[pathname] || {});
        };
      });
      await page.goto("https://shell.invalid/?view=" + view);
      await page.waitForFunction(() => document.querySelector("[aria-current=page]") !== null);
      await page.evaluate(value => applyTheme(value), theme);
      await page.addScriptTag({path: axePath});
      const {violations} = await page.evaluate(() => axe.run({
        runOnly:{type:"tag", values:["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]}}));
      for (const {id, nodes} of violations)
        findings.push(`${theme}: axe ${id} at ${nodes.slice(0, 3).map(n => n.target.join(" ")).join(", ")}`);
      // Keyboard only: Tab from the top of the page until focus comes back around.
      await page.evaluate(() => { document.activeElement?.blur(); window.scrollTo(0, 0); });
      const seen = new Set();
      for (let i = 0; i < 150; i++) {
        await page.keyboard.press("Tab");
        const at = await page.evaluate(stop);
        if (!at) continue;
        const key = at.at;
        if (seen.has(key)) break;
        seen.add(key);
        if (!at.shown) findings.push(`${theme}: Tab reaches ${at.id}, which is not on screen`);
        if (!at.name) findings.push(`${theme}: ${at.id} has no name`);
        if (!(await page.evaluate(focusShown))) findings.push(`${theme}: focus on ${at.id} (${at.name}) is not shown`);
      }
      if (seen.size < 5) findings.push(`${theme}: only ${seen.size} Tab stops`);
      if (errors.length) findings.push(`${theme}: page errors ${errors.join("; ")}`);
      await context.close();
    }
    assert.deepEqual(findings, []);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


class WorkspaceAccessibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = browser_fixture.PluginsBrowserTests
        cls.runtime.setUpClass()

    def test_every_page_in_both_themes(self):
        for view in VIEWS:
            with self.subTest(view=view):
                run = subprocess.run([self.runtime.node, "-", self.runtime.config["browser"], str(WEB), view],
                                     input=DRIVER,
                                     env=self.runtime.env, capture_output=True, encoding="utf-8", timeout=90)
                self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
