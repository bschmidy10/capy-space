"""Browse the installed manifest in the actual shell using only offline, in-memory responses."""
import json
import os
import subprocess
import sys
import unittest

import test_capyplugins_ui as plugins_ui

sys.path.insert(0, str(plugins_ui.WEB.parent))
import capyplugins


DRIVER = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');
const cfg = JSON.parse(fs.readFileSync(0, 'utf8'));
const origin = 'http://127.0.0.1:43936';
const read = name => fs.readFileSync(path.join(cfg.web,name),'utf8');
const html = read('index.html');
const scripts = new Set([...html.matchAll(/<script\b[^>]*\bsrc="(\/[\w.-]+\.js)"/g)].map(match=>match[1]));
const styles = new Set([...html.matchAll(/<link rel="stylesheet" href="(\/[\w.-]+\.css)"/g)].map(match=>match[1]));
const browserArgs = ['--disable-background-networking','--disable-component-update','--disable-sync',
  '--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND'];

async function exercise(browser, sample) {
  const context = await browser.newContext({offline:true,serviceWorkers:'block',colorScheme:'dark',
    viewport:{width:cfg.width,height:800}});
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const calls = [], errors = [], denied = [], sheetTypes = [];
  let locked = !sample || !!sample.locked, wire = '';
  const catalog = structuredClone(cfg.catalog);
  if (sample?.missingModel) catalog.providers.find(p=>p.id==='openai').models = [{id:'alternative'}];
  if (sample?.unhealthy) catalog.protection = {enabled:true,healthy:false};
  if (sample?.missingTask) {
    const decision = catalog.plugins.find(p=>p.id==='decision-review');
    decision.requests = decision.requests.filter(r=>r.id!=='checklist');
  }
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => { if (r.url() === origin+'/plugins-workspace.css') sheetTypes.push(r.headers()['content-type']); });
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    const key = url.pathname;
    if (url.origin === origin && req.method() === 'GET') {
      if (key === '/') return route.fulfill({contentType:'text/html',body:html});
      if (scripts.has(key)) return route.fulfill({contentType:'text/javascript',body:read(key.slice(1))});
      if (['/icon-192.png','/favicon-32.png','/favicon.ico'].includes(key))
        return route.fulfill({contentType:'image/png',body:fs.readFileSync(path.join(cfg.web,key === '/favicon.ico' ? 'favicon-32.png' : key.slice(1)))});
      if (styles.has(key)) return route.fulfill({contentType:'text/css',body:read(key.slice(1))});
      if (key === '/api/status') return route.fulfill({json:{ui_version:1,frames:0,power:{},
        lock:{locked,required:true},shield:catalog.protection}});
      if (key === '/api/hub/inbox') return route.fulfill({json:[]});
      if (key === '/api/hub/prefs') return route.fulfill({json:{briefing_auto:false}});
      // Ask Capy names the window behind it and lists past chats; both wait for an unlock.
      if (key === '/api/context/window') return route.fulfill({json:{reason:'Unlock Capy to choose a window.',locked:true}});
      if (key === '/api/setup') return route.fulfill({json:{state:'ready'}});
      if (key === '/api/chat-archive') return route.fulfill({status:423,json:{locked:true}});
    }
    if (url.origin === origin && req.method() === 'POST' && key === '/api/llm/prepare')
      return route.fulfill({json:{started:false}});  // Ask Capy focus warms the chat model
    if (url.origin === origin && req.method() === 'POST' && key === '/api/lock') {
      locked = true;
      return route.fulfill({json:{locked:true}});
    }
    if (url.origin === origin && req.method() === 'POST' && key.startsWith('/api/utilities/plugins/')) {
      const action = key.slice(key.lastIndexOf('/')+1), body = req.postDataJSON();
      calls.push({action,body});
      if (action === 'status') return route.fulfill({json:catalog});
      if (action === 'preview') {
        const {plugin,request,provider,model} = body;
        const task = cfg.catalog.plugins.find(p=>p.id===plugin).requests.find(r=>r.id===request);
        const target = cfg.catalog.providers.find(p=>p.id===provider);
        wire = ' {\n  "model" : '+JSON.stringify(model)+', "messages" : '+JSON.stringify([{role:'user',content:task.request}])+'\n}\n';
        return route.fulfill({json:{token:'fixture-token',expires_in:90,confirmable:true,body:wire,
          model,provider:target.label,endpoint:'https://receiver.invalid/fixed'}});
      }
      if (action === 'discard') return route.fulfill({json:{discarded:true}});
    }
    denied.push(key); return route.abort();
  });
  await page.goto(origin + '/' + (sample?.query || '?view=capyplugins'));
  assert.deepEqual(sheetTypes,['text/css']);
  const q = id => page.locator('#plugin-'+id);
  const focused = async el => assert.ok(await el.evaluate(n=>document.activeElement === n && n.matches(':focus-visible') &&
    getComputedStyle(n).outlineStyle !== 'none'), await el.getAttribute('id') || await el.textContent());
  const frame = async name => {
    const outside = await page.locator('#main :is(button,input,select,textarea,pre,summary):visible').evaluateAll(nodes =>
      nodes.filter(n=>{ const b=n.getBoundingClientRect(); return b.left < -1 || b.right > innerWidth+1; }).map(n=>n.id || n.tagName));
    assert.deepEqual(outside,[],name+' clipped controls');
    assert.ok(await page.evaluate(()=>main.scrollWidth <= main.clientWidth+1 && document.documentElement.scrollWidth <= innerWidth+1));
    const shot = await page.screenshot(cfg.proof ? {path:path.join(cfg.proof,cfg.width+'-'+name+'.png')} : {});
    assert.ok(shot.length>1000);
  };

  if (sample) {
    if (sample.locked) {
      await page.locator('[data-utility-locked]').waitFor();
      assert.deepEqual(calls,[]);
      assert.equal(await q('provider').count(),0);
      assert.deepEqual(errors,[]); assert.deepEqual(denied,[]);
      await context.close(); return;
    }
    await page.waitForFunction(()=>document.querySelector('#plugin-access')?.hidden === false ||
      document.querySelector('#plugin-public')?.hidden === false);
    assert.deepEqual(calls.map(c=>c.action),['status']);
    assert.ok(await q('confirm').isDisabled());
    assert.ok(await q('review').isHidden());
    if (sample.selected) {
      assert.equal(await q('kind').inputValue(),'decision-review');
      assert.equal(await q('task').inputValue(),'checklist');
      assert.deepEqual(await q('task').locator('option').allTextContents(),
        ['One-page decision brief','Facilitated team workshop','Decision checklist']);
      assert.equal(await q('prompt').textContent(),'Give a short checklist for comparing options and documenting a decision.');
      assert.equal(await q('provider').inputValue(),sample.missingModel ? '' : 'openai');
      assert.equal(await q('model').inputValue(),sample.missingModel ? '' : 'gpt-4.1-mini');
      assert.equal(await q('preview').isEnabled(),!sample.missingModel && !sample.unhealthy);
      if (sample.unhealthy) assert.ok(await q('policy-help').isVisible());
      if (!sample.missingModel && !sample.unhealthy) {
        await frame('decision-example');
        await q('preview').press('Enter');
        await q('review').waitFor();
        assert.deepEqual(calls.at(-1),{action:'preview',body:{plugin:'decision-review',request:'checklist',provider:'openai',model:'gpt-4.1-mini'}});
        assert.equal(await q('wire').textContent(),wire);
        await page.evaluate(()=>{ history.replaceState(null,'','?view=capyplugins&example=other'); window.dispatchEvent(new PopStateEvent('popstate')); });
        assert.equal(await q('wire').textContent(),wire);
        assert.ok(await q('confirm').isEnabled());
        assert.deepEqual(calls.map(c=>c.action),['status','preview']);
      }
      await q('back').press('Enter');
      await q('discovery').waitFor();
      assert.ok(await q('review').isHidden());
      await q('cloud').press('Enter');
      assert.equal(await q('provider').inputValue(),'');
    } else {
      assert.ok(await q('discovery').isVisible());
      assert.ok(await q('public').isHidden());
      if (sample.missingTask) assert.match(await q('status').textContent(),/unavailable/);
    }
    assert.equal(calls.filter(c=>c.action==='confirm').length,0);
    assert.deepEqual(errors,[]); assert.deepEqual(denied,[]);
    await context.close(); return;
  }

  await page.locator('[data-utility-locked]').waitFor();
  assert.deepEqual(calls,[]);
  locked = false;
  await page.evaluate(() => openCapyUtility('capyplugins'));
  assert.deepEqual(calls,[{action:'status',body:{}}]);
  await frame('catalog');
  assert.ok(await q('provider').isHidden());
  assert.equal(await q('tools').locator('button:visible').count(),cfg.catalog.local_plugins.length);
  await q('title').press('Tab');
  await focused(q('access'));
  await q('access').press('Enter');
  await focused(q('title'));
  await q('providers').locator('summary').press('Enter');
  for (const p of cfg.catalog.providers) {
    assert.ok((await q('provider-names').innerText()).includes(p.label));
    assert.ok((await q('provider-names').innerText()).includes(p.model));
  }
  assert.match(await q('protection').innerText(),/protection is on/);
  await frame('access');
  await q('back').press('Enter');
  await page.waitForFunction(()=>document.activeElement?.id === 'plugin-access');
  await q('access').press('Tab'); await focused(q('search'));
  await q('search').fill('warranty');
  assert.ok(await q('tools').getByRole('button',{name:'Compare two quotes'}).isVisible());
  await q('search').fill('No such imaginary tool');
  assert.match(await q('matches').innerText(),/No matching/);
  await q('search').press('Tab'); await q('clear').press('Enter'); await focused(q('search'));
  await q('search').fill('duplicate   counts');
  assert.equal(await q('task-matches').locator('button:visible').count(),1);
  assert.match(await q('matches').innerText(),/1 match/);
  await frame('search');
  await q('search').press('Tab'); await q('clear').press('Tab');
  const match = q('task-matches').getByRole('button',{name:/Row-count reconciliation/});
  await focused(match); await match.press('Enter');
  assert.equal(await q('kind').inputValue(),'data-reconciliation');
  assert.equal(await q('task').inputValue(),'counts');
  assert.equal(await q('provider').inputValue(),'');
  assert.ok(await q('preview').isDisabled());
  assert.deepEqual(calls.map(c=>c.action),['status','status']);
  await q('provider').selectOption('openai');
  await q('preview').press('Enter');
  await q('review').waitFor(); await focused(q('review-title'));
  assert.equal(await q('wire').textContent(),wire);
  await frame('preview');
  // This is a reviewed reconciliation worksheet. An in-document sample URL must not replace it.
  const before = calls.length;
  await page.evaluate(()=>{ history.pushState(null,'','?view=capyplugins&example=decision'); window.dispatchEvent(new PopStateEvent('popstate')); });
  assert.equal(await q('kind').inputValue(),'data-reconciliation');
  assert.equal(await q('wire').textContent(),wire);
  assert.ok(await q('confirm').isEnabled());
  assert.equal(calls.length,before);
  const discarded = page.waitForResponse(r=>r.url().endsWith('/discard'));
  await page.evaluate(()=>window.dispatchEvent(new CustomEvent('capy-shield-protection',{detail:{enabled:true,healthy:false}})));
  await discarded;
  assert.ok(await q('confirm').isDisabled());
  assert.ok(await q('preview').isDisabled());
  assert.equal(await q('wire').textContent(),'');
  await q('back').press('Enter');
  await page.waitForFunction(()=>document.activeElement?.id === 'plugin-search');
  assert.equal(await q('search').inputValue(),'');
  await q('search').fill('synthetic private search');
  // The plugin must scrub immediately, before the shell's lock request returns to Home.
  const atLock = await page.evaluate(()=> {
    const search=document.querySelector('#plugin-search');
    document.querySelector('#lockBtn').click();
    return {locked:!!document.querySelector('[data-utility-locked]')?.checkVisibility(), value:search.value};
  });
  assert.deepEqual(atLock,{locked:true,value:''});
  await page.locator('.home-hub').waitFor();
  assert.deepEqual(calls.map(c=>c.action),['status','status','preview','discard','status']);
  assert.deepEqual(errors,[]); assert.deepEqual(denied,[]);
  await context.close();
}

(async () => {
  const browser = await chromium.launch({headless:true,executablePath:cfg.browser,args:browserArgs});
  try { for (const sample of cfg.samples || [null]) await exercise(browser,sample); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


class PluginsWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = plugins_ui.PluginsBrowserTests
        cls.runtime.setUpClass()
        # Read only the static installed manifests. Lock and Shield state are supplied by the fixture.
        cls.catalog = capyplugins.dispatch("status", {}, {
            "unlocked": lambda: True, "shield_status": lambda: {"enabled": True, "healthy": True}})

    def exercise(self, width, samples=None):
        cfg = dict(browser=self.runtime.config["browser"], width=width, samples=samples, catalog=self.catalog,
                   web=str(plugins_ui.WEB), proof=os.getenv("CAPY_PLUGIN_PROOF"))
        result = subprocess.run([self.runtime.node, "-e", DRIVER], env=self.runtime.env, text=True,
                                input=json.dumps(cfg), capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_decision_shortcut_and_catalog_fallbacks(self):
        link = "?view=capyplugins&example=decision"
        self.exercise(320, [
            {"query": link, "selected": True},
            {"query": link, "selected": True, "missingModel": True},
            {"query": link, "missingTask": True},
            {"query": link, "selected": True, "unhealthy": True},
            {"query": link, "locked": True},
            {"query": "?view=capyplugins"},
            {"query": "?view=capyplugins&example=unknown&prompt=untrusted"},
            {"query": link + "&example=other"},
        ])

    def test_desktop_catalog_permissions_and_exact_preview(self):
        self.exercise(1280)

    def test_320px_catalog_permissions_and_exact_preview(self):
        self.exercise(320)


if __name__ == "__main__":
    unittest.main()
