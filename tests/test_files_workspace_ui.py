"""Offline Files navigation and result scope, using signed IDs for disposable files."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_capyplugins_ui as browser_fixture

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


FIXTURE = r"""
const {chromium} = require("playwright"), assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const cfg = JSON.parse(fs.readFileSync(0,"utf8"));
(async () => {
  const browser = await chromium.launch({executablePath:cfg.browser, headless:true,
    args:["--disable-background-networking","--disable-component-update","--disable-sync","--no-proxy-server"]});
  try {
    const context = await browser.newContext({offline:true,serviceWorkers:"block",viewport:{width:380,height:800}});
    const page = await context.newPage();
    const rows = cfg.items, log = [], asks = [], errors = [], unexpected = [];
    let locked = false, changed = false, hold, release;
    const html = fs.readFileSync(path.join(cfg.web,"index.html"),"utf8");
    const assets = new Set([...html.matchAll(/(?:src|href)="\/([\w.-]+\.(?:js|css|png))"/g)].map(m=>m[1]));
    page.setDefaultTimeout(4500);
    page.on("pageerror",e=>errors.push(String(e)));
    await page.addInitScript(({lifecycle, mac}) => {
      localStorage.mrBriefed = new Date().toLocaleDateString();
      if (!lifecycle && !mac) return;
      window.chrome ??= {};
      window.chrome.webview = new EventTarget();
      if (mac) {
        window.nativeMessages = [];
        window.chrome.webview.platform = "macos";
        window.chrome.webview.postMessage = message => window.nativeMessages.push(message);
        return;
      }
      // Finish the synthetic response even if the UI aborts while hidden.
      const original = window.fetch;
      window.fetch = (url, options) => {
        if (url !== "/api/attachments/ask") return original(url, options);
        const {signal, ...transport} = options;
        signal.addEventListener("abort", () => window.fixtureAborted = true);
        return original(url, transport);
      };
    }, {lifecycle:cfg.handoff, mac:cfg.mac});
    await context.route("**/*", async route=>{
      const req=route.request(), url=new URL(req.url()), p=url.pathname, asset=p.slice(1);
      if (url.origin!=="https://files.invalid") {unexpected.push(p); return route.abort();}
      if (p==="/") return route.fulfill({contentType:"text/html",body:html});
      if (assets.has(asset)) return route.fulfill({path:path.join(cfg.web,asset)});
      const body=req.method()==="POST"?req.postDataJSON():null;
      log.push({p,body,q:url.searchParams.get("q")});
      const json = (data,status=200)=>route.fulfill({json:data,status});
      if (p==="/api/status") return json({ui_version:1, frames:0, lock:{locked}, shield:{enabled:true,healthy:true}, power:{}});
      if (p==="/api/lock/status") return json({locked});
      if (p==="/api/export/targets") return json({apple_notes:false,reminders:"",open_app:false});
      if (cfg.emptyRoots && p==="/api/unlock") {locked=false;return json({unlocked:true});}
      if (cfg.emptyRoots && p==="/api/files/passages") {
        assert.equal(locked,false);
        return json({receipt:"fixture-receipt",passages:[{file_id:19,page:2,kind:"pdf",name:"Sample.pdf",folder:"Fixture",mtime:1730000000,text:"Indigo."}]});
      }
      if (cfg.emptyRoots && p==="/api/files/answer") {
        assert.equal(locked,false);assert.equal(req.headers()["x-myrecall"],"1");assert.equal(body.receipt,"fixture-receipt");
        return route.fulfill({contentType:"text/plain",body:"Indigo [1]."});
      }
      if (cfg.emptyRoots && p==="/api/files/open") {
        assert.deepEqual(body,{id:19,page:2,mtime:1730000000});
        return json({opened:true});
      }
      if (p==="/api/utilities/find/resume" || p==="/api/utilities/find/status")
        return json({roots:cfg.emptyRoots?[]:["C:\\Fixture"],count:cfg.emptyRoots?0:5,phase:"idle",scanned:0,live:false});
      if (p==="/api/utilities/find/search") {
        const found = cfg.emptyRoots || body.query==="missing" ? [] : body.mode==="semantic" ? [rows[1]] :
          body.offset ? rows.slice(2) : [rows[0],rows[1],{...rows[0],kind:"folder",name:"Subfolder",id:undefined},
            {...rows[1],name:"Stale.txt",id:undefined}];
        return json({mode:body.mode, results:found, next_offset:found.length===4?4:null});
      }
      if (p==="/api/attachments/ask") {
        asks.push(body);
        assert.equal(req.headers()["x-myrecall"],"1");
        if (hold) {hold();hold=null;await new Promise(r=>release=r);}
        if (changed) return json({error:"The attachment changed. Select it again."},409);
        return json({answer:"Fixture answer <script>ignored</script>"});
      }
      if (cfg.mac && p==="/api/attachments/discard-selection") return json({ok:true});
      if (p==="/api/hub/inbox" || p==="/api/hub/recent") return json([]);
      if (p==="/api/hub/prefs") return json({});
      if (p==="/api/context/window") return json({});  // Ask Capy names the window behind it: none here
      if (p==="/api/setup") return json({state:"ready"});  // the first-run card asks whether the chat model is here
      if (p==="/api/chat-archive") return json([]);
      if (p==="/api/llm/prepare") return json({started:false});  // Ask Capy focus warms the chat model
      if (p==="/api/context/prefetch") return json({started:false});  // the panel opened: the window is read ahead
      if (p==="/api/utilities/find/reveal") return json({revealed:true});
      unexpected.push(p);return json({error:"Unexpected request"},404);
    });
    const get = s=>page.locator(s), host="https://files.invalid/";
    if (cfg.emptyRoots) {
      const question="What color is in the fixture?";
      const contentCalls=()=>log.filter(c=>c.p.startsWith("/api/files/"));
      await page.goto(host+"?view=files");
      const openIndex=page.getByRole("button",{name:"Ask the existing content index"});
      await openIndex.waitFor();await get("#findQuery").fill(question);
      assert.equal(await get("#findAsk").isVisible(),false);
      locked=true;
      await openIndex.press("Enter");await get("[data-utility-locked]").waitFor();
      assert.equal(await get("#hubq").count(),0);
      assert.equal(log.some(c=>c.p==="/api/unlock"),false);
      assert.deepEqual(contentCalls(),[]);
      await get("[data-utility-locked] button").press("Enter");
      await page.getByRole("heading",{name:"Ask your files"}).waitFor();
      assert.equal(await get("#hubq").inputValue(),question);
      assert.equal(await get("#compactMode").getAttribute("data-mode"),"files");
      assert.equal(await get("#localItemChip").count(),0);
      assert.deepEqual(contentCalls(),[]);
      await get("#hubq").press("Enter");
      await get("#conv").getByRole("list",{name:"Sources"}).getByRole("button",{name:/^File: /}).waitFor();
      assert.deepEqual(contentCalls().map(c=>[c.p,c.q??c.body.q]),[
        ["/api/files/passages",question],["/api/files/answer",question]]);
      await get("#conv").getByRole("button",{name:"[1]",exact:true}).press("Enter");
      const passage=page.getByRole("dialog",{name:"Cited file passage"});
      await passage.getByText("Indigo.",{exact:true}).waitFor();
      await passage.getByRole("button",{name:"Open file"}).click();
      await passage.getByRole("button",{name:"Close"}).click();
      const before=log.length;
      await page.goto(host+"?view=askfiles&q="+encodeURIComponent("Legacy <draft>"));
      await page.getByRole("heading",{name:"Ask your files"}).waitFor();
      assert.equal(await get("#hubq").inputValue(),"Legacy <draft>");
      assert.equal(await get("#findQuery").count(),0);
      assert.ok(!log.slice(before).some(c=>c.p.startsWith("/api/utilities/find/")));
      assert.equal(contentCalls().length,3);
      assert.ok(log.filter(c=>c.p.startsWith("/api/utilities/find/")).every(c=>
        c.p.endsWith("/resume") || (c.p.endsWith("/search") && c.body.mode==="name")));
      assert.deepEqual(asks,[]);assert.deepEqual(errors,[]);assert.deepEqual(unexpected,[]);
      return;
    }
    const filesPage = async () => {
      await get("#capyFindView h1").waitFor(); await get("#findResults .mitem").first().waitFor();
      assert.match(await get("#capyFindView h1").textContent(),/Files/);
      assert.equal(await get('#appNav [data-nav="files"]').getAttribute("aria-current"),"page");
      assert.equal(await get('#appNav [data-nav="capyfind"]').count(),0);
      assert.equal(await get("header .search").isVisible(),false);
      assert.equal(await get("#findContentIndex").isVisible(),false);
    };
    if (cfg.mac) {
      await page.goto(host+"?overlay=1&view=files");
      const send = data => page.evaluate(data =>
        window.chrome.webview.dispatchEvent(new MessageEvent("message", {data})), data);
      await send({type:"show", view:"files", bg:"native"});
      await filesPage();
      await get("#findResults .mitem").first().press("Space");
      await page.waitForFunction(id => window.nativeMessages.includes("quick-look:" + id), rows[0].id);
      assert.ok(await page.getByRole("button", {name:"Quick Look"}).first().isVisible());
      await send({type:"quick-look-error"});
      await get("#findError").getByText("Quick Look couldn’t open this file.").waitFor();
      const id = "a".repeat(32);
      await send({type:"service-selection", selection:{id, label:"Selected text", preview:"A <script> tag as text."}});
      await page.getByRole("heading", {name:"Ask about this selection"}).waitFor();
      assert.deepEqual(asks, []);
      await get("#localSelectionPreview summary").click();
      await get("#localSelectionPreview blockquote").getByText("A <script> tag as text.").waitFor();
      assert.equal(await get("#localSelectionPreview script").count(), 0);
      await get("#hubq").fill("What did I select?");
      await get("#hubq").press("Enter");
      await get("#localItemReply").getByText(/Fixture answer/).waitFor();
      assert.deepEqual(asks, [{question:"What did I select?", attachment:{kind:"selection", id}}]);
      const discarded = page.waitForRequest(req => req.url().endsWith("/api/attachments/discard-selection"));
      await send({type:"hide"});
      assert.deepEqual((await discarded).postDataJSON(), {id});
      assert.equal(await get("#localSelectionPreview").count(), 0);
      assert.deepEqual(errors, []);
      assert.deepEqual(unexpected, []);
      return;
    }
    if (cfg.handoff) {
      await page.goto(host+"?view=files");await filesPage();
      const bridge = type => page.evaluate(type =>
        window.chrome.webview.dispatchEvent(new MessageEvent("message",{data:{type}})),type);
      const question=get("#findQuestion"), ask=get("#findAskSubmit"), answer=get("#findAnswer");
      await get("#findAsk summary").press("Enter");await question.fill("Private file draft");
      const started=new Promise(r=>hold=r);
      await ask.press("Enter");await started;await bridge("hide");
      const response=page.waitForResponse(r=>r.url().endsWith("/api/attachments/ask"));
      release();await response;
      assert.equal(await question.inputValue(),"");
      assert.equal(await page.evaluate(()=>window.fixtureAborted),true);
      await bridge("show");
      assert.equal(await answer.textContent(),"");
      assert.equal(await get("#findAsk").evaluate(el=>el.open),false);
      await get("#findAsk summary").press("Enter");
      assert.equal(await get("#findChoices :checked").count(),0);
      await get("#findChoices input").first().check();await question.fill("Second explicit question");
      await question.press("Enter");await answer.getByText(/Fixture answer/).waitFor();
      await page.evaluate(()=>window.dispatchEvent(new Event("pagehide")));
      assert.equal(await answer.textContent(),"");assert.equal(await question.inputValue(),"");
      assert.deepEqual(asks.map(body=>body.question),["Private file draft","Second explicit question"]);
      assert.deepEqual(errors,[]);assert.deepEqual(unexpected,[]);
      return;
    }
    await page.goto(host+"?view=capyfind&q=indigo");await filesPage();
    assert.equal(await get("#findQuery").inputValue(),"indigo");
    assert.equal(log.filter(c=>c.body?.mode==="name").at(-1).body.query,"indigo");
    assert.equal(await get("button[data-use-file]").count(),2);
    await get("#findResults [data-find-reveal]").first().click();
    await get("#findMessage").getByText("Selected in Explorer.").waitFor();
    assert.ok(log.some(c=>c.p==="/api/utilities/find/reveal" && c.body.path===rows[0].path));
    await get("#findMore").click(); await get("#findResults .mitem").nth(4).waitFor();
    await get("#findAsk summary").click();
    const choices=get("#findChoices input");
    assert.equal(await choices.count(),5);
    await choices.nth(2).check();await choices.nth(3).check();
    assert.equal(await choices.nth(4).isDisabled(),true);
    await choices.nth(2).uncheck();await choices.nth(3).uncheck();
    await choices.nth(1).uncheck();await choices.nth(2).check();
    await get("#findQuestion").fill("Which files mention indigo?");await get("#findAskSubmit").press("Enter");
    await get("#findAnswer").getByText("Fixture answer <script>ignored</script>",{exact:true}).waitFor();
    assert.equal(await get("#findAnswer script").count(),0);
    assert.deepEqual(asks[0],{question:"Which files mention indigo?",attachments:[0,2].map(i=>({kind:"file",id:rows[i].id}))});
    changed=true;await get("#findAskSubmit").click();
    await get("#findAskStatus").getByText("The attachment changed. Select it again.").waitFor();
    assert.equal(await get("#findAnswer").textContent(),"");changed=false;
    let started=new Promise(r=>hold=r);
    await get("#findAskSubmit").click();await started;
    await get("#findQuery").fill("missing");release();
    await get("#findMessage").getByText(/No matching/).waitFor();
    assert.equal(await get("#findAsk").isVisible(),false);
    assert.equal(await get("#findAnswer").textContent(),"");
    const before = log.filter(c=>c.body?.mode==="semantic").length;
    await get("#findMode").selectOption("semantic");await get("#findQuery").fill("color topic");
    assert.equal(log.filter(c=>c.body?.mode==="semantic").length,before);
    await get("#findQuery").press("Enter"); await get("#findResults .mitem").first().waitFor();
    assert.equal(await get("#findResults .mitem").count(),1);
    await get("#findAsk summary").click();await get("#findQuestion").fill("What does it say?");
    started=new Promise(r=>hold=r);await get("#findAskSubmit").click();await started;
    locked=true;release();await get("[data-utility-locked]").waitFor();
    assert.equal(await get("#findResults").count(),0);
    assert.deepEqual(asks.at(-1),{question:"What does it say?",attachment:{kind:"file",id:rows[1].id}});
    locked=false;
    await page.goto(host+"?view=files");await filesPage();
    assert.equal(await get("#findQuery").inputValue(),"");
    await get("#findResults button[data-use-file]").first().press("Enter");
    await get("#localItemChip").getByText(new RegExp(rows[0].name.replace(".","\\."))).waitFor();
    await page.getByRole("button",{name:"Open navigation"}).press("Enter");
    await get('#appNav [data-nav="files"]').press("Enter");await filesPage();
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.goto(host+"?view=find&q=legacy");await filesPage();
    assert.equal(await get("#findQuery").inputValue(),"legacy");
    assert.deepEqual(errors,[]);assert.deepEqual(unexpected,[]);
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
"""


class FilesWorkspaceBrowser(unittest.TestCase):
    def run_fixture(self, **options):
        runtime = browser_fixture.PluginsBrowserTests
        runtime.setUpClass()
        cfg = dict(runtime.config, web=str(APP / "web"), **options)
        run = subprocess.run([runtime.node, "-e", FIXTURE], env=runtime.env, input=json.dumps(cfg),
                             encoding="utf-8", capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_empty_filename_roots_open_protected_content_index(self):
        self.run_fixture(emptyRoots=True)

    def signed_file_fixture(self, **options):
        from attachments import file_result_id
        with tempfile.TemporaryDirectory(prefix="capy-files-browser-") as temporary:
            root = Path(temporary)
            items = []
            for i, name in enumerate(("Indigo.txt", "Plan.txt", "Appendix.txt", "Note.txt", "Other.txt"), 1):
                path = root / name
                path.write_text("Synthetic signed file.", encoding="utf-8")
                info = path.lstat()
                row = dict(id=i, path=str(path), root=str(root), kind="file", size=info.st_size, mtime=info.st_mtime)
                token = file_result_id(row, info)
                self.assertIsInstance(token, str)
                items.append({**row, "name":name, "id":token})
            self.run_fixture(items=items, **options)

    def test_routes_scoped_answers_and_use_in_capy(self):
        self.signed_file_fixture()

    def test_private_file_question_handoff_and_late_reply(self):
        self.signed_file_fixture(handoff=True)

    def test_mac_quick_look_and_explicit_service_draft(self):
        self.signed_file_fixture(mac=True)
