"""Authenticated clipboard endpoints and ingestion with disposable history and an in-memory native writer."""
from contextlib import closing
import http.client
import io
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

if sys.platform != "win32":
    raise unittest.SkipTest("the Windows clipboard listener (clipboard.py); the Mac one is clipboard_mac.py")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import clipboard
import clipstore
import myrecall as mr
from PIL import Image


class ClipboardManagerTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(mr, "DB_PATH", root / "fixture.sqlite"))
        self.enterContext(patch.object(mr, "DATA", root))
        self.enterContext(patch.object(mr, "STATE_PATH", root / "state.json"))
        self.cfg = {"lock_with_hello": True, "exclude_processes": ["Vault"], "exclude_title_keywords": ["Private"],
                    "exclude_private": False, "clipboard_history": True}
        self.grant = b"fixture grant"
        self.enterContext(patch.object(mr.LOCK, "locked", side_effect=lambda cfg: self.grant is None))
        self.enterContext(patch.object(mr, "utility_context", return_value={"grant_id": lambda: self.grant,
                                                                           "unlocked": lambda: self.grant is not None}))
        self.state = Mock()
        self.state.get.return_value = False
        self.state.ignore_clipboard_notification.return_value = False
        mr.init_db()
        self.native_restore = clipboard.restore_entry_with_sequence
        self.restore = self.enterContext(patch.object(clipboard, "restore_entry_with_sequence",
                                                       side_effect=lambda *a, allowed, **kw: 200 if allowed() else 0))
        self.enterContext(patch.object(clipboard, "restore_entry", side_effect=AssertionError("system clipboard")))
        self.enterContext(patch.object(mr, "stream_chat", side_effect=AssertionError("model called")))
        self.model = Mock()
        self.model.embed.side_effect = AssertionError("unexpected embedding")
        server = ThreadingHTTPServer(("127.0.0.1", 0), mr.make_handler(self.cfg,self.state,self.model,"fixture",threading.Event()))
        self.addr = server.server_address
        self.addCleanup(server.server_close)
        runner = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
        runner.start()
        self.addCleanup(runner.join)
        self.addCleanup(server.shutdown)
        self.headers = {"X-MyRecall-Token":"fixture","X-MyRecall":"1","Content-Type":"application/json"}
        self.png = io.BytesIO()
        Image.new("RGB",(2,2),"green").save(self.png,"PNG")

    def request(self, method, route, body=None, headers=None):
        with closing(http.client.HTTPConnection(*self.addr,timeout=3)) as c:
            c.request(method,"/api/"+route,json.dumps(body).encode() if body is not None else None,
                      self.headers if headers is None else headers)
            response = c.getresponse()
            data = response.read()
            if response.getheader("Content-Type","").startswith("application/json"):
                data = json.loads(data)
            return response.status, data

    def record(self, kind, text, payload=None, ts=5):
        with closing(mr.db()) as c:
            return clipstore.record(c,kind,text,payload,ts,"Demo","Test",mr.encrypt)

    def test_offers_text_that_keeps_being_copied_until_told_no(self):
        import clipsuggest
        text, now = "1 Main Street, Springfield", time.time()
        for ago in (900, 600, 300):
            cid = self.record("text", text, ts=now - ago)
            with closing(mr.db()) as c, c:
                clipsuggest.note(c, cid, now - ago)
        self.assertEqual(self.request("GET","clips/manager")[1]["suggest"], {"id":cid,"text":text,"copies":3})
        self.assertNotIn("suggest", self.request("GET","clips/manager?q=main")[1])
        self.assertEqual(self.request("POST",f"clips/{cid}/no-snippet",{"x":1})[0],400)
        self.assertEqual(self.request("POST",f"clips/{cid}/no-snippet",{}),(200,{"ok":True}))
        self.assertNotIn("suggest", self.request("GET","clips/manager")[1])

    def test_guards_skip_next_and_disabled_media_default(self):
        self.assertFalse(mr.DEFAULT_CONFIG["clipboard_media"])
        self.assertIn("clipboard_media", mr.SENSITIVE_PREFS)
        with patch.object(mr,"db",side_effect=AssertionError("history opened")):
            for route in ("clips/manager", "clips/1/image", "clips"):
                self.assertEqual(self.request("GET",route,headers={})[0],403)
                self.grant = None
                self.assertEqual(self.request("GET",route)[0],423)
                self.grant = b"fixture grant"
            for route, body in [("clips/1/copy",{"plain":False}),("clips/1/pin",{"pinned":True}),
                                ("clips/1/delete",{}),("clips/1/copy-result",{"text":"Sample"}),("clips/clear",{"confirm":"DELETE"}),
                                ("clips/1/action",{"action":"rewrite"}),("clips/skip-next",{})]:
                self.assertEqual(self.request("POST",route,body,{"X-MyRecall-Token":"fixture"})[0],403)
                self.grant = None
                self.assertEqual(self.request("POST",route,body)[0],423)
                self.grant = b"fixture grant"
            self.assertEqual(self.request("GET","clips/manager",headers={**self.headers,"Sec-Fetch-Site":"cross-site"})[0],403)
            self.assertEqual(self.request("POST","clips/skip-next",{"bad":1})[0],400)
            self.state.skip_next_clip.assert_not_called()
            self.assertEqual(self.request("POST","clips/skip-next",{}),(200,{"ok":True}))
            self.state.skip_next_clip.assert_called_once_with()
            self.restore.assert_not_called()

    def test_listing_pins_clear_modes_and_invalid_bodies(self):
        keep = self.record("text","Pinned example")
        gone = self.record("text","Clear this")
        self.assertEqual(self.request("POST",f"clips/{keep}/pin",{"pinned":True})[1]["pin_key"],"a")
        page = self.request("GET","clips/manager?limit=1&offset=0")[1]
        self.assertEqual(page.pop("picker"), {"auto": False, "preview": True})
        self.assertEqual(page.pop("capture"), mr.clip_capture_status(self.cfg, self.state))
        self.assertEqual(page,{"items":[{
            "id":keep,"ts":5,"app":"Demo","text":"Pinned example","kind":"text","pinned":True,"pin_key":"a"}],"more":True})
        for query in ("id=invalid","offset=-1","limit=10001","q=x&q=y"):
            self.assertEqual(self.request("GET","clips/manager?"+query)[0],400)
        for body in ({}, {"confirm":"no"}, {"confirm":"DELETE","keep_pinned":1}):
            self.assertEqual(self.request("POST","clips/clear",body)[0],400)
        self.assertEqual(self.request("POST",f"clips/{keep}/pin",{"pinned":"false"})[0],400)
        self.assertEqual(self.request("POST","clips/clear",{"confirm":"DELETE","keep_pinned":True}),(200,{"deleted":1}))
        self.assertEqual(self.request("GET",f"clips/manager?id={gone}")[1]["items"],[])
        self.assertEqual(self.request("GET",f"clips/manager?id={keep}")[1]["items"][0]["pin_key"],"a")
        self.assertEqual(self.request("POST","clips/clear",{"confirm":"DELETE"}),(200,{"deleted":1}))
        self.assertEqual(self.request("GET","clips/manager")[1]["items"],[])
        self.assertEqual(self.request("POST",f"clips/{keep}/delete",{})[0],404)

    def test_png_files_copy_native_attestation_and_model_isolation(self):
        image = self.record("image","Image · 2 × 2",self.png.getvalue())
        path = r"C:\Synthetic-private-dir\Demo.txt"
        payload = json.dumps([path]).encode()
        files = self.record("files",path,payload)
        rich = self.record("rich","Sample rich note",b"<b>Sample rich note</b>")
        self.assertEqual(self.request("GET",f"clips/{image}/image"),(200,self.png.getvalue()))
        self.assertEqual(self.request("GET",f"clips/{files}/image")[0],404)
        for cid in (files,image,rich):
            self.assertGreaterEqual(self.request("POST",f"clips/{cid}/action",{"action":"rewrite"})[0],400)
        self.assertEqual(self.request("GET","clips?q=Sample")[1],[])
        self.model.embed.assert_not_called()
        self.assertEqual(self.request("GET",f"clips/manager?id={files}")[1]["items"][0]["text"],"Demo.txt")
        for plain in (True,False):
            self.assertEqual(self.request("POST",f"clips/{files}/copy",{"plain":plain}),(200,{"ok":True,"sequence":200}))
            self.assertEqual(self.restore.call_args.args,("files",path,payload))
            self.assertEqual(self.restore.call_args.kwargs["plain"],plain)
        self.restore.side_effect = None
        for invalid in (0,True,None,-1,2**32):
            self.restore.return_value = invalid
            self.assertEqual(self.request("POST",f"clips/{files}/copy",{})[0],503)
        self.assertEqual(self.request("POST",f"clips/{files}/copy",{"plain":1})[0],400)
        self.assertEqual(self.request("POST",f"clips/{image}/delete",{}),(200,{"ok":True}))
        self.assertEqual(self.request("GET",f"clips/{image}/image")[0],404)

    def test_migrated_aliases_resolve_for_manager_copy_actions_pin_and_delete(self):
        self.enterContext(patch.object(mr, "DB_PATH", mr.DB_PATH.with_name("old.sqlite")))
        with closing(mr.db()) as c, c:
            c.execute("CREATE TABLE clips(id INTEGER PRIMARY KEY,ts REAL,app TEXT,title TEXT,text TEXT,emb BLOB)")
            c.executemany("INSERT INTO clips VALUES(?,?,?,NULL,?,NULL)", [(3,1,"First","Sample"),(9,8,"Last","Sample")])
        mr.init_db()
        self.assertEqual(self.request("GET","clips/manager?id=9")[1]["items"][0]["id"],3)
        self.assertEqual(self.request("POST","clips/9/copy",{})[1]["sequence"],200)
        self.assertEqual(self.restore.call_args.args,("text","Sample",None))
        self.assertEqual(self.request("POST","clips/9/pin",{"pinned":True})[1]["pin_key"],"a")
        def synthetic_answer(cfg, messages, write, **kw):
            self.assertIn("Sample",messages[0]["content"])
            write("Synthetic answer")
        with patch.object(mr, "stream_chat", side_effect=synthetic_answer):
            self.assertEqual(self.request("POST","clips/9/action",{"action":"rewrite"}),(200,b"Synthetic answer"))
        self.assertEqual(self.request("POST","clips/9/delete",{})[0],200)
        for key in (3,9):
            self.assertEqual(self.request("GET",f"clips/manager?id={key}")[1]["items"],[])

    def test_legacy_semantic_search_only_embeds_and_returns_text(self):
        text = self.record("text","Demo notebook")
        self.record("rich","Media only",b"<p>Media only</p>")
        self.record("image","Opaque image",self.png.getvalue())
        vector = mr.np.zeros((1,768),dtype=mr.np.float32)
        vector[0,0] = 1
        self.model.embed.side_effect = None
        self.model.embed.return_value = vector
        stop = Mock()
        stop.is_set.side_effect = [False,True]
        with patch.object(mr.power,"mode",return_value="ac"):
            mr.embed_worker(self.cfg,self.model,stop)
        self.assertEqual(self.model.embed.call_args.args[0],["search_document: copied from Demo: Demo notebook"])
        self.assertEqual([r["id"] for r in self.request("GET","clips?q=unrelated")[1]],[text])
        self.assertEqual(self.model.embed.call_args.args[0],["search_query: unrelated"])

    def test_copy_result_native_markers_limits_and_unchanged_history(self):
        import struct
        from test_clipboard_native_formats import ClipboardFixture
        native = ClipboardFixture(clipboard)
        self.enterContext(patch.object(clipboard, "user32", native.user))
        self.enterContext(patch.object(clipboard, "kernel32", native.kernel))
        self.restore.side_effect = self.native_restore
        cid = self.record("text","Synthetic original")
        rich = self.record("rich","Rich",b"<b>Rich</b>")
        path = f"clips/{cid}/copy-result"
        text = "🎨" * 10_000
        rows = self.request("GET","clips/manager")[1]
        self.assertEqual(self.request("POST",path,{"text":text}),(200,{"ok":True,"sequence":17}))
        self.assertEqual(native.get(13).decode("utf-16-le"),text+"\0")
        for name, value in clipboard.PRIVACY_FLAGS:
            self.assertEqual(native.get(name),struct.pack("<I",value))
        for bad in ({"text":text+"a"},{"text":"\ud800"},{"text":""},{"text":3},{"text":"A\0B"},{"text":"ok","extra":1}):
            self.assertEqual(self.request("POST",path,bad)[0],400)
        self.assertEqual(self.request("POST",path,{"text":"password: SYNTHETIC_FIXTURE"})[0],503)
        self.assertEqual(self.request("POST",f"clips/{rich}/copy-result",{"text":"Sample"})[0],400)
        self.assertEqual(self.request("POST","clips/999/copy-result",{"text":"Sample"})[0],404)
        def revoke(owner):
            self.grant = None
            return True
        native.user.OpenClipboard.side_effect = revoke
        self.assertEqual(self.request("POST",path,{"text":"Never published"})[0],423)
        self.assertEqual(native.user.EmptyClipboard.call_count,1)
        self.grant = b"new grant"
        self.assertEqual(self.request("GET","clips/manager")[1],rows)
        self.assertEqual(self.request("GET","clips/manager?q=published")[1]["items"],[])
        self.model.embed.assert_not_called()

    def test_revocation_during_decrypt_or_native_wait(self):
        cid = self.record("image","Image · 2 × 2",self.png.getvalue())
        def revoked(_):
            self.grant = b"another grant"
            return self.png.getvalue()
        for method, route, body in [("GET",f"clips/{cid}/image",None),("POST",f"clips/{cid}/copy",{})]:
            self.grant = b"original"
            with patch.object(mr,"decrypt",side_effect=revoked):
                self.assertEqual(self.request(method,route,body)[0],423)
            self.restore.assert_not_called()
        self.grant = b"original"
        def native_wait(*args, allowed, **kw):
            self.grant = None
            self.assertFalse(allowed())
            return 0
        self.restore.side_effect = native_wait
        self.assertEqual(self.request("POST",f"clips/{cid}/copy",{})[0],423)
        with closing(mr.db()) as c:
            self.assertEqual(clipstore.page(c,cid=cid)["items"][0]["ts"],5)

    def test_watcher_grants_origin_changes_and_paused_media(self):
        fg = {"hwnd":1,"app":"Demo","title":"Sample"}
        with patch.object(mr,"foreground_window",side_effect=lambda:dict(fg)):
            watcher = mr.make_clip_watcher(self.cfg,self.state)
            self.assertFalse(watcher.ignore_next())
            self.assertFalse(watcher.allow_media())
            self.cfg["clipboard_media"] = True
            self.assertFalse(watcher.ignore_next());self.assertTrue(watcher.allow_media())
            fg["title"] = "Other document"
            self.assertFalse(watcher.allow_media())
            watcher.on_item("image","Changed target",self.png.getvalue())
            self.assertFalse(watcher.ignore_next())
            self.state.get.return_value = True
            watcher.on_item("image","Paused",self.png.getvalue())
            self.state.get.return_value = False
            fg["app"] = "Vault"
            self.assertTrue(watcher.ignore_next())
            self.assertFalse(watcher.allow_media())
            fg["app"] = "Demo"
            self.assertFalse(watcher.ignore_next())
            watcher.on_item("image","Allowed fixture",self.png.getvalue())
            self.state.ignore_clipboard_notification.return_value = True
            self.assertTrue(watcher.ignore_next())
            watcher.on_text("Ignored")
        # Wait for the real worker to close its SQLite handle before Windows removes the fixture.
        import clipocr
        with patch.object(mr, "ocr", return_value="") as reader:
            items = self.request("GET", "clips/manager")[1]["items"]
            self.assertTrue(clipocr._worker.acquire(timeout=10))
            clipocr._worker.release()
            reader.assert_called_once()
        self.assertEqual([r["text"] for r in items], ["Allowed fixture"])

    def test_image_capture_without_files_or_formatting_and_private_status(self):
        self.cfg.update(clipboard_media=False, clipboard_images=True)
        with patch.object(mr, "foreground_window", side_effect=lambda: {"hwnd": 3, "app": "Example", "title": "Sample"}):
            watcher = mr.make_clip_watcher(self.cfg, self.state)
            self.assertFalse(watcher.ignore_next())
            self.assertTrue(watcher.allow_images())
            self.assertFalse(watcher.allow_media())
            watcher.on_item("image", "Image fixture", self.png.getvalue())
            watcher.on_item("rich", "Unapproved formatting", b"<b>Sample</b>")
            watcher.on_text("Text fixture")
            self.cfg["clipboard_images"] = False
            watcher.on_item("image", "Revoked image", self.png.getvalue())
        page = self.request("GET", "clips/manager")[1]
        self.assertEqual([r["kind"] for r in page["items"]], ["text", "image"])
        self.state.clipboard_watcher = Mock(listening=True, skipped="arbitrary private detail")
        self.assertEqual(self.request("GET", "clips/manager")[1]["capture"]["reason"], "")
        self.state.clipboard_watcher.skipped = "sensitive content"
        self.assertIn("sensitive", self.request("GET", "clips/manager")[1]["capture"]["reason"])
        self.state.get.return_value = True
        self.assertTrue(self.request("GET", "clips/manager")[1]["capture"]["paused"])
        self.grant = None
        status, locked = self.request("GET", "clips/manager")
        self.assertEqual(status, 423)
        self.assertNotIn("capture", locked)

    def test_legacy_image_opt_in_survives_a_later_formatting_change(self):
        settings = mr.DATA / "fixture-config.json"
        with patch.object(mr, "CONFIG_PATH", settings):
            for before in (False, True):
                settings.write_text(json.dumps({"clipboard_media": before}))
                cfg = mr.load_config()
                self.assertEqual(cfg["clipboard_images"], before)
                mr._persist_prefs(cfg, {"clipboard_media": not before})
                self.assertEqual(mr.load_config()["clipboard_images"], before)
                mr._persist_prefs(cfg, {"clipboard_images": not before})
                self.assertEqual(mr.load_config()["clipboard_images"], not before)
        self.assertIn("clipboard_images", mr.SENSITIVE_PREFS)
        self.assertEqual(set(mr.CLIP_SKIP_FEEDBACK), clipboard.SKIP_REASONS - {""})

    def test_cache_cannot_republish_deleted_clip_or_cross_grant(self):
        cid = self.record("text","Synthetic cached body")
        source = {"type":"clip","id":cid,"text":"Synthetic cached body"}
        self.enterContext(patch.object(mr,"_LIFE",mr.collections.OrderedDict()))
        mr.cache_life_sources("sample",self.grant,[source])
        with closing(mr.db()) as c:
            self.assertNotIn("Synthetic cached body",str(mr._LIFE))
            self.assertEqual(mr.cached_life_sources(c,"sample",self.grant)[0]["text"],source["text"])
            self.assertIsNone(mr.cached_life_sources(c,"sample",b"other"))
            self.assertEqual(self.request("POST",f"clips/{cid}/delete",{})[0],200)
            mr.cache_life_sources("sample",self.grant,[source])  # stale source request finished after deletion
            self.assertEqual(mr.cached_life_sources(c,"sample",self.grant),[])
