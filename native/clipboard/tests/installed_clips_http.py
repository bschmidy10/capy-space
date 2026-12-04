"""Run the release capy-hub --installed executable on a fresh fixture profile and numeric loopback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from io import BytesIO
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"app"))
import clipstore
import nativeclipboard
from PIL import Image, PngImagePlugin

EXE = ROOT/"native/target/release/capy-hub.exe"
DLL = ROOT/"native/target/release/capy_clipboard.dll"


class InstalledClipboard(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="capy-clips-http-")))
        self.enterContext(patch.dict(os.environ, MYRECALL_ROOT=str(self.root)))
        import myrecall
        self.enterContext(patch.object(nativeclipboard,"_DLL",DLL.resolve(strict=True)))
        self.assertIsNotNone(nativeclipboard.installed())
        self.exe = self.root/"bin"/"capy-hub.exe"
        self.exe.parent.mkdir()
        shutil.copyfile(EXE,self.exe)
        data=self.root/"data"
        data.mkdir()
        self.token = secrets.token_urlsafe(32)
        (data/"token.txt").write_text(self.token,"ascii")
        self.c=self.enterContext(closing(sqlite3.connect(data/"myrecall.db")))
        self.c.row_factory=sqlite3.Row
        clipstore.initialize(self.c)
        def copy(kind,text,raw,ts):
            return clipstore.record(self.c,kind,text,raw,ts,"Paper","Synthetic only",lambda b:myrecall._python_dpapi(b,True))
        self.prefix="opal meadow"
        self.first=copy("text",self.prefix,None,1)
        self.second=copy("text","Quarterly Budget Review",None,2)
        self.exact=copy("text","QBR",None,3)
        self.wide=copy("text","Stra\u00dfe 100%_complete",None,4)
        with self.c:
            clipstore.set_pin(self.c,self.second,True)
            self.c.execute("INSERT INTO clip_aliases VALUES(101,?,1,'Former')",(self.first,))
        buf=BytesIO()
        Image.new("RGB",(2,3),"purple").save(buf,"PNG")
        self.png=buf.getvalue()
        self.image=copy("image","Test pixels",self.png,5)
        with self.c:
            self.c.execute("INSERT INTO clip_aliases VALUES(102,?,5,'Paper')",(self.image,))

    @contextmanager
    def serve(self,locked=False):
        with socket.socket() as s:
            s.bind(("127.0.0.1",0))
            self.port=s.getsockname()[1]
        (self.root/"config.json").write_text(json.dumps(
            {"web_port":self.port,"lock_with_hello":locked,"lock_minutes":1}),"ascii")
        env=dict(os.environ, PATH=str(Path(os.environ["SystemRoot"])/"System32"))
        env.pop("PYTHONPATH",None)
        env.pop("PYTHONHOME",None)
        proc=subprocess.Popen([str(self.exe),"--installed"],cwd=self.root,env=env,stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            with ThreadPoolExecutor(1) as pool:
                try:
                    line=pool.submit(proc.stdout.readline).result(timeout=10)
                except TimeoutError:
                    proc.kill()
                    raise
            self.assertTrue(line,"fixture hub did not start")
            self.assertEqual(json.loads(line),{"port":self.port})
            yield
        finally:
            if proc.poll() is None:
                try: self.req("/api/shutdown",post=True)
                except OSError: pass
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: proc.kill(); proc.wait()
            proc.stdout.close()
            proc.stderr.close()
        self.assertEqual(proc.returncode,0)

    def req(self,path,*,auth=True,post=False,extra=None):
        headers=({"X-MyRecall-Token":self.token} if auth else {})
        if post: headers["X-MyRecall"]="1"
        headers.update(extra or {})
        with closing(http.client.HTTPConnection("127.0.0.1",self.port,timeout=6)) as conn:
            conn.request("POST" if post else "GET",path,body=b"{}" if post else None,headers=headers)
            r=conn.getresponse()
            return r.status,r.read(),dict((k.lower(),v) for k,v in r.getheaders())

    def test_authorized_native_reads_and_manager_parity(self):
        with self.serve():
            for path in ["/api/clips/manager",f"/api/clips/{self.image}/image","/api/clips"]:
                self.assertEqual(self.req(path,auth=False)[0],403)
                self.assertEqual(self.req(path,extra={"Sec-Fetch-Site":"cross-site"})[0],403)
            for args in [{},{"q":"qbr"},{"q":"STRASSE"},{"q":"\uff33\uff34\uff32\uff21\uff33\uff33\uff25"},
                         {"q":"%_"},{"q":"\u001c QBR \u001f"},{"limit":2},{"limit":2,"offset":2},
                         {"id":101},{"id":102},{"id":450}]:
                with self.subTest(args=args):
                    expected=clipstore.page(self.c,**{({"q":"query","id":"cid"}.get(k,k)):v for k,v in args.items()})
                    status,body,headers=self.req("/api/clips/manager?"+urlencode(args))
                    self.assertEqual(status,200,body)
                    self.assertEqual(json.loads(body),expected)
                    self.assertEqual(headers["cache-control"],"no-store")
            st,data,h=self.req("/api/clips/102/image")
            self.assertEqual((st,data),(200,self.png))
            self.assertEqual(h["content-type"],"image/png")
            self.assertEqual(h["cross-origin-resource-policy"],"same-origin")
            for cid in [self.first,400]:
                self.assertEqual(self.req(f"/api/clips/{cid}/image")[0],404)
            for args in ["limit=201","limit=0","offset=10001","q=a&q=b","id=0","q=%FF","q=%00","path=x"]:
                self.assertEqual(self.req("/api/clips/manager?"+args)[0],400,args)
            self.assertEqual([v["id"] for v in json.loads(self.req("/api/clips")[1])],
                             [self.wide,self.exact,self.second,self.first])
            self.assertEqual([v["id"] for v in json.loads(self.req("/api/clips?q=meadow")[1])],[self.first])
            with self.c:
                self.c.execute("UPDATE clip_payloads SET protected=zeroblob(?) WHERE id=?",
                               (clipstore.MAX_IMAGE_BYTES+65537,self.image))
            self.assertEqual(self.req("/api/clips/102/image")[0],413)

    def test_hardlinked_database_is_rejected(self):
        # Place a second link to this synthetic database outside the approved installation root.
        with tempfile.TemporaryDirectory() as folder:
            os.link(self.root/"data"/"myrecall.db",Path(folder)/"synthetic-only.db")
            with self.serve():
                for path in ["/api/clips/manager","/api/clips/102/image"]:
                    st,body,_=self.req(path)
                    self.assertEqual(st,503)
                    self.assertNotIn(self.prefix.encode(),body)
                    self.assertNotIn(self.png,body)

    def test_locked_profile_never_reads_images_or_text(self):
        with self.serve(locked=True):
            if not json.loads(self.req("/api/lock/status")[1])["locked"]:
                self.skipTest("OS reports that Windows Hello protection is unavailable on this device")
            for path in ["/api/clips","/api/clips/manager?q=opal","/api/clips/102/image"]:
                status,body,_=self.req(path)
                self.assertEqual(status,423)
                self.assertTrue(json.loads(body)["locked"])
                self.assertNotIn(self.prefix.encode(),body)
                self.assertNotIn(self.png,body)

    def test_stream_closes_after_fence_instead_of_delivering_remaining_image(self):
        import myrecall
        info=PngImagePlugin.PngInfo()
        info.add_text("fixture","x"*(16*1024*1024))
        buffer=BytesIO()
        Image.new("RGB",(4,4),"blue").save(buffer,"PNG",pnginfo=info)
        payload=buffer.getvalue()
        image=clipstore.record(self.c,"image","Large public fixture",payload,8,"Ink",None,
                               lambda b:myrecall._python_dpapi(b,True))
        with self.serve(), closing(http.client.HTTPConnection("127.0.0.1",self.port,timeout=8)) as conn:
            conn.connect()
            sock=conn.sock
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,8192)
            conn.request("GET",f"/api/clips/{image}/image",headers={"X-MyRecall-Token":self.token})
            with closing(conn.getresponse()) as r:
                self.assertEqual(r.status,200)
                self.assertEqual(int(r.getheader("Content-Length")),len(payload))
                self.assertEqual(r.read(8),payload[:8])
                self.assertEqual(self.req("/api/shutdown",post=True)[0],200)
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,1024*1024)
                try:
                    remainder=r.read()
                except http.client.IncompleteRead as e:
                    remainder=e.partial
                self.assertLess(len(remainder)+8,len(payload),"All image bytes were emitted across the closed grant")

    def test_grant_revoked_while_single_image_read_waits(self):
        with self.serve(), ThreadPoolExecutor(2) as pool:
            # The read blocks at its SQLite snapshot. Admission of exactly one image proves
            # that the request holds its original grant when the shutdown fence closes.
            self.c.execute("BEGIN EXCLUSIVE")
            try:
                a=pool.submit(self.req,"/api/clips/102/image")
                b=pool.submit(self.req,"/api/clips/102/image")
                deadline=time.monotonic()+1.75
                while not (a.done() or b.done()) and time.monotonic()<deadline: time.sleep(.005)
                self.assertTrue(a.done() or b.done(),"No in-flight image admission observed")
                busy,pending=(a,b) if a.done() else (b,a)
                self.assertEqual(busy.result()[0],429)
                self.assertFalse(pending.done())
                self.assertEqual(self.req("/api/shutdown",post=True)[0],200)
            finally:
                self.c.rollback()
            status,body,_=pending.result(timeout=5)
            self.assertEqual(status,423)
            self.assertNotIn(self.png,body)


if __name__ == "__main__":
    print("release hub SHA-256",hashlib.sha256(EXE.read_bytes()).hexdigest(),flush=True)
    unittest.main(verbosity=2)
