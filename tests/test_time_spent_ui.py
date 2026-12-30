"""Week in review, in the real page: opened from Screen history, week paging, and opening History for an app."""
import json
import os
import subprocess
import unittest

import browser_fixture

SCRIPT = r"""
const {chromium} = require('playwright'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(0,'utf8'));
const pad = n => String(n).padStart(2,'0'), iso = d => `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`;
const monday = d => { d = new Date(d.getFullYear(), d.getMonth(), d.getDate()); d.setDate(d.getDate()-(d.getDay()+6)%7); return d; };
const plus = (d, n) => { d = new Date(d); d.setDate(d.getDate()+n); return d; };
function week(start, thisWeek) {
  const mins = thisWeek ? [412, 388, 455, 301, 129, 0, 0] : [350, 402, 377, 420, 260, 45, 0];
  return {start: iso(start), end: iso(plus(start, 6)), since: start/1000, until: plus(start, 7)/1000, this_week: thisWeek,
    minutes: mins.reduce((a,b)=>a+b), previous_minutes: thisWeek ? 1520 : 1622,
    days: mins.map((m,i)=>({date: iso(plus(start,i)), minutes: m})),
    apps: [["Google Chrome","Google Chrome",612],["VS Code","Code",498],["Slack","Slack",211],["Mail","Mail",130],
           ["Figma","Figma",98],["Terminal","Terminal",71],["Notes","Notes",46],["Zoom","zoom.us",40]]
      .map(([name, app, minutes]) => ({name, app, minutes, days: [0,0,0,0,0,0,0]})),
    other_apps_minutes: 9,
    sites: [["github.com",241],["mail.google.com",118],["docs.google.com",96],["news.ycombinator.com",52],["youtube.com",37],["linear.app",33]]
      .map(([site, minutes]) => ({site, minutes})),
    site_minutes: 577};
}
(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser,headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync','--no-proxy-server']});
  try {
    for (const scheme of cfg.shots ? ['light','dark'] : ['light']) {
      const page = await browser.newPage({viewport:{width:1150,height:cfg.shots?900:760},colorScheme:scheme,serviceWorkers:'block',
                                          deviceScaleFactor: cfg.shots ? 2 : 1});
      const get = s => page.locator(s), errors = [], weeks = [], days = [], timelines = [], files = new Set(fs.readdirSync(cfg.web));
      page.on('pageerror',e=>errors.push(String(e)));
      await page.addInitScript(()=>{ localStorage.mrBriefed=new Date().toLocaleDateString(); });
      await page.route('**/*', async route=>{
        const {hostname,pathname:p,searchParams:params} = new URL(route.request().url());
        if(hostname!=='capy.test')return route.abort();
        if(p==='/' || files.has(p.slice(1)))return route.fulfill({path:path.join(cfg.web,p==='/'?'index.html':p.slice(1))});
        if(p==='/api/history/week'){
          weeks.push(params.get('week'));
          const now = monday(new Date()), asked = params.get('week') ? monday(new Date(params.get('week')+'T12:00')) : now;
          return route.fulfill({json: week(asked, asked.getTime()===now.getTime())});
        }
        if(p==='/api/recap'){
          const day = params.get('day') || iso(new Date());
          days.push(params.get('day'));
          return route.fulfill({json:{date:day, today:day===iso(new Date()), previous:day, next:null, minutes:0, first:null, last:null,
            apps:[], other_apps_minutes:0, sites:[], worked_on:[], meetings:[], evening:{enabled:false, time:'18:00'}}});
        }
        if(p==='/api/timeline'){timelines.push(Object.fromEntries(params));return route.fulfill({json:[]});}
        if(p==='/api/status')return route.fulfill({json:{ui_version:1,shield:{enabled:true,healthy:true},lock:{locked:false},power:{},frames:10}});
        if(p==='/api/lock/status')return route.fulfill({json:{locked:false}});
        return route.fulfill({json:({'/api/hub/inbox':[],'/api/create/recent':[],'/api/meetings':[],'/api/clips':[],'/api/rewind':{frames:[],clips:[],meetings:[]},
          '/api/history/apps':[],'/api/history/sites':[]})[p] || {}});
      });
      await page.goto('http://capy.test/?view=home');
      await get('#appNav [data-nav=timeline]').click();
      await get('#historyWeek').click();
      await get('.ts-total').waitFor();
      assert.equal(weeks.at(-1), null);
      assert.match(await get('#tsRange').textContent(), /^This week/);
      assert.equal(await get('.ts-day').count(), 7);
      assert.equal(await get('[data-kind=apps] .ts-row').count(), 8);
      assert.match(await get('.ts-total').textContent(), /28h 5m.*active.*more than the week before/s);
      assert.ok(await get('[data-week="1"]').isDisabled());
      if (cfg.shots) {
        await page.screenshot({path: path.join(cfg.shots, `time-spent-${scheme}.png`), fullPage: true});
        await page.close();
        continue;
      }
      // Last week, then back to this week.
      await get('[data-week="-1"]').click();
      await page.waitForFunction(()=>!/This week/.test(document.querySelector('#tsRange')?.textContent||'x') && document.querySelector('.ts-total'));
      assert.equal(weeks.at(-1), iso(plus(monday(new Date()), -7)));
      assert.ok(!(await get('[data-week="1"]').isDisabled()));
      await get('[data-week="0"]').click();
      await page.waitForFunction(()=>/This week/.test(document.querySelector('#tsRange')?.textContent||''));
      // The switch shows one day, and Week goes back; a day's bar opens that day.
      await get('[data-review=day]').click();
      await get('#recapTitle').waitFor();
      assert.equal(await get('#workspaceTitle').textContent(), 'Day in review');
      await get('[data-review=week]').click();
      await get('.ts-day').first().waitFor();
      assert.equal(await get('#workspaceTitle').textContent(), 'Week in review');
      await get('.ts-day').first().click();
      await get('#recapTitle').waitFor();
      assert.equal(days.at(-1), iso(monday(new Date())));
      await get('[data-review=week]').click();
      await get('.ts-total').waitFor();
      assert.equal(weeks.at(-1), iso(monday(new Date())));
      // An app opens Screen history filtered to that app for the week.
      await get('[data-kind=apps] .ts-row').nth(1).click();
      await get('#historyTitle').waitFor();
      await page.waitForTimeout(100);
      const asked = timelines.at(-1), start = monday(new Date());
      assert.equal(asked.app, 'Code');
      assert.equal(Number(asked.since), start.getTime()/1000);
      assert.equal(Number(asked.until), plus(start,7).getTime()/1000);
      // Tools lists one page for both views.
      assert.equal(await get('#toolGroups [data-nav=timespent]').count(), 0);
      assert.equal(await get('#toolGroups [data-nav=recap]').count(), 1);
      assert.deepEqual(errors, []);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""


class TimeSpentUI(unittest.TestCase):
    def test_week_view_paging_and_history_link(self):
        runtime = browser_fixture.BrowserFixture
        runtime.setUpClass()
        config = dict(runtime.config, web=str(browser_fixture.WEB), shots=os.getenv("CAPY_TIME_SPENT_SHOTS"))
        result = subprocess.run([runtime.node, "-e", SCRIPT], input=json.dumps(config), text=True,
                                capture_output=True, timeout=90, env=runtime.env)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
