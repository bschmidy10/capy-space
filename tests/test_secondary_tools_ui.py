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
    await get('#clq').fill('leaving');await tool('Quick file fixes');await get('#fix-files-title').waitFor();
    await page.waitForTimeout(350);assert.equal(await get('#cllist').count(),0);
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
    await tool('Quick file fixes');await get('#fix-files-title').waitFor();
    const delivered=Promise.all([page.waitForResponse(r=>r.url().includes('/meetings/live')),
      page.waitForResponse(r=>r.url().endsWith('/meetings/42'))]);
    releaseLive.resolve();releaseDetail.resolve();for(const r of await delivered)await r.finished();
    await page.waitForTimeout(100);assert.equal(await get('#mdetail').count(),0);await get('#fix-files-title').waitFor();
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
    await page.evaluate(()=>openShellDestination('recall'));await get('#hubq').fill('Which cover?');await get('#hubq').press('Enter');
    await get('.msg.ai').getByText(/answer unavailable/i).waitFor();
    await get('#hubq').fill('Which cover?');await get('#hubq').press('Enter');
    await get('.msg.ai').last().locator('a[data-src]').press('Enter');
    await get('#viewer.open').waitFor();assert.equal(await get('#vimg').getAttribute('src'),'/img/4?captured_at='+items[3].ts);
    await get('#vclose').press('Enter');
    for(const path of ['/api/hub/trigger','/api/settings/open']){
      await page.route('**'+path,r=>{launches.push(r.request().postDataJSON());return reply(r,{ok:true});});
    }
    await page.evaluate(() => { window.capyRuntimePlatform = "windows"; });
    await tool('Live captions');await tool('Click to Do');
    assert.deepEqual(launches,[{what:'captions'},{what:'clicktodo'}]);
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

    def test_meeting_record_stop_retry_and_notes(self):
        self.check_view(MEETINGS)

    def test_clipboard_transform_and_navigation(self):
        self.check_view(CLIPBOARD)

    def test_meeting_polls_and_late_navigation(self):
        self.check_view(MEETING_RACES)

    def test_voice_restart_and_report_retry(self):
        self.check_view(VOICE_REPORT)

    def test_history_card_and_viewer_keyboard(self):
        self.check_view(HISTORY_KEYS)

    def test_life_citation_shortcuts_and_tour(self):
        self.check_view(SOURCES_AND_SHORTCUTS)
