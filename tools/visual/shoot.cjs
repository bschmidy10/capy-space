#!/usr/bin/env node
// Screenshot every page of Capy Space's web UI, light and dark, at three window sizes, against fixed fixture data.
//
//   node tools/visual/shoot.cjs --out shots [--web app/web] [--browser /path/to/chromium] [--pages home,prefs]
//                               [--sizes 1440x900,1024x720,400x820] [--themes light,dark]
//
// Pages load offline from the web folder with an in-memory /api (no Capy server, no network), the clock fixed and
// animations off, so two runs of the same code give the same pixels. The pictures are named
// <page>-<theme>-<width>x<height>.png, and manifest.json lists each page with any script errors it raised.
// tools/visual/compare.cjs compares two such folders (CI: the pull request's base against its head).
"use strict";
const fs = require("node:fs"), path = require("node:path");
const {chromium} = require("playwright");

const args = Object.fromEntries(process.argv.slice(2).reduce((pairs, arg, i, all) =>
  arg.startsWith("--") ? [...pairs, [arg.slice(2), all[i + 1] && !all[i + 1].startsWith("--") ? all[i + 1] : "1"]] : pairs, []));
const WEB = path.resolve(args.web || path.join(__dirname, "..", "..", "app", "web"));
const OUT = path.resolve(args.out || "visual-shots");
const SIZES = (args.sizes || "1440x900,1024x720,400x820").split(",").map(s => s.split("x").map(Number));
const THEMES = (args.themes || "light,dark").split(",");
const FROZEN = Date.UTC(2026, 5, 16, 16, 30);  // a Tuesday afternoon

// Every destination in the shell (ui.js openShellDestination), plus Ask Capy as someone new sees it.
const PAGES = {
  "home": "home", "home-first-run": "home", "timeline": "timeline", "recall": "recall", "files": "files",
  "askfiles": "askfiles", "clipboard": "clipboard", "snippets": "snippets", "meetings": "meetings",
  "recap": "recap", "filefix": "filefix", "keepawake": "keepawake", "tools": "tools", "prefs": "prefs",
  "capyshield": "capyshield",
  "agent": "agent", "talk": "talk",
  "whatsnew": "whatsnew", "captions": "captions", "clicktodo": "clicktodo",
};
const only = args.pages ? new Set(args.pages.split(",")) : null;

// The data pages show. Anything not listed answers {} (or [] for list-looking paths), as a fresh install would.
const DAY = FROZEN / 1000;
const FIXTURES = {
  "/api/status": {ui_version:1, platform:"macos", lock:{locked:false, method:"Touch ID"}, shield:{healthy:true, enabled:true},
    frames:1284, power:{ac:true}, capture_state:"saving", capture_available:true, paused:false, last_saved:DAY - 40},
  "/api/shield/status": {healthy:true, enabled:true},
  "/api/hub/prefs": {briefing_auto:false},
  "/api/hub/inbox": [], "/api/hub/recent": [],
  "/api/clips": [
    {id:3, kind:"text", text:"Quarterly review moved to Thursday 10:00", app:"Mail", ts:DAY - 120, pinned:true},
    {id:2, kind:"text", text:"https://example.com/roadmap", app:"Safari", ts:DAY - 900},
    {id:1, kind:"text", text:"npm run build -- --watch", app:"Terminal", ts:DAY - 3600}],
  "/api/meetings": [
    {id:"m1", title:"Design review", started:DAY - 7200, duration:1820, summary:"Agreed on the new home layout.", actions:2},
    {id:"m2", title:"Weekly planning", started:DAY - 90000, duration:2400, summary:"Sprint goals and owners.", actions:4}],
  "/api/snippets": {enabled:true, toolbox_on:true, version:"1", usage:{}, versions:[], snippets:[
    {id:"1", trigger:";sig", name:"Email signature", kind:"text", body:"Best,\nAlex", enabled:true},
    {id:"2", trigger:";addr", name:";addr", kind:"text", body:"1 Main Street, Springfield", enabled:true},
    {id:"3", trigger:";fix", name:"Fix spelling and grammar", kind:"ai", body:"Fix the spelling and grammar.", enabled:true}]},
  "/api/snippets/preview": {text:"Best,\nAlex", cursor_back:0, fields:[]},
  "/api/rewind": {frames:[]},
  "/api/recap": {date:"2026-06-16", today:true, previous:"2026-06-15", next:null, minutes:412, first:DAY - 8 * 3600, last:DAY - 60,
    apps:[{name:"VS Code", app:"Code", minutes:168}, {name:"Safari", app:"Safari", minutes:121}, {name:"Slack", app:"Slack", minutes:64}],
    other_apps_minutes:59, sites:[{site:"github.com", minutes:41}],
    worked_on:[{app:"VS Code", raw_app:"Code", title:"budget.py", minutes:96, first:DAY - 7 * 3600}],
    meetings:[{id:"b".repeat(12), title:"Budget review", started:DAY - 4 * 3600, duration:1800, summary:"Agreed the Q3 numbers.", actions:2}],
    headline:"", evening:{enabled:false, time:"18:00"}},
  "/api/history/week": {start:"2026-06-15", end:"2026-06-21", this_week:true, minutes:0, days:[]},
  "/api/keepawake": {platform:"macos", active:false, manual:null, display:false, reasons:[], apps:["Zoom"],
    app_suggestions:["Zoom", "Microsoft Teams", "Keynote"], rules:{downloads:true, apps:false, presenting:true},
    battery_floor:20, rules_on_battery:false, pause_rules_in_low_power:true},
  "/api/agent/status": {state:"idle", steps:[]},
  "/api/recipes": {recipes:[{id:"r1", name:"Weekly report folder", task:"Move this week's reports into Reports/2026",
    steps:[{tool:"move_file"}, {tool:"move_file"}, {tool:"rename_file"}], runs:3}]},
  "/api/convo/status": {active:false, state:"off", turns:[]},
  "/api/convo/start": {ok:true},
  "/api/context/window": {source:"s".repeat(32), app:"Safari", title:"Roadmap – Example"},
};

FIXTURES["/api/clips/manager"] = {items:FIXTURES["/api/clips"], more:false,
  capture:{history:true, images:true, media:true, paused:false, listening:true}};

function fixtureScript({fixtures, frozen, firstRun}) {
  const RealDate = Date;
  class FixedDate extends RealDate {
    constructor(...a) { if (a.length) super(...a); else super(frozen); }
    static now() { return frozen; }
  }
  window.Date = FixedDate;
  Math.random = (() => { let seed = 7; return () => (seed = (seed * 16807) % 2147483647) / 2147483647; })();
  if (!firstRun) localStorage.setItem("capy.firstRunDone", "1");
  localStorage.mrSeen = "first-launch-refresh";
  window.visualFixture = {requests:[]};
  window.fetch = async (input, init = {}) => {
    const pathname = new URL(input, location.href).pathname, method = init.method || "GET";
    visualFixture.requests.push(method + " " + pathname);
    if (Object.hasOwn(fixtures, pathname)) return Response.json(fixtures[pathname]);
    if (method !== "GET") return Response.json({ok:true});
    return Response.json(/(s|list|recent|inbox|history)$/.test(pathname) ? [] : {});
  };
}

const STILL = `*, *::before, *::after { animation: none !important; transition: none !important; caret-color: transparent !important; }`;

(async () => {
  fs.mkdirSync(OUT, {recursive:true});
  const html = fs.readFileSync(path.join(WEB, "index.html"), "utf8");
  const browser = await chromium.launch({executablePath:args.browser || process.env.CAPY_TEST_BROWSER || undefined,
    headless:true, args:["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND", "--font-render-hinting=none",
      "--disable-gpu", "--force-color-profile=srgb"]});
  const manifest = {pages:{}, sizes:SIZES.map(s => s.join("x")), themes:THEMES};
  try {
    for (const [name, destination] of Object.entries(PAGES)) {
      if (only && !only.has(name)) continue;
      const errors = [];
      for (const theme of THEMES) {
        for (const [width, height] of SIZES) {
          const context = await browser.newContext({offline:true, serviceWorkers:"block", viewport:{width, height},
            deviceScaleFactor:1, colorScheme:theme, reducedMotion:"reduce", locale:"en-US", timezoneId:"America/New_York"});
          await context.route("**/*", route => {
            const url = new URL(route.request().url()), asset = url.pathname.slice(1);
            if (url.origin !== "https://capy.invalid") return route.abort();
            if (!asset) return route.fulfill({contentType:"text/html", body:html});
            const file = path.join(WEB, asset);
            if (/^[\w.-]+\.(js|css|png)$/.test(asset) && fs.existsSync(file)) return route.fulfill({path:file});
            return route.fulfill({status:404, body:""});
          });
          await context.addInitScript(fixtureScript, {fixtures:FIXTURES, frozen:FROZEN, firstRun:name === "home-first-run"});
          const page = await context.newPage();
          page.setDefaultTimeout(5000);
          page.on("pageerror", e => errors.push(`${theme} ${width}x${height}: ${String(e).split("\n")[0]}`));
          try {
            await page.goto("https://capy.invalid/?view=home");
            await page.locator("#hubq").waitFor();
            await page.evaluate(t => applyTheme(t), theme);
            if (destination !== "home") await page.evaluate(id => openShellDestination(id), destination);
            // These pages handle failures internally. A screenshot of their retry screen isn't a pass.
            if (destination === "clipboard") await page.locator(".cl-row[data-clip]").first().waitFor({state:"attached"});
            await page.addStyleTag({content:STILL});
            await page.evaluate(() => document.activeElement?.blur?.());
            await page.waitForLoadState("networkidle").catch(() => {});
            await page.waitForTimeout(250);  // fixture replies and their re-render
            await page.screenshot({path:path.join(OUT, `${name}-${theme}-${width}x${height}.png`), animations:"disabled"});
          } catch (error) {
            errors.push(`${theme} ${width}x${height}: ${String(error).split("\n")[0]}`);
          } finally {
            await context.close();
          }
        }
      }
      manifest.pages[name] = {errors};
      process.stdout.write(`${errors.length ? "!" : "✓"} ${name}${errors.length ? ": " + errors[0] : ""}\n`);
    }
  } finally {
    await browser.close();
  }
  fs.writeFileSync(path.join(OUT, "manifest.json"), JSON.stringify(manifest, null, 2) + "\n");
})().catch(error => { console.error(error); process.exitCode = 1; });
