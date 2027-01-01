"""Settings disclosure and keyboard behavior in a fresh, offline browser profile."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import browser_fixture


BROWSER_TEST = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));

async function exercise(page) {
  const url = "http://127.0.0.1:43981/?view=prefs" + (cfg.case === "device" ? "&section=device-checks" : "");
  const errors = [], requests = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/*", route => {
    const req = route.request();
    if (req.url() === url && req.method() === "GET" && req.isNavigationRequest())
      return route.fulfill({contentType:"text/html", body:
        '<button class="brand-home">Home</button><button id="homeBtn">Home</button><main></main>'});
    requests.push(req.method() + " " + req.url());
    return route.abort();
  });
  await page.goto(url + (cfg.fragment || ""));
  await page.addStyleTag({content:cfg.css});
  await page.evaluate(({failRead, mac, rules, clear}) => {
    window.$ = selector => document.querySelector(selector);
    window.main = document.querySelector("main");
    // Shell helpers from ui.js and app.js, which this fixture doesn't load.
    window.capyDestinationName = id => ({home:"Ask Capy", timeline:"Screen history", files:"Files", create:"Image Creator",
      meetings:"Meeting notes", talk:"Voice conversation", settings:"Device settings"})[id] || "";
    window.capyOnScreen = () => !document.hidden;
    window.schedulePoll = (task, ms) => { const timer = setInterval(task, ms); return {stop: () => clearInterval(timer), now() {}}; };
    window.showActionError = (control, error, fallback) => control?.after(String(error?.message || fallback));
    window.reportError = (error, target, fallback) => { if (target) target.textContent = error?.message || fallback; };
    window.navRevision = 0;
    window.setNav = () => ++window.navRevision;
    window.showShieldSettings = () => { window.openedShield = true; };
    window.hostMessages = [];
    if (mac) {
      window.capyRuntimePlatform = "macos";
      window.chrome ??= {};
      const bridge = new EventTarget();
      window.chrome.webview = {platform:"macos", appBuild:{version:"0.1.5",build:"100065"},
        postMessage: message => {
          hostMessages.push(message);
          // The app registers the saved shortcuts again and says which ones another app holds.
          if (message === "reload-shortcuts") setTimeout(() => bridge.dispatchEvent(
            Object.assign(new Event("message"), {data:{type:"shortcuts-applied", failed:window.takenShortcuts || []}})));
          if (message.startsWith("login-item")) {
            const on = message === "login-item:on", blocked = on && !!window.loginBlocked;
            setTimeout(() => bridge.dispatchEvent(Object.assign(new Event("message"),
              {data:{type:"login-item", on:on && !blocked, blocked}})));
          }
        },
        addEventListener: (...args) => bridge.addEventListener(...args),
        removeEventListener: (...args) => bridge.removeEventListener(...args)};
    }
    window.icon = () => "";
    window.esc = s => String(s ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
    window.clears = [];
    window.unlocks = 0;
    window.requireUnlock = async () => { ++window.unlocks; };
    window.showShellDialog = dialog => dialog.showModal();
    window.deviceRequests = [];
    window.reads = [];
    window.writes = [];
    window.saves = [];
    window.layoutCalls = [];
    const macDefaults = {mac_hotkey:"option+space", mac_clipboard_hotkey:"ctrl+option+v",
      mac_minibar_hotkey:"ctrl+option+a", mac_captions_hotkey:"ctrl+option+l", mac_clicktodo_hotkey:"ctrl+option+q",
      mac_screenshot_hotkey:"ctrl+option+s", mac_scrollshot_hotkey:"ctrl+option+r"};
    window.macShortcuts = {platform:"macos", ...macDefaults, defaults:macDefaults, failed:[]};
    window.api = async (path, body) => {
      if (mac && path === "/api/hub/prefs") {
        if (body === undefined) { reads.push(path); return structuredClone(macShortcuts); }
        writes.push(body);
        Object.assign(macShortcuts, body);
        return structuredClone(macShortcuts);
      }
      if (clear && body !== undefined && ["/api/delete", "/api/history/delete_all", "/api/clips/clear"].includes(path)) {
        clears.push([path, body]);
        // The first erase of everything finds Capy locked: the page unlocks and tries once more.
        if (path === "/api/clips/clear" && !body.keep_pinned && clears.length === 3)
          throw Object.assign(Error("Capy Space is locked. Unlock it and try again."), {status:423});
        return {deleted:{"/api/delete":4, "/api/history/delete_all":1, "/api/clips/clear":12}[path]};
      }
      if (path === "/api/windows/layouts") {
        layoutCalls.push(body ?? null);
        return {on:true, window_layouts_autorestore:body?.window_layouts_autorestore ?? true, displays:["Dell"],
          message:body?.action === "restore" ? "Moved 5 windows." : undefined,
          layouts:[{id:"desk", name:"Desk", summary:"5 windows in 3 apps", saved:"2026-12-18T10:00:00Z", current:true}]};
      }
      if (path === "/api/hub/prefs" && body !== undefined) return {...body, failed:[]};
      if (path === "/api/prefs/all" && body !== undefined) {
        saves.push(body);
        if (window.failSave) { window.failSave = false; throw Error("fixture"); }
        return {...body, changed:Object.keys(body)};
      }
      if (body !== undefined) { writes.push(path); throw Error("Unexpected write: " + path); }
      if (path === "/api/hub/inbox") return [];
      reads.push(path);
      switch (path) {
        case "/api/hub/prefs": return {hub_hotkey:"copilot"};
        case "/api/prefs/all":
          if (failRead) { failRead = false; throw Error("Synthetic read failure"); }
          return {interval_seconds:5, idle_pause_seconds:60, retention_days:14,
            lock_minutes:0, lock_with_hello:true, exclude_processes:["fictionalneedle.exe"],
            ...(rules ? {app_history_rules:["Safari | 10 | 7"]} : {}),
            ...(mac ? {platform:"macos", auth_method:"Touch ID", hub_styles:["overlay","window"],
              voice_pack_available:false, review_model_available:false} : {})};
        case "/api/health": return {components:{fixture:"running"}, restarts:{},
          uptime:120, storage_mb:{fixture:2}, recent_problems:[]};
        case "/api/backup/status": return {folder:"fixture", backups:[]};
        case "/api/selfcheck": return {running:false};
        case "/api/power": return {engine:"llamacpp", mode:"windows", effective:"windows",
          presets:Object.fromEntries(["performance","balanced","efficiency","saver"]
            .map(mode => [mode, {label:mode}]))};
        case "/api/history/apps": return rules ? ["Safari", "Notes", 7] : [];
        case "/api/history/sites": return rules ? ["slack.com", "Safari"] : [];
        case "/api/privacy/summary": return {
          recording:[{id:"screen_history", label:"Screen history", on:true, detail:"Pictures and text of the screen every 5 seconds, kept for 14 days."},
            {id:"clipboard", label:"Clipboard history", on:false, detail:"Text you copy."}],
          excluded:{apps:["com.1password.1password"], titles:[], sites:["<b>mybank.com</b>"], private_windows:true, redact_secrets:false, locked:true},
          storage:{folder:"/Users/fixture/Library/Application Support/MyRecall", total:5 * 1024 ** 3, parts:[
            {id:"snapshots", label:"Screen snapshots", bytes:3 * 1024 ** 3}, {id:"models", label:"AI models", bytes:2 * 1024 ** 3},
            {id:"meetings", label:"Meeting notes", bytes:0}]},
          network:{shield:false, healthy:true, web_answers:true, model_update_checks:true, since:1766000000, limit:300,
            requests:[{host:"api.weather.gov", port:443, reason:"Shield was off", first:1766000100, last:1766000200, count:3}]}};
        default: throw Error("Unexpected read: " + path);
      }
    };
    window._fetch = async (path, options) => {
      if (path.startsWith("/api/device-checks/")) deviceRequests.push(path);
      if (options.method || path !== "/api/memory") throw Error(path);
      reads.push(path);
      return new Response(null, {status:423});
    };
  }, {failRead:cfg.failRead, mac:["mac", "privacy"].includes(cfg.case), rules:cfg.case === "rules", clear:cfg.case === "clear"});
  await page.addScriptTag({path:cfg.i18nScript});
  await page.addScriptTag({path:cfg.deviceScript});
  await page.evaluate(() => {
    window.mounts = 0;
    const mount = window.mountDeviceChecks;
    window.mountDeviceChecks = host => { ++window.mounts; mount(host); };
  });
  await page.addScriptTag({path:cfg.settingsScript});
  await page.addScriptTag({path:cfg.settingsScript.replace("settings.js", "shortcutfield.js")});
  // Fields record after a click, until they have one shortcut.
  const record = async (field, keys) => { await field.click(); await field.press(keys); };
  for (const script of cfg.scripts) await page.addScriptTag({path:script});
  const get = id => page.locator("#" + id);
  const toggle = (id, key = "Enter") => get("prefs-" + id).locator(":scope > summary").press(key);
  const select = id => page.locator('[data-section="prefs-' + id + '"]').press("Enter");
  const reads = () => page.evaluate(() => window.reads);
  const saves = () => page.evaluate(() => window.saves);
  await get("prefShield").waitFor();
  if (cfg.case === "mac") {
    assert.equal(await get("prefAppVersion").innerText(), "Version 0.1.5 · Build 100065");
    await select("answers");
    const personality = get("pref-capy_personality");
    assert.equal(await personality.inputValue(), "partner");
    assert.match(await get("capyPersonalityHint").innerText(), /Calm and direct/);
    await personality.selectOption("companion");
    assert.match(await get("capyPersonalityHint").innerText(), /dry humor/);
    await personality.selectOption("operator");
    assert.match(await get("capyPersonalityHint").innerText(), /Brief/);
    await get("pmsg2").getByText("Saved.").waitFor();
    assert.deepEqual(await saves(), [{capy_personality:"companion"}, {capy_personality:"operator"}]);
    await select("privacy");
    await get("prefUpdates").press("Enter");
    await select("appearance");
    await page.getByRole("button", {name:"Check shortcuts…"}).press("Enter");
    assert.deepEqual(await page.evaluate(() => hostMessages), ["login-item", "check-for-updates", "check-shortcuts"]);
    assert.equal((await reads()).includes("/api/hub/prefs"), true);
    // The shortcut editor records keys in the Mac's own spelling, refuses a clash and plain keys, and turns a
    // shortcut off with Delete (except the one that opens Capy).
    const open = page.getByRole("textbox", {name:"Open Capy Space", exact:true});
    const clipboard = page.getByRole("textbox", {name:"Clipboard picker", exact:true});
    const status = get("macShortcutStatus");
    assert.equal(await open.inputValue(), "⌥Space");
    await record(open, "k");
    await status.getByText("Use ⌘, ⌃ or ⌥ with a letter, number, F-key or Space.").waitFor();
    await open.press("Control+Alt+v");
    assert.equal(await open.inputValue(), "⌃⌥V");
    assert.equal(await open.getAttribute("aria-invalid"), "true");
    assert.deepEqual(await page.evaluate(() => writes), []);  // two shortcuts share the keys, so nothing is saved
    await page.evaluate(() => { window.takenShortcuts = ["mac_hotkey"]; });
    await record(open, "Meta+Shift+k");
    assert.equal(await open.inputValue(), "⇧⌘K");
    await status.getByText("Another app already uses the keys for Open Capy Space. Pick different keys.").waitFor();
    await record(open, "Delete");
    await status.getByText("Capy always needs a shortcut to open it.").waitFor();
    await record(clipboard, "Backspace");
    assert.equal(await clipboard.inputValue(), "Off");
    await page.waitForFunction(() => writes.length === 2);
    assert.deepEqual(await page.evaluate(() => writes), [{mac_hotkey:"shift+cmd+k"}, {mac_clipboard_hotkey:"off"}]);
    await page.waitForFunction(() => hostMessages.at(-1) === "reload-shortcuts");
    await page.evaluate(() => { window.takenShortcuts = []; });
    await page.getByRole("button", {name:"Restore the default Open Capy Space shortcut"}).press("Enter");
    assert.equal(await open.inputValue(), "⌥Space");
    await status.getByText("Shortcuts saved.").waitFor();
    // The field has the focus after Default, and records nothing until it's asked to: by a click, Return or Space.
    assert.ok(await open.evaluate(el => el === document.activeElement));
    await page.keyboard.press("Meta+f");
    assert.equal(await open.inputValue(), "⌥Space");
    assert.equal(await page.evaluate(() => writes.length), 3);
    await page.keyboard.press("Enter");
    await status.getByText("Press the new keys. Esc stops.").waitFor();
    await page.keyboard.press("Escape");
    await page.keyboard.press("Meta+Shift+j");
    assert.equal(await page.evaluate(() => writes.length), 3);
    for (const words of ["quick ask", "mini bar", "permissions"]) {
      await get("prefSearch").fill(words);
      await get("prefResults").getByRole("button", {name:words === "permissions" ? /Permissions checkup/ : /Quick Ask/}).first().waitFor();
    }
    await get("prefSearch").fill("");
    for (const id of ["prefs-power", "pref-voice_name", "psave", "snapLayoutsBox"])
      assert.equal(await get(id).count(), 0, id);
    assert.doesNotMatch(await get("preferences").textContent(), /Copilot key|Windows Hello|Kokoro|Gemma|Inkling/);
    assert.deepEqual(errors, []);
    return;
  }
  if (cfg.case === "device") {
    await get("deviceChecks").getByRole("heading", {name:"Capy microphone check"}).waitFor();
    assert.ok(await get("prefs-advanced").isVisible());
    assert.ok(await get("prefs-devicechecks").evaluate(el => el.open));
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Capy microphone check");
    assert.equal(await page.evaluate(() => document.activeElement.tabIndex), 0);
    await page.keyboard.press("Tab");
    assert.equal(await page.evaluate(() => document.activeElement.dataset.check), "microphone");
    await toggle("devicechecks"); await toggle("devicechecks");
    assert.equal(await page.evaluate(() => mounts), 1);
    await page.setViewportSize({width:320,height:440});
    await page.evaluate(() => showPrefs());
    await page.waitForFunction(() => document.activeElement.textContent === "Capy microphone check");
    assert.ok(await page.evaluate(() => {
      const rect = document.activeElement.getBoundingClientRect();
      return rect.top >= 0 && rect.bottom <= innerHeight;
    }));
    assert.equal(await page.evaluate(() => mounts), 2);
    assert.deepEqual(await reads(), ["/api/prefs/all","/api/hub/prefs","/api/prefs/all","/api/hub/prefs"]);
  } else if (cfg.case === "shortcuts") {
    await select("appearance");
    // Saved window layouts load only when opened.
    assert.deepEqual(await page.evaluate(() => layoutCalls), []);
    await page.locator("#snapLayoutsBox > summary").press("Enter");
    await page.getByRole("button", {name:"Restore Desk"}).press("Enter");
    await get("snapStatus").getByText("Moved 5 windows.").waitFor();
    await page.locator('[data-snap-opt="window_layouts_autorestore"]').uncheck();
    await get("snapStatus").getByText("Saved.").waitFor();
    assert.deepEqual(await page.evaluate(() => layoutCalls),
      [null, {action:"restore", id:"desk"}, {action:"options", window_layouts_autorestore:false}]);
    const key = get("prefShortcutKey"), status = get("pmsg");
    await page.evaluate(() => {
      const old = api;
      window.syntheticAttempts = [];
      api = (path, body) => {
        if (path !== "/api/hub/prefs" || body === undefined) return old(path, body);
        syntheticAttempts.push(body);
        return new Promise((r,j) => { window.saveKey = () => r({...body,failed:[]}); window.failKey = () => j(Error("fixture")); });
      };
    });
    await record(key, "Control+Space");
    await status.getByText("Saving shortcuts…").waitFor();
    // Keys pressed while the first save runs are saved after it. A save that fails shows the keys that still work.
    await record(key, "Control+F7");
    await page.evaluate(() => saveKey());
    await page.waitForFunction(() => syntheticAttempts.length === 2);
    await page.evaluate(() => failKey());
    await status.getByText("Couldn’t save shortcuts. Try again.").waitFor();
    assert.equal(await key.inputValue(), "Ctrl+Space");
    await record(key, "Control+F7"); await page.evaluate(() => saveKey());
    await status.getByText("Shortcuts saved.").waitFor();
    assert.deepEqual(await page.evaluate(() => syntheticAttempts), [
      {hub_hotkey:"ctrl+space"}, {hub_hotkey:"ctrl+f7"}, {hub_hotkey:"ctrl+f7"}
    ]);
  } else if (cfg.case === "search") {
    const search = get("prefSearch");
    await search.fill("test microphone");
    await get("prefResults").getByRole("button", {name:/Device checks/}).waitFor();
    assert.equal(await page.evaluate(() => mounts), 0);
    await search.press("ArrowDown"); await page.keyboard.press("Enter");
    await get("deviceChecks").getByRole("heading", {name:"Capy microphone check"}).waitFor();
    assert.ok(await get("prefs-advanced").isVisible());
    await search.fill("fictionalneedle");
    await get("prefResults").getByText("0 matches").waitFor();
    await search.press("Escape");
    assert.equal(await search.inputValue(), "");
    assert.ok(await get("prefs-advanced").isVisible());
    await search.fill("excluded apps");
    await search.press("Enter");
    const ex = get("pref-exclude_processes");
    assert.ok(await ex.evaluate(el => el === document.activeElement));
    await ex.fill("changed-fixture.exe");
    await search.fill("folders to index");
    await search.press("Enter");
    assert.ok(await get("pref-files_roots").evaluate(el => el === document.activeElement));
    await search.fill("screen history retention"); await search.press("Enter");
    const days = get("pref-retention_days");
    assert.ok(await days.evaluate(el => el === document.activeElement));
    await days.fill("28"); await days.press("Enter");
    await get("pmsg2").getByText("Saved.").waitFor();
    assert.deepEqual(await saves(), [{exclude_processes:["changed-fixture.exe"]}, {retention_days:28}]);
    // A shorter time deletes history, so it waits for a yes. Leaving the page and coming back keeps the question.
    await days.fill("7"); await days.press("Enter");
    await get("pmsg2").getByText("Keep history for 7 days? Older snapshots and unpinned clips will be deleted.").waitFor();
    await page.evaluate(() => { main.innerHTML = ""; return showPrefs(); });
    await get("pmsg2").getByText(/^Keep history for 7 days/).waitFor();
    assert.equal(await days.inputValue(), "7");
    await get("prefDiscard").press("Space");
    assert.equal(await days.inputValue(), "14");
    assert.equal(await get("prefDiscard").isVisible(), false);
    assert.equal((await saves()).length, 2);
    // A save that fails keeps the edit and offers to try again.
    await page.evaluate(() => { window.failSave = true; });
    await days.fill("30"); await days.press("Enter");
    await get("pmsg2").getByText("Couldn’t save this change.").waitFor();
    await get("psave2").press("Enter");
    await get("pmsg2").getByText("Saved.").waitFor();
    await days.fill("9"); await days.press("Enter");
    await page.getByRole("button", {name:"Delete older items"}).press("Enter");
    await get("pmsg2").getByText("Saved.").waitFor();
    assert.deepEqual((await saves()).slice(2), [{retention_days:30}, {retention_days:30}, {retention_days:9}]);
  } else if (cfg.case === "responsive") {
    for (const [width, zoom] of [[1280,1],[820,1],[390,1],[320,1],[640,2]]) {
      await page.setViewportSize({width,height:800});
      await page.evaluate(z => document.documentElement.style.zoom = z, zoom);
      const picker = get("prefSectionSelect");
      const narrow = await picker.isVisible();
      if (width / zoom <= 390) assert.ok(narrow, "native section chooser at mobile width");
      if (width === 1280) assert.equal(narrow,false);
      for (const id of ["voice","privacy","appearance","answers","features","advanced"]) {
        if (narrow) await picker.selectOption("prefs-"+id);
        else await select(id);
        assert.ok(await get("prefs-"+id).isVisible());
        const overflow = await get("preferences").evaluate(el => {
          const rect = el.getBoundingClientRect();
          const visible = [...el.querySelectorAll("input:not([type=hidden]),select,textarea,button,summary")].filter(n => n.checkVisibility());
          return Math.max(el.scrollWidth-el.clientWidth, ...visible.map(n => {
            const r = n.getBoundingClientRect(); return Math.max(rect.left-r.left,r.right-rect.right);
          }));
        });
        assert.ok(overflow <= 2, JSON.stringify({width,zoom,id,overflow}));
      }
    }
    assert.deepEqual(await reads(), ["/api/prefs/all","/api/hub/prefs"]);
  } else if (cfg.failRead) {
    await get("prefsRetry").waitFor();
    await get("prefShield").press("Enter");
    assert.ok(await page.evaluate(() => window.openedShield));
    await get("prefsRetry").press("Enter");
    await get("prefs-privacy").waitFor();
    assert.ok(await get("prefs-privacy").isVisible());
    assert.deepEqual(await reads(), ["/api/prefs/all","/api/prefs/all","/api/hub/prefs"]);
  } else if (cfg.case === "clear") {
    // Clear history sits in plain view in Privacy & recording, with screen and clipboard side by side.
    const status = get("clearHistoryStatus"), dialog = get("clearHistoryDialog"), go = get("clearHistoryGo");
    const clears = () => page.evaluate(() => window.clears);
    assert.ok(await page.getByLabel("Clear screen history").isVisible());
    assert.ok(await page.getByLabel("Clear clipboard history").isVisible());
    // A time range asks once, then deletes. Cancel deletes nothing and returns focus.
    await page.getByLabel("Clear screen history").selectOption("60");
    await get("clearScreen").press("Enter");
    assert.equal(await get("clearHistoryTitle").innerText(), "Clear the last hour of screen history?");
    assert.equal(await get("clearHistoryTyped").isVisible(), false);
    await get("clearHistoryCancel").press("Enter");
    assert.equal(await dialog.isVisible(), false);
    assert.equal(await page.evaluate(() => document.activeElement.id), "clearScreen");
    assert.deepEqual(await clears(), []);
    // A delayed close notification must not move focus back to the old button.
    await get("clearClips").focus();
    await dialog.evaluate(d => d.dispatchEvent(new Event("close")));
    assert.equal(await page.evaluate(() => document.activeElement.id), "clearClips");
    await get("clearScreen").press("Enter");
    await go.press("Enter");
    await page.getByText("Deleted 4 snapshots.").waitFor();
    // Everything needs DELETE typed first.
    await page.getByLabel("Clear screen history").selectOption("all");
    await get("clearScreen").press("Enter");
    assert.equal(await get("clearHistoryTitle").innerText(), "Delete all screen history?");
    assert.ok(await go.isDisabled());
    await get("clearHistoryTyped").locator("input").fill("delete");
    assert.ok(await go.isDisabled());
    await get("clearHistoryTyped").locator("input").fill("DELETE");
    if (cfg.shot) {
      await page.setViewportSize({width:1100, height:900});
      await page.screenshot({path:cfg.shot + "-confirm-light.png"});
    }
    await go.press("Enter");
    await page.getByText("Deleted 1 snapshot.").waitFor();
    // Clipboard: unpinned keeps pins; all clips unlocks Capy when it's locked, then deletes.
    await page.getByLabel("Clear clipboard history").selectOption("all");
    await get("clearClips").press("Enter");
    assert.equal(await get("clearHistoryTitle").innerText(), "Delete all clips, including pins?");
    await get("clearHistoryTyped").locator("input").fill("DELETE");
    await go.press("Enter");
    await page.getByText("Deleted 12 clips.").waitFor();
    assert.equal(await page.evaluate(() => window.unlocks), 1);
    await page.getByLabel("Clear clipboard history").selectOption("unpinned");
    await get("clearClips").press("Enter");
    assert.equal(await get("clearHistoryTyped").isVisible(), false);
    await go.press("Enter");
    await status.getByText("Deleted 12 clips.").waitFor();
    assert.deepEqual(await clears(), [["/api/delete", {minutes:60}], ["/api/history/delete_all", {confirm:"DELETE"}],
      ["/api/clips/clear", {confirm:"DELETE"}], ["/api/clips/clear", {confirm:"DELETE"}],
      ["/api/clips/clear", {confirm:"DELETE", keep_pinned:true}]]);
    // Settings search finds both.
    await get("prefSearch").fill("clear clipboard");
    assert.ok(await page.locator("#prefResults").getByText("Clear clipboard history").first().isVisible());
    if (cfg.shot) {
      await get("prefSearch").fill("");
      await get("prefClearSearch").click().catch(() => {});
      await page.evaluate(() => document.querySelector("#prefs-delete").scrollIntoView({block:"center"}));
      await get("prefs-delete").screenshot({path:cfg.shot + "-light.png"});
      await page.emulateMedia({colorScheme:"dark"});
      await page.evaluate(() => document.documentElement.style.colorScheme = "dark");
      await get("prefs-delete").screenshot({path:cfg.shot + "-dark.png"});
    }
  } else if (cfg.case === "privacy") {
    // The dashboard loads only when opened, shows settings and sizes (never content), and escapes what it shows.
    assert.equal((await reads()).includes("/api/privacy/summary"), false);
    await toggle("dashboard");
    const dash = get("privacyDash");
    await dash.getByText("api.weather.gov").waitFor();
    assert.ok(await dash.getByText("Pictures and text of the screen every 5 seconds, kept for 14 days.").isVisible());
    assert.ok(await dash.getByText("<b>mybank.com</b>", {exact:true}).isVisible());
    assert.ok(await dash.getByText("3.0 GB", {exact:true}).isVisible());
    assert.equal(await dash.getByText("Meeting notes").count(), 0);  // empty parts are left out
    assert.match(await dash.textContent(), /Capy Shield is off/);
    if (cfg.shot) {
      await page.setViewportSize({width:1100, height:1400});
      await get("prefs-dashboard").screenshot({path:cfg.shot + "-light.png"});
      await page.emulateMedia({colorScheme:"dark"});
      await page.evaluate(() => document.documentElement.style.colorScheme = "dark");
      await get("prefs-dashboard").screenshot({path:cfg.shot + "-dark.png"});
    }
    await get("privacyEditExclusions").press("Enter");
    assert.ok(await get("prefs-exclusions").evaluate(el => el.open));
    await get("prefPermissions").press("Enter");
    await select("advanced");
    await toggle("support");
    await get("prefReportProblem").press("Enter");
    await get("prefRemoveCapy").press("Enter");
    assert.deepEqual(await page.evaluate(() => hostMessages), ["login-item", "permissions-checkup", "report-problem", "remove-capy"]);
    // Open at login follows what the app says, and changes nothing else.
    await select("features");
    const login = get("prefLoginItem");
    assert.equal(await login.isChecked(), false);
    await login.check();
    await page.waitForFunction(() => hostMessages.at(-1) === "login-item:on");
    await page.evaluate(() => { window.loginBlocked = true; });
    await login.uncheck(); await login.click();
    await page.waitForFunction(() => document.querySelector("#help-loginItem").textContent.includes("Login Items"));
    assert.equal(await login.isChecked(), false);
    assert.deepEqual((await reads()).filter(path => path === "/api/privacy/summary"), ["/api/privacy/summary"]);
  } else if (cfg.fragment) {
    await get("prefsHealth").getByText("fixture", {exact:true}).waitFor();
    assert.deepEqual(await reads(), ["/api/prefs/all","/api/hub/prefs","/api/health"]);
    assert.ok(await get("prefs-advanced").isVisible());
    assert.equal(await page.locator("details[open]").count(), 1);
    await toggle("health"); await toggle("health");
    await toggle("selfcheck"); await get("scrun").waitFor();
    assert.deepEqual(await reads(), ["/api/prefs/all","/api/hub/prefs","/api/health",
      "/api/selfcheck","/api/prefs/all"]);
    await select("answers"); await toggle("memory"); await get("memunlock").waitFor();
    await select("privacy"); await toggle("backup"); await get("bkgo").waitFor();
    await select("features"); await toggle("power"); await get("pwapply").waitFor();
    assert.deepEqual((await reads()).slice(5), ["/api/memory",
      "/api/backup/status","/api/power"]);
  } else {
    const groups = page.locator("#prefSections > button");
    assert.deepEqual(await groups.allTextContents(), ["Privacy & recording", "Toolbox", "Appearance & shortcuts",
      "Answers & memory", "Voice & meetings", "Features & power", "Advanced & diagnostics"]);
    assert.ok(await get("prefs-privacy").isVisible());
    assert.ok(await get("helloDuration").isVisible());
    assert.equal(await get("psave2").isVisible(), false);
    await get("prefShield").press("Enter");
    assert.ok(await page.evaluate(() => window.openedShield));
    await page.locator('[data-section="prefs-privacy"]').press("Space");
    assert.equal(await page.getByLabel("Keep screen history for").inputValue(), "14");
    assert.equal(await get("pdel").isVisible(), false);
    await page.getByLabel("Keep screen history for").fill("21");
    await get("helloDuration").selectOption("timed");
    await get("helloMinutes").fill("");
    await select("appearance");
    assert.equal(await page.locator(".pref-group:visible").count(), 1);
    assert.equal(await get("helloMinutes").isVisible(), false);
    const shortcuts = page.locator("input[data-key]");
    await record(shortcuts.first(), "Control+Space");
    assert.equal(await shortcuts.first().inputValue(), "Ctrl+Space");
    await shortcuts.first().press("Tab");
    assert.ok(await shortcuts.nth(1).evaluate(el => el === document.activeElement));
    await shortcuts.nth(1).press("Shift+Tab");
    assert.ok(await shortcuts.first().evaluate(el => el === document.activeElement));
    // A value that can't be saved says why, and Try again reopens its section.
    assert.ok(await get("pmsg2").isVisible());
    assert.deepEqual(await saves(), [{lock_minutes:15}, {retention_days:21}]);
    await get("psave2").press("Enter");
    assert.ok(await get("helloMinutes").evaluate(el => el === document.activeElement && !el.validity.valid));
    assert.equal(await page.getByLabel("Keep screen history for").inputValue(), "21");
    await toggle("exclusions");
    await page.setViewportSize({width:360, height:720});
    assert.ok(await get("preferences").evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    assert.deepEqual(await reads(), ["/api/prefs/all","/api/hub/prefs"]);
  }
  if (cfg.case === "rules") {
    // Per-app rules are rows under Screen history; the saved value keeps the "Name | seconds | days" form.
    await select("privacy");
    const rows = page.locator(".app-rule"), store = get("pref-app-history");
    assert.equal(await rows.count(), 1);
    assert.ok(await page.locator(".app-rules-pref").isVisible());
    assert.equal(await page.getByLabel("App name", {exact:true}).inputValue(), "Safari");
    await page.getByRole("button", {name:"Add app or website", exact:true}).press("Enter");
    assert.equal(await rows.count(), 2);
    assert.ok(await rows.nth(1).locator('[data-rule="app"]').evaluate(el => el === document.activeElement));
    // A new rule only sets how long to keep; the check interval is left blank for the usual one.
    assert.equal(await rows.nth(1).locator('[data-rule="seconds"]').inputValue(), "");
    assert.equal(await rows.nth(1).locator('[data-rule="seconds"]').getAttribute("placeholder"), "5");
    assert.equal(await rows.nth(1).locator('[data-rule="days"]').inputValue(), "14");
    await page.waitForFunction(() => [...document.querySelectorAll("#app-rules-apps option")].map(o => o.value).join() === "Safari,Notes,slack.com");
    // A blank name leaves the row out of the value and marks the rule as unfinished until it's filled in.
    await rows.nth(1).locator('[data-rule="days"]').fill("3");
    assert.equal(await store.evaluate(el => el.validity.valid), false);
    await rows.nth(1).locator('[data-rule="app"]').fill("No|tes");
    assert.equal(await store.inputValue(), "Safari | 10 | 7\nNo tes | | 3");
    assert.equal(await store.evaluate(el => el.validity.valid), true);
    await rows.nth(1).locator('[data-rule="seconds"]').fill("5");
    assert.equal(await store.inputValue(), "Safari | 10 | 7\nNo tes | 5 | 3");
    assert.ok(await page.locator(".app-rules-pref").evaluate(el => el.classList.contains("pref-edited")));
    await page.getByRole("button", {name:"Remove rule for Safari"}).press("Enter");
    assert.equal(await rows.count(), 1);
    assert.ok(await rows.first().locator('[data-rule="app"]').evaluate(el => el === document.activeElement));
    assert.equal(await store.inputValue(), "No tes | 5 | 3");
    // Without its rule, Safari goes from 7 days to the usual 14, but No tes drops to 3, so Capy asks first.
    await get("pmsg2").getByText(/^Keep history from some apps for less time/).waitFor();
    await get("prefDiscard").press("Enter");
    assert.equal(await rows.count(), 1);
    assert.equal(await page.getByLabel("App name", {exact:true}).inputValue(), "Safari");
    assert.ok((await reads()).includes("/api/history/apps"));
  }
  assert.deepEqual(await page.evaluate(() => writes), []);
  assert.deepEqual(await page.evaluate(() => deviceRequests), []);
  assert.deepEqual(requests, []);
  assert.deepEqual(errors, []);
}
(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser, headless:true, args:[
    "--disable-background-networking","--disable-component-update","--disable-sync",
    "--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const page = await browser.newPage({offline:true, serviceWorkers:"block"});
    page.setDefaultTimeout(4000);
    await exercise(page);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


class PreferencesBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = browser_fixture.BrowserFixture
        cls.runtime.setUpClass()

    def exercise(self, fragment="", fail_read=False, case="", shot=""):
        hub = ("workspace-tools.js", "markdown.js", "hub.js", "hub-voice.js", "hub-conversation.js", "hub-web.js", "hub-routing.js")
        config = dict(self.runtime.config, scripts=[str(browser_fixture.WEB / name) for name in hub], settingsScript=str(browser_fixture.WEB / "settings.js"), i18nScript=str(browser_fixture.WEB / "i18n.js"),
                      fragment=fragment, failRead=fail_read, case=case, shot=shot,
                      deviceScript=str(browser_fixture.WEB / "devicechecks.js"),
                      css=self.runtime.config["css"] + "\n" + (browser_fixture.WEB / "liquid.css").read_text(encoding="utf-8")
                      + "\n" + (browser_fixture.WEB / "settings-workspace.css").read_text(encoding="utf-8"))
        # Read from a file, because Windows refuses a command line as long as this script. Still with -e, so Node finds
        # Playwright from the working folder.
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "preferences.cjs"
            script.write_text(BROWSER_TEST, encoding="utf-8")
            result = subprocess.run([self.runtime.node, "-e", "eval(require('fs').readFileSync(process.argv[1], 'utf8'))", str(script)], env=self.runtime.env,
                                    input=json.dumps(config), text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_section_navigation_keyboard_and_staged_changes(self):
        self.exercise()

    def test_deep_link_and_on_demand_private_and_diagnostic_reads(self):
        self.exercise("#prefs-health")

    def test_shield_and_retry_available_after_preferences_read_fails(self):
        self.exercise(fail_read=True)

    def test_direct_device_checks_mounts_once_and_focuses_without_starting(self):
        self.exercise(case="device")

    def test_setting_search_targets_real_controls_and_preserves_drafts(self):
        self.exercise(case="search")

    def test_workspace_sections_reflow_at_desktop_mobile_and_zoom(self):
        self.exercise(case="responsive")

    def test_clear_screen_and_clipboard_history(self):
        self.exercise(case="clear", shot=os.environ.get("CAPY_CLEAR_HISTORY_SHOT", ""))

    def test_shortcut_save_feedback_and_later_draft(self):
        self.exercise(case="shortcuts")

    def test_per_app_rules_edit_as_rows(self):
        self.exercise(case="rules")

    def test_macos_settings_expose_updates_and_device_shortcuts(self):
        self.exercise(case="mac")

    def test_privacy_dashboard_and_mac_support_actions(self):
        self.exercise(case="privacy", shot=os.environ.get("CAPY_PRIVACY_SHOT", ""))
