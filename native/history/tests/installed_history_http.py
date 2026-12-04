"""Run the actual release executable only from a fresh disposable --installed profile."""
from contextlib import closing, contextmanager
import http.client
from io import BytesIO
import json
from pathlib import Path
import queue
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(REPO / "app"))
import nativestorage

class Fixture:
    def __init__(self,root,protected):
        self.root = root
        self.data = root / "data"
        self.frames = self.data / "frames"
        self.token = secrets.token_urlsafe(32)
        for folder in (root / "bin",self.frames / "day",self.data / "meetings"):
            folder.mkdir(parents=True,exist_ok=True)
        with closing(socket.socket()) as reserve:
            reserve.bind(("127.0.0.1",0))
            self.port = reserve.getsockname()[1]
        (self.data / "token.txt").write_text(self.token,encoding="ascii")
        (root / "config.json").write_text(json.dumps({"lock_with_hello":protected,"web_port":self.port}))
        self.binary = root / "bin" / "capy-hub.exe"
        shutil.copyfile(RELEASE / "capy-hub.exe",self.binary)
        with closing(self.db()) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE frames(id INTEGER PRIMARY KEY,ts REAL,app,title,path,width,height,text,emb);
                CREATE INDEX frames_ts ON frames(ts);
                CREATE VIRTUAL TABLE frames_fts USING fts5(text,title,app,content='frames',content_rowid='id',
                    tokenize='unicode61 remove_diacritics 2');
                INSERT INTO frames VALUES(4,10.125,'Fixture','One','day/violet',17,11,'Café: unit A-13.',NULL);
                INSERT INTO frames VALUES(5,10.125,'Fixture','Two','day/other',4,2,'A-31',NULL);
                INSERT INTO frames VALUES(6,11.375,NULL,NULL,'old',NULL,NULL,NULL,NULL);
                INSERT INTO frames_fts(frames_fts) VALUES('rebuild');
                CREATE TABLE clips(id INTEGER PRIMARY KEY,ts REAL,app);
                CREATE TABLE clip_aliases(id INTEGER PRIMARY KEY,clip_id,ts REAL,app);
                INSERT INTO clips VALUES(8,9.375,'Editor'),(9,12.375,'Fixture');
                INSERT INTO clip_aliases VALUES(20,8,7.125,'Earlier'),(21,8,9.375,'Editor');
            """)
        self.pixels = self.webp(Image.new("RGB",(17,11),"violet"))
        self.thumb = self.webp(Image.new("RGB",(5,4),"teal"))
        self.seal(self.frames/"day/violet.bin",self.pixels)
        self.seal(self.frames/"day/violet_t.bin",self.thumb)
        record={"id":"000000000abc","started":10.25,"duration":3.5,"title":"Generated fixture"}
        self.seal(self.data/"meetings/000000000abc.mtg",json.dumps(record).encode())

    def db(self): return sqlite3.connect(self.data/"myrecall.db")

    @staticmethod
    def webp(image):
        target=BytesIO()
        image.save(target,format="WEBP",lossless=True,method=0)
        return target.getvalue()

    @staticmethod
    def seal(path,raw):
        path.write_bytes(STORAGE.dpapi(raw,True,nativestorage.HISTORY))

    @contextmanager
    def running(self):
        # The configured ephemeral port must belong to this exact process before issuing any request.
        child=subprocess.Popen([str(self.binary),"--installed"],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE,cwd=self.root,creationflags=subprocess.CREATE_NO_WINDOW)
        ready=queue.Queue()
        thread=threading.Thread(target=lambda:ready.put(child.stdout.readline()),daemon=True)
        thread.start()
        try:
            line=ready.get(timeout=10)
            if child.poll() is not None or not line or json.loads(line)!={"port":self.port}:
                raise AssertionError("disposable hub failed to acquire its own port")
            yield
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
            thread.join(timeout=5)
            child.stdout.close()
            child.stderr.close()

    def get(self,path,*,token=True,host=None,method="GET",extra=None):
        headers={"X-MyRecall":"1",**(extra or {})}
        if token: headers["X-MyRecall-Token"]=self.token
        if host: headers["Host"]=host
        with closing(http.client.HTTPConnection("127.0.0.1",self.port,timeout=10)) as client:
            client.request(method,path,b"{}" if method=="POST" else None,headers)
            response=client.getresponse()
            return response.status,response.read(),dict(response.getheaders())


class InstalledHistory(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory(prefix="capy-native-history-http-")))

    def test_source_wire_authorization_and_older_data(self):
        f=Fixture(self.root,False)
        with f.running():
            def body(path):
                code,data,_=f.get(path)
                self.assertEqual(code,200,data)
                return json.loads(data)
            self.assertEqual(f.get("/api/timeline",token=False)[0],403)
            self.assertEqual(f.get("/api/timeline",host="fixture.invalid")[0],403)
            self.assertEqual(f.get("/api/timeline",extra={"Origin":"https://fixture.invalid"})[0],403)
            self.assertEqual(body("/api/lock/status"),{"locked":False})
            self.assertEqual(body("/api/timeline?before=11.375&limit=1"),[{"id":5,"ts":10.125,"app":"Fixture","title":"Two"}])
            self.assertEqual(body("/api/timeline?before=10.125&before_id=5&limit=1")[0]["id"],4)
            self.assertEqual(body("/api/frame/6"),{"id":6,"ts":11.375,"app":None,"title":None,"text":None,
                             "width":None,"height":None,"prev":5,"next":None})
            self.assertEqual(f.get("/api/frame/999999999999999999999999")[0],404)
            hit=body("/api/search?q=caf%C3%A9")[0]
            self.assertEqual((hit["id"],hit["snippet"],hit["match"],hit["score"]),(4,"[[Café]]: unit A-13.","keyword",0.01667))
            self.assertEqual(body("/api/search?q=caf%C3%A9&since=11"),[])
            rewind=body("/api/rewind")
            self.assertEqual(rewind["frames"],[[4,10.125,"Fixture"],[5,10.125,"Fixture"],[6,11.375,None]])
            self.assertEqual(rewind["clips"],[[20,7.1,"Earlier"],[21,9.4,"Editor"],[9,12.4,"Fixture"]])
            self.assertEqual(rewind["meetings"],[{"id":"000000000abc","start":10.25,"end":13.75,"title":"Generated fixture"}])
            with closing(f.db()) as db:
                db.execute("DROP TABLE clip_aliases")
            self.assertEqual(body("/api/rewind")["clips"],[[8,9.4,"Editor"],[9,12.4,"Fixture"]])
            for suffix,pixels in (("",f.pixels),("_t",f.thumb)):
                code,data,headers=f.get(f"/img/4{suffix}?captured_at=10.125")
                self.assertEqual((code,data),(200,pixels))
                self.assertEqual(headers["content-type"],"image/webp")
                self.assertEqual(headers["cache-control"],"no-store")
            for stamp in ("bad","10.1","10.125&captured_at=10.125"):
                self.assertEqual(f.get("/img/4?captured_at="+stamp)[:2],(409,b""))
            f.seal(self.root/"outside.bin",b"not selectable")
            with closing(f.db()) as db,db:
                db.execute("UPDATE frames SET path='../../outside' WHERE id=4")
            self.assertEqual(f.get("/img/4")[:2],(409,b""))
            with closing(f.db()) as db,db:
                db.execute("UPDATE frames SET path='day/wrong' WHERE id=4")
            (f.frames/"day/wrong.bin").write_bytes(STORAGE.dpapi(f.pixels,True,nativestorage.MEMORY_AND_SIM))
            self.assertEqual(f.get("/img/4")[:2],(503,b""))

    def test_separate_locked_profile_never_opens_missing_database(self):
        f=Fixture(self.root,True)
        (f.data/"myrecall.db").unlink()
        with f.running():
            locked=json.loads(f.get("/api/lock/status")[1])["locked"]
            if not locked:
                self.skipTest("Windows policy exempts this fixture from Hello")
            for path in ("/api/timeline","/api/frame/4","/img/4","/api/rewind","/api/search?q=cafe"):
                code,body,_=f.get(path)
                self.assertEqual(code,423)
                self.assertTrue(json.loads(body)["locked"])
            self.assertFalse((f.data/"myrecall.db").exists())

    def test_shutdown_fences_remaining_encrypted_image_bytes(self):
        f=Fixture(self.root,False)
        image=Image.fromarray(np.random.default_rng(20261129).integers(0,256,(2048,2048,3),dtype=np.uint8))
        expected=f.webp(image)
        self.assertGreater(len(expected),10*1024*1024)
        f.seal(f.frames/"day/violet.bin",expected)
        with f.running(),closing(http.client.HTTPConnection("127.0.0.1",f.port,timeout=12)) as client:
            client.connect()
            client.sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,16384)
            client.request("GET","/img/4?captured_at=10.125",headers={"X-MyRecall-Token":f.token})
            reply=client.getresponse()
            self.assertEqual(reply.status,200)
            prefix=reply.read(32)
            self.assertEqual(prefix,expected[:32])
            self.assertEqual(f.get("/api/shutdown",method="POST")[0],200)
            try:
                rest=reply.read()
            except http.client.IncompleteRead as exc:
                rest=exc.partial
            except ConnectionResetError:
                rest=b""
            self.assertLess(len(prefix)+len(rest),len(expected))


if __name__=="__main__":
    RELEASE=Path(sys.argv.pop(1)).resolve(strict=True)
    if RELEASE!=REPO/"native/target/release":
        raise ValueError("Expected the crate's release build directory")
    STORAGE=nativestorage._Storage(RELEASE/"capy_storage.dll")
    unittest.main()

