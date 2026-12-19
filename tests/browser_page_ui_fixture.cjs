// The hub's side of the browser extension: a page arrives in the hub inbox, Capy shows "Ask about this page" and asks
// the popup's question about it. Every /api call is answered here. stdin: {origin, browser}.
"use strict";
const {chromium} = require("playwright"), fs = require("fs"), assert = require("assert/strict");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));
const ID = "0123456789abcdef0123456789abcdef";

(async () => {
  const browser = await chromium.launch({executablePath: cfg.browser, headless: true, args: ["--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]});
  try {
    const context = await browser.newContext({serviceWorkers: "block"});
    const page = await context.newPage(), asks = [], discards = [], errors = [];
    page.setDefaultTimeout(8000);
    page.on("pageerror", error => errors.push(String(error)));
    let delivered = false;
    await context.route("**/*", async route => {
      const request = route.request(), url = new URL(request.url()), path = url.pathname;
      if (url.origin !== cfg.origin) return route.abort();
      if (!path.startsWith("/api/")) return route.continue();
      if (path === "/api/hub/inbox") {
        const messages = delivered ? [] : [{nav: "page", question: "What is the opening date?", t: Date.now() / 1000,
          page: {id: ID, label: "Bridge news · example.org", url: "https://example.org/bridge",
                 preview: "Bridge news. It opens on 4 May.", selection: false}}];
        delivered = true;
        return route.fulfill({json: messages});
      }
      if (path === "/api/attachments/ask") {
        asks.push(request.postDataJSON());
        return route.fulfill({json: {answer: "It opens on 4 May.", excerpt: false}});
      }
      if (path === "/api/attachments/discard-page") {
        discards.push(request.postDataJSON());
        return route.fulfill({json: {ok: true}});
      }
      const mock = {"/api/lock/status": {locked: false}, "/api/status": {frames: 0, power: {}, lock: {locked: false},
        shield: {healthy: true, enabled: true}}, "/api/hub/recent": [], "/api/hub/prefs": {}};
      return route.fulfill({json: Object.hasOwn(mock, path) ? mock[path] : {}});
    });
    await page.goto(cfg.origin + "/?t=fixture&view=home");
    await page.getByRole("heading", {name: "Ask about this page"}).waitFor();
    await page.getByText("https://example.org/bridge", {exact: true}).waitFor();
    await page.locator("#localItemChip").getByText("Web page · Bridge news · example.org").waitFor();
    await page.locator("#localItemReply").getByText("It opens on 4 May.", {exact: true}).waitFor();
    assert.deepEqual(asks, [{question: "What is the opening date?", attachment: {kind: "page", id: ID}}]);
    assert.equal(await page.locator("#hubq").getAttribute("placeholder"), "Ask about this page…");
    await page.locator("#localItemChip button").click();
    await page.waitForFunction(() => !document.querySelector("#localItemChip"));
    assert.deepEqual(discards, [{id: ID}]);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
