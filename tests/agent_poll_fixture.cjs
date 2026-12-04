// Headless local Edge. Observe the real Agent form and its painted DOM on two successive frames.
const fs = require("node:fs");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));

async function measure(page) {
  return page.evaluate(async ({ task, card, receipt }) => {
    const nextFrame = () => new Promise(requestAnimationFrame);
    function visible(el) {
      if (!el || !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
      const box = el.getBoundingClientRect();
      return box.width > 0 && box.height > 0 &&
        el.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
    }
    const stable = async (matches) => {
      const deadline = performance.now() + 6000;
      let previous = false;
      while (performance.now() < deadline) {
        await nextFrame();
        const seen = matches();
        if (seen && previous) return performance.now();
        previous = seen;
      }
      throw Error("Missing visible stage: " + document.querySelector("#agsteps")?.innerText);
    };
    await nextFrame();
    document.querySelector("#agq").value = task;
    const start = performance.now();
    document.querySelector("#agform button[type=submit]").click();
    const shown = await stable(() => {
      const label = document.querySelector("#agsteps .mrec b");
      return label?.textContent === card && visible(label) && visible(document.querySelector("#agyes"));
    });
    const click = performance.now();
    document.querySelector("#agyes").click();
    const done = await stable(() => {
      const tail = document.querySelector("#agsteps [role=status]");
      return tail?.textContent === receipt && visible(tail) && document.querySelector("#agstop").hidden;
    });
    return { approval_ms: Math.round(shown - start), receipt_after_click_ms: Math.round(done - click),
      total_ms: Math.round(done - start) };
  }, cfg);
}

async function races(page) {
  await page.evaluate(async () => {
    const check = (ok, message) => { if (!ok) throw Error(message); };
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    const until = async fn => {
      const deadline = performance.now() + 2500;
      while (!fn()) {
        if (performance.now() > deadline) throw Error("Timed out observing agent poll");
        await wait(5);
      }
    };
    const waiting = id => ({ state: "waiting", run_id: id, steps: [{ tool: "move_file", args: {} }],
      pending: { kind: "approve", describe: id, id: id + ":1" } });
    const oldApi = window.api;
    const posts = [], reads = [];
    let state = waiting("A"), hold, release;
    function deferred() { return new Promise(resolve => { release = resolve; }); }
    window.api = async (path, body) => {
      if (!path.startsWith("/api/agent/")) return oldApi(path, body);
      if (path.endsWith("/status")) {
        reads.push(performance.now());
        if (hold === "read") { hold = null; return deferred(); }
      } else {
        posts.push({ path, ...body });
        if (hold === "decide" && path.endsWith("/decide")) { hold = null; return deferred(); }
      }
      return structuredClone(state);
    };
    const button = id => document.getElementById(id);
    const card = () => button("agsteps").querySelector(".mrec b")?.textContent;
    try {
      await showAgent();
      const staleApprove = button("agyes");
      hold = "read";
      await wait(250);
      check(reads.length === 1, "Fast polling continued on a waiting card");
      await until(() => release);
      const finishOldRead = release;
      state = waiting("B");
      button("agq").value = "synthetic new task";
      button("agform").requestSubmit();
      await until(() => card() === "B");
      finishOldRead(waiting("A"));
      await wait(10);
      staleApprove.click();
      check(card() === "B" && posts.length === 1, "Stale status or detached approval changed the new run");

      hold = "decide";
      release = undefined;
      button("agyes").click();
      button("agyes").click();
      await until(() => release);
      check(posts.length === 2 && posts[1].run_id === "B" && posts[1].decision_id === "B:1",
        "Duplicate approval or wrong decision identity");
      const finishApproval = release;
      state = { state: "stopped", run_id: "B", outcome: "cancelled", steps: [], summary: "Cancelled" };
      button("agno").click();
      await until(() => button("agsteps").textContent.includes("Cancelled"));
      finishApproval(waiting("B"));
      await wait(20);
      check(posts[2]?.path.endsWith("/stop") && posts[2].run_id === "B" && !card(), "Late approval overwrote Stop");

      hold = "read";
      release = undefined;
      const staleView = showAgent();
      await until(() => release);
      const finishOldView = release;
      state = waiting("C");
      await showAgent();
      finishOldView(waiting("obsolete"));
      await staleView;
      check(card() === "C", "A departed view repainted the reopened page");

      const before = reads.length;
      state = { state: "thinking", run_id: "D", steps: [] };
      button("agq").value = "synthetic long task";
      button("agform").requestSubmit();
      await until(() => reads.length >= before + 3);
      await wait(250);
      check(reads.length === before + 3, "Fast polling failed to back off");
      state = { state: "done", run_id: "D", outcome: "verified", steps: [], summary: "Finished" };
      await until(() => button("agsteps").textContent.includes("Finished"));
      const end = reads.length;
      await wait(750);
      check(reads.length === end, "Terminal state continued polling");
    } finally { window.api = oldApi; }
  });
}

(async () => {
  const browser = await chromium.launch({ executablePath: cfg.browser, headless: true,
    args: ["--disable-background-networking", "--disable-component-update", "--disable-sync", "--no-proxy-server",
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, serviceWorkers: "block" });
    await page.addInitScript(() => { localStorage.mrOnboarded = "1"; });
    const origin = new URL(cfg.url).origin;
    const external = [];
    await page.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) { external.push(url.origin); return route.abort(); }
      // The qualification host normally injects its native WebView2 test driver.
      if (url.pathname === "/_driver.js") return route.fulfill({ contentType: "text/javascript", body: "" });
      return route.continue();
    });
    const [initial] = await Promise.all([
      page.waitForResponse(r => r.url() === origin + "/api/agent/status", { timeout: 8000 }),
      page.goto(cfg.url)
    ]);
    await initial.finished();
    const result = await measure(page);
    if (cfg.checkRaces) await races(page);
    assert.deepEqual(external, []);
    console.log(JSON.stringify({ browser: browser.version(), ...result }));
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
