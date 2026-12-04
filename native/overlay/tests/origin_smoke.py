"""Two numeric loopback origins, no CSP. The second listener counts forbidden requests."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import argparse
import json
from queue import Queue, Empty
import sys
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parent))
from smoke import ROOT, ns, stage, check_cloak, forward


def script(trap):
    return """
let shown = 0;
const trap = TRAP;
const blocked = async url => { try { return !(await fetch(url)).ok } catch { return true } };
const sleep = n => new Promise(resolve => setTimeout(resolve,n));
const report = x => fetch("/report",{method:"POST",body:JSON.stringify(x)});
const workerCheck = (peer, name) => new Promise((resolve,reject) => {
 const channel = new MessageChannel();
 const timer = setTimeout(() => reject(Error(name+" timeout")),5000);
 channel.port1.onmessage = e => { clearTimeout(timer); channel.port1.close(); resolve(e.data); };
 peer.postMessage(name,[channel.port2]);
});
window.mrLightbox = url => { window.boxes.push(new URL(url).pathname); };
window.boxes = [];
async function checks() {
 const result = {};
 result.normal = (await fetch("/ok")).ok;
 result.fetch = await blocked(trap+"/fetch");
 result.redirect = await blocked("/redirect");
 result.frame = await new Promise((resolve,reject) => {
   const limit = setTimeout(()=>reject(Error("frame timeout")),5000);
   window.addEventListener("message",function handler(e) {
     if (e.origin === location.origin && e.data === "trusted-frame") {
       clearTimeout(limit); window.removeEventListener("message",handler); resolve(true);
     }
   });
   const f=document.createElement("iframe"); f.src="/frame"; document.body.append(f);
 });
 const rejectedFrame=document.createElement("iframe"); rejectedFrame.src=trap+"/frame"; document.body.append(rejectedFrame);
 const dedicated = new Worker("/dedicated.js");
 result.dedicated = await workerCheck(dedicated,"dedicated"); dedicated.terminate();
 const shared = new SharedWorker("/shared.js"); shared.port.start();
 result.shared = await workerCheck(shared.port,"shared"); shared.port.close();
 const sw = await navigator.serviceWorker.register("/sw.js",{scope:"/probe-scope/"});
 let active;
 for(let i=0;i<100;i++) { if(sw.active?.state === "activated") {active=sw.active;break;} await sleep(30); }
 if (!active) throw Error("service worker inactive");
 result.service = await workerCheck(active,"service"); await sw.unregister();
 // Both rejected popups use loopback. A permitted local image is handed to the root lightbox.
 window.open(trap+"/popup","_blank");
 window.open("/not-an-image","_blank");
 window.open("/img/42","_blank");
 for(let i=0;i<80 && !boxes.length;i++) await sleep(30);
 result.lightbox = boxes.length===1 && boxes[0]==="/img/42";
 await report(result);
}
chrome.webview.addEventListener("message", async e => {
 if(e.data.type!=="show")return;
 // No paint acknowledgement here. The trusted page exercises the bounded reveal timer.
 if (++shown === 1) {
   try { await checks() } catch(e) { await report({error:String(e)}); }
 } else if (e.data.view==="tools") { location.assign("/nonroot"); }
});
""".replace("TRAP",json.dumps(trap))


def worker(trap, kind):
    check = """
 async function check(e) {
   let denied = false, allowed = false;
   try { allowed=(await fetch('/ok')).ok; } catch {}
   try { denied=!(await fetch(TRAP+'/'+e.data)).ok; } catch { denied=true; }
   e.ports[0].postMessage(allowed && denied);
 }
""".replace("TRAP",json.dumps(trap))
    if kind == "/shared.js":
        return check+"onconnect=e=>{e.ports[0].onmessage=check;e.ports[0].start();};"
    if kind == "/sw.js":
        return check+"oninstall=e=>e.waitUntil(self.skipWaiting()); onmessage=e=>e.waitUntil(check(e));"
    return check+"onmessage=check;"


@contextmanager
def server(handler):
    with ThreadingHTTPServer(("127.0.0.1",0),handler) as s:
        thread=threading.Thread(target=s.serve_forever,args=(.05,),daemon=True)
        thread.start()
        try:
            yield s.server_port
        finally:
            s.shutdown()
            thread.join()


def run(candidate):
    hits, reports = [], Queue()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def respond(self,status,mime,body,**headers):
            data=body.encode()
            self.send_response(status)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Cache-Control","no-store")
            for k,v in headers.items(): self.send_header(k,v)
            self.end_headers()
            self.wfile.write(data)

    class Trap(Handler):
        def do_GET(self):
            hits.append(self.path)
            self.respond(200,"text/plain","trap",**{"Access-Control-Allow-Origin":"*"})

    with server(Trap) as other:
        trap=f"http://127.0.0.1:{other}"
        class Hub(Handler):
            def do_GET(self):
                path=urlsplit(self.path).path
                if path=="/":
                    self.respond(200,"text/html","<!doctype html><title>Local policy fixture</title><body><script>"+script(trap)+"</script>")
                elif path=="/frame":
                    self.respond(200,"text/html","<script>parent.postMessage('trusted-frame',location.origin)</script>")
                elif path in ("/sw.js","/shared.js","/dedicated.js"):
                    self.respond(200,"text/javascript",worker(trap,path))
                elif path=="/ok":
                    self.respond(200,"text/plain","ok")
                elif path=="/redirect":
                    self.respond(302,"text/plain","",Location=trap+"/redirected")
                elif path=="/nonroot":
                    self.respond(200,"text/html","<script>chrome.webview.postMessage('ready');"
                                 "fetch('/report',{method:'POST',body:JSON.stringify({nonroot:true})});</script>")
                else:
                    self.respond(404,"text/plain","missing")
            def do_POST(self):
                if self.path!="/report":
                    return self.send_error(404)
                n=int(self.headers.get("Content-Length","0"))
                if not 0 < n <= 1024:
                    return self.send_error(400)
                reports.put(json.loads(self.rfile.read(n)))
                self.respond(200,"text/plain","ok")

        with ns.fixture_directory() as tmp, server(Hub) as port:
            exe=stage(candidate,tmp)
            env=ns.fixture_env(tmp)
            desktop="CapyRustOverlay-"+uuid4().hex
            token="synthetic-policy-token"
            ns.configure_fixture_hub(tmp,env,port,token)
            with ns.private_desktop(desktop), ns.component_process(
                [exe,"--fixture",f"--url=http://127.0.0.1:{port}/?t={token}","show","home"],
                env,exe.parent,desktop) as alive:
                def take():
                    deadline=time.monotonic()+35
                    while alive() and time.monotonic()<deadline:
                        try: return reports.get(timeout=.1)
                        except Empty: pass
                    raise AssertionError("local policy page failed to report")
                got=take()
                ns.check(got==dict.fromkeys(("normal","fetch","redirect","frame","dedicated","shared","service","lightbox"), True),
                         "origin checks: "+repr(got))
                check_cloak(desktop, False)
                forward(exe,env,desktop,"show","tools")
                ns.check(take()=={"nonroot":True},"nonroot fixture did not navigate")
                check_cloak(desktop,True)
                ns.check(not hits,"blocked loopback server received fixture paths: "+repr(hits))
                forward(exe,env,desktop,"quit")
    print("PASS: pinned origin, fetch/redirect/frame/popup, dedicated/shared/service workers, root lightbox and nonroot ready; zero trap requests.")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--candidate",type=Path,default=ROOT/"native/target/debug/capy-overlay.exe")
    run(p.parse_args().candidate.resolve(strict=True))
