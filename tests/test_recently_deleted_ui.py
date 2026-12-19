"""Recently deleted and saved recipes, in the real page: restore and delete-now, saving a verified "Do it for me" run,
and running a recipe. Offline Chromium with a synthetic app transport; axe checks both pages when axe-core is present."""
import json
import os
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture

SCRIPT = r"""
const {chromium} = require('playwright'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(0,'utf8'));
let axe = null; try { axe = fs.readFileSync(require.resolve('axe-core/axe.min.js'), 'utf8'); } catch { /* optional */ }
const now = Date.now()/1000, day = 86400;
async function audit(page, label) {
  if (!axe) return;
  await page.addScriptTag({content: axe});
  const r = await page.evaluate(() => axe.run(document.querySelector('#main'), {runOnly: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}));
  assert.deepEqual(r.violations.map(v => v.id + ': ' + v.nodes.map(n => n.target).join(' ')), [], label);
}
(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser,headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync','--no-proxy-server']});
  try {
    for (const scheme of cfg.shots ? ['light','dark'] : ['light']) {
      const page = await browser.newPage({viewport:{width:1150,height:820},colorScheme:scheme,serviceWorkers:'block',
                                          deviceScaleFactor: cfg.shots ? 2 : 1});
      const get = s => page.locator(s), errors = [], posts = [], files = new Set(fs.readdirSync(cfg.web));
      let bin = [
        {id: 3, kind: 'moment', label: 'Google Chrome · Q4 planning doc', deleted_at: now - 3600, item_ts: now - 2*day, days_left: 7},
        {id: 2, kind: 'clip', label: 'Shipping address: 1 Example Way, Springfield', deleted_at: now - 2*day, item_ts: now - 3*day, days_left: 5},
        {id: 1, kind: 'chat', label: 'Trip ideas for March', deleted_at: now - 6*day, item_ts: null, days_left: 1}];
      let recipes = [{id: 'r1', name: 'Weekly status email', task: 'Open Mail and draft my weekly status to the team',
        created: now - 9*day, last_run: now - day, runs: 3,
        steps: [{tool:'open_app',thought:'Open Mail'},{tool:'click',thought:'New message'},{tool:'type_text',thought:'Write the status'}]}];
      let agent = {state: 'idle', steps: []};
      const verified = {run_id: 'run1', state: 'done', outcome: 'verified', task: 'Rename my newest screenshots by what is in them',
        summary: 'Renamed 3 screenshots.', steps: [
          {tool:'search_files', args:{q:'screenshots'}, thought:'Find the newest screenshots', status:'ok', result:'3 files'},
          {tool:'rename_file', args:{path:'Screenshot 1.png', new_name:'Invoice.png'}, thought:'Name it by its contents', status:'verified', result:'Renamed.'},
          {tool:'done', args:{}, thought:'', status:'verified', result:'Renamed 3 screenshots.'}]};
      page.on('pageerror',e=>errors.push(String(e)));
      await page.addInitScript(()=>{ localStorage.mrBriefed=new Date().toLocaleDateString(); localStorage.mrOnboarded='1'; });
      await page.route('**/*', async route=>{
        const req = route.request(), {hostname,pathname:p,searchParams} = new URL(req.url());
        if(hostname!=='capy.test')return route.abort();
        if(p==='/' || files.has(p.slice(1)))return route.fulfill({path:path.join(cfg.web,p==='/'?'index.html':p.slice(1))});
        const body = req.method()==='POST' ? JSON.parse(req.postData()||'{}') : null;
        if (body) posts.push([p, body]);
        if(p==='/api/recently-deleted'){
          const kind = searchParams.get('kind');
          return route.fulfill({json:{items: bin.filter(i => !kind || i.kind===kind), keep_days: 7}});
        }
        if(p==='/api/recently-deleted/restore'){ const it = bin.find(i=>i.id===body.id); bin = bin.filter(i=>i!==it); return route.fulfill({json:{ok:true, kind: it.kind}}); }
        if(p==='/api/recently-deleted/delete'){ bin = bin.filter(i=>i.id!==body.id); return route.fulfill({json:{deleted:1}}); }
        if(p==='/api/agent/status')return route.fulfill({json: agent});
        if(p==='/api/agent/recipes')return route.fulfill({json:{recipes}});
        if(p==='/api/agent/recipes/save'){
          recipes = [{id:'r2', name: body.name, task: verified.task, created: now, last_run: null, runs: 0,
                      steps: [{tool:'search_files',thought:''},{tool:'rename_file',thought:''}]}, ...recipes];
          return route.fulfill({json: recipes[0]});
        }
        if(p==='/api/agent/recipes/run'){
          agent = {run_id:'run2', state:'waiting', task: recipes.find(r=>r.id===body.id).task, steps:[{tool:'open_app', args:{name:'Mail'}, thought:'Open Mail', status:''}],
                   pending:{id:'run2:1', kind:'approve', tool:'open_app', describe:'Open Mail', thought:'Open Mail'}};
          return route.fulfill({json: agent});
        }
        if(p==='/api/status')return route.fulfill({json:{ui_version:1,shield:{enabled:true,healthy:true},lock:{locked:false},power:{},frames:10}});
        if(p==='/api/lock/status')return route.fulfill({json:{locked:false}});
        return route.fulfill({json:({'/api/hub/inbox':[],'/api/create/recent':[],'/api/meetings':[],'/api/clips':[]})[p] || {}});
      });
      await page.goto('http://capy.test/?view=home');
      // Found in All tools, under Files and history.
      await get('#appNav [data-nav=tools]').click();
      await page.locator('#main :is(.tools-entry,.tools-feature)', {hasText: 'Recently deleted'}).first().click();
      await get('[data-item]').first().waitFor();
      assert.equal(await get('#rdTitle').textContent(), 'Recently deleted');
      assert.equal(await get('[data-item]').count(), 3);
      assert.match(await get('[data-item="1"] .snip').textContent(), /^1 day left$/);
      assert.match(await get('[data-item="3"] .snip').textContent(), /^7 days left$/);
      await audit(page, 'recently deleted ' + scheme);
      if (cfg.shots) await page.screenshot({path: path.join(cfg.shots, `recently-deleted-${scheme}.png`)});
      // Filter, restore a clip, delete a chat for good.
      await get('.seg [data-kind=clip]').click();
      await page.waitForFunction(() => document.querySelectorAll('[data-item]').length === 1);
      assert.equal(await get('.seg [data-kind=clip]').getAttribute('aria-pressed'), 'true');
      assert.ok(await get('#rdEmpty').isHidden(), 'Empty is offered on All only');
      await get('[data-item="2"] [data-act=restore]').click();
      await page.waitForFunction(() => /Clip restored/.test(document.querySelector('#rdMsg').textContent));
      await get('.seg [data-kind=""]').click();
      await page.waitForFunction(() => document.querySelectorAll('[data-item]').length === 2);
      await get('[data-item="1"] [data-act=purge]').click();
      await page.waitForFunction(() => document.querySelectorAll('[data-item]').length === 1);
      assert.deepEqual(posts.filter(([p]) => p.startsWith('/api/recently-deleted/')),
                       [['/api/recently-deleted/restore', {id: 2}], ['/api/recently-deleted/delete', {id: 1}]]);

      // Do it for me: a verified run offers Save as recipe; saved recipes run with one click and still wait for Approve.
      agent = verified;
      await get('#appNav [data-nav=tools]').click();
      await page.locator('#main :is(.tools-entry,.tools-feature)', {hasText: 'Do it for me'}).first().click();
      await get('#agsave').waitFor();
      await get('[data-recipe]').first().waitFor();
      assert.equal(await get('#agname').inputValue(), verified.task.slice(0, 60));
      await get('#agname').fill('Name screenshots');
      await get('#agsave button').click();
      await page.waitForFunction(() => document.querySelectorAll('[data-recipe]').length === 2);
      assert.match(await get('#agsavemsg').textContent(), /Saved/);
      assert.deepEqual(posts.find(([p]) => p === '/api/agent/recipes/save')[1], {run_id: 'run1', name: 'Name screenshots'});
      await audit(page, 'do it for me ' + scheme);
      if (cfg.shots) await page.screenshot({path: path.join(cfg.shots, `recipes-${scheme}.png`), fullPage: true});
      await get('[data-recipe=r1] [data-run]').click();
      await get('#agyes').waitFor();
      assert.match(await get('#agsteps').textContent(), /Open Mail/);
      assert.deepEqual(posts.find(([p]) => p === '/api/agent/recipes/run')[1], {id: 'r1', careful: false});
      if (cfg.shots) await page.screenshot({path: path.join(cfg.shots, `recipe-run-${scheme}.png`)});
      assert.deepEqual(errors, []);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""


class RecentlyDeletedUI(unittest.TestCase):
    def test_restore_purge_and_recipes(self):
        runtime = browser_fixture.PluginsBrowserTests
        runtime.setUpClass()
        config = dict(runtime.config, web=str(browser_fixture.WEB), shots=os.getenv("CAPY_RECENTLY_DELETED_SHOTS"))
        result = subprocess.run([runtime.node, "-e", SCRIPT], input=json.dumps(config), text=True,
                                capture_output=True, timeout=120, env=runtime.env)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
