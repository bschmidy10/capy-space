"""Offline, opt-in Windows qualification. Run after a release capy-hub build.
Uses only the committed text/picture, fixed installed engines and disposable profile.
"""
import argparse
import contextlib
import ctypes as ct
import http.client
import json
import os
import queue
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app"))
MODEL = "local/capy-chat-vl:Q4_0"
WEIGHTS = Path.home()/".cache/geniex/models/local/capy-chat-vl"
GENIE = Path(os.environ["LOCALAPPDATA"])/"GenieX CLI/geniex.exe"
SYSTEM = "Answer from this conversation and any attached picture. You have no access to the user's screen, stored records, tools, memory, or the web."
SENTENCE = "The blue canoe is ready for the clipboard test."
QUESTION = "Identify the objects, their colors and the background color. Which way does the straight line slope from left to right?"
PNG = (Path(__file__).resolve().parents[1]/"fixtures/picture.data-url").read_text("ascii").strip()
INPUTS = {"text":"Repeat this sentence exactly, without commentary: "+SENTENCE,
          "vision":[{"type":"text","text":QUESTION},{"type":"image_url","image_url":{"url":PNG}}]}
CPU_FILES = "llama-server.exe llama-server-impl.dll llama-common.dll llama.dll ggml-base.dll ggml-cpu.dll ggml.dll libc++.dll libomp.dll libunwind.dll libwinpthread-1.dll mtmd.dll".split()

def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]

def supply():
    # SYSTEM_BATTERY_STATE, milliwatts. The battery cannot meter AC wall power.
    data = ct.create_string_buffer(32)
    status = ct.windll.powrprof.CallNtPowerInformation(5,None,0,data,len(data))
    if status: return {"source":"unknown","discharge_w":None}
    ac, present, charging, discharging = data.raw[:4]
    rate = struct.unpack_from("<i",data.raw,16)[0]
    return {"source":"AC" if ac else "battery","discharge_w":round(abs(rate)/1000,2)
            if present and discharging and rate not in (0,-1) else None}

def managed_listener():
    # Observe only the managed port's listening PID. Never open it or send it a request.
    size=ct.c_ulong()
    api=ct.windll.iphlpapi.GetExtendedTcpTable
    for _ in range(5):
        buf=ct.create_string_buffer(size.value) if size.value else None
        error=api(buf,ct.byref(size),False,socket.AF_INET,3,0)
        if error==0 and buf:
            rows=struct.unpack_from("<I",buf.raw)[0]
            return sorted(pid for state,ip,p,remote,peer,pid in struct.iter_unpack("<6I",buf.raw[4:4+24*rows])
                          if socket.ntohs(p & 0xffff)==18181 and state==2)
        if error!=122 or size.value>16*1024*1024: break
    raise RuntimeError("Could not witness managed listener")

def child(hub, expected):
    query=f'Get-CimInstance Win32_Process -Filter "ParentProcessId = {hub.pid}" | Select-Object ProcessId,ExecutablePath | ConvertTo-Json -Compress'
    result=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",query],capture_output=True,check=True,
                          timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
    rows=json.loads(result.stdout)
    children=[row for row in (rows if isinstance(rows,list) else [rows]) if Path(row["ExecutablePath"])==expected]
    assert len(children)==1,"expected one directly owned installed engine"
    return children[0]["ProcessId"]

class UnsupportedPicture(Exception): pass

def call(p, token, path, body=None):
    conn=http.client.HTTPConnection("127.0.0.1",p,timeout=180)
    try:
        conn.request("GET" if body is None else "POST",path,None if body is None else json.dumps(body),
                     {"Cookie":f"capy_native_{p}={token}","Origin":f"http://127.0.0.1:{p}",
                      "X-MyRecall":"1","Content-Type":"application/json","Connection":"close"})
        reply=conn.getresponse()
        if reply.status==406: raise UnsupportedPicture(json.loads(reply.read(4096))["error"])
        assert reply.status==200,(path,reply.status)
        if path!="/api/webchat": return json.loads(reply.read(65536))
        first=None
        start=time.perf_counter()
        answer=[]
        work=None
        for line in reply:
            event=json.loads(line)
            if "t" in event:
                if first is None: first=time.perf_counter()
                answer.append(event["t"])
            if "model_work" in event: work=event["model_work"]
        assert first and work
        return "".join(answer), work, time.perf_counter()-start-(first-start)
    finally: conn.close()

@contextlib.contextmanager
def profile():
    fixture=tempfile.TemporaryDirectory(prefix="capy-native-model-")
    try:
        yield fixture.name
    finally:
        until=time.monotonic()+15
        while True:
            try: fixture.cleanup(); break
            except PermissionError:
                if time.monotonic()>=until: raise
                time.sleep(.2)

def native(backend):
    with profile() as tmp:
        root=Path(tmp)
        bindir=root/"bin"
        bindir.mkdir()
        (root/"data").mkdir()
        exe=bindir/"capy-hub.exe"
        shutil.copyfile(ROOT/"native/target/release/capy-hub.exe",exe)
        for name in CPU_FILES: shutil.copyfile(ROOT/"bin"/name,bindir/name)
        p=port()
        token=secrets.token_urlsafe(36)
        (root/"data/token.txt").write_text(token,encoding="ascii")
        (root/"config.json").write_text(json.dumps({"web_port":p,"lock_with_hello":False,"llm_backend":backend}),encoding="ascii")
        (root/"data/power_modes.json").write_text('{"mode":"custom","custom":{"npu":"balanced"}}',encoding="ascii")
        proc=subprocess.Popen([str(exe),"--installed"],cwd=root,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            ready=queue.Queue()
            threading.Thread(target=lambda: ready.put(proc.stdout.readline()),daemon=True).start()
            assert json.loads(ready.get(timeout=15))["port"]==p
            assert call(p,token,"/api/native/status")["mode"]=="installed"
            previous=None
            for kind in ["text","text","vision","vision"]:
                start=time.perf_counter()
                try:
                    answer,work,after_first=call(p,token,"/api/webchat",{"local_only":True,"messages":[{"role":"user","content":INPUTS[kind]}]})
                except UnsupportedPicture as e:
                    if backend!="geniex" or kind!="vision": raise
                    print(json.dumps(dict(client="native",backend=backend,kind=kind,outcome="engine_declined",reason=str(e))),flush=True)
                    break
                elapsed=time.perf_counter()-start
                assert answer.strip() and work["model"]==MODEL and work["backend"]==backend
                assert work["device"]==("NPU" if backend=="geniex" else "CPU")
                if backend=="geniex": assert work["settings"]["--power-mode"]=="balanced" and work["settings"]["--vit-compute"]=="CPU"
                if kind=="text": assert SENTENCE in answer
                pid=child(proc,GENIE if backend=="geniex" else bindir/"llama-server.exe")
                if previous and (kind==previous[0] or backend=="geniex"): assert previous[1]==pid
                previous=(kind,pid)
                print(json.dumps(dict(client="native",backend=backend,kind=kind,seconds=round(elapsed,3),
                      first_text_s=round(elapsed-after_first,3),engine_pid=pid,settings=work["settings"],answer=answer,**supply())),flush=True)
            assert call(p,token,"/api/shutdown",{})["ok"]
            assert proc.wait(timeout=15)==0
        except Exception:
            print("Fixture hub exit code at failure:",proc.poll(),flush=True)
            raise
        finally:
            if proc.poll() is None:
                try: call(p,token,"/api/shutdown",{}); proc.wait(timeout=10)
                except (OSError,AssertionError,subprocess.TimeoutExpired):
                    proc.kill()
                    proc.wait(timeout=10)
            proc.stdout.close()

def reference(backend):
    import llmbackend
    import trustedlocal
    weights=WEIGHTS/"capy-chat-Q4_0.gguf"
    projector=WEIGHTS/"capy-chat-mmproj-Q8_0.gguf"
    assert weights.is_file() and projector.is_file()
    p=port()
    cfg=dict(llm_backend=backend,llm_model=MODEL,geniex_exe=str(GENIE),llama_gpu_dirs=[],llm_gguf=str(weights),llm_mmproj=str(projector))
    with patch.object(llmbackend,"hardware",return_value={"npu_kind":"qualcomm"}):
        cmd, _=llmbackend.command(cfg,p,npu_mode="balanced")
    expected=GENIE if backend=="geniex" else ROOT/"bin/llama-server.exe"
    assert Path(cmd[0])==expected
    if backend=="llamacpp": cmd+=["--offline","--alias",MODEL,"--no-slots","--no-webui","--log-disable"]
    env={key:os.environ[key] for key in ("SystemRoot","USERPROFILE","LOCALAPPDATA","APPDATA","TEMP","TMP","ProgramData","WINDIR") if key in os.environ}
    env.update(PATH=str(Path(os.environ["SystemRoot"])/"System32"),HF_HUB_OFFLINE="1",GGML_HEXAGON_HOSTBUF="0")
    proc=subprocess.Popen(cmd,env=env,cwd=expected.parent,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        until=time.monotonic()+90
        while time.monotonic()<until and proc.poll() is None:
            conn=http.client.HTTPConnection("127.0.0.1",p,timeout=2)
            try:
                conn.connect()
                assert trustedlocal._server_identity(conn.sock)==(proc.pid,expected)
                conn.auto_open=False
                conn.request("GET","/v1/models")
                resp=conn.getresponse()
                if resp.status==200 and any(row["id"] in (MODEL,str(weights).replace("\\","/"),str(weights),weights.name)
                                            for row in json.loads(resp.read(65536))["data"]): break
            except (ConnectionRefusedError,TimeoutError): pass
            finally: conn.close()
            time.sleep(.1)
        else: raise RuntimeError("Reference engine failed to start")
        for kind in INPUTS:
            messages=[{"role":"system","content":SYSTEM},{"role":"user","content":INPUTS[kind]}]
            payload=dict(model=MODEL,messages=messages,max_tokens=900,temperature=.6,stream=False)
            start=time.perf_counter()
            codes=[]
            original=http.client.HTTPConnection.getresponse
            def response(conn):
                reply=original(conn)
                codes.append(reply.status)
                return reply
            try:
                with patch.object(http.client.HTTPConnection,"getresponse",response):
                    reply=trustedlocal.post(p,"/v1/chat/completions",payload,[expected],lambda:True,proc)
            except ValueError as e:
                if backend!="geniex" or kind!="vision" or codes!=[400] or str(e)!="The local model could not complete this request.": raise
                print(json.dumps(dict(client="python",backend=backend,kind=kind,outcome="engine_declined")),flush=True)
                continue
            answer=reply["choices"][0]["message"]["content"]
            assert answer.strip()
            if kind=="text": assert SENTENCE in answer
            print(json.dumps(dict(client="python",backend=backend,kind=kind,seconds=round(time.perf_counter()-start,3),
                             engine_pid=proc.pid,answer=answer,**supply())),flush=True)
    finally:
        if proc.poll() is None: proc.kill()
        proc.wait(timeout=15)

def policy_vectors():
    import llmbackend
    import powermodes
    import power
    rows=json.loads((Path(__file__).resolve().parents[1]/"fixtures/backend-policy.json").read_text())
    for r in rows:
        state={**powermodes.DEFAULT,**r["power"]}
        with patch.object(llmbackend,"hardware",return_value={"npu_kind":"qualcomm" if r["qualcomm"] else None}), \
             patch.object(llmbackend,"gguf_paths",return_value=(Path("known.gguf") if r["cpu_ready"] else None,None)), \
             patch.object(Path,"exists",return_value=True),patch.object(powermodes,"load",return_value=state), \
             patch.object(power,"status",return_value={"ac":r["ac"],"percent":r["percent"]}):
            assert llmbackend.choose({**r["config"],"geniex_exe":"fixture"})==r["backend"],r["name"]
            assert powermodes.npu_mode(state)==r["clock"],r["name"]
    print(f"{len(rows)} policy vectors verified against the Python selectors.",flush=True)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend",choices=["geniex","llamacpp","both"],default="both")
    parser.add_argument("--reference",action="store_true")
    parser.add_argument("--reference-only",action="store_true")
    parser.add_argument("--policy-only",action="store_true")
    args=parser.parse_args()
    policy_vectors()
    if args.policy_only: sys.exit(0)
    before=managed_listener()
    try:
        for backend in (["llamacpp","geniex"] if args.backend=="both" else [args.backend]):
            if backend=="geniex" and managed_listener():
                print("GenieX hardware trial skipped while the managed model port is occupied.",flush=True)
                continue
            if not args.reference_only: native(backend)
            if args.reference or args.reference_only: reference(backend)
    finally:
        assert before==managed_listener(),"managed listener changed during qualification"
        print("Managed listener PID set verified before and after.",flush=True)
