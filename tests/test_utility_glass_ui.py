"""Exercise the linked material stylesheet on actual utility DOM in an offline browser."""
import json
from pathlib import Path
import subprocess
import unittest

import test_capyplugins_ui as plugins_ui


CHECK = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');
const cfg = JSON.parse(fs.readFileSync(0, 'utf8'));
const origin = 'http://127.0.0.1:43932';
const web = name => fs.readFileSync(path.join(cfg.web, name), 'utf8');
const index = web('index.html');
const link = index.match(/<link\b[^>]*href="\/liquid\.css"[^>]*>/i);
assert.ok(link, 'Missing linked material stylesheet');
const documentHTML = '<!doctype html><html data-theme="dark"><head><style>' + cfg.css +
  '</style>' + link[0] + '</head><body><main id="main"></main></body></html>';

(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser, headless:true, args:[
    '--disable-background-networking','--disable-component-update','--disable-sync',
    '--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND']});
  try {
    const page = await browser.newPage({offline:true, serviceWorkers:'block', viewport:{width:390,height:820}});
    // Start from full transparency whatever the host's setting is (macOS CI machines report Reduce Transparency).
    await (await page.context().newCDPSession(page)).send('Emulation.setEmulatedMedia',
      {features:[{name:'prefers-reduced-transparency', value:'no-preference'}]});
    const unexpected = [], errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
      if (route.request().url() === origin + '/') return route.fulfill({contentType:'text/html',body:documentHTML});
      if (route.request().url() === origin + '/liquid.css') return route.fulfill({contentType:'text/css',body:web('liquid.css')});
      unexpected.push(route.request().url());
      return route.abort();
    });
    const sheet = page.waitForResponse(origin + '/liquid.css');
    await page.goto(origin);
    assert.match((await sheet).headers()['content-type'], /^text\/css/);
    await page.addScriptTag({content:web('capysend.js')});
    await page.evaluate(async () => {
      window.main = document.querySelector('main');
      window.esc = String;
      window.setNav = () => {};
      const peer = {alias:'Fixture receiver',key:'fixture',fingerprint:'00:FF'};
      window.capyToolRequest = async (tool, action) => {
        if (tool === 'send' && action === 'status') return {running:false,interfaces:['192.0.2.10'],peers:[peer]};
        if (tool === 'send' && action === 'preview') return {selection:'fixture',size:24,peer};
        throw Error('Unexpected utility operation');
      };
      await showCapySend();
    });
    assert.equal(await page.locator('[data-review]').isVisible(),false);
    await page.locator('[data-path]').fill('C:\\Fixture\\Note.txt');
    await page.locator('[data-action=preview]').click();
    await page.getByRole('button', {name:'Send this file'}).waitFor();
    for (const reduced of [false,true]) {
      const actual = await page.evaluate(reduced => {
        if (reduced) document.documentElement.dataset.transparency = 'reduced';
        return ['.glass-surface','.glass-inset','[data-review]'].map((sel,i) => {
          const style = getComputedStyle(document.querySelector(sel));
          const probe = document.createElement('span');
          probe.style.backgroundColor = 'var(--space-' + ['glass','inset','glass-raised'][i] + ')';
          document.body.append(probe);
          const expected = getComputedStyle(probe).backgroundColor;
          probe.remove();
          return {expected,bg:style.backgroundColor,sheen:style.backgroundImage};
        });
      }, reduced);
      for (const {bg,expected} of actual) assert.equal(bg,expected);
      assert.equal(actual[0].sheen === 'none',reduced);
      assert.equal(actual[2].sheen === 'none',reduced);
    }
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
    await page.locator('[data-path]').fill('');
    assert.equal(await page.locator('[data-review]').isVisible(),false);
    assert.deepEqual(unexpected,[]);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e => {console.error(e); process.exitCode=1;});
"""


class UtilityMaterialTests(unittest.TestCase):
    def test_transfer_review_uses_linked_theme(self):
        browser = plugins_ui.PluginsBrowserTests
        browser.setUpClass()
        config = dict(browser.config, web=str(Path(browser.config["script"]).parent))
        result = subprocess.run([browser.node, "-e", CHECK], env=browser.env, text=True,
                                input=json.dumps(config), capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
