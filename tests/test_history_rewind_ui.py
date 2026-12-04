"""History and its dock share one view and one Windows Hello boundary."""
import json
import os
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture


FIXTURE = r"""
const {chromium} = require('playwright'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(0,'utf8'));
(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser,headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync','--no-proxy-server']});
  try {
    const page = await browser.newPage({viewport:{width:1150,height:760},colorScheme:'dark',serviceWorkers:'block'});
    const get = s => page.locator(s), errors = [], files = new Set(fs.readdirSync(cfg.web));
    page.on('pageerror',e=>errors.push(String(e)));
    let count = 100, locked = false, failIndex = false, indexReads = 0, onRead, release;
    const start = Date.UTC(2026,10,28,13)/1000 + .123456;
    const items = Array.from({length:100},(_,i)=>({id:i+1,ts:start+i*120,
      app:i%5<3?'Notes.exe':'Sketch.exe',title:i%5<3?'Project notes':'Color study'}));
    const questions = [], unlocks = [], lockChecks = [], fullImages = [], invalidImages = [];
    let reply = {}, questionStatus = 200, holdQuestion, releaseQuestion, replaceFrame = false;
    let frameStatus = 200, holdDetail, releaseDetail;
    await page.addInitScript(()=>{
      localStorage.mrBriefed=new Date().toLocaleDateString();
      // Let an already-started synthetic response complete even after the caller aborts.
      const original=window.fetch;
      window.fetch=(url, options)=>{
        if (String(url).startsWith('/api/frame/') && options?.signal) {
          const {signal, ...transport}=options;
          signal.addEventListener('abort',()=>window.fixtureCancels=(window.fixtureCancels||0)+1);
          return original(url,transport);
        }
        return original(url,options);
      };
    });
    await page.route('**/*', async route=>{
      const {hostname,pathname:p,searchParams:params} = new URL(route.request().url());
      if(hostname!=='capy.test')return route.abort();
      if(p==='/' || files.has(p.slice(1)))return route.fulfill({path:path.join(cfg.web,p==='/'?'index.html':p.slice(1))});
      if(p.startsWith('/img/')) {
        if (!p.endsWith('_t')) fullImages.push([p, params.get('captured_at')]);
        const n=Number(p.match(/\d+/)[0]), c=n%5<3?'#b8c5d3':'#b2bed0';
        if(params.get('captured_at')!==String(items[n-1].ts)){
          invalidImages.push(route.request().url());
          return route.fulfill({status:409,body:''});
        }
        return route.fulfill({contentType:'image/svg+xml',body:
          '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 160"><rect width="300" height="160" fill="'+c+'"/><rect x="22" y="16" rx="5" width="256" height="129" fill="#f1f2f4"/>'+
          (n===4 ? '<text x="37" y="44" font-family="sans-serif" font-size="16" fill="#27304a">Cover review</text><rect x="38" y="57" width="28" height="34" rx="2" fill="#484c8d"/><text x="38" y="115" font-family="sans-serif" font-size="11" fill="#27304a">Decision: print the indigo cover.</text>'
                 : '<rect x="37" y="35" width="83" height="7" rx="3" fill="#374d67"/><path d="M37 62h193m-193 15h148m-148 15h173" stroke="#a8b2bf" stroke-width="5"/>')+'</svg>'});
      }
      const shield={enabled:true,healthy:true}, rows=items.slice(0,count);
      if(p==='/api/status')return route.fulfill({json:{ui_version:1,shield,lock:{locked},power:{},frames:count}});
      if(p==='/api/lock/status'){
        lockChecks.push(route.request().method());
        return route.fulfill({json:{locked}});
      }
      if(p==='/api/rewind'){
        indexReads++;
        if(onRead){onRead();onRead=null;await new Promise(resolve=>{release=resolve;});}
        if(failIndex)return route.fulfill({status:503,json:{error:'fixture'}});
        return route.fulfill({json:{frames:rows.map(f=>[f.id,f.ts,f.app]),clips:[[1,start+60]],meetings:[{start,end:start+400}]}});
      }
      if(p==='/api/timeline')return route.fulfill({json:rows.filter(f=>f.ts<Number(params.get('before')||Infinity)).reverse().slice(0,96)});
      if(p==='/api/search')return route.fulfill({json:[items[7],items[23]]});
      if(p.endsWith('/question')){
        const req=route.request(), frame=items[Number(p.split('/')[3])-1];
        questions.push({path:p,method:req.method(),body:req.postDataJSON(),csrf:req.headers()['x-myrecall']});
        if(holdQuestion){holdQuestion();holdQuestion=null;await new Promise(resolve=>releaseQuestion=resolve);}
        return route.fulfill({status:questionStatus,json:{frame_id:frame.id,captured_at:frame.ts,
          answer:'The team chose the indigo cover.',quote:'Decision: print the indigo cover.',source:'text',...reply}});
      }
      if(p.startsWith('/api/frame/')){
        const id=Number(p.split('/').pop()), f=items[id-1];
        if(holdDetail){holdDetail();holdDetail=null;await new Promise(resolve=>releaseDetail=resolve);}
        return route.fulfill({status:frameStatus,json:{...f,ts:f.ts+(replaceFrame ? .25 : 0),
          text:'Decision: print the indigo cover.',prev:id>1?id-1:null,next:id<count?id+1:null}});
      }
      if(p==='/api/unlock')unlocks.push(p);
      if(p==='/api/delete')return route.fulfill({json:{deleted:1}});
      return route.fulfill({json:({'/api/hub/inbox':[],'/api/create/recent':[],'/api/meetings':[],'/api/clips':[],'/api/shield/status':shield})[p] || {}});
    });
    await page.goto('http://capy.test/?view=home');
"""

REWIND = r"""
    assert.equal(await get('#toolGroups [data-nav=rewind]').count(),0);
    await get('#appNav [data-nav=timeline]').click(); await get('#rwr').waitFor();
    assert.equal(await get('.history-list .card').count(),96);
    assert.equal(await get('#rwr').inputValue(),'99');
    async function dockInView() {
      const rect=await get('.rewind-dock').boundingBox(), screen=page.viewportSize();
      assert.ok(rect.y>=0 && rect.y+rect.height<=screen.height && rect.y+rect.height>=screen.height-30,JSON.stringify(rect));
    }
    await dockInView();
    await get('#rwr').press('Home'); await get('#rwr').press('ArrowRight');
    assert.equal(await get('#rwimg').getAttribute('src'),'/img/2_t?captured_at='+items[1].ts);
    await get('.history-list .card[data-id="2"][aria-current=true]').waitFor();
    assert.equal(await get('.history-list .card[data-id="2"] img').getAttribute('src'),
      '/img/2_t?captured_at='+items[1].ts);
    assert.ok(await get('.history-list .card').count()<96);
    await get('#rwopen').click(); await get('#viewer.open').waitFor();
    assert.equal(await get('#vimg').getAttribute('src'),'/img/2?captured_at='+items[1].ts);
    await get('#vclose').click();
    await get('summary[aria-label="Search the timeline"]').click();
    await get('#rwq').fill('notes'); await get('#rwnext:enabled').waitFor();
    await get('#rwnext').click(); assert.equal(await get('#rwr').inputValue(),'7');
    await get('summary[aria-label="Search the timeline"]').click();
    await get('#rwplay').click(); await page.waitForFunction(()=>Number(document.querySelector('#rwr').value)>7);
    await get('#rwplay').click();
    await get('#rwr').press('End');
    await get('.history-list .card[data-id="100"][aria-current=true]').waitFor();
    const selected=await get('#rwr').inputValue();
    await get('#more').click(); await page.waitForFunction(()=>document.querySelectorAll('.history-list .card').length===100);
    assert.equal(await get('#rwr').inputValue(),selected);assert.equal(indexReads,1);
    await page.evaluate(()=>window.scrollTo(0,0)); await dockInView();
    if(cfg.proof) await page.screenshot({path:cfg.proof});
    await page.setViewportSize({width:360,height:700}); await dockInView();
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    locked=true;await page.evaluate(()=>refreshStatus()); await get('#historyUnlock').waitFor();
    assert.equal(await get('#rwr,.history-list .card').count(),0);
    locked=false; count=1;await get('#historyUnlock').click();await get('#rwplay:disabled').waitFor();
    await dockInView();
    count=0;await page.goto('http://capy.test/?view=rewind');await page.getByText(/No snapshots yet/).waitFor();
    assert.equal(await get('#rwr').count(),0);assert.equal(await get('#appNav [data-nav=timeline].on').count(),1);
    await page.setViewportSize({width:1150,height:760});
    count=2;failIndex=true;await get('#appNav [data-nav=timeline]').click();await page.getByRole('button',{name:'Reload Rewind'}).waitFor();
    assert.equal(await get('.history-list .card').count(),2);
    failIndex=false;const pending=new Promise(resolve=>onRead=resolve);await page.getByRole('button',{name:'Reload Rewind'}).click();await pending;
    await get('#homeBtn').click();release();await get('#hubq').waitFor();
    assert.equal(await get('.rewind-dock').count(),0);
"""

MOMENT = r"""
    count=4;
    const history=()=>get('#appNav [data-nav=timeline]').click();
    const panel=get('#momentAsk'), entry=panel.locator('summary'), input=get('#momentQuestion');
    const evidence=get('#momentEvidence'), answer=get('#momentAnswer'), source=get('#momentSource');
    async function ask(q='Which cover did the team choose?'){
      if(!await panel.evaluate(el=>el.open))await entry.click();
      await input.fill(q);
      await input.press('Enter');
    }
    async function hasAnswer(s){await page.waitForFunction(s=>document.querySelector('#momentAnswer').textContent===s,s);}
    await history(); await entry.waitFor();
"""

MOMENT_SOURCE = MOMENT + r"""
    await ask(); await source.waitFor();
    assert.deepEqual(lockChecks,['GET']);
    assert.deepEqual(questions,[{path:'/api/frame/4/question',method:'POST',csrf:'1',
      body:{question:'Which cover did the team choose?',captured_at:items[3].ts}}]);
    assert.equal(await evidence.locator('blockquote').textContent(),'Decision: print the indigo cover.');
    assert.equal(await evidence.locator('figcaption').textContent(),'Verified snapshot text');
    assert.equal(await get('#momentBasis').isVisible(),false);
    if(cfg.proof)await page.screenshot({path:cfg.proof});
    await source.click(); await get('#viewer.open').waitFor();
    assert.deepEqual(lockChecks,['GET','GET']);
    assert.equal(await page.locator('#viewer #momentAsk').count(),1);
    assert.equal(await get('#vimg').getAttribute('src'),'/img/4?captured_at='+items[3].ts);
    reply={source:'visual',quote:'',answer:'An indigo cover appears below the review heading.'};
    await ask('What does the cover look like?'); await source.waitFor();
    if(cfg.proof)await page.screenshot({path:path.join(path.dirname(cfg.proof),'history-moment-viewer.png')});
    await get('#vprev').click(); await get('#vimg[src^="/img/3?"]').waitFor();
    reply={source:'visual',quote:'',answer:'The drawing shows an open book.'};
    await ask('What does the drawing show?'); await source.waitFor();
    assert.equal(questions.at(-1).body.captured_at,items[2].ts);
    assert.equal(await evidence.isVisible(),false);
    assert.equal(await get('#momentBasis').innerText(),'Visual observation');
    await input.press('ArrowLeft');
    assert.equal(await get('#vimg').getAttribute('src'),'/img/3?captured_at='+items[2].ts);
    await get('#vclose').click(); await entry.waitFor();
    reply={source:'none',quote:'',answer:'There is too little detail to tell.'};
    await ask(); await hasAnswer(reply.answer);
    assert.equal(await get('#momentBasis').innerText(),'Insufficient evidence');
    await page.setViewportSize({width:360,height:700});
    const box=await source.boundingBox();
    assert.ok(box && box.x>=0 && box.x+box.width<=360 && box.y>=0 && box.y+box.height<=700,JSON.stringify(box));
    replaceFrame=true;
    const imageCount=fullImages.length;
    await source.click(); await hasAnswer('This snapshot is no longer available.');
    assert.equal(await source.isVisible(),false);assert.equal(await get('#viewer.open').count(),0);
    assert.equal(fullImages.length,imageCount);
    await page.setViewportSize({width:1150,height:760});
    replaceFrame=false;frameStatus=404;
    await ask();await source.waitFor();await source.click();await hasAnswer('This snapshot is no longer available.');
    assert.equal(await source.isVisible(),false);assert.equal(await get('#viewer.open').count(),0);
    frameStatus=200;
    for(const mismatch of [{frame_id:1},{captured_at:Math.floor(items[3].ts)}]){
      reply=mismatch;
      await ask(); await hasAnswer('This snapshot is no longer available.');
      assert.equal(await source.isVisible(),false);assert.equal(await evidence.isVisible(),false);
    }
    reply={answer:'<img src=x onerror=alert(1)>',quote:'<b>stored text</b>'};
    await ask(); await source.waitFor();
    assert.equal(await answer.textContent(),reply.answer);
    assert.equal(await evidence.locator('blockquote').textContent(),reply.quote);
    assert.equal(await panel.locator('img,b').count(),0);
    for(questionStatus of [404,409]){
      await ask(); await hasAnswer('This snapshot is no longer available.');
      assert.equal(await evidence.isVisible(),false);assert.equal(await source.isVisible(),false);
    }
"""

MOMENT_LIFECYCLE = MOMENT + r"""
    async function lateQuestion(change){
      const seen=new Promise(resolve=>holdQuestion=resolve);
      const delivered=page.waitForResponse(r=>r.url().endsWith('/question'));
      const canceled=await page.evaluate(()=>window.fixtureCancels||0);
      await ask(); await seen; await change();
      await page.waitForFunction(n=>(window.fixtureCancels||0)>n,canceled);
      releaseQuestion(); await (await delivered).finished();
      assert.equal(await answer.textContent(),'');
      assert.equal(await source.isVisible(),false);
    }
    await lateQuestion(async()=>{await get('#rwr').press('Home');await get('#rwr').press('End');});
    await ask();await source.waitFor();
    const opening=new Promise(resolve=>holdDetail=resolve), returned=page.waitForResponse(r=>r.url().endsWith('/api/frame/4'));
    await source.click();await opening;
    await get('#rwr').press('Home');releaseDetail();await (await returned).finished();
    assert.equal(await get('#viewer.open').count(),0);assert.equal(await answer.textContent(),'');
    await lateQuestion(async()=>{await get('#homeBtn').click();await get('#hubq').waitFor();await history();await entry.waitFor();});
    await get('.card[data-id="3"]').click(); await get('#viewer.open').waitFor();
    await lateQuestion(async()=>{await get('#vnext').click();await get('#vimg[src^="/img/4?"]').waitFor();});
    await lateQuestion(async()=>{
      page.once('dialog',d=>d.accept());await get('#vdel').click();await get('#vimg[src^="/img/3?"]').waitFor();
    });
    await lateQuestion(async()=>{locked=true;await page.evaluate(()=>refreshStatus());await get('#historyUnlock').waitFor();});
    assert.equal(await input.inputValue(),'');
    const before=questions.length;
    locked=false;await page.evaluate(()=>refreshStatus());await get('#historyUnlock').click();await entry.waitFor();
    assert.equal(questions.length,before);
    // Lock between accepting the question and receiving a successful answer, ahead of polling.
    const seen=new Promise(resolve=>holdQuestion=resolve);
    await ask();await seen;locked=true;releaseQuestion();await entry.waitFor({state:'hidden'});
    assert.equal(await answer.textContent(),'');
    locked=false;await page.evaluate(()=>refreshStatus());await entry.waitFor();
    questionStatus=423;await ask();await entry.waitFor({state:'hidden'});
    assert.equal(await get('.lockov').count(),0);assert.deepEqual(unlocks,[]);
    const rejected=questions.length;
    await page.evaluate(()=>refreshStatus());await entry.waitFor();await entry.click();
    assert.equal(await input.inputValue(),'');assert.equal(await answer.textContent(),'');
    assert.equal(questions.length,rejected);
"""

FINISH = r"""
    assert.deepEqual(invalidImages,[]);
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


class HistoryRewindUI(unittest.TestCase):
    def run_browser(self, checks, proof=None):
        runtime = browser_fixture.PluginsBrowserTests
        runtime.setUpClass()
        config = dict(runtime.config, web=str(browser_fixture.WEB),
                      proof=proof)
        result = subprocess.run([runtime.node, "-e", FIXTURE + checks + FINISH], input=json.dumps(config), text=True,
                                capture_output=True, timeout=90, env=runtime.env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_scrub_history_without_leaving_the_grid(self):
        self.run_browser(REWIND, os.environ.get("CAPY_HISTORY_PREVIEW"))

    def test_question_source_and_exact_snapshot_identity(self):
        self.run_browser(MOMENT_SOURCE, os.environ.get("CAPY_MOMENT_PREVIEW"))

    def test_question_clears_on_scrub_navigation_deletion_and_lock(self):
        self.run_browser(MOMENT_LIFECYCLE)
