"""The first five minutes: Ask Capy opens with first questions about the window the person just left."""
from pathlib import Path
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture

WEB = Path(__file__).resolve().parents[1] / "app" / "web"

DRIVER = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const {chromium} = require("playwright");
const [executablePath, web, scenario] = process.argv.slice(2);
const WINDOW = {
  browser:{source:"s".repeat(32), app:"Safari", title:"Pricing – Acme"},
  off:{reason:"Window context is off. You can enable it in Privacy settings."},
  returning:{source:"s".repeat(32), app:"Mail", title:"Re: launch"},
}[scenario];

(async () => {
  const browser = await chromium.launch({executablePath, headless:true, args:["--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const context = await browser.newContext({offline:true, serviceWorkers:"block", viewport:{width:1280,height:800}});
    const page = await context.newPage(), errors = [];
    page.setDefaultTimeout(4000);
    page.on("pageerror", e => errors.push(String(e)));
    const html = fs.readFileSync(path.join(web,"index.html"),"utf8");
    const assets = new Set([...html.matchAll(/(?:src|href)="\/([\w.-]+\.(?:js|css|png))"/g)].map(m=>m[1]));
    await context.route("**/*", route => {
      const url = new URL(route.request().url()), asset = url.pathname.slice(1);
      if (url.origin === "https://shell.invalid") {
        if (!asset) return route.fulfill({contentType:"text/html",body:html});
        if (assets.has(asset)) return route.fulfill({path:path.join(web,asset)});
      }
      return route.abort();
    });
    await page.addInitScript(({scenario, WINDOW}) => {
      window.fixture = {asks:[], windowReads:0};
      if (scenario === "returning" && !sessionStorage.reloaded) localStorage.setItem("capy.composerFootnoteSeen", "1");
      window.fetch = async (input, init={}) => {
        const pathname = new URL(input, location.href).pathname;
        // The 4 AM–noon automatic briefing can submit "Good morning" before the first click.
        // This fixture exercises the user's first question at any time of day.
        if (pathname === "/api/hub/prefs") return Response.json({briefing_auto:false});
        if (pathname === "/api/context/window") { fixture.windowReads++; return Response.json(WINDOW); }
        if (pathname === "/api/webchat") {
          fixture.asks.push(JSON.parse(init.body));
          return new Response('{"t":"A fixture reply."}\n');
        }
        if (pathname === "/api/status") return Response.json({ui_version:1, platform:"windows", lock:{locked:false},
          shield:{healthy:true, enabled:true}, frames:0, power:{}});
        return Response.json(pathname === "/api/hub/inbox" || pathname === "/api/meetings" || pathname === "/api/clips" ? [] : {});
      };
    }, {scenario, WINDOW});
    await page.goto("https://shell.invalid/?view=home");
    const el = s => page.locator(s);
    await el("#hubq").waitFor();
    if (scenario === "returning") {
      await page.waitForTimeout(300);
      assert.equal(await el("#firstRun").count(), 0, "Someone who has asked before sees no first-run card");
    } else if (scenario === "browser") {
      await el("#firstRun .first-run-window").getByText("You were just in", {exact:false}).waitFor();
      assert.match(await el("#firstRun .first-run-window").textContent(), /You were just in Safari · Pricing – Acme/);
      assert.deepEqual(await el("#firstRun [data-first-question]").allTextContents(),
        ["Summarize this page", "What are the key points here?", "What should I do next on this page?"]);
      assert.equal(await el('[data-first-run="fix"]').isVisible(), false);
      await el("#firstRun [data-first-question]").first().click();
      await el("#conv .msg.ai").getByText("A fixture reply.").waitFor();
      const asks = await page.evaluate(() => fixture.asks);
      assert.equal(asks.length, 1, "Only the selected question was sent");
      const [ask] = asks;
      assert.equal(ask.window_source, "s".repeat(32), "The picked question is asked about that window");
      assert.match(JSON.stringify(ask.messages), /Summarize this page/);
      assert.equal(await el("#firstRun").count(), 0);
      await page.evaluate(() => { sessionStorage.reloaded = "1"; });
      await page.reload();
      await el("#hubq").waitFor();
      await page.waitForTimeout(300);
      assert.equal(await el("#firstRun").count(), 0, "The card is shown until the first question only");
    } else if (scenario === "off") {
      await el("#firstRun .first-run-window").getByText("Window context is off", {exact:false}).waitFor();
      assert.equal(await el('[data-first-run="fix"]').textContent(), "Open Settings");
      assert.deepEqual(await el("#firstRun [data-first-question]").allTextContents(),
        ["What can you do?", "What did I work on yesterday?", "Remember that I prefer short answers"]);
      await el('[data-first-run="skip"]').click();
      assert.equal(await el("#firstRun").count(), 0);
      assert.equal(await page.evaluate(() => localStorage.getItem("capy.firstRunDone")), "1");
      assert.equal(await page.evaluate(() => document.activeElement.id), "hubq");
    }
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""

QUESTIONS = r"""
const fs = require("node:fs"), vm = require("node:vm");
const context = vm.createContext({T: s => s, localStorage: {getItem: () => null}});
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map(([app, title]) =>
  vm.runInContext(`firstRunQuestions(${JSON.stringify(app)}, ${JSON.stringify(title)})[0]`, context))));
"""


class FirstRunBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = browser_fixture.PluginsBrowserTests
        cls.runtime.setUpClass()

    def exercise(self, case):
        run = subprocess.run([self.runtime.node, "-", self.runtime.config["browser"], str(WEB), case], input=DRIVER,
                             env=self.runtime.env, capture_output=True, encoding="utf-8", timeout=55)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_first_question_asks_about_the_window_just_left(self):
        self.exercise("browser")

    def test_without_a_window_it_says_why_and_offers_general_questions(self):
        self.exercise("off")

    def test_returning_people_see_ask_capy_as_before(self):
        self.exercise("returning")

    def test_questions_fit_the_kind_of_window(self):
        import json
        windows = [["Mail", "Re: launch"], ["Preview", "Contract.pdf"], ["Cursor", "app.py"], ["Numbers", "Budget"],
                   ["Google Chrome", "News"], ["Finder", "Downloads"]]
        run = subprocess.run([self.runtime.node, "-e", QUESTIONS, str(WEB / "first-run.js"), json.dumps(windows)],
                             capture_output=True, encoding="utf-8", timeout=30, env=self.runtime.env)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), ["Summarize this conversation", "Summarize this document",
                                                  "Explain what this code does", "Summarize this spreadsheet",
                                                  "Summarize this page", "What’s on my screen?"])


if __name__ == "__main__":
    unittest.main()
