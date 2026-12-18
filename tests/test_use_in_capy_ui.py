"""Use in Capy in the real web shell with synthetic records and an offline app transport."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_history_rewind_ui as history


SETUP = r"""
    await page.evaluate(()=>refreshStatus());
    const asks=[], otherPosts=[];
    const content='<b>Indigo fixture</b>';
    let askStatus=200, answer={answer:content}, waitForAsk, finishAsk, privateLock=false;
    await page.route('**/api/attachments/ask',async r=>{
      const req=r.request();
      assert.equal(req.method(),'POST');assert.equal(req.headers()['x-myrecall'],'1');
      assert.equal(req.headers()['content-type'],'application/json');
      asks.push(req.postDataJSON());
      if(waitForAsk){waitForAsk();waitForAsk=null;await new Promise(done=>{finishAsk=done;});}
      await r.fulfill({status:askStatus,json:answer}).catch(()=>{});
    });
    page.on('request',req=>{
      if(req.method()==='POST' && new URL(req.url()).pathname!=='/api/attachments/ask')otherPosts.push(new URL(req.url()).pathname);
    });
    await page.route('**/api/lock/status',r=>r.fulfill({json:{locked:privateLock}}));
    await page.route('**/api/clips/manager*',r=>r.fulfill({json:{items:[
      {id:73,kind:'text',ts:start,pinned:false,app:'Fixture Notes',text:'Private clip body'}
    ],more:false}}));
    const chip=get('#localItemChip'), field=get('#hubq'), result=get('#localItemReply'), status=get('#attachmentStatus');
    const remove=page.getByRole('button',{name:'Remove attachment'});
    const type=async (text)=>{await field.fill(text);await field.press('Enter');};
    async function file(){
      await page.evaluate(id=>window.useInCapy({kind:'file',id,label:'<b>Fixture file</b>',path:'private-path',text:'private-body'}),signedFile);
      await chip.getByText('File · <b>Fixture file</b>').waitFor();assert.equal(await chip.locator('b').count(),0);
    }
    const expectClean=async ()=>{
      assert.equal(await chip.count(),0);assert.equal(await get('#localItemReply p').count(),0);
      assert.ok(!await page.locator('main').innerText().then(t=>t.includes('Private question')));
      assert.deepEqual(await page.evaluate(()=>hub.chat),[]);assert.deepEqual(otherPosts,[]);
    };
"""

SOURCES = r"""
    await page.evaluate(()=>{hub.mode='settings';hub.web=true;hub.deep=true;hub.speak=true;});
    await get('#appNav [data-nav=clipboard]').first().click();
    await page.getByRole('button',{name:'Use in Capy',exact:true}).click();
    await chip.getByText('Clipboard clip · Fixture Notes').waitFor();
    assert.equal(await field.inputValue(),'');assert.equal(await field.evaluate(n=>n===document.activeElement),true);
    await field.press('Enter');assert.equal(asks.length,0);
    await type('  Private question about this clip  ');
    await result.getByText(content,{exact:true}).waitFor();
    assert.equal(await result.locator('b').count(),0);
    assert.deepEqual(asks,[{question:'Private question about this clip',attachment:{kind:'clip',id:73}}]);
    await remove.click();await get('#conv').waitFor({state:'attached'});await expectClean();
    await get('#appNav [data-nav=timeline]').click();
    await get('.card[data-id="8"]').click();await get('#viewer').getByRole('button',{name:'Use in Capy'}).click();
    await chip.getByText(/History moment/).waitFor();assert.equal(await get('#viewer.open').count(),0);
    await type('Read this moment');await result.getByText(content,{exact:true}).waitFor();
    assert.deepEqual(asks[1],{question:'Read this moment',attachment:{kind:'moment',id:8,captured_at:items[7].ts}});
    await file();await type('Read this file');await result.getByText(content,{exact:true}).waitFor();
    assert.deepEqual(asks[2],{question:'Read this file',attachment:{kind:'file',id:signedFile}});
    assert.equal(await page.evaluate(()=>JSON.stringify(hub.chat).includes('Indigo')),false);
    assert.deepEqual(otherPosts,[]);
"""

FAILURES = r"""
    for(const obj of [{kind:'file',id:'55'},{kind:'file',id:55},{kind:'file',id:'bad.path'},{kind:'clip',id:signedFile},{kind:'moment',id:3},{kind:'clip',id:-1},{kind:'uri',id:1}]){
      assert.equal(await page.evaluate(o=>window.useInCapy(o),obj),false);
    }
    await file();askStatus=503;await type('Private question for retry');await status.getByText(/ready to retry/).waitFor();
    assert.equal(await field.inputValue(),'Private question for retry');assert.equal(asks.length,1);
    askStatus=200;answer={answer:7};await field.press('Enter');await status.getByText(/ready to retry/).waitFor();
    assert.equal(await result.locator('p').count(),0);
    answer={answer:content};await field.press('Enter');await result.getByText(content,{exact:true}).waitFor();
    askStatus=409;await type('Private question for missing item');
    await status.getByText(/no longer available/).waitFor();await expectClean();
    await file();askStatus=423;await type('Private question while locked');
    await status.getByText(/Access changed/).waitFor();await expectClean();
    privateLock=true;
    await page.evaluate(id=>useInCapy({kind:'file',id,label:'Never expose this label'}),signedFile);
    await status.getByText(/Unlock Capy/).waitFor();
    assert.ok(!await get('#main').innerText().then(s=>s.includes('Never expose this label')));
    assert.deepEqual(unlocks,[]);assert.deepEqual(otherPosts,[]);
"""

FOLLOWUPS = r"""
    await file();
    const first='Private question one', followup='Private question two';
    const send=get('#hubform button[type=submit]');
    const focused=locator=>locator.evaluate(n=>n===document.activeElement);
    const turns=()=>result.locator('p').allTextContents();
    await field.fill(first);await send.focus();await send.press('Enter');
    await result.getByText(content,{exact:true}).waitFor();
    assert.ok(await focused(field));assert.equal(await field.inputValue(),'');

    const ax=await page.context().newCDPSession(page);
    const nodes=(await ax.send('Accessibility.getFullAXTree')).nodes;
    const log=nodes.find(n=>n.role.value==='log' && n.name.value==='Questions and answers about this item');
    const prop=(n,key)=>n.properties.find(p=>p.name===key)?.value.value;
    assert.ok(log);assert.equal(prop(log,'live'),'polite');assert.equal(prop(log,'relevant'),'additions');
    assert.equal(prop(log,'atomic'),false);
    assert.equal(nodes.find(n=>n.role.value==='textbox' && n.name.value==='Ask Capy').description.value,
      'File · <b>Fixture file</b> On-device answer from the attached item');
    await ax.detach();

    const pending=new Promise(done=>{waitForAsk=done;});askStatus=503;
    await type(followup);await pending;
    await status.getByText(/Reading the selected item/).waitFor();
    assert.deepEqual(await turns(),[first,content]);
    finishAsk();await status.getByText(/ready to retry/).waitFor();
    assert.deepEqual(await turns(),[first,content]);assert.equal(await field.inputValue(),followup);
    assert.ok(await focused(field));

    const retry=new Promise(done=>{waitForAsk=done;});askStatus=200;answer={answer:'Second fixture answer.'};
    await field.press('Enter');await retry;
    await page.keyboard.press('Shift+Tab');assert.ok(await focused(remove));
    await page.keyboard.press('Shift+Tab');assert.ok(await focused(result));finishAsk();
    await result.getByText(answer.answer,{exact:true}).waitFor();
    assert.ok(await focused(result));assert.equal(await field.inputValue(),'');
    assert.deepEqual(await turns(),[first,content,followup,answer.answer]);
    assert.equal(await status.textContent(),'');
    assert.deepEqual(asks,[first,followup,followup].map(question=>({question,attachment:{kind:'file',id:signedFile}})));

    const failed=new Promise(done=>{waitForAsk=done;});askStatus=503;
    await type('Private question after grant loss');await failed;
    privateLock=true;finishAsk();await status.getByText(/verify access/).waitFor();
    await expectClean();assert.equal(await result.count(),0);
"""

LIFECYCLE = r"""
    await file();
    const started=new Promise(done=>{waitForAsk=done;});
    await type('Private question pending');await started;
    await page.evaluate(()=>document.querySelector('#hubform').requestSubmit());
    assert.equal(asks.length,1);
    await get('#appNav [data-nav=clipboard]').first().click();
    await get('#clq').waitFor();finishAsk();
    await page.waitForTimeout(80);await expectClean();assert.equal(asks.length,1);
    await file();await type('Private question answered');await result.getByText(content,{exact:true}).waitFor();
    locked=true;await page.evaluate(()=>refreshStatus());await expectClean();locked=false;
    await page.evaluate(()=>refreshStatus());await file();await field.fill('Private question drafted');
    await page.evaluate(()=>window.dispatchEvent(new CustomEvent('capy-shield-protection')));
    await expectClean();
    await file();await field.fill('Private question in hidden view');
    await page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));await expectClean();
    await file();const busy=new Promise(done=>{waitForAsk=done;});
    await type('Private question recheck');await busy;privateLock=true;finishAsk();
    await status.getByText(/verify access/).waitFor();await expectClean();
    assert.equal(asks.length,3);
"""


class UseInCapyTests(unittest.TestCase):
    def setUp(self):
        offline = history.FIXTURE.replace("'--no-proxy-server'", "'--proxy-server=http://blocked.invalid:80',"
            "'--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost',"
            "'--edge-skip-compat-layer-relaunch'")
        self.enterContext(patch.object(history, "FIXTURE", offline))
        self.enterContext(patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "app"), *sys.path]))

    def exercise(self, checks):
        from attachments import file_result_id
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "palette.txt"
            source.write_text("Indigo fixture", encoding="utf-8")
            info = source.lstat()
            row = {"id":55, "kind":"file", "path":str(source), "root":folder, "size":info.st_size, "mtime":info.st_mtime}
            token = file_result_id(row, info)
            self.assertRegex(token, r"^55\.[0-9a-f]{64}$")
            history.HistoryRewindUI.run_browser(self, "const signedFile=" + json.dumps(token) + ";\n" + SETUP + checks)

    def test_signed_file_reaches_the_installed_http_handler(self):
        import test_attachments as backend
        fixture = backend.AttachmentTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        ref, _ = fixture.find("palette.txt", b"Indigo sample from the selected file.")
        config = json.dumps({"origin":"http://127.0.0.1:" + str(fixture.addr[1]), "ref":ref})
        history.HistoryRewindUI.run_browser(self, "const local=" + config + ";\n" + r"""
          await page.context().addCookies([{url:local.origin,name:'myrecall',value:'fixture',httpOnly:true,sameSite:'Strict'}]);
          const writes=[], asks=[];
          const resume='/api/utilities/find/resume', search='/api/utilities/find/search';
          await page.route(local.origin+'/**',r=>{
            const p=new URL(r.request().url()).pathname;
            if(p==='/api/llm/prepare')return r.fulfill({json:{started:false}});  // Ask Capy focus warms the chat model
            if(r.request().method()==='POST')writes.push(p);
            if(p==='/api/attachments/ask')asks.push(r.request().postDataJSON());
            if([resume,search,'/api/attachments/ask','/api/lock/status','/'].includes(p) || files.has(p.slice(1)))return r.continue();
            const shield={enabled:true,healthy:true};
            return r.fulfill({json:({'/api/status':{ui_version:1,frames:0,shield,lock:{locked:false},power:{}},
              '/api/hub/prefs':{briefing_auto:false},'/api/hub/inbox':[],'/api/shield/status':shield})[p]||{}});
          });
          await page.goto(local.origin+'/?view=home');await page.evaluate(()=>refreshStatus());
          await page.evaluate(()=>showCapyFind('palette'));
          await get('#findResults').getByRole('button',{name:'Use in Capy'}).click();
          await get('#localItemChip').getByText('File · palette.txt').waitFor();assert.deepEqual(writes,[resume,search]);
          await get('#hubq').fill('What color is in the palette?');await get('#hubq').press('Enter');
          await get('#localItemReply').getByText('Fixture answer.',{exact:true}).waitFor();
          assert.deepEqual(writes,[resume,search,'/api/attachments/ask']);
          assert.deepEqual(asks,[{question:'What color is in the palette?',attachment:local.ref}]);
        """)
        fixture.model.assert_called_once()
        material, image = fixture.model_input()
        self.assertEqual(material["text"], "Indigo sample from the selected file.")
        self.assertEqual(material["question"], "What color is in the palette?")
        self.assertIsNone(image)

    def test_clip_moment_and_file_use_manual_local_ask(self):
        self.exercise(SOURCES)

    def test_second_question_retry_focus_and_announcements(self):
        self.exercise(FOLLOWUPS)

    def test_ui_update_preserves_attached_item_and_previous_answer(self):
        self.exercise(r"""
          await file();
          await type('Which color?');await result.getByText(content,{exact:true}).waitFor();
          await page.evaluate(async()=>{window._uiv = -1; await refreshStatus();});
          await field.fill('Can I still ask?');
          assert.equal(await field.inputValue(),'Can I still ask?');
          assert.equal(await result.getByText(content,{exact:true}).count(),1);
          await page.evaluate(()=>{window._uiv=1;});
        """)

    def test_errors_retry_and_unavailable_records(self):
        self.exercise(FAILURES)

    def test_navigation_lock_and_late_results(self):
        self.exercise(LIFECYCLE)
