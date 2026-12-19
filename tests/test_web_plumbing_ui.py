"""Web shell plumbing: navigation targets, the Copilot-key inbox, readable errors, polls that pause while Capy is
hidden, dictation teardown and the shared destination names. Offline Chromium with an in-memory app transport."""
import os
import re
from pathlib import Path
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture


WEB = Path(__file__).resolve().parents[1] / "app" / "web"

DRIVER = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const {chromium} = require("playwright");
const [executablePath, web, scenario] = process.argv.slice(2);
const overlay = ["polls", "mic"].includes(scenario);

(async () => {
  const browser = await chromium.launch({executablePath, headless:true, args:[
    "--disable-background-networking","--disable-component-update","--disable-sync","--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const context = await browser.newContext({offline:true, serviceWorkers:"block", viewport:{width:1280,height:800}});
    const page = await context.newPage(), errors = [], dialogs = [];
    page.setDefaultTimeout(4000);
    page.on("pageerror", e => errors.push(String(e)));
    page.on("dialog", dialog => { dialogs.push(dialog.message()); dialog.dismiss().catch(() => {}); });
    const html = fs.readFileSync(path.join(web,"index.html"),"utf8");
    const assets = new Set([...html.matchAll(/(?:src|href)="\/([\w.-]+\.(?:js|css|png))"/g)].map(match=>match[1]));
    await context.route("**/*", route => {
      const url = new URL(route.request().url()), asset = url.pathname.slice(1);
      if (url.origin === "https://shell.invalid") {
        if (!asset) return route.fulfill({contentType:"text/html",body:html});
        if (assets.has(asset)) return route.fulfill({path:path.join(web,asset)});
      }
      return route.abort();
    });
    await page.addInitScript(({overlay, scenario}) => {
      window.fixture = {calls:[], inbox:[], host:[], replies:{}, workspaces:[]};
      localStorage.mrOnboarded = "1";
      if (overlay) {
        window.chrome ??= {};
        const bridge = Object.assign(new EventTarget(), {platform:"macos", postMessage:value => fixture.host.push(value)});
        window.chrome.webview = bridge;
        fixture.receive = data => bridge.dispatchEvent(new MessageEvent("message", {data}));
      }
      const shield = {healthy:true, enabled:false};
      window.fetch = async (input, init={}) => {
        const pathname = new URL(input, location.href).pathname;
        fixture.calls.push(pathname);
        const custom = fixture.replies[pathname];
        if (custom) return custom(init);
        if (pathname === "/api/status")
          return Response.json({ui_version:1, platform:"macos", lock:{locked:false, method:"Touch ID"}, shield, frames:0, power:{}});
        if (pathname === "/api/lock/status") return Response.json({locked:false});
        if (pathname === "/api/hub/inbox") return Response.json(fixture.inbox.splice(0));
        const replies = {"/api/shield/status":shield, "/api/hub/prefs":{briefing_auto:false}, "/api/meetings":[],
          "/api/create/recent":[], "/api/clips":[], "/api/rewind":{frames:[]}};
        return Response.json(replies[pathname] || {});
      };
    }, {overlay, scenario});
    await page.goto("https://shell.invalid/?view=home" + (overlay ? "&overlay=1" : ""));
    const el = s => page.locator(s);
    const workspace = () => page.evaluate(() => document.body.dataset.workspace);
    const count = route => page.evaluate(r => fixture.calls.filter(c => c === r).length, route);
    await page.waitForFunction(() => typeof schedulePoll === "function" && typeof openShellDestination === "function");

    if (scenario === "filefix") {
      // The command palette entry.
      await el("#hubq").waitFor();
      await page.keyboard.press(process.platform === "darwin" ? "Meta+Shift+K" : "Control+Shift+K");
      await el("#toolQuery").fill("Quick file fixes");
      await el('#toolGroups [data-nav="filefix"]').click();
      await page.waitForFunction(() => document.body.dataset.workspace === "filefix");
      assert.equal(await el("#workspaceTitle").textContent(), "Quick file fixes");
      await page.evaluate(() => showHome());
      await page.waitForFunction(() => document.body.dataset.workspace === "home");
      await page.evaluate(() => openShellDestination("filefix"));
      assert.equal(await workspace(), "filefix");
    } else if (scenario === "inbox") {
      await el("#hubq").waitFor();
      await page.evaluate(() => {
        new MutationObserver(() => fixture.workspaces.push(document.body.dataset.workspace))
          .observe(document.body, {attributes:true, attributeFilter:["data-workspace"]});
        fixture.inbox.push({nav:"capyshield", t:1}, {nav:"something-new"}, {voice:true}, {text:null}, null, {nav:"filefix"});
      });
      await page.waitForFunction(() => document.body.dataset.workspace === "filefix", null, {timeout:5000});
      const seen = await page.evaluate(() => fixture.workspaces);
      assert.ok(seen.includes("capyshield"), JSON.stringify(seen));
      assert.equal(await count("/api/webchat"), 0);
    } else if (scenario === "errors") {
      await el("#hubq").waitFor();
      const messages = await page.evaluate(() => [
        apiError(400, '{"error":"Shield keeps the file inside Capy."}').message,
        apiError(423, '{"locked":true}').message,
        apiError(500, "").message,
        apiError(502, "<html>bad gateway</html>").message,
        apiError(404, "not found").status,
      ]);
      assert.equal(messages[0], "Shield keeps the file inside Capy.");
      assert.match(messages[1], /locked/i);
      assert.match(messages[2], /HTTP 500/);
      assert.match(messages[3], /HTTP 502/);
      assert.equal(messages[4], 404);
      // api() itself throws the readable message.
      await page.evaluate(() => { fixture.replies["/api/files/open"] = () => Response.json({error:"Use Show in folder."}, {status:403}); });
      assert.equal(await page.evaluate(() => api("/api/files/open", {id:1}).catch(e => e.message)), "Use Show in folder.");
      // Undo on "Saved to memory" says why it failed instead of doing nothing.
      await page.evaluate(() => {
        fixture.replies["/api/memory/delete"] = () => Response.json({error:"Couldn’t reach the memory store."}, {status:500});
        document.querySelector("#main").insertAdjacentHTML("afterbegin", '<p><button type="button" id="undoFixture" data-memundo="m1">Undo</button></p>');
      });
      await el("#undoFixture").click();
      await el("#undoFixture + .action-error").waitFor();
      assert.match(await el("#undoFixture + .action-error").textContent(), /memory store/);
      assert.equal(await el("#undoFixture").isDisabled(), false);
    } else if (scenario === "polls") {
      // The overlay starts hidden: no inbox or status polls run until it shows.
      await page.waitForTimeout(1500);
      const hiddenInbox = await count("/api/hub/inbox"), hiddenStatus = await count("/api/status");
      await page.waitForTimeout(1300);
      assert.equal(await count("/api/hub/inbox"), hiddenInbox);
      assert.equal(await count("/api/status"), hiddenStatus);
      await page.evaluate(() => fixture.receive({type:"show", view:"home", bg:"native"}));
      await page.waitForFunction(n => fixture.calls.filter(c => c === "/api/hub/inbox").length > n + 1, hiddenInbox);
      await page.evaluate(() => fixture.receive({type:"hide"}));
      await page.waitForTimeout(300);
      const afterHide = await count("/api/hub/inbox");
      await page.waitForTimeout(1300);
      assert.equal(await count("/api/hub/inbox"), afterHide);
      // A task that returns false ends its poll; stop() ends it too.
      await page.evaluate(() => fixture.receive({type:"show", view:"home", bg:"native"}));
      const runs = await page.evaluate(() => new Promise(resolve => {
        let ended = 0, stopped = 0;
        schedulePoll(() => { ended++; return false; }, 50, {immediate:true});
        const handle = schedulePoll(() => { if (++stopped === 2) handle.stop(); }, 50, {immediate:true});
        setTimeout(() => resolve([ended, stopped]), 400);
      }));
      assert.deepEqual(runs, [1, 2]);
    } else if (scenario === "mic") {
      await page.evaluate(() => fixture.receive({type:"show", view:"home", bg:"native"}));
      await el("#hubmic").waitFor();
      await page.evaluate(() => { fixture.replies["/api/voice/status"] = () => Response.json({level:.4}); });
      await el("#hubmic").click();
      await page.waitForFunction(() => fixture.calls.filter(c => c === "/api/voice/status").length >= 2);
      // Leaving Ask Capy ends the recording and its level meter.
      await page.evaluate(() => openShellDestination("clipboard"));
      await page.waitForFunction(() => fixture.calls.includes("/api/voice/stop"));
      await page.waitForTimeout(250);
      const meter = await count("/api/voice/status");
      await page.waitForTimeout(600);
      assert.equal(await count("/api/voice/status"), meter);
      assert.equal(await page.evaluate(() => hub.recording), false);
      // Hiding the overlay does too.
      await page.evaluate(() => showHome());
      await el("#hubmic").waitFor();
      await el("#hubmic").click();
      await page.waitForFunction(() => hub.recording && fixture.calls.filter(c => c === "/api/voice/start").length === 2);
      await page.evaluate(() => fixture.receive({type:"hide"}));
      await page.waitForFunction(() => fixture.calls.filter(c => c === "/api/voice/stop").length === 2);
      assert.equal(await page.evaluate(() => hub.recording), false);
      // A failed stop gives the mic button back and says why.
      await page.evaluate(() => fixture.receive({type:"show", view:"home", bg:"native"}));
      await el("#hubmic").waitFor();
      await page.evaluate(() => {
        fixture.replies["/api/voice/stop"] = () => Response.json({error:"Microphone or speech model problem: no model"}, {status:500});
      });
      await el("#hubmic").click();
      await page.waitForFunction(() => hub.recording);
      await el("#hubmic").click();
      await page.waitForFunction(() => !document.querySelector("#hubmic .spinner") && !document.querySelector("#hubmic").disabled);
      assert.equal(await el("#hubmic.rec").count(), 0);
      assert.deepEqual(dialogs, ["Microphone or speech model problem: no model"]);
    } else if (scenario === "setting-cards") {
      await el("#hubq").waitFor();
      const said = await page.evaluate(() => [
        ["mute", false], ["mute", true], ["wifi", true], ["bluetooth", false], ["dnd", "true"], ["power_mode", "balanced"],
        ["power_mode", "custom"], ["volume", 40], ["theme", "light"], ["brightness", null],
      ].map(([action, value]) => settingValueLabel(action, value)));
      assert.deepEqual(said, ["Sound on", "Muted", "On", "Off", "On", "Balanced", "Custom", "40%", "Light", "Unknown"]);
      // A card's receipt and Undo say what changed in words.
      await page.evaluate(() => {
        let state = false;
        fixture.replies["/api/settings/apply"] = init => {
          const before = state; state = JSON.parse(init.body).value;
          return Response.json({before, after: state});
        };
        const box = document.createElement("div");
        box.id = "cardFixture";
        box.innerHTML = settingCard({action:"mute", title:"Mute", description:"Sound", uri:"x-apple.systempreferences:sound", suggest:true}, "fixture");
        document.querySelector("#main").prepend(box);
        wireSettingCards(box);
      });
      await el("#cardFixture .sapply").click();
      await el("#cardFixture .sundo").waitFor();
      assert.equal((await el("#cardFixture .sres").innerText()).replace(/\s+Undo$/, ""), "Changed from Sound on to Muted.");
      await el("#cardFixture .sundo").click();
      await page.waitForFunction(() => document.querySelector("#cardFixture .sres").textContent === "Back to Sound on.");
      assert.match(await el("#cardFixture .sopen").textContent(), /^Open (Mac|Windows|Device) settings$/);
    } else if (scenario === "window-retry") {
      await el("#hubq").waitFor();
      await page.evaluate(() => {
        let issued = 0;
        fixture.chats = [];
        fixture.replies["/api/context/window"] = () => Response.json({source:`window-${++issued}`, app:"Preview", title:"Lease.pdf"});
        fixture.replies["/api/webchat"] = init => {
          fixture.chats.push(JSON.parse(init.body));
          return fixture.chats.length === 1 ? new Response("{}", {status:500}) : new Response('{"t":"It ends in May."}\n');
        };
      });
      await el("#hubscr").click();
      await el("#confirmWindowContext:visible").click();
      await el("#hubq").fill("When does it end?");
      await el("#hubq").press("Enter");
      const retry = el('#conv [data-reuse-turn]');
      await retry.waitFor();
      await retry.click();
      // The window comes back for confirmation with a fresh source, and the question is in the composer.
      await el("#confirmWindowContext:visible").click();
      assert.equal(await el("#hubq").inputValue(), "When does it end?");
      await el("#hubq").press("Enter");
      await el("#conv").getByText("It ends in May.").waitFor();
      const sources = await page.evaluate(() => fixture.chats.map(c => c.window_source));
      assert.deepEqual(sources, ["window-1", "window-2"]);
    } else if (scenario === "branches") {
      await el("#hubq").waitFor();
      await page.evaluate(() => {
        let n = 0;
        fixture.replies["/api/webchat"] = () => new Response(`{"t":"Answer ${++n}."}\n`);
      });
      const ask = async (text, answer) => {
        await el("#hubq").fill(text);
        await el("#hubq").press("Enter");
        await el("#conv").getByText(answer).waitFor();
      };
      await ask("First question", "Answer 1.");
      await ask("Second question", "Answer 2.");
      const branchFrom = async answer => {
        await page.getByRole("button", {name:`Actions for answer ${answer}`}).click();
        await el(`#answerActions${answer * 2 - 1} [data-answer-action="branch"]`).click();
      };
      await branchFrom(1);
      const labels = () => el("#chatBranches option").allTextContents();
      assert.deepEqual(await labels(), ["Current: Branch 1", "Original conversation"]);
      await branchFrom(1);
      assert.deepEqual(await labels(), ["Current: Branch 2", "Original conversation", "Branch 1"]);
      await el("#chatBranches").selectOption({label:"Original conversation"});
      assert.deepEqual(await labels(), ["Current: Original conversation", "Branch 2", "Branch 1"]);
      await el("#chatBranches").selectOption({label:"Branch 1"});
      assert.deepEqual(await labels(), ["Current: Branch 1", "Branch 2", "Original conversation"]);
    } else if (scenario === "names") {
      await el("#hubq").waitFor();
      await page.waitForFunction(() => window.capyRuntimePlatform === "macos");  // from /api/status
      await page.evaluate(() => showHome());
      await page.waitForFunction(() => [...document.querySelectorAll("#compactMode option")].some(o => o.value === "settings"));
      const drift = await page.evaluate(() => {
        const out = [];
        for (const b of document.querySelectorAll("#toolGroups [data-nav], #workspaceDestinations [data-launch]")) {
          const id = b.dataset.nav || b.dataset.launch, name = capyDestinationName(id);
          const label = (b.querySelector(".lbl") || b).textContent.trim();
          if (name && id !== "tools" && label !== name) out.push(`${id}: "${label}" ≠ "${name}"`);
        }
        return out;
      });
      assert.deepEqual(drift, []);
      const modes = await page.evaluate(() => [...document.querySelectorAll("#compactMode option")].map(o => o.textContent.trim()));
      assert.ok(modes.includes("Image Creator"), JSON.stringify(modes));
      assert.ok(!modes.includes("Create image") && !modes.includes("Settings"), JSON.stringify(modes));
      assert.ok(modes.includes("Mac settings"), JSON.stringify(modes));
      const shortcuts = await page.evaluate(() => [...document.querySelectorAll("[data-home-destination]")].map(b => b.textContent.trim()));
      assert.deepEqual(shortcuts, ["Files", "Meeting notes", "Image Creator"]);
    }
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


class NavigationTargetTests(unittest.TestCase):
    def test_every_sidebar_and_palette_target_has_a_destination(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        ui = (WEB / "ui.js").read_text(encoding="utf-8")
        body = ui[ui.index("function openShellDestination("):]
        body = body[:body.index("}[id];")]
        known = set(re.findall(r"\b([a-z]+): \(\) =>", body))
        targets = set(re.findall(r'data-(?:nav|launch)="([a-z]+)"', html))
        own_handlers = {"report"}  # a button with its own click handler (#rpBtn)
        self.assertEqual(sorted(targets - known - own_handlers), [])

    def test_tool_list_labels_in_the_page_match_the_name_table(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        ui = (WEB / "ui.js").read_text(encoding="utf-8")
        table = ui[ui.index("const workspaceNames = {"):ui.index("function deviceSettingsName")]
        names = dict(re.findall(r'(\w+):T\("([^"]+)"\)', table))
        names["settings"] = "Windows settings"  # the tool-list entry is Windows-only
        groups = html[html.index('<div id="workspaceDestinations"'):]
        groups = groups[:groups.index("</details></div>")] if "</details></div>" in groups else groups
        drift = []
        for target, label in re.findall(
                r'data-(?:nav|launch)="([a-z]+)"[^>]*>(?:<span class="lbl">)?([^<]+)<', groups):
            if target in names and target != "tools" and label.strip() != names[target]:
                drift.append(f"{target}: {label.strip()!r} != {names[target]!r}")
        self.assertEqual(drift, [])


class WebPlumbingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = browser_fixture.PluginsBrowserTests
        cls.runtime.setUpClass()

    def exercise(self, case):
        run = subprocess.run([self.runtime.node, "-", self.runtime.config["browser"], str(WEB), case], input=DRIVER,
                             env=self.runtime.env, capture_output=True, encoding="utf-8", timeout=55)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_quick_file_fixes_opens_from_palette_and_every_nav_target_works(self):
        self.exercise("filefix")

    def test_inbox_opens_shield_and_survives_bad_messages(self):
        self.exercise("inbox")

    def test_failed_requests_show_readable_messages(self):
        self.exercise("errors")

    def test_polls_pause_while_capy_is_hidden(self):
        self.exercise("polls")

    def test_dictation_stops_when_leaving_or_hiding(self):
        self.exercise("mic")

    def test_setting_cards_speak_in_words(self):
        self.exercise("setting-cards")

    def test_retrying_a_window_question_keeps_the_window(self):
        self.exercise("window-retry")

    def test_branch_names_stay_put_when_switching(self):
        self.exercise("branches")

    def test_destination_names_match_everywhere(self):
        self.exercise("names")


if __name__ == "__main__":
    unittest.main()
