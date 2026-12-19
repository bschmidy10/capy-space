"""Offline browser scenarios for the installed web assets. All records and uploads are synthetic."""
import json
import subprocess
import unittest

import test_capyplugins_ui as browser_fixture
import test_history_rewind_ui as history_fixture


SETUP = r"""
    page.setDefaultTimeout(6500);
    await page.setViewportSize({width:360,height:740});
    const narrow=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),
      JSON.stringify(await page.locator('#main *').evaluateAll(nodes=>nodes.filter(n=>n.getBoundingClientRect().right>innerWidth+1).slice(0,8).map(n=>n.id||n.className))));
    async function tool(term){
      await page.setViewportSize({width:1050,height:740});
      await get('#commandTrigger').click();await get('#toolQuery').fill(term);await get('#toolQuery').press('Enter');
      await page.setViewportSize({width:360,height:740});
    }
    const reply=(route,value,status=200)=>route.fulfill({status,json:value});
    const fixtureImage={name:'study.png',mimeType:'image/png',buffer:Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/oZkAAAAASUVORK5CYII=','base64')};
    function deferred(){let resolve;const promise=new Promise(r=>resolve=r);return {resolve,promise};}
"""

CREATE = r"""
    let submissions=0,polls=0;
    await page.route('**/api/create/**',r=>{
      const p=new URL(r.request().url()).pathname;
      if(p.endsWith('/info'))return reply(r,{engines:{fast:true,best:false}});
      if(p.endsWith('/recent'))return reply(r,{error:'fixture gallery unavailable'},503);
      if(p.includes('/job/')){
        if(++polls===1)return reply(r,{error:'fixture interrupted check'},503);
        return reply(r,{status:'done',started:1,seconds:1,prompt:'indigo cover',images:[{name:'fixture.png',seed:42}]});
      }
      return r.fulfill({contentType:'image/png',body:fixtureImage.buffer});
    });
    await page.route('**/api/create',r=>{submissions++;
      const body=r.request().postDataJSON();assert.equal(body.prompt,'indigo cover');assert.equal(body.style,'watercolor');
      return reply(r,{id:'fixture'});});
    await tool('Image Creator');await get('#cprompt').fill('indigo cover');
    await page.getByLabel('Style',{exact:true}).selectOption('watercolor');
    await get('#cprompt').press('Control+Enter');await get('#cstatus button').waitFor();
    await get('#cstatus button').press('Enter');await get('#cres [data-genseed]').waitFor();
    assert.equal(submissions,1);assert.equal(polls,2);await narrow();
    await get('#cres [data-genseed]').press('Enter');assert.equal(await get('#cseed').inputValue(),'42');
"""

IMAGES = r"""
    let loads=0, scales=0; const started=deferred(), release=deferred();
    const version = r => Number(new URL(r.request().url()).searchParams.get('version'));
    await page.route('**/api/edit/**',async r=>{
      const u=new URL(r.request().url()), p=u.pathname;
      if(p.endsWith('/load'))return ++loads===1 ? r.fulfill({status:503,body:'unavailable'}) : reply(r,{id:'photo',w:1,h:1,version:1});
      if(p.endsWith('/removebg'))return reply(r,{version:2,can_undo:true,w:1,h:1,seconds:1});
      if(p.endsWith('/upscale-progress'))return reply(r,{version:2,fraction:.5});
      if(p.endsWith('/upscale')){
        assert.equal(r.request().method(),'POST'); assert.equal(r.request().postData()||'','');
        assert.equal(version(r),2);assert.equal(u.searchParams.get('scale'),'2');assert.equal(u.searchParams.get('mode'),'fast');
        if(++scales===1)return reply(r,{error:'Synthetic model unavailable'},503);
        started.resolve();await release.promise;
        return reply(r,{version:3,can_undo:true,w:2,h:2,seconds:2,device:'CPU'});
      }
      if(p.endsWith('/undo')){
        assert.equal(version(r),3);
        return reply(r,{version:4,can_undo:true,w:1,h:1,seconds:0});
      }
      return r.fulfill({contentType:'image/png',body:fixtureImage.buffer});
    });
    async function choose(){
      const [picker]=await Promise.all([page.waitForEvent('filechooser'),get('#eddrop').press('Enter')]);
      await picker.setFiles(fixtureImage);
    }
    assert.equal(await get('#toolGroups [data-nav=upscale]').count(),0);
    await tool('Upscale');await choose();await get('#edwork .answer').waitFor();
    await choose();await get('#edrmbg').press('Enter');await get('#edundo:enabled').waitFor();
    await tool('Upscale');assert.ok((await get('#eddl').getAttribute('href')).endsWith('version=2'));
    await page.setViewportSize({width:320,height:700});
    await get('#edupoptions summary').press('Enter');
    await get('#edscale').selectOption('2');await get('#edmodel').selectOption('fast');
    await get('#edmask').evaluate(c=>c.getContext('2d').fillRect(0,0,1,1));
    await get('#edupscale').press('Enter');await get('#edinfo').getByText(/Synthetic model unavailable/).waitFor();
    assert.ok((await get('#eddl').getAttribute('href')).endsWith('version=2'));
    await get('#edupscale').press('Enter');await started.promise;
    await get('#edinfo').getByText(/50% of tiles/).waitFor();
    assert.equal(await get('#edundo').isDisabled(),true);assert.equal(await get('#eddl').getAttribute('href'),null);
    await get('#edupscale').evaluate(b=>b.click());assert.equal(scales,2);release.resolve();
    await get('#edinfo').getByText(/2 × 2 pixels.*CPU/).waitFor();
    assert.equal(await get('#edmask').evaluate(c=>c.getContext('2d').getImageData(0,0,1,1).data[3]),255);
    assert.ok((await get('#eddl').getAttribute('href')).endsWith('version=3'));
    const [download]=await Promise.all([page.waitForEvent('download'),get('#eddl').press('Enter')]);
    assert.equal(download.suggestedFilename(),'study_edited.png');
    await get('#edundo').press('Enter');await page.waitForFunction(()=>document.querySelector('#eddl').href.endsWith('version=4'));
    await narrow();assert.equal(scales,2);assert.equal(loads,2);
"""

UPSCALE_LINK = r"""
    const late=deferred(), release=deferred();let loads=0;const scales=[], raw=[];
    await page.route('**/api/files/raw/*',r=>{raw.push(new URL(r.request().url()).pathname);
      return r.fulfill({headers:{'X-File-Name':'Synthetic%20lake.png'},contentType:'image/png',body:fixtureImage.buffer});});
    await page.route('**/api/edit/**',async r=>{
      const p=new URL(r.request().url()).pathname;
      if(p.endsWith('/load'))return reply(r,{id:'photo'+ ++loads,version:1,w:1,h:1});
      if(p.endsWith('/upscale-progress'))return reply(r,{});
      if(p.endsWith('/upscale')){scales.push(p);late.resolve();await release.promise;
        return reply(r,{version:2,can_undo:true,w:4,h:4,seconds:1,device:'fixture'});}
      return r.fulfill({contentType:'image/png',body:fixtureImage.buffer});
    });
    await page.goto('http://capy.test/?upscale=17');await late.promise;
    assert.equal(await get('#edupoptions').evaluate(el=>el.open),true);
    await get('#ednew').press('Enter');await get('#edfile').setInputFiles(fixtureImage);await get('#edrmbg').waitFor();
    const delivered=page.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/upscale'));
    release.resolve();await (await delivered).finished();
    assert.ok((await get('#eddl').getAttribute('href')).includes('/photo2/image.png?version=1'));
    assert.equal(await get('#edundo').isDisabled(),true);
    assert.deepEqual(scales,['/api/edit/photo1/upscale']);assert.deepEqual(raw,['/api/files/raw/17']);
    await page.goto('http://capy.test/?view=upscale');await get('#eddrop').waitFor();
    await get('#edfile').setInputFiles(fixtureImage);await get('#edupscale').waitFor();
    assert.equal(scales.length,1);await narrow();
    await page.goto('http://capy.test/?upscale');await get('#eddrop').waitFor();
    assert.equal(scales.length,1);assert.equal(raw.length,1);
    await page.evaluate(()=>localStorage.setItem('capy.tools.quick-access.v1',
      JSON.stringify(['capyfind','upscale','edit','askfiles','clipboard'])));
    await page.goto('http://capy.test/?view=tools');await get('.tools-feature').first().waitFor();
    assert.deepEqual(await get('.tools-feature').evaluateAll(rows=>rows.map(b=>b.dataset.feature)),['files','edit','clipboard']);
    await get('#toolsSearch').fill('enlarge');
    assert.deepEqual(await get('.tools-entry:visible strong').allTextContents(),['Image Editor']);
    await get('#toolsSearch').fill('');
    await get('.tools-feature[data-feature=edit]').press('Enter');await get('#eddrop').waitFor();
"""

EDITOR_PENDING = r"""
    const started=deferred(), finish=deferred();
    await page.route('**/api/edit/**',async r=>{
      if(new URL(r.request().url()).pathname.endsWith('/load')){
        started.resolve();await finish.promise;return reply(r,{id:'loading',version:1,w:1,h:1});
      }
      return r.fulfill({contentType:'image/png',body:fixtureImage.buffer});
    });
    await tool('Image Editor');await page.setViewportSize({width:320,height:680});
    await get('#edfile').setInputFiles({...fixtureImage,name:'X'.repeat(180)+'.png'});await started.promise;
    const overflow=await get('#edwork').evaluate(el=>el.scrollWidth-el.clientWidth);
    await tool('Upscale');
    const stillLoading=await get('#edwork .spinner').count();
    finish.resolve();
    assert.deepEqual({overflow,stillLoading},{overflow:0,stillLoading:1});
    await get('#edstage').waitFor();
    assert.ok((await get('#eddl').getAttribute('href')).includes('/loading/image.png?version=1'));
"""

EDITOR_LOST_REPLY = r"""
    const poll=deferred(), late=deferred(), recovering=deferred(), oldState=deferred(), failures=[], undos=[];
    let loads=0, reads=0;
    await page.route('**/api/edit/**',async r=>{
      const u=new URL(r.request().url()), p=u.pathname;
      if(p.endsWith('/load'))return reply(r,{id:++loads===1?'lost':'fresh',version:1,w:1,h:1});
      if(p.endsWith('/upscale')){
        failures.push(p);await poll.promise;
        return r.abort('connectionreset'); // The edit committed, but its response was lost.
      }
      if(p.endsWith('/upscale-progress')){
        poll.resolve();await late.promise;return reply(r,{version:1,fraction:.875});
      }
      if(p.endsWith('/state')){
        if(++reads===1)return reply(r,{version:2,w:4,h:4,can_undo:true});
        recovering.resolve();await oldState.promise;return reply(r,{version:4,w:4,h:4,can_undo:true});
      }
      if(p.endsWith('/undo')){
        undos.push(u.searchParams.get('version'));return reply(r,{version:3,w:1,h:1,can_undo:false,seconds:0});
      }
      return r.fulfill({contentType:'image/png',body:fixtureImage.buffer});
    });
    await tool('Image Editor');await get('#edfile').setInputFiles(fixtureImage);
    await get('#edupoptions summary').press('Enter');await get('#edupscale').press('Enter');
    await get('#edundo:enabled').waitFor();
    assert.ok((await get('#eddl').getAttribute('href')).endsWith('?version=2'));
    await get('#edundo').press('Enter');await get('#edinfo').getByText(/Undone/).waitFor();
    const response=page.waitForResponse(r=>r.url().endsWith('/upscale-progress'));
    late.resolve();await (await response).finished();
    assert.match(await get('#edinfo').innerText(),/Undone/);
    assert.deepEqual(undos,['2']);assert.equal(failures.length,1);
    assert.equal(await get('#edundo').isDisabled(),true);
    assert.ok((await get('#eddl').getAttribute('href')).endsWith('?version=3'));

    await get('#edupscale').press('Enter');await recovering.promise; // hold the old session's readback
    await get('#ednew').press('Enter');await get('#edfile').setInputFiles(fixtureImage);
    await page.waitForFunction(()=>document.querySelector('#eddl')?.href.includes('/fresh/image.png'));
    const before=await get('#edinfo').innerText();
    const stale=page.waitForResponse(r=>r.url().endsWith('/lost/state'));
    oldState.resolve();await (await stale).finished();
    await page.evaluate(()=>new Promise(requestAnimationFrame));
    assert.equal(await get('#edinfo').innerText(),before);
    assert.equal(await get('#edundo').isDisabled(),true);
    assert.ok((await get('#eddl').getAttribute('href')).endsWith('/fresh/image.png?version=1'));
"""

EDIT_ISOLATION = r"""
    let loads=0;const adopted=[],jobStarted=deferred(),finished=deferred();
    await page.route('**/api/edit/**',r=>{
      const p=new URL(r.request().url()).pathname;
      if(p.endsWith('/load'))return reply(r,{id:'photo'+ ++loads,w:1,h:1});
      if(p.endsWith('/restyle')){jobStarted.resolve();return reply(r,{job:'fixture'});}
      if(p.endsWith('/adopt')){adopted.push(p);return reply(r,{version:2});}
      if(p.endsWith('/removebg'))return reply(r,{version:2,can_undo:true,seconds:1});
      return r.fulfill({contentType:'image/png',body:fixtureImage.buffer});
    });
    const poll=deferred();
    await page.route('**/api/create/job/fixture',async r=>{poll.resolve();await finished.promise;
      return reply(r,{status:'done',images:[{name:'restyled-fixture'}],seconds:1});});
    await tool('Image Editor');await get('#edfile').setInputFiles(fixtureImage);
    await page.getByText('Restyle photo',{exact:true}).click();await get('#edrestyle').click();
    await jobStarted.promise;await poll.promise;
    await tool('Image Editor');await get('#edfile').setInputFiles(fixtureImage);await get('#edrmbg').waitFor();
    const delivered=page.waitForResponse(r=>r.url().endsWith('/api/create/job/fixture'));
    finished.resolve();await (await delivered).finished();await get('#edrmbg').press('Enter');await get('#edundo:enabled').waitFor();
    assert.deepEqual(adopted,[]);
"""

MEETINGS = r"""
    let recording=false,stops=0,asks=0;
    const m={id:7,title:'Fixture cover review',duration:60,started:start,status:'done',sources:'both',words:4,
      notes:{summary:'Choose the indigo cover.'},segments:[{t:2,who:'You',text:'Select indigo.'}]};
    await page.route('**/api/meetings**',r=>{
      const p=new URL(r.request().url()).pathname;
      if(p.endsWith('/status'))return reply(r,{recording,elapsed:1});
      if(p.endsWith('/live'))return reply(r,{recording,elapsed:1,segments:[],tracks:[]});
      if(p.endsWith('/start')){recording=true;return reply(r,{recording});}
      if(p.endsWith('/stop')){if(++stops===1)return reply(r,{error:'fixture stop interrupted'},503);recording=false;return reply(r,{id:7});}
      if(p.endsWith('/7/ask'))return ++asks===1 ? reply(r,{error:'fixture transcript unavailable'},503) : r.fulfill({body:'The indigo cover.'});
      return reply(r,p.endsWith('/7')?m:[m]);
    });
    await tool('Meeting notes');await page.getByLabel('Search meetings',{exact:true}).fill('cover');
    await get('#mtitle').fill('Fixture cover review');await get('#mstart').press('Enter');
    await get('#mstop').press('Enter');await get('#mrec [role=status]').filter({hasText:/stop/i}).waitFor();
    await get('#mstop:enabled').press('Enter');await get('#mdetail').waitFor();
    await get('#maskq').fill('Which cover?');await get('#maskq').press('Enter');
    await page.waitForFunction(()=>/try again|couldn.t|unavailable/i.test(document.querySelector('#mans').innerText));
    await get('#maskq').press('Enter');await get('#mans').getByText('The indigo cover.').waitFor();
    await get('.mtrans summary').press('Enter');await get('#mfilter').fill('missing');
    await get('#mlines').getByText('No lines match.').waitFor();await narrow();
    await get('#mback').press('Enter');await get('[data-mid="7"]').press('Enter');await get('#mdetail').waitFor();
"""

CLIPBOARD = r"""
    let transformations=0;
    const clip={id:9,ts:start,app:'Fixture notes',text:'The cover is indigo.',kind:'text',pinned:false};
    await page.route('**/api/clips**',r=>{
      if(new URL(r.request().url()).pathname.endsWith('/action'))
        return ++transformations===1?reply(r,{error:'fixture unavailable'},503):r.fulfill({body:'Indigo cover.'});
      if(new URL(r.request().url()).pathname==='/api/clips/manager')return reply(r,{items:[clip],more:false});
      return reply(r,[]);
    });
    await tool('Clipboard');await get('#clq').fill('cover');await get('.cl-actions summary').press('Enter');
    await get('[data-act=summarize]').press('Enter');
    await get('.clipout').getByText(/couldn.t|try again/i).waitFor();assert.equal(await get('.clipout .go').count(),0);
    await get('[data-act=summarize]').press('Enter');await get('.clipout .go').waitFor();await narrow();
    await get('#clq').fill('leaving');await tool('Image Editor');await get('#eddrop').waitFor();
    await page.waitForTimeout(350);assert.equal(await get('#cllist').count(),0);
"""

CANCEL = r"""
    const sent=[],adopted=[];let engine='fast', id, cancelled=false, rejectCancel=true;
    await page.route('**/api/create',r=>{
      engine=r.request().postDataJSON().engine;id='job-'+engine;cancelled=false;return reply(r,{id});
    });
    await page.route('**/api/create/**',r=>{
      const p=new URL(r.request().url()).pathname;
      if(p.endsWith('/info'))return reply(r,{engines:{fast:true,best:true}});
      if(p.endsWith('/recent'))return reply(r,[]);
      if(p.endsWith('/cancel')){
        assert.deepEqual(r.request().postDataJSON(),{id});sent.push(id);
        if(rejectCancel){rejectCancel=false;return reply(r,{error:'fixture'},503);}
        cancelled=true;return reply(r,{ok:true});
      }
      return reply(r,{status:cancelled?'cancelled':engine==='fast'?'queued':'running',engine,phase:'test',progress:0,started:1,images:[]});
    });
    await tool('Image Creator');await get('#cprompt').fill('Synthetic cover');
    for (const target of ['fast','best']){
      if(target==='best'){
        await page.getByText('Image options',{exact:true}).click();
        await get('[data-ceng=best]').click();
      }
      await get('#cgo').press('Enter');await get('#ccancel').waitFor();
      if(target==='fast'){await tool('Image Editor');await tool('Image Creator');await get('#cgo:disabled').waitFor();}
      await get('#ccancel').press('Enter');
      if(target==='fast')await page.getByRole('button',{name:'Retry cancellation'}).press('Enter');
      await get('#cstatus').getByText(/Creation cancelled/).waitFor();await get('#cgo:enabled').waitFor();
      assert.equal(await get('#cprompt').inputValue(),'Synthetic cover');
    }
    id='restyle';cancelled=false;
    await page.route('**/api/edit/**',r=>{
      const p=new URL(r.request().url()).pathname;
      if(p.endsWith('/load'))return reply(r,{id:'photo',w:1,h:1});
      if(p.endsWith('/restyle'))return reply(r,{job:id});
      if(p.endsWith('/adopt'))adopted.push(p);
      if(p.endsWith('/removebg'))return reply(r,{version:2,can_undo:true,seconds:1});
      return r.fulfill({contentType:'image/png',body:fixtureImage.buffer});
    });
    await tool('Image Editor');await get('#edfile').setInputFiles(fixtureImage);
    await page.getByText('Restyle photo',{exact:true}).click();
    await get('#edrestyle').press('Enter');await get('#edcancel').waitFor();await get('#edcancel').press('Enter');
    await get('#edinfo').getByText(/Restyle cancelled/).waitFor();assert.equal(await get('#edcancel').isVisible(),false);
    await get('#edrmbg').press('Enter');await get('#edundo:enabled').waitFor();
    assert.deepEqual(adopted,[]);assert.deepEqual(sent,['job-fast','job-fast','job-best','restyle']);
"""

MEETING_RACES = r"""
    const live=deferred(), releaseLive=deferred(),detail=deferred(),releaseDetail=deferred();
    let liveReads=0;
    await page.route('**/api/meetings**',async r=>{
      const p=new URL(r.request().url()).pathname;
      if(p.endsWith('/status'))return reply(r,{recording:true,elapsed:1});
      if(p.endsWith('/live')){
        liveReads++;live.resolve();await releaseLive.promise;
        return reply(r,{recording:true,elapsed:2,segments:[],tracks:[]});
      }
      if(p.endsWith('/42')){
        detail.resolve();await releaseDetail.promise;
        return reply(r,{id:42,title:'Late fixture',duration:3,started:start,status:'done',segments:[]});
      }
      return reply(r,[{id:42,title:'Late fixture',started:start,duration:3,words:0,status:'done'}]);
    });
    await tool('Meeting notes');await live.promise;
    // Hold the server response past the old interval. No second poll may start.
    await page.waitForTimeout(1150);assert.equal(liveReads,1);
    await get('[data-mid="42"]').press('Enter');await detail.promise;
    await tool('Image Editor');await get('#eddrop').waitFor();
    const delivered=Promise.all([page.waitForResponse(r=>r.url().includes('/meetings/live')),
      page.waitForResponse(r=>r.url().endsWith('/meetings/42'))]);
    releaseLive.resolve();releaseDetail.resolve();for(const r of await delivered)await r.finished();
    await page.waitForTimeout(100);assert.equal(await get('#mdetail').count(),0);await get('#eddrop').waitFor();
"""

VOICE_REPORT = r"""
    let starts=0,stops=0,reports=0;
    await page.route('**/api/convo/**',r=>{
      const p=new URL(r.request().url()).pathname;
      if(p.endsWith('/start'))return ++starts===1?reply(r,{error:'fixture unavailable'},503):reply(r,{active:true});
      if(p.endsWith('/stop')){stops++;return reply(r,{active:false});}
      return reply(r,{state:'off',active:false,turns:[]});
    });
    await tool('Voice conversation');await get('#tend').getByText('Try again').waitFor();
    await get('#tend').press('Enter');await get('#tend').getByText('Start again').waitFor();
    await get('#tend').press('Enter');await get('#tend').getByText('Start again').waitFor();
    assert.equal(starts,3);assert.equal(stops,0);await narrow();
    await page.route('**/api/report',r=>++reports===1?reply(r,{error:'fixture unavailable'},503):reply(r,{saved:'fixture-report'}));
    await tool('Report a problem');await get('#rptext').fill('Synthetic issue');
    await get('#rpsave').press('Enter');await get('#rpmsg').getByText(/try again/i).waitFor();
    await get('#rpsave').press('Enter');await get('#rpmsg').getByText(/fixture-report/).waitFor();
    assert.equal(reports,2);
"""

HISTORY_KEYS = r"""
    await page.setViewportSize({width:1050,height:740});
    await get('#appNav [data-nav=timeline]').click();
    const card=get('.history-list .card').first();await card.press('Enter');
    await get('#viewer.open').waitFor();
    assert.equal(await get('#vclose').evaluate(el=>el===document.activeElement),true);
    await get('#vclose').press('Enter');assert.equal(await card.evaluate(el=>el===document.activeElement),true);
    await card.press('Space');await get('#viewer.open').waitFor();await get('#vprev').press('Enter');
    await get('#vimg[src^="/img/99?"]').waitFor();
    await page.setViewportSize({width:360,height:740});await narrow();
"""

SOURCES_AND_SHORTCUTS = r"""
    let answerCalls=0;const launches=[];
    await page.route('**/api/life/sources?*',r=>reply(r,{sources:[{id:4,type:'screen',ts:items[3].ts,label:'Fixture cover',text:'Pick indigo.'}]}));
    await page.route('**/api/life/answer',r=>++answerCalls===1?reply(r,{error:'fixture'},503):r.fulfill({body:'Pick indigo [1].'}));
    await tool('Ask about history');await get('#hubq').fill('Which cover?');await get('#hubq').press('Enter');
    await get('.msg.ai').getByText(/answer unavailable/i).waitFor();
    await get('#hubq').fill('Which cover?');await get('#hubq').press('Enter');
    await get('.msg.ai').last().locator('a[data-src]').press('Enter');
    await get('#viewer.open').waitFor();assert.equal(await get('#vimg').getAttribute('src'),'/img/4?captured_at='+items[3].ts);
    await get('#vclose').press('Enter');
    for(const path of ['/api/hub/trigger','/api/settings/open']){
      await page.route('**'+path,r=>{launches.push(r.request().postDataJSON());return reply(r,{ok:true});});
    }
    await page.evaluate(() => { window.capyRuntimePlatform = "windows"; });
    await tool('Live captions');await tool('Click to Do');await tool('Camera effects');
    assert.deepEqual(launches,[{what:'captions'},{what:'clicktodo'},{uri:'ms-settings:camera'}]);
    await tool("What's new");await get('#wntour').press('Enter');await get('#tnext').press('Enter');
    await page.keyboard.press('Escape');await get('.tour-dialog').waitFor({state:'detached'});
"""


class SecondaryToolsUI(unittest.TestCase):
    def check_view(self, scenario):
        runtime = browser_fixture.PluginsBrowserTests
        runtime.setUpClass()
        fixture = history_fixture.FIXTURE + "{" + SETUP + scenario + "}" + history_fixture.FINISH
        config = dict(runtime.config, web=str(browser_fixture.WEB))
        result = subprocess.run([runtime.node, "-e", fixture], env=runtime.env, text=True,
                                input=json.dumps(config), capture_output=True, timeout=65)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_create_keyboard_and_job_recovery(self):
        self.check_view(CREATE)

    def test_keyboard_image_tools_and_retry(self):
        self.check_view(IMAGES)

    def test_legacy_upscale_targets_its_own_photo(self):
        self.check_view(UPSCALE_LINK)

    def test_editor_pending_upload_at_320(self):
        self.check_view(EDITOR_PENDING)

    def test_editor_lost_reply_and_late_progress(self):
        self.check_view(EDITOR_LOST_REPLY)

    def test_restyle_stays_with_its_photo(self):
        self.check_view(EDIT_ISOLATION)

    def test_meeting_record_stop_retry_and_notes(self):
        self.check_view(MEETINGS)

    def test_clipboard_transform_and_navigation(self):
        self.check_view(CLIPBOARD)

    def test_image_jobs_cancel_and_recover(self):
        self.check_view(CANCEL)

    def test_meeting_polls_and_late_navigation(self):
        self.check_view(MEETING_RACES)

    def test_voice_restart_and_report_retry(self):
        self.check_view(VOICE_REPORT)

    def test_history_card_and_viewer_keyboard(self):
        self.check_view(HISTORY_KEYS)

    def test_life_citation_shortcuts_and_tour(self):
        self.check_view(SOURCES_AND_SHORTCUTS)
