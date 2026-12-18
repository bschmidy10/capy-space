"""Exercise the Quick file fixes page in an offline browser against an in-memory /api/filefix fixture."""
import json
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
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));

(async () => {
  const browser = await chromium.launch({executablePath: cfg.executablePath, headless: true});
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", e => errors.push(String(e)));
    await page.setContent('<nav class="nav"><button data-nav="filefix">Fix</button></nav><main></main>');
    await page.addScriptTag({path: cfg.i18n});
    await page.evaluate(() => {
      window.main = document.querySelector("main");
      window.setNav = () => {};
      window.esc = s => String(s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
      const f = window.fixture = {calls: [], polls: 0};
      const reply = (body, status = 200) => new Response(JSON.stringify(body), {status});
      window._fetch = async (url, init) => {
        const action = url.split("/").pop(), body = JSON.parse(init.body || "{}");
        f.calls.push({action, body});
        if (action === "capabilities") return reply({video: false, video_hint: "Install ffmpeg <now>",
          targets: {image: ["jpg", "png", "webp", "pdf"], video: []}, image_ext: [".jpg", ".png"], video_ext: [".mov"]});
        if (action === "staged") return reply({paths: ["/Users/a/Desktop/IMG_1.jpg", "/Users/a/Desktop/clip.mov"], op: "shrink"});
        if (action === "start") return reply({id: "job1", op: body.op, state: "queued", results: [], done: 0, total: 2});
        if (action === "job") {
          f.polls++;
          return reply({id: "job1", op: "shrink", state: "done", done: 2, total: 2, before: 4000000, after: 1000000, results: [
            {src: "/Users/a/Desktop/IMG_1.jpg", out: "/Users/a/Desktop/IMG_1 (smaller).jpg", before: 4000000, after: 1000000},
            {src: "/Users/a/Desktop/clip.mov", before: 10, error: "clip.mov: <b>no ffmpeg</b>"}]});
        }
        if (action === "rename-preview") {
          const names = body.ai ? ["Beach sunset", "Dog video"] : body.names || ["Trip 1", "Trip 2"];
          return reply({rows: body.paths.map((p, i) => ({src: p, new: p.replace(/[^/]+$/, names[i] + p.match(/\.[^.]+$/)[0]),
            name: names[i].replace(/\.[^.]+$/, "") + p.match(/\.[^.]+$/)[0], status: names[i] === "taken" ? "exists" : "ok"}))});
        }
        if (action === "rename-apply") return reply({renamed: body.rows.filter(r => r.status === "ok").length});
        if (action === "reveal") return reply({ok: true});
        return reply({error: "unknown"}, 404);
      };
    });
    await page.addScriptTag({path: cfg.script});
    await page.evaluate(() => showFileFix());
    await page.locator(".fix-file").nth(1).waitFor();
    assert.equal(await page.locator(".fix-file .name").first().textContent(), "IMG_1.jpg");
    assert.equal(await page.locator('[data-op="shrink"]').getAttribute("aria-pressed"), "true");
    assert.match(await page.locator("#file-fix").textContent(), /Install ffmpeg <now>/);  // escaped, shown as text

    await page.locator('input[name="fix-level"][value="small"]').check();
    await page.locator('[data-action="run"]').click();
    await page.locator(".fix-results li").nth(1).waitFor();
    const start = await page.evaluate(() => fixture.calls.find(c => c.action === "start").body);
    assert.deepEqual(start, {op: "shrink", paths: ["/Users/a/Desktop/IMG_1.jpg", "/Users/a/Desktop/clip.mov"], opts: {level: "small"}});
    const results = await page.locator(".fix-results").textContent();
    assert.match(results, /IMG_1 \(smaller\)\.jpg/);
    assert.match(results, /75% smaller/);
    assert.match(results, /<b>no ffmpeg<\/b>/);
    assert.match(await page.locator("[data-message]").textContent(), /Saved 2\.9 MB in total/);
    await page.locator("[data-reveal]").click();
    assert.equal((await page.evaluate(() => fixture.calls.at(-1))).body.path, "/Users/a/Desktop/IMG_1 (smaller).jpg");

    await page.locator('[data-op="resize"]').click();
    await page.locator("[data-percent]").fill("50");
    await page.locator('[data-action="run"]').click();
    await page.waitForFunction(() => fixture.calls.filter(c => c.action === "start").length === 2);
    assert.deepEqual(await page.evaluate(() => fixture.calls.filter(c => c.action === "start")[1].body.opts), {percent: 50});

    await page.locator('[data-op="rename"]').click();
    await page.locator('[data-action="ai"]').click();
    await page.locator('[data-new="1"]').waitFor();
    assert.equal(await page.locator('[data-new="0"]').inputValue(), "Beach sunset.jpg");
    await page.locator('[data-new="1"]').fill("taken.mov");
    await page.locator('[data-action="apply"]').click();
    await page.waitForFunction(() => fixture.calls.some(c => c.action === "rename-apply"));
    assert.match(await page.locator("[data-message]").textContent(), /Renamed 1 files.*1 kept their names/);
    const sent = await page.evaluate(() => fixture.calls.filter(c => c.action === "rename-preview").at(-1).body.names);
    assert.deepEqual(sent, ["Beach sunset", "taken"]);
    assert.equal(await page.locator(".fix-file .name").first().textContent(), "Beach sunset.jpg");

    await page.locator('[data-remove="1"]').click();
    assert.equal(await page.locator(".fix-file").count(), 1);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


class FileFixPage(unittest.TestCase):
    def test_page_flows(self):
        node = shutil.which("node")
        browser = (os.getenv("CAPY_TEST_BROWSER") or os.getenv("SHIELD_TEST_BROWSER")
                   or shutil.which("chromium") or shutil.which("google-chrome"))
        if not browser:
            edge = Path(os.getenv("ProgramFiles(x86)", ".")) / "Microsoft/Edge/Application/msedge.exe"
            browser = str(edge) if edge.is_file() else None
        if not node or not browser:
            self.skipTest("Requires local Node and Chromium")
        modules = Path(node).parent.parent / "node_modules"
        env = os.environ.copy()
        env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), str(modules),
                                                         str(modules / ".pnpm" / "node_modules")]))
        if subprocess.run([node, "-e", "require.resolve('playwright')"], env=env, capture_output=True).returncode:
            self.skipTest("Requires an installed copy of Playwright")
        cfg = {"script": str(WEB / "filefix.js"), "i18n": str(WEB / "i18n.js"), "executablePath": browser}
        run = subprocess.run([node, "-e", BROWSER_TEST], env=env, input=json.dumps(cfg), capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)


if __name__ == "__main__":
    unittest.main()
