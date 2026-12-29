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
  downloading:{source:"s".repeat(32), app:"Safari", title:"Pricing – Acme"},
  missing:{source:"s".repeat(32), app:"Safari", title:"Pricing – Acme"},
  locked:{reason:"Unlock Capy to choose a window.", locked:true},
  returning:{source:"s".repeat(32), app:"Mail", title:"Re: launch"},
  morning:{source:"s".repeat(32), app:"Safari", title:"Pricing – Acme"},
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
    if (scenario === "morning") await page.clock.install({time:new Date(2027, 0, 4, 8, 30)});
    await page.addInitScript(({scenario, WINDOW}) => {
      window.fixture = {locked:scenario === "locked", asks:[], windowReads:0, host:[], setup:{
        downloading:{state:"downloading", part:"chat", percent:42},
        locked:{state:"downloading", part:"chat", percent:42}, missing:{state:"missing", part:"", percent:null},
      }[scenario] || {state:"ready"}};
      if (scenario === "missing") window.chrome = {webview:Object.assign(new EventTarget(),
        {platform:"macos", postMessage:m => fixture.host.push(m)})};
      if (scenario === "returning" && !sessionStorage.reloaded) localStorage.setItem("capy.composerFootnoteSeen", "1");
      window.fetch = async (input, init={}) => {
        const pathname = new URL(input, location.href).pathname;
        // The 4 AM–noon automatic briefing can submit "Good morning" before the first click.
        // This fixture exercises the user's first question at any time of day.
        if (pathname === "/api/hub/prefs") return Response.json({briefing_auto:scenario === "morning"});
        if (pathname === "/api/setup") return Response.json(fixture.setup);
        if (pathname === "/api/context/window" && scenario === "locked" && !fixture.locked)
          return Response.json({source:"s".repeat(32), app:"Safari", title:"Pricing – Acme"});
        if (pathname === "/api/context/window") { fixture.windowReads++; return Response.json(WINDOW); }
        if (pathname === "/api/webchat") {
          fixture.asks.push(JSON.parse(init.body));
          return new Response('{"t":"A fixture reply."}\n');
        }
        if (pathname === "/api/status") return Response.json({ui_version:1, platform:"windows", lock:{locked:!!fixture.locked},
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
    } else if (scenario === "morning") {
      // The automatic briefing would push the welcome card down on someone's first morning; it starts the next time.
      await el("#firstRun").getByText("Summarize this page").waitFor();
      await page.clock.runFor(1500);
      assert.equal(await page.evaluate(() => fixture.asks.length), 0, "No briefing over the welcome card");
      await el('[data-first-run="skip"]').click();
      await page.reload();
      await page.clock.runFor(1500);
      await el("#conv .msg.ai").getByText("A fixture reply.").waitFor();
      assert.match(JSON.stringify(await page.evaluate(() => fixture.asks)), /Good morning/);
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
    } else if (scenario === "downloading") {
      await el("#firstRunTitle").getByText("Capy is getting ready").waitFor();
      assert.equal(await el("#firstRun progress").evaluate(bar => bar.value), 42);
      assert.match(await el("#firstRun .first-run-note").textContent(), /Chat model: 42%/);
      assert.equal(await el('[data-first-run="skip"]').isVisible(), false);
      assert.deepEqual(await el("#firstRun [data-first-question]").allTextContents(),
        ["What can you do?", "What’s a 20% tip on $64?", "How many days until New Year’s Day?"]);
      // The model arrives: the same card turns into questions about the window, without a click.
      await page.evaluate(() => { fixture.setup = {state:"ready"}; });
      await el("#firstRun").getByText("Summarize this page").waitFor({timeout:8000});
      assert.equal(await el("#firstRun progress").isVisible(), false);
      // A question asked while it downloads doesn't use up the card.
      await page.evaluate(() => { fixture.setup = {state:"downloading", part:"chat", percent:80}; });
      await page.reload();
      await el("#firstRun").getByText("What’s a 20% tip on $64?").click();
      await el("#conv .msg.ai").getByText("A fixture reply.").waitFor();
      const asks = await page.evaluate(() => fixture.asks);
      assert.equal(asks.length, 1);
      assert.equal(asks[0].window_source, undefined, "No window goes with a question that needs no model");
      assert.equal(await page.evaluate(() => localStorage.getItem("capy.firstRunDone")), null);
      await page.reload();
      await el("#firstRun").waitFor();
      await el("#firstRunTitle").getByText("Capy is getting ready").waitFor();
      await el("#hubq").fill("How many days until Christmas?");
      await el("#hubq").press("Enter");
      await el("#conv .msg.ai").getByText("A fixture reply.").waitFor();
      assert.equal(await page.evaluate(() => localStorage.getItem("capy.composerFootnoteSeen")), null,
        "A typed question doesn't use it up either");
    } else if (scenario === "locked") {
      // Capy starts locked. The first lock check and Shield's status arrive after the card and must not take it away.
      const ready = () => el("#firstRunTitle").getByText("Capy is getting ready").waitFor();
      await ready();
      await page.waitForTimeout(500);
      await ready();
      await page.evaluate(() => syncCapyChatAccess(false, true));
      await ready();
      for (const healthy of [false, true]) {
        await page.evaluate(healthy => dispatchEvent(new CustomEvent("capy-shield-protection",
          {detail:{enabled:true, healthy}})), healthy);
        await ready();
      }
      assert.equal(await el("#firstRun").count(), 1);
      // The model arrives while Capy is still locked: the card says how to unlock and names no window.
      await page.evaluate(() => { fixture.setup = {state:"ready"}; });
      await el("#firstRun").getByText("Unlock Capy to choose a window.").waitFor({timeout:8000});
      assert.equal(await el('[data-first-run="fix"]').textContent(), "Unlock");
      // Unlocking brings the window's questions; locking again takes the window's name away but keeps the card.
      await page.evaluate(() => { fixture.locked = false; syncCapyChatAccess(true); });
      await el("#firstRun").getByText("Summarize this page").waitFor();
      await page.evaluate(() => { fixture.locked = true; syncCapyChatAccess(false); });
      await el("#firstRun").getByText("Unlock Capy to choose a window.").waitFor();
      assert.doesNotMatch(await el("#firstRun").textContent(), /Acme/);
    } else if (scenario === "missing") {
      await el("#firstRunTitle").getByText("Capy needs its chat model").waitFor();
      assert.equal(await el("#firstRun progress").isVisible(), false);
      await el('[data-first-run="fix"]').click();
      assert.ok((await page.evaluate(() => fixture.host)).includes("download-models"));
    } else if (scenario === "off") {
      await el("#firstRun .first-run-window").getByText("Window context is off", {exact:false}).waitFor();
      assert.equal(await el('[data-first-run="fix"]').textContent(), "Open Settings");
      assert.deepEqual(await el("#firstRun [data-first-question]").allTextContents(),
        ["Draft a short note moving a meeting to tomorrow", "What can you do?", "Remember that I prefer short answers"]);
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
const conversation = fs.readFileSync(process.argv[2], "utf8").replace(/\r\n/g, "\n"), at = conversation.indexOf("function windowKind(");
vm.runInContext(conversation.slice(at, conversation.indexOf("\n}\n", at) + 3), context);
process.stdout.write(JSON.stringify(JSON.parse(process.argv[3]).map(([app, title]) =>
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

    def test_while_the_model_downloads_it_shows_progress_and_questions_that_work_already(self):
        self.exercise("downloading")

    def test_the_card_stays_while_capy_is_locked(self):
        self.exercise("locked")

    def test_the_morning_briefing_waits_for_the_welcome_card(self):
        self.exercise("morning")

    def test_without_the_model_it_offers_the_download(self):
        self.exercise("missing")

    def test_returning_people_see_ask_capy_as_before(self):
        self.exercise("returning")

    def test_questions_fit_the_kind_of_window(self):
        import json
        windows = [["Mail", "Re: launch"], ["Preview", "Contract.pdf"], ["Cursor", "app.py"], ["Numbers", "Budget"],
                   ["Google Chrome", "News"], ["Finder", "Downloads"],
                   # Words in a title don't decide the kind, and Windows reports program names.
                   ["Google Chrome", "Dress code – Pages of history"], ["Finder", "Search March knowledge"],
                   ["msedge.exe", "Inbox - Gmail"], ["WINWORD.EXE", "Email"], ["Code.exe", "notes.md"], ["OUTLOOK.EXE", "Inbox"],
                   ["Safari", "lease.pdf"], ["EXCEL.EXE", "Q3"]]
        run = subprocess.run([self.runtime.node, "-e", QUESTIONS, str(WEB / "first-run.js"),
                              str(WEB / "hub-conversation.js"), json.dumps(windows)],
                             capture_output=True, encoding="utf-8", timeout=30, env=self.runtime.env)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), ["Summarize this conversation", "Summarize this document",
                                                  "Explain what this code does", "Summarize this spreadsheet",
                                                  "Summarize this page", "What’s on my screen?",
                                                  "Summarize this page", "What’s on my screen?",
                                                  "Summarize this conversation", "Summarize this document",
                                                  "Explain what this code does", "Summarize this conversation",
                                                  "Summarize this document", "Summarize this spreadsheet"])


if __name__ == "__main__":
    unittest.main()
