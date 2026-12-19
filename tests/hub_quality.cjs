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
// Temporary chat and Answer details live in the chat toolbar's ⋯ menu.
const fromMenu = async (page, id, key = "Enter") => {
  await get(page, "chatMore").click();
  await get(page, "chatMoreMenu").waitFor();
  await get(page, id).press(key);
};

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
  await textIs(page, "#draftSourcePolicy", "On-device model. Web access unverified");
  await page.evaluate(() => {
    const shield = document.createElement("button");
    shield.id = "shieldIndicator";
    shield.dataset.state = "on";
    document.querySelector(".nav").append(shield);
    dispatchEvent(new Event("capy-shield-protection"));
  });
  await textIs(page, "#draftSourcePolicy", "Shield restricts web lookups");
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
  // The image attaches straight away as a thumbnail chip in the composer, with no preview dialog.
  await textIs(page, "#attachmentStatus", "Image attached");
  assert.equal(await page.locator("dialog[open]").count(), 0);
  assert.equal(await get(page,"hubimg").locator(".composer-attachment-name").textContent(), "second.png");
  assert.equal(await get(page,"hubscr").isVisible(), false, "Window context waits until the image is removed");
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
  await get(page,"hubscr").press("Enter");
  await textIs(page, "#windowContextStatus", "Window context is unavailable");
  await page.evaluate(() => {
    const read = api;
    window.api = (p, b) => p === "/api/context/window"
      ? Promise.resolve({source:"fixture", app:"Preview", title:"Fixture.pdf"}) : read(p, b);
  });
  await get(page, "chooseWindowContext").press("Enter");
  await textIs(page, "#windowContextStatus", "Preview · Fixture.pdf");
  assert.equal(await get(page, "windowContextChip").isVisible(), false);
  await get(page, "confirmWindowContext").press("Enter");
  await textIs(page, "#draftSourcePolicy", "Selected window included");
  assert.ok(await get(page,"windowContextActions").getByRole("button", {name:"Find a quote"}).isVisible());
  assert.equal(await get(page,"windowContextActions").getByRole("button", {name:"Draft a reply"}).isVisible(), false);
  assert.ok(await q.evaluate(el => el === document.activeElement));
  await get(page, "windowContextChip").getByRole("button", {name:"Remove window context"}).press("Enter");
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

async function temporaryAndBranches(page) {
  await page.setViewportSize({width:1280,height:800});
  await page.evaluate(() => showHome());
  await page.evaluate(() => {
    const original = fetch;
    fetch = async (path, options) => {
      if (path !== "/api/webchat") return original(path, options);
      window.requestProbe = JSON.parse(options.body);
      return new Response('{"t":"Verified reply"}\n');
    };
  });
  await fromMenu(page, "chatTemporary");
  assert.equal(await get(page, "chatTemporary").getAttribute("aria-pressed"), "true");
  assert.equal(await page.locator("#chatArchiveOpen").count(), 0, "Past chats are in the Chats sidebar, not the ⋯ menu");
  await page.evaluate(() => handle("remember that this is disposable", "create"));
  assert.equal(await page.evaluate(() => requestProbe.temporary), true);
  assert.equal(await page.evaluate(() => requestProbe.web), false);
  await textIs(page, "#chatAnnouncement", "reply is ready");
  await fromMenu(page, "chatTemporary");
  assert.equal(await page.locator(".msg.me").count(), 0);
  await page.evaluate(async () => { await handle("first", "chat"); await handle("second", "chat"); });
  await page.getByRole("button", {name:"Actions for answer 1"}).click();
  await get(page, "answerActions1").getByRole("button", {name:"Branch here"}).press("Enter");
  assert.equal(await page.locator(".msg.me").count(), 1);
  await page.evaluate(() => handle("new branch", "chat"));
  await get(page, "chatBranches").selectOption("0");
  assert.equal(await page.locator(".msg.me").last().textContent(), "second");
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
  await textIs(page,".sres","Changed from Light to Dark.");
  await card.getByRole("button", {name:"Open Device settings"}).press("Enter");
  await textIs(page, ".card.setting", "Couldn’t open Device settings");
  await page.evaluate(async () => { await showPrefs(); await showHome(); });
  const undo = card.getByRole("button",{name:"Undo"});
  await undo.press("Space"); await textIs(page, ".card.setting", "Couldn’t undo");
  await undo.press("Enter"); await textIs(page, ".sres", "Back to Light.");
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

async function chatLifecycle(page) {
  await page.evaluate(() => showHome(null, true));
  await page.evaluate(() => {
    window.requests = [];
    window.fetch = async (_, {body, signal}) => {
      const messages = JSON.parse(body).messages;
      const prompt = messages.at(-1).content;
      requests.push(prompt);
      if (prompt === "Private fixture") {
        return new Response('{"private_context":true}\n{"t":"Synthetic protected reply"}\n');
      }
      if (prompt === "Late fixture") {
        return new Response(new ReadableStream({start(controller) {
          window.finishLate = () => {
            controller.enqueue(new TextEncoder().encode('{"private_context":true}\n{"t":"Late private reply"}\n'));
            controller.close();
          };
        }}));
      }
      if (prompt === "Stop fixture" && requests.filter(q => q === prompt).length === 1) {
        return new Response(new ReadableStream({start(controller) {
          controller.enqueue(new TextEncoder().encode('{"t":"Some text"}\n'));
          signal.addEventListener("abort", () => controller.error(new DOMException("Stopped", "AbortError")), {once:true});
        }}));
      }
      return new Response('{"t":"Public answer"}\n');
    };
  });
  const q = get(page,"hubq");
  const ask = async question => { await q.fill(question); await q.press("Enter"); };
  await ask("Public fixture");
  await textIs(page, ".msg.ai", "Public answer");
  await ask("Private fixture");
  await textIs(page, ".msg.ai", "Synthetic protected reply");
  await ask("Late fixture");
  await page.waitForFunction(() => !!window.finishLate);
  await page.evaluate(() => { window.syncCapyChatAccess(false, true); finishLate(); });
  assert.equal(await page.locator(".msg.ai").count(), 1);
  assert.equal(await page.getByText("Synthetic protected reply").count(), 0);
  assert.equal(await page.getByText("Late private reply").count(), 0);
  await ask("Stop fixture");
  await textIs(page, ".msg.ai", "Some text");
  // Send became Stop while the reply streams. Enter neither stops it nor sends a second question.
  const send = get(page,"hubsend");
  assert.equal(await send.getAttribute("aria-label"), "Stop reply");
  assert.equal(await get(page,"chatStop").count(), 0, "The toolbar has no separate Stop button");
  await q.fill("Second question");
  await q.press("Enter");
  await textIs(page, "#attachmentStatus", "still answering");
  assert.equal(await q.inputValue(), "Second question");
  assert.equal(await page.locator(".msg.me").count(), 2);
  assert.equal(await page.evaluate(() => requests.filter(q => q === "Second question").length), 0);
  await page.getByRole("button", {name:"Stop reply"}).press("Enter");
  await textIs(page, ".msg.ai", "Reply stopped.");
  assert.equal(await send.getAttribute("data-state"), "ready");
  assert.equal(await send.getAttribute("aria-label"), null);
  assert.equal(await get(page,"attachmentStatus").textContent(), "");
  assert.match(await page.locator(".msg.ai").last().textContent(), /Some text/);
  await q.fill("");
  assert.equal(await send.getAttribute("aria-disabled"), "true", "Send reads as unavailable with nothing to send");
  await page.getByRole("button", {name:"Actions for answer 2"}).click();
  await get(page,"answerActions3").getByRole("button", {name:"Regenerate"}).click();
  await page.waitForFunction(() => requests.filter(q => q === "Stop fixture").length === 2);
  assert.equal(await page.locator(".msg.me").count(), 2);
  await q.fill("Keep this draft");
  await page.evaluate(() => showHome(null, true));
  assert.equal(await q.inputValue(), "Keep this draft");
  await get(page,"chatNew").click();
  assert.equal(await page.locator(".msg.ai").count(), 0);
  assert.equal(await q.inputValue(), "Keep this draft");
}

// Replies render Markdown without running any markup from the model; Stop keeps the sources already shown.
async function replies(page) {
  await page.evaluate(() => showHome(null, true));
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", {configurable:true, value:{
      writeText: async text => { window.copied = text; }
    }});
    window.fetch = async (_, {signal}) => new Response(new ReadableStream({start(controller) {
      const line = value => controller.enqueue(new TextEncoder().encode(JSON.stringify(value) + "\n"));
      line({web:{kind:"web", sources:[{n:1, title:"Fixture source", site:"example.com", url:"https://example.com/source"}]}});
      line({t:"Intro with a citation [1].\u2063\n\n```js\nconst first = list[1];\n```\n\n"});
      line({t:"| Name | Value |\n|---|--:|\n| one | 1 |\n\n1. step\n2. step\n\n[docs](https://example.com/docs) " +
        "[bad](javascript:window.pwned=1) <img src=x onerror=\"window.pwned=1\"><script>window.pwned=1</script>"});
      signal.addEventListener("abort", () => controller.error(new DOMException("Stopped", "AbortError")), {once:true});
    }}));
  });
  const q = get(page, "hubq");
  await q.fill("Show me markdown");
  await q.press("Enter");
  const answer = page.locator(".msg.ai").last();
  await answer.locator("table").waitFor();
  assert.equal(await answer.locator("pre code").textContent(), "const first = list[1];");
  assert.equal(await answer.locator("pre .cite").count(), 0, "Citations aren't linked inside code");
  assert.equal(await answer.locator("a.cite").count(), 1);
  assert.deepEqual(await answer.locator("th").allTextContents(), ["Name", "Value"]);
  assert.equal(await answer.locator("ol > li").count(), 2);
  assert.equal(await answer.getByRole("link", {name:"docs"}).getAttribute("data-source-url"), "https://example.com/docs");
  assert.equal(await answer.getByRole("link", {name:"docs"}).getAttribute("href"), "#");
  assert.equal(await answer.getByRole("link", {name:"bad"}).count(), 0);
  assert.equal(await answer.locator("img, script").count(), 0);
  assert.equal(await page.evaluate(() => window.pwned), undefined);
  assert.doesNotMatch(await answer.textContent(), /\u2063/);
  // While it streams: Stop replaces Send and the answer has no Copy yet.
  assert.equal(await page.getByRole("button", {name:"Answer details"}).count(), 0);
  assert.equal(await page.locator(".answer-copy").isVisible(), false);
  await answer.getByRole("button", {name:"Copy code"}).click();
  assert.equal(await page.evaluate(() => window.copied), "const first = list[1];");
  await answer.getByRole("button", {name:"Copy code"}).getByText("Copied").waitFor();
  await page.getByRole("button", {name:"Stop reply"}).click();
  await textIs(page, ".msg.ai", "Reply stopped.");
  // Stopping keeps the web sources, citation and formatting that already arrived.
  assert.equal(await answer.locator(".wsrc a").count(), 1);
  assert.equal(await answer.locator("a.cite").count(), 1);
  assert.equal(await answer.locator("table").count(), 1);
  assert.equal(await page.locator(".answer-sources").textContent(), "1 source");
  await page.getByRole("button", {name:"Copy answer 1"}).click();
  await textIs(page, "#answerActionStatus1", "Answer text copied.");
  const copied = await page.evaluate(() => window.copied);
  assert.match(copied, /^Intro with a citation \[1\]\.\n\n```js/);
  assert.doesNotMatch(copied, /\u2063/);
  assert.equal(await page.evaluate(() => hub.chat.at(-1).content.includes("\u2063")), false);

  // A reply that fails partway keeps what arrived, then offers Edit and retry.
  await page.evaluate(() => {
    window.fetch = async () => new Response(new ReadableStream({start(controller) {
      const line = value => controller.enqueue(new TextEncoder().encode(JSON.stringify(value) + "\n"));
      line({web:{kind:"web", sources:[{n:1, title:"Second source", site:"example.org", url:"https://example.org/s"}]}});
      line({t:"Partial **answer** [1]\u2063"});
      controller.enqueue(new TextEncoder().encode("{not json\n"));
      controller.close();
    }}));
  });
  await q.fill("Break midway");
  await q.press("Enter");
  await textIs(page, ".msg.ai", "incomplete reply");
  const failed = page.locator(".msg.ai").last();
  assert.equal(await failed.locator("strong").textContent(), "answer");
  assert.equal(await failed.locator(".wsrc a").count(), 1);
  assert.equal(await failed.locator("a.cite").count(), 1);
  assert.equal(await failed.getByRole("button", {name:"Edit and retry"}).count(), 1);
  assert.doesNotMatch(await failed.textContent(), /\u2063/);
}

async function sourcesAndActions(page) {
  await page.setViewportSize({width:1200,height:900});
  if (cfg.shots) {  // the real icons, for screenshots a person looks at
    const ui = fs.readFileSync(path.join(cfg.web, "ui.js"), "utf8");
    await page.evaluate(code => { window.icon = new Function(code + "; return icon;")(); },
      ui.match(/const ICON_PATHS = \{[\s\S]*?\n\};/)[0] + "\n" + ui.match(/const icon = .*\n/)[0]);
  }
  await page.evaluate(() => showHome(null, true));
  await page.evaluate(() => {
    window.opened = []; window.posted = [];
    window.exportTargets = async () => ({apple_notes:true, reminders:"Reminders", open_app:true});
    window.openLifeSource = async source => { opened.push(source); };
    const read = api;
    window.api = async (p, b) => {
      if (["/api/answers/reminder", "/api/answers/open-app", "/api/files/open", "/api/export/notes"].includes(p)) {
        posted.push([p, b]);
        if (p === "/api/answers/reminder") return {ok:true, message:`Added “${b.task}” to Reminders.`};
        return {ok:true};
      }
      return read(p, b);
    };
    window.fetch = async () => new Response('{"t":"Hi Sam, the flight lands at 6:40 PM."}\n');
    appendChatTurn({role:"user", content:"When does my flight land?"}, {role:"assistant",
      content:"Your flight **lands at 6:40 PM** on Friday [1]. Sam said he'd pick you up [3].\u2063\n\nThe receipt is in the PDF [2].",
      evidence:[
        {type:"screen", id:11, ts:1766160000, app:"Safari", label:"Safari · Flight confirmation · Alaska Airlines", n:1},
        {type:"file", id:7, ts:1766100000, page:4, kind:"pdf", label:"Trip receipt.pdf, page 4", text:"Total", n:2},
        {type:"meeting", id:"a1b2c3d4e5f6", ts:1766050000, offset:754, label:"Weekly sync", n:3},
        {type:"clip", id:9, ts:1766000000, label:"copied from Notes", n:4},
        {type:"screen", id:404, ts:1766000001, app:"Mail", label:"Mail · Gone", n:5}]});
  });
  const answer = page.locator(".airow").last();
  const cards = answer.locator(".source-card");
  await cards.first().waitFor();
  assert.equal(await cards.count(), 5);
  assert.deepEqual(await answer.locator(".source-name").allTextContents(),
    ["Flight confirmation · Alaska Airlines", "Trip receipt.pdf", "Weekly sync", "copied from Notes", "Gone"]);
  assert.match(await cards.nth(1).locator(".source-meta").textContent(), /^Page 4 · \w+ \d+$/);
  assert.equal(await cards.nth(1).locator(".source-badge").textContent(), "PDF");
  assert.match(await cards.nth(2).locator(".source-meta").textContent(), /^12:34 in · /);
  assert.equal(await cards.nth(0).locator("img").getAttribute("src"), "/img/11_t?captured_at=1766160000");
  assert.match(await cards.nth(2).getAttribute("aria-label"), /^Meeting: Weekly sync, 12:34 in · .*open the meeting here$/);
  // A deleted screenshot keeps its card, with an icon instead of a broken picture.
  await page.waitForFunction(() => document.querySelectorAll(".source-card")[4]?.classList.contains("source-missing"));
  assert.equal(await cards.nth(4).locator("img").count(), 0);
  await cards.nth(2).press("Enter");
  await page.waitForFunction(() => opened.length === 1);
  assert.deepEqual(await page.evaluate(() => [opened[0].id, opened[0].offset]), ["a1b2c3d4e5f6", 754]);

  // Next steps: only what works on this computer, beside the answer they act on.
  const next = answer.getByRole("group", {name:"Next steps for answer 1"});
  assert.deepEqual(await next.getByRole("button").allTextContents(), ["Add reminder", "Draft reply", "Open Safari", "Save to Notes"]);
  await next.getByRole("button", {name:"Open Safari"}).click();
  await textIs(page, "#answerActionStatus1", "Opened Safari.");
  assert.deepEqual(await page.evaluate(() => posted.at(-1)), ["/api/answers/open-app", {id:11}]);

  await next.getByRole("button", {name:"Add reminder"}).click();
  const reminder = answer.getByRole("textbox", {name:"Remind me to"});
  assert.equal(await reminder.inputValue(), "Your flight lands at 6:40 PM on Friday.");
  assert.ok(await reminder.evaluate(el => el === document.activeElement));
  assert.equal(await next.getByRole("button", {name:"Add reminder"}).getAttribute("aria-expanded"), "true");
  await reminder.fill("Leave for the airport");
  await reminder.press("Enter");
  await textIs(page, "#answerActionStatus1", "Added “Leave for the airport” to Reminders.");
  assert.deepEqual(await page.evaluate(() => posted.at(-1)),
    ["/api/answers/reminder", {task:"Leave for the airport", notes:"You asked Capy: When does my flight land?"}]);
  assert.equal(await reminder.isVisible(), false);
  assert.ok(await next.getByRole("button", {name:"Add reminder"}).evaluate(el => el === document.activeElement));
  await next.getByRole("button", {name:"Add reminder"}).click();
  await answer.getByRole("button", {name:"Cancel"}).click();
  assert.equal(await reminder.isVisible(), false);

  await next.getByRole("button", {name:"Save to Notes"}).click();
  await page.waitForFunction(() => posted.at(-1)[0] === "/api/export/notes");
  assert.match(await page.evaluate(() => posted.at(-1)[1].markdown), /## Capy\n\nYour flight \*\*lands/);
  let axeSource = process.env.CAPY_AXE_SOURCE;
  try { axeSource ??= require.resolve("axe-core/axe.min.js"); } catch { /* axe runs where CI installs it */ }
  if (axeSource) {
    await page.addScriptTag({path:axeSource});
    for (const theme of ["light", "dark"]) {
      await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
      const violations = await page.evaluate(async () => (await axe.run(".airow", {
        runOnly:{type:"tag", values:["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]}})).violations
        .map(({id, nodes}) => ({id, nodes:nodes.map(node => node.target)})));
      assert.deepEqual(violations, [], theme);
    }
    await page.evaluate(() => delete document.documentElement.dataset.theme);
  }
  await checkLayout(page, ".source-cards,.answer-next");
  await page.setViewportSize({width:1200,height:900});
  await page.evaluate(() => document.documentElement.style.zoom = 1);

  // Draft reply asks a follow-up in the conversation, and leaves a draft alone.
  await get(page, "hubq").fill("half-written");
  await next.getByRole("button", {name:"Draft reply"}).click();
  await textIs(page, "#answerActionStatus1", "Send or clear your current draft first.");
  await get(page, "hubq").fill("");
  await next.getByRole("button", {name:"Draft reply"}).click();
  await textIs(page, ".msg.me", "Draft a reply I can send, based on your answer.");
  await textIs(page, ".msg.ai", "Hi Sam");
  // A plain chat answer has no source cards and no Open button.
  const second = page.locator(".airow").last();
  assert.equal(await second.locator(".source-card").count(), 0);
  assert.deepEqual(await second.getByRole("group", {name:"Next steps for answer 2"}).getByRole("button").allTextContents(),
    ["Add reminder", "Draft reply", "Save to Notes"]);
  if (cfg.shots) {
    await page.evaluate(() => { discardChatFrom(2); document.querySelectorAll(".answer-tools output").forEach(o => o.textContent = ""); });
    await page.mouse.move(0, 0);
    await page.evaluate(() => document.activeElement?.blur());
    for (const theme of ["light", "dark"]) {
      await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
      await page.waitForTimeout(100);
      await page.locator(".airow").last().screenshot({path:path.join(cfg.shots, `answer-sources-${theme}.png`)});
    }
    await next.getByRole("button", {name:"Add reminder"}).click();
    await page.mouse.move(0, 0);
    await page.locator(".airow").last().screenshot({path:path.join(cfg.shots, "answer-reminder-dark.png")});
  }
}

async function chatLayout(page) {
  await page.setViewportSize({width:1512,height:640});
  await page.evaluate(() => showHome());
  const composer = get(page,"hubform"), question = get(page,"hubq");
  const transcript = get(page,"chatTranscript"), latest = get(page,"chatLatest");
  await page.evaluate(() => {
    fetch = async (_, options) => {
      const prompt = JSON.parse(options.body).messages.at(-1).content;
      const lines = (text, count) => new TextEncoder().encode(JSON.stringify({
        t: Array.from({length:count}, (_, index) => text + " " + (index + 1)).join("\n")
      }) + "\n");
      if (prompt === "Fixture reply 1") {
        const web = {kind:"web", sources:[{title:"Fixture source", site:"Example", url:"https://example.invalid/source"}]};
        return new Response(JSON.stringify({web}) + "\n" + new TextDecoder().decode(lines(prompt, 34)));
      }
      if (prompt !== "Streaming fixture") return new Response(lines(prompt, 34));
      return new Response(new ReadableStream({
        start(controller) {
          window.addChatLines = text => controller.enqueue(lines(text, 34));
          window.endChatReply = () => controller.close();
        }
      }));
    };
  });
  const ask = async text => {
    await question.fill(text);
    await question.press("Enter");
  };
  const followsTail = async () => {
    try {
      await page.waitForFunction(() => {
        const el = document.getElementById("chatTranscript");
        return el && el.scrollHeight > el.clientHeight && el.scrollHeight - el.clientHeight - el.scrollTop <= 2;
      }, undefined, {polling:30, timeout:6000});
    } catch {
      const sizes = await transcript.evaluate(el => ({
        scrollHeight: el.scrollHeight, clientHeight: el.clientHeight, scrollTop: el.scrollTop,
        threadHeight: el.parentElement.clientHeight, viewport: innerHeight
      }));
      assert.fail("Conversation did not follow the latest reply: " + JSON.stringify(sizes));
    }
  };
  const checkVisible = async () => {
    const bounds = await composer.evaluate(form => {
      const panel = form.parentElement.getBoundingClientRect();
      const send = document.getElementById("hubsend").getBoundingClientRect();
      const messages = document.getElementById("chatTranscript").getBoundingClientRect();
      const header = document.querySelector(".content > header").getBoundingClientRect();
      return {top:panel.top, left:panel.left,
        bottom:panel.bottom, right:panel.right, width:innerWidth, height:innerHeight,
        sendBottom:send.bottom, sendRight:send.right, messagesTop:messages.top,
        messagesBottom:messages.bottom, messagesHeight:messages.height, headerBottom:header.bottom,
        pageHeight:document.scrollingElement.scrollHeight};
    });
    assert.ok(bounds.top > 0 && bounds.bottom <= bounds.height && bounds.left >= 0 &&
      bounds.right <= bounds.width && bounds.sendBottom <= bounds.bottom && bounds.sendRight <= bounds.right &&
      bounds.messagesTop >= bounds.headerBottom && bounds.messagesBottom <= bounds.top &&
      bounds.messagesHeight > 40 && bounds.pageHeight <= bounds.height + 2, JSON.stringify(bounds));
  };

  assert.equal(await transcript.isVisible(), false);
  const details = get(page,"chatDetails"), detailsButton = get(page,"chatDetailsToggle"), more = get(page,"chatMore");
  const toggleDetails = async () => {
    await more.click();
    await detailsButton.click();
  };
  const picker = details.getByLabel("Answer to inspect");
  assert.equal(await details.isVisible(), false);
  for (let turn = 1; turn <= 6; turn++) {
    await ask("Fixture reply " + turn);
    await textIs(page, ".msg.ai", "Fixture reply " + turn + " 34");
    await followsTail();
    await checkVisible();
    if (turn === 1) {
      await toggleDetails();
      await details.getByRole("button", {name:"Dock"}).click();
      await question.focus();
    }
    assert.equal(await get(page,"chatDetails").getByRole("link", {name:"Fixture source"}).count(), turn === 1 ? 1 : 0);
  }
  assert.equal(await question.evaluate(el => document.activeElement === el), true);
  assert.equal(await detailsButton.getAttribute("aria-expanded"), "true");
  const sideBySide = await details.evaluate(panel => panel.getBoundingClientRect().left >
    document.getElementById("chatTranscript").getBoundingClientRect().right);
  assert.ok(sideBySide, "Conversation details should sit beside the transcript");
  await details.getByRole("button", {name:"Close answer details"}).click();
  assert.equal(await details.isVisible(), false);
  assert.equal(await detailsButton.textContent(), "Answer details");
  // Focus returns to the ⋯ menu button that opened Answer details, above the transcript.
  assert.equal(await more.evaluate(el => document.activeElement === el &&
    el.getBoundingClientRect().bottom <= document.getElementById("chatTranscript").getBoundingClientRect().top), true);
  await toggleDetails();
  assert.equal(await picker.inputValue(), "latest");
  await picker.selectOption({label:"1. Fixture reply 1"});
  await details.getByRole("link", {name:"Fixture source"}).waitFor();
  assert.equal(await get(page,"chatDetailsNoSources").isVisible(), false);
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", {configurable:true, value:{
      writeText: async text => { window.copiedAnswer = text; }
    }});
  });
  await details.getByRole("button", {name:"Dock"}).click();
  await details.getByRole("button", {name:"Jump to answer"}).click();
  // Copy sits beside each finished answer, not only in its ⋯ menu.
  await page.getByRole("button", {name:"Copy answer 1"}).click();
  await textIs(page, "#answerActionStatus1", "Answer text copied.");
  assert.match(await page.evaluate(() => window.copiedAnswer), /^Fixture reply 1 1\n[\s\S]*Fixture reply 1 34$/);
  await question.fill("Keep this draft while inspecting");
  await details.getByRole("button", {name:"Jump to answer"}).click();
  await latest.waitFor();
  assert.equal(await page.locator("#m1").evaluate(el => document.activeElement === el &&
    Math.abs(el.getBoundingClientRect().top - document.getElementById("chatTranscript").getBoundingClientRect().top - 8) < 2), true);
  assert.equal(await question.inputValue(), "Keep this draft while inspecting");
  await toggleDetails();
  await toggleDetails();
  await details.getByRole("button", {name:"Dock"}).click();
  assert.equal(await picker.inputValue(), "1");
  assert.equal(await details.getByLabel("Answer mode").count(), 0);
  await get(page,"compactMode").click();
  await get(page,"answerOptions").getByRole("button", {name:"Chat", exact:true}).click();
  assert.equal(await get(page,"compactMode").getAttribute("data-mode"), "chat");
  assert.equal(await get(page,"answerOptions").locator('[data-answer-mode="chat"]').getAttribute("aria-pressed"), "true");
  assert.equal(await get(page,"answerOptions").locator('[data-answer-mode="auto"]').getAttribute("aria-pressed"), "false");
  await ask("Streaming fixture");
  await page.waitForFunction(() => !!window.addChatLines);
  await page.evaluate(() => addChatLines("Streaming first"));
  await textIs(page, ".msg.ai", "Streaming first 34");
  assert.equal(await picker.inputValue(), "1");
  await picker.selectOption("latest");
  assert.equal(await details.getByRole("link", {name:"Fixture source"}).count(), 0);
  assert.equal(await get(page,"chatDetailsNoSources").isVisible(), true);
  await followsTail();
  await transcript.evaluate(el => { el.scrollTop = 120; });
  await latest.waitFor();
  await checkVisible();
  await question.fill("Draft stays here");
  const position = await transcript.evaluate(el => el.scrollTop);
  await page.evaluate(() => { addChatLines("Streaming last"); endChatReply(); });
  await textIs(page, ".msg.ai", "Streaming last 34");
  assert.equal(await transcript.evaluate(el => el.scrollTop), position);
  await latest.press("Enter");
  await followsTail();
  assert.equal(await latest.isVisible(), false);
  assert.equal(await question.inputValue(), "Draft stays here");
  assert.equal(await transcript.evaluate(el => document.activeElement === el), true);

  await question.fill("");
  if (await details.isVisible()) await toggleDetails();
  for (const [width,height,overlay] of [
    [1080,660,true], [760,520,true], [640,420,false], [320,360,true]
  ]) {
    await page.setViewportSize({width,height});
    await page.evaluate(overlay => {
      const narrow = matchMedia("(max-width:760px)").matches;
      document.body.classList.toggle("overlay", overlay);
      document.body.classList.toggle("nav-drawer", narrow);
      document.querySelector(".side").style.display = narrow ? "none" : "";
    }, overlay);
    await followsTail();
    await checkVisible();
    await page.getByRole("button",{name:"Answer options"}).click();
    await get(page,"answerOptions").waitFor();
    const bounds = await get(page,"answerOptions").evaluate(el => {
      const rect = el.getBoundingClientRect();
      return rect.top >= 0 && rect.left >= 0 && rect.bottom <= innerHeight + 1 && rect.right <= innerWidth + 1;
    });
    assert.ok(bounds, `Answer options overflowed at ${width} × ${height}`);
    await page.keyboard.press("Escape");
    await get(page,"answerOptions").waitFor({state:"hidden"});
  }
  await question.fill("Draft inside compact chat");
  await toggleDetails();
  assert.equal(await details.evaluate(el => el.matches(":modal")), true);
  await page.keyboard.press("Escape");
  await details.waitFor({state:"hidden"});
  assert.equal(await question.inputValue(), "Draft inside compact chat");
  assert.equal(await detailsButton.getAttribute("aria-expanded"), "false");
  assert.equal(await more.isVisible(), true);
  await toggleDetails();
  await picker.selectOption({label:"1. Fixture reply 1"});
  await details.getByRole("button", {name:"Jump to answer"}).click();
  await details.waitFor({state:"hidden"});
  assert.equal(await page.locator("#m1").evaluate(el => el === document.activeElement), true);
  assert.equal(await question.inputValue(), "Draft inside compact chat");
}

async function macSettings(page) {
  await page.evaluate(() => showPrefs());
  const search = get(page, "prefSearch");
  assert.equal(await search.isEnabled(), true);
  assert.equal(await get(page, "prefs-power").count(), 0);
  await search.fill("test microphone");
  assert.ok(await get(page, "prefResults").getByText("Device checks", {exact:true}).isVisible());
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
  await page.getByRole("button",{name:"Unlock Capy"}).press("Enter");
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
    assert.equal(await get(page,"hubsend").getAttribute("data-state"), "empty", "The finished job frees Send");
  }
  await textIs(page,".msg.ai","fixture-partial");
  assert.deepEqual(await page.evaluate(() => outcomes), []);

  // Stop cancels an image job from the chat and stops watching it; New chat stops watching without cancelling.
  await page.evaluate(() => {
    window.cancelled = []; window.polls = 0;
    const old = api;
    api = async (p,b) => {
      if (p === "/api/create") return {id:"b",status:"queued"};
      if (p === "/api/create/job/b") { polls++; return {status:"running",progress:.5}; }
      if (p === "/api/create/cancel") { cancelled.push(b.id); return {}; }
      return old(p,b);
    };
  });
  const pollsSettle = async () => {
    const before = await page.evaluate(() => polls);
    await page.waitForTimeout(1300);
    assert.equal(await page.evaluate(() => polls), before, "The finished turn no longer polls its image job");
  };
  await get(page,"hubq").fill("Draw a stoppable shape");
  await get(page,"hubq").press("Enter");
  await textIs(page,".msg.ai","Creating image… 50%");
  await page.getByRole("button",{name:"Stop reply"}).press("Enter");
  await textIs(page,".msg.ai","Reply stopped.");
  assert.equal(await page.locator(".msg.ai").last().locator(".spinner").count(), 0);
  assert.deepEqual(await page.evaluate(() => cancelled), ["b"]);
  await pollsSettle();
  await get(page,"hubq").fill("Draw another shape");
  await get(page,"hubq").press("Enter");
  await textIs(page,".msg.ai","Creating image… 50%");
  await get(page,"chatNew").click();
  assert.equal(await page.locator(".msg.ai").count(), 0);
  await pollsSettle();
  assert.deepEqual(await page.evaluate(() => cancelled), ["b"]);
}

async function screenshots(page) {
  await page.evaluate(() => showHome());
  await page.evaluate(() => {
    // app.js (not loaded here) formats the dates.
    window.fmtFull = ts => new Date(ts * 1000).toLocaleString("en-US", {weekday:"short", month:"short", day:"numeric", hour:"numeric", minute:"2-digit", timeZone:"UTC"});
    window.shotsOn = false;
    const old = api;
    api = async (p, b) => {
      if (p.startsWith("/api/screenshots?")) {
        reads.push(p);
        if (!shotsOn) return {enabled:false, results:[], status:{state:"off", count:0}};
        return p.includes("nothing") ? {enabled:true, results:[], status:{count:4, pending:2}} :
          {enabled:true, status:{count:4, pending:0}, results:[
            {id:7, name:"Screenshot 2026-12-18 at 9.41.02 AM.png", folder:"/Users/x/Desktop", mtime:1766072462,
             snippet:"Your order has shipped. [[Tracking]] [[number]] 1Z999AA10123456784 <b>bold</b>", match:"all"},
            {id:8, name:"Screenshot 2026-12-11.png", folder:"/Users/x/Desktop", mtime:1765467662,
             snippet:"Delivery [[tracking]] for order 4410", match:"all"}]};
      }
      return old(p, b);
    };
  });
  const ask = q => page.evaluate(q => handle(q, "auto"), q);
  await ask("find the screenshot with the tracking number");
  await textIs(page, ".msg.ai", "Screenshot search is off");
  assert.equal(await page.locator("[data-shots-enable]").count(), 1);
  await page.evaluate(() => { shotsOn = true; });
  await ask("find the screenshot with the tracking number");
  await page.locator(".msg.ai .card.shot").nth(1).waitFor();
  assert.equal(await page.locator(".msg.ai").last().locator(".card.shot").count(), 2);
  assert.equal(await page.locator(".msg.ai").last().locator("mark").first().textContent(), "Tracking");
  assert.equal(await page.locator(".msg.ai").last().locator(".snip b").count(), 0, "OCR text is escaped");
  assert.equal(await page.locator('.card.shot[data-shot="7"] img').getAttribute("src"), "/api/screenshots/thumb/7");
  assert.ok(await page.locator('[data-shot-reveal="8"]').isVisible());
  await ask("screenshot with nothing in it");
  await textIs(page, ".msg.ai", "Still reading 2 screenshots");
  if (cfg.capture) {
    await page.evaluate(() => { hub.chat.splice(0, hub.chat.length - 4); renderConv(); });
    for (const theme of ["light", "dark"]) {
      await page.emulateMedia({colorScheme:theme});
      await page.evaluate(t => document.documentElement.dataset.theme = t, theme);
      await page.screenshot({path:cfg.capture.replace("THEME", theme)});
    }
  }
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
        const nav = '<nav class="nav"><button class="brand-home">Home</button><button id="homeBtn">Home</button></nav>';
        const main = '<main id="main"></main>';
        const shell = cfg.case === "chatLayout" ? '<div class="shell"><aside class="side">' + nav +
          '</aside><div class="content"><header><div class="bar"><button id="shieldIndicator">Shield on</button></div></header>' +
          main + '</div></div>' : nav + main;
        return r.fulfill({contentType:"text/html", body:'<!doctype html><meta charset=utf-8>' + shell});
      }
      // The app icon is a page asset (the Ask Capy greeting draws it), not a network request.
      if (r.request().url() === new URL("/icon-192.png", url).href) return r.fulfill({path:path.join(cfg.web, "icon-192.png")});
      // Screenshot thumbnails: a synthetic image (the real ones come from the user's Desktop).
      if (/\/api\/screenshots\/thumb\/\d+$/.test(r.request().url())) return r.fulfill({path:cfg.thumb || path.join(cfg.web, "icon-192.png")});
      // Source card thumbnails: a saved moment (or one history has since deleted) and an indexed image file.
      if (/\/img\/404_t\?/.test(r.request().url())) return r.fulfill({status:404, body:""});
      if (/\/(img\/\d+_t\?|api\/files\/thumb\/\d+$)/.test(r.request().url())) return r.fulfill({path:cfg.sourceThumb || path.join(cfg.web, "icon-192.png")});
      unexpected.push(r.request().url()); return r.abort();
    });
    await page.goto(url);
    await page.addStyleTag({content:cfg.css + fs.readFileSync(path.join(cfg.web,"liquid.css"),"utf8")});
    await page.evaluate(platform => {
      window.$ = s => document.querySelector(s);
      window.main = $("main"); window.navRevision = 0;
      // Shell helpers from ui.js and app.js, which this fixture doesn't load.
      window.capyDestinationName = id => ({home:"Ask Capy", timeline:"Screen history", files:"Files", create:"Image Creator",
        meetings:"Meeting notes", talk:"Voice conversation", settings:"Device settings"})[id] || "";
      window.capyOnScreen = () => !document.hidden;
      window.schedulePoll = (task, ms) => { const timer = setInterval(task, ms); return {stop: () => clearInterval(timer), now() {}}; };
      window.showActionError = (control, error, fallback) => control?.after(String(error?.message || fallback));
      window.reportError = (error, target, fallback) => { if (target) target.textContent = error?.message || fallback; };
      window.setNav = () => ++navRevision;
      window.meetingRoute = () => null;
      window.icon = window.capy = () => "";
      window.esc = s => String(s ?? "").replace(/[&<>"']/g,c => "&#"+c.charCodeAt(0)+";");
      window.thinking = () => '<span class="spinner"></span>';
      window.showShellDialog = dialog => dialog.showModal();
      window.showMeeting = window.showCapyFind = window.requireUnlock = window.genCard = window.showShieldSettings = () => {};
      window.writes = []; window.reads = [];
      window.api = async (p,b) => {
        if (b !== undefined && p === "/api/prefs/all") {
          writes.push(b); return new Promise((res,rej) => { window.finish = res; window.fail = () => rej(Error()); });
        }
        reads.push(p);
        switch (p) {
          case "/api/hub/prefs": return {briefing_auto:false, hub_hotkey:"copilot"};
          case "/api/prefs/all": return {platform,interval_seconds:5,idle_pause_seconds:60,retention_days:14,lock_minutes:0};
          case "/api/status": return {lock:{locked:false}};
          case "/api/lock/status": return {locked:false};
          case "/api/context/window": throw Error("synthetic window permission failure");
          case "/api/power": return {engine:"llamacpp",mode:"windows",effective:"windows",
            custom:{ac:{cpu_max:50},dc:{cpu_max:50}},npu_modes:["balanced"],
            presets:Object.fromEntries(["performance","balanced","efficiency","saver"].map(m => [m,{label:m}]))};
          default: throw Error("Unexpected fixture read " + p);
        }
      };
      window._fetch = window.fetch = async p => { throw Error("Unexpected fixture fetch " + p); };
    }, cfg.case === "macSettings" ? "macos" : "windows");
    for (const style of ["tokens.css", "workspace.css", "navigation.css", "theme.css"]) {
      await page.addStyleTag({path:path.join(cfg.web, style)});
    }
    if (["settings","macSettings"].includes(cfg.case)) await page.addStyleTag({path:path.join(cfg.web,"settings-workspace.css")});
    await page.addScriptTag({path:path.join(cfg.web,"i18n.js")});
    await page.addScriptTag({path:path.join(cfg.web,"settings.js")});
    for (const script of ["markdown.js", "hub.js", "hub-voice.js", "hub-conversation.js", "hub-web.js", "hub-routing.js"]) {
      await page.addScriptTag({path:path.join(cfg.web, script)});
    }
    await ({home,temporaryAndBranches,conversation,chatLifecycle,replies,sourcesAndActions,chatLayout,settings,macSettings,tools,jobs,screenshots})[cfg.case](page);
    assert.deepEqual(errors, []);
    assert.deepEqual(unexpected, []);
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });

