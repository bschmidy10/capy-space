"""Projects, People and Day in review in the real page: navigation, a scoped question, adding items, a person's page,
the recap and its evening switch, and Add to project from a screenshot."""
import json
import os
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture

SCRIPT = r"""
const {chromium} = require('playwright'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(0,'utf8'));
const now = Date.now()/1000, H = 3600, D = 86400;
const pad = n => String(n).padStart(2,'0'), iso = d => `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`;
const today = iso(new Date()), yesterday = iso(new Date(Date.now() - D*1000));
const items = [
  {id:'i1', kind:'chat', ref:{id:'a'.repeat(32)}, label:'Pricing options for the Q1 launch', added:now-H, available:true},
  {id:'i2', kind:'file', ref:{id:4, path:'/Users/me/Documents/Q1 launch plan.pdf'}, label:'Q1 launch plan.pdf', added:now-2*H, ts:now-3*D, available:true},
  {id:'i3', kind:'moment', ref:{id:5, ts:now-D}, label:'#launch – Slack', app:'Slack', ts:now-D, added:now-3*H, available:true},
  {id:'i4', kind:'meeting', ref:{id:'b'.repeat(12)}, label:'Launch go/no-go', ts:now-2*D, added:now-4*H, available:true},
  {id:'i5', kind:'clip', ref:{id:9}, label:'Launch date moved to Feb 3', app:'Notes', ts:now-5*D, added:now-5*H, available:false},
];
const project = {id:'p'.repeat(12).replace(/p/g,'1'), name:'Q1 launch', created:now-9*D, updated:now-H, count:items.length, items,
  counts:{chat:1, file:1, moment:1, clip:1, meeting:1}};
const projectsList = [{...project, items:5}, {id:'2'.repeat(12), name:'Hiring', created:now-20*D, updated:now-4*D, items:2,
  counts:{chat:0, file:2, moment:0, clip:0, meeting:0}}];
const peopleList = [{name:'Dana Lee', email:'dana@acme.com', meetings:6, last:now-D},
  {name:'Sam Ortiz', email:'', meetings:3, last:now-4*D}, {name:'Priya Natarajan', email:'priya@acme.com', meetings:1, last:now-12*D}];
const dana = {name:'Dana Lee', email:'dana@acme.com', last:now-D,
  meetings:[{id:'b'.repeat(12), title:'Launch go/no-go', started:now-D, duration:1800, summary:'Agreed to ship Feb 3 if QA signs off.'},
            {id:'c'.repeat(12), title:'1:1 with Dana', started:now-8*D, duration:1500, summary:'Talked through hiring.'}],
  promises:[{id:'d'.repeat(12), task:'Send Dana the revised deck', due:'', due_label:'due Friday', status:'new', source:{label:'Slack'}},
            {id:'e'.repeat(12), task:'Book the launch room', due:'', due_label:'', status:'done', source:{label:'Launch go/no-go'}}],
  their_promises:[{task:'Send the QA sign-off', due:'Thursday', meeting:'b'.repeat(12), meeting_title:'Launch go/no-go', started:now-D}],
  messages:[{id:5, ts:now-D, app:'Slack', title:'#launch', snippet:'[[Dana Lee]]: can you send the revised deck before Friday?'},
            {id:6, ts:now-3*D, app:'Gmail', title:'Re: Launch plan', snippet:'From [[Dana Lee]] — looks good, one comment on pricing'}],
  messages_available:true};
function recapFor(day) {
  const isToday = day === today;
  return {date:day, today:isToday, previous:yesterday, next:isToday ? null : today, minutes:412, since:0, until:0,
    first:now-9*H, last:now-H,
    apps:[['VS Code','Code',168],['Google Chrome','Google Chrome',121],['Slack','Slack',64],['Zoom','zoom.us',38]].map(([name,app,minutes])=>({name,app,minutes})),
    other_apps_minutes:21, sites:[{site:'docs.google.com', minutes:52},{site:'github.com', minutes:41}],
    worked_on:[{app:'VS Code', raw_app:'Code', title:'organize.js — capy-space', minutes:96, first:now-8*H},
               {app:'Google Chrome', raw_app:'Google Chrome', title:'Q1 launch plan – Google Docs', minutes:44, first:now-6*H},
               {app:'Slack', raw_app:'Slack', title:'#launch', minutes:23, first:now-5*H}],
    meetings:[{id:'b'.repeat(12), title:'Launch go/no-go', started:now-4*H, duration:1800, summary:'Agreed to ship Feb 3 if QA signs off.', actions:3}],
    promises_made:[{id:'d'.repeat(12), task:'Send Dana the revised deck', due_label:'due Friday', status:'new', source:{label:'Slack'}}],
    promises_due:[{id:'f'.repeat(12), task:'Review the pricing page', due_label:'overdue', status:'new', source:{label:'Mail'}}],
    headline:'', evening:{enabled:false, time:'18:00'}};
}
(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser,headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync','--no-proxy-server']});
  try {
    for (const scheme of cfg.shots ? ['light','dark'] : ['light']) {
      const page = await browser.newPage({viewport:{width:1180,height:cfg.shots?940:800},colorScheme:scheme,serviceWorkers:'block',
                                          deviceScaleFactor: cfg.shots ? 2 : 1});
      const get = s => page.locator(s), errors = [], posts = [], asked = [], files = new Set(fs.readdirSync(cfg.web));
      const shot = name => cfg.shots && page.screenshot({path: path.join(cfg.shots, `${name}-${scheme}.png`), fullPage: true});
      page.on('pageerror',e=>errors.push(String(e)));
      await page.addInitScript(()=>{ localStorage.mrBriefed=new Date().toLocaleDateString(); localStorage.mrOnboarded='1'; });
      await page.route('**/*', async route=>{
        const req = route.request(), {hostname,pathname:p,searchParams:params} = new URL(req.url());
        if(hostname!=='capy.test')return route.abort();
        if(p==='/' || files.has(p.slice(1)))return route.fulfill({path:path.join(cfg.web,p==='/'?'index.html':p.slice(1))});
        if(req.method()==='POST'){
          const body = JSON.parse(req.postData()||'{}');
          posts.push([p, body]);
          if(p.endsWith('/ask')) { await new Promise(r=>setTimeout(r,150));
            return route.fulfill({json:{answer:'The launch moved to **February 3**, pending QA sign-off [1]. Dana owns the sign-off [2].',
              sources:[{n:1, kind:'meeting', label:'Launch go/no-go', item:'i4'},{n:2, kind:'moment', label:'#launch – Slack', item:'i3'}],
              used:4, unavailable:1}}); }
          if(p==='/api/projects/create') return route.fulfill({json:{id:'3'.repeat(12), name:body.name, items:0, counts:{}}});
          return route.fulfill({json:{ok:true}});
        }
        if(p==='/api/projects') return route.fulfill({json:{projects:projectsList}});
        if(p===`/api/projects/${project.id}`) return route.fulfill({json:project});
        if(p==='/api/people') return route.fulfill({json:{people:peopleList}});
        if(p==='/api/people/person'){ asked.push(params.get('name')); return route.fulfill({json:dana}); }
        if(p==='/api/recap'){ asked.push('recap:'+(params.get('day')||'')); return route.fulfill({json:recapFor(params.get('day')||today)}); }
        if(p==='/api/chat-archive') return route.fulfill({json:[{id:'a'.repeat(32), title:'Pricing options for the Q1 launch', saved_at:now-H},
          {id:'c'.repeat(32), title:'Launch email draft', saved_at:now-D}]});
        if(/^\/api\/meetings\/[0-9a-f]{12}$/.test(p)) return route.fulfill({json:{id:p.slice(-12), title:'Launch go/no-go', started:now-D,
          duration:1800, status:'done', segments:[], speakers:{}, sources:'both',
          notes:{summary:'Agreed to ship Feb 3 if QA signs off.', key_points:[], decisions:[], action_items:[]}}});
        if(p==='/api/frame/5') return route.fulfill({json:{id:5, ts:now-D, app:'Slack', title:'#launch', text:'Dana Lee: …', prev:null, next:null}});
        if(p.startsWith('/img/')) return route.fulfill({status:404, body:''});
        if(p==='/api/status')return route.fulfill({json:{ui_version:1,shield:{enabled:true,healthy:true},lock:{locked:false},power:{},frames:10}});
        if(p==='/api/lock/status')return route.fulfill({json:{locked:false}});
        return route.fulfill({json:({'/api/hub/inbox':[],'/api/create/recent':[],'/api/meetings':[],'/api/clips':[],'/api/rewind':{frames:[],clips:[],meetings:[]},
          '/api/history/apps':[],'/api/history/sites':[],'/api/timeline':[]})[p] || {}});
      });
      await page.goto('http://capy.test/?view=home');

      // Projects: the list, then one project.
      await get('#appNav [data-nav=projects]').click();
      await get('.org-card').first().waitFor();
      assert.equal(await get('#workspaceTitle').textContent(), 'Projects');
      assert.equal(await get('.org-card').count(), 2);
      assert.match(await get('.org-card').first().textContent(), /Q1 launch.*1 chat · 1 file · 1 screenshot · 1 clip · 1 meeting/s);
      await shot('projects-list');
      await get('.org-card').first().click();
      await get('#projectItems .org-group').first().waitFor();
      assert.equal(await get('#projectTitle').textContent(), 'Q1 launch');
      assert.equal(await get('#projectItems .org-group').count(), 5);
      assert.equal(await get('.org-row.gone [data-open]').isDisabled(), true);
      await get('#projectQuestion').fill('When is the launch now?');
      await get('#projectAsk button').click();
      await get('.org-chip').first().waitFor();
      assert.deepEqual(posts.at(-1), [`/api/projects/${project.id}/ask`, {question:'When is the launch now?'}]);
      assert.match(await get('.org-a').innerHTML(), /<strong>February 3<\/strong>/);
      assert.match(await get('.org-basis').textContent(), /4 items.*1 item is no longer available/s);
      assert.equal(await get('.org-chip').count(), 2);
      await shot('project');
      // A source chip opens that meeting.
      await get('.org-chip').first().click();
      await page.waitForFunction(()=>document.body.dataset.workspace==='meetings');
      await page.evaluate(id=>showProject(id), project.id);
      await get('#projectItems .org-group').first().waitFor();
      // Add to project: search saved chats and add one.
      await get('[data-add]').click();
      await get('.org-picker .org-results li').first().waitFor();
      assert.equal(await get('.org-picker [data-n="0"]').isDisabled(), true);  // already in the project
      await get('.org-picker [data-n="1"]').click();
      await page.waitForFunction(()=>document.querySelector('.org-picker [data-n="1"]').textContent==='Added');
      assert.equal(posts.at(-1)[0], `/api/projects/${project.id}/add`);
      assert.deepEqual({...posts.at(-1)[1], meta:undefined}, {kind:'chat', ref:{id:'c'.repeat(32)}, label:'Launch email draft', meta:undefined});
      if (cfg.shots) await shot('project-add');
      await get('.org-picker [data-close]').click();

      // People: the list filters as you type, and a person's page.
      await get('#appNav [data-nav=people]').click();
      await get('.people-cards li').first().waitFor();
      assert.equal(await get('.people-cards li').count(), 3);
      await get('#peopleQuery').fill('pri');
      assert.equal(await get('.people-cards li:not([hidden])').count(), 1);
      await get('#peopleQuery').fill('');
      await shot('people');
      await get('.people-cards [data-person="Dana Lee"]').click();
      await get('#ps-msg').waitFor();
      assert.equal(asked.at(-1), 'Dana Lee');
      assert.equal(await get('#personTitle').textContent(), 'Dana Lee');
      assert.equal(await get('[data-meeting]').count(), 3);
      assert.match(await get('#ps-their').textContent(), /Dana promised/);
      assert.equal(await get('.org-snippet mark').count(), 2);
      await shot('person');
      await get('[data-done]').click();
      await page.waitForFunction(()=>!document.querySelector('[data-done]'));
      assert.deepEqual(posts.at(-1), [`/api/promises/${'d'.repeat(12)}/done`, {}]);

      // Day in review, from the tool list; the previous day, and the evening switch.
      await page.evaluate(()=>openShellDestination('recap'));
      await get('.recap .ts-total').waitFor();
      assert.equal(await get('#workspaceTitle').textContent(), 'Day in review');
      assert.match(await get('#recapDate').textContent(), /^Today/);
      assert.equal(await get('.recap [data-day="next"]').isDisabled(), true);
      assert.match(await get('.recap .ts-total').textContent(), /6h 52m/);
      await shot('recap');
      await get('#recapEvening').check();
      await page.waitForFunction(()=>/On\./.test(document.querySelector('.recap-evening [role=status]').textContent));
      assert.deepEqual(posts.at(-1), ['/api/prefs/all', {recap_evening:true}]);
      await get('.recap [data-day="prev"]').click();
      await page.waitForFunction(()=>!/^Today/.test(document.querySelector('#recapDate')?.textContent||'Today'));
      assert.equal(asked.at(-1), 'recap:'+yesterday);
      assert.equal(await get('#toolGroups [data-nav=recap]').count(), 1);

      // A screenshot in the viewer goes into a project.
      await page.evaluate(()=>openViewer(5));
      await get('#vproject').click();
      await get('.org-choose [data-pid]').first().waitFor();
      await get('.org-choose [data-pid]').first().click();
      await page.waitForFunction(()=>document.querySelector('.org-choose [role=status]').textContent==='Added.');
      assert.equal(posts.at(-1)[0], `/api/projects/${project.id}/add`);
      assert.deepEqual(posts.at(-1)[1].ref, {id:5, ts:now-D});
      assert.equal(posts.at(-1)[1].kind, 'moment');
      assert.deepEqual(errors, []);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""


class OrganizeUI(unittest.TestCase):
    def test_projects_people_and_day_in_review(self):
        runtime = browser_fixture.PluginsBrowserTests
        runtime.setUpClass()
        config = dict(runtime.config, web=str(browser_fixture.WEB), shots=os.getenv("CAPY_ORGANIZE_SHOTS"))
        result = subprocess.run([runtime.node, "-e", SCRIPT], input=json.dumps(config), text=True,
                                capture_output=True, timeout=120, env=runtime.env)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
