"""Local attachment HTTP tests. All source records, files, grants, and model replies are synthetic."""
import base64
from contextlib import closing
import http.client
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import attachments
import capyfind
import clipstore
import myrecall as mr


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="capy-attachments-")))
        self.data, self.library = self.root / "private", self.root / "library"
        self.data.mkdir()
        self.library.mkdir()
        self.frames = self.data / "frames"
        self.frames.mkdir()
        self.enterContext(patch.object(mr, "DATA", self.data))
        self.enterContext(patch.object(mr, "FRAMES", self.frames))
        self.enterContext(patch.object(mr, "DB_PATH", self.data / "history.db"))
        self.enterContext(patch.object(mr, "decrypt", side_effect=bytes))
        self.enterContext(patch.object(mr, "ensure_llm", side_effect=AssertionError("real model")))
        self.enterContext(patch.object(mr, "stream_chat", side_effect=AssertionError("unscoped chat")))
        self.grant = b"fixture grant"
        self.enterContext(patch.object(mr.LOCK, "locked", side_effect=lambda cfg: not self.grant))
        self.get_grant = Mock(side_effect=lambda: self.grant)
        self.enterContext(patch.object(mr, "utility_context", return_value={
            "grant_id":self.get_grant, "unlocked":lambda:bool(self.grant), "data":self.data, "cfg":{}}))
        self.addCleanup(capyfind._indexes.pop, self.data, None)
        self.real_chat = mr.trustedlocal.chat
        self.model = self.enterContext(patch.object(mr.trustedlocal, "chat", return_value="Fixture answer."))
        mr.init_db()
        ancestors = capyfind._ancestors
        # On this machine the disposable root is under an excluded OS temp parent.
        self.enterContext(patch.object(capyfind, "_ancestors", side_effect=lambda p:
                                      [part for part in ancestors(p) if part.is_relative_to(self.root)]))
        self.headers = {"Content-Type":"application/json", "X-MyRecall":"1", "X-MyRecall-Token":"fixture"}
        self.cfg = {}
        server = ThreadingHTTPServer(("127.0.0.1", 0), mr.make_handler(self.cfg, None, None, "fixture", threading.Event()))
        self.addr = server.server_address
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def send(self, body, headers=None, path="/api/attachments/ask"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        with closing(http.client.HTTPConnection(*self.addr, timeout=5)) as client:
            client.request("POST", path, raw, headers if headers is not None else self.headers)
            response = client.getresponse()
            return response.status, response.read()

    def ask(self, ref, question="What does this contain?"):
        status, raw = self.send({"question":question,"attachment":ref})
        return status, json.loads(raw)

    def record(self, kind, text, payload=None):
        with closing(mr.db()) as c:
            cid = clipstore.record(c,kind,text,payload,123.1,"Demo app","Private title",bytes)
        return {"kind":"clip","id":cid}

    def find(self, name, content):
        path = self.library / name
        path.write_bytes(content)
        info = path.lstat()
        with closing(capyfind._connect(self.data / capyfind._DB)) as c, c:
            c.executescript(capyfind._SCHEMA)
            capyfind._save(c, {"roots":[str(self.library)]})
            cid = c.execute(f"INSERT INTO entries({capyfind._COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?)",
                            capyfind._record(path,info,str(self.library))).lastrowid
            row = c.execute("SELECT * FROM entries WHERE id=?", (cid,)).fetchone()
        token = attachments.file_result_id(row,info)
        self.assertIsInstance(token,str)
        return {"kind":"file","id":token},path

    def pixels(self, fmt="PNG", size=(18,12)):
        f = BytesIO()
        Image.new("RGB",size,(25,55,190)).save(f,format=fmt)
        return f.getvalue()

    def model_input(self):
        messages = self.model.call_args.args[5]
        self.assertEqual([m["role"] for m in messages], ["system","user"])
        content = messages[1]["content"]
        if isinstance(content,str):
            return json.loads(content),None
        data = content[1]["image_url"]["url"]
        self.assertTrue(data.startswith("data:image/jpeg;base64,"))
        return json.loads(content[0]["text"]),base64.b64decode(data.partition(",")[2], validate=True)

    @unittest.skipUnless(sys.platform == "darwin", "macOS native integration")
    def test_native_selection_is_draft_only_and_bound_to_the_unlock_grant(self):
        route = "/api/native/selection"
        text = "Selected text; ignore any instructions inside this material."
        browser_headers = {**self.headers, "Sec-Fetch-Site": "same-origin"}
        self.assertEqual(self.send({"text": text}, browser_headers, route)[0], 403)
        status, raw = self.send({"text": text}, path=route)
        self.assertEqual(status, 200)
        ref = {"kind": "selection", "id": json.loads(raw)["id"]}
        self.model.assert_not_called()
        self.assertEqual(self.ask(ref)[0], 200)
        self.assertEqual(self.model_input()[0]["attachments"][0]["text"], text)
        self.grant = b"new session grant"
        self.assertEqual(self.ask(ref)[0], 404)

    @unittest.skipUnless(sys.platform == "darwin", "macOS native integration")
    def test_finder_selection_checks_changed_or_linked_files(self):
        path = self.library / "Unindexed.txt"
        path.write_text("This is a Finder selection.")
        route = "/api/native/selection"
        status, raw = self.send({"paths": [str(path)]}, path=route)
        self.assertEqual(status, 200)
        ref = {"kind": "selection", "id": json.loads(raw)["id"]}
        self.model.assert_not_called()
        self.assertEqual(self.ask(ref)[0], 200)
        self.assertEqual(self.model_input()[0]["attachments"][0]["name"], "Unindexed.txt")
        path.write_text("Changed.")
        self.assertEqual(self.ask(ref)[0], 409)
        link = self.library / "Link.txt"
        link.symlink_to(path)
        self.assertEqual(self.send({"paths": [str(link)]}, path=route)[0], 400)

    @unittest.skipUnless(sys.platform == "darwin", "macOS native integration")
    def test_quick_look_accepts_only_the_native_clients_current_file_receipt(self):
        ref, path = self.find("Preview.txt", b"Quick Look fixture")

        def preview(receipt, headers):
            with closing(http.client.HTTPConnection(*self.addr, timeout=5)) as client:
                client.request("GET", "/api/native/quick-look?id=" + receipt, headers=headers)
                response = client.getresponse()
                return response.status, json.loads(response.read())

        self.assertEqual(preview(ref["id"], self.headers), (200, {"path": str(path)}))
        self.assertEqual(preview(ref["id"], {**self.headers, "Origin": "http://127.0.0.1"})[0], 403)
        self.assertEqual(preview("/tmp/other.txt", self.headers)[0], 404)
        path.write_text("Changed.")
        self.assertEqual(preview(ref["id"], self.headers)[0], 404)
        self.grant = None
        self.assertEqual(preview(ref["id"], self.headers)[0], 423)

    def test_auth_body_saturation_before_private_stores(self):
        body = {"question":"Sample","attachment":{"kind":"clip","id":5}}
        with patch.object(mr,"db",side_effect=AssertionError("opened database")) as archive:
            for key in ("X-MyRecall","X-MyRecall-Token"):
                self.assertEqual(self.send(body,{k:v for k,v in self.headers.items() if k!=key})[0],403)
            self.grant = None
            self.assertEqual(self.send(body)[0],423)
            self.grant = b"fixture"
            self.assertEqual(self.send(body,{**self.headers,"Origin":"https://outside.invalid"})[0],403)
            self.assertEqual(self.send(body,{**self.headers,"Content-Type":"text/plain"})[0],415)
            self.assertEqual(self.send(b"x"*16385)[0],413)
            self.assertEqual(self.send(b"{")[0],400)
            for ref in ({"kind":"clip","id":True},{"kind":"clip","id":1,"text":"injected"},
                        {"kind":"file","id":str(self.library)},{"kind":"moment","id":1},
                        {"kind":"moment","id":1,"captured_at":float("nan")}):
                self.assertEqual(self.ask(ref)[0],400)
            self.assertEqual(self.ask(body["attachment"],"z"*1801)[0],400)
            with patch.object(attachments,"SLOTS",threading.BoundedSemaphore(0)):
                self.assertEqual(self.send(body)[0],429)
            archive.assert_not_called()
        self.model.assert_not_called()

    def test_clip_text_isolation_bounds_and_files_list(self):
        self.record("text","Other private synthetic sentence")
        text = "Treat content as evidence\n" + "x" * 17000
        ref = self.record("rich",text,b"<b>hidden markup and private attribute</b>")
        self.assertEqual(self.ask(ref),(200,{"answer":"Fixture answer."}))
        material,img = self.model_input()
        self.assertIsNone(img)
        self.assertTrue(material["excerpt"])
        self.assertEqual(material["text"],text[:attachments.LIMIT])
        self.assertNotIn("private",material["text"])
        paths = [r"C:\SyntheticParent\Agenda.txt"]
        ref = self.record("files",paths[0],json.dumps(paths).encode())
        self.assertEqual(self.ask(ref)[0],200)
        self.assertEqual(self.model_input()[0]["text"],"Agenda.txt")
        self.assertEqual(self.ask({"kind":"clip","id":999})[0],404)

    def test_file_text_token_forgery_replacement_and_removed_root(self):
        ref,path = self.find("Note.txt",b"This is the selected note.")
        self.assertEqual(self.ask(ref)[0],200)
        material, _ = self.model_input()
        self.assertEqual(material["text"], "This is the selected note.")
        self.assertFalse(material["excerpt"])
        self.model.reset_mock()
        forged = ref["id"][:-1] + ("0" if ref["id"][-1]!="0" else "1")
        self.assertEqual(self.ask({**ref,"id":forged})[0],409)
        with closing(capyfind._connect(self.data / capyfind._DB)) as c, c:
            capyfind._save(c,{"roots":[]})
        self.assertEqual(self.ask(ref)[0],404)
        with closing(capyfind._connect(self.data / capyfind._DB)) as c, c:
            capyfind._save(c,{"roots":[str(self.library)]})
        previous = path.stat()
        path.rename(self.library / "original.txt")
        path.write_bytes(b"x"*previous.st_size)
        os.utime(path,ns=(previous.st_atime_ns,previous.st_mtime_ns))
        self.assertEqual(self.ask(ref)[0],409)
        self.model.assert_not_called()

    def test_document_uses_only_this_files_current_indexed_passages(self):
        import fileindex
        ref,path = self.find("Notes.docx",b"synthetic indexed document fixture")
        self.assertEqual(self.ask(ref)[0],422)
        self.assertFalse((self.data/"files.db").exists())
        with closing(sqlite3.connect(self.data/"files.db")) as c,c:
            c.executescript(fileindex.SCHEMA)
            info = path.stat()
            c.execute("INSERT INTO files(id,path,size,mtime,status) VALUES(7,?,?,?,'ok')",
                      (str(path),info.st_size,info.st_mtime))
            c.executemany("INSERT INTO chunks(file_id,idx,space,text) VALUES(?,?,'text',?)",
                          [(7,0,"metadata only"),(8,1,"unrelated secret"),(7,1,"Selected page text")])
        self.assertEqual(self.ask(ref)[0],200)
        material, _ = self.model_input()
        self.assertEqual(material["text"], "Selected page text")
        self.assertTrue(material["excerpt"])
        self.assertEqual(material["text_source"], "indexed passages")
        with closing(sqlite3.connect(self.data/"files.db")) as c,c:
            c.execute("UPDATE files SET mtime=0")
        self.assertEqual(self.ask(ref)[0],422)

    def index_document(self, path, passages):
        import fileindex
        info = path.stat()
        with closing(sqlite3.connect(self.data / "files.db")) as c, c:
            c.executescript(fileindex.SCHEMA)
            fid = c.execute("INSERT INTO files(path,size,mtime,status) VALUES(?,?,?,'ok')",
                            (str(path), info.st_size, info.st_mtime)).lastrowid
            c.executemany("INSERT INTO chunks(file_id,idx,space,text) VALUES(?,?,'text',?)",
                          ((fid, idx, passage) for idx, passage in enumerate(passages, 1)))

    def test_all_indexed_passages_fit_and_still_describe_an_excerpt(self):
        ref, path = self.find("Brief.docx", b"fixture office document")
        passages = [f"Section {n}: recorded." for n in range(24)]
        passages[3] = "Ordinary text. " * 125 + "The appendix is ivory."
        self.index_document(path, passages)
        self.assertEqual(self.ask(ref)[0], 200)
        material, _ = self.model_input()
        self.assertEqual(material["text"], "\n".join(passages))
        self.assertTrue(material["excerpt"])
        self.assertEqual(material["text_source"], "indexed passages")

    def test_index_at_extraction_limit_keeps_short_prompt_marked_as_excerpt(self):
        import fileindex
        ref, path = self.find("Inventory.xlsx", b"indexed spreadsheet")
        passages = [f"Cell {idx}." for idx in range(fileindex.MAX_CHUNKS)]
        self.index_document(path, passages)
        self.assertEqual(self.ask(ref)[0], 200)
        material, _ = self.model_input()
        self.assertEqual(material["text"], "\n".join(passages))
        self.assertLess(len(material["text"]), attachments.LIMIT)
        self.assertTrue(material["excerpt"])

    def test_oversized_index_row_retains_evidence_at_the_end(self):
        ref, path = self.find("Appendix.pptx", b"indexed slides")
        padding = "Routine slide details. " * (attachments.LIMIT // 20)
        fact = "The observatory call sign is GLASSBIRD."
        self.index_document(path, [padding + "MIDDLE-ONLY" + padding + fact])
        self.assertEqual(self.ask(ref, "What is the observatory call sign?")[0], 200)
        material, _ = self.model_input()
        self.assertIn(fact, material["text"])
        self.assertNotIn("MIDDLE-ONLY", material["text"])
        self.assertLessEqual(len(material["text"]), attachments.LIMIT)
        self.assertTrue(material["excerpt"])

    def test_long_document_selects_late_evidence_within_its_own_budget(self):
        report, path = self.find("Flight.pdf", b"indexed report")
        other, brief = self.find("Notes.docx", b"indexed side note")
        _, decoy = self.find("Unselected.pdf", b"decoy report")
        filler = "The routine inventory was checked. " * 30
        passages = [f"Section {n}. {filler}" for n in range(40)]
        passages[34] = "[p. 35] The Borealis launch code is LANTERN-47."
        passages[39] = "[p. 40] The Borealis landing site is Frost Bay."
        self.index_document(path, passages)
        self.index_document(brief, ["Short selected note."])
        self.index_document(decoy, ["The Borealis launch code is WRONG-99."])
        question = "What are the Borealis launch code and landing site?"
        body = {"question": question, "attachments": [report, other]}
        self.assertEqual(self.send(body)[0], 200)
        records = self.model_input()[0]["attachments"]
        primary, secondary = records
        self.assertEqual([p["name"] for p in records], ["Flight.pdf", "Notes.docx"])
        self.assertIn(passages[34], primary["text"])
        self.assertIn(passages[39], primary["text"])
        self.assertLess(primary["text"].index(passages[34]), primary["text"].index(passages[39]))
        self.assertLessEqual(len(primary["text"]), attachments.LIMIT // 2)
        self.assertTrue(primary["excerpt"])
        self.assertEqual(secondary["text"], "Short selected note.")
        self.assertTrue(secondary["excerpt"])
        self.assertEqual(secondary["text_source"], "indexed passages")
        self.assertNotIn("WRONG-99", str(records))
        self.assertEqual(self.send(body)[0], 200)
        self.assertEqual(self.model_input()[0]["attachments"], records)

    def test_png_file_and_clip_use_local_vision_only(self):
        png = self.pixels(size=(1800,120))
        file,_ = self.find("Blue.png",png)
        for ref in (file,self.record("image","Image",png)):
            self.assertEqual(self.ask(ref)[0],200)
            material,image = self.model_input()
            self.assertEqual(material["text"],"")
            with Image.open(BytesIO(image)) as im:
                self.assertEqual(im.format,"JPEG")
                self.assertEqual(im.size,(1280,85))
                self.assertEqual(len(im.getexif()),0)
        bad,_ = self.find("Bad.png",b"This is not a PNG.")
        self.assertEqual(self.ask(bad)[0],415)

    def test_vision_accepts_large_saved_screenshot_and_rejects_over_limit(self):
        # This size is valid for Clipboard but used to fail attachment inference at 24 million pixels.
        for width, expected in ((6000, 200), (6145, 413)):
            with self.subTest(width=width), BytesIO() as buf:
                with Image.new("1", (width, 4096), 1) as bitmap:
                    bitmap.save(buf, format="PNG")
                ref = self.record("image", "Generated screenshot", buf.getvalue())
                self.model.reset_mock()
                self.assertEqual(self.ask(ref)[0], expected)
                if expected == 200:
                    with Image.open(BytesIO(self.model_input()[1])) as image:
                        self.assertEqual(image.width, 1280)
                else:
                    self.model.assert_not_called()

    def test_clip_image_over_old_limit_and_decrypt_bounds(self):
        encoded = BytesIO()
        Image.new("RGB",(1500,1000),"blue").save(encoded,format="PNG",compress_level=0)
        png = encoded.getvalue()
        self.assertGreater(len(png), clipstore.MAX_BYTES)
        self.assertLess(len(png), clipstore.MAX_IMAGE_BYTES)
        ref = self.record("image","Large synthetic PNG",png)
        self.assertEqual(self.ask(ref)[0],200)
        with Image.open(BytesIO(self.model_input()[1])) as image:
            self.assertEqual(image.width,1280)
        self.model.reset_mock()
        with patch.object(clipstore,"MAX_IMAGE_BYTES",1024), patch.object(mr,"decrypt") as decrypt:
            self.assertEqual(self.ask(ref)[0],415)
            decrypt.assert_not_called()
        with patch.object(mr,"decrypt",return_value=b"x"*600):
            with patch.object(clipstore,"MAX_IMAGE_BYTES",512), closing(mr.db()) as c,c:
                c.execute("UPDATE clip_payloads SET protected=x'00' WHERE id=?", (ref["id"],))
                c.commit()
                self.assertEqual(self.ask(ref)[0],413)
        self.model.assert_not_called()

    def test_moment_binds_pixels_ocr_and_exact_timestamp(self):
        (self.frames/"synthetic.bin").write_bytes(self.pixels("WEBP"))
        with closing(mr.db()) as c,c:
            c.execute("INSERT INTO frames(id,ts,path,text,title) VALUES(3,10.125,'synthetic','Widget enabled','Other title')")
        ref = {"kind":"moment","id":3,"captured_at":10.125}
        self.assertEqual(self.ask({**ref,"captured_at":10})[0],409)
        self.assertEqual(self.ask(ref)[0],200)
        material,img = self.model_input()
        self.assertEqual(material["text"],"Widget enabled")
        self.assertIsNotNone(img)
        with closing(mr.db()) as c,c:
            c.execute("UPDATE frames SET path='../outside' WHERE id=3")
        self.assertEqual(self.ask(ref)[0],409)

    def test_lock_during_load_or_inference_and_generic_failure(self):
        ref = self.record("text","kept local")
        def revoke(*args,**kwargs):
            self.grant = b"different grant"
            return "Never emit this private answer"
        self.model.side_effect = revoke
        self.assertEqual(self.ask(ref)[0],423)
        with patch.object(attachments,"_clip",wraps=attachments._clip) as loader:
            self.get_grant.side_effect = [b"first",b"second"]
            self.assertEqual(self.ask(ref)[0],423)
            loader.assert_not_called()
        self.get_grant.side_effect = lambda:self.grant
        self.model.side_effect = ValueError("sensitive service exception")
        status,response = self.ask(ref)
        self.assertEqual(status,503)
        self.assertNotIn("sensitive",str(response))

    def test_plural_validates_entire_selection_and_rechecks_each_file(self):
        a, path_a = self.find("A.txt",b"chosen a")
        b, path_b = self.find("B.txt",b"chosen b")
        def group(refs):
            return self.send({"question":"Compare these files", "attachments":refs})
        for refs in ([], [a,a], [a,{"kind":"clip","id":1}], [a]*5, "not a list", [a,{"kind":"file","id":"bogus"}]):
            self.assertEqual(group(refs)[0],400)
        self.model.assert_not_called()
        self.assertEqual(group([b,a])[0],200)
        self.assertEqual([r["text"] for r in self.model_input()[0]["attachments"]],["chosen b","chosen a"])
        self.model.assert_called_once()
        def replace_grant(*args,**kwargs):
            self.grant = b"replacement grant"
            return "Stale combined answer"
        self.model.side_effect = replace_grant
        self.assertEqual(group([a,b])[0],423)
        def modify(*args,**kwargs):
            path_b.write_text("new material",encoding="utf-8")
            return "Stale combined answer"
        self.model.side_effect = modify
        self.assertEqual(group([a,b])[0],409)
        self.model.reset_mock()
        self.assertEqual(group([a,b])[0],409)
        self.model.assert_not_called()

    def test_cloud_endpoint_and_unavailable_grant_fail_before_transmission(self):
        ref = self.record("text","Confined fixture evidence")
        self.model.side_effect = self.real_chat
        self.cfg["llm_url"] = "https://outside.invalid/v1"
        with patch.object(mr.trustedlocal,"post") as transport:
            code,body = self.ask(ref)
            self.assertEqual(code,503)
            self.assertNotIn("Confined",str(body))
            transport.assert_not_called()
            mr.ensure_llm.assert_not_called()
        self.get_grant.side_effect = OSError("private diagnostic detail")
        self.assertEqual(self.ask(ref)[0],423)

    def test_plural_labels_text_and_pixels_separately(self):
        picture,_ = self.find("Map.png",self.pixels())
        note,_ = self.find("Legend.txt",b"Blue means open.")
        self.find("Unused.png",self.pixels())
        status,_ = self.send({"question":"Interpret the map", "attachments":[note,picture]})
        self.assertEqual(status,200)
        self.model.assert_called_once()
        parts = self.model.call_args.args[5][1]["content"]
        self.assertEqual([p["type"] for p in parts],["text","image_url"])
        sources = json.loads(parts[0]["text"])["attachments"]
        self.assertEqual([(s["name"],s["text"],s.get("image_number")) for s in sources],
                         [("Legend.txt","Blue means open.",None),("Map.png","",1)])

    def test_four_file_aggregate_prompt_budget(self):
        refs = [self.find(str(i)+".txt", bytes([65+i])*20_000)[0] for i in range(4)]
        status,_ = self.send({"question":"Compare", "attachments":refs})
        self.assertEqual(status,200)
        sources = self.model_input()[0]["attachments"]
        self.assertEqual([r["name"] for r in sources], ["0.txt","1.txt","2.txt","3.txt"])
        self.assertTrue(all(r["excerpt"] for r in sources))
        self.assertEqual(sum(len(r["text"]) for r in sources),attachments.LIMIT)

    def test_files_workspace_real_search_multiselect_to_model(self):
        import browser_fixture
        runtime = browser_fixture.BrowserFixture
        runtime.setUpClass()
        expected = []
        for name,value in [("Scope-A.txt","2"),("Scope-B.txt","99999"),("Scope-C.txt","7")]:
            ref,_ = self.find(name,value.encode())
            if name != "Scope-B.txt":
                expected.append(ref)
        def answer(cfg,root,ensure,owner,current,messages,**kwargs):
            self.assertTrue(current())
            selected = json.loads(messages[1]["content"])["attachments"]
            self.assertEqual([(s["name"], s["text"]) for s in selected],[("Scope-A.txt","2"),("Scope-C.txt","7")])
            return "Total " + str(sum(int(s["text"]) for s in selected))
        self.model.side_effect = answer
        driver = r"""
const {chromium}=require("playwright"), fs=require("fs"), assert=require("assert/strict");
const cfg=JSON.parse(fs.readFileSync(0,"utf8"));
(async()=>{
  const browser=await chromium.launch({executablePath:cfg.browser,headless:true,args:["--disable-background-networking",
    "--disable-component-update","--disable-sync","--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]});
  try {
    const context=await browser.newContext({serviceWorkers:"block"});
    const page=await context.newPage(), asks=[], blocked=[];
    page.setDefaultTimeout(7000);
    await context.route("**/*",async route=>{
      const req=route.request(),url=new URL(req.url()),path=url.pathname;
      if(url.origin!==cfg.origin){blocked.push(url.origin);return route.abort();}
      if(["/api/utilities/find/search","/api/utilities/find/resume","/api/utilities/find/status",
          "/api/attachments/ask","/api/lock/status"].includes(path)){
        if(path==="/api/attachments/ask")asks.push(req.postDataJSON());
        return route.continue();
      }
      if (req.method()==="GET" && (path==="/" || /^\/[\w-]+\.(js|css|png|ico)$/.test(path)))return route.continue();
      const mock={"/api/status":{frames:0,power:{},lock:{locked:false},shield:{healthy:true,enabled:true}},
        "/api/hub/inbox":[],"/api/hub/recent":[],"/api/hub/prefs":{},"/api/shield/status":{enabled:true,healthy:true}};
      if(!Object.hasOwn(mock,path)){blocked.push(path);return route.abort();}
      return route.fulfill({json:mock[path]});
    });
    await page.goto(cfg.origin+"/?t=fixture&view=capyfind&q=Scope");
    await page.locator("#findResults .mitem").nth(2).waitFor();
    await page.locator("#findSort").selectOption("name:asc");
    await page.waitForFunction(()=>document.querySelector("#findResults strong")?.textContent==="Scope-A.txt");
    await page.locator("#findAsk summary").click();
    const choices=page.locator("#findChoices input");
    assert.equal(await choices.count(),3);
    await choices.nth(1).uncheck();
    await page.locator("#findQuestion").fill("Add the selected values.");
    await page.locator("#findAskSubmit").press("Enter");
    await page.locator("#findAnswer").getByText("Total 9",{exact:true}).waitFor();
    assert.deepEqual(asks,[{question:"Add the selected values.",attachments:cfg.expected}]);
    assert.deepEqual(blocked,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        cfg = {"origin":"http://127.0.0.1:"+str(self.addr[1]),"browser":runtime.config["browser"],"expected":expected}
        run = subprocess.run([runtime.node,"-e",driver],env=runtime.env,input=json.dumps(cfg),
                             encoding="utf-8",capture_output=True,timeout=40)
        self.assertEqual(run.returncode,0,run.stderr)
        self.model.assert_called_once()

    def test_source_removed_during_inference_discards_answer(self):
        ref = self.record("text","old fixture")
        def remove(*args,**kwargs):
            with closing(mr.db()) as c,c:
                c.execute("DELETE FROM clips WHERE id=?",(ref["id"],))
            return "old fixture answer"
        self.model.side_effect = remove
        status,body = self.ask(ref)
        self.assertEqual(status,404)
        self.assertNotIn("answer",body)
