"""Shared shell regression in disposable, offline Edge with an in-memory app transport."""
import os
from pathlib import Path
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture


WEB = Path(__file__).resolve().parents[1] / "app" / "web"

DRIVER = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const {chromium} = require("playwright");
const [executablePath, web, scenario, proof] = process.argv.slice(2);
const overlay = ["overlay", "mac-workspace", "axe-overlay", "overlay-conversation"].includes(scenario);
const audit = scenario === "axe-window" || scenario === "axe-overlay";
const axePath = () => process.env.CAPY_AXE_SOURCE || require.resolve("axe-core/axe.min.js");
const scanAxe = page => page.evaluate(async () => {
  const {violations} = await axe.run({
    runOnly: {type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]},
  });
  return violations.map(({id, nodes}) => ({
    id, nodes: nodes.map(({target, failureSummary}) => ({target, failureSummary})),
  }));
});

async function checkMotionAndFeedback(page) {
  const el = selector => page.locator(selector);
  const animation = selector => el(selector).evaluate(e => getComputedStyle(e).animationName);
  const command = el("#commandTrigger");

  await page.emulateMedia({reducedMotion:"no-preference"});
  await command.hover();
  await page.mouse.down();
  await page.waitForFunction(() => getComputedStyle(document.querySelector("#commandTrigger")).scale === "0.97");
  await page.mouse.move(1, 1);
  await page.mouse.up();

  for (const reduced of ["no-preference", "reduce"]) {
    const motion = reduced === "no-preference";
    await page.emulateMedia({reducedMotion:reduced});
    await command.press("Enter");
    assert.equal(await animation("#toolPicker"), motion ? "surface-enter" : "none");
    assert.equal(await el("#toolQuery").evaluate(e => e === document.activeElement), true);
    await page.keyboard.press("Escape");
    assert.equal(await el("#toolPicker").evaluate(e => e.open), false);
    assert.equal(await command.evaluate(e => e === document.activeElement), true);
    // The privacy pill shows no red recording dot: red is reserved for recording audio.
    assert.deepEqual(await el("#status .dot").evaluate(e => [e.className, getComputedStyle(e).display,
      getComputedStyle(e, "::after").animationName]), ["dot rec", "none", "none"]);

    await page.evaluate(() => {
      const transfer = new DataTransfer();
      transfer.items.add(new File(["fixture"], "note.txt", {type:"text/plain"}));
      fixture.drag = (selector, type) => document.querySelector(selector).dispatchEvent(
        new DragEvent(type, {bubbles:true, cancelable:true, dataTransfer:transfer}),
      );
      fixture.drag("#hubform", "dragenter");
      fixture.drag("#hubq", "dragenter");
      fixture.drag("#hubq", "dragleave");
    });
    assert.equal(await el(".composer-drop-hint").isVisible(), true);
    assert.equal(await animation(".composer-drop-hint"), motion ? "surface-enter" : "none");
    await page.evaluate(() => fixture.drag("#hubform", "dragleave"));
    assert.equal(await el(".composer-drop-hint").isVisible(), false);
    await page.evaluate(() => {
      fixture.drag("#hubform", "dragenter");
      fixture.drag("#hubq", "drop");
    });
    assert.equal(await el(".composer-drop-hint").isVisible(), false);
    assert.match(await el("#attachmentStatus").textContent(), /Use Files/);

    await page.evaluate(() => {
      document.querySelector("#hubform").addEventListener("submit", () => {
        const question = [...document.querySelectorAll("#conv .msg.me")].at(-1);
        fixture.questionMotion = getComputedStyle(question).animationName;
      }, {once:true});
    });
    await el("#hubq").fill("Tell me a joke.");
    await el("#hubq").press("Enter");
    await page.waitForFunction(() => !!fixture.reply);
    assert.equal(await page.evaluate(() => fixture.questionMotion), motion ? "question-enter" : "none");
    assert.equal(await el("#conv .msg.me").last().textContent(), "Tell me a joke.");
    // Capy thinks while the reply is written, and its first words fade in once (not with Reduce Motion).
    assert.equal(await page.evaluate(() => document.body.dataset.capyMood), "thinking");
    assert.equal(await el(".brand-mood .mood-badge").isVisible(), true);
    assert.match(await el(".brand-home").getAttribute("aria-label"), /Capy is thinking/);
    await page.evaluate(() => {
      fixture.replyMotion = false;
      document.querySelector("#conv").addEventListener("animationstart", event => {
        if (event.animationName === "reply-enter") fixture.replyMotion = true;
      });
      fixture.reply(); fixture.reply = null;
    });
    await el("#conv .msg.ai").last().getByText("A fixture reply.").waitFor();
    await page.waitForFunction(() => document.body.dataset.capyMood === "idle");
    if (motion) await page.waitForFunction(() => fixture.replyMotion);
    else assert.equal(await page.evaluate(() => fixture.replyMotion), false);
    assert.equal(await el(".brand-mood .mood-badge").isVisible(), false);
    assert.equal(await el(".brand-home").getAttribute("aria-label"), "Capy Space home");
  }
}

// Empty pages show Capy, one line and one "try this" button; Capy's mood follows paused history and a lost service.
async function checkEmptyStatesAndMoods(page, shot) {
  const el = selector => page.locator(selector);
  await page.addScriptTag({path: axePath()});
  await page.emulateMedia({reducedMotion:"reduce"});  // axe reads settled pages, not a fade in progress
  const mood = () => page.evaluate(() => document.body.dataset.capyMood);
  await page.evaluate(() => refreshStatus());
  assert.equal(await mood(), "idle");
  await el("#appNav [data-nav=timeline]").click();
  const empty = el("#main .empty-state");
  await empty.getByRole("heading", {name:"No snapshots yet"}).waitFor();
  assert.equal(await empty.getByRole("button", {name:"Choose apps Capy skips"}).isVisible(), true);
  assert.equal(await el("#main .empty-state .capy").getAttribute("aria-hidden"), "true");
  await shot("empty-history");
  assert.deepEqual(await scanAxe(page), []);

  await page.evaluate(async () => { fixture.status = {paused:true}; await refreshStatus(); });
  assert.equal(await mood(), "asleep");
  assert.match(await el(".brand-home").getAttribute("aria-label"), /asleep while screen history is paused/);
  await el("#appNav [data-nav=home]").click();
  await el("#appNav [data-nav=timeline]").click();
  await empty.getByRole("heading", {name:"Screen history is paused"}).waitFor();
  await empty.getByRole("button", {name:"Resume screen history"}).click();
  await empty.getByRole("heading", {name:"No snapshots yet"}).waitFor();
  assert.equal(await mood(), "idle");

  await page.evaluate(async () => { fixture.status = null; await refreshStatus(); });
  assert.equal(await mood(), "offline");
  assert.equal(await el('.brand-mood[data-mood="offline"] .mood-badge').isVisible(), true);
  await page.evaluate(async () => { fixture.status = {}; await refreshStatus(); });
  assert.equal(await mood(), "idle");

  await el("#appNav [data-nav=meetings]").click();
  await empty.getByRole("heading", {name:"No meetings yet"}).waitFor();
  await empty.getByRole("button", {name:"Name your next meeting"}).click();
  assert.equal(await page.evaluate(() => document.activeElement.id), "mtitle");
  assert.deepEqual(await scanAxe(page), []);
}

async function checkDesignAccessibility(page, proof) {
  await page.addScriptTag({path: axePath()});
  const findings = [];
  async function scan(label) {
    const result = await scanAxe(page);
    for (const violation of result) findings.push({label, ...violation});
    if (proof && label.startsWith("Home")) {
      const theme = label.split(" · ").at(-1);
      await page.screenshot({path:path.join(proof,`${scenario}-${theme}.png`)});
    }
  }
  const el = selector => page.locator(selector);
  const dismiss = async selector => {
    await page.keyboard.press("Escape");
    await el(selector).waitFor({state:"hidden"});
  };
  const fits = () => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
  for (const [theme, width] of [["light", 1280], ["dark", 320]]) {
    await page.setViewportSize({width,height:740});
    await page.emulateMedia({colorScheme:theme, reducedMotion:"reduce"});
    await page.evaluate(value => applyTheme(value), theme);
    if (overlay) {
      await page.evaluate(value => {
        // Model the least favorable desktop behind the transparent macOS WebView.
        document.documentElement.style.backgroundColor = value === "dark" ? "#fff" : "#000";
        fixture.receive({type:"show", view:"home", bg:"native"});
      }, theme);
      await el("body.native-backdrop:not(.overlay-hidden)").waitFor();
    }
    await el("#hubq").waitFor();
    assert.ok(await fits(), `${scenario} ${theme} ${width}px`);
    await scan(`Home · ${theme}`);
    await el("#commandTrigger").press("Enter");
    await scan(`Command palette · ${theme}`);
    await dismiss("#toolPicker");
    await el("#status").press("Enter");
    await el("#sessionControls:popover-open").waitFor();
    await scan(`Privacy controls · ${theme}`);
    await dismiss("#sessionControls");
    if (width < 760) {
      const targetsFit = await el(".workspace-nav button:visible").evaluateAll(buttons => buttons.every(button => {
        const target = button.getBoundingClientRect();
        return target.width >= 24 && target.height >= 24;
      }));
      assert.ok(targetsFit, "Compact navigation targets must be at least 24px square");
      const clipboardLabelLines = await el(".workspace-nav [data-nav=clipboard]").evaluate(button => {
        const label = [...button.childNodes].find(node => node.nodeType === Node.TEXT_NODE && node.textContent.trim());
        const range = document.createRange();
        range.selectNodeContents(label);
        return range.getClientRects().length;
      });
      assert.equal(clipboardLabelLines, 1, "The Clipboard tab label must fit on one line");
      await el(".nav-trigger").press("Enter");
      await scan("Navigation drawer · dark");
      await dismiss("#navDrawer");
      await el("#hubscr").press("Enter");
      await scan("Window context · dark");
      await dismiss("#windowContextReview");
    }
    await el("#hubform [popovertarget=answerOptions]").press("Enter");
    await el("#answerOptions:popover-open").waitFor();
    await scan(`Answer options · ${theme}`);
    await dismiss("#answerOptions");
  }
  // A 1280px window has a 640px CSS viewport at 200% page zoom.
  await page.setViewportSize({width:640,height:400});
  assert.ok(await fits(), "Home must reflow at 200% page zoom");
  if (overlay) {
    const cdp = await page.context().newCDPSession(page);
    const setTransparency = value => cdp.send("Emulation.setEmulatedMedia", {
      features:[{name:"prefers-reduced-transparency", value}, {name:"prefers-reduced-motion", value:"reduce"}],
    });
    await setTransparency("reduce");
    await page.waitForFunction(() => document.documentElement.dataset.transparency === "reduced");
    assert.equal(await el("#ovbg").evaluate(e=>getComputedStyle(e).backgroundImage),"none");
    await setTransparency("no-preference");
    await page.waitForFunction(() => !document.documentElement.dataset.transparency);
    assert.equal(await el("body").evaluate(e=>e.classList.contains("native-backdrop")),true);
    await cdp.detach();
  }
  if (proof) fs.writeFileSync(path.join(proof,`${scenario}.json`),JSON.stringify(findings,null,2)+"\n");
  assert.deepEqual(findings, [], JSON.stringify(findings,null,2));
}

async function checkOverlayConversation(page, shot) {
  const el = selector => page.locator(selector);
  const focus = () => page.evaluate(() => document.activeElement.id);
  const framing = () => el("#hubform").boundingBox();
  const home = () => page.evaluate(() => fixture.receive({type:"show", view:"home", bg:"native", presentation:"overlay"}));
  const hides = () => page.evaluate(() => fixture.host.filter(message => message === "hide").length);
  const hide = () => page.evaluate(() => fixture.receive({type:"hide"}));
  await page.emulateMedia({colorScheme:"light", reducedMotion:"reduce"});
  await page.setViewportSize({width:1512,height:940});
  await home();
  await el("#hubq").waitFor();
  await page.addScriptTag({path: axePath()});
  assert.equal(await focus(), "hubq");
  // A retained WebView can focus Home before the panel owns the keyboard. Simulate the native response.
  const keyboardShow = ticket => page.evaluate(keyboardTicket => {
    fixture.receive({type:"show", view:"home", bg:"native", presentation:"overlay", keyboardTicket});
    document.getElementById("hubq").blur();
  }, ticket);
  const keyboardReady = ticket => page.evaluate(ticket => fixture.receive({type:"keyboard-ready", ticket}), ticket);
  await keyboardShow("one");
  await keyboardShow("two");
  await keyboardReady("one");
  assert.notEqual(await focus(), "hubq");
  await keyboardReady("two");
  assert.equal(await focus(), "hubq");
  await keyboardShow("three");
  await el("#commandTrigger").focus();
  await keyboardReady("three");
  assert.equal(await focus(), "commandTrigger");
  await keyboardShow("four");
  await hide();
  await keyboardReady("four");
  assert.notEqual(await focus(), "hubq");
  await home();
  assert.equal(await focus(), "hubq");
  // Ask Capy uses the same toolbar as every other overlay page: history arrows and the page's name.
  assert.equal(await el("#workspaceTitle").isVisible(), true);
  assert.equal(await el("#workspaceTitle").textContent(), "Ask Capy");
  assert.equal(await el("#toolPickerBtn").count(), 0, "One Go to control: the toolbar's");
  assert.equal(await el("#commandTrigger").isVisible(), true);
  assert.equal(await el("#ovpop").getAttribute("aria-label"), "Open as window");
  assert.equal(await el("#chatMore").isVisible(), true);
  assert.equal(await el("#chatNew").isVisible(), false);
  assert.equal(await el("#hubsend").getAttribute("aria-disabled"), "true", "Send reads as unavailable before typing");
  // The overlay opens with the labeled sidebar, and its Ask Capy page gives the main tools sections of their own.
  assert.equal(await el("body.side-collapsed").count(), 0);
  assert.equal(await el(".home-shortcuts").count(), 0);
  for (const name of ["Tools","Recent copies"]) await page.getByRole("heading",{name,exact:true,level:2}).waitFor();
  // At most five tools, none of them already in the sidebar.
  const tiles = await el(".ov-tiles [data-ov-tool]").evaluateAll(t => t.map(b => b.dataset.ovTool));
  assert.ok(tiles.length > 0 && tiles.length <= 5, String(tiles));
  const sidebar = await el("#appNav [data-nav]").evaluateAll(b => b.map(n => n.dataset.nav));
  assert.deepEqual(tiles.filter(id => sidebar.includes(id)), []);
  // The docked side panel and the window keep Ask Capy as it was.
  await page.evaluate(() => document.body.classList.add("mac-side-panel"));
  assert.equal(await el(".ov-dash").isVisible(), false);
  await page.evaluate(() => document.body.classList.remove("mac-side-panel"));
  assert.equal(await el('#appNav [role="group"][aria-labelledby="navToolsLabel"] [data-nav]').count(), 3);
  assert.equal(await el("#chatDetails").isVisible(), false);
  assert.equal(await el("#chatDetailsToggle").isVisible(), false);
  const initial = await framing();
  await shot("overlay-composer-light");

  // Keyboard users can still see and use the skip link, but bouncing past the top cannot expose it.
  const skip = el(".skip-main");
  assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).overscrollBehaviorY), "none");
  assert.notEqual(await skip.evaluate(link => getComputedStyle(link).clipPath), "none");
  await skip.focus();
  assert.equal(await skip.evaluate(link => getComputedStyle(link).clipPath), "none");
  await skip.press("Enter");
  assert.equal(await focus(), "main");
  await el("#hubq").focus();

  // Retain the same document, as the Mac host does. Close a narrow panel with a menu open,
  // miss its undock event, then reopen at full size. The old panel must not cover the page.
  await page.setViewportSize({width:420,height:860});
  await page.evaluate(() => fixture.receive({type:"appearance", presentation:"side-panel", panel:true, window:false}));
  assert.equal(await el("#ovclose").getAttribute("title"), "Close side panel");
  assert.equal(await el("#ovclose").getAttribute("aria-label"), "Close side panel");
  await el("#chatMore").click();
  await el("#chatMoreMenu:popover-open").waitFor();
  await hide();
  await page.setViewportSize({width:1512,height:940});
  await home();
  await el(".ov-dash").waitFor();
  assert.equal(await el("#ovclose").getAttribute("title"), "Close overlay (Esc)");
  assert.equal(await el(":popover-open, dialog:modal, body.mac-side-panel, body.overlay-hidden").count(), 0);
  assert.equal(await el("#ovdock").getAttribute("aria-pressed"), "false");
  assert.equal(await focus(), "hubq");

  // WKWebView can receive a show before becoming visible. Normal opens, including
  // double-Command, must never revive a pending window review.
  for (const views of [["home"], ["context", "hide"], ["context", "home"], ["home"], ["context"]]) {
    await hide();
    await page.evaluate(views => {
      Object.defineProperty(document, "hidden", {configurable:true, value:true});
      for (const view of views) {
        fixture.receive(view === "hide" ? {type:"hide"} : {type:"show", view, bg:"native", presentation:"overlay"});
      }
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    }, views);
    assert.equal(await el("#windowContextReview:modal").count(), views.at(-1) === "context" ? 1 : 0, views.join(" → "));
    if (views.at(-1) === "home") assert.equal(await focus(), "hubq");
  }
  await el("#confirmWindowContext").waitFor();
  await page.keyboard.press("Escape");
  assert.equal(await hides(), 1, "Escape exits even during an explicit window review");
  await hide();
  await home();
  assert.equal(await el("dialog:modal").count(), 0);
  assert.equal(await focus(), "hubq");

  // The composer names the window behind Capy before anything is added. Only its name was read.
  await el("#windowContextChip.auto").getByText("Goes with questions about this window").waitFor();
  assert.equal(await el("#windowContextLabel").textContent(), "Preview · Release checklist.pdf");
  assert.equal(await el("#windowContextActions").isVisible(), false);
  assert.deepEqual(await scanAxe(page), [], "The suggested window chip has accessibility violations");
  await el("#hubscr").press("Enter");
  await el("#confirmWindowContext").waitFor();
  assert.equal(await focus(), "confirmWindowContext");
  assert.equal(await el("#windowContextStatus").textContent(), "Preview · Release checklist.pdf");
  assert.deepEqual(await scanAxe(page), [], "Window confirmation has accessibility violations");
  await page.keyboard.press("Escape");
  assert.equal(await focus(), "hubscr");
  assert.equal(await hides(), 2);
  await hide(); await home();
  await el("#hubscr").press("Enter");
  await el("#confirmWindowContext").waitFor();
  await el("#confirmWindowContext").press("Enter");
  await el("#windowContextChip").getByText("Included for the next message").waitFor();
  assert.equal(await focus(), "hubq");
  await el("#hubq").fill("Summarize this window.");
  await el("#hubq").press("Enter");
  await el("#conv .msg.ai").getByText("A fixture reply.").waitFor();
  assert.equal(await page.evaluate(() => fixture.request.window_source), "window-fixture");
  assert.equal(await page.evaluate(() => fixture.request.window_hint), undefined);
  assert.equal(await el("#conv .msg.me .msg-context").textContent(), "With Preview · Release checklist.pdf");
  // The window you added went with that question; the chip goes back to suggesting it.
  assert.equal(await el("#windowContextChip").getAttribute("data-state"), "suggested");
  assert.equal(await focus(), "hubq");
  const afterReply = await framing();
  assert.equal(afterReply.x, initial.x);
  assert.equal(afterReply.width, initial.width);
  assert.ok(afterReply.y - initial.y < 200, "A short first reply should keep the composer near the starting position");
  await shot("overlay-first-reply-light");

  await el("#chatMore").press("Enter");
  await el("#chatMoreMenu:popover-open").waitFor();
  assert.deepEqual(await el("#chatMoreMenu").getByRole("button").allTextContents(),
    ["Temporary chat", "Answer details"]);
  assert.deepEqual(await scanAxe(page), [], "The chat ⋯ menu has accessibility violations");
  await el("#chatDetailsToggle").press("Enter");
  await el("#chatDetailsDock").press("Space");
  const sideBySide = () => el("#chatDetails").evaluate(panel => panel.open && !panel.matches(":modal") &&
    panel.getBoundingClientRect().left > document.getElementById("hubform").getBoundingClientRect().right);
  assert.equal(await sideBySide(), true);
  assert.equal((await framing()).x, initial.x);
  assert.equal((await framing()).width, initial.width);
  await page.emulateMedia({colorScheme:"dark",reducedMotion:"reduce"});
  await page.evaluate(() => applyTheme("dark"));
  assert.deepEqual(await scanAxe(page), [], "Docked answer details have accessibility violations");
  await shot("overlay-docked-dark");
  await page.setViewportSize({width:1120,height:740});
  await el("#chatDetails:modal").waitFor();
  assert.equal(await focus(), "chatDetailsDock");
  const panel = el("#chatDetails");
  await page.keyboard.press("Escape");
  await panel.waitFor({state:"hidden"});
  assert.equal(await focus(), "chatMore");
  assert.equal((await framing()).width, initial.width);
  await page.setViewportSize({width:1512,height:940});
  await page.waitForFunction(() => {
    const panel = document.getElementById("chatDetails");
    return panel.open && !panel.matches(":modal");
  });
  assert.equal(await sideBySide(), true);
  assert.equal(await focus(), "chatMore");
  await page.setViewportSize({width:320,height:460});
  const toolbarRows = await el(".chat-toolbar").evaluate(bar => new Set([...bar.children]
    .filter(item => item.checkVisibility()).map(item => Math.round(item.getBoundingClientRect().top))).size);
  assert.equal(toolbarRows, 1, "The chat toolbar stays on one row at 320px");
  await panel.waitFor({state:"hidden"});
  await page.getByRole("button", {name:"Actions for answer 1"}).click();
  const actions = el("#answerActions1:popover-open");
  const menu = await actions.boundingBox();
  assert.ok(menu.x >= 0 && menu.x + menu.width <= 320 && menu.y >= 0 && menu.y + menu.height <= 460,
    "Answer actions must fit at 320px");
  assert.deepEqual(await scanAxe(page), [], "Compact answer actions have accessibility violations");
  await page.keyboard.press("Escape");
  await actions.waitFor({state:"hidden"});
  assert.equal(await hides(), 4, "Escape exits from details and answer menus too");
  await hide();
  assert.equal(await el("body.overlay-hidden").count(), 1);
}

// Chromium's computed tree includes native focus, modal isolation and live-region state.
async function checkAccessibility(page, proof) {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Accessibility.enable");
  let tree, state;
  const evidence = {};
  async function sample(label) {
    state = label;
    tree = (await cdp.send("Accessibility.getFullAXTree")).nodes;
    evidence[label] = [];
  }
  const properties = node => Object.fromEntries(node.properties.map(p => [p.name,p.value.value]));
  function check(role, name, expected={}, nodes=tree) {
    const matches = nodes.filter(n => !n.ignored && n.role.value === role && (name === undefined || n.name?.value === name));
    assert.equal(matches.length,1,`${state}: ${role} ${name ?? ""}`);
    const node = matches[0], props = properties(node);
    for (const [key,value] of Object.entries(expected)) assert.equal(props[key],value,`${state}: ${role} ${name} ${key}`);
    evidence[state].push({role, name:node.name?.value, ...Object.fromEntries(Object.keys(expected).map(k=>[k,props[k]])),
      ...(node.value ? {value:node.value.value} : {})});
    return node;
  }
  function children(node) {
    const byId = new Map(tree.map(n=>[n.nodeId,n]));
    const result = [];
    function walk(parent) {
      for (const id of parent.childIds || []) {
        const child = byId.get(id);
        if (child) {result.push(child);walk(child);}
      }
    }
    walk(node);
    return result;
  }
  function modal(name) {
    check("dialog",name,{modal:true});
    assert.ok(!tree.some(n=>!n.ignored && (n.role.value === "main" || n.name?.value === "Open navigation")),
      `${state}: background exposed while modal`);
  }
  const el = selector => page.locator(selector);
  await page.waitForFunction(()=>document.querySelector("#shieldIndicator").dataset.state === "on");
  await page.keyboard.press("Tab");
  await sample("Desktop keyboard entry");
  check("link","Skip to main content",{focused:true});
  check("navigation","Main navigation");
  check("main");
  const search = children(check("search"));
  check("textbox","Search screen history",{},search);
  assert.ok(!search.some(n=>!n.ignored && n.role.value === "image"),"The decorative magnifier was exposed to the reader");
  check("button","Search",{pressed:"true"},search);
  await page.keyboard.press("Enter");
  await sample("Skip to content"); check("main",undefined,{focused:true});
  await el("#sideCollapse").press("Enter");
  await sample("Collapsed desktop rail");
  const rail = children(check("complementary","App navigation"));
  for (const name of ["Ask Capy","Screen history","Files","Clipboard","Snippets","Meeting notes","All tools","Settings","Expand navigation"]) check("button",name,{},rail);
  assert.equal(await el('#appNav [data-nav="files"] + button').getAttribute("data-nav"), "clipboard");
  await el('header [data-mode="ask"]').press("Enter");
  await sample("Ask mode");
  check("button","Ask",{pressed:"true"}); check("textbox","Ask about screen history",{focused:true});

  await page.setViewportSize({width:320,height:640});
  await page.emulateMedia({forcedColors:"active",colorScheme:"dark"});
  await page.waitForFunction(()=>document.body.classList.contains("nav-drawer") && matchMedia("(forced-colors:active)").matches);
  await el("#searchMode").selectOption("files");
  await sample("320px forced colors");
  check("button","Open navigation",{hasPopup:"dialog"});
  const historyName = "Shield on. History on. Open privacy controls";
  check("button",historyName,{expanded:false});
  assert.equal(check("combobox","Search mode").value.value,"Files");
  check("textbox","Search files",{focused:true});
  await el(".nav-trigger").press("Enter"); await sample("Navigation drawer");
  modal("Navigation"); check("button","Ask Capy",{focused:true}); check("button","All tools");
  check("button","Close navigation");
  await page.keyboard.press("Escape"); await el("#navDrawer").waitFor({state:"hidden"});
  await el("#commandTrigger").press("Enter"); await el("#toolQuery").fill("nonexistentfixture");
  await sample("Tool search without matches"); modal("Go to page or tool");check("heading","Go to page or tool",{level:2});
  check("searchbox","Search pages, tools, and actions",{focused:true}); check("button","Close command palette");
  check("StaticText","No matching tools.",{},children(check("status","",{live:"polite",atomic:true})));
  await page.keyboard.press("Escape"); await sample("Tools dismissed"); check("button","Find a page or tool",{focused:true});
  await el("#status").press("Enter"); await el("#menuBtn").press("Enter");
  await sample("History controls expanded");
  check("button",historyName,{expanded:true});
  const controls = children(check("group","Privacy controls"));
  check("button","Delete recent…",{expanded:true,focused:true},controls);
  check("button","Shield on. Open Capy Shield settings",{},controls);
  check("button","Pause history"); check("button","Delete last hour");
  await page.keyboard.press("Escape"); await el("#q").focus();
  await page.evaluate(()=>{window.unlockFinished=requireUnlock().catch(()=>{});});
  await sample("Unlock pending"); modal("Capy Space is locked"); check("heading","Capy Space is locked",{level:2});
  check("button","Not now",{focused:true}); check("button","Unlock with Windows Hello",{disabled:true});
  check("StaticText","Look at the camera, touch the fingerprint reader or enter your PIN…",{},
    children(check("status","",{live:"polite",atomic:true})));
  await page.evaluate(()=>fixture.pending.shift()({unlocked:false,result:"Canceled"}));
  await el("#unlk:enabled").waitFor();
  await sample("Unlock cancelled");
  assert.notEqual(properties(check("button","Unlock with Windows Hello")).disabled,true);
  check("StaticText","Cancelled.",{},children(check("status","",{live:"polite",atomic:true})));
  await el("#unlkx").press("Enter"); await page.evaluate(()=>window.unlockFinished);
  await sample("Unlock dismissed"); check("textbox","Search files",{focused:true});
  await cdp.detach();
  if (proof) fs.writeFileSync(path.join(proof,"shell-accessibility-tree.json"),JSON.stringify(evidence,null,2)+"\n");
}

async function checkHistoryStatus(page, proof) {
  await page.setViewportSize({width:320,height:640});
  await page.emulateMedia({forcedColors:"active"});
  await page.waitForFunction(()=>document.body.classList.contains("nav-drawer") && document.querySelector("#shieldIndicator").dataset.state==="on");
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Accessibility.enable");
  const {root} = await cdp.send("DOM.getDocument");
  const {nodeId} = await cdp.send("DOM.querySelector",{nodeId:root.nodeId,selector:"#status"});
  const {node} = await cdp.send("DOM.describeNode",{nodeId});
  const button = page.locator("#status"), evidence = [];
  await button.focus();
  async function expectState(step, caption, dot, {detail="", expanded=false}={}) {
    // The pill leads with Shield's state (unverified while Capy is offline), then screen history's.
    const shield = await page.evaluate(() => ({on:"Shield on", off:"Shield off"})[
      document.querySelector("#shieldIndicator").dataset.state] || "Shield unverified");
    if (caption === "Offline") assert.equal(shield, "Shield unverified", step);
    const name = shield + ". " + caption + detail + ". Open privacy controls";
    assert.equal(await button.innerText(),caption,step);
    assert.equal(await button.getAttribute("title"),name,step);
    assert.equal(await button.getAttribute("aria-label"),name,step);
    assert.equal(await button.locator(".dot").getAttribute("class"),dot,step);
    const {nodes} = await cdp.send("Accessibility.getFullAXTree");
    const ax = nodes.find(n=>n.backendDOMNodeId===node.backendNodeId);
    assert.ok(ax && !ax.ignored,step);
    assert.equal(ax.role.value,"button",step);
    assert.equal(ax.name.value,name,step);
    if (ax.description?.value) assert.equal(ax.description.value,name,step);
    const prop = (n,k)=>n.properties?.find(p=>p.name===k)?.value.value;
    assert.equal(prop(ax,"expanded"),expanded,step);
    assert.equal(prop(ax,"focused"),true,step);
    for (let n=ax; n; n=nodes.find(parent=>parent.nodeId===n.parentId)) {
      assert.ok(!["alert","status","log"].includes(n.role?.value),step);
      assert.ok(!["polite","assertive"].includes(prop(n,"live")),step);
    }
    const mutations = await button.evaluate(async b=>{
      const observer = new MutationObserver(records=>{count+=records.length;});
      let count=0;
      observer.observe(b,{subtree:true,childList:true,characterData:true,attributes:true});
      await refreshStatus();
      await refreshStatus();
      count+=observer.takeRecords().length;
      observer.disconnect();
      return count;
    });
    assert.equal(mutations,0,step+" repeated polls");
    evidence.push({step,caption,tooltip:name,accessibleName:ax.name.value,expanded,focused:true,
      liveRegion:false,repeatedPollMutations:mutations});
  }
  const poll = status=>page.evaluate(async s=>{fixture.status=s; await refreshStatus();},status);
  await expectState("Recording","History on","dot rec");
  await poll(null); await expectState("Disconnected","Offline","dot");
  await button.press("Enter"); await page.locator("#sessionControls:popover-open").waitFor();
  await poll({paused:true}); await expectState("Reconnected paused","Paused","dot paused",{expanded:true});
  await page.keyboard.press("Escape"); await page.locator("#sessionControls").waitFor({state:"hidden"});
  await poll({paused:false}); await expectState("Resumed recording","History on","dot rec");
  await poll({skip_reason:"Capy Space"}); await expectState("Own window excluded","History on","dot",{detail:" (not this window)"});
  await poll({skip_reason:"energy saver"}); await expectState("Energy saver","Paused for energy saver","dot");
  await poll({skip_reason:"synthetic exclusion"}); await expectState("Skipped","Skipping: synthetic exclusion","dot");
  async function overlap(older, newer) {
    await page.evaluate(async ([first,second])=>{
      fixture.status=first; fixture.holdStatus=true;
      const pending=refreshStatus();
      fixture.status=second; await refreshStatus();
      fixture.releaseStatus(); await pending;
    },[older,newer]);
  }
  await overlap(null,{});
  await expectState("Late disconnection after reconnect","History on","dot rec");
  await overlap({paused:true},null);
  await expectState("Late paused response after disconnect","Offline","dot");
  await poll({skip_reason:"no visual change"}); await expectState("Recovered recording","History on","dot rec");
  await page.evaluate(() => {
    window.chrome ??= {};
    window.chrome.webview = {platform:"macos", postMessage:value => fixture.host.push(value)};
  });
  await poll({capture_state:"permission", capture_available:false, paused:true, last_saved:1775224800});
  await expectState("macOS permission blocked while paused","Access needed","dot");
  await button.press("Enter");
  const settings = page.getByRole("button",{name:"Open Screen Recording Settings"});
  const saved = page.locator("#lastSavedCapture");
  assert.ok(await settings.isVisible());
  assert.ok(await page.locator("#toggle").isHidden());
  assert.match(await saved.innerText(),/^Last saved /);
  assert.match(await page.locator("#captureDetail").innerText(),/re-add it from Applications/);
  await settings.click();
  assert.equal(await page.evaluate(() => fixture.host.at(-1)),"open-privacy");
  await poll({capture_state:"permission", capture_available:false, paused:false, last_saved:1775224800});
  assert.ok(await page.locator("#toggle").isEnabled(),"Can still pause while recording access is denied");
  const lastSaved = await saved.innerText();
  await poll({capture_state:"idle", capture_available:true, paused:false, last_saved:1775224800});
  assert.ok(await settings.isHidden());
  assert.equal(await button.innerText(),"History idle");
  assert.equal(await saved.innerText(),lastSaved);
  assert.match(await page.locator("#captureDetail").innerText(),/resume when you use/);
  await poll({capture_state:"unchanged", capture_available:true, paused:false, last_saved:1775224800});
  assert.equal(await page.locator("#captureDetail").innerText(),"No screen changes to save.");
  await cdp.detach();
  if (proof) fs.writeFileSync(path.join(proof,"shell-history-status-tree.json"),JSON.stringify(evidence,null,2)+"\n");
}

(async () => {
  const browser = await chromium.launch({executablePath, headless:true, args:[
    "--disable-background-networking","--disable-component-update","--disable-sync","--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const context = await browser.newContext({offline:true, serviceWorkers:"block", viewport:{width:1280,height:800}});
    const page = await context.newPage(), errors = [], blocked = [];
    page.setDefaultTimeout(4000);
    page.on("pageerror", e => errors.push(String(e)));
    const html = fs.readFileSync(path.join(web,"index.html"),"utf8");
    const assets = new Set([...html.matchAll(/(?:src|href)="\/([\w.-]+\.(?:js|css|png))"/g)].map(match=>match[1]));
    await context.route("**/*", route => {
      const url = new URL(route.request().url()), asset = url.pathname.slice(1);
      if (url.origin === "https://shell.invalid") {
        if (!asset) return route.fulfill({contentType:"text/html",body:html});
        if (assets.has(asset)) return route.fulfill({path:path.join(web,asset)});
      }
      blocked.push(url.href);
      return route.abort();
    });
    await page.addInitScript(({overlay,scenario,audit}) => {
      window.fixture = {writes:[], pending:[], host:[], jobReads:0, status:{}};
      if (overlay) {
        window.chrome ??= {};
        const bridge = Object.assign(new EventTarget(), {
          platform:["mac-workspace","axe-overlay","overlay-conversation"].includes(scenario) ? "macos" : "windows",
          postMessage:value => fixture.host.push(value),
        });
        window.chrome.webview = bridge;
        fixture.receive = data => bridge.dispatchEvent(new MessageEvent("message", {data}));
      }
      if (audit || scenario === "motion" || scenario === "empty-moods") localStorage.mrOnboarded = "1";
      // These fixtures answer /api/status as Windows. Make the browser agree, or on a Mac runner the tool catalog
      // drawn before that reply hides the Windows-only tools while #toolGroups still lists them.
      if (["tools-workspace","quick-access","workspace-restore"].includes(scenario))
        Object.defineProperty(Navigator.prototype, "platform", {get:() => "Win32"});
      const shield = {healthy:true,enabled:true};
      window.fetch = async (input, init={}) => {
        const pathname = new URL(input,location.href).pathname;
        if (pathname === "/api/llm/prepare") {  // the panel or Ask Capy opened: counted apart from the writes below
          fixture.prepared = (fixture.prepared || 0) + 1;
          return Response.json({started:true});
        }
        if (pathname === "/api/context/prefetch") {  // the panel opened: the window underneath is read ahead
          fixture.readAhead = (fixture.readAhead || 0) + 1;
          return Response.json({started:true});
        }
        if ((init.method || "GET") !== "GET") {
          fixture.writes.push(pathname);
          if (scenario === "overlay-conversation" && pathname === "/api/webchat") {
            fixture.request = JSON.parse(init.body);
            return new Response('{"t":"A fixture reply."}\n');
          }
          if (scenario === "motion" && pathname === "/api/webchat") {
            return new Promise(resolve => {
              fixture.reply = () => resolve(new Response('{"t":"A fixture reply."}\n'));
            });
          }
          if (scenario === "tools-workspace" && pathname === "/api/hub/trigger") {
            (fixture.launches ||= []).push(JSON.parse(init.body));
            return Response.json({ok:fixture.launches.length > 1});
          }
          if (scenario === "tools-workspace" && pathname === "/api/utilities/plugins/status") {
            return Response.json({plugins:[],local_plugins:[],providers:[],protection:shield});
          }
          if (scenario === "workspace-restore" && pathname === "/api/pause") {
            fixture.status.paused = true;
            return Response.json({ok:true});
          }
          if (scenario === "empty-moods" && pathname === "/api/resume") {
            fixture.status.paused = false;
            return Response.json({ok:true});
          }
          if (pathname === "/api/unlock") return new Promise(resolve => fixture.pending.push(value=>resolve(Response.json(value))));
          if (pathname === "/api/chat-archive") {  // Ask Capy keeps each regular chat after an answer
            const kept = JSON.parse(init.body);
            (fixture.kept ||= []).push(kept);
            return Response.json({id:"0".repeat(32), title:kept.title, saved_at:1, pinned:false});
          }
          throw Error("Unexpected fixture write: " + pathname);
        }
        if (pathname === "/api/status") {
          const status = fixture.status;
          if (fixture.holdStatus) {
            fixture.holdStatus=false;
            await new Promise(resolve=>{fixture.releaseStatus=resolve;});
          }
          if (status === null) throw new TypeError("Synthetic disconnection");
          const method = scenario === "unlock" ? "Touch ID" : "Windows Hello";
          const platform = window.chrome?.webview?.platform || "windows";
          return Response.json({ui_version:1,platform,lock:{locked:false,method},shield,frames:0,power:{},...status});
        }
        const replies = {
          "/api/shield/status":shield,"/api/rewind":{frames:[]},"/api/hub/inbox":[],
          "/api/hub/prefs":{briefing_auto:false},
          "/api/context/window":scenario === "overlay-conversation"
            ? {source:"window-fixture",app:"Preview",title:"Release checklist.pdf"} : {},
          "/api/meetings":[],"/api/create/recent":[],"/api/create/info":{engines:{best:true},fast_supported:false},"/api/clips":[]};
        return Response.json(replies[pathname] || {});
      };
    }, {overlay,scenario,audit});
    const view = audit || ["motion","overlay-conversation"].includes(scenario) ? "home" :
      ["tools-workspace","quick-access","workspace-restore"].includes(scenario) ? "tools" : "shell-fixture";
    await page.goto("https://shell.invalid/?view=" + view + (overlay ? "&overlay=1":""));
    const el = s=>page.locator(s), focus = ()=>page.evaluate(()=>document.activeElement.id || document.activeElement.className);
    const shot = async name=>{ if(proof) await page.screenshot({path:path.join(proof,name+".png")}); };
    const contained = selector=>page.evaluate(s=>document.querySelector(s).contains(document.activeElement), selector);
    const fits = ()=>page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth);
    if (audit) {
      await checkDesignAccessibility(page, proof);
    } else if (scenario === "overlay-conversation") {
      await checkOverlayConversation(page, shot);
    } else if (scenario === "empty-moods") {
      await checkEmptyStatesAndMoods(page, shot);
    } else if (scenario === "motion") {
      await checkMotionAndFeedback(page);
    } else if (scenario === "workspace-restore") {
      const search = el("#toolsSearch"), query = el("#toolQuery");
      await search.fill("image");
      await el("#appNav [data-nav=home]").click();
      await el("#hubq").waitFor();
      await el("#workspaceBack").click();
      await search.waitFor();
      await page.waitForFunction(() => document.activeElement.id === "toolsSearch");
      assert.equal(await search.inputValue(), "image");
      await el("#workspaceForward").click();
      await el("#hubq").waitFor();
      await page.evaluate(() => dispatchEvent(new Event("capy-shield-protection")));
      await el("#workspaceBack").click();
      await search.waitFor();
      assert.equal(await search.inputValue(), "");
      await el("#commandTrigger").press("Enter");
      await query.fill("stop screen capture");
      await query.press("ArrowDown");
      assert.equal(await page.evaluate(() => document.activeElement.dataset.command), "pause");
      await page.keyboard.press("Enter");
      await el(".command-feedback").filter({hasText:"Screen history paused."}).waitFor();
      assert.equal(await el("#toolPicker").isVisible(), false);
      await el("#commandTrigger").press("Enter");
      await query.press("Escape");
      await page.waitForFunction(() => document.activeElement.id === "commandTrigger");
    } else if (scenario === "quick-access") {
      const ws=el(".tools-workspace"), open=ws.getByRole("button",{name:"Customize quick access"});
      const panel=el("#quickAccessDialog"), slots=panel.locator("select");
      const ids=()=>ws.locator(".tools-feature").evaluateAll(items=>items.map(b=>b.dataset.feature));
      const defaults=["files","filefix","meetings"], key="capy.tools.quick-access.v1";
      const saved=()=>page.evaluate(k=>localStorage.getItem(k),key);
      const replaceSaved=async value=>{await page.evaluate(([k,v])=>localStorage.setItem(k,v),[key,value]);await page.reload();await ws.waitFor();};
      const choose=()=>open.press("Enter");
      await page.setViewportSize({width:320,height:720});await page.emulateMedia({colorScheme:"dark"});
      await ws.waitFor(); assert.equal(await panel.isVisible(),false);assert.deepEqual(await ids(),defaults);
      assert.equal(await saved(),null);
      await choose();assert.equal(await panel.evaluate(d=>d.matches(":modal")),true);
      assert.equal(await slots.count(),3);
      await slots.nth(0).selectOption("capysend");
      await slots.nth(1).selectOption("keepawake");
      await slots.nth(2).selectOption("clipboard");
      assert.ok(await slots.nth(0).locator('option[value="clipboard"]').evaluate(option => option.matches(":disabled")));
      await page.keyboard.press("Escape");assert.equal(await panel.isVisible(),false);
      assert.equal(await open.evaluate(b=>b===document.activeElement),true);
      assert.equal(await saved(),null); assert.deepEqual(await ids(),defaults);
      await choose();
      await slots.nth(0).selectOption("capysend");
      assert.equal(await slots.nth(0).inputValue(),"capysend");
      await slots.nth(1).selectOption("keepawake"); await slots.nth(2).selectOption("clipboard");
      const saveBox = await panel.getByRole("button",{name:"Save",exact:true}).boundingBox();
      const cancelBox = await panel.getByRole("button",{name:"Cancel"}).boundingBox();
      assert.equal(saveBox.y,cancelBox.y);
      assert.ok(await fits()); await shot("tools-quick-access-320");
      await panel.getByRole("button",{name:"Save",exact:true}).press("Enter");
      const selected=["capysend","keepawake","clipboard"];
      assert.deepEqual(await ids(),selected);assert.deepEqual(JSON.parse(await saved()),selected);
      await el("#toolsSearch").fill("synthetic transient search");
      await page.reload(); await ws.waitFor();assert.equal(await el("#toolsSearch").inputValue(),"");assert.deepEqual(await ids(),selected);
      assert.deepEqual(JSON.parse(await saved()),selected);
      await replaceSaved(JSON.stringify(["removed-tool","keepawake","keepawake",null,"clipboard","meetings","captions"]));
      assert.deepEqual(await ids(),["keepawake","clipboard","meetings"]);
      await replaceSaved(JSON.stringify(["capyfind","files","clipboard"]));
      assert.deepEqual(await ids(),["files","clipboard"]);
      await replaceSaved(JSON.stringify(["keepawake","clipboard","meetings","captions"]));
      await page.evaluate(()=>{document.querySelector("#toolGroups [data-nav=keepawake]").disabled=true;showTools();});
      assert.deepEqual(await ids(),["clipboard","meetings","captions"]);
      await choose(); assert.equal(await slots.nth(0).locator('option[value="keepawake"]').count(),0);
      await panel.getByRole("button",{name:"Cancel"}).press("Enter");
      await replaceSaved('["missing-tool"]');assert.deepEqual(await ids(),defaults);
      await replaceSaved("{");assert.deepEqual(await ids(),defaults);
      await choose();for(const slot of await slots.all())await slot.selectOption("");
      await panel.getByRole("button",{name:"Save",exact:true}).press("Enter");
      await page.reload();await ws.waitFor();assert.deepEqual(await ids(),[]);assert.deepEqual(JSON.parse(await saved()),[]);
      await choose();await panel.getByRole("button",{name:"Reset to defaults"}).press("Enter");
      await panel.getByRole("button",{name:"Save",exact:true}).press("Enter");
      await page.reload();await ws.waitFor();assert.deepEqual(await ids(),defaults);assert.equal(await saved(),null);
      await page.evaluate(k=>{
        for(const method of ["getItem","setItem","removeItem"]){
          const original=Storage.prototype[method];
          Storage.prototype[method]=function(id,...rest){if(id===k)throw new DOMException("Denied","SecurityError");return original.call(this,id,...rest);};
        }
        showTools();
      },key);
      assert.deepEqual(await ids(),defaults);await choose();await slots.nth(0).selectOption("clipboard");
      await panel.getByRole("button",{name:"Save",exact:true}).press("Enter");
      assert.match(await ws.locator(".tools-feedback").innerText(),/this visit/);
      await page.evaluate(()=>showTools());assert.deepEqual(await ids(),["clipboard","filefix","meetings"]);
    } else if (scenario === "tools-workspace") {
      const workspace = el(".tools-workspace"), catalog = workspace.locator(".tools-catalog");
      const search = el("#toolsSearch"), category = workspace.getByRole("combobox",{name:"Tool category"});
      const rail = el("#appNav"), compact = el(".workspace-nav");
      await workspace.waitFor();
      // Windows-only tools are listed once /api/status names the platform. On a Mac runner, a catalog drawn before
      // that reply leaves them out, so draw it again once the fixture's platform is known.
      await page.waitForFunction(() => window.capyRuntimePlatform === "windows");
      await page.evaluate(() => showTools()); await workspace.waitFor();
      assert.ok(await page.evaluate(() => {
        applyTheme("light");
        const entry = document.querySelector(".tools-entry");
        const light = getComputedStyle(entry).color;
        applyTheme("dark");
        const dark = getComputedStyle(entry).color;
        return light !== dark && dark === getComputedStyle(entry.closest(".tools-workspace")).color;
      }), "Tool labels should use the new theme immediately");
      assert.equal(await rail.locator('[data-nav=tools]').getAttribute('aria-current'),'page');
      const total = await el("#toolGroups .tool-category button:not([data-mac-only])").count();  // Windows fixture
      assert.equal(await catalog.getByRole("button").count(),total);
      assert.equal(await workspace.locator(".tools-group").count(),5);
      assert.equal(await category.locator("option").count(),6);
      assert.equal(await el("header #form").isVisible(),false);
      await page.keyboard.press("Control+k");
      assert.equal(await focus(),"toolsSearch");
      const commandKeys = await page.evaluate(() => commandOnMac ? "Meta+Shift+k" : "Control+Shift+k");
      await page.keyboard.press(commandKeys);
      assert.equal(await focus(),"toolQuery");
      await page.keyboard.press("Escape");
      await el("#toolPicker").waitFor({state:"hidden"});
      await shot("tools-workspace-desktop");
      await search.fill("filename");  // "file name" also finds Quick file fixes (rename)
      assert.equal(await catalog.getByRole("button").count(),1);
      assert.equal(await catalog.getByRole("button",{name:"Files",exact:true}).count(),1);
      await search.press("ArrowDown"); assert.equal(await catalog.getByRole("button").evaluate(b=>b===document.activeElement),true);
      await search.fill("nothinginthistoolcatalog");
      assert.equal(await workspace.getByRole("heading",{name:"No matching tools"}).isVisible(),true);
      await workspace.getByRole("button",{name:"Clear filters"}).press("Enter");
      assert.equal(await focus(),"toolsSearch");
      await category.selectOption("Desktop actions");  // Windows: Do it for me, Click to Do, settings, Keep awake
      assert.equal(await catalog.getByRole("button").count(),4);
      await search.fill("zzz"); await search.press("Escape"); assert.equal(await catalog.getByRole("button").count(),4);
      await category.selectOption("");
      assert.deepEqual(await page.evaluate(()=>fixture.writes),[]);
      await search.fill("live captions");
      await search.press("Enter");
      const retry = workspace.getByRole("button",{name:"Try again"});
      await retry.waitFor(); assert.match(await workspace.locator(".tools-feedback").innerText(),/Couldn’t open Live captions/);
      await retry.press("Enter");
      await page.waitForFunction(()=>document.querySelector(".tools-feedback").textContent.includes("shortcut sent"));
      assert.deepEqual(await page.evaluate(()=>fixture.launches),[{what:"captions"},{what:"captions"}]);
      await search.fill("what's new"); await search.press("Enter");
      await page.getByRole("heading",{name:"What's new",exact:true}).waitFor();
      assert.ok(await rail.locator('[data-nav=tools]').evaluate(b=>b.classList.contains("section-current")));
      await rail.locator('[data-nav=tools]').press("Enter"); await workspace.waitFor();
      await el("#commandTrigger").press("Enter");
      assert.equal(await focus(),"toolQuery"); await page.keyboard.press("Escape");
      await el("#toolPicker").waitFor({state:"hidden"});
      await page.setViewportSize({width:320,height:720}); await compact.waitFor();
      assert.ok(await fits()); await page.evaluate(()=>window.scrollTo(0,0));
      await shot("tools-workspace-320");
      for (const [name,selector] of [["Settings","#preferences"],["Tools",".tools-workspace"],["Plugins","#capy-plugins"],["Tools",".tools-workspace"]]) {
        const target = compact.getByRole("button",{name,exact:true});
        await target.press("Enter"); await el(selector).waitFor();
        assert.equal(await target.getAttribute("aria-current"),"page");
      }
      await page.evaluate(()=>{
        const groups=document.querySelector("#toolGroups"); window.restoreToolCatalog=Array.from(groups.children);
        groups.replaceChildren(); showTools();
      });
      await retry.waitFor();
      await page.evaluate(()=>document.querySelector("#toolGroups").append(...restoreToolCatalog));
      await retry.press("Enter"); assert.equal(await catalog.getByRole("button").count(),total);
      await page.emulateMedia({forcedColors:"active",reducedMotion:"reduce"});
      await search.fill("amphetamine");await search.press("ArrowDown");
      assert.ok(await catalog.getByRole("button",{name:"Keep awake",exact:true}).evaluate(b=>b===document.activeElement));
      assert.ok(await fits());
      assert.deepEqual(await page.evaluate(()=>fixture.writes),["/api/hub/trigger","/api/hub/trigger","/api/utilities/plugins/status"]);
      await page.goto("https://shell.invalid/?view=prefs");await el("#preferences").waitFor();
      await el("#prefSearch:enabled").waitFor();
      assert.equal(await el("header #form").isVisible(),false);
      await page.keyboard.press("Control+k");
      assert.equal(await focus(),"prefSearch");
      assert.equal(await page.evaluate(()=>typeof window.mountDeviceChecks),"function");
      assert.deepEqual(await page.evaluate(()=>fixture.writes),[]);
      await compact.getByRole("button",{name:"Tools",exact:true}).press("Enter");await workspace.waitFor();
      await page.goto("https://shell.invalid/?view=capyplugins");await el("#capy-plugins").waitFor();
      await compact.getByRole("button",{name:"Tools",exact:true}).press("Enter");await workspace.waitFor();
    } else if (scenario === "history-status") {
      await checkHistoryStatus(page, proof);
    } else if (scenario === "accessibility") {
      await checkAccessibility(page, proof);
    } else if (scenario === "navigation") {
      await page.keyboard.press("Tab"); assert.equal(await focus(),"skip-main");
      await page.keyboard.press("Enter"); assert.equal(await focus(),"main");
      await el("#sideCollapse").press("Enter");
      assert.equal(await el("#sideCollapse").getAttribute("aria-label"),"Expand navigation");
      assert.equal(await page.locator("#appNav").getByRole("button",{name:"Screen history",exact:true}).count(),1);
      await el("#sideCollapse").press("Enter");
      await el("header [data-mode=ask]").press("Enter");
      assert.equal(await el("header [data-mode=ask]").getAttribute("aria-pressed"),"true");
      assert.equal(await el("#searchMode").inputValue(),"ask");
      assert.match(await el("#q").getAttribute("placeholder"),/Ask about/);
      await el("#commandTrigger").press("Enter"); assert.equal(await focus(),"toolQuery");
      await shot("shell-desktop-tools");
      await el("#toolQuery").fill("clipboard");
      assert.equal(await el("#toolPicker").getByRole("button",{name:"Clipboard",exact:true}).count(),1);
      await el("#toolQuery").fill("filename");
      assert.equal(await el("#toolPicker").getByRole("button",{name:"Files",exact:true}).count(),1);
      await el("#toolQuery").fill("nonexistent fixture tool");
      assert.equal(await el("#noTools").isVisible(),true);
      await page.keyboard.press("Escape"); await el("#toolPicker").waitFor({state:"hidden"});
      assert.equal(await focus(),"commandTrigger");
      await el("#status").press("Enter"); await el("#menuBtn").press("Enter");
      assert.equal(await el("#menuBtn").getAttribute("aria-expanded"),"true");
      await page.keyboard.press("Escape");
      await page.waitForFunction(()=>document.querySelector("#menuBtn").getAttribute("aria-expanded")==="false");
      assert.equal(await focus(),"status");

      for (const [w,h] of [[820,720],[760,640],[360,640],[320,200]]) {
        await page.setViewportSize({width:w,height:h});
        await page.waitForFunction(narrow=>document.body.classList.contains("nav-drawer")===narrow,w<=760);
        assert.ok(await fits(),String(w));
        assert.equal(await el(".nav-trigger").isVisible(),w<=760);
        if (w>760) continue;
        assert.equal(await el("#searchMode").isVisible(),true);
        const box=await el("#q").boundingBox(); assert.ok(box.width>=80,JSON.stringify(box));
        await el("#searchMode").selectOption("files");
        assert.match(await el("#q").getAttribute("placeholder"),/file or picture/);
        await el(".nav-trigger").press("Enter");
        assert.equal(await el("#navDrawer").evaluate(d=>d.matches(":modal")),true);
        await page.evaluate(()=>document.querySelector("#q").focus());
        assert.ok(await contained("#navDrawer"));
        if(w===360) await shot("shell-narrow-navigation");
        await el("#closeNav").press("Enter");
        assert.ok(await el(".nav-trigger").evaluate(b=>b===document.activeElement));
        // Go to stays in the toolbar at every width, so the drawer doesn't repeat it.
        await el("#commandTrigger").press("Enter"); assert.equal(await focus(),"toolQuery");
        await el("#toolQuery").fill("captions"); assert.equal(await el('#toolPicker [data-nav=captions]').isVisible(),true);
        await page.keyboard.press("Escape"); await el("#toolPicker").waitFor({state:"hidden"});
        assert.ok(await el("#commandTrigger").evaluate(b=>b===document.activeElement));
      }
      await el(".nav-trigger").press("Enter");
      await page.setViewportSize({width:1150,height:700});
      await page.waitForFunction(()=>document.querySelector(".shell > #appNav"));
      assert.equal(await el("#navDrawer").isVisible(),false); assert.ok(await contained("#appNav"));
      await el("#commandTrigger").press("Enter");
      await el("#toolQuery").fill("What's new"); await el("#toolQuery").press("Enter");
      await page.waitForFunction(()=>document.activeElement.id==="main");
      assert.equal(await el("#wnBtn").getAttribute("aria-current"),"page"); assert.equal(await el("#toolPicker").isVisible(),false);
    } else if (scenario === "appearance") {
      for (const theme of ["light","dark"]) {
        await page.evaluate(t=>applyTheme(t),theme);
        await page.setViewportSize({width:320,height:256});
        await page.emulateMedia({forcedColors:"active",reducedMotion:"reduce",colorScheme:theme});
        await page.waitForFunction(()=>document.documentElement.dataset.transparency==="reduced");
        assert.ok(await fits());
        assert.equal(await el("#status span:last-child").isVisible(),true);
        assert.equal(await el("#status [data-privacy-shield] svg").isVisible(),true);
        const still = await page.evaluate(()=>{
          const spinner=document.createElement("i"); spinner.className="spinner"; document.querySelector("main").append(spinner);
          return [getComputedStyle(spinner).animationName,getComputedStyle(document.querySelector("#status .dot")).animationName,
            getComputedStyle(document.querySelector("#status")).backdropFilter,document.documentElement.dataset.transparency];
        });
        assert.deepEqual(still,["none","none","none","reduced"]);
        await el("#commandTrigger").press("Enter");
        for (const dir of ["Tab","Shift+Tab"]) {
          await page.keyboard.press(dir);
          const ring=await page.evaluate(()=>{const f=document.activeElement,s=getComputedStyle(f);
            return [f.matches(":focus-visible"),s.outlineStyle,s.outlineWidth];});
          assert.equal(ring[0],true); // The query's focus ring is drawn on its field wrapper.
          if(await focus()!=="toolQuery"){assert.equal(ring[1],"solid");assert.equal(ring[2],"2px");}
        }
        await el("#toolQuery").fill("manage no fixture");
        await el("#closeTools").press("Enter");
      }
      // Effective reflow width of a 1280px window at 400%, plus compositor zoom on the fixture tab.
      const cdp=await context.newCDPSession(page);
      await cdp.send("Emulation.setPageScaleFactor",{pageScaleFactor:2});
      assert.equal(await page.evaluate(()=>visualViewport.scale),2);
      await cdp.send("Emulation.setPageScaleFactor",{pageScaleFactor:1});
    } else if (scenario === "keyboard") {
      const workspace = () => page.evaluate(() => document.body.dataset.workspace);
      const mac = await page.evaluate(() => commandOnMac);
      // The sidebar names each page's shortcut, and the rail shows captions only when the window is wide.
      assert.equal(await el("#appNav [data-nav=timeline]").getAttribute("title"), `Screen history (${mac ? "⌘" : "Ctrl+"}2)`);
      assert.equal(await el("#appNav [data-nav=timeline]").getAttribute("aria-keyshortcuts"), mac ? "Meta+2" : "Control+2");
      await el("#sideCollapse").click();
      await page.setViewportSize({width:1280,height:800});
      assert.equal(await el("#appNav [data-nav=timeline] .lbl").isVisible(), true);
      await shot("keyboard-rail-wide");
      await page.setViewportSize({width:900,height:700});
      assert.equal(await el("#appNav [data-nav=timeline] .lbl").isVisible(), false);
      await page.setViewportSize({width:1280,height:800});
      await el("#sideCollapse").click();
      // ⌘1–⌘5 open the main pages, even from the composer.
      // (On Windows the Clipboard page keeps Ctrl+1–9 for copying a clip, so the loop never starts there.)
      for (const [key, id] of [["2","timeline"],["3","files"],["5","tools"],["1","home"]]) {
        await page.keyboard.press(`ControlOrMeta+${key}`);
        await page.waitForFunction(id => document.body.dataset.workspace === id, id);
      }
      await el("#hubq").focus();
      await page.keyboard.press("ControlOrMeta+4");
      await page.waitForFunction(() => document.body.dataset.workspace === "clipboard");
      // J and K move through the rows of the page; typing a j in a box stays typing.
      await page.evaluate(() => {
        const main = document.querySelector("#main");
        main.innerHTML = '<div class="grid">' + [1,2,3].map(i =>
          `<div role="button" tabindex="0" class="card" id="row${i}" data-id="${i}"><div class="meta">Row ${i}</div></div>`).join("") +
          '</div><input id="typing" aria-label="Fixture field">';
        main.focus();
      });
      await page.keyboard.press("j");
      assert.equal(await page.evaluate(() => document.activeElement.id), "row1");
      await page.keyboard.press("j"); await page.keyboard.press("j"); await page.keyboard.press("j");
      assert.equal(await page.evaluate(() => document.activeElement.id), "row3");
      await page.keyboard.press("k");
      assert.equal(await page.evaluate(() => document.activeElement.id), "row2");
      await el("#typing").focus(); await page.keyboard.press("j");
      assert.equal(await el("#typing").inputValue(), "j");
      // ? lists every shortcut; Esc closes it and returns focus.
      await el("#row1").focus();
      await page.keyboard.press("Shift+Slash");
      assert.equal(await el("#shortcutHelp").evaluate(d => d.matches(":modal")), true);
      assert.match(await el("#shortcutHelp").innerText(), /Screen history/);
      await shot("keyboard-shortcuts");
      await page.keyboard.press("Escape");
      await el("#shortcutHelp").waitFor({state:"hidden"});
      assert.equal(await page.evaluate(() => document.activeElement.id), "row1");
      await page.keyboard.press("ControlOrMeta+/");
      assert.equal(await el("#shortcutHelp").evaluate(d => d.open), true);
      await el("#closeShortcutHelp").click();
      // Page shortcuts wait while a dialog is open.
      await el("#commandTrigger").click();
      await page.keyboard.press("ControlOrMeta+2");
      assert.equal(await workspace(), "clipboard");
      await page.keyboard.press("Escape");
      // Density and answer text size come from tokens.css.
      const size = () => page.evaluate(() => [getComputedStyle(document.documentElement).getPropertyValue("--control-height").trim(),
        getComputedStyle(document.documentElement).getPropertyValue("--answer-text-size").trim()]);
      assert.deepEqual(await size(), ["32px", "14.5px"]);
      await page.evaluate(() => applyReading({density:"compact", text_size:"larger"}));
      assert.deepEqual(await size(), ["28px", "18px"]);
      assert.deepEqual(await page.evaluate(() => [localStorage.mrDensity, localStorage.mrTextSize]), ["compact", "larger"]);
      await page.evaluate(() => applyReading({density:"bogus", text_size:"huge"}));
      assert.deepEqual(await size(), ["32px", "14.5px"]);
    } else if (scenario === "unlock") {
      await page.setViewportSize({width:320,height:256}); await page.emulateMedia({forcedColors:"active",reducedMotion:"reduce"});
      await el("#q").focus();
      await page.evaluate(()=>{window.result=requireUnlock().then(()=>"unlocked",()=>"dismissed");});
      assert.equal(await el(".lockov").evaluate(d=>d.matches(":modal")),true);
      assert.equal(await el("#unlk").textContent(),"Unlock with Touch ID or Mac password");
      assert.match(await el("#unlkmsg").textContent(), /macOS prompt/);
      assert.equal(await focus(),"unlkx");
      await page.evaluate(()=>document.querySelector("#q").focus()); assert.ok(await contained(".lockov"));
      await page.evaluate(()=>fixture.pending.shift()({unlocked:false,result:"Canceled"}));
      assert.equal(await el("#unlkmsg").getAttribute("role"),"status");
      await el("#unlk:enabled").waitFor();
      const heading = await el("#unlockTitle").boundingBox(), dismiss = await el("#unlkx").boundingBox();
      const message = await el("#unlkmsg").boundingBox(), sheet = await el(".lockov").boundingBox();
      assert.ok(heading.y>=sheet.y && dismiss.y+dismiss.height<=256 && message.y+message.height<=sheet.y+sheet.height);
      await shot("shell-contrast-unlock");
      await page.keyboard.press("Escape"); assert.equal(await page.evaluate(()=>result),"dismissed");
      assert.equal(await focus(),"q");
      await page.evaluate(()=>{window.first=requireUnlock().catch(()=>{});});
      await el("#unlkx").press("Enter");
      await page.evaluate(()=>{window.second=requireUnlock().then(()=>true);fixture.pending.shift()({unlocked:true});});
      assert.equal(await el(".lockov:modal").count(),1);
      await page.evaluate(()=>fixture.pending.shift()({unlocked:true}));
      assert.equal(await page.evaluate(()=>second),true);assert.equal(await el(".lockov").count(),0);
    } else if (scenario === "mac-workspace") {
      await page.getByRole("button",{name:"Open as window",exact:true}).press("Enter");
      assert.equal(await page.locator("#ovpop").getAttribute("title"),"Open as window");
      assert.deepEqual(await page.evaluate(()=>fixture.host),["toggle-workspace"]);
      await page.evaluate(()=>showTools());
      const catalog = el(".tools-catalog");
      await catalog.getByRole("button",{name:"Live captions",exact:true}).waitFor();
      for (const name of ["Camera effects", "Windows settings"]) {
        assert.equal(await catalog.getByRole("button",{name,exact:true}).count(),0);
      }
      assert.equal(await catalog.getByRole("button",{name:"Click to Do",exact:true}).count(),1);
      await el("#commandTrigger").press("Enter");
      assert.equal(await el("#workspaceDestinations button:visible").count(),5);
      assert.equal(await el("#toolPicker .tool-category:visible").count(),0);
      await el("#toolQuery").fill("Windows settings");
      await el("#noTools").waitFor();
      await el("#toolQuery").fill("update");
      await el("#toolQuery").press("Enter");
      assert.deepEqual(await page.evaluate(()=>fixture.host),["toggle-workspace","check-for-updates"]);
      await catalog.getByRole("button",{name:"Live captions",exact:true}).press("Enter");
      assert.equal(await page.evaluate(()=>fixture.host.at(-1)),"toggle-captions");
      // The host's system accent replaces Capy's own. A pale accent (yellow) still yields readable accent text and
      // a dark label on accent fills. As a window, the page reports where the title-bar drag strip may go.
      await page.setViewportSize({width:1100,height:720});
      await page.evaluate(() => fixture.receive({type:"appearance", window:true, accent:{light:"#ffc600", dark:"#ffd60a"}}));
      assert.equal(await page.evaluate(()=>document.body.classList.contains("mac-window")),true);
      assert.equal(await el("#ovpop").getAttribute("aria-label"), "Return to overlay");
      assert.match(await el("#q").getAttribute("placeholder"), /⌘K/);
      await page.waitForFunction(()=>/^titlebar-drag:\d+$/.test(fixture.host.at(-1)));
      const sidebarEdge = await el("#appNav").evaluate(nav=>Math.round(nav.getBoundingClientRect().right));
      assert.equal(await page.evaluate(()=>fixture.host.at(-1)),"titlebar-drag:"+sidebarEdge);
      const accent = await page.evaluate(()=>{
        const style = document.documentElement.style;
        return [style.getPropertyValue("--capy-accent"), style.getPropertyValue("--capy-on-accent"),
          style.getPropertyValue("--capy-accent-ink")];
      });
      assert.equal(accent[0],"light-dark(#ffc600, #ffd60a)");
      assert.equal(accent[1],"light-dark(#1d1d1f, #1d1d1f)");
      const ink = accent[2].match(/#[0-9a-f]{6}/g);
      assert.equal(await page.evaluate(([light,dark])=>
        accentContrast(light,"#f7f7f8") >= 4.5 && accentContrast(dark,"#1c1c1e") >= 4.5, ink), true);
      await page.setViewportSize({width:600,height:720});
      await page.waitForFunction(()=>fixture.host.at(-1)==="titlebar-drag:full");
      await page.evaluate(() => fixture.receive({type:"appearance", window:false}));
      assert.equal(await page.evaluate(()=>document.body.classList.contains("mac-window")),false);
      // Docked as the compact side panel: the host says so, the header's dock control and the tool catalog both
      // ask the host to undock, and the hub fits the narrow column without sideways scrolling.
      await page.setViewportSize({width:420,height:860});
      await page.evaluate(() => fixture.receive({type:"show", view:"home", bg:"native"}));
      await page.evaluate(() => fixture.receive({type:"appearance", window:false, panel:true}));
      assert.equal(await page.evaluate(()=>document.body.classList.contains("mac-side-panel")),true);
      const dock = page.getByRole("button",{name:"Side panel",exact:true});
      assert.equal(await dock.getAttribute("aria-pressed"),"true");
      assert.equal(await dock.getAttribute("title"),"Undock the side panel");
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      await shot("mac-side-panel");
      await page.emulateMedia({colorScheme:"dark"}); await shot("mac-side-panel-dark");
      await page.emulateMedia({colorScheme:"light"});
      await dock.press("Enter");
      assert.equal(await page.evaluate(()=>fixture.host.at(-1)),"toggle-side-panel");
      await page.evaluate(()=>showTools());
      await catalog.getByRole("button",{name:"Compact side panel",exact:true}).press("Enter");
      await page.waitForFunction(()=>fixture.host.filter(m=>m==="toggle-side-panel").length===2);
      await page.evaluate(() => fixture.receive({type:"appearance", window:false, panel:false}));
      assert.equal(await page.evaluate(()=>document.body.classList.contains("mac-side-panel")),false);
      assert.equal(await dock.getAttribute("aria-pressed"),"false");
      // Esc closes only the full-screen overlay: never the window or the docked side panel, and never while an input
      // method is composing (Esc there cancels the composition).
      const hides = () => page.evaluate(()=>fixture.host.filter(m=>m==="hide").length);
      const esc = composing => page.evaluate(c => document.body.dispatchEvent(new KeyboardEvent("keydown",
        {key:"Escape", isComposing:c, bubbles:true, cancelable:true})), composing);
      const hidden = await hides();
      for (const presentation of ["window", "side-panel"]) {
        await page.evaluate(p => fixture.receive({type:"appearance", presentation:p}), presentation);
        await esc(false);
        assert.equal(await hides(), hidden, `Esc kept the ${presentation} open`);
      }
      await page.evaluate(() => fixture.receive({type:"appearance", presentation:"overlay"}));
      await esc(true);
      assert.equal(await hides(), hidden, "Esc during IME composition");
      await esc(false);
      assert.equal(await hides(), hidden + 1, "Esc closes the overlay");
      // Reduce Transparency comes from the host (WebKit has no prefers-reduced-transparency) and outlasts the
      // status poll's Windows-only flag.
      await page.evaluate(() => fixture.receive({type:"appearance", reduceTransparency:true}));
      await page.evaluate(() => window.applyWindowsTransparency(false));
      assert.equal(await page.evaluate(()=>document.documentElement.dataset.transparency),"reduced");
      await page.evaluate(() => fixture.receive({type:"appearance", reduceTransparency:false}));
      // Chromium on a Mac reports the machine's own Reduce Transparency through the media query (macOS CI runners
      // have it on), so the page stays reduced there; otherwise turning the host flag off restores the material.
      const systemReduced = await page.evaluate(() => matchMedia("(prefers-reduced-transparency: reduce)").matches);
      assert.equal(await page.evaluate(()=>document.documentElement.dataset.transparency), systemReduced ? "reduced" : undefined);
    } else {
      await el("#q").focus();
      await page.evaluate(()=>{
        window.fixture.viewerKeys = [];
        document.addEventListener("keydown",event=>fixture.viewerKeys.push(event.key));
        const swatch=document.createElement("canvas"); swatch.width=120;swatch.height=60;
        swatch.getContext("2d").fillRect(10,10,80,40); window.mrLightbox(swatch.toDataURL());
      });
      assert.equal(await el(".mrlb").evaluate(d=>d.matches(":modal")),true);
      await page.keyboard.press("ArrowRight"); assert.equal(await el(".mrlb:modal").count(),1);
      await page.keyboard.press("Escape"); await el(".mrlb").waitFor({state:"detached"});
      assert.equal(await focus(),"q");
      assert.deepEqual(await page.evaluate(()=>fixture.host),[]);
      assert.deepEqual(await page.evaluate(()=>fixture.viewerKeys),[]);
    }
    const expectedWrites = {
      unlock:Array(3).fill("/api/unlock"), accessibility:["/api/unlock"],
      "tools-workspace":["/api/utilities/plugins/status"], motion:Array(2).fill(["/api/webchat","/api/chat-archive"]).flat(),
      "workspace-restore":["/api/pause"], "empty-moods":["/api/resume"],
      "overlay-conversation":["/api/webchat","/api/chat-archive"],
    };
    assert.deepEqual(await page.evaluate(()=>fixture.writes), expectedWrites[scenario] || []);
    if (scenario === "overlay-conversation") assert.equal(await page.evaluate(()=>fixture.prepared), 1);  // once a minute
    if (scenario === "overlay-conversation") assert.ok(await page.evaluate(()=>fixture.readAhead) >= 1);  // every show
    assert.deepEqual(errors,[]); assert.deepEqual(blocked,[]);
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
"""


class WebShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = browser_fixture.PluginsBrowserTests
        cls.runtime.setUpClass()

    def exercise(self, case):
        run = subprocess.run([self.runtime.node, "-", self.runtime.config["browser"], str(WEB), case,
                              os.environ.get("CAPY_SHELL_PROOF_DIR", "")], input=DRIVER,
                             env=self.runtime.env, capture_output=True, encoding="utf-8", timeout=55)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_history_status_accessibility_transitions(self):
        self.exercise("history-status")

    def test_workspace_quick_access(self):
        self.exercise("quick-access")

    def test_workspace_state_and_keyboard_commands(self):
        self.exercise("workspace-restore")

    def test_tools_workspace(self):
        self.exercise("tools-workspace")

    def test_chromium_accessibility_tree(self):
        self.exercise("accessibility")

    def test_axe_window_and_overlay(self):
        for case in ("axe-window", "axe-overlay"):
            with self.subTest(case=case):
                self.exercise(case)

    def test_navigation_modes_focus_and_reflow(self):
        self.exercise("navigation")

    def test_contrast_reduced_motion_and_zoom(self):
        self.exercise("appearance")

    def test_motion_and_immediate_interaction_feedback(self):
        self.exercise("motion")

    def test_empty_states_and_capy_moods(self):
        self.exercise("empty-moods")

    def test_overlay_first_prompt_window_review_and_docking(self):
        self.exercise("overlay-conversation")

    def test_keyboard_navigation_rail_labels_and_density(self):
        self.exercise("keyboard")

    def test_unlock_focus_and_late_completion(self):
        self.exercise("unlock")

    def test_overlay_image_preview_keyboard(self):
        self.exercise("overlay")

    def test_mac_overlay_switches_to_native_window(self):
        self.exercise("mac-workspace")


if __name__ == "__main__":
    unittest.main()
