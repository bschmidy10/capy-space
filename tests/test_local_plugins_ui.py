"""Offline browser fixtures for Plugins discovery and two-file quote comparison."""
import json
import subprocess
import unittest

import test_capyplugins_ui as plugins_ui


BROWSER = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));
const origin = "http://127.0.0.1:43981";
const doc = '<nav class="nav"><button data-nav="capyplugins">Plugins</button></nav><button id="lockBtn">Lock</button><main></main>';
const a = {name:"Private North 913.txt", mimeType:"text/plain", buffer:Buffer.from("North quote\nTotal $913 <b>fixture</b>")};
const b = {name:"Private South 1200.pdf", mimeType:"application/pdf", buffer:Buffer.from("%PDF-synthetic quote $1200")};
const c = {name:"Revised North.txt", mimeType:"text/plain", buffer:Buffer.from("Replacement $814")};
const evidence = {
  rows:[{id:"cost",label:"Total cost",
    a:{status:"found", citations:[{page:null,line:2,excerpt:"Total $913 <b>fixture</b>",method:"text"}]},
    b:{status:"uncertain", citations:[{page:2,line:3,excerpt:"Total $1200",method:"ocr"}]}},
    {id:"warranty",label:"Warranty",a:{status:"missing",citations:[]},b:{status:"uncertain",citations:[]}}],
  warnings:["One scanned line needs checking."]
};

async function run(page) {
  let redirect = false, locked = false;
  const comparisons = [], unexpected = [], errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request();
    if (req.url() === origin + "/fixture") return route.fulfill({contentType:"text/html",body:doc});
    if (req.url() !== origin + "/api/utilities/plugins/quote-compare") {
      unexpected.push(req.url()); return route.abort();
    }
    assert.equal(req.method(), "POST");
    assert.equal(req.headers()["x-myrecall"], "1");
    assert.equal(req.headers().referer, undefined);
    comparisons.push(req.postDataJSON());
    if (redirect) return route.fulfill({status:307,headers:{location:origin + "/forbidden-redirect"}});
    await route.fulfill({status:locked ? 423 : 200, json:locked ? {error:"Locked"} : evidence});
  });
  await page.goto(origin + "/fixture");
  await page.addStyleTag({content:cfg.css});
  await page.addScriptTag({path:cfg.script});
  await page.addScriptTag({path:cfg.scoreboard});
  await page.evaluate(async scenario => {
    window.main = document.querySelector("main");
    window.navRevision = 0;
    window.setNav = id => {
      ++window.navRevision;
      document.querySelector("[data-nav]").classList.toggle("on", id === "capyplugins");
    };
    window.openCapyUtility = async id => {
      if (id !== "capyplugins") throw Error("Wrong Back destination");
      await showCapyPlugins();
    };
    window.utilityLockScreen = id => {
      if (id !== "capyplugins") throw Error("Wrong lock screen");
      main.innerHTML = "<section data-utility-locked>Locked</section>";
    };
    const f = window.fixture = {calls:[], counter:0, reply:"Public checklist from the fixture."};
    const fetchNative = window.fetch.bind(window);
    window._fetch = async (url, options) => {
      if (f.holdCompare) {
        f.signal = options.signal;
        await new Promise(resolve => { f.releaseCompare = resolve; });
        return Response.json({rows:[],warnings:["Late private evidence"]});
      }
      return fetchNative(url, options);
    };
    window.capyToolRequest = async (tool, action, body) => {
      if (tool !== "plugins") throw Error("Unexpected tool " + tool);
      f.calls.push({action,body:structuredClone(body)});
      if (action === "sports-status") return {leagues:[], available:["nfl"], healthy:true, feeds:{}};
      if (action === "status") return {
        protection:{enabled:true,healthy:true},
        providers:scenario === "discovery" ? [] : [{id:"openai",label:"OpenAI",model:"fixture",models:[{id:"fixture"}]}],
        local_plugins:[{id:"sports-scores",label:"Sports Scores",description:"Read cached league scores."},
          {id:"quote-compare",label:"Quote comparison",description:"Compare two quotes on this device."}],
        plugins:[{id:"decision",label:"Decision",description:"Review options.",requests:[{id:"brief",label:"Brief",request:"Public brief."}]},
          {id:"quote-compare",label:"Quote comparison",description:"Public checklist.",requests:[
            {id:"checklist",label:"Checklist",request:"Give a general cost and warranty checklist."}]}]
      };
      if (f.hold === action) {
        f.hold = null;
        await new Promise(resolve => { f.release = resolve; });
      }
      if (action === "preview") return {provider:"OpenAI",model:"fixture",endpoint:"https://example.invalid/review",
        token:"fixture-" + ++f.counter,confirmable:true,expires_in:60,body:'{"input":"Fixed public checklist."}'};
      if (action === "discard") return {discarded:true};
      if (action === "confirm") {
        if (f.fail) throw Error("Provider key unavailable.");
        return {text:f.reply};
      }
      throw Error("Unexpected action " + action);
    };
    await showCapyPlugins();
  }, cfg.scenario);

  const q = id => page.locator("#plugin-" + id);
  const button = name => page.getByRole("button",{name,exact:true});
  const calls = action => page.evaluate(a => fixture.calls.filter(c => c.action === a), action);
  const open = () => button("Quote comparison").click();
  const files = async () => { await q("file-a").setInputFiles(a); await q("file-b").setInputFiles(b); };
  const chooseProvider = async () => { await q("checklist").check(); await q("provider").selectOption("openai"); };
  const preview = async () => { await q("preview").click(); await q("review").waitFor(); };
  const compare = async () => { await q("compare").click(); await q("evidence").waitFor(); };

  if (cfg.scenario === "discovery") {
    assert.equal(await button("Sports Scores").isVisible(), true);
    assert.equal(await button("Quote comparison").isVisible(), true);
    assert.equal(await button("Cloud tasks").isVisible(), true);
    assert.equal(await q("provider").isVisible(), false);
    assert.equal(await q("followup").isVisible(), false);
    await button("Cloud tasks").press("Enter");
    assert.deepEqual(await q("kind").locator("option").allTextContents(), ["Decision"]);
    assert.equal(await q("preview").isDisabled(), true);
    assert.match(await q("status").textContent(), /No cloud providers/);
    await q("back").click();
    assert.deepEqual(await calls("preview"), []);
    await button("Sports Scores").press("Enter");
    assert.deepEqual(await calls("sports-status"), [{action:"sports-status",body:{}}]);
    assert.deepEqual(await calls("sports-settings"), []);
    assert.equal(await page.getByRole("heading", {name:"Sports Scores"}).isVisible(), true);
    await page.getByRole("button",{name:/Back to Plugins/}).press("Enter");
    assert.equal(await button("Sports Scores").isVisible(), true);
    await open(); await files();
    assert.equal(await q("cloud").isVisible(), false);
    assert.equal(await q("followup").isVisible(), false);
    assert.equal(await q("checklist").isVisible(), false);
    assert.equal(await q("provider").isVisible(), false);
    await q("ocr").check(); await compare();
    assert.deepEqual(comparisons, [{a:{format:"text",data:a.buffer.toString("base64")},
      b:{format:"pdf",data:b.buffer.toString("base64")},ocr:true}]);
    const rows = await q("rows").textContent();
    for (const expected of [a.name,b.name,"Quote A · line 2","Quote B · page 2, line 3 · OCR",
      "Total $913 <b>fixture</b>","Missing from the reviewed lines","Uncertain","One scanned line needs checking."]) {
      assert.ok(rows.includes(expected), expected);
    }
    assert.equal(await q("rows").locator("blockquote b").count(), 0);
    await page.setViewportSize({width:320,height:700});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.equal(await q("evidence-title").evaluate(el => el === document.activeElement), true);
    await q("file-a").setInputFiles(c);
    assert.equal(await q("evidence").isVisible(), false);
    assert.equal(await q("rows").textContent(), "");
    await q("back").click();
    assert.deepEqual(await calls("preview"), []);
    assert.deepEqual(await calls("confirm"), []);
  } else if (cfg.scenario === "consent") {
    await open(); await files();
    assert.equal(await q("checklist").isChecked(), false);
    await chooseProvider(); await preview();
    assert.equal(await q("endpoint").textContent(), "POST https://example.invalid/review");
    assert.equal(await q("wire").textContent(), '{"input":"Fixed public checklist."}');
    assert.deepEqual(await calls("confirm"), []);
    await q("file-a").setInputFiles(c);
    assert.equal(await q("confirm").isDisabled(), true);
    assert.deepEqual((await calls("discard"))[0].body, {token:"fixture-1"});
    await preview();
    await page.evaluate(() => { fixture.hold = "confirm"; });
    await q("confirm").click();
    await q("file-a").setInputFiles(a);
    await page.evaluate(() => fixture.release());
    assert.equal(await q("reply").textContent(), "");
    assert.equal(await q("compare").isDisabled(), true);
    await preview(); await q("confirm").press("Enter"); await q("reply").waitFor(); await compare();
    assert.equal(comparisons.length, 1);
    assert.equal(comparisons[0].checklist, "Public checklist from the fixture.");
    assert.ok(!("ocr" in comparisons[0]));
    for (const entry of await calls("preview")) assert.deepEqual(entry.body,
      {plugin:"quote-compare",request:"checklist",provider:"openai",model:"fixture"});
    assert.deepEqual((await calls("confirm")).map(x => x.body), [{token:"fixture-2"},{token:"fixture-3"}]);
    await page.evaluate(() => { fixture.fail = true; });
    await preview(); await q("confirm").click();
    assert.match(await q("status").textContent(), /Provider key unavailable/);
    assert.equal(await q("compare").isDisabled(), true);
    await q("checklist").uncheck(); await compare();
    assert.equal("checklist" in comparisons.at(-1), false);
    assert.equal(await q("provider").isVisible(), false);
  } else {
    await open(); await files(); await chooseProvider();
    await page.evaluate(() => { fixture.hold = "preview"; });
    await q("preview").click();
    await q("file-b").setInputFiles(c);
    await page.evaluate(() => fixture.release());
    assert.deepEqual((await calls("discard")).at(-1).body, {token:"fixture-1"});
    assert.equal(await q("review").isVisible(), false);
    await q("checklist").uncheck();
    await q("file-a").setInputFiles({name:"big.pdf",mimeType:"application/pdf",buffer:Buffer.alloc(1024*1024+1)});
    assert.equal(await q("compare").isDisabled(), true);
    assert.match(await q("compare-status").textContent(), /1 MiB/);
    await files();

    for (const event of ["edit","back","lock"]) {
      await page.evaluate(() => { fixture.holdCompare = true; fixture.releaseCompare = null; });
      await q("compare").click();
      await page.waitForFunction(() => fixture.releaseCompare !== null);
      await page.evaluate(() => { fixture.old = document.querySelector("#plugin-file-a"); });
      if (event === "edit") await q("file-b").setInputFiles(c);
      if (event === "back") await q("back").click();
      if (event === "lock") await page.locator("#lockBtn").click();
      assert.equal(await page.evaluate(() => fixture.signal.aborted), true);
      if (event !== "edit") assert.equal(await page.evaluate(() => fixture.old.files.length), 0);
      await page.evaluate(() => { fixture.holdCompare = false; fixture.releaseCompare(); });
      assert.equal(await page.getByText("Late private evidence").count(), 0);
      if (event === "lock") await page.evaluate(() => openCapyUtility("capyplugins"));
      if (event !== "edit") { await open(); await files(); }
    }
    redirect = true;
    await q("compare").click();
    await page.waitForFunction(() => !document.getElementById("plugin-compare").disabled);
    assert.equal(await q("evidence").isVisible(), false);
    assert.equal(comparisons.length, 1);
    redirect = false; locked = true;
    await q("compare").click(); await page.locator("[data-utility-locked]").waitFor();
    assert.equal(await q("files").count(), 0);
  }
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
}
(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser,headless:true,args:[
    "--disable-background-networking","--disable-component-update","--disable-sync","--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const page = await browser.newPage({offline:true,serviceWorkers:"block"});
    page.setDefaultTimeout(4000);
    await run(page);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


class LocalPluginsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the suite's installed browser, stylesheet and local Playwright lookup.
        cls.runtime = plugins_ui.PluginsBrowserTests
        cls.runtime.setUpClass()

    def exercise(self, scenario):
        result = subprocess.run([self.runtime.node, "-e", BROWSER], env=self.runtime.env,
                                input=json.dumps(dict(self.runtime.config, scenario=scenario,
                                                      scoreboard=str(plugins_ui.WEB / "scoreboard.js"))),
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_catalog_navigation_and_private_comparison_without_provider(self):
        self.exercise("discovery")

    def test_optional_public_checklist_consent_and_private_body(self):
        self.exercise("consent")

    def test_edits_lock_navigation_and_private_redirect(self):
        self.exercise("lifecycle")


if __name__ == "__main__":
    unittest.main(verbosity=2)
