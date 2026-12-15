"""A fresh headless browser, no network, no media access and synthetic results."""
import json
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture


BROWSER = r"""
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch({executablePath: cfg.browser, headless: true, args: [
    "--disable-background-networking", "--disable-component-update", "--disable-sync", "--no-proxy-server"
  ]});
  try {
    const page = await browser.newPage({viewport: {width: 360, height: 740}, serviceWorkers: "block"});
    const errors = [], network = [];
    page.on("pageerror", e => errors.push(String(e)));
    await page.route("**/*", route => {network.push(route.request().method()); return route.abort();});
    await page.setContent('<button id="lockBtn">Lock</button><main><details><summary>Device checks</summary><div id="deviceChecks"></div></details></main>');
    await page.addStyleTag({content:cfg.css});
    await page.evaluate(() => {
      window.calls = [];
      window.state = "recording";
      window.level = "low";
      window.remaining = 4000;
      window._fetch = async (url, options) => {
        const action = url.split("/").pop();
        const body = JSON.parse(options.body);
        calls.push({url, action, body, csrf:options.headers["X-MyRecall"], method:options.method,
                    redirect:options.redirect, credentials:options.credentials, mode:options.mode,
                    referrerPolicy:options.referrerPolicy});
        let out = {kind:window.kind, state, elapsed_ms:500, level, remaining_ms:remaining};
        let code = 200;
        if (action === "start") {
          window.kind = body.kind;
          out = {kind:body.kind, state:"starting", elapsed_ms:0};
        } else if (action === "cancel") {
          out = {state:"cancelled"};
        } else if (window.hold) {
          await new Promise(resolve => window.releasePoll = resolve);
          out = {kind:"microphone", state:"complete", word_count:4, matched:true};
        } else if (state === "complete") {
          out.word_count = 4; out.matched = true;
        } else if (state === "locked") {
          code = 423;
        }
        return new Response(JSON.stringify(out), {status:code});
      };
    });
    await page.addScriptTag({path:cfg.script});
    await page.evaluate(() => mountDeviceChecks(document.getElementById("deviceChecks")));
    const summary = page.locator("summary"), target = page.getByRole("heading",{name:"Capy microphone check"});
    const mic = page.getByRole("button",{name:"Test microphone"}), hello = page.getByRole("button",{name:"Verify with Windows Hello"});
    const cancel = page.getByRole("button",{name:"Cancel check"}), status = page.getByRole("status");
    const unlock = page.getByRole("button",{name:"Unlock Capy"});
    await summary.press("Enter"); await target.focus(); await target.press("Tab");
    assert.ok(await mic.evaluate(el => el === document.activeElement));
    assert.deepEqual(await page.evaluate(() => calls), []);
    await mic.press("Space");
    const meter = page.getByRole("meter",{name:"Input level"});
    await meter.waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.equal(await meter.getAttribute("aria-valuetext"), "Low");
    await page.getByRole("timer").getByText("4 seconds left").waitFor();
    assert.ok(await hello.isDisabled());
    await page.evaluate(() => {level="moderate"; remaining=900;});
    await page.getByRole("timer").getByText("1 second left").waitFor();
    assert.equal(await meter.getAttribute("aria-valuetext"),"Moderate");
    await page.evaluate(() => state="recognizing");
    await status.getByText(/on this device/).waitFor();
    assert.ok(!(await meter.isVisible()));
    await page.evaluate(() => state="complete");
    await status.getByText("Phrase matched. Recognized 4 words.").waitFor();
    assert.ok(await mic.evaluate(el => el === document.activeElement));
    for (const [next, text] of [["quiet", /very quiet/], ["no_words", /returned no words/],
                                ["asr_error", /recognition could not finish/], ["input_error", /full sample/]]) {
      await page.evaluate(next => state=next, next);
      await mic.press("Enter"); await status.getByText(text).waitFor();
    }
    await page.evaluate(() => state="verifying");
    await hello.press("Space"); await status.getByText(/Complete the Windows Hello prompt/).waitFor();
    await page.evaluate(() => state="passed"); await status.getByText(/verified your identity/).waitFor();
    await page.evaluate(() => state="locked");
    await hello.press("Enter"); await status.getByText(/Capy is locked/).waitFor();
    const starts = await page.evaluate(() => calls.filter(c => c.action==="start").length);
    assert.equal(starts,7);
    await page.evaluate(() => window.requireUnlock = async () => { throw Error("Cancelled"); });
    await unlock.press("Enter"); await status.getByText(/Capy is locked/).waitFor();
    assert.ok(await unlock.evaluate(el => el === document.activeElement));
    await page.evaluate(() => window.requireUnlock = async () => {});
    await unlock.press("Enter"); await status.getByText(/Capy is unlocked/).waitFor();
    assert.ok(!(await unlock.isVisible()));
    assert.equal(await page.evaluate(() => calls.filter(c => c.action==="start").length), starts);
    await page.evaluate(() => {hold=true; state="recording";});
    await mic.press("Enter");
    await page.waitForFunction(() => typeof releasePoll === "function");
    await cancel.press("Space"); await status.getByText("Check cancelled.").waitFor();
    await page.evaluate(() => {releasePoll(); delete window.releasePoll;});
    assert.equal(await status.textContent(), "Check cancelled.");
    for (const exit of ["close", "lock", "navigate"]) {
      await mic.press("Enter");
      await page.waitForFunction(() => typeof releasePoll === "function");
      if (exit === "close") await summary.press("Enter");
      if (exit === "lock") await page.locator("#lockBtn").click();
      if (exit === "navigate") await page.evaluate(() => document.querySelector("main").remove());
      await page.evaluate(() => {releasePoll(); delete window.releasePoll;});
      if (exit === "close") await summary.press("Enter");
      if (exit !== "navigate") assert.equal(await status.textContent(),"");
    }
    const calls = await page.evaluate(() => window.calls);
    const startCalls = calls.filter(c => c.action==="start");
    assert.equal(new Set(startCalls.map(c => c.body.id)).size,startCalls.length);
    for (const c of calls) {
      assert.deepEqual([c.method,c.csrf,c.redirect,c.credentials],["POST","1","error","same-origin"]);
      assert.deepEqual([c.mode,c.referrerPolicy],["same-origin","origin"]);
      assert.equal(c.url,"/api/device-checks/"+c.action);
      assert.match(c.body.id,/^[a-f0-9-]{36}$/);
      assert.deepEqual(Object.keys(c.body).sort(),c.action==="start"?["id","kind"]:["id"]);
    }
    assert.equal(calls.filter(c => c.action==="cancel").length,5);
    assert.deepEqual(network,[]); assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e => {console.error(e); process.exitCode=1;});
"""


class DeviceChecksBrowser(unittest.TestCase):
    def test_keyboard_meter_results_retry_and_late_responses(self):
        runtime = browser_fixture.PluginsBrowserTests
        runtime.setUpClass()
        config = dict(runtime.config, script=str(browser_fixture.WEB / "devicechecks.js"))
        result = subprocess.run([runtime.node, "-e", BROWSER], input=json.dumps(config),
                                env=runtime.env, encoding="utf-8", capture_output=True, timeout=75)
        self.assertEqual(result.returncode, 0, result.stderr)
