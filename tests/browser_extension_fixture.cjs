// Runs the browser extension's own code (browser-extension/capy.js and background.js) with a stand-in for the
// browser's extension API, against the Capy test server given on stdin: {port, key, extension}.
"use strict";
const fs = require("fs"), path = require("path"), vm = require("vm"), assert = require("assert/strict");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));

function browser() {
  const listeners = {}, badges = [], stored = {port: cfg.port, key: cfg.key};
  const on = name => ({addListener: fn => { listeners[name] = fn; }});
  const page = {document: {title: "Bridge news", body: {innerText: "Bridge news\n\n\n   It opens on 4 May.  "}},
                location: {href: "https://example.org/bridge"}, getSelection: () => ""};
  const tabs = {7: {id: 7, url: "https://example.org/bridge", title: "Bridge news", incognito: false},
                8: {id: 8, url: "chrome://settings/", title: "Settings", incognito: false},
                9: {id: 9, url: "https://example.org/", title: "Private", incognito: true}};
  const chrome = {
    runtime: {id: "fixture", onInstalled: on("installed"), onStartup: on("startup"), onMessage: on("message"),
              openOptionsPage: () => badges.push("options")},
    contextMenus: {removeAll: done => done(), create: () => {}, onClicked: on("menu")},
    action: {setBadgeText: async b => badges.push(b.text), setBadgeBackgroundColor: async () => {}, setTitle: async () => {}},
    storage: {local: {get: async defaults => ({...defaults, ...stored}), set: async values => Object.assign(stored, values)}},
    tabs: {get: async id => tabs[id]},
    scripting: {executeScript: async ({target, func, args}) => {
      assert.equal(target.tabId, 7);
      // Run the injected function as the page would: its own globals, nothing from the extension.
      const sandbox = vm.createContext({...page, window: page, String});
      return [{result: vm.runInContext("(" + func.toString() + ")", sandbox)(...args)}];
    }},
  };
  return {chrome, listeners, badges, stored};
}

(async () => {
  const b = browser();
  const context = vm.createContext({chrome: b.chrome, fetch, AbortController, setTimeout, clearTimeout, URL, console,
                                    importScripts: file => vm.runInContext(fs.readFileSync(path.join(cfg.extension, file), "utf8"), context)});
  vm.runInContext(fs.readFileSync(path.join(cfg.extension, "background.js"), "utf8"), context);
  const ask = (tabId, question) => new Promise(resolve => {
    assert.equal(b.listeners.message({type: "capy-ask", tabId, question}, {id: "fixture"}, resolve), true);
  });
  assert.equal(b.listeners.message({type: "capy-ask", tabId: 7}, {id: "someone-else"}, () => {}), false);

  const browserPage = await ask(8, "");
  assert.equal(browserPage.ok, false);
  assert.match(browserPage.error, /web pages only/);
  const privateWindow = await ask(9, "");
  assert.match(privateWindow.error, /private windows/);

  const sent = await ask(7, "  What is the opening date?  ");
  assert.equal(sent.ok, true, JSON.stringify(sent));
  assert.equal(sent.data.title, "Bridge news");

  b.stored.key = "capy-browser-" + "x".repeat(40);  // replaced in Capy: the extension asks for a new key
  const stale = await ask(7, "");
  assert.equal(stale.needsKey, true);
  assert.deepEqual(b.badges.slice(-2), ["!", "options"]);

  b.stored.port = 1;  // an impossible port falls back to Capy's default, which isn't running here
  assert.equal(vm.runInContext("capyValidPort(1)", context), false);
  await assert.rejects(vm.runInContext("capySaveSettings({port: 80, key: 'capy-browser-abcdefghijklmnopqrstuv'})", context), /1024/);
  await assert.rejects(vm.runInContext("capySaveSettings({port: 18200, key: 'not-a-key'})", context), /capy-browser-/);
})().catch(error => { console.error(error); process.exitCode = 1; });
