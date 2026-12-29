"""The Alerts page and the card under Capy's reply to "tell me when…", in the real page."""
import json
import os
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture

SCRIPT = r"""
const {chromium} = require('playwright'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(0,'utf8'));
const now = Date.now()/1000, H = 3600;
const base = {url:'', found:'', trouble:'', price:'', ended:0, created:now-5*H, checked:now-300, until:now+9e5, state:'on', every:900};
const watched = () => [
  {...base, id:'a'.repeat(12), target:'page', label:'Sony WH-1000XM6 Wireless Headphones', url:'https://shop.example/xm6', when:'the price drops to $300 or less', price:'$399.99'},
  {...base, id:'b'.repeat(12), target:'window', label:'Final Cut Pro · Launch video', when:'the export finishes', trouble:'away'},
  {...base, id:'c'.repeat(12), target:'page', label:'Visa appointments', url:'https://visa.example/', when:'it says “Available”', state:'fired', ended:now-2*H, found:'Available: Feb 3, 9:30'},
  {...base, id:'d'.repeat(12), target:'window', label:'<b>Terminal</b> · build', when:'the build finishes', state:'closed', ended:now-3*H},
];
(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser,headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync','--no-proxy-server']});
  try {
    await Promise.all((cfg.shots ? ['light','dark'] : ['light']).map(async scheme => {
      const page = await browser.newPage({viewport:{width:1180,height:820},colorScheme:scheme,serviceWorkers:'block',deviceScaleFactor:cfg.shots?2:1});
      const get = s => page.locator(s), errors = [], posts = [], files = new Set(fs.readdirSync(cfg.web));
      const shot = name => cfg.shots && page.screenshot({path: path.join(cfg.shots, `${name}-${scheme}.png`)});
      let list = watched();
      page.on('pageerror',e=>errors.push(String(e)));
      await page.addInitScript(()=>{ localStorage.mrBriefed=new Date().toLocaleDateString(); localStorage.mrOnboarded='1'; });
      await page.route('**/*', async route=>{
        const req = route.request(), {hostname,pathname:p} = new URL(req.url());
        if(hostname!=='capy.test')return route.abort();
        if(p==='/' || files.has(p.slice(1)))return route.fulfill({path:path.join(cfg.web,p==='/'?'index.html':p.slice(1))});
        if(req.method()==='POST'){
          const body = JSON.parse(req.postData()||'{}');
          posts.push([p, body]);
          if(p==='/api/webchat') return route.fulfill({contentType:'application/x-ndjson', body:[{alert:list[0]},
            {t:"I'll watch “Sony WH-1000XM6 Wireless Headphones” and tell you when the price drops to $300 or less. It's $399.99 now."}].map(x=>JSON.stringify(x)+'\n').join('')});
          if(p==='/api/alerts/create'){
            if(body.url==='router.local') return route.fulfill({status:409, json:{error:'I can only watch public web pages, not addresses on your own network.'}});
            const made = {...base, id:'e'.repeat(12), target:'page', label:'Example status', url:'https://status.example/', when:'it changes'};
            list = [made, ...list]; return route.fulfill({json:{alert:made}}); }
          const m = /^\/api\/alerts\/([0-9a-f]{12})\/(stop|again|delete)$/.exec(p);
          if(m){ const a = list.find(x=>x.id===m[1]);
            if(m[2]==='delete'){ list = list.filter(x=>x!==a); return route.fulfill({json:{ok:true}}); }
            Object.assign(a, m[2]==='stop' ? {state:'stopped', ended:now} : {state:'on'}); return route.fulfill({json:{alert:a}}); }
          return route.fulfill({json:{ok:true}});
        }
        if(p==='/api/alerts') return route.fulfill({json:{alerts:list, max:20}});
        if(p==='/api/status')return route.fulfill({json:{ui_version:1,shield:{enabled:false,healthy:true},lock:{locked:false},power:{},frames:10}});
        if(p==='/api/lock/status')return route.fulfill({json:{locked:false}});
        return route.fulfill({json:({'/api/hub/inbox':[],'/api/create/recent':[],'/api/meetings':[],'/api/clips':[],'/api/rewind':{frames:[],clips:[],meetings:[]},
          '/api/history/apps':[],'/api/history/sites':[],'/api/timeline':[],'/api/chat-archive':[]})[p] || {}});
      });
      await page.goto('http://capy.test/?view=alerts');
      await get('.alert-row').first().waitFor();
      assert.equal(await get('#workspaceTitle').textContent(), 'Alerts');
      assert.equal(await get('.alert-row').count(), 4);
      assert.match(await get('.alert-row').nth(0).textContent(), /\$399\.99 now · Last checked/);
      assert.match(await get('.alert-row').nth(1).textContent(), /Waiting for that window/);
      assert.match(await get('.alert-row').nth(2).textContent(), /Available: Feb 3/);
      assert.equal(await get('.alert-row b').count(), 0);  // a window's title is text, never markup
      assert.equal(await get('#toolGroups [data-nav=alerts]').count(), 1);
      await shot('alerts');

      await get('#alertUrl').fill('router.local');
      await get('#newAlert button').click();
      await page.waitForFunction(()=>/public web pages/.test(document.querySelector('#alertStatus').textContent));
      await get('#alertUrl').fill('status.example');
      await get('#newAlert button').click();
      await page.waitForFunction(()=>document.querySelectorAll('.alert-row').length===5);
      assert.deepEqual(posts.at(-1), ['/api/alerts/create', {url:'status.example', when:''}]);
      await get(`[data-alert="${'e'.repeat(12)}"] [data-alert-act=stop]`).click();
      await get(`[data-alert="${'e'.repeat(12)}"] [data-alert-act=delete]`).click();
      await page.waitForFunction(()=>document.querySelectorAll('.alert-row').length===4);

      // Narrow: nothing runs off the side.
      await page.setViewportSize({width:360,height:760});
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
      await shot('alerts-narrow');
      await page.setViewportSize({width:1180,height:820});

      // From chat: the reply carries the alert, and Stop works there too.
      for (const q of ['tell me when this page changes','let me know when the file download finishes','watch https://a.example/ for changes'])
        assert.equal(await page.evaluate(q=>route(q), q), 'chat');
      await page.evaluate(()=>{ goHome(); handle('Tell me when this drops below $300','auto'); });
      await get('.alert-card [data-alert-act=stop]').waitFor();
      await page.waitForFunction(()=>/tell you when the price/.test(document.body.textContent));
      if (cfg.shots) await page.waitForTimeout(900);  // the reply has faded in
      await shot('alert-chat');
      await get('.alert-card [data-alert-act=stop]').click();
      await page.waitForFunction(()=>/Stopped/.test(document.querySelector('.alert-card').textContent));
      await get('.alert-card [data-alerts-open]').click();
      await get('#alertList .alert-row').first().waitFor();
      assert.deepEqual(errors, []);
      await page.close();
    }));
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""


class AlertsUI(unittest.TestCase):
    def test_the_alerts_page_and_the_chat_card(self):
        runtime = browser_fixture.PluginsBrowserTests
        runtime.setUpClass()
        config = dict(runtime.config, web=str(browser_fixture.WEB), shots=os.getenv("CAPY_ALERTS_SHOTS"))
        result = subprocess.run([runtime.node, "-e", SCRIPT], input=json.dumps(config), text=True, encoding="utf-8",
                                capture_output=True, timeout=120, env=runtime.env)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
