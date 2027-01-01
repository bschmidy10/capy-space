"use strict";
// Ask Capy's Today strip, past chats sidebar and window chip, in offline Chromium with an in-memory app transport.
// Run by test_ask_capy_home_ui.py: node ask_capy_home.cjs <browser> <web folder> <case> [screenshot folder]
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const {chromium} = require("playwright");
const [executablePath, web, scenario, proof] = process.argv.slice(2);
const axePath = () => process.env.CAPY_AXE_SOURCE || require.resolve("axe-core/axe.min.js");

function transport({today, windowSource}) {
  const now = Date.now() / 1000;
  window.localStorage.mrOnboarded = "1";
  const bridge = Object.assign(new EventTarget(), {platform:"macos", postMessage:v => fixture.host.push(v)});
  window.chrome = {webview:bridge};
  window.fixture = {host:[], writes:[], webchat:[], locked:false, windowSource,
    chats:[{id:"a".repeat(32), title:"Q4 launch checklist", saved_at:now - 600, pinned:true},
           {id:"b".repeat(32), title:"Pricing questions", saved_at:now - 3600, pinned:false},
           {id:"c".repeat(32), title:"Offsite agenda", saved_at:now - 3 * 86400, pinned:false}],
    receive: data => bridge.dispatchEvent(new MessageEvent("message", {data}))};
  const listed = query => {
    const rows = fixture.chats.filter(c => !query || c.title.toLowerCase().includes(query.toLowerCase()));
    return [...rows.filter(c => c.pinned), ...rows.filter(c => !c.pinned).sort((a, b) => b.saved_at - a.saved_at)];
  };
  window.fetch = async (input, init = {}) => {
    const url = new URL(input, location.href), p = url.pathname, method = init.method || "GET";
    const locked = () => Response.json({locked:true}, {status:423});
    if (method !== "GET") {
      if (p === "/api/llm/prepare" || p === "/api/context/prefetch") return Response.json({started:true});
      const body = JSON.parse(init.body);
      fixture.writes.push([p, body.action || null]);
      if (p === "/api/prefs/all") {
        (fixture.webChanges ??= []).push(body);
        return Response.json(body);
      }
      if (p === "/api/webchat") {
        fixture.webchat.push(body);
        const hint = body.window_hint;
        const used = hint && /this (page|window)/i.test(body.messages.at(-1).content)
          ? JSON.stringify({screen:{app:hint.app, title:hint.title, ms:9}}) + "\n" : "";
        return new Response(used + JSON.stringify({t:used ? "The page compares three plans." : "A fixture reply."}) + "\n");
      }
      if (p === "/api/chat-archive") {
        if (fixture.locked) return locked();
        const row = fixture.chats.find(c => c.id === body.id);
        if (body.action === "keep") {
          const kept = row || {id:String(fixture.chats.length).repeat(32).slice(0, 32), pinned:false};
          Object.assign(kept, {title:row?.renamed ? row.title : body.title, saved_at:Date.now() / 1000, messages:body.messages});
          if (!row) fixture.chats.push(kept);
          return Response.json({id:kept.id, title:kept.title, saved_at:kept.saved_at, pinned:kept.pinned});
        }
        if (!row) return Response.json({error:"Saved chat is no longer available."}, {status:404});
        if (body.action === "pin") row.pinned = body.pinned;
        if (body.action === "rename") Object.assign(row, {title:body.title, renamed:true});
        if (body.action === "delete") fixture.chats.splice(fixture.chats.indexOf(row), 1);
        return Response.json(body.action === "delete" ? {ok:true} : row);
      }
      throw Error("Unexpected fixture write " + p);
    }
    if (p === "/api/chat-archive") {
      if (fixture.locked) return locked();
      const id = url.searchParams.get("id");
      if (id) {
        const row = fixture.chats.find(c => c.id === id);
        return Response.json({title:row.title, saved_at:row.saved_at,
          messages:row.messages || [{role:"user", content:row.title + "?"}, {role:"assistant", content:"Saved answer for " + row.title}]});
      }
      return Response.json(listed(url.searchParams.get("q") || ""));
    }
    if (fixture.assist) {
      const sources = {
        "/api/files": {files:[{id:4, name:"Maya.pdf", path:"Documents/Maya.pdf", mtime:now}]},
        "/api/search": [{id:42, title:"Maya design", ts:now-120, app:"Test"}],
        "/api/meetings": [{id:"prior", title:"Design review with Maya", status:"done", started:now-1000}],
        "/api/meetings/prior": {notes:{decisions:["Reuse the deck"], open_questions:["Which slide?"]}},
        "/api/clips": [{id:3, text:"Copied from Maya", ts:now-55, app:"Test"}],
      };
      if (p in sources) return fixture.locked ? locked() : Response.json(sources[p]);
    }
    if (p === "/api/status" && fixture.offline) throw Error("Status unavailable");
    if (p === "/api/today" || p === "/api/clips/manager") {
      if (fixture.locked) return locked();
      const response = Response.json(p === "/api/today" ? fixture.day || today(now)
        : {items:fixture.clip ? [{id:1, text:fixture.clip, kind:"text"}] : [], more:false});
      // Simulate a body that finishes parsing after a lock or a second show.
      if (fixture.hold) {
        const parse = response.json.bind(response);
        response.json = async () => {
          await new Promise(resolve => fixture.hold.push(resolve));
          return parse();
        };
      }
      return response;
    }
    if (p === "/api/setup") return Response.json({state:"ready"});
    if (p === "/api/context/window") return Response.json(fixture.locked ? {reason:"Unlock Capy to choose a window.", locked:true}
      : fixture.windowSource ? {source:"s".repeat(32), ...fixture.windowSource} : {reason:"Switch to the window you want to use."});
    const replies = {
      "/api/status": {ui_version:1, platform:"macos", lock:{locked:fixture.locked, method:"Touch ID"},
        shield:{healthy:true, enabled:true}, frames:10, power:{}},
      "/api/shield/status": {healthy:true, enabled:true}, "/api/hub/prefs": {briefing_auto:false},
      "/api/toolbox": {tools:[]}, "/api/snippets":{snippets:[], enabled:true},
      "/api/meetings/status":{}, "/api/meetings/inputs":[], "/api/hub/inbox": [], "/api/rewind": {frames:[]},
      "/api/meetings": [], "/api/create/recent": [], "/api/clips": [], "/api/lock/status": {locked:fixture.locked},
    };
    if (p in replies) return Response.json(replies[p]);
    throw Error("Unexpected fixture read " + p);
  };
}

const TODAY = now => ({
  meeting: {title:"Design review with Maya", start:now + 35 * 60, end:now + 65 * 60, people:3, now:false, source:"Calendar"},
  moments: [{id:41, ts:now - 300, app:"Figma", title:"Overlay home"}, {id:40, ts:now - 2400, app:"Mail", title:"Re: Offsite plans"}],
});

async function open(browser, options = {}) {
  const context = await browser.newContext({offline:true, serviceWorkers:"block", viewport:{width:1512, height:940}});
  const page = await context.newPage(), errors = [];
  page.setDefaultTimeout(4000);
  page.on("pageerror", e => errors.push(String(e)));
  const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
  await context.route("**/*", route => {
    const url = new URL(route.request().url()), asset = url.pathname.slice(1);
    if (url.origin === "https://shell.invalid") {
      if (!asset) return route.fulfill({contentType:"text/html", body:html});
      if (/^[\w.-]+\.(?:js|css|png)$/.test(asset) && fs.existsSync(path.join(web, asset))) return route.fulfill({path:path.join(web, asset)});
    }
    return route.abort();
  });
  await page.addInitScript(`(${transport})({today:${TODAY}, windowSource:${JSON.stringify(options.windowSource ?? null)}})`);
  await page.emulateMedia({colorScheme:"light", reducedMotion:"reduce"});
  await page.goto("https://shell.invalid/?view=home&overlay=1");
  await page.evaluate(() => fixture.receive({type:"show", view:"home", bg:"native"}));
  await page.locator("#hubq").waitFor();
  return {page, errors};
}

const shot = async (page, name) => { if (proof) await page.screenshot({path:path.join(proof, `ask-home-${name}.png`)}); };
const scanAxe = async (page, label) => {
  if (!await page.evaluate(() => !!window.axe)) await page.addScriptTag({path:axePath()});
  const {violations} = await page.evaluate(() => axe.run({runOnly:{type:"tag", values:["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]}}));
  assert.deepEqual(violations.map(v => ({id:v.id, nodes:v.nodes.map(n => n.target)})), [], label);
};

const cases = {
  async globe(browser) {
    const {page, errors} = await open(browser);
    const globe = page.locator("#hubPublicWeb"), q = page.locator("#hubq");
    await q.fill("Unsent draft");
    await page.waitForFunction(() => document.querySelector("#hubPublicWeb")?.disabled === false);
    assert.equal(await globe.getAttribute("aria-pressed"), "true");  // on with Shield on, with nothing to approve
    assert.match(await globe.getAttribute("title"), /removes private details/);
    const [g, screen] = await Promise.all([globe.boundingBox(), page.locator("#hubscr").boundingBox()]);
    assert.ok(g.x + g.width <= screen.x && Math.abs(g.y - screen.y) < 4);
    await globe.click();
    await page.locator('#hubPublicWeb[aria-pressed="false"]').waitFor();
    assert.equal(await q.inputValue(), "Unsent draft");
    assert.equal(await page.evaluate(() => document.activeElement.id), "hubq");
    await globe.click();
    await page.locator('#hubPublicWeb[aria-pressed="true"]').waitFor();
    assert.equal(await page.locator("#shieldIndicator").getAttribute("data-state"), "on");
    assert.deepEqual(await page.evaluate(() => fixture.webChanges), [{web_auto:false},{web_auto:true}]);
    assert.equal(await q.inputValue(), "Unsent draft");
    assert.deepEqual(errors, []);
    await page.context().close();
  },
  async assist(browser) {
    const {page, errors} = await open(browser);
    await page.evaluate(() => { fixture.assist = true; });
    await page.locator("[data-ov-prep]").click();
    const dialog = page.locator(".work-assist");
    await dialog.getByText("Reuse the deck").waitFor();
    await dialog.getByText("Maya.pdf", {exact:true}).waitFor();
    await dialog.getByText("Copied from Maya").waitFor();
    await page.evaluate(() => { fixture.locked=true; syncCapyChatAccess(false,true); });
    assert.equal(await dialog.count(), 0);
    const html = await page.evaluate(() => capyAssist.evidence("The budget was 42 dollars [1]. No related sources here.",
      [{text:"<b>The budget was 42 dollars</b>"}, {text:"The budget was 34 dollars"}]));
    assert.ok(html.includes("<mark>budget") && html.includes("different numbers") && html.includes("No citation"));
    assert.ok(!html.includes("<b>The"));
    assert.deepEqual(errors, []);
    await page.context().close();
  },
  async search(browser) {
    const {page, errors} = await open(browser);
    await page.evaluate(() => { fixture.assist = true; });
    const picker = page.locator("#toolPicker"), query = page.locator("#toolQuery"), found = page.locator("#everythingResults");
    await page.keyboard.press("Meta+k");
    await query.fill("maya");
    for (const text of ["Maya.pdf", "Maya design", "Copied from Maya", "Design review with Maya"])
      await found.getByText(text, {exact:true}).waitFor();
    assert.equal(await page.locator("#noTools").isVisible(), false);
    // The arrow keys go through the found items and end on the question.
    await page.keyboard.press("ArrowUp");
    assert.equal(await page.evaluate(() => document.activeElement.id), "askFromSearch");
    await page.keyboard.press("ArrowUp");
    assert.match(await page.evaluate(() => document.activeElement.textContent), /Design review with Maya/);
    // Nothing found stays behind when Capy locks, and a locked Capy offers to unlock instead of searching.
    await page.evaluate(() => { fixture.locked = true; syncCapyChatAccess(false, true); });
    assert.equal(await found.locator(".found").count(), 0);
    await query.fill("may");
    await found.getByRole("button", {name:/Unlock to search/}).waitFor();
    assert.equal(await found.getByText("Maya.pdf").count(), 0);
    await page.evaluate(() => { fixture.locked = false; window.capyUnlocked = true; syncCapyChatAccess(true); });
    // Enter waits for the search, then opens the first item found.
    await query.fill("maya pdf");
    await page.evaluate(() => { window.openedItem = null; window.openProjectItem = item => { window.openedItem = item; }; });
    await query.press("Enter");
    await picker.waitFor({state:"hidden"});
    assert.equal(await page.evaluate(() => openedItem?.kind), "file");
    assert.equal(await query.inputValue(), "");
    assert.equal(await found.locator(".found").count(), 0);
    // Esc closes the search and the home page's menu, and leaves the overlay open.
    const hides = () => page.evaluate(() => fixture.host.filter(m => m === "hide").length);
    const before = await hides();
    await page.keyboard.press("Meta+k");
    await page.keyboard.press("Escape");
    await picker.waitFor({state:"hidden"});
    await page.locator("#chatMore").click();
    await page.locator("#chatMoreMenu").waitFor();
    await page.keyboard.press("Escape");
    await page.locator("#chatMoreMenu").waitFor({state:"hidden"});
    assert.equal(await hides(), before);
    await page.keyboard.press("Escape");
    assert.equal(await hides(), before + 1);
    // The last row asks Capy the same words.
    await page.keyboard.press("Meta+k");
    await query.fill("when is the offsite");
    await page.evaluate(() => { window.asked = null; window.handle = (...args) => { window.asked = args; }; });
    await page.locator("#askFromSearch").click();
    assert.deepEqual(await page.evaluate(() => asked), ["when is the offsite", "auto"]);
    assert.deepEqual(errors, []);
    await page.context().close();
  },
  async layout(browser) {
    const {page, errors} = await open(browser);
    await page.locator(".ov-favorites").getByText("Q4 launch checklist").waitFor();
    await page.locator("#chatMore").click();
    await page.locator("#homeCustomize").click();
    const dialog = page.locator(".home-editor");
    await dialog.locator('[data-list="hidden"][value="clips"]').uncheck();
    await dialog.locator('[data-list="hiddenNav"][value="projects"]').uncheck();
    await dialog.locator('[data-list="favorites"][value="recap"]').check();
    await dialog.locator('[data-choice="tools"][data-step="-1"]').click();
    await dialog.locator("[data-save]").click();
    assert.equal(await page.locator(".ov-dash .ov-row").first().getAttribute("aria-labelledby"),"ov-tools-title");
    assert.equal(await page.locator("#appNav [data-nav=projects]").isHidden(),true);
    await page.locator(".ov-favorites").getByText("Day in review").waitFor();
    assert.equal(await page.locator(".ov-clips").isHidden(),true);
    await page.evaluate(() => { fixture.locked=true; window.syncCapyChatAccess(false,true); });
    assert.equal(await page.locator(".ov-favorites").getByText("Q4 launch checklist").count(),0);
    assert.deepEqual(errors,[]);
  },
  async today(browser) {
    const {page, errors} = await open(browser, {windowSource:{app:"Safari", title:"Pricing – Acme Cloud"}});
    const strip = page.locator(".ov-today");
    await strip.getByText("Design review with Maya").waitFor();
    assert.match(await strip.textContent(), /In 35 minutes · 3 other people/);
    // The first-run card has its own questions, so the suggestions wait for it to go.
    assert.equal(await page.locator(".ov-ask").isVisible(), false);
    await page.locator('#firstRun [data-first-run="skip"]').click();
    assert.deepEqual(await page.locator("#hubform ~ .ov-ask [data-ov-ask]").allTextContents().then(t => t.map(s => s.trim())),
      ["Summarize this page", "What are the key points on this page?", "What did I work on today?"]);
    await scanAxe(page, "Today strip");
    await shot(page, "today");
    // A moment opens Screen history at that snapshot; the meeting opens Meeting notes.
    await page.evaluate(() => { window.opened = []; openShellDestination = (id, state) => opened.push([id, state ?? null]); });
    await strip.getByRole("button", {name:/Overlay home/}).click();
    await strip.getByRole("button", {name:/Design review/}).click();
    assert.deepEqual(await page.evaluate(() => opened), [["timeline", {selected:41}], ["meetings", null]]);
    // A suggested question is asked at once, with the window the chip shows.
    await page.locator(".ov-ask").getByRole("button", {name:"Summarize this page"}).click();
    await page.locator("#conv .msg.ai").getByText("compares three plans").waitFor();
    assert.deepEqual(await page.evaluate(() => fixture.webchat[0].window_hint), {app:"Safari", title:"Pricing – Acme Cloud"});
    assert.equal(await page.locator("#conv .msg.me .msg-context").textContent(), "With Safari · Pricing – Acme Cloud");
    // Locked: the strip says so and reads nothing private.
    await page.evaluate(() => { fixture.locked = true; hub.chat.length = 0; showHome(null, true); });
    await page.waitForTimeout(500);
    await page.locator(".ov-today").getByText("Unlock Capy to see your meetings").waitFor();
    assert.equal(await page.locator(".ov-today [data-ov-moment]").count(), 0);
    assert.deepEqual(errors, []);
  },

  async chip(browser) {
    const {page, errors} = await open(browser, {windowSource:{app:"Preview", title:"Contract.pdf"}});
    const chip = page.locator("#windowContextChip");
    await chip.getByText("Used when you ask about it").waitFor();
    assert.equal(await page.locator("#windowContextLabel").textContent(), "Preview · Contract.pdf");
    await scanAxe(page, "Window chip");
    await shot(page, "chip");
    // A general question goes with the hint, but the server reads no window for it, so no window shows on the question.
    await page.locator("#hubq").fill("What's a good name for a cat?");
    await page.locator("#hubq").press("Enter");
    await page.locator("#conv .msg.ai").getByText("A fixture reply.").waitFor();
    assert.deepEqual(await page.evaluate(() => fixture.webchat[0].window_hint), {app:"Preview", title:"Contract.pdf"});
    assert.equal(await page.locator("#conv .msg-context").count(), 0);
    // Removing the chip sends no window with the next question, until Capy is shown again.
    await chip.getByRole("button", {name:"Don’t use this window"}).click();
    assert.equal(await chip.isVisible(), false);
    assert.equal(await page.evaluate(() => document.activeElement.id), "hubq");
    await page.locator("#hubq").fill("Summarize this window");
    await page.locator("#hubq").press("Enter");
    await page.waitForFunction(() => fixture.webchat.length === 2 && !hub.chat.some(m => m.pending));
    assert.equal(await page.evaluate(() => fixture.webchat[1].window_hint), undefined);
    await page.evaluate(() => fixture.receive({type:"show", view:"home", bg:"native"}));
    await chip.getByText("Preview · Contract.pdf").waitFor();
    // Temporary chat and an attached image never carry a window.
    await page.evaluate(() => { hub.temporary = true; $("#hubq").refreshWindowContext(); });
    assert.equal(await chip.isVisible(), false);
    assert.deepEqual(errors, []);
  },

  async privacy(browser) {
    const {page, errors} = await open(browser, {windowSource:{app:"Safari", title:"Initial page"}});
    await page.locator("#firstRun [data-first-question]").first().waitFor();
    // A first-run card left open beyond the source lifetime must never send to a different window.
    await page.evaluate(() => {
      const now = Date.now();
      Date.now = () => now + 80000;
      fixture.windowSource = {app:"Mail", title:"Another window"};
    });
    await page.locator("#firstRun [data-first-question]").first().click();
    await page.locator("#firstRun").getByText(/Another window/).waitFor();
    await page.evaluate(() => { fixture.stale = document.querySelector("[data-first-question]"); });
    await page.locator("#chatMore").click();
    await page.locator("#chatTemporary").click();
    assert.equal(await page.locator("#firstRun, [data-ov-window], #windowContextChip:not([hidden])").count(), 0);
    await page.evaluate(() => fixture.stale.click());
    assert.equal(await page.evaluate(() => fixture.webchat.length), 0);
    // Even a stale caller passing a previously valid explicit source cannot turn off Temporary chat.
    await page.evaluate(() => handle("A private question", "auto", false, null, "s".repeat(32)));
    const [request] = await page.evaluate(() => fixture.webchat);
    assert.equal(request.temporary, true);
    assert.equal(request.web, false);
    assert.equal(request.window_source, undefined);
    assert.equal(request.window_hint, undefined);
    assert.equal(await page.evaluate(() => fixture.writes.some(w => w[1] === "keep")), false);
    assert.deepEqual(errors, []);
  },

  async resume(browser) {
    const {page, errors} = await open(browser, {windowSource:{app:"Safari", title:"Initial page"}});
    const previews = ".ov-clip, [data-ov-moment], [data-ov-meeting]";
    await page.locator("#firstRun").getByText(/Initial page/).waitFor();
    await page.locator(".ov-today").getByText("Design review with Maya").waitFor();
    await page.locator("#hubq").fill("Unsent draft");
    await page.evaluate(() => {
      fixture.receive({type:"hide"});
      Object.defineProperty(document, "hidden", {configurable:true, value:true});
      document.dispatchEvent(new Event("visibilitychange"));
      fixture.windowSource = {app:"Mail", title:"Reopened inbox"};
      fixture.day = {moments:[{id:5, title:"New moment", app:"Mail", ts:Date.now()/1000}]};
      fixture.clip = "New copy";
      fixture.receive({type:"show", view:"home", bg:"native"});
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await page.locator("#windowContextLabel").getByText(/Reopened inbox/).waitFor();
    await page.locator("#firstRun").getByText(/Reopened inbox/).waitFor();
    await page.locator(".ov-clips").getByText("New copy").waitFor();
    await page.locator(".ov-today").getByText("New moment").waitFor();
    assert.equal(await page.locator("[data-ov-window]").count(), 2);
    assert.equal(await page.locator("#windowContextReview:modal").count(), 0);
    assert.equal(await page.locator("#hubq").inputValue(), "Unsent draft");
    for (const fault of ["locked", "offline"]) {
      await page.evaluate(async key => { fixture[key] = true; await refreshStatus(); }, fault);
      assert.equal(await page.locator(previews).count(), 0);
      assert.equal(await page.locator("#chatHistory [data-chat-open]").count(), 0);
      assert.equal(await page.locator("#windowContextLabel").textContent(), "");
      assert.equal(await page.locator(".lockov").count(), 0);
      await page.evaluate(async key => { fixture[key] = false; await refreshStatus(); }, fault);
      await page.locator(".ov-clips").getByText("New copy").waitFor();
      await page.locator(".ov-today").getByText("New moment").waitFor();
    }
    await page.evaluate(() => {
      fixture.hold = [];
      fixture.receive({type:"hide"});
      fixture.receive({type:"show", view:"home", bg:"native"});
    });
    await page.waitForFunction(() => fixture.hold.length >= 2);
    await page.evaluate(async () => {
      fixture.locked = true;
      await refreshStatus();
      fixture.hold.forEach(release => release());
      fixture.hold = null;
    });
    await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.equal(await page.locator(previews).count(), 0);
    assert.doesNotMatch(await page.locator(".ov-dash").textContent(), /New moment|New copy/);
    assert.deepEqual(errors, []);
  },

  async navigation(browser) {
    const {page, errors} = await open(browser, {});
    const session = await page.context().newCDPSession(page);
    const count = async () => (await session.send("Runtime.evaluate", {
      expression:"(getEventListeners(document).pointerdown || []).length", includeCommandLineAPI:true
    })).result.value;
    const initial = await count();
    assert.ok(initial > 0);
    await page.evaluate(async () => { for (let i = 0; i < 12; ++i) await showHome(null, true); });
    assert.equal(await count(), initial, "Leaving Home must detach the previous outside-click listener");
    await session.detach();
    for (const [view, field] of [["meetings","msearch"], ["snippets","snipSearch"]]) {
      await page.evaluate(id => openShellDestination(id), view);
      await page.locator("#" + field).waitFor();
      await page.locator("#commandTrigger").focus();
      await page.keyboard.press("Meta+f");
      assert.equal(await page.evaluate(() => document.activeElement.id), field);
    }
    await page.evaluate(() => showWhatsNew());
    assert.doesNotMatch(await page.locator("#main").textContent(), /Image Creator/);
    assert.deepEqual(errors, []);
  },

  async history(browser) {
    const {page, errors} = await open(browser, {});
    const side = page.locator("#chatHistory");
    await side.locator("[data-chat-open]", {hasText:"Q4 launch checklist"}).waitFor();
    assert.deepEqual(await side.locator("h3").allTextContents(), ["Pinned", "Recent"]);
    // Docked open, the panel closes itself and the Chats button brings it back.
    assert.equal(await page.locator("#chatHistoryToggle").isVisible(), false);
    await side.getByRole("button", {name:"Close chats"}).click();
    assert.equal(await side.isVisible(), false);
    assert.equal(await page.evaluate(() => document.activeElement.id), "chatHistoryToggle");
    await page.locator("#chatHistoryToggle").click();
    await side.waitFor();
    assert.equal(await page.locator("#chatArchiveOpen").count(), 0);
    await scanAxe(page, "Chats sidebar");
    // Asking keeps the chat; a follow-up updates the same chat instead of adding another.
    await page.locator("#hubq").fill("Tell me a joke about capybaras");
    await page.locator("#hubq").press("Enter");
    await side.locator("[data-chat-open]", {hasText:"Tell me a joke about capybaras"}).waitFor();
    await page.locator("#hubq").fill("And on Windows?");
    await page.locator("#hubq").press("Enter");
    await page.waitForFunction(() => fixture.writes.filter(w => w[1] === "keep").length === 2);
    assert.equal(await page.evaluate(() => fixture.chats.length), 4);
    assert.equal(await page.evaluate(() => fixture.chats[3].messages.length), 4);
    assert.equal(await side.locator('[aria-current="page"]').textContent().then(t => t.includes("Tell me a joke about capybaras")), true);
    await shot(page, "history");
    // Opening a past chat shows it, and later answers go to that chat.
    await side.locator("[data-chat-open]", {hasText:"Pricing questions"}).click();
    await page.locator("#conv .msg.ai").getByText("Saved answer for Pricing questions").waitFor();
    assert.equal(await page.locator("#conv .msg.me").count(), 1);
    await page.locator("#hubq").fill("What about annual billing?");
    await page.locator("#hubq").press("Enter");
    await page.waitForFunction(() => fixture.chats.find(c => c.id === "b".repeat(32)).messages?.length === 4);
    // Search, pin, rename, delete.
    await side.getByRole("searchbox", {name:"Search chats"}).fill("offsite");
    await page.waitForFunction(() => document.querySelectorAll("#chatHistory [data-chat-open]").length === 1);
    await side.getByRole("searchbox").fill("");
    await page.waitForFunction(() => document.querySelectorAll("#chatHistory [data-chat-open]").length === 4);
    await side.getByRole("button", {name:"More options for Offsite agenda"}).click();
    await side.locator("[popover]:popover-open").getByRole("button", {name:"Pin"}).click();
    await page.waitForFunction(() => document.querySelectorAll("#chatHistory .pinned").length === 2);
    await side.getByRole("button", {name:"More options for Offsite agenda"}).click();
    await side.locator("[popover]:popover-open").getByRole("button", {name:"Rename"}).click();
    const title = side.getByRole("textbox", {name:"Chat title"});
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute("aria-label")), "Chat title");
    await title.fill("Team offsite");
    await title.press("Enter");
    await side.locator("[data-chat-open]", {hasText:"Team offsite"}).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.dataset.chatOpen), "c".repeat(32));
    page.once("dialog", dialog => dialog.accept());
    await side.getByRole("button", {name:"More options for Team offsite"}).click();
    await side.locator("[popover]:popover-open").getByRole("button", {name:"Delete"}).click();
    await page.waitForFunction(() => !fixture.chats.some(c => c.id === "c".repeat(32)));
    await page.waitForFunction(() => !document.querySelector('#chatHistory [data-chat-open="' + "c".repeat(32) + '"]'));
    // Temporary chat is never kept.
    await page.locator("#chatNew").click();
    await page.locator("#chatMore").click();
    await page.locator("#chatTemporary").click();
    await side.getByText("Temporary chats aren’t kept here.").waitFor();
    const keeps = await page.evaluate(() => fixture.writes.filter(w => w[1] === "keep").length);
    await page.locator("#hubq").fill("Something private");
    await page.locator("#hubq").press("Enter");
    await page.locator("#conv .msg.ai").getByText("A fixture reply.").waitFor();
    await page.waitForTimeout(100);
    assert.equal(await page.evaluate(() => fixture.writes.filter(w => w[1] === "keep").length), keeps);
    // Narrow: a drawer that the Chats button opens and Escape closes.
    await page.setViewportSize({width:820, height:760});
    await page.waitForFunction(() => document.querySelector("#chatHistory").hidden);
    await page.locator("#chatHistoryToggle").click();
    await page.locator(".history-drawer #chatHistory").waitFor();
    await scanAxe(page, "Chats drawer");
    await shot(page, "drawer");
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => document.querySelector("#chatHistory").hidden);
    assert.equal(await page.evaluate(() => document.activeElement.id), "chatHistoryToggle");
    // Locked: no titles are shown.
    await page.evaluate(() => { fixture.locked = true; window.syncCapyChatAccess(false, true); });
    await page.locator("#chatHistoryToggle").click();
    await side.getByText("Unlock Capy to see your past chats.").waitFor();
    assert.equal(await side.locator("[data-chat-open]").count(), 0);
    assert.deepEqual(errors, []);
  },
};

(async () => {
  const browser = await chromium.launch({executablePath, headless:true, args:["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try { await cases[scenario](browser); } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
