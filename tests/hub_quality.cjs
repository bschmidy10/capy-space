"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));
const url = "http://capy-fixture.invalid/";
const get = (page, id) => page.locator("#" + id);
const textIs = async (page, selector, snippet) =>
  page.locator(selector).filter({hasText:snippet}).first().waitFor();

async function checkLayout(page, selector) {
  for (const [width, zoom] of [[1200,1],[320,1],[640,2]]) {
    await page.setViewportSize({width,height:800});
    await page.evaluate(z => document.documentElement.style.zoom = z, zoom);
    const bounds = await page.locator(selector).evaluateAll(nodes => {
      const left = 0, right = window.innerWidth;
      return nodes.filter(n => n.checkVisibility()).map(node => {
        const rect = node.getBoundingClientRect();
        return {name:node.id || node.className, overflow:Math.max(left - rect.left, rect.right - right,
          node.scrollWidth - node.clientWidth)};
      });
    });
    assert.ok(bounds.length && bounds.every(b => b.overflow <= 2), JSON.stringify({width,zoom,bounds}));
  }
}

async function home(page) {
  await page.evaluate(() => showHome());
  const q = get(page, "hubq"), file = get(page, "hubfile");
  await q.fill("Fixture draft");
  await q.dispatchEvent("keydown", {key:"Enter", isComposing:true, bubbles:true});
  assert.equal(await q.inputValue(), "Fixture draft");
  assert.equal(await page.locator(".msg").count(), 0);
  await page.evaluate(() => {
    window.images = {};
    shrinkImage = file => new Promise((resolve, reject) => images[file.name] = {resolve, reject});
  });
  const pick = name => file.setInputFiles({name, mimeType:"image/png", buffer:Buffer.from([0])});
  await pick("first.png");
  assert.equal(await page.locator("#hubform [type=submit]").isDisabled(), true);
  await pick("second.png");
  const pixel = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+XslkAAAAASUVORK5CYII=";
  await page.evaluate(pixel => images["second.png"].resolve(pixel), pixel);
  await textIs(page, "#attachmentStatus", "Image attached");
  await page.evaluate(() => images["first.png"].reject(Error("old decode")));
  assert.equal(await get(page,"hubimg").locator("img").getAttribute("src"), pixel);
  await get(page, "hubimg").getByRole("button").press("Enter");
  assert.ok(await get(page, "hubatt").evaluate(e => document.activeElement === e));
  await pick("broken.png");
  await page.evaluate(() => images["broken.png"].reject(Error()));
  await textIs(page, "#attachmentStatus", "Couldn’t read");
  await pick("broken.png");
  await page.evaluate(pixel => images["broken.png"].resolve(pixel), pixel);
  await textIs(page, "#attachmentStatus", "Image attached");
  await get(page, "hubimg").getByRole("button").press("Space");
  await page.getByRole("button", {name:"Answer options"}).press("Enter");
  await get(page,"hubscr").press("Enter");
  await textIs(page, "#attachmentStatus", "Couldn’t capture");
  assert.equal(await q.inputValue(), "Fixture draft");

  await page.evaluate(() => {
    let failed = false;
    _fetch = async path => {
      if (path === "/api/create/recent") return Response.json([]);
      if (path === "/api/meetings" && !failed) { failed = true; throw Error("fixture read"); }
      if (path === "/api/meetings") return Response.json([{id:8,status:"done",title:"Fixture meeting",started:2}]);
      if (path === "/api/clips") return Response.json([{id:9,text:"Synthetic clip",app:"Fixture"}]);
      throw Error(path);
    };
    showMeeting = id => window.opened = String(id);
  });
  await page.locator("#homeRecent summary").press("Space");
  await textIs(page, "#recentbox", "couldn’t be loaded");
  await page.getByRole("button", {name:"Try again"}).press("Enter");
  const meeting = page.getByRole("button", {name:/Fixture meeting/});
  await meeting.waitFor();
  await page.keyboard.press("Tab");
  assert.ok(await meeting.evaluate(el => el === document.activeElement));
  await meeting.press("Space");
  assert.equal(await page.evaluate(() => window.opened), "8");
  await meeting.locator(".name").evaluate(el => el.textContent = "SyntheticLongTitle".repeat(12));
  await checkLayout(page,".home-hub,#hubform,.recent button.doc");
}

async function conversation(page) {
  await page.evaluate(() => showHome());
  await page.evaluate(() => {
    window.answers = [new Response("", {status:503}), new Response(""), new Response('{"t":"Recovered"}')];
    fetch = async () => answers.shift();
  });
  const ask = q => page.evaluate(q => handle(q, "chat"), q);
  await ask("one"); await textIs(page, ".msg.ai", "HTTP 503");
  const retry = page.getByRole("button", {name:"Edit and retry"}).first();
  await get(page,"hubq").fill("another draft");
  await retry.press("Space");
  assert.equal(await get(page,"hubq").inputValue(), "another draft");
  await get(page,"hubq").fill("");
  await retry.press("Enter");
  assert.equal(await get(page,"hubq").inputValue(), "one");
  assert.equal(await page.locator(".msg.me").count(), 1);
  await ask("two"); await textIs(page, ".msg.ai", "empty reply");
  await ask("three"); await textIs(page, ".msg.ai", "Recovered");
  await page.evaluate(() => {
    window.applyCount = 0;
    const old = api;
    api = async (p, b) => {
      if (p.startsWith("/api/settings/search")) return p.includes("NoMatch") ? [] :
        [{title:"Theme",score:1,description:"Synthetic theme",uri:"fixture:theme",action:"theme"}];
      if (p === "/api/settings/apply") {
        applyCount++;
        if (applyCount === 1) return new Promise(r => window.commit = () => r({before:"light",after:"dark"}));
        if (applyCount === 2) return {error:"fixture declined"};
        return {before:"dark",after:"light"};
      }
      if (p === "/api/settings/open") throw Error("fixture");
      return old(p, b);
    };
  });
  await page.evaluate(() => handle("NoMatch", "settings"));
  await textIs(page, ".msg.ai", "No matching setting");
  await page.evaluate(() => handle("Synthetic theme", "settings"));
  const card = page.locator(".card.setting"), apply = card.getByRole("button", {name:"Apply",exact:true});
  assert.ok(await apply.isDisabled());
  await card.getByRole("button", {name:"Dark"}).press("Space");
  await apply.press("Enter");
  assert.ok(await apply.isDisabled());
  await page.evaluate(() => { hub.chat.push({role:"user",content:"Another turn"}); renderConv(); });
  await page.evaluate(() => commit());
  await textIs(page,".sres","Applied");
  await card.getByRole("button", {name:"Open Settings page"}).press("Enter");
  await textIs(page, ".card.setting", "Couldn’t open Windows Settings");
  await page.evaluate(async () => { await showPrefs(); await showHome(); });
  const undo = card.getByRole("button",{name:"Undo"});
  await undo.press("Space"); await textIs(page, ".card.setting", "Couldn’t undo");
  await undo.press("Enter"); await textIs(page, ".sres", "Restored to light");
  assert.equal(await page.evaluate(() => applyCount), 3);
  await checkLayout(page,"#conv,.msg.ai,.card.setting");

  await page.evaluate(() => {
    showHome();
    window.showScoreboard = async () => {
      setNav("capyplugins");
      main.innerHTML = "<h1>Fixture Sports Scores</h1>";
    };
    fetch = async () => new Response(JSON.stringify({web:{kind:"scoreboard",outcome:"source_disabled"}}) + "\n" +
      JSON.stringify({t:"Choose a league to get scores."}) + "\n");
  });
  await ask("NHL scores today");
  await textIs(page, ".msg.ai", "Choose a league to get scores");
  await page.getByRole("button", {name:"Choose leagues",exact:true}).press("Enter");
  await page.getByRole("heading", {name:"Fixture Sports Scores"}).waitFor();
}

async function settings(page) {
  await page.evaluate(() => showPrefs());
  const select = id => page.locator('[data-section="prefs-' + id + '"]').press("Enter");
  await select("privacy");
  const days = get(page, "pref-retention_days"), save = get(page, "psave2");
  await days.fill("9000");
  await save.press("Enter");
  assert.ok(await days.evaluate(e => e === document.activeElement && !e.validity.valid));
  assert.deepEqual(await page.evaluate(() => writes), []);
  await days.fill("20");
  await save.press("Enter");
  assert.ok(await save.isDisabled());
  await days.fill("22");
  await page.evaluate(() => finish({changed:["retention_days"]}));
  await textIs(page, "#pmsg2", "newer edits");
  assert.deepEqual(await page.evaluate(() => writes), [{retention_days:20}]);
  await save.press("Enter"); await page.evaluate(() => fail());
  await textIs(page, "#pmsg2", "try again");
  await save.press("Enter"); await page.evaluate(() => finish({changed:["retention_days"]}));
  await textIs(page, "#pmsg2", "applied");
  await select("appearance");
  await get(page,"pref-hub_style").selectOption("active");
  await save.press("Enter");
  await page.evaluate(() => showPrefs()); await select("appearance");
  await get(page,"pref-hub_style").selectOption("window");
  await page.evaluate(() => finish({hub_style:"active",changed:["hub_style"]}));
  assert.equal(await get(page,"pref-hub_style").inputValue(), "window");
  assert.equal(await get(page,"pmsg2").textContent(), "1 unsaved change");
  await select("features"); await page.locator("#prefs-power > summary").press("Enter");
  await page.getByRole("button", {name:"Custom",exact:true}).press("Space");
  const knob = page.getByRole("slider",{name:"On battery · Max CPU",exact:true});
  await knob.press("ArrowRight");
  assert.equal(await knob.getAttribute("aria-valuetext"), "55%");
  assert.equal(await page.evaluate(() => reads.filter(x => x === "/api/power").length), 1);
  for (const [width, zoom] of [[1200,1],[320,1],[640,2]]) {
    await page.setViewportSize({width,height:800});
    await page.evaluate(z => document.documentElement.style.zoom = z, zoom);
    const bounds = await page.evaluate(() => {
      const panel = document.querySelector("#preferences"), rect = panel.getBoundingClientRect();
      const inputs = [...panel.querySelectorAll(".power-knob input")];
      return [panel.scrollWidth - panel.clientWidth, ...inputs.map(el => {
        const box = el.getBoundingClientRect();
        return Math.max(rect.left - box.left, box.right - rect.right, 16 - box.width);
      })];
    });
    assert.ok(bounds.every(n => n <= 1), JSON.stringify({width,zoom,bounds}));
  }
}

async function tools(page) {
  await page.evaluate(() => {
    let first = true;
    const old = api;
    api = (p,b) => { if (p === "/api/lock/status" && first) { first = false; throw Error("fixture unavailable"); } return old(p,b); };
    showCapyFind = async () => { setNav("capyfind"); main.innerHTML = '<section class="capytools"><h1>Fixture Find</h1></section>'; };
    return openCapyUtility("capyfind");
  });
  await page.getByRole("button",{name:"Try again"}).press("Space");
  await page.getByRole("heading",{name:"Fixture Find"}).waitFor();
  await page.evaluate(() => {
    const old = api;
    api = (p,b) => p === "/api/lock/status" ? {locked:true} : old(p,b);
    requireUnlock = () => new Promise(r => window.unlock = r);
    return openCapyUtility("capyfind");
  });
  await page.getByRole("button",{name:"Unlock with Windows Hello"}).press("Enter");
  await page.evaluate(() => showHome());
  await page.evaluate(() => unlock());
  await get(page,"hubq").waitFor();
  assert.equal(await page.locator("[data-utility-locked]").count(), 0);
  await page.evaluate(() => {
    let calls = 0;
    api = async () => ({locked:false});
    showCapyFind = async () => {
      setNav("capyfind"); main.innerHTML = '<section class="capytools"><h1>New visit</h1></section>';
      if (!calls++) await new Promise((_, reject) => window.oldFail = () => reject(Error("stale load")));
    };
    void openCapyUtility("capyfind");
  });
  await page.waitForFunction(() => typeof oldFail === "function");
  await page.evaluate(() => openCapyUtility("capyfind"));
  await page.evaluate(() => oldFail());
  await page.getByRole("heading",{name:"New visit"}).waitFor();
  assert.equal(await page.getByRole("alert").count(), 0);
  await checkLayout(page,".capytools");
}

async function jobs(page) {
  await page.evaluate(() => showHome());
  await page.evaluate(() => {
    hub.mode = "create";
    window.outcomes = [
      {status:"cancelled",images:[{name:"fixture-partial"}]},
      {status:"error",error:"Fixture engine error"}, null,
      {status:"done",images:[{name:"fixture-finished"}]},
    ];
    const old = api;
    api = async (p,b) => {
      if (p === "/api/create") return {id:"a",status:"queued"};
      if (p === "/api/create/job/a") {
        const result = outcomes.shift(); if (!result) throw Error("fixture disconnect"); return result;
      }
      return old(p,b);
    };
    genCard = x => "<span>" + esc(x.name) + "</span>";
  });
  for (const expected of ["Image creation cancelled", "Fixture engine error", "Couldn’t check", "fixture-finished"]) {
    await get(page,"hubq").fill("Draw synthetic shapes");
    await get(page,"hubq").press("Enter");
    await textIs(page,".msg.ai","Image queued");
    await textIs(page,".msg.ai",expected);
    assert.equal(await page.locator("#conv .spinner").count(), 0);
    assert.ok(await page.locator("#hubform [type=submit]").isEnabled());
  }
  await textIs(page,".msg.ai","fixture-partial");
  assert.deepEqual(await page.evaluate(() => outcomes), []);
}

(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser, headless:true, args:[
    "--disable-background-networking","--disable-component-update","--disable-sync","--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const page = await browser.newPage({offline:true, serviceWorkers:"block", viewport:{width:1200,height:800}});
    page.setDefaultTimeout(4000);
    const errors = [], unexpected = [];
    page.on("pageerror", err => errors.push(err.message));
    await page.route("**/*", r => {
      if (r.request().isNavigationRequest() && r.request().url() === url) {
        return r.fulfill({contentType:"text/html", body:'<!doctype html><meta charset=utf-8><nav class="nav"><button class="brand-home">Home</button><button id="homeBtn">Home</button></nav><main id="main"></main>'});
      }
      unexpected.push(r.request().url()); return r.abort();
    });
    await page.goto(url);
    await page.addStyleTag({content:cfg.css + fs.readFileSync(path.join(cfg.web,"liquid.css"),"utf8")});
    await page.evaluate(() => {
      window.$ = s => document.querySelector(s);
      window.main = $("main"); window.navRevision = 0;
      window.setNav = () => ++navRevision;
      window.icon = window.capy = () => "";
      window.esc = s => String(s ?? "").replace(/[&<>"']/g,c => "&#"+c.charCodeAt(0)+";");
      window.thinking = () => '<span class="spinner"></span>';
      window.showMeeting = window.showCapyFind = window.requireUnlock = window.genCard = window.showShieldSettings = () => {};
      window.writes = []; window.reads = [];
      window.api = async (p,b) => {
        if (b !== undefined && p === "/api/prefs/all") {
          writes.push(b); return new Promise((res,rej) => { window.finish = res; window.fail = () => rej(Error()); });
        }
        reads.push(p);
        switch (p) {
          case "/api/hub/prefs": return {briefing_auto:false, hub_hotkey:"copilot"};
          case "/api/prefs/all": return {interval_seconds:5,idle_pause_seconds:60,retention_days:14,lock_minutes:0};
          case "/api/status": return {lock:{locked:false}};
          case "/api/lock/status": return {locked:false};
          case "/api/vision/screen": throw Error("synthetic capture failure");
          case "/api/power": return {engine:"llamacpp",mode:"windows",effective:"windows",
            custom:{ac:{cpu_max:50},dc:{cpu_max:50}},npu_modes:["balanced"],
            presets:Object.fromEntries(["performance","balanced","efficiency","saver"].map(m => [m,{label:m}]))};
          default: throw Error("Unexpected fixture read " + p);
        }
      };
      window._fetch = window.fetch = async p => { throw Error("Unexpected fixture fetch " + p); };
    });
    if (cfg.case === "settings") await page.addStyleTag({path:path.join(cfg.web,"settings-workspace.css")});
    await page.addScriptTag({path:path.join(cfg.web,"hub.js")});
    await ({home,conversation,settings,tools,jobs})[cfg.case](page);
    assert.deepEqual(errors, []);
    assert.deepEqual(unexpected, []);
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });

