"""Keyboard, privacy and destructive-action regressions for the web clipboard workspace."""
import unittest

import test_secondary_tools_ui as suite


FIXTURE = r"""
    const manager = get('.clipboard-workspace'), status = get('[data-notice]');
    const html = '<img src=x onerror="window.clipInjected=true">';
    const saved = Array.from({length:34}, (_,i)=>({id:i+1,ts:start-i,app:'Fixture Notes',
      text:'Fixture text '+(i+1),pinned:i===0,pin_key:i===0?'b':null,kind:'text'}));
    Object.assign(saved[1],{kind:'rich',text:'Formatted '+html,app:'Fixture Writer'});
    Object.assign(saved[2],{kind:'files',text:'violet.txt',app:'Fixture Explorer'});
    Object.assign(saved[3],{kind:'image',text:'Image 24 × 24',app:'Fixture Paint'});
    const posts = [], pictures = [], searches = [];
    let deny=false, fail=false, hold, arrived, rejectCopy=false, resultStatus=200, capture;
    const aliases = new Map([[500, 34]]);
    await page.evaluate(()=>{
      window.fakeWrites=[];
      Object.defineProperty(navigator,'clipboard',{value:{writeText: async text=>window.fakeWrites.push(text)}});
    });
    await page.route('**/api/clips**',async route=>{
      const req=route.request(), url=new URL(req.url()), path=url.pathname, p=url.searchParams;
      if(path==='/api/clips')return reply(route,[]);
      if(deny)return reply(route,{locked:true},423);
      if(path.endsWith('/manager')){
        const term=p.get('q')||'', offset=Number(p.get('offset')), limit=Number(p.get('limit')||30);
        let id=Number(p.get('id'));id=aliases.get(id)||id;
        let items=saved.filter(r=>(!p.has('id')||r.id===id) &&
          (r.text+' '+r.app).toLowerCase().includes(term.toLowerCase()));
        searches.push([term,offset]);
        const data={items:items.slice(offset,offset+limit),more:items.length>offset+limit};
        if(capture)data.capture=capture;
        if(term==='hold' && hold){arrived.resolve();await hold.promise;}
        return fail ? reply(route,{},503) : reply(route,data);
      }
      if(path.endsWith('/image')){pictures.push(path);return route.fulfill({contentType:'image/png',body:fixtureImage.buffer});}
      assert.equal(req.method(),'POST');assert.equal(req.headers()['x-myrecall'],'1');
      const body=req.postDataJSON(), id=Number(path.split('/')[3]), row=saved.find(r=>r.id===id);
      posts.push([path,body]);
      if(path.endsWith('/copy') && rejectCopy)return reply(route,{error:'Fixture clipboard busy'},503);
      if(path.endsWith('/copy-result'))return reply(route,{ok:resultStatus===200},resultStatus);
      if(path.endsWith('/action'))return route.fulfill({body:'  '+html+'\n'});
      if(path.endsWith('/pin')){row.pinned=body.pinned;row.pin_key=row.pinned?'z':null;}
      if(path.endsWith('/delete'))saved.splice(saved.indexOf(row),1);
      if(path.endsWith('/clear')){
        const keep=body.keep_pinned?saved.filter(r=>r.pinned):[];
        saved.splice(0,saved.length,...keep);
      }
      return reply(route,{ok:true});
    });
    async function openClips(){
      await page.setViewportSize({width:1150,height:780});
      await get('#appNav [data-nav=clipboard]').first().click();
      await get('[data-clip] [data-select]').first().waitFor();
    }
    async function expectPost(path,body){
      await page.waitForTimeout(60);
      assert.deepEqual(posts.at(-1),['/api/clips/'+path,body]);
    }
    const row=id=>get('[data-clip="'+id+'"] [data-select]');
    const manage=async()=>{await get('.cl-manage summary').click();};
"""


KEYS = r"""
    await openClips();assert.equal(await get('#clq').evaluate(e=>e===document.activeElement),true);
    assert.equal(await get('[data-clip]').count(),30);
    await get('[data-kind]').getByText(/picker alt\+shift\+b/i).waitFor();
    assert.equal(await get('[data-plain]').count(),0);
    await get('#clq').press('Enter');await expectPost('1/copy',{plain:false});
    await get('#clq').press('Control+9');await expectPost('9/copy',{plain:false});
    await get('#clq').press('ArrowDown');assert.equal(await row(2).getAttribute('aria-pressed'),'true');
    assert.equal(await get('.cliptext').innerText(),'Formatted '+html);
    assert.equal(await manager.locator('img').count(),0);
    await row(2).press('Shift+Enter');await expectPost('2/copy',{plain:true});
    await status.getByText(/plain text from Fixture Writer copied to the clipboard/i).waitFor();
    await row(2).press('Alt+p');await expectPost('2/pin',{pinned:true});
    await get('[data-pin]').getByText('Unpin',{exact:true}).waitFor();
    await get('[data-clip="3"] [data-copy]').click();await expectPost('3/copy',{plain:false});
    await row(3).click();await get('[data-plain]').click();await expectPost('3/copy',{plain:true});
    await row(4).click();await get('[data-image] img').waitFor();
    await get('[data-plain]').click();await expectPost('4/copy',{plain:true});
    await status.getByText(/image description as plain text/i).waitFor();
    await get('[data-primary]').click();await expectPost('4/copy',{plain:false});
    assert.deepEqual(pictures,['/api/clips/4/image']);
    rejectCopy=true;await get('[data-primary]').click();await status.getByText(/couldn.t/i).waitFor();rejectCopy=false;
    await get('[data-next]').click();await row(31).waitFor();assert.equal(await get('[data-clip]').count(),4);
    await row(31).press('Alt+Delete');await expectPost('31/delete',{});await row(32).waitFor();
    await get('[data-prev]').click();await row(1).waitFor();
    await get('#clq').fill('fixture text 33');await row(33).waitFor();assert.equal(await get('[data-clip]').count(),1);
    await get('#clq').fill('no matching fixture');await get('#clstate').getByText('No matching clips.').waitFor();
    await page.evaluate(()=>showClipboard('',500));await row(34).waitFor();assert.equal(await get('[data-clip]').count(),1);
    await get('[data-primary]').click();await expectPost('34/copy',{plain:false});
    await get('[data-all]').click();await row(1).waitFor();
    await page.setViewportSize({width:320,height:720});await narrow();
    assert.equal(await page.evaluate(()=>window.clipInjected),undefined);
    assert.deepEqual(await page.evaluate(()=>window.fakeWrites),[]);
"""

MANAGE = r"""
    await openClips();await manage();await get('[data-skip]').click();await expectPost('skip-next',{});
    await manage();await get('[data-clear]').click();
    assert.equal(await get('[data-confirm]').evaluate(d=>d.matches(':modal')),true);
    assert.equal(await get('[data-cancel]').evaluate(b=>b===document.activeElement),true);
    await get('[data-cancel]').press('Escape');assert.equal(posts.length,1);
    await manage();await get('[data-clear]').click();await get('[data-erase]').click();
    await expectPost('clear',{confirm:'DELETE',keep_pinned:true});await row(2).waitFor({state:'detached'});
    assert.equal(await get('[data-clip]').count(),1);
    await manage();await get('[data-clear-all]').click();assert.equal(await get('[data-erase]').isDisabled(),true);
    await get('[data-typed] input').fill('Delete');assert.equal(await get('[data-erase]').isDisabled(),true);
    await get('[data-typed] input').fill('DELETE');await get('[data-erase]').click();
    await expectPost('clear',{confirm:'DELETE'});await get('#clstate').getByText(/Nothing copied yet/).waitFor();
"""

PRIVACY = r"""
    await openClips();await row(1).click();
    await get('.cl-ai-tools summary').press('Enter');await get('[data-act=summarize]').press('Enter');
    await get('.clipout .go').waitFor();assert.equal((await get('.clipout pre').textContent()).trim(),html);
    assert.equal(await get('.clipout img').count(),0);await get('.clipout .go').click();
    await status.getByText('Transformed text copied to the clipboard.').waitFor();
    await expectPost('1/copy-result',{text:html});assert.deepEqual(await page.evaluate(()=>window.fakeWrites),[]);
    saved.unshift({id:80,ts:start+2,text:'New arrival',app:'Fixture',kind:'text',pinned:false});
    await row(80).waitFor({timeout:7000});assert.equal(await row(1).getAttribute('aria-pressed'),'true');
    assert.equal((await get('.clipout pre').textContent()).trim(),html);
    fail=true;await get('#clq').fill('redo');await get('[data-retry]').waitFor();
    assert.equal(await get('.cliptext').count(),0);fail=false;
    await get('[data-retry]').click();await get('#clstate').getByText(/no matching/i).waitFor();
    await get('#clq').fill('');await row(1).waitFor();
    hold=deferred();arrived=deferred();await get('#clq').fill('hold');await arrived.promise;
    deny=true;
    await page.route('**/api/status',r=>reply(r,{ui_version:1,frames:0,power:{},lock:{locked:true},shield:{enabled:true,healthy:true}}));
    await page.evaluate(()=>refreshStatus());hold.resolve();
    await page.unroute('**/api/status');
    await get('[data-unlock]').waitFor();assert.equal(await get('[data-clip]').count(),0);
    assert.equal(await get('#clq').inputValue(),'');assert.equal(await get('#clq').isDisabled(),true);
    assert.equal(await manager.locator('pre,img').count(),0);assert.ok(!await manager.evaluate(e=>e.innerText.includes('Formatted')));
    await page.evaluate(()=>showClipboard());await get('[data-unlock]').waitFor();assert.equal(await get('dialog.lockov').count(),0);
    deny=false;await page.evaluate(()=>showClipboard('',200));await get('#clstate').getByText(/no longer available/).waitFor();
    await get('[data-all]').click();await row(1).waitFor();
    await page.evaluate(()=>showHome());await get('.clipboard-workspace').waitFor({state:'detached'});
    const before=searches.length;await page.waitForTimeout(3650);assert.equal(searches.length,before);
"""


RESULT_COPY = r"""
    await openClips();
    async function transform(){
      await get('.cl-ai-tools summary').click();
      await get('[data-act=summarize]').click();
      await get('.clipout .go').waitFor();
    }
    await transform();
    const stale=await get('.clipout .go').elementHandle();
    await row(5).click();await stale.evaluate(button=>button.click());
    assert.equal(posts.filter(([p])=>p.endsWith('/copy-result')).length,0);
    await transform();resultStatus=503;await get('.clipout .go').click();
    await status.getByText(/couldn.t complete/i).waitFor();await expectPost('5/copy-result',{text:html});
    resultStatus=423;await get('.clipout .go').click();await get('[data-unlock]').waitFor();
    assert.equal(await get('[data-clip],.clipout .go').count(),0);
    assert.equal(await get('dialog.lockov').count(),0);
    assert.deepEqual(posts.filter(([p])=>p.endsWith('/copy-result')),Array(2).fill(['/api/clips/5/copy-result',{text:html}]));
    assert.deepEqual(await page.evaluate(()=>window.fakeWrites),[]);
"""


CAPTURE = r"""
    await page.clock.install();
    const message=get('[data-capture-message]');
    await openClips();assert.equal(await message.isVisible(),false);  // older manager response
    const ready={history:true,images:false,media:false,paused:false,listening:true,reason:''};
    async function changeCapture(changes, expected){
      capture={...ready,...changes}; await page.clock.fastForward(3700);
      await message.getByText(expected).waitFor();
    }
    await changeCapture({},'Saving plain text only.');
    await changeCapture({images:true},'Saving text and images.');
    await changeCapture({media:true},/image capture is off/i);
    await changeCapture({media:true,images:true},/text, images, formatting, and file lists/i);
    await changeCapture({paused:true},/history is paused/i);assert.equal(await get('[data-capture-on]').textContent(),'Resume history');
    await changeCapture({history:false,paused:true},/clipboard history is off/i);
    // Turn on saves the setting from here, without a trip to Settings.
    const turnedOn=[];
    await page.route('**/api/prefs/all',r=>{turnedOn.push(r.request().postDataJSON());return reply(r,{clipboard_history:true,changed:['clipboard_history']});});
    capture={history:true,images:false,media:false,paused:false,listening:true};
    await get('[data-capture-on]').getByText('Turn on',{exact:true}).click();
    await message.getByText('Saving plain text only.').waitFor();
    assert.deepEqual(turnedOn,[{clipboard_history:true}]);assert.equal(await get('[data-capture-on]').isVisible(),false);
    await changeCapture({listening:false},/listener is unavailable/i);
    await changeCapture({reason:'The source app asked Capy to skip the last copy.'},/Try copying plain text from an allowed app/);
    await changeCapture({reason:'Literal <b>fixture</b>.'},'Literal <b>fixture</b>.');
    assert.equal(await message.locator('b').count(),0);
    fail=true;await page.clock.fastForward(3700);await get('[data-retry]').waitFor();
    assert.equal(await get('[data-clip]').count(),0);
    fail=false;capture={...ready};await page.clock.fastForward(7100);await row(1).waitFor();
    deny=true;await page.clock.fastForward(3700);
    await get('[data-unlock]').waitFor();
    assert.equal(await message.textContent(),'');assert.equal(await get('[data-clip]').count(),0);
    assert.deepEqual(posts,[]);assert.deepEqual(unlocks,[]);
"""

LIVE_SELECTION = r"""
    await page.clock.install();await openClips();
    await row(30).click();await get('.cl-ai-tools summary').click();
    await get('#cllang').selectOption('French');await get('#cllang').focus();
    await page.evaluate(()=>{
      const text=document.querySelector('.cliptext');
      const range=document.createRange();range.selectNodeContents(text);
      const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);
      window.kept=[document.querySelector('#clq'),document.querySelector('[data-clip="5"]'),text,document.querySelector('#cllang')];
    });
    saved.splice(1,0,{id:81,ts:start+2,text:'Live fixture arrival',app:'Fixture',kind:'text',pinned:false});
    await page.clock.fastForward(3700);await row(81).waitFor();
    await get('[data-kind]').getByText(/outside this page/i).waitFor();
    assert.equal(await get('.cliptext').textContent(),'Fixture text 30');
    assert.equal(await page.evaluate(()=>kept.every(n=>n.isConnected) && document.activeElement===kept[3] &&
      kept[3].value==='French' && window.getSelection().toString()==='Fixture text 30'),true);
    saved.splice(saved.findIndex(r=>r.id===30),1);
    await page.clock.fastForward(3700);await get('.cliptext').getByText('Fixture text 1',{exact:true}).waitFor();
    assert.equal(await row(1).getAttribute('aria-pressed'),'true');
    assert.equal(await page.evaluate(()=>kept[2].isConnected),false);
    await manage();await get('[data-clear-all]').click();await get('[data-typed] input').fill('DEL');
    saved.splice(1,0,{id:82,ts:start+3,text:'Second arrival',app:'Fixture',kind:'text',pinned:false});
    await page.clock.fastForward(3700);await row(82).waitFor({state:'attached'});
    assert.equal(await get('[data-typed] input').inputValue(),'DEL');
    assert.equal(await get('[data-typed] input').evaluate(e=>e===document.activeElement),true);
    assert.deepEqual(posts,[]);
"""

IMAGE_PREF = r"""
    capture={history:true,images:false,media:false,paused:false,listening:true,reason:''};
    const writes=[], grant=deferred(), prompt=deferred();let authorized=false;
    await page.route('**/api/hub/prefs',r=>reply(r,{hub_hotkey:'copilot'}));
    await page.route('**/api/prefs/all',r=>{
      if(r.request().method()==='GET')return reply(r,{clipboard_history:true,clipboard_media:false,
        lock_minutes:0,retention_days:14,interval_seconds:5,idle_pause_seconds:60});
      writes.push(r.request().postDataJSON());
      return authorized?reply(r,{clipboard_images:true,changed:['clipboard_images']}):reply(r,{locked:true},423);
    });
    await page.route('**/api/unlock',async r=>{prompt.resolve();await grant.promise;authorized=true;return reply(r,{unlocked:true});});
    await openClips();await get('[data-capture-settings]').click();await get('#pref-clipboard_images').waitFor();
    assert.equal(await get('#pref-clipboard_history').evaluate(e=>e===document.activeElement),true);
    const images=get('#pref-clipboard_images'),media=get('#pref-clipboard_media');
    assert.equal(await media.isChecked(),false);assert.equal(await images.isChecked(),false);
    await images.click();await prompt.promise;await get('dialog.lockov').waitFor();
    assert.deepEqual(writes,[{clipboard_images:true}]);
    grant.resolve();await get('#pmsg2').getByText('Saved.').waitFor();
    assert.deepEqual(writes,[{clipboard_images:true},{clipboard_images:true}]);
    assert.equal(await images.isChecked(),true);assert.equal(await media.isChecked(),false);
"""

HANDOFF = r"""
    await openClips();
    await page.setViewportSize({width:360,height:740});
    await page.evaluate(()=>showClipboard('',500));await row(34).waitFor();
    const hide=()=>page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
    const restore=()=>page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
    await hide();assert.equal(await get('[data-clip], .cliptext').count(),0);
    await restore();await get('[data-clip] [data-select]').first().waitFor();
    assert.equal(await get('[data-clip]').count(),1);
    assert.equal(await row(34).getAttribute('aria-pressed'),'true');
    const asks=[];
    await page.route('**/api/attachments/ask', route=>{
      asks.push(route.request().postDataJSON());return reply(route,{answer:'Fixture clip answer'});
    });
    await get('[data-use-capy]').press('Enter');
    await get('#localItemChip').getByText(/Fixture Notes/).waitFor();assert.deepEqual(asks,[]);
    await get('#hubq').fill('Read the cited clip');await get('#hubq').press('Enter');
    await get('#localItemReply').getByText('Fixture clip answer').waitFor();
    assert.deepEqual(asks,[{question:'Read the cited clip',attachment:{kind:'clip',id:34}}]);
    await page.getByRole('button',{name:'Open navigation'}).press('Enter');
    await get('#appNav [data-nav=clipboard]').press('Enter');await row(1).waitFor();
    await get('#clq').fill('Fixture text 33');await row(33).waitFor();
    await hide();assert.equal(await get('#clq').inputValue(),'');
    const before=searches.length;
    await restore();await get('[data-all]').waitFor();
    assert.equal(await get('[data-clip], .cliptext').count(),0);
    assert.equal(searches.length,before);
    await get('[data-all]').press('Enter');await row(1).waitFor();
    await narrow();assert.deepEqual(posts,[]);assert.deepEqual(await page.evaluate(()=>window.fakeWrites),[]);
"""

LABELS = r"""
    saved[3].app=saved[4].app=saved[0].app;
    saved[3].text='Image · 297 × 163 (from 594 × 326)';
    Object.assign(saved[4],{kind:'image',text:'Image · 10 × 12 C:\\Private\\fixture.png'});
    const sent=[];
    page.on('request',request=>{if(request.method()==='POST')sent.push(new URL(request.url()).pathname);});
    await page.evaluate(()=>{
      const original=window.useInCapy;
      window.useInCapy=item=>{window.fixtureHandoff=item;return original(item);};
    });
    await openClips();await page.setViewportSize({width:360,height:740});
    for(const [id,label] of [[1,'Fixture Notes'],[4,'Image · 297 × 163'],[5,'Image']]){
      await row(id).press('Space');
      if(id!==1)await get('[data-image] img').waitFor();
      await get('[data-use-capy]').press('Enter');
      await get('#localItemChip [data-item-label]').getByText('Clipboard clip · '+label,{exact:true}).waitFor();
      assert.deepEqual(await page.evaluate(()=>window.fixtureHandoff),{kind:'clip',id,label});
      await narrow();
      await page.getByRole('button',{name:'Open navigation'}).press('Enter');
      await get('#appNav [data-nav=clipboard]').press('Enter');await row(1).waitFor();
    }
    assert.deepEqual(pictures,['/api/clips/4/image','/api/clips/5/image']);
    assert.deepEqual(sent,[]);assert.deepEqual(await page.evaluate(()=>window.fakeWrites),[]);
"""


class ClipboardWorkspaceTests(unittest.TestCase):
    def exercise(self, scenario):
        suite.SecondaryToolsUI.check_view(self, FIXTURE + scenario)

    def test_keyboard_formats_search_and_paging(self):
        self.exercise(KEYS)

    def test_capture_status_legacy_privacy_and_lock(self):
        self.exercise(CAPTURE)

    def test_poll_preserves_controls_and_offpage_selection(self):
        self.exercise(LIVE_SELECTION)

    def test_restore_link_and_filter_scope_before_handoff(self):
        self.exercise(HANDOFF)

    def test_bitmap_and_text_from_same_app_have_distinct_private_labels(self):
        self.exercise(LABELS)

    def test_independent_image_preference_uses_unlock_and_apply(self):
        self.exercise(IMAGE_PREF)

    def test_ignore_clear_and_confirmations(self):
        self.exercise(MANAGE)

    def test_protected_result_copy_failure_lock_and_stale_selection(self):
        self.exercise(RESULT_COPY)

    def test_private_preview_lifecycle_and_retry(self):
        self.exercise(PRIVACY)
