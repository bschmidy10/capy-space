"""Offline Shield UI regression with a disposable Chromium profile and synthetic in-memory requests."""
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
const path = require("node:path");
const [browserPath, web] = process.argv.slice(2);
const cfg = {browser: browserPath, assets:["i18n.js", "shieldimage.js", "capyshield.js"].map(name => path.join(web, name)),
  css:fs.readFileSync(path.join(web, "index.html"), "utf8").split("<style>")[1].split("</style>")[0]};
(async () => {
  const browser = await chromium.launch({executablePath: cfg.browser, headless: true,
    args: ["--disable-background-networking", "--disable-component-update", "--disable-sync",
           "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const page = await browser.newPage({offline: true, viewport: {width: 1100, height: 880}});
    page.setDefaultTimeout(5000);
    const network = [], errors = [];
    page.on("request", r => { if (/^https?:/.test(r.url())) network.push(r.url()); });
    page.on("pageerror", e => errors.push(e.message));
    await page.route(/^https?:/, route => route.abort());
    await page.setContent('<button id="lockBtn">Lock</button><main></main>');
    await page.addStyleTag({content: cfg.css});
    for (const path of cfg.assets) await page.addScriptTag({path});
    await page.evaluate(async () => {
      function png(width, height, color) {
        const c = document.createElement("canvas");
        c.width = width; c.height = height;
        const ctx = c.getContext("2d");
        ctx.fillStyle = color; ctx.fillRect(0, 0, width, height);
        return c.toDataURL("image/png");
      }
      window.main = document.querySelector("main");
      window.setNav = () => { window.navRevision++; };
      window.navRevision = 0;
      window.esc = s => s.replaceAll("&", "&amp;").replaceAll("<", "&lt;");
      window.mountShieldClient = () => {};
      window.utilityLockScreen = () => { main.innerHTML = "<section data-utility-locked></section>"; };
      window.fixture = {
        source: "Synthetic private address person@example.invalid", original: png(48, 32, "#ace"),
        editor: png(48, 32, "#478"), final: png(24, 16, "#495"), calls: [], next: 0,
        outgoing: "Final provider text\n<em>inert</em>", notice: "Face scan unavailable. Review faces manually.",
        format: "messages", verification: "checked", ttl: 90, failSend: false,
        protection: {enabled:false, healthy:true}, sendAllowed: true, headerUpdates: []
      };
      const f = fixture;
      window.addEventListener("capy-shield-protection", e => f.headerUpdates.push(structuredClone(e.detail)));
      window._fetch = async url => {
        if (url !== "/api/utilities/shield/image-preview") throw Error("unexpected image route");
        return Response.json({png_b64: f.editor.split(",")[1], width: 48, height: 32, rects: []});
      };
      f.hold = action => {
        f.holdAction = action;
        f.gate = new Promise(resolve => { f.release = resolve; });
      };
      const mount = window.mountShieldImage;
      window.mountShieldImage = (...args) => {
        const editor = mount(...args);
        const snapshot = editor.snapshot;
        editor.snapshot = async () => {
          const image = await snapshot();
          f.snapshot = image;
          if (f.holdAction === "snapshot") { f.holdAction = null; await f.gate; }
          return image;
        };
        return editor;
      };
      window.capyToolRequest = async (tool, action, body) => {
        if (tool !== "shield") throw Error("unexpected tool");
        const protection = action === "status" ? structuredClone(f.protection) : undefined;
        f.calls.push({action, body: structuredClone(body)});
        if (f.holdAction === action) { f.holdAction = null; await f.gate; }
        if (action === "status" && f.failStatus) throw Error("Synthetic status failure");
        if (action === "status") return {
          protection, providers: ["alpha", "beta"].map(id => ({id, label: id, model: "m1",
            models: [{id: "m1", images: true}, {id: "m2", images: true}, {id: "text-only", images: false}]})),
          library: [{id: "agenda", label: "Agenda", request: "fixture preset"}]};
        if (action === "custom-redact") return {text: "Synthetic [NAME_1]", count: 1, method: "rules", replaced: {"[NAME_1]": "Mira <b>Vale</b>"},
          notice: body.smart ? "On-device review unavailable. Local rules applied." : ""};
        if (action === "preview") return {endpoint:"https://destination.invalid/fixed", provider:"Fixture provider",
          model:"m1", token:"fixed-token", body:'{"input":"fixture preset"}', expires_in:90};
        if (action === "discard") return {discarded: true};
        if (action === "always-hide") return {terms: f.terms = body.terms || ["Project Heron"]};
        if (action === "confirm") {
          if (f.failSend) throw Error("Synthetic transport failure.");
          return {text: f.reply || "<img src=x> synthetic reply"};
        }
        if (action !== "custom-preview") throw Error("unexpected action");
        const content = [{type: "text", text: f.outgoing}];
        let finalImage = f.final;
        if (body.image && f.recheckRaster) {
          const image = new Image();
          image.src = "data:image/png;base64," + body.image;
          await image.decode();
          const c = document.createElement("canvas");
          c.width = image.width; c.height = image.height;
          const ctx = c.getContext("2d");
          ctx.drawImage(image, 0, 0);
          ctx.fillStyle = "rgb(30,40,50)"; ctx.fillRect(c.width-1, c.height-1, 1, 1);
          finalImage = c.toDataURL();
        }
        const data = finalImage.split(",")[1];
        if (body.image) content.push(f.format === "claude"
          ? {type: "image", source: {type: "base64", media_type: "image/png", data}}
          : {type: "image_url", image_url: {url: f.format === "remote" ? "https://bad.invalid/test.png" : finalImage}});
        let payload = {messages: [{role: "user", content}]};
        if (f.format === "responses") payload = {input: body.image ? [{role: "user", content: [
          {type: "input_text", text: f.outgoing}, {type: "input_image", image_url: finalImage}]}] : f.outgoing};
        if (f.format === "gemini") payload = {contents: [{role: "user", parts: [
          {inlineData: {mimeType: "image/png", data}}, {text: f.outgoing}]}]};
        f.wire = JSON.stringify(payload, null, 1);
        f.token = "fixture-token-" + ++f.next;
        return {body: f.wire, token: f.omitToken ? null : f.token, expires_in: f.omitToken ? 0 : f.ttl,
          image_verification: body.image ? f.verification : undefined, send_allowed: f.sendAllowed, provider: "Fixture provider", model: "Returned model",
          endpoint: "https://destination.invalid/review", image_notice: f.notice, face_count: 2,
          held: f.held, replaced: {"[EMAIL_1]": "mira@example.invalid"}};
      };
      await showCapyShield(f.source, f.original);
    });
    const q = suffix => page.locator("#shield-custom-" + suffix);
    const call = name => q(name).evaluate(el => el.onclick());
    const calls = action => page.evaluate(a => fixture.calls.filter(x => x.action === a).map(x => x.body), action);
    const final = await page.evaluate(() => fixture.final);
    await page.waitForFunction(() => !document.getElementById("shield-custom-include-image").disabled);
    assert.deepEqual(await calls("custom-redact"), []);
    assert.deepEqual(await calls("custom-preview"), []);
    assert.equal(await q("scan").inputValue(), "gemma");
    assert.equal(await q("include-image").isChecked(), false);
    assert.equal(await q("text").inputValue(), "");
    assert.equal(await page.getByRole("heading", {name: "Private original"}).isVisible(), true);
    assert.equal(await page.getByRole("heading", {name: "Editable redacted copy"}).isVisible(), true);
    const localTools = page.locator("#shield-local-tools");
    assert.equal(await page.locator("#shield-ask").isVisible(), false);
    await localTools.locator("summary").press("Enter");
    assert.equal(await page.getByRole("button", {name:"Ask privately"}).isVisible(), true);
    await localTools.locator("summary").press("Enter");
    await q("provider").selectOption("alpha");
    assert.equal(await q("preview").isEnabled(), false);
    await q("include-image").check();

    // The editor snapshot, received wire raster and Home original have deliberately different pixels.
    for (const format of ["messages", "claude", "gemini", "responses"]) {
      await page.evaluate(v => { fixture.format = v; }, format);
      await call("preview");
      assert.equal(await q("review").isVisible(), true);
      assert.equal(await q("confirm").isEnabled(), true);
      const [snap, original, outgoing, notice, wire] = await page.evaluate(() =>
        [fixture.snapshot, fixture.original.split(",")[1], fixture.outgoing, fixture.notice, fixture.wire]);
      assert.notEqual(snap, original);
      assert.notEqual(snap, final.split(",")[1]);
      assert.deepEqual((await calls("custom-preview")).at(-1), {provider:"alpha", model:"m1", text:"", image:snap});
      assert.equal(await q("final-text").textContent(), outgoing);
      assert.equal(await q("final-image").getAttribute("src"), final);
      assert.equal(await q("final-image").evaluate(el => el.naturalWidth), 24);
      assert.equal(await q("image-notice").isVisible(), true);
      assert.ok((await q("image-notice").textContent()).includes(notice));
      assert.match(await q("image-notice").textContent(), /2 faces/);
      assert.equal(await q("final-provider").innerText(), "Fixture provider");
      assert.equal(await q("final-model").innerText(), "Returned model");
      assert.equal(await q("endpoint").innerText(), "POST https://destination.invalid/review");
      assert.ok(await q("expiry").isVisible());
      assert.equal(await q("wire").textContent(), "");
      await q("raw").locator("summary").click();
      await page.waitForFunction(() => document.querySelector("#shield-custom-wire").textContent === fixture.wire);
      assert.ok(!wire.includes(notice));
      await call("dismiss");
      assert.equal(await q("wire").textContent(), "");
      assert.equal(await q("final-image").getAttribute("src"), null);
    }
    assert.deepEqual(await calls("confirm"), []);

    // Inspect a large wire without laying out the whole base64 string, including on a narrow screen.
    await page.evaluate(() => {
      const c = document.createElement("canvas");
      c.width = 144; c.height = 96;
      const ctx = c.getContext("2d"), pixels = ctx.createImageData(c.width, c.height);
      let seed = 42;
      for (let i = 0; i < pixels.data.length; i++) {
        seed = (Math.imul(1664525, seed) + 1013904223) >>> 0;
        pixels.data[i] = i % 4 === 3 ? 255 : seed >>> 24;
      }
      ctx.putImageData(pixels, 0, 0);
      fixture.final = c.toDataURL("image/png");
    });
    await page.setViewportSize({width:320, height:700});
    await call("preview");
    assert.equal(await q("review-title").evaluate(el => el === document.activeElement), true);
    assert.equal(await q("wire").textContent(), "");
    await q("raw").locator("summary").press("Enter");
    await q("wire-nav").waitFor();
    for (const theme of ["dark", "light"]) {
      await page.evaluate(t => { document.documentElement.dataset.theme = t; }, theme);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      const original = await page.getByRole("region", {name:"Private original"}).boundingBox();
      const copy = await page.getByRole("region", {name:"Editable redacted copy"}).boundingBox();
      assert.ok(copy.y >= original.y + original.height);
    }
    const firstPage = await q("wire").textContent();
    assert.equal(await q("wire-prev").isDisabled(), true);
    await q("wire-next").click(); await q("wire-prev").click();
    assert.equal(await q("wire").textContent(), firstPage);
    let reconstructed = "", pages = 0;
    do {
      const part = await q("wire").textContent();
      assert.ok(part.length > 0 && part.length <= 16384);
      reconstructed += part;
      assert.ok(++pages < 32);
      if (await q("wire-next").isDisabled()) break;
      await q("wire-next").click();
    } while (true);
    assert.ok(pages > 1);
    assert.equal(reconstructed, await page.evaluate(() => fixture.wire));
    await q("raw").locator("summary").press("Enter");
    await page.waitForFunction(() => !document.querySelector("#shield-custom-wire").textContent);
    await q("raw").locator("summary").press("Enter");
    await q("wire-nav").waitFor();
    assert.equal(await q("wire").textContent(), firstPage);
    await call("dismiss");
    assert.equal(await q("wire").textContent(), "");
    assert.equal(await q("wire-page").textContent(), "");
    await page.evaluate(value => { fixture.final = value; }, final);
    await page.setViewportSize({width:1100, height:880});

    // Correct an exact wire raster that differs in both pixels and dimensions from the source editor.
    await page.setViewportSize({width:320, height:720});
    await page.evaluate(() => {
      const c = document.createElement("canvas");
      c.width = 640; c.height = 320;
      const ctx = c.getContext("2d");
      ctx.fillStyle = "#789abc"; ctx.fillRect(0, 0, 640, 320);
      ctx.fillStyle = "black"; ctx.fillRect(0, 0, 30, 30);
      fixture.final = c.toDataURL();
    });
    await call("preview");
    const oldToken = await page.evaluate(() => fixture.token);
    const beforeEdit = (await calls("custom-preview")).length;
    await q("edit-image").press("Enter");
    const working = page.locator("#shield-image canvas");
    const pixel = (x, y) => working.evaluate((c, [x,y]) => [...c.getContext("2d").getImageData(x,y,1,1).data], [x,y]);
    assert.equal(await q("review").isVisible(), false);
    assert.equal(await q("final-image").getAttribute("src"), null);
    assert.equal(await q("confirm").isDisabled(), true);
    assert.deepEqual((await calls("discard")).at(-1), {token:oldToken});
    assert.equal((await calls("custom-preview")).length, beforeEdit);
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Mask the reviewed image");
    assert.deepEqual(await pixel(5, 5), [0,0,0,255]);
    assert.deepEqual(await pixel(320, 160), [120,154,188,255]);
    await working.scrollIntoViewIfNeeded();
    const size = await working.boundingBox();
    assert.ok(size.width < 640 && size.width > 0);
    await page.mouse.move(size.x + size.width * 0.8, size.y + size.height * 0.7);
    await page.mouse.down();
    assert.equal(await q("recheck").isDisabled(), true);
    await page.mouse.move(size.x + size.width * 0.6, size.y + size.height * 0.4);
    await page.mouse.up();
    assert.deepEqual(await pixel(450, 180), [0,0,0,255]);
    assert.deepEqual(await pixel(350, 180), [120,154,188,255]);

    await page.evaluate(() => { fixture.recheckRaster = true; fixture.verification = "unverified"; fixture.omitToken = true; fixture.sendAllowed = false; });
    await call("recheck");
    assert.equal(await q("review").isVisible(), true);
    assert.equal(await q("confirm").isDisabled(), true);
    assert.match(await q("permission").textContent(), /could not be verified/);
    const correctedWire = JSON.parse(await page.evaluate(() => fixture.wire));
    assert.equal(await q("final-image").getAttribute("src"), correctedWire.input[0].content[1].image_url);
    assert.notEqual(correctedWire.input[0].content[1].image_url.split(",")[1], (await calls("custom-preview")).at(-1).image);
    await q("actual").check();
    const pan = await q("image-frame").evaluate(frame => { frame.scrollLeft = 125; return frame.scrollLeft; });
    assert.ok(pan > 0);
    await q("edit-image").press("Space");
    assert.equal(await page.locator("#shield-image [data-actual]").isChecked(), true);
    assert.equal(await page.locator("#shield-image [data-viewport]").evaluate(el => el.scrollLeft), pan);
    assert.equal((await working.boundingBox()).width, 640);
    assert.deepEqual(await pixel(450, 180), [0,0,0,255]);
    assert.deepEqual(await pixel(639, 319), [30,40,50,255]); // Added only by the local second-pass fixture.
    const region = page.locator("#shield-image [data-coordinates]");
    await region.locator("summary").press("Enter");
    for (const [label, value] of [["Left","632"],["Top","5"],["Width","20"],["Height","6"]]) {
      await region.getByLabel(label, {exact:true}).fill(value);
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.equal(await q("recheck").isDisabled(), true);
    await region.getByRole("button", {name:"Add rectangle"}).press("Enter");
    assert.match(await page.locator("#shield-image [role=status]").innerText(), /beyond the image/);
    assert.deepEqual(await pixel(639, 7), [120,154,188,255]);
    await region.getByLabel("Width", {exact:true}).fill("8");
    await region.getByRole("button", {name:"Add rectangle"}).press("Enter");
    assert.deepEqual(await pixel(639, 10), [0,0,0,255]);
    assert.deepEqual(await pixel(631, 10), [120,154,188,255]);
    assert.deepEqual(await pixel(639, 11), [120,154,188,255]);
    await page.evaluate(() => { fixture.verification = "checked"; fixture.omitToken = false; fixture.sendAllowed = true; });
    await call("recheck");
    assert.equal(await q("confirm").isEnabled(), true);
    const correctedToken = await page.evaluate(() => fixture.token);
    await region.getByLabel("Left", {exact:true}).fill("7");
    assert.equal(await q("review").isVisible(), false);
    assert.deepEqual((await calls("discard")).at(-1), {token:correctedToken});
    await region.getByRole("button", {name:"Clear fields"}).press("Space");
    await page.evaluate(() => {
      fixture.hold("custom-preview"); fixture.job = document.querySelector("#shield-custom-recheck").onclick();
    });
    await page.waitForFunction(() => fixture.holdAction === null);
    await page.locator("#shield-image [data-undo]").press("Space");
    await page.evaluate(() => { fixture.release(); return fixture.job; });
    assert.equal(await q("review").isVisible(), false);
    assert.deepEqual((await calls("discard")).at(-1), {token:await page.evaluate(() => fixture.token)});
    assert.deepEqual(await pixel(639, 10), [120,154,188,255]);
    for (const verification of ["unverified", undefined]) {
      await page.evaluate(v => { fixture.verification = v; }, verification);
      await call("recheck");
      assert.equal(await q("confirm").isDisabled(), true); // Even an incorrectly offered token cannot arm it.
      assert.deepEqual((await calls("discard")).at(-1), {token:await page.evaluate(() => fixture.token)});
    }
    await page.evaluate(() => {
      fixture.verification = "checked"; fixture.sendAllowed = false; fixture.omitToken = true;
      fixture.protection = {enabled:true,healthy:true};
      window.dispatchEvent(new CustomEvent("capy-shield-protection", {detail:fixture.protection}));
    });
    await call("recheck");
    await q("edit-image").press("Enter");
    await call("recheck");
    assert.equal(await q("confirm").isDisabled(), true);
    assert.equal(await q("open-library").isVisible(), true);
    await q("omit-image").press("Enter");
    assert.equal(await q("include-image").isChecked(), false);
    assert.equal(await q("final-image").getAttribute("src"), null);
    assert.deepEqual(await calls("confirm"), []);
    await page.evaluate(async v => {
      fixture.final = v; fixture.recheckRaster = false; fixture.sendAllowed = true; fixture.omitToken = false;
      fixture.protection = {enabled:false, healthy:true};
      await showCapyShield(fixture.source, fixture.original);
    }, final);
    await q("provider").selectOption("alpha");
    await q("include-image").check();
    await page.setViewportSize({width:1100, height:880});

    // Unsupported image URLs fail closed without a network request or an outstanding token.
    await page.evaluate(() => { fixture.format = "remote"; });
    await call("preview");
    assert.equal(await q("review").isVisible(), false);
    assert.equal(await q("confirm").isEnabled(), false);
    assert.deepEqual((await calls("discard")).at(-1), {token: await page.evaluate(() => fixture.token)});
    await page.evaluate(() => { fixture.format = "responses"; });

    // A real pointer mask and undo invalidate a visible review and a pending snapshot respectively.
    await call("preview");
    const canvas = page.locator("#shield-image canvas");
    await canvas.scrollIntoViewIfNeeded();
    const box = await canvas.boundingBox();
    await page.mouse.move(box.x + 3, box.y + 3); await page.mouse.down();
    await page.mouse.move(box.x + 15, box.y + 15); await page.mouse.up();
    assert.equal(await q("review").isVisible(), false);
    const before = (await calls("custom-preview")).length;
    await page.evaluate(() => { fixture.hold("snapshot"); fixture.job = document.querySelector("#shield-custom-preview").onclick(); });
    await page.waitForFunction(() => fixture.holdAction === null);
    await page.locator("#shield-image [data-undo]").click();
    await page.evaluate(() => { fixture.release(); return fixture.job; });
    assert.equal((await calls("custom-preview")).length, before);

    // Conceal invalidates the reviewed token. Undo also invalidates a late preview response.
    await call("preview");
    const conceal = page.getByRole("button", {name:"Conceal entire image"});
    const undo = page.locator("#shield-image [data-undo]");
    const preceding = await page.evaluate(() => fixture.snapshot);
    const reviewed = await page.evaluate(() => fixture.token);
    await conceal.press("Enter");
    assert.equal(await q("review").isVisible(), false);
    assert.equal(await q("confirm").isDisabled(), true);
    assert.deepEqual((await calls("discard")).at(-1), {token:reviewed});
    await page.evaluate(() => {
      fixture.hold("custom-preview"); fixture.job = document.querySelector("#shield-custom-preview").onclick();
    });
    await page.waitForFunction(() => fixture.holdAction === null);
    assert.notEqual(await page.evaluate(() => fixture.snapshot), preceding);
    await undo.press("Space");
    await page.evaluate(() => { fixture.release(); return fixture.job; });
    assert.deepEqual((await calls("discard")).at(-1), {token: await page.evaluate(() => fixture.token)});
    assert.equal(await q("review").isVisible(), false);
    await call("preview");
    assert.equal(await page.evaluate(() => fixture.snapshot), preceding);
    await q("model").selectOption("text-only");
    assert.equal(await q("preview").isEnabled(), false);
    await q("include-image").uncheck();
    await q("model").selectOption("m1");
    await q("prepare").click();
    assert.equal(await q("text").inputValue(), "Synthetic [NAME_1]");
    await q("labels").locator("summary").click();
    assert.equal(await q("label-list").innerText(), "[NAME_1]\nMira <b>Vale</b>");
    assert.equal(await q("copy").isVisible(), true);
    assert.match(await q("prep-status").textContent(), /On-device review unavailable/);
    assert.deepEqual((await calls("custom-redact")).at(-1), {
      text:"Synthetic private address person@example.invalid", smart:true});
    await q("scan").selectOption("rules");
    assert.equal(await q("text").isEnabled(), false);
    await call("prepare");
    assert.equal((await calls("custom-redact")).at(-1).smart, false);
    await q("text").fill("Edited fixture");
    await call("preview");
    assert.deepEqual((await calls("custom-preview")).at(-1), {provider:"alpha", model:"m1", text:"Edited fixture"});

    // Invalidate an in-flight preview with each input, including an unrelated private-source edit.
    for (const change of ["text", "provider", "model", "include-image", "source"]) {
      await page.evaluate(() => {
        fixture.hold("custom-preview");
        fixture.job = document.querySelector("#shield-custom-preview").onclick();
      });
      await page.waitForFunction(() => fixture.holdAction === null);
      if (change === "source") await page.locator("#shield-text").fill("New synthetic source");
      else if (change === "include-image") await q(change).check();
      else if (change === "text") await q(change).fill("Changed fixture");
      else await q(change).selectOption(change === "provider" ? "beta" : "m2");
      await page.evaluate(() => { fixture.release(); return fixture.job; });
      assert.equal(await q("review").isVisible(), false);
      assert.equal(await q("confirm").isEnabled(), false);
      assert.deepEqual((await calls("discard")).at(-1), {token: await page.evaluate(() => fixture.token)});
    }
    assert.equal(await q("text").inputValue(), "");
    await page.evaluate(() => {
      fixture.hold("custom-redact"); fixture.job = document.querySelector("#shield-custom-prepare").onclick();
    });
    await page.locator("#shield-text").fill("Changed during local scan");
    await page.evaluate(() => { fixture.release(); return fixture.job; });
    assert.equal(await q("text").inputValue(), "");
    assert.equal(await q("text").isEnabled(), false);

    // A failing confirmation consumes its token once. Sending again requires a fresh user preview.
    await call("preview");
    const firstToken = await page.evaluate(() => fixture.token);
    await page.evaluate(() => {
      fixture.failSend = true;
      const confirm = document.querySelector("#shield-custom-confirm");
      return Promise.all([confirm.onclick(), confirm.onclick()]);
    });
    assert.deepEqual(await calls("confirm"), [{token:firstToken}]);
    assert.match(await q("status").textContent(), /Synthetic transport failure/);
    await page.evaluate(() => { fixture.failSend = false; fixture.ttl = 0.1; });
    await call("preview");
    await page.waitForFunction(() => document.querySelector("#shield-custom-status").textContent.includes("expired"));
    await call("confirm");
    assert.equal((await calls("confirm")).length, 1);
    await page.evaluate(() => { fixture.ttl = 90; });
    await call("preview");
    // A suspended tab may deliver an overdue click before the expiry timer runs.
    await page.evaluate(async () => {
      const now = Date.now;
      Date.now = () => now() + 100000;
      try { await document.querySelector("#shield-custom-confirm").onclick(); }
      finally { Date.now = now; }
    });
    assert.equal(await q("confirm").isDisabled(), true);
    assert.match(await q("status").textContent(), /expired/);
    assert.equal((await calls("confirm")).length, 1);
    await call("preview"); await q("confirm").click();
    assert.equal(await q("answer").textContent(), "<img src=x> synthetic reply");
    assert.equal(await q("answer").locator("img").count(), 0);

    // Lock wipes even retained references to detached fields. A late reply can only retire its token.
    await call("prepare"); await call("preview");
    await page.setViewportSize({width:375, height:760});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.evaluate(() => {
      fixture.old = ["text", "custom-text", "custom-final-text", "custom-final-image", "custom-answer", "custom-confirm"]
        .map(id => document.getElementById("shield-" + id));
      fixture.hold("custom-preview");
      fixture.job = document.querySelector("#shield-custom-preview").onclick();
    });
    await page.waitForFunction(() => fixture.holdAction === null);
    await page.locator("#lockBtn").click();
    await page.evaluate(() => { fixture.release(); return fixture.job; });
    assert.deepEqual(await page.evaluate(() => fixture.old.map(el => el.tagName === "IMG" ? el.getAttribute("src") :
      (el.tagName === "TEXTAREA" ? el.value : el.tagName === "BUTTON" ? el.disabled : el.textContent))),
      ["", "", "", null, "", true]);
    await page.evaluate(() => fixture.old.at(-1).onclick());
    assert.equal((await calls("confirm")).length, 2);
    assert.deepEqual((await calls("discard")).at(-1), {token: await page.evaluate(() => fixture.token)});
    await page.evaluate(async () => {
      await showCapyShield("Synthetic navigation test");
      const prep = document.querySelector("#shield-custom-prepare"), out = document.querySelector("#shield-custom-text");
      fixture.hold("custom-redact");
      const job = prep.onclick();
      setNav("home"); main.replaceChildren(); fixture.release(); await job;
      if (out.value) throw Error("Detached draft repopulated");
    });
    // Removing an included image retires the preview and leaves the edited text available.
    await page.evaluate(() => showCapyShield(fixture.source, fixture.original));
    await page.waitForFunction(() => !document.querySelector("#shield-custom-include-image").disabled);
    await q("prepare").click(); await q("text").fill("Keep this edited copy");
    assert.equal(await page.locator("#shield-text").inputValue(), await page.evaluate(() => fixture.source));
    await q("provider").selectOption("alpha"); await q("include-image").check(); await call("preview");
    const removedToken = await page.evaluate(() => fixture.token);
    await page.getByRole("button", {name:"Remove image"}).press("Enter");
    assert.equal(await q("include-image").isChecked(), false);
    assert.equal(await q("include-image").isDisabled(), true);
    assert.equal(await q("review").isVisible(), false);
    assert.equal(await q("final-image").getAttribute("src"), null);
    assert.deepEqual((await calls("discard")).at(-1), {token:removedToken});
    assert.equal(await page.getByRole("button", {name:"Choose image"}).evaluate(el => el === document.activeElement), true);
    await call("preview");
    assert.deepEqual((await calls("custom-preview")).at(-1), {provider:"alpha", model:"m1", text:"Keep this edited copy"});
    assert.equal(await q("visual").isVisible(), false);
    assert.equal((await calls("confirm")).length, 2);
    // Policy changes retire reviews without changing the prepared copy. Only a fresh,
    // explicitly permitted preview in healthy unprotected mode may ever arm custom confirm.
    const policy = page.locator("#shield-policy");
    const notifyHeader = protection => page.evaluate(value => {
      fixture.protection = value;
      window.dispatchEvent(new CustomEvent("capy-shield-protection", {detail:value}));
    }, protection);
    const protectedMode = {enabled:true, healthy:true}, unprotectedMode = {enabled:false, healthy:true};
    assert.deepEqual(await page.evaluate(() => fixture.headerUpdates[0]), unprotectedMode);
    const staleToken = await page.evaluate(() => fixture.token);
    await notifyHeader(protectedMode);
    assert.equal(await q("review").isVisible(), false);
    assert.deepEqual((await calls("discard")).at(-1), {token:staleToken});
    assert.match(await policy.textContent(), /swapped for labels/);
    assert.equal(await q("text").inputValue(), "Keep this edited copy");

    await page.evaluate(() => { fixture.omitToken = true; fixture.sendAllowed = false; });
    await call("preview");
    assert.equal(await q("review").isVisible(), true);
    assert.equal(await q("final-text").textContent(), await page.evaluate(() => fixture.outgoing));
    assert.equal(await q("confirm").isDisabled(), true);
    assert.match(await q("permission").textContent(), /Local preview only/);
    assert.equal(await q("expiry").textContent(), "");
    await call("confirm");
    await q("open-library").click();
    assert.equal(await page.locator("#shield-library").evaluate(el => el.open), true);
    assert.equal(await page.locator("#shield-provider").inputValue(), "");
    await page.locator("#shield-provider").selectOption("alpha");
    await page.locator("#shield-request").selectOption("agenda");
    await page.locator("#shield-preview").click();
    assert.equal(await page.locator("#shield-confirm").isEnabled(), true);
    assert.deepEqual((await calls("preview")).at(-1), {provider:"alpha", request:"agenda"});

    // Shield explains why it kept a request.
    for (const [held, reason] of [["image", /Pictures stay/], ["destination", /listed cloud providers/], ["text", /check for names/]]) {
      await page.evaluate(value => { fixture.held = value; }, held);
      await call("preview");
      assert.match(await q("permission").textContent(), reason);
      assert.equal(await q("confirm").isDisabled(), true);
    }
    // Snapshot permission alone cannot override unhealthy or missing status.
    await page.evaluate(() => { fixture.held = ""; fixture.omitToken = false; fixture.sendAllowed = true; });
    for (const flags of [{enabled:false, healthy:false}, {}, null]) {
      await notifyHeader(flags);
      await call("preview");
      assert.equal(await q("review").isVisible(), true);
      assert.equal(await q("confirm").isDisabled(), true);
      await call("confirm");
      await q("text").fill("Edited local copy");
      assert.equal(await q("confirm").isDisabled(), true);
    }
    await page.locator("#shield-preview").click();
    assert.equal(await page.locator("#shield-confirm").isDisabled(), true);
    await page.locator("#shield-confirm").evaluate(el => el.onclick());
    await notifyHeader(unprotectedMode);
    assert.equal(await q("confirm").isDisabled(), true);
    for (const allowed of [false, null, "true"]) {
      await page.evaluate(value => { fixture.sendAllowed = value; }, allowed);
      await call("preview"); await call("confirm");
      assert.equal(await q("confirm").isDisabled(), true);
    }
    await page.evaluate(() => { delete fixture.sendAllowed; });
    await call("preview"); await call("confirm");
    assert.equal(await q("confirm").isDisabled(), true);
    assert.equal((await calls("confirm")).length, 2);

    await page.evaluate(() => {
      fixture.sendAllowed = true;
      fixture.hold("custom-preview"); fixture.job = document.querySelector("#shield-custom-preview").onclick();
    });
    await page.waitForFunction(() => fixture.holdAction === null);
    await notifyHeader(protectedMode);
    await page.evaluate(() => { fixture.release(); return fixture.job; });
    assert.equal(await q("review").isVisible(), false);
    assert.deepEqual((await calls("discard")).at(-1), {token:await page.evaluate(() => fixture.token)});

    // A focus refresh informs the header. A late response cannot replace a newer header event.
    await page.evaluate(() => { fixture.protection = {enabled:false, healthy:true}; window.dispatchEvent(new Event("focus")); });
    await page.waitForFunction(() => fixture.headerUpdates.at(-1)?.enabled === false);
    await call("preview");
    assert.equal(await q("confirm").isEnabled(), true);
    await page.evaluate(() => { fixture.hold("status"); window.dispatchEvent(new Event("focus")); });
    await page.waitForFunction(() => fixture.holdAction === null);
    await notifyHeader(protectedMode);
    await page.evaluate(async () => { fixture.release(); await new Promise(resolve => setTimeout(resolve, 0)); });
    assert.deepEqual(await page.evaluate(() => fixture.headerUpdates.at(-1)), protectedMode);

    // With Shield on, a checked question can be sent. Its labels turn back into the real words in the reply only.
    await call("prepare"); await call("preview");
    assert.equal(await q("confirm").isEnabled(), true);
    assert.equal(await q("open-library").isVisible(), false);
    await page.evaluate(() => { fixture.reply = "Dear [NAME_1], use [EMAIL_1] or [NAME_9]."; });
    await call("confirm");
    assert.deepEqual((await calls("confirm")).at(-1), {token:await page.evaluate(() => fixture.token)});
    assert.equal(await q("answer").textContent(), "Dear Mira <b>Vale</b>, use mira@example.invalid or [NAME_9].");

    // Saving the Always hide list retires a copy prepared without it.
    await page.locator("#shield-hide > summary").click();
    await page.waitForFunction(() => document.querySelector("#shield-hide-terms").value === "Project Heron");
    await page.locator("#shield-hide-terms").fill("Project Heron\nMira Vale");
    await page.locator("#shield-hide-save").click();
    await page.waitForFunction(() => document.querySelector("#shield-hide-status").textContent === "List saved.");
    assert.deepEqual(await page.evaluate(() => fixture.terms), ["Project Heron", "Mira Vale"]);
    assert.equal(await q("text").inputValue(), "");
    assert.equal(await q("labels").isVisible(), false);
    await page.locator("#shield-text").fill("Another synthetic question"); await call("prepare");
    await page.evaluate(() => { fixture.failStatus = true; window.dispatchEvent(new Event("focus")); });
    await page.waitForFunction(() => fixture.headerUpdates.at(-1)?.healthy === false);
    assert.match(await policy.textContent(), /unavailable/);
    await call("preview"); await call("confirm");
    assert.equal(await q("review").isVisible(), true);
    assert.equal(await q("confirm").isDisabled(), true);
    assert.equal((await calls("confirm")).length, 3);
    assert.deepEqual(network, []);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


class CustomShieldUITests(unittest.TestCase):
    def test_offline_custom_request(self):
        node = shutil.which("node")
        browser = os.getenv("SHIELD_TEST_BROWSER") or shutil.which("chromium") or shutil.which("google-chrome")
        if not browser:
            edge = Path(os.getenv("ProgramFiles(x86)", ".")) / "Microsoft/Edge/Application/msedge.exe"
            browser = str(edge) if edge.is_file() else None
        if not node or not browser:
            self.skipTest("Requires local Node and Chromium")
        env = os.environ.copy()
        modules = Path(node).parent.parent / "node_modules"
        env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), str(modules),
                                                        str(modules / ".pnpm" / "node_modules")]))
        if subprocess.run([node, "-e", "require('playwright')"], env=env, capture_output=True).returncode:
            self.skipTest("Requires an installed copy of Playwright")
        run = subprocess.run([node, "-", browser, str(WEB)], env=env, input=BROWSER_TEST,
                             encoding="utf-8", capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
