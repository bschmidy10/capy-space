"""Keyboard, reflow and recovery checks on the installed utility views, using in-memory responses."""
import json
from pathlib import Path
import subprocess
import unittest

import test_capyplugins_ui as plugins_ui


DRIVER = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');
const cfg = JSON.parse(fs.readFileSync(0, 'utf8'));

async function exercise(browser) {
  const page = await browser.newPage({offline:true, serviceWorkers:'block',
    viewport:{width:cfg.width, height:780}, forcedColors:cfg.forced ? 'active' : 'none'});
  page.setDefaultTimeout(5000);
  const network = [], errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', route => { network.push(route.request().url()); return route.abort(); });
  await page.setContent('<html data-theme="dark"><body><main id="main" tabindex="-1"></main></body></html>');
  await page.addStyleTag({content:cfg.css});
  await page.addStyleTag({path:path.join(cfg.web,'liquid.css')});
  for (const script of ['i18n','capyfind','capysend','capyplugins','scoreboard','shieldimage','capyshield'])
    await page.addScriptTag({path:path.join(cfg.web,script + '.js')});
  await page.clock.install();
  await page.evaluate(() => {
    window.main = document.querySelector('main');
    window.navRevision = 0;
    window.setNav = () => { ++navRevision; };
    window.mountWorkspaceFilters = () => {};  // saved filters live in app.js, which this fixture doesn't load
    window.esc = s => String(s ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
    window.openCapyUtility = id => { if (id !== 'capyplugins') throw Error(id); return showCapyPlugins(); };
    window.mountShieldClient = () => {};
    window.f = {calls:[], unexpected:[], fail:'', hold:'', root:'C:\\Synthetic', long:'Q'.repeat(150),
      peer:{key:'192.0.2.21:53317',alias:'Fixture receiver',fingerprint:'AA'.repeat(32)}};
    window.capyToolRequest = async (tool, action, body = {}) => {
      const op = tool + '/' + action;
      f.calls.push({op, body:structuredClone(body)});
      if (f.hold === op) {
        f.hold = '';
        await new Promise(resolve => { f.release = resolve; });
      }
      if (f.fail === op) throw Error('Synthetic read failed.');
      switch (op) {
        case 'find/resume': case 'find/status':
          return {roots:[f.root],phase:'idle',count:2,scanned:2,live:false};
        case 'find/search': {
          const name = (body.offset ? 'Second' : f.long) + '.txt';
          return {results:[{name,path:f.root+'\\'+name,size:512,mtime:1700000000}],next_offset:body.offset ? null : 1};
        }
        case 'find/browse':
          return {path:body.path,parent:'',folders:body.path ? [] : [f.root]};
        case 'send/status':
          return {running:!!f.listening,address:'192.0.2.10',port:53317,fingerprint:'BB'.repeat(32),inbox:f.root,
            interfaces:['192.0.2.10'],peers:[structuredClone(f.peer)],offer:structuredClone(f.offer ?? null)};
        case 'send/preview':
          return {selection:'fixture-only',peer:structuredClone(f.peer),size:1234};
        case 'plugins/status':
          return {local_plugins:[{id:'sports-scores',label:'Sports Scores',description:'Read cached scores.'}],
            plugins:[{id:'plan',label:'Meeting',requests:[{id:'agenda',label:'Agenda',request:'Prepare an agenda.'}]}],providers:[]};
        case 'plugins/sports-status': return {healthy:true,leagues:['nba'],feeds:{}};
        case 'plugins/sports-games': return {healthy:true,leagues:['nba'],feeds:{},games:[]};
        case 'shield/status': return {protection:{enabled:true,healthy:true},providers:[{id:'fixture',label:'Fixture',
          credential_env:'FIXTURE_CREDENTIAL',model:'demo',models:[{id:'demo',images:false}]}],library:[{id:'agenda',label:'Agenda',request:'Prepare an agenda.'}]};
        case 'shield/preview': return {provider:'Fixture',model:'demo',endpoint:'https://fixture.invalid/'+f.long,
          body:' {\n "input" : "Prepare an agenda." }\n',token:'public-demo',expires_in:120};
        case 'shield/discard': return {discarded:true};
        default: f.unexpected.push(op); throw Error('Unexpected utility operation ' + op);
      }
    };
  });

  const l = selector => page.locator(selector);
  const key = (selector, value='Enter') => l(selector).press(value);
  const focused = async selector => assert.ok(await l(selector).evaluate(el => el === document.activeElement), selector+' should have focus');
  const set = (field,value) => page.evaluate(([k,v]) => { f[k]=v; },[field,value]);
  const fit = async label => {
    const overflow = await page.evaluate(() => {
      const boxes = [document.documentElement,main,main.firstElementChild];
      return boxes.map(e => [e.tagName,e.scrollWidth,e.clientWidth]).filter(([,w,c]) => w>c+1);
    });
    assert.deepEqual(overflow,[],label+' should fit at '+cfg.width);
    const outside = await page.locator('main :is(button,input,select,textarea):visible').evaluateAll(nodes =>
      nodes.filter(el => {
        const box = el.getBoundingClientRect();
        return box.width && (box.left < -1 || box.right > innerWidth + 1);
      }).map(el => el.id || el.dataset.action || el.tagName));
    assert.deepEqual(outside,[],label+' has controls outside the viewport');
  };

  await set('fail','find/resume');
  await page.evaluate(() => showCapyFind());
  const retryFind = '#findRetry';
  assert.ok(await l('#findApply').isDisabled());
  await set('fail','');
  await key(retryFind);
  await focused('#findQuery');
  await key('#findQuery','ArrowDown');
  await focused('#findResults .mitem');
  assert.ok(await l('#findResults .mitem').evaluate(e => e.matches(':focus-visible') && getComputedStyle(e).outlineStyle !== 'none'));
  await fit('Find with a long path');
  await set('fail','find/search');
  await key('#findMore');
  assert.equal(await l('#findResults .mitem').count(),1);
  assert.ok(await l('#findMore').isEnabled());
  assert.match(await l('#findError').innerText(),/failed/);
  await set('fail','');
  await key('#findMore');
  assert.equal(await l('#findResults .mitem').count(),2);
  await focused('#findResults .mitem:last-child');
  await key('#findResults .mitem:last-child','ArrowUp');
  await key('#findResults .mitem:first-child','Control+k');
  await focused('#findQuery');
  await key('#findScope summary');
  await set('fail','find/browse');
  await key('#findBrowse');
  assert.equal(await l('#findResults .mitem').count(),2);
  await set('fail','');
  await key('#findBrowse');
  await focused('#findFolders');
  await key('#findInto');
  assert.ok(await l('#findInto').isDisabled());
  await key('#findAdd');
  await focused('#findApply');
  assert.equal(await l('#findRoots').inputValue(),'C:\\Synthetic');
  assert.equal(await l('#findError').innerText(),'');
  await set('hold','find/search');
  await key('#findQuery');
  await page.waitForFunction(() => !!f.release);
  await l('#findMode').selectOption('semantic');
  await l('#findQuery').fill('fictional project notes');
  await page.evaluate(() => { f.release(); delete f.release; });
  assert.equal(await l('#findResults .mitem').count(),0);
  assert.ok(await l('#findSort').isDisabled());
  await key('#findQuery');
  assert.equal(await l('#findResults .mitem').count(),1);

  const action = name => '[data-action="'+name+'"]';
  await set('fail','send/status');
  await page.evaluate(() => showCapySend());
  assert.ok(await l(action('connect')).isDisabled());
  assert.ok(await l(action('preview')).isDisabled());
  await set('fail','');
  await key(action('retry'));
  await focused('#capy-send h1');
  await l('[data-address]').fill('192.0.2.21');
  await l('[data-peer-port]').fill('70000');
  assert.ok(await l(action('connect')).isDisabled());
  await l('[data-peer-port]').fill('53317');
  assert.ok(await l(action('connect')).isEnabled());
  const input = l('[data-path]');
  const file = 'C:\\Synthetic\\'+'X'.repeat(100)+'.txt';
  await input.fill(file);
  await set('hold','send/preview');
  await key(action('preview'));
  await page.waitForFunction(() => typeof f.release === 'function');
  await input.fill('C:\\Synthetic\\Other.txt');
  await input.fill(file);
  await page.evaluate(() => { f.release(); delete f.release; });
  await page.waitForFunction(() => !document.querySelector('[data-action=preview]').disabled);
  assert.ok(await l('[data-review]').isHidden());
  await key(action('preview'));
  await focused('[data-review] h3');
  assert.ok(await l('[data-review] h3').evaluate(el => el.matches(':focus-visible') && getComputedStyle(el).outlineWidth === '2px'));
  assert.equal(await l('[data-review] code').textContent(),'AA'.repeat(32));
  await fit('Send reviewing a full fingerprint');
  await key('[data-review] h3','Tab');
  await focused(action('send'));
  await key(action('send'),'Tab');
  await focused(action('dismiss'));
  await key(action('dismiss'));
  await focused('[data-path]');
  assert.ok(await l('[data-review]').isHidden());
  await set('listening',true);
  await page.evaluate(() => { f.offer={id:'offer-a',state:'pending',alias:'Fixture sender',address:'192.0.2.22',
    fingerprint:'DD'.repeat(32),files:[{name:'<img src=x>.txt',size:512}]}; });
  await key(action('preview'));
  assert.match(await l('[data-offer]').innerText(),/<img src=x>\.txt/);
  assert.equal(await l('[data-offer] img').count(),0);
  await l(action('accept')).focus();
  await page.clock.runFor(1810);
  await focused(action('accept'));
  await page.evaluate(() => { f.oldAccept = document.activeElement; f.offer.id='offer-b'; });
  await page.clock.runFor(1810);
  assert.equal(await page.evaluate(() => f.oldAccept.isConnected),false);
  assert.equal(await l(action('accept')).getAttribute('data-transfer'),'offer-b');
  await page.evaluate(() => { f.peer.fingerprint='CC'.repeat(32); });
  await page.clock.runFor(1810);
  assert.ok(await l('[data-review]').isHidden(), 'Peer identity changed');
  await set('fail','send/status');
  await page.clock.runFor(1810);
  assert.ok(await l(action('retry')).isVisible());
  assert.ok(await l(action('preview')).isDisabled());
  await set('fail',''); await key(action('retry'));
  await set('hold','send/preview');
  await key(action('preview'));
  await page.waitForFunction(() => !!f.release);
  const before = await page.evaluate(() => { main.replaceChildren(); const n=f.calls.length; f.release(); return n; });
  await page.clock.runFor(4000);
  assert.equal(await page.evaluate(() => f.calls.length),before);

  await set('fail','plugins/status');
  await page.evaluate(() => showCapyPlugins());
  assert.match(await l('#plugin-status').innerText(),/failed/);
  await set('fail',''); await key('#plugin-retry');
  await focused('#plugin-title');
  assert.ok(await l('#plugin-title').evaluate(el => el.matches(':focus-visible') && getComputedStyle(el).outlineWidth === '2px'));
  assert.ok(await l('#plugin-provider').isHidden());
  await key('#plugin-cloud');
  assert.match(await l('#plugin-status').innerText(),/No cloud providers/);
  assert.ok(await l('#plugin-preview').isDisabled());
  await fit('Plugin selection');
  await key('#plugin-back');
  await focused('#plugin-cloud');
  const sports = '[data-plugin="sports-scores"]';
  await set('fail','plugins/sports-status');
  await key(sports);
  assert.ok(await l('[data-apply]').isDisabled());
  await set('fail',''); await key('[data-retry]');
  await focused('fieldset input[value=nfl]');
  assert.ok(await l('input[value=nba]').isChecked());
  await key('input[value=nfl]','Space');
  await set('fail','plugins/sports-settings');
  await key('[data-apply]');
  assert.ok(await l('[data-apply]').isDisabled());
  await focused('[data-retry]');
  await set('fail',''); await key('[data-retry]');
  assert.ok(!(await l('input[value=nfl]').isChecked()));
  assert.ok(await l('input[value=nba]').isChecked());
  await fit('Sports subscription and cached scores');
  await key('[data-back]');
  await focused(sports);

  await set('fail','shield/status');
  await page.evaluate(() => showCapyShield());
  assert.match(await l('#shield-policy').innerText(),/unavailable/);
  assert.ok(await l('#shield-confirm').isDisabled());
  await set('fail','');
  await key('#shield-status-retry');
  await focused('#shield-text');
  assert.ok(await l('#shield-status-retry').isHidden());
  await key('#shield-library summary');
  await l('#shield-provider').selectOption('fixture');
  await l('#shield-request').selectOption('agenda');
  await key('#shield-preview');
  await focused('#shield-destination');
  assert.ok(await l('#shield-destination').evaluate(el => el.matches(':focus-visible') && getComputedStyle(el).outlineWidth === '2px'));
  await key('#shield-destination','Tab');
  await focused('#shield-wire');
  assert.equal(await l('#shield-wire').textContent(),' {\n "input" : "Prepare an agenda." }\n');
  await fit('Shield with an exact request and long destination');
  await key('#shield-wire','Tab');
  await focused('#shield-confirm');
  await page.clock.fastForward(121000);
  assert.ok(await l('#shield-confirm').isHidden());
  assert.ok(await l('#shield-confirm').isDisabled());
  await focused('#shield-preview');
  assert.match(await l('#shield-export-status').innerText(),/expired/);
  await key('#shield-preview'); await key('#shield-dismiss');
  await focused('#shield-preview');
  const calls = await page.evaluate(() => f.calls);
  assert.equal(calls.filter(c=>c.op==='shield/discard').length,2);
  assert.equal(calls.filter(c=>c.op==='plugins/sports-settings').length,1);
  assert.deepEqual(await page.evaluate(()=>f.unexpected),[]);
  assert.deepEqual(network,[]); assert.deepEqual(errors,[]);
  await page.close();
}

(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser,headless:true,args:[
    '--disable-background-networking','--disable-component-update','--disable-sync',
    '--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND']});
  try { await exercise(browser); } finally { await browser.close(); }
})().catch(e => {console.error(e); process.exitCode=1;});
"""


class UtilityWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = plugins_ui.PluginsBrowserTests
        cls.runtime.setUpClass()

    def exercise(self, width, forced=False):
        config = dict(self.runtime.config, width=width, forced=forced,
                      web=str(Path(self.runtime.config["script"]).parent))
        result = subprocess.run([self.runtime.node, "-e", DRIVER], env=self.runtime.env, text=True,
                                input=json.dumps(config), capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_desktop_keyboard_and_recovery(self):
        self.exercise(1280)

    def test_narrow_keyboard_and_reflow(self):
        self.exercise(320)

    def test_narrow_forced_colors(self):
        self.exercise(390, forced=True)


if __name__ == "__main__":
    unittest.main()
