"""Exercise the Plugins page in an offline browser with in-memory utility fixtures."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest


WEB = Path(__file__).resolve().parents[1] / "app" / "web"

BROWSER_TEST = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));

async function mount(page) {
  await page.setContent('<nav class="nav"><button data-nav="capyplugins">Plugins</button></nav>' +
    '<button id="lockBtn">Lock</button><main></main>');
  await page.addStyleTag({content: cfg.css});
  await page.addScriptTag({path: cfg.script});
  await page.evaluate(async () => {
    window.main = document.querySelector("main");
    window.navRevision = 0;
    window.setNav = id => {
      ++window.navRevision;
      document.querySelector("[data-nav]").classList.toggle("on", id === "capyplugins");
    };
    window.openCapyUtility = async id => {
      if (id !== "capyplugins") throw Error("Wrong utility entry point");
      fixture.reopened = true;
      await showCapyPlugins();
    };
    window.utilityLockScreen = id => {
      if (id !== "capyplugins") throw Error("Wrong lock target");
      main.innerHTML = "<section data-utility-locked>Locked</section>";
    };
    const catalog = {
      protection: {enabled:true, healthy:true}, shield_enabled:true,
      plugins: [
        {id:"meeting", label:"Meeting planner", description:"Build an agenda for a meeting.",
          requests:[{id:"agenda", label:"Agenda", request:"Write a generic agenda."}]},
        {id:"decision", label:"Decision reviewer", description:"Compare options with a decision worksheet.",
          requests:[{id:"brief", label:"Brief", request:"Write a short decision worksheet."},
            {id:"workshop", label:"Workshop", request:"Write an outline for a decision workshop."}]}
      ],
      providers:[
        {id:"claude", label:"Anthropic Claude", model:"fixture-small", models:[{id:"fixture-small"}]},
        {id:"openai", label:"OpenAI", model:"fixture-default", models:[{id:"fixture-other"}, {id:"fixture-default"}]}
      ]
    };
    const f = window.fixture = {
      calls:[], tokens:0, catalog, ttl:60, confirmable:true,
      reply:'<img src="https://inert.invalid/image"> fixture answer',
      localAnswer:"<b>Private fixture answer</b>",
      endpoint:"https://provider.invalid/v1/responses"
    };
    window.capyToolRequest = async (tool, action, body) => {
      f.calls.push({tool, action, body:structuredClone(body)});
      if (tool === "plugins" && action === "status") return catalog;
      if (f.hold === action) {
        f.hold = null;
        await new Promise(resolve => { f.release = resolve; });
      }
      if (tool === "shield" && action === "local") {
        if (f.failLocal) throw Error("On-device model unavailable.");
        return {text:f.localAnswer};
      }
      if (tool !== "plugins") throw Error("Unexpected tool");
      if (action === "discard") return {discarded:true};
      if (action === "confirm") {
        if (f.failSend) throw Error("Provider unavailable.");
        return {text:f.reply};
      }
      if (action !== "preview") throw Error("Unexpected action");
      const prompt = catalog.plugins.find(p => p.id === body.plugin).requests.find(r => r.id === body.request).request;
      const label = catalog.providers.find(p => p.id === body.provider).label;
      // Preserve unusual whitespace and escaping so reserializing a preview would fail the test.
      f.wire = ' {\n  "model" : ' + JSON.stringify(body.model) + ',\n  "input" : ' + JSON.stringify(prompt) + '\n}\n';
      f.token = "fixture-token-" + ++f.tokens;
      return {token:f.token, confirmable:f.confirmable, provider:label, model:body.model, endpoint:f.endpoint,
        body:f.wire, expires_in:f.ttl};
    };
    await showCapyPlugins();
  });
}

async function exercise(page) {
  const q = id => page.locator("#plugin-" + id);
  const btn = name => page.getByRole("button", {name, exact:true});
  const choose = async () => {
    await btn("Cloud tasks").press("Enter");
    assert.equal(await q("title").textContent(), "Cloud tasks");
    assert.equal(await q("title").evaluate(el => document.activeElement === el), true);
    await page.getByLabel("Plugin", {exact:true}).selectOption("decision");
    await page.getByLabel("Task", {exact:true}).selectOption("workshop");
    await page.getByLabel("Provider", {exact:true}).selectOption("openai");
    assert.equal(await q("model").inputValue(), "fixture-default");
    await page.getByLabel("Model", {exact:true}).selectOption("fixture-other");
  };
  const preview = async () => {
    await btn("Preview exact request").click();
    await q("review").waitFor();
  };
  const read = key => page.evaluate(key => fixture[key], key);
  const calls = action => page.evaluate(action => fixture.calls.filter(c => c.action === action), action);
  const hold = action => page.evaluate(action => { fixture.hold = action; fixture.release = null; }, action);
  const release = async () => {
    await page.waitForFunction(() => !!fixture.release);
    await page.evaluate(() => fixture.release());
  };
  const assertDiscarded = async token => {
    assert.ok((await calls("discard")).some(c => c.tool === "plugins" && c.body.token === token));
  };
  const secret = "Private fixture notes <a href='https://private.invalid/'>draft</a>";

  if (cfg.scenario === "workflow") {
    assert.deepEqual(await read("calls"), [{tool:"plugins",action:"status",body:{}}]);
    assert.equal(await page.locator(".nav .on").getAttribute("data-nav"), "capyplugins");
    assert.equal(await btn("Cloud tasks").isVisible(), true);
    for (const id of ["public","review","result","followup","back","files","compare-stage"])
      assert.equal(await q(id).isVisible(), false, id);
    assert.equal(await q("preview").isEnabled(), false);
    assert.equal(await q("confirm").isEnabled(), false);
    await choose();
    assert.equal(await q("purpose").textContent(), "Compare options with a decision worksheet.");
    assert.equal(await q("prompt").textContent(), "Write an outline for a decision workshop.");
    assert.equal(await q("private").isVisible(), false);
    assert.equal(await q("apply").isEnabled(), false);
    await preview();
    assert.deepEqual(await calls("preview"), [{tool:"plugins",action:"preview",body:{
      plugin:"decision",request:"workshop",provider:"openai",model:"fixture-other"}}]);
    assert.deepEqual(await calls("confirm"), []);
    assert.deepEqual(await calls("local"), []);
    assert.equal(await q("target").textContent(), "OpenAI");
    assert.equal(await q("target-model").textContent(), "fixture-other");
    assert.equal(await q("endpoint").textContent(), "POST " + await read("endpoint"));
    assert.equal(await q("wire").textContent(), await read("wire"));
    assert.equal(await q("public").isVisible(), false);
    assert.equal(await q("followup").isVisible(), false);
    assert.ok(await q("expiry").textContent());
    assert.ok(await q("review-title").evaluate(el => el === document.activeElement));
    await page.setViewportSize({width:320, height:700});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const token = await read("token");
    await btn("Confirm and send once").press("Enter");
    await q("reply").waitFor();
    assert.equal(await q("reply").textContent(), await read("reply"));
    assert.equal(await q("reply").locator("*").count(), 0);
    assert.deepEqual(await calls("confirm"), [{tool:"plugins",action:"confirm",body:{token}}]);
    assert.equal(await q("review").isVisible(), false);
    assert.equal(await q("confirm").isEnabled(), false);
    assert.deepEqual(await calls("local"), []);
    assert.equal(await q("public").isVisible(), false);
    assert.equal(await q("followup").isVisible(), false);
    assert.ok(await q("reply-title").evaluate(el => document.activeElement === el));
    await btn("Use privately").press("Enter");
    assert.ok(await q("private").evaluate(el => document.activeElement === el));
    await page.getByLabel("Private notes or question").fill(secret);
    await btn("Use reply on this device").click();
    await q("answer").waitFor();
    assert.equal(await q("answer").textContent(), await read("localAnswer"));
    assert.equal(await q("answer").locator("*").count(), 0);
    assert.deepEqual(await calls("local"), [{tool:"shield",action:"local",body:{text:secret,reference:await read("reply")}}]);
    assert.ok((await read("calls")).filter(c => c.tool === "plugins").every(c => !JSON.stringify(c).includes(secret)));

    const publicCalls = (await read("calls")).filter(c => c.tool === "plugins");
    await page.evaluate(() => { fixture.failLocal = true; });
    await btn("Use reply on this device").click();
    assert.match(await q("local-status").textContent(), /On-device model unavailable/);
    assert.deepEqual((await read("calls")).filter(c => c.tool === "plugins"), publicCalls);
    await page.evaluate(() => { fixture.failLocal = false; });
    await hold("local");
    await btn("Use reply on this device").click();
    await page.getByLabel("Private notes or question").fill("Revised local draft");
    await release();
    assert.equal(await q("local-result").isVisible(), false);
    await btn("Close private follow-up").click();
    assert.equal(await q("private").isVisible(), false);
    await btn("Use privately").click();
    assert.equal(await q("private").inputValue(), "Revised local draft");
    await btn("Choose another task").press("Enter");
    assert.equal(await q("private").inputValue(), "");
    assert.ok(await q("kind").evaluate(el => document.activeElement === el));
    await q("provider").selectOption("claude");
    assert.deepEqual(await q("model").locator("option").allTextContents(), ["fixture-small"]);
    assert.equal(await q("result").isVisible(), false);
    assert.equal(await q("apply").isEnabled(), false);
    await btn("Back to Plugins").press("Enter");
    assert.ok(await q("cloud").evaluate(el => document.activeElement === el));
    assert.equal(await q("public").isVisible(), false);
    return;
  }

  if (cfg.scenario === "consent") {
    await choose();
    for (const [id, value] of [["model","fixture-default"],["provider","claude"],
                               ["task","brief"],["kind","meeting"]]) {
      await preview();
      const token = await read("token");
      // The review hides the chooser. A programmatic change must still retire the token.
      await q(id).evaluate((el, value) => { el.value = value; el.dispatchEvent(new Event("change")); }, value);
      assert.equal(await q("review").isVisible(), false);
      assert.equal(await q("wire").textContent(), "");
      assert.equal(await q("confirm").isEnabled(), false);
      await assertDiscarded(token);
    }

    // Changing a selection away and back cannot revive a late preview or replace a newer review.
    await hold("preview");
    await btn("Preview exact request").click();
    await q("provider").selectOption("openai"); await q("provider").selectOption("claude");
    await preview();
    const live = await read("token");
    await release();
    const stale = await read("token");
    assert.notEqual(stale, live);
    await assertDiscarded(stale);
    await btn("Discard preview").press("Enter");
    await assertDiscarded(live);
    assert.equal(await q("confirm").isDisabled(), true);

    await preview();
    await page.evaluate(() => window.dispatchEvent(new CustomEvent("capy-shield-protection",
      {detail:{enabled:true, healthy:false}})));
    await assertDiscarded(await read("token"));
    assert.equal(await q("confirm").isDisabled(), true);

    assert.equal(await q("preview").isDisabled(), true);
    await page.evaluate(() => window.dispatchEvent(new CustomEvent("capy-shield-protection",
      {detail:{enabled:true,healthy:true}})));
    await page.evaluate(() => { fixture.confirmable = false; });
    await btn("Preview exact request").click();
    assert.equal(await q("review").isVisible(), false);
    assert.equal(await q("confirm").isEnabled(), false);
    await assertDiscarded(await read("token"));

    await page.evaluate(() => { fixture.confirmable = true; fixture.ttl = 0.35; });
    await preview();
    await q("review").waitFor({state:"hidden"});
    assert.match(await q("status").textContent(), /expired/i);
    await assertDiscarded(await read("token"));

    // Simulate an overdue click before the timer gets to run after sleep.
    await page.evaluate(() => { fixture.ttl = 60; });
    await preview();
    await page.evaluate(() => {
      const now = Date.now;
      Date.now = () => now() + 65000;
      try { document.querySelector("#plugin-confirm").click(); }
      finally { Date.now = now; }
    });
    assert.match(await q("status").textContent(), /expired/i);
    assert.deepEqual(await calls("confirm"), []);

    await preview();
    const token = await read("token");
    await hold("confirm");
    await page.evaluate(() => {
      fixture.failSend = true;
      const confirm = document.querySelector("#plugin-confirm");
      confirm.click(); confirm.dispatchEvent(new MouseEvent("click"));
    });
    await release();
    assert.match(await q("status").textContent(), /Provider unavailable/);
    await q("confirm").dispatchEvent("click");
    assert.deepEqual(await calls("confirm"), [{tool:"plugins",action:"confirm",body:{token}}]);
    assert.equal(await q("preview").isEnabled(), true);
    return;
  }

  // The host renders its utility lock screen when Windows lock status changes.
  // Cover both a replaced page and the instant before the mutation observer gets its turn.
  for (const reason of ["navigation","os-lock","lock-overlay","manual-lock","pagehide"]) {
    await choose();
    await preview();
    await btn("Confirm and send once").click();
    await btn("Use privately").click();
    await q("private").fill(secret);
    await btn("Use reply on this device").click();
    assert.equal(await q("answer").textContent(), await read("localAnswer"));
    await hold("local");
    await btn("Use reply on this device").click();
    await page.evaluate(reason => {
      const old = id => document.querySelector("#plugin-" + id);
      fixture.old = ["private","reply","answer","wire","confirm"].map(old);
      if (reason === "navigation") setNav("home");
      if (reason === "os-lock") utilityLockScreen("capyplugins");
      if (reason === "lock-overlay") {
        const overlay = document.createElement("div");
        overlay.className = "lockov";
        document.body.append(overlay);
      }
      if (reason === "manual-lock") document.querySelector("#lockBtn").click();
      if (reason === "pagehide") window.dispatchEvent(new PageTransitionEvent("pagehide", {persisted:true}));
    }, reason);
    await release();
    assert.deepEqual(await page.evaluate(() => fixture.old.map((el, i) =>
      i === 0 ? el.value : i === 4 ? el.disabled : el.textContent)), ["","","","",true]);
    assert.equal(await q("review").count(), 0);
    if (reason === "pagehide") {
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", {persisted:true})));
      assert.ok(await read("reopened"));
      assert.equal(await q("private").inputValue(), "");
      assert.equal(await q("confirm").isEnabled(), false);
    } else {
      if (reason !== "navigation") assert.ok(await page.locator("[data-utility-locked]").isVisible());
      await page.evaluate(async () => { document.querySelector(".lockov")?.remove(); await showCapyPlugins(); });
    }
  }
  // Back while preparing a public preview retires its late token on the old page.
  await choose();
  await hold("preview");
  await btn("Preview exact request").click();
  await btn("Back to Plugins").click();
  await release();
  await assertDiscarded(await read("token"));
  assert.equal(await q("cloud").isVisible(), true);
  assert.equal(await q("wire").textContent(), "");
  await choose();
  await preview();
  const current = await read("token"), before = (await calls("confirm")).length;
  await page.evaluate(() => {
    const button = document.querySelector("#plugin-confirm");
    setNav("home"); button.click();
  });
  await assertDiscarded(current);
  assert.equal((await calls("confirm")).length, before);

  await page.evaluate(() => showCapyPlugins());
  await choose(); await preview(); await hold("confirm");
  await btn("Confirm and send once").click();
  await page.evaluate(async () => { utilityLockScreen("capyplugins"); await showCapyPlugins(); });
  await release();
  assert.equal(await q("result").isVisible(), false);
  assert.equal(await q("reply").textContent(), "");
}

(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser, headless:true,
    args:["--disable-background-networking","--disable-component-update","--disable-sync",
          "--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const page = await browser.newPage({offline:true, serviceWorkers:"block"});
    page.setDefaultTimeout(4000);
    const network = [], errors = [];
    page.on("request", r => network.push(r.url()));
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", route => route.abort());
    await mount(page);
    await exercise(page);
    assert.deepEqual(network, []);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


class PluginsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        browser = (os.getenv("CAPY_TEST_BROWSER") or os.getenv("SHIELD_TEST_BROWSER")
                   or shutil.which("chromium") or shutil.which("google-chrome"))
        if not browser:
            edge = Path(os.getenv("ProgramFiles(x86)", ".")) / "Microsoft/Edge/Application/msedge.exe"
            browser = str(edge) if edge.is_file() else None
        if not cls.node or not browser:
            raise unittest.SkipTest("Requires local Node and Chromium")
        modules = Path(cls.node).parent.parent / "node_modules"
        cls.env = os.environ.copy()
        cls.env["NODE_PATH"] = os.pathsep.join(filter(None, [
            cls.env.get("NODE_PATH"), str(modules), str(modules / ".pnpm" / "node_modules")]))
        if subprocess.run([cls.node, "-e", "require.resolve('playwright')"], env=cls.env,
                          capture_output=True).returncode:
            raise unittest.SkipTest("Requires an installed copy of Playwright")
        css = (WEB / "index.html").read_text(encoding="utf-8").split("<style>", 1)[1].split("</style>", 1)[0]
        css += "\n" + (WEB / "plugins-workspace.css").read_text(encoding="utf-8")
        cls.config = dict(browser=browser, script=str(WEB / "capyplugins.js"), css=css)

    def run_fixture(self, scenario):
        result = subprocess.run([self.node, "-e", BROWSER_TEST], env=self.env, text=True,
                                input=json.dumps(dict(self.config, scenario=scenario)),
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_public_request_and_private_follow_up(self):
        self.run_fixture("workflow")

    def test_one_time_consent_and_invalidation(self):
        self.run_fixture("consent")

    def test_navigation_and_lock_wipe_stale_work(self):
        self.run_fixture("lifecycle")


if __name__ == "__main__":
    unittest.main()
