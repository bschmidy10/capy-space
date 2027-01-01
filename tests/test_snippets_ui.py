"""The Snippets page in the real shell, talking to the real snippet store."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import browser_fixture

sys.path.insert(0, str(browser_fixture.WEB.parent))
import snippetroutes  # noqa: E402
import snippets  # noqa: E402

SCRIPT = r"""
const {chromium} = require('playwright'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(0,'utf8'));
(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser,headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync','--no-proxy-server']});
  try {
    const page = await browser.newPage({viewport:{width:1180,height:900},serviceWorkers:'block',deviceScaleFactor:cfg.shots?2:1});
    page.setDefaultTimeout(8000);
    const get = s => page.locator(s), errors = [], files = new Set(fs.readdirSync(cfg.web));
    const shot = async name => { if (cfg.shots) for (const scheme of ['light','dark']) {
      await page.emulateMedia({colorScheme:scheme}); await page.waitForTimeout(400);
      await page.screenshot({path: path.join(cfg.shots, `${name}-${scheme}.png`)}); } };
    const api = async (p, body) => (await fetch(cfg.api + p, body && {method:'POST', body:JSON.stringify(body)})).json();
    const triggers = async () => (await api('/api/snippets')).snippets.map(s => s.trigger);
    const says = text => page.waitForFunction(t => document.querySelector('#snipStatus').textContent.includes(t), text);
    const clip = {id:9, ts:Date.now()/1000, kind:'text', text:'Use {braces} in code', app:'Notes', pinned:false};
    page.on('pageerror',e=>errors.push(String(e)));
    await page.addInitScript(()=>{ localStorage.mrBriefed=new Date().toLocaleDateString(); localStorage.mrOnboarded='1'; });
    await page.route('**/*', async route=>{
      const req = route.request(), {hostname,pathname:p} = new URL(req.url());
      if(hostname!=='capy.test')return route.abort();
      if(p==='/' || files.has(p.slice(1)))return route.fulfill({path:path.join(cfg.web,p==='/'?'index.html':p.slice(1))});
      if(p.startsWith('/api/snippets')){
        const reply = await fetch(cfg.api + p, {method:req.method(), headers:{'Content-Type':'application/json'}, body:req.postData() ?? undefined});
        const json = await reply.json();
        if (p==='/api/snippets') json.app_control = 'App Control';
        return route.fulfill({status:reply.status, json});
      }
      if(p==='/api/toolbox' && req.method()==='POST')return route.fulfill({json:await api(p, req.postDataJSON())});
      if(p==='/api/status')return route.fulfill({json:{ui_version:1,shield:{enabled:false,healthy:true},lock:{locked:false},power:{},frames:10}});
      if(p==='/api/lock/status')return route.fulfill({json:{locked:false}});
      if(p==='/api/clips/manager')return route.fulfill({json:{items:[clip], more:false, capture:{history:true,listening:true}}});
      return route.fulfill({json:({'/api/hub/inbox':[],'/api/create/recent':[],'/api/meetings':[],'/api/clips':[clip],'/api/rewind':{frames:[],clips:[],meetings:[]},
        '/api/history/apps':[],'/api/history/sites':[],'/api/timeline':[],'/api/chat-archive':[]})[p] || {}});
    });
    await page.goto('http://capy.test/?view=snippets');
    await get('#snipList button').first().waitFor();
    assert.equal(await get('#snipTrigger').inputValue(), ';sig');
    assert.equal(await get('#snipScope').isVisible(), false);     // no groups, no group filter
    assert.equal(await get('#snipHistory').isVisible(), false);   // the library jobs stay folded away
    assert.equal(await get('#snipRich').isVisible(), false);

    // New: type the text, Capy suggests the trigger, Save.
    await get('#snipNew').click();
    await page.keyboard.type('alex@example.org');
    assert.equal(await get('#snipTrigger').inputValue(), ';email');
    await get('#snipBody').fill('Harbor Clinic, 1 Main Street');
    assert.equal(await get('#snipTrigger').inputValue(), ';harbor');
    await get('#snipName').fill('Home address');
    assert.equal(await get('#snipTrigger').inputValue(), ';home');
    await page.keyboard.press('Control+Enter');
    await says('Type ;home in any app');
    assert.ok((await triggers()).includes(';home'));

    // Triggers that would trip over each other are named while you type.
    await get('#snipNew').click();
    await get('#snipBody').fill('Signed, sealed');
    const hint = async (typed, pattern) => { await get('#snipTrigger').fill(typed); assert.match(await get('#snipHint').textContent(), pattern); };
    await hint(';home', /already used by “Home address”/);
    await hint(';homework', /;home .*goes off before you finish typing ;homework/);
    await hint(';ho', /would go off before you finish typing ;home/);
    await hint('the', /never type as a word/);
    await hint(';seal', /^$/);

    // A blank is named by typing over it, and shows by name in the preview.
    await get('#snipBody').fill('Dear ');
    await page.keyboard.press('End');
    await get('.snip-tokens button').first().click();
    await page.keyboard.type('Client');
    assert.equal(await get('#snipBody').inputValue(), 'Dear {field:Client}');
    await get('#snipPreview mark').waitFor();
    assert.equal(await get('#snipPreview').textContent(), 'Dear Client');

    // A new snippet is saved only by Save: opening another one puts it aside, and so does leaving the page.
    await get('#snipList button', {hasText:';sig'}).first().click();
    await says('isn’t saved yet');
    assert.equal(await get('#snipTrigger').inputValue(), ';sig');
    assert.ok(!(await triggers()).includes(';seal'));
    await get('#snipNew').click();
    await says('hadn’t saved');
    assert.equal(await get('#snipBody').inputValue(), 'Dear {field:Client}');
    await page.evaluate(() => showClipboard());
    await get('#snippetsView').waitFor({state:'detached'});
    await page.evaluate(() => showSnippets());
    await says('hadn’t saved');
    assert.ok(!(await triggers()).includes(';seal'));
    assert.equal(await get('#snipTrigger').inputValue(), ';seal');
    await page.keyboard.press('Tab');
    await get('#snipBody').press('Control+Enter');
    await says('Type ;seal in any app');
    await get('#snipNew').click();
    assert.equal(await get('#snipBody').inputValue(), '');
    await get('#snipList button', {hasText:';sig'}).first().click();

    // An edit to a saved one is kept when you open another.
    await get('#snipTrigger').fill(';home');
    await get('#snipList button').nth(1).click();
    await says('already used');                                   // can't be saved: stay on it, nothing lost
    assert.equal(await get('#snipTrigger').inputValue(), ';home');
    await get('#snipTrigger').fill(';sig');

    // Delete can be undone.
    await get('#snipList button').filter({hasText:';seal'}).click();
    await get('#snipDelete').click();
    await says('Deleted ;seal');
    assert.ok(!(await triggers()).includes(';seal'));
    await get('#snipStatus button').click();
    await says('Restored');
    assert.ok((await triggers()).includes(';seal'));
    await shot('snippets');

    // Leaving the page keeps the edit too.
    await get('#snipBody').fill('Dear {field:Client}, hello');
    await page.evaluate(() => showClipboard());
    await get('.cl-row[data-clip] [data-select]').first().click();
    for (let i = 0; i < 40 && !(await api('/api/snippets')).snippets.some(s => s.body.endsWith(', hello')); i++) await page.waitForTimeout(50);
    assert.ok((await api('/api/snippets')).snippets.some(s => s.body.endsWith(', hello')));

    // A clip becomes a snippet, with its braces kept as text.
    await get('[data-snippet]').click();
    await page.waitForFunction(() => document.querySelector('#snipBody')?.value === 'Use {{braces}} in code');
    assert.equal(await get('#snipTrigger').inputValue(), ';use');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'snipTrigger');
    await page.waitForFunction(() => document.querySelector('#snipPreview').textContent === 'Use {braces} in code');
    await shot('snippets-from-clipboard');
    await get('#snipName').fill('Braces');
    await page.keyboard.press('Control+Enter');
    await says('in any app');
    assert.match(await get('#snipList').textContent(), /Use \{braces\} in code/);

    await page.setViewportSize({width:360,height:760});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
    await shot('snippets-narrow');

    // Off in the Toolbox: this page's switch says so, and turns both on.
    await api('/api/toolbox', {tools:{snippets:{on:false}}});
    await page.evaluate(() => showSnippets());
    await page.waitForFunction(() => document.querySelector('#snipMac')?.textContent.includes('Input Monitoring and App Control in'));
    assert.equal(await get('#snipEnabled').isChecked(), false);
    await get('#snipList button').first().click();
    await get('#snipBody').press('Control+Enter');
    await says('Turn on “Expand snippets');
    await get('#snipEnabled').click();
    await page.waitForFunction(() => !document.querySelector('#snipEnabled').disabled);
    const on = async () => (await api('/api/snippets')).toolbox_on;
    for (let i = 0; i < 40 && !await on(); i++) await page.waitForTimeout(50);
    assert.equal(await on(), true);
    assert.equal(await get('#snipEnabled').isChecked(), true);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def serve(box):
    cfg = {}

    class Handler(BaseHTTPRequestHandler):
        def _json(self, value, status=200):
            self.reply(value, status)

        def log_message(self, *args):
            pass

        def reply(self, value, status=200):
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.reply(box.listing(cfg))

        def do_POST(self):
            if self.path.endswith("/enabled"):  # the real route, which reads the request itself
                return snippetroutes.handle(self, "POST", SimpleNamespace(path=self.path), SimpleNamespace(cfg=cfg),
                                            SimpleNamespace(DATA=box.path.parent))
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            try:
                if self.path.endswith("/save"):
                    self.reply({"snippet": box.save(body["snippet"])})
                elif self.path.endswith("/delete"):
                    box.delete(body["id"])
                    self.reply({"ok": True})
                elif self.path == "/api/toolbox":
                    cfg["toolbox"] = body["tools"]
                    self.reply({"ok": True})
                else:
                    self.reply({**snippets.render(body["body"], body.get("values"), clipboard="(clipboard text)"),
                                "fields": snippets.fields(body["body"])})
            except snippets.SnippetError as exc:
                self.reply({"error": str(exc)}, 400)

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


class SnippetsUI(unittest.TestCase):
    def test_make_find_change_and_undo_a_snippet(self):
        runtime = browser_fixture.BrowserFixture
        runtime.setUpClass()
        with tempfile.TemporaryDirectory() as tmp:
            server = serve(snippets.Store(Path(tmp)))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                config = dict(runtime.config, web=str(browser_fixture.WEB), shots=os.getenv("CAPY_SNIPPET_SHOTS"),
                              api=f"http://127.0.0.1:{server.server_port}")
                result = subprocess.run([runtime.node, "-e", SCRIPT], input=json.dumps(config), text=True, encoding="utf-8",
                                        capture_output=True, timeout=120, env=runtime.env)
            finally:
                server.shutdown()
                server.server_close()
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
