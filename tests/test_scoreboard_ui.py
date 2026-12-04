"""Offline Sports Scores UI regression using synthetic plugin responses."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest


WEB = Path(__file__).resolve().parents[1] / "app/web"

DRIVER = r"""
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const cfg = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch({headless:true, executablePath:cfg.browser,
    args:["--disable-background-networking", "--disable-component-update", "--disable-sync",
          "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const page = await browser.newPage({offline:true, viewport:{width:320,height:760}});
    const errors = [], urls = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("request", r => { if (/^https?:/.test(r.url())) urls.push(r.url()); });
    await page.route(/^https?:/, r => r.abort());
    await page.clock.install();
    await page.setContent('<nav class="nav"><button data-nav="capyplugins">Plugins</button></nav>' +
      '<button id="lockBtn">Lock</button><main></main>');
    await page.addStyleTag({content:cfg.css});
    await page.addScriptTag({path:cfg.plugins});
    await page.addScriptTag({path:cfg.script});
    await page.evaluate(() => {
      window.main = document.querySelector("main");
      window.navRevision = 0;
      window.setNav = id => {
        if (id !== "capyplugins") throw Error("Expected Plugins navigation");
        ++navRevision;
      };
      window.esc = s => String(s ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
      window.openCapyUtility = id => { setNav(id); main.textContent = "Plugin catalog"; };
      window.utilityLockScreen = id => { setNav(id); main.textContent = "Locked"; };
      window.f = {
        calls:[], status:{leagues:[],available:["nfl","nba","nhl","mlb","wnba"],healthy:true,today:"2026-04-04",feeds:{
          nba:{fetched_at:1775314800,stale:true,error:"Fixture timeout",start_date:"2026-04-03",end_date:"2026-04-05"},
          nhl:{fetched_at:null,stale:true,error:null,start_date:null,end_date:null}}},
        games:["pre","in","post","post"].map((state, i) => ({
          league:"nba", date:"2026-04-04T14:00:00Z", state, detail:["","Q2","OT","Postponed"][i],
          source:"ESPN", stale:true, completed:i === 2,
          away:{name:"<img src=x> Owls",score:[null,"0","88",null][i]}, home:{name:"Otters",score:[null,"12","87",null][i]}
        })).concat([
          ...[true,false].map(flagged => ({league:"nba",state:"post",completed:!flagged,result_conflict:flagged,
            detail:"Owls won by 45",away:{name:"Owls",score:"66",winner:true},home:{name:"Otters",score:"72"}})),
          {league:"mlb",state:"in",away:{name:"Unsubscribed team"}}
        ])
      };
      f.hold = action => {
        f.waitFor = action;
        f.gate = new Promise(resolve => { f.release = resolve; });
      };
      window.capyToolRequest = async (tool, action, body) => {
        if (tool !== "plugins") throw Error("Wrong namespace");
        if (action === "status") return {plugins:[],providers:[],local_plugins:[
          {id:"sports-scores",label:"Sports Scores",description:"Read locally cached league scores."}]};
        f.calls.push([action, structuredClone(body)]);
        if (action === f.waitFor) { f.waitFor = null; await f.gate; }
        if (action === f.reject) throw Error("Synthetic failure");
        if (action === "sports-settings") f.status.leagues = body.leagues;
        if (["sports-settings","sports-status"].includes(action)) return structuredClone(f.status);
        if (action === "sports-games") return structuredClone({...f.status,games:f.games});
        throw Error("Unexpected action");
      };
    });
    const show = () => page.evaluate(() => showScoreboard());
    const calls = () => page.evaluate(() => f.calls);
    const apply = page.getByRole("button",{name:"Apply",exact:true});
    const box = name => page.getByRole("checkbox",{name,exact:true});
    const feed = page.locator("[data-feed]");
    await page.evaluate(() => showCapyPlugins());
    await page.getByRole("button",{name:"Sports Scores",exact:true}).click();
    await page.waitForFunction(() => document.querySelector("fieldset")?.disabled === false);
    assert.deepEqual(await calls(), [["sports-status",{}]]);
    assert.equal(await box("NFL").isChecked(), false);
    assert.equal(await apply.isDisabled(), true);
    assert.match(await feed.textContent(), /Subscriptions are off/);
    assert.match(await page.locator("#sports-privacy").innerText(), /ESPN.*once a minute.*15 minutes.*questions stay on this device/i);
    await box("NBA").press("Space");
    await box("NHL").check();
    assert.equal(await apply.isEnabled(), true);
    assert.deepEqual(await calls(), [["sports-status",{}]]);
    await page.evaluate(() => {
      f.hold("sports-settings");
      const btn = document.querySelector("[data-apply]");
      f.job = btn.onclick(); btn.onclick();
    });
    assert.equal(await apply.isDisabled(), true);
    await page.evaluate(() => { f.release(); return f.job; });
    assert.deepEqual(await calls(), [["sports-status",{}],["sports-settings",{leagues:["nba","nhl"]}],["sports-games",{}]]);
    const nba = page.getByRole("region",{name:"NBA scores"});
    assert.match(await nba.innerText(), /ESPN/);
    assert.match(await nba.innerText(), /May be out of date/);
    assert.match(await nba.innerText(), /Fixture timeout/);
    assert.ok(await nba.locator("time").count() >= 5);
    assert.deepEqual(await nba.locator("li strong").allTextContents(), ["Scheduled","Live at last update","Final","Result unconfirmed","Conflicting result","Conflicting result"]);
    for (const disputed of (await nba.locator("li").all()).slice(-2)) {
      assert.deepEqual(await disputed.locator("dd").allTextContents(), ["",""]);
      assert.doesNotMatch(await disputed.innerText(), /won|66|72/);
      assert.match(await disputed.innerText(), /Owls/);
    }
    assert.deepEqual(await nba.locator("li").nth(1).locator("dd").allTextContents(), ["0","12"]);
    assert.equal(await nba.locator("img").count(), 0);
    assert.ok((await nba.innerText()).includes("<img src=x> Owls"));
    assert.ok(!(await feed.textContent()).includes("Unsubscribed team"));
    assert.match(await page.getByRole("region",{name:"NHL scores"}).innerText(), /first scheduled update/);
    for (const theme of ["light","dark"]) {
      await page.evaluate(v => { document.documentElement.dataset.theme = v; },theme);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }

    // Advance browser time only. Polls read the cache and preserve the unchecked/saved distinction.
    await box("WNBA").check();
    const gameReads = async () => (await calls()).filter(([action]) => action === "sports-games").length;
    const writes = async () => (await calls()).filter(([action]) => action === "sports-settings").length;
    const beforePoll = await gameReads();
    await page.evaluate(() => {
      f.games[1].away.score = "7"; f.games[1].stale = false;
      f.status.feeds.nba.stale = false; f.status.feeds.nba.error = null;
      Object.defineProperty(document, "hidden", {configurable:true,get:() => !!f.hidden});
      f.visibility = hidden => { f.hidden = hidden; document.dispatchEvent(new Event("visibilitychange")); };
    });
    await page.clock.runFor(25100);
    assert.equal(await gameReads(), beforePoll + 1);
    assert.equal(await writes(), 1);
    assert.equal(await box("WNBA").isChecked(), true);
    assert.equal(await apply.isEnabled(), true);
    assert.equal(await nba.locator("li").nth(1).locator("strong").innerText(), "Live");
    assert.equal(await nba.locator("li").nth(1).locator("dd").first().innerText(), "7");
    assert.ok(!(await nba.innerText()).includes("Fixture timeout"));
    await page.evaluate(() => f.visibility(true));
    await page.clock.runFor(75100);
    assert.equal(await gameReads(), beforePoll + 1);
    await page.evaluate(() => f.visibility(false));
    assert.equal(await gameReads(), beforePoll + 2);
    assert.equal(await box("WNBA").isChecked(), true);
    await box("WNBA").uncheck();
    await page.evaluate(() => { f.reject = "sports-settings"; });
    await box("NFL").check(); await apply.click();
    assert.match(await page.locator("[data-notice]").innerText(), /Could not verify/);
    assert.equal(await box("NFL").isChecked(), true);
    await page.evaluate(() => { f.reject = "sports-games"; });
    await show();
    assert.equal(await box("NFL").isChecked(), false);
    assert.match(await feed.textContent(), /Could not read the local scores cache/);
    await box("NBA").uncheck(); await box("NHL").uncheck(); await apply.click();
    assert.deepEqual((await calls()).at(-1), ["sports-settings",{leagues:[]}]);
    assert.match(await feed.textContent(), /Subscriptions are off/);
    await page.getByRole("button",{name:/Back to Plugins/}).click();
    assert.equal(await page.locator("main").textContent(), "Plugin catalog");

    await page.evaluate(() => {
      f.reject = ""; f.status.leagues = ["nba"]; f.hold("sports-games"); f.job = showScoreboard();
    });
    await page.waitForFunction(() => f.waitFor === null);
    await page.locator("#lockBtn").click();
    await page.evaluate(() => { f.release(); return f.job; });
    const onLock = await calls();
    await page.clock.runFor(75100);
    assert.deepEqual(await calls(), onLock);
    assert.equal(await page.locator("main").textContent(), "Locked");
    await page.evaluate(() => { f.hold("sports-status"); f.job = showScoreboard(); });
    await page.getByRole("button",{name:/Back to Plugins/}).click();
    await page.evaluate(() => { f.release(); return f.job; });
    assert.equal(await page.locator("main").textContent(), "Plugin catalog");
    await show();
    await page.getByRole("button",{name:/Back to Plugins/}).click();
    const onBack = await calls();
    await page.clock.runFor(75100);
    assert.deepEqual(await calls(), onBack);
    await page.evaluate(() => { f.reject = "sports-status"; });
    await show();
    assert.equal(await apply.isDisabled(), true);
    assert.equal(await box("NBA").isDisabled(), true);
    await page.evaluate(() => { f.reject = ""; f.status.healthy = false; });
    await show();
    assert.equal(await apply.isDisabled(), true);
    assert.match(await feed.textContent(), /unavailable/);
    assert.deepEqual(urls, []);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


class ScoreboardUITests(unittest.TestCase):
    def test_subscriptions_cache_and_lifecycle(self):
        node = shutil.which("node")
        edge = Path(os.getenv("ProgramFiles(x86)", ".")) / "Microsoft/Edge/Application/msedge.exe"
        browser = os.getenv("CAPY_TEST_BROWSER") or shutil.which("chromium") or (str(edge) if edge.is_file() else None)
        if not node or not browser:
            self.skipTest("Local Node and Chromium required")
        modules = Path(node).parent.parent / "node_modules"
        env = os.environ.copy()
        env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), str(modules),
                                                        str(modules / ".pnpm" / "node_modules")]))
        if subprocess.run([node, "-e", "require.resolve('playwright')"], env=env, capture_output=True).returncode:
            self.skipTest("Local Playwright required")
        css = (WEB / "index.html").read_text(encoding="utf-8").split("<style>", 1)[1].split("</style>", 1)[0]
        config = {"browser": browser, "script": str(WEB / "scoreboard.js"), "plugins": str(WEB / "capyplugins.js"), "css": css}
        result = subprocess.run([node, "-e", DRIVER], input=json.dumps(config), env=env, text=True,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
