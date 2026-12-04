"""Local Shield HTTP benchmark. All documents, pixels, credentials and grants are fixtures."""
import base64
from contextlib import ExitStack, contextmanager
import hashlib
import http.client
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import numpy as np
from PIL import Image
from fixtures import image_cases, png, text_cases

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
OUT=HERE/"results"
APP=ROOT/"app"
sys.path.insert(0,str(APP))
ALIAS="local/capy-chat-vl:Q4_0"
GGUF=Path.home()/".cache/geniex/models/local/capy-chat-vl/capy-chat-Q4_0.gguf"
TOKEN="synthetic-qualification-token"

def digest(b):
    return hashlib.sha256(b).hexdigest()

def save(name, value):
    (OUT/name).write_text(json.dumps(value, indent=2, ensure_ascii=False),encoding="utf-8")

class NumericServer(ThreadingHTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name,self.server_port=self.server_address

def loopback_only(event,args):
    if event in {"socket.getaddrinfo","socket.gethostbyname","socket.gethostbyaddr","socket.connect",
                 "socket.sendto","socket.sendmsg"}:
        host=args[-1][0] if event in {"socket.connect","socket.sendto","socket.sendmsg"} else args[0]
        if host not in ("127.0.0.1","::1"):
            raise AssertionError(f"Benchmark forbids non-loopback operation: {event}")

@contextmanager
def engine():
    import trustedlocal
    exe=ROOT/"bin/llama-server.exe"
    if not GGUF.is_file():
        raise FileNotFoundError("Installed local Gemma missing")
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        port=s.getsockname()[1]
    command=[str(exe),"--offline","--host","127.0.0.1","--port",str(port),"-m",str(GGUF),
             "--alias",ALIAS,"-ngl","0","--threads","6","-c","4096","--jinja","--reasoning","off",
             "--chat-template-kwargs",'{"enable_thinking":false}',"--no-webui"]
    with subprocess.Popen(command,creationflags=subprocess.CREATE_NO_WINDOW,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as proc:
        try:
            deadline=time.monotonic()+180
            while time.monotonic()<deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"Benchmark model exited with {proc.returncode}")
                c=http.client.HTTPConnection("127.0.0.1",port,timeout=2)
                try:
                    c.request("GET","/health")
                    if c.getresponse().status==200: break
                except OSError:
                    pass
                finally:
                    c.close()
                time.sleep(.25)
            else:
                raise TimeoutError("Model did not become ready")
            cfg={"llm_model":ALIAS,"llm_url":f"http://127.0.0.1:{port}/v1"}
            def infer(prompt):
                return trustedlocal.chat(cfg,ROOT,lambda _: None,lambda:proc,lambda:True,
                                         [{"role":"user","content":prompt}])
            yield infer
        finally:
            if proc.poll() is None: proc.terminate()
            proc.wait(timeout=20)

class MemoryWire:
    def __init__(self):
        self.data=bytearray()
    def sendall(self,data):
        self.data.extend(data)
    def makefile(self,*args):
        body=b'{"choices":[{"message":{"role":"assistant","content":"Synthetic receipt."}}]}'
        return BytesIO(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "+
                       str(len(body)).encode()+b"\r\nConnection: close\r\n\r\n"+body)
    def close(self):
        pass

def trace_text(text, gold, smart, call):
    import shieldredaction as red
    actual=red._mask
    source=list(range(len(text)))
    stage=text
    def observe(value,spans):
        nonlocal source, stage
        spans=list(spans)
        out=actual(value,spans)
        assert value==stage
        merged=[]
        for a,b in sorted(spans):
            if b<=a or value[a:b].rstrip(".,;:!?")=="[redacted]": continue
            if merged and a<=merged[-1][1]: merged[-1][1]=max(b,merged[-1][1])
            else: merged.append([a,b])
        for a,b in reversed(merged):
            source[a:b]=[None]*len("[redacted]")
            stage=stage[:a]+"[redacted]"+stage[b:]
        assert stage==out["text"]
        return out
    with patch.object(red,"_mask",observe):
        response=call("custom-redact",{"text":text,"smart":smart})
    assert response["text"]==stage
    exposed=set(source)
    rows=[]
    for label,value,safe,a,b in gold:
        chars=[i for i in range(a,b) if not text[i].isspace()]
        remaining="".join(text[i] for i in chars if i in exposed)
        rows.append(dict(label=label,value=value,safe=safe,remaining=remaining,
                         fully_masked=not remaining,touched=len(remaining)<len(chars)))
    sensitive={i for _,_,safe,a,b in gold if not safe for i in range(a,b)}
    extra=sum(not c.isspace() and i not in sensitive and i not in exposed for i,c in enumerate(text))
    return dict(method=response["method"],notice=response["notice"],output=stage,annotations=rows,extra_chars=extra)

def score_pixels(original,masked,masks):
    assert original.size==masked.size
    a,b=np.asarray(original),np.asarray(masked)
    black=(b==0).all(axis=2)
    results=[]
    for key,(region,safe,label) in masks.items():
        core=np.asarray(region)>=128
        assert core.any()
        ratio=float(black[core].mean())
        results.append(dict(field=key,value=label,safe=safe,black_fraction=round(ratio,5),
                            full=bool(black[core].all()),touched=bool((a[core]!=b[core]).any())))
    return dict(fields=results,changed_pixels=int((a!=b).any(axis=2).sum()))

def http_request(port,path,value,auth=True):
    data=value if isinstance(value,bytes) else json.dumps(value).encode()
    headers={"Content-Type":"image/png" if isinstance(value,bytes) else "application/json","X-MyRecall":"1"}
    if auth: headers["X-MyRecall-Token"]=TOKEN
    c=http.client.HTTPConnection("127.0.0.1",port,timeout=180)
    try:
        c.request("POST",path,data,headers)
        resp=c.getresponse()
        raw=resp.read()
        try: payload=json.loads(raw)
        except ValueError: payload={"error":raw[:140].decode(errors="replace")}
        return resp.status,payload
    finally: c.close()

def run(tmp):
    os.environ.update(LOCALAPPDATA=str(tmp),MYRECALL_ROOT=str(tmp/"MyRecall"),
                      HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1")
    import shieldpolicy
    shieldpolicy._STATE_PATH=tmp/"fixture-policy.json"
    shieldpolicy.install()
    sys.addaudithook(loopback_only)
    import myrecall as mr
    import capyshield
    out={"hardware":"Snapdragon X Elite","model":ALIAS,"model_backend":"bundled llama.cpp CPU, -ngl 0, --offline",
         "text":{},"images":{},"gates":[],"wire":[]}
    locked=False
    wires=[]
    def connect_memory(conn):
        sink=MemoryWire()
        conn.sock=sink
        # Substitute only the provider's socket writes. Keep HTTP serialization, real
        # preview ownership, policy checks, confirmation, and HTTP response parsing.
        conn.send=sink.sendall
        wires.append(sink)
    with ExitStack() as stack:
        infer=stack.enter_context(engine())
        orig_ctx=mr.utility_context
        def ctx(*args):
            return dict(orig_ctx(*args),local_llm=infer,grant_id=lambda:None if locked else b"fixture-grant")
        stack.enter_context(patch.object(mr,"utility_context",ctx))
        stack.enter_context(patch.object(mr.LOCK,"locked",lambda cfg:locked))
        stack.enter_context(patch.object(mr,"db",lambda:sqlite3.connect(":memory:")))
        stack.enter_context(patch.object(capyshield,"getenv",lambda *args:"synthetic-only-key"))
        stack.enter_context(patch.object(http.client.HTTPSConnection,"connect",connect_memory))
        stop=threading.Event()
        server=NumericServer(("127.0.0.1",0),mr.make_handler({},None,None,TOKEN,stop))
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        port=server.server_port
        def request(action,body,*,auth=True):
            return http_request(port,"/api/utilities/shield/"+action,body,auth)
        def call(action,body):
            code,data=request(action,body)
            if code!=200: raise RuntimeError(f"{action} returned {code}: {data.get('error')}")
            return data
        def gate(label,condition):
            if not condition: raise AssertionError(label)
            out["gates"].append(label)
        def reject(label,action,body,code=None,auth=True):
            before=len(wires)
            status,_=request(action,body,auth=auth)
            gate(label,(status==code if code else status in (400,403,423)) and before==len(wires))
        def wire(label,preview):
            before=len(wires)
            assert call("confirm",{"token":preview["token"]})["text"]=="Synthetic receipt."
            assert len(wires)==before+1
            headers,body=bytes(wires[-1].data).split(b"\r\n\r\n",1)
            assert body==preview["body"].encode("utf8")
            assert headers.startswith(b"POST /v1/chat/completions HTTP/1.1\r\n")
            assert b"Host: api.openai.com" in headers and b"Bearer synthetic-only-key" in headers
            (OUT/(label+".body.json")).write_bytes(body)
            out["wire"].append(dict(case=label,method="POST",endpoint=preview["endpoint"],
                                    bytes=len(body),sha256=digest(body),preview_equal=True))
            reject(label+" replay rejected","confirm",{"token":preview["token"]})
            return json.loads(body)
        gate("isolated healthy Shield starts on",shieldpolicy.status()=={"enabled":True,"healthy":True})
        reject("unauthenticated caller rejected","preview",{"provider":"openai","request":"agenda"},403,False)
        for name,text,labels in text_cases():
            out["text"][name]={"input":text}
            for method in ("rules","smart"):
                t=time.monotonic()
                row=trace_text(text,labels,method=="smart",call)
                row["seconds"]=round(time.monotonic()-t,3)
                out["text"][name][method]=row
            print("text",name,out["text"][name]["smart"]["method"],flush=True)
        sample=out["text"]["handover"]
        def custom(text, image=None):
            body={"provider":"openai","text":text}
            if image: body["image"]=image
            return call("custom-preview",body)
        p=custom(sample["input"])
        gate("custom text Shield-on has no authority",p["token"] is None and not p["confirmable"] and not p["send_allowed"])
        reject("custom text Shield-on confirm rejected","confirm",{"token":p["token"]})
        out["on_raw_custom_text"]=json.loads(p["body"])["messages"][0]["content"]
        portrait=Image.open(OUT/"synthetic-portrait.png").convert("RGB")
        for name,image,masks in image_cases(portrait):
            t=time.monotonic()
            raw=png(image,source_metadata=True)
            (OUT/(name+"-input.png")).write_bytes(raw)
            editor=call("image-preview",raw)
            edited=Image.open(BytesIO(base64.b64decode(editor["png_b64"]))).convert("RGB")
            preview=custom(sample["smart"]["output"],editor["png_b64"])
            gate(name+" Shield-on custom image has no authority",
                 preview["token"] is None and not preview["confirmable"] and not preview["send_allowed"])
            reject(name+" Shield-on confirm rejected","confirm",{"token":preview["token"]})
            parts=json.loads(preview["body"])["messages"][0]["content"]
            raster=base64.b64decode(parts[0]["image_url"]["url"].split(",",1)[1])
            final=Image.open(BytesIO(raster)).convert("RGB")
            (OUT/(name+"-review.png")).write_bytes(raster)
            out["images"][name]=dict(size=image.size,source_sha256=digest(raw),preview_png_sha256=digest(raster),
                original_ocr=mr.ocr(image),final_ocr=mr.ocr(final),editor_rects=len(editor["rects"]),
                editor=score_pixels(image,edited,masks),final=score_pixels(image,final,masks),
                face_count=preview["face_count"],notice=preview["image_notice"],
                removed_source_metadata=b"SYNTHETIC-SOURCE-METADATA-713" not in raster,seconds=round(time.monotonic()-t,3))
            print("image",name,"faces",preview["face_count"],flush=True)
            if name=="badge": example=editor["png_b64"]
        gate("all private reviews generated zero provider connections",not wires)
        save("redaction-observations.json",{k:out[k] for k in ("text","images","on_raw_custom_text")})
        fixed={"provider":"openai","request":"agenda"}
        reject("fixed catalog rejects appended private text","preview",dict(fixed,text=sample["input"]),400)
        p=call("preview",fixed)
        gate("fixed Shield-on review waits for approval",p["confirmable"] and not wires)
        fixed_payload=wire("shield-on-fixed",p)
        gate("fixed payload contains only catalog prompt",
             fixed_payload["messages"]==[{"role":"user","content":capyshield._LIBRARY["agenda"][1]}])
        p=call("preview",fixed)
        gate("discard releases preview",call("discard",{"token":p["token"]})["discarded"])
        reject("discarded token rejected","confirm",{"token":p["token"]})
        p=call("preview",fixed)
        locked=True
        reject("locked confirmation rejected","confirm",{"token":p["token"]},423)
        locked=False
        call("discard",{"token":p["token"]})
        call("set-protection",{"enabled":False})
        p=custom(sample["input"])
        assert p["confirmable"]
        call("set-protection",{"enabled":True})
        reject("off-state token rejected after enabling Shield","confirm",{"token":p["token"]})
        try:
            sys.audit("socket.connect",None,("192.0.2.47",443))
        except PermissionError:
            gate("real Shield audit rejects simulated external connect before network",True)
        else: raise AssertionError("External connect audit accepted")
        call("set-protection",{"enabled":False})
        before=len(wires)
        p=custom(sample["smart"]["output"],example)
        gate("Shield-off custom image waits for explicit approval",p["confirmable"] and len(wires)==before)
        payload=wire("shield-off-custom",p)
        parts=payload["messages"][0]["content"]
        out["off_custom_png_sha256"]=digest(base64.b64decode(parts[0]["image_url"]["url"].split(",",1)[1]))
        out["off_custom_text"]=parts[1]["text"]
        gate("only two approved provider requests reached the memory recorder",len(wires)==2)
        call("set-protection",{"enabled":True})
        out["final_isolated_policy"]=shieldpolicy.status()
    save("benchmark.json",out)
    print("Completed",len(out["gates"]),"checks; local model and HTTP server stopped.",flush=True)

if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="capy-qualification-") as directory:
        run(Path(directory))
