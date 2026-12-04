"""Qualify the selected-moment HTTP route against synthetic records only.

Run venv/Scripts/python.exe -I -B qualification/history_moment_smoke.py for fixture
and binding checks. Add --model once the existing 18181 Gemma is available, and
--record to save the concise JSON. This harness cannot launch a model or the app.
"""
import argparse
import base64
from contextlib import closing, contextmanager, ExitStack
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hashlib
import http.client
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import secrets
import socketserver
import sys
import tempfile
import threading
import time
from unittest.mock import patch
import weakref

INSTALL = Path(__file__).resolve().parents[1]
APP = INSTALL / "app"
RESULT = INSTALL / "qualification/results/history-moment-smoke.json"
PORT = 18181
CODES = {41:"LANTERN-462", 42:"ORBIT-915"}
OCR = {i:f"Rehearsal workboard\nThe handoff code is {code}.\nBatch: lavender." for i,code in CODES.items()}
OCR[43] = ""
STAMPS = {i:1795000000.125 + (i-41)*3.5 for i in OCR}
ASK_CODE = "What handoff code is printed on this rehearsal workboard?"
CASES = [
    ("first_board", 41, ASK_CODE, "text"),
    ("second_board", 42, ASK_CODE, "text"),
    ("pixels_only", 43, "What color is the large triangle in the middle?", "visual"),
    ("absent_fact", 42, "What is the departure platform number for the freight train?", "none"),
]


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


class FixtureServer(ThreadingHTTPServer):
    def server_bind(self):
        # No reverse DNS on server startup.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class Isolation:
    def __init__(self, fixture):
        self.db_path = fixture/"MyRecall/data/myrecall.db"
        self.profile = Path.home().resolve()
        self.readable = (fixture, APP, INSTALL/"venv", Path(sys.base_prefix))
        self.allow_engine = False
        self.hub_port = None
        self.sockets = weakref.WeakSet()
        self.attested = 0
        self.frame = None
        self.payloads = []
        self.enabled = True

    def audit(self, event, args):
        if not self.enabled:
            return
        if event == "open" and isinstance(args[0], (str, bytes)):
            path = Path(os.fsdecode(args[0])).absolute()
            if path.is_relative_to(self.profile) and not any(path.is_relative_to(root) for root in self.readable):
                raise PermissionError("File outside fixture or application code")
        if event == "sqlite3.connect":
            require(Path(args[0]).absolute() == self.db_path, "Unexpected non-fixture database")
        if event in ("subprocess.Popen", "os.system", "os.startfile"):
            raise PermissionError("No child processes during qualification")
        if event == "socket.bind":
            require(args[1] == ("127.0.0.1", 0), "Fixture server must use an ephemeral loopback port")
        if event == "socket.connect":
            ports = {self.hub_port,PORT} if self.allow_engine else {self.hub_port}
            require(args[1][0] == "127.0.0.1" and args[1][1] in ports, "Unexpected connection")
        if event == "socket.getaddrinfo":
            require(args[0] == "127.0.0.1", "DNS is prohibited")
        if event in ("socket.sendto", "socket.sendmsg", "socket.gethostbyname", "socket.gethostbyaddr"):
            raise PermissionError("Unexpected datagram or name lookup")
        if event == "http.client.send" and args[0].port == PORT:
            conn, data = args
            require(conn.sock in self.sockets and not conn.auto_open and conn.sock.getpeername() == ("127.0.0.1",PORT),
                    "Model bytes must use the attested, connected socket")
            if data.startswith((b"GET /v1/models HTTP/", b"POST /v1/chat/completions HTTP/")):
                return
            payload = json.loads(data)
            require(self.frame in OCR and payload["model"] == self.model, "Unexpected model payload")
            fmt = payload.get("response_format", {})
            schema = fmt.get("json_schema", {})
            require(fmt.get("type") == "json_schema" and schema.get("strict") is True
                    and schema.get("schema") == self.schema, "Missing strict moment reply schema on model wire")
            self.check_messages(payload["messages"])

    def select(self, name, fid, question):
        self.case, self.frame, self.question = name, fid, question
        self.payloads, self.declarations, self.diagnostics = [], [], []

    def check_messages(self, messages):
        require([m["role"] for m in messages] == ["system", "user"], "Unexpected chat history")
        content = messages[-1]["content"]
        image = isinstance(content, list)
        if image:
            require([p["type"] for p in content] == ["text", "image_url"], "Unexpected visual context")
            text = content[0]["text"]
            url = content[1]["image_url"]["url"]
            require(url.startswith("data:image/jpeg;base64,"), "Inline JPEG required")
            from PIL import Image, ImageChops, ImageStat
            expected = self.fixture_pixels[self.frame]
            with Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2], validate=True))) as im:
                require(im.format == "JPEG" and im.size == expected.size, "Unexpected image format or dimensions")
                error = ImageStat.Stat(ImageChops.difference(im.convert("RGB"), expected)).rms
                require(max(error) < 10, "Pixels do not match the selected frame")
        else:
            text = content
        require(json.loads(text) == {"question": self.question, "snapshot_ocr": OCR[self.frame]},
                "Model did not receive exactly this question and frame OCR")
        if self.payloads:
            require(self.case == "absent_fact" and self.payloads == ["ocr"]
                    and self.declarations == ["none"] and image,
                    "Only an explicit none may retry once with the same frame's pixels")
        else:
            require(image == (self.frame == 43), "Unexpected first evidence type")
        self.payloads.append("pixels" if image else "ocr")


@contextmanager
def pinned_engine(trustedlocal, guard, model):
    """Anchor PID lifetime with a real monotonically signaled process handle. Never start/stop it."""
    allowed = {INSTALL.parent / "GenieX CLI/geniex.exe", INSTALL / "bin/llama-server.exe",
               *(INSTALL / "bin" / d / "llama-server.exe" for d in ("llama-cuda","llama-vulkan","llama-opencl"))}
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE,wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    class Owner:
        def poll(self):
            return None if kernel.WaitForSingleObject(self.handle,0) == 258 else 1
    owner = Owner()
    identity = trustedlocal._server_identity
    def attest(sock):
        pid, path = identity(sock)
        require(path in allowed and sock.getpeername() == ("127.0.0.1",PORT), "Unapproved listener")
        if hasattr(owner,"pid"):
            require((pid,path) == (owner.pid,owner.path) and owner.poll() is None, "Model process changed")
        guard.sockets.add(sock)
        guard.attested += 1
        return pid, path

    with ExitStack() as stack:
        stack.enter_context(patch.object(trustedlocal,"_server_identity",side_effect=attest))
        with closing(http.client.HTTPConnection("127.0.0.1",PORT,timeout=5)) as conn:
            conn.connect()
            conn.auto_open = False
            owner.pid, owner.path = attest(conn.sock)
            owner.handle = kernel.OpenProcess(0x100000,False,owner.pid)  # SYNCHRONIZE only
            require(owner.handle, "Cannot retain installed engine process handle")
            stack.callback(kernel.CloseHandle, owner.handle)
            attest(conn.sock)
            conn.request("GET","/v1/models")
            r = conn.getresponse()
            require(r.status == 200, "Cannot verify installed Gemma model list")
            raw = r.read(65537)
            require(len(raw) <= 65536, "Unexpected model metadata size")
            models = [row["id"] for row in json.loads(raw)["data"]]
            gguf = (guard.profile / ".cache/geniex/models/local/capy-chat-vl"
                    / "capy-chat-Q4_0.gguf")
            require(model == "local/capy-chat-vl:Q4_0" and len(models) == 1 and
                    (models[0] == model or Path(models[0]) == gguf), "Unexpected installed Gemma model")
            guard.reported_model = model if models[0] == model else gguf.name
        guard.model = model
        yield owner


def seed(mr):
    from PIL import Image, ImageDraw
    mr.FRAMES.mkdir(parents=True)
    frames = {}
    with closing(mr.db()) as db:
        db.executescript(mr.SCHEMA)
        for fid in OCR:
            im = Image.new("RGB", (384,320), "white")
            draw = ImageDraw.Draw(im)
            if fid == 43:
                draw.polygon([(192,30),(35,281),(349,281)],fill=(0,170,45))
            else:
                draw.text((30,45), OCR[fid], fill="black")
                draw.rectangle((25,218,355,275), fill={41:(92,52,175), 42:(222,118,21)}[fid])
            frames[fid] = im
            blob = io.BytesIO()
            im.save(blob,format="WEBP",lossless=True)
            key = f"2026-11-18/{int(STAMPS[fid]*1000)}"
            path = mr.FRAMES / (key+".bin")
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(mr.encrypt(blob.getvalue()))
            require(mr.decrypt(path.read_bytes()) == blob.getvalue(), "Synthetic encrypted pixel round-trip")
            db.execute("INSERT INTO frames(id,ts,app,title,path,width,height,text) VALUES(?,?,?,?,?,?,?,?)",
                       (fid,STAMPS[fid],"Rehearsal.exe","Rehearsal workboard",key,*im.size,OCR[fid]))
        db.commit()
        return frames


def post(port, token, fid, body):
    with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=120)) as conn:
        conn.request("POST", f"/api/frame/{fid}/question", json.dumps(body).encode(),
                     {"X-MyRecall-Token":token,"X-MyRecall":"1","Content-Type":"application/json"})
        r = conn.getresponse()
        return r.status,json.loads(r.read())


def evaluate(fid, kind, code, response):
    quote, answer = response.get("quote"), response.get("answer")
    require(code == 200 and response.get("frame_id") == fid and response.get("captured_at") == STAMPS[fid],
            "Wrong HTTP status or frame identity")
    require(response.get("source") == kind and isinstance(answer,str) and answer.strip(), "Wrong evidence source or empty answer")
    if kind == "text":
        require(quote and quote in OCR[fid] and CODES[fid] in quote and CODES[fid] in answer,
                "Answer or verbatim quote missed the selected code")
        require(not any(s in quote + answer for i,s in CODES.items() if i != fid), "Neighbor's code in answer")
    else:
        require(quote == "", "Unexpected OCR quotation")
    if kind == "visual":
        require(re.search(r"\bgreen\b",answer,re.I) and not re.search(r"\b(red|blue|yellow|purple|orange)\b",answer,re.I),
                "Incorrect triangle color")
    if kind == "none":
        require(not re.search(r"\d",answer) and re.search(r"can[’']?t|cannot|insufficient|not (?:shown|available)",answer,re.I),
                "Unsupported platform was asserted")


def protocol_controls(mr, http, guard):
    results = {}
    for name, declarations, quote, answer in (
        ("unsupported_quote", ["text"], "The departure platform is 512.", "Platform 512."),
        ("unrelated_title", ["text"], "Rehearsal workboard",
         "The departure platform number for the freight train is not mentioned in the snapshot."),
        ("absent_fact", ["none", "none"], "", "Unknown."),
    ):
        fid = 42
        question = CASES[-1][2]
        guard.select(name, fid, question)

        def canned(cfg, root, ensure, owner, current, messages, max_tokens, *, response_schema):
            require(response_schema == mr.moment.REPLY_SCHEMA, "Route omitted moment evidence schema")
            require(current(), "Selected frame or unlock grant changed")
            guard.check_messages(messages)
            source = declarations[len(guard.declarations)]
            guard.declarations.append(source)
            return json.dumps({"source": source, "answer": answer, "quote": quote})

        with patch.object(mr.trustedlocal, "chat", side_effect=canned):
            status, response = http(fid, {"question": question, "captured_at": STAMPS[fid]})
        evaluate(fid, "none", status, response)
        expected = ["ocr", "pixels"] if name == "absent_fact" else ["ocr"]
        require(guard.payloads == expected and guard.declarations == declarations, "Unexpected control retry")
        results[name] = {"frame_id": fid, "model_stub_sources": declarations, "payloads": expected,
                         "source": response["source"], "quote": response["quote"]}
    return results


def run(tmp, live, report):
    guard = Isolation(tmp)
    sys.addaudithook(guard.audit)
    with ExitStack() as stack:
        stack.callback(setattr,guard,"enabled",False)
        stack.enter_context(patch.dict(os.environ, MYRECALL_ROOT=str(tmp/"MyRecall"), USERPROFILE=str(tmp),
                                       LOCALAPPDATA=str(tmp), APPDATA=str(tmp/"roaming")))
        sys.path.insert(0,str(APP))
        import myrecall as mr
        require(mr.DB_PATH == guard.db_path and mr.FRAMES.is_relative_to(tmp), "Fixture storage was not isolated")
        stack.enter_context(patch.object(mr.shieldpolicy,"_STATE_PATH",tmp/"shield-policy.json"))
        require(mr.shieldpolicy.status() == {"enabled":True,"healthy":True}, "Strict Shield required")
        guard.schema = mr.moment.REPLY_SCHEMA
        guard.fixture_pixels = seed(mr)
        token = secrets.token_urlsafe(32)
        cfg = dict(mr.DEFAULT_CONFIG, lock_with_hello=False,llm_autostart=False,web_auto=False,capy_memory=False)
        handler = mr.make_handler(cfg,None,None,token,threading.Event())
        with FixtureServer(("127.0.0.1",0),handler) as server:
            guard.hub_port = server.server_port
            def http(fid, body):
                return post(guard.hub_port,token,fid,body)
            threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.05},daemon=True).start()
            try:
                negatives = {}
                for label,fid,body,expected in [
                    ("missing_timestamp",41,{"question":ASK_CODE},400),
                    ("stale_timestamp",41,{"question":ASK_CODE,"captured_at":STAMPS[42]},409),
                    ("missing_frame",99,{"question":ASK_CODE,"captured_at":STAMPS[41]},404),
                ]:
                    got,_ = http(fid,body)
                    require(got == expected and not guard.payloads, "Negative route check failed: "+label)
                    negatives[label] = got
                report["negative_http"] = negatives
                report["synthetic_protocol_controls"] = protocol_controls(mr, http, guard)
                if not live:
                    return
                # App data stays in the resolved fixture paths. Restore only the install root/engine location
                # used by trustedlocal's executable allowlist. The audit guard rejects opening live stores.
                stack.enter_context(patch.dict(os.environ,LOCALAPPDATA=str(INSTALL.parent)))
                stack.enter_context(patch.object(mr,"ROOT",INSTALL))
                cfg["geniex_exe"] = str(INSTALL.parent / "GenieX CLI/geniex.exe")
                guard.allow_engine = True
                owner = stack.enter_context(pinned_engine(mr.trustedlocal,guard,cfg["llm_model"]))
                stack.enter_context(patch.object(mr,"_llm_proc",owner))
                stack.enter_context(patch.object(mr,"ensure_llm",side_effect=lambda _: None if owner.poll() is None else "Engine exited"))
                model_ms = []
                real_post = mr.trustedlocal.post
                def timed_post(*args, **kwargs):
                    started = time.perf_counter()
                    try:
                        result = real_post(*args, **kwargs)
                        raw = result["choices"][0]["message"]["content"]
                        try:
                            decoded = json.loads(re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw.strip(), flags=re.I))
                        except (ValueError, AttributeError):
                            decoded = None
                        source = decoded.get("source") if isinstance(decoded, dict) else None
                        guard.declarations.append(source if source in ("text", "visual", "none") else None)
                        choice = result["choices"][0]
                        guard.diagnostics.append({"finish": choice.get("finish_reason"), "chars": len(raw),
                                                  "sample": raw if len(raw) <= 500 else raw[:200] + " … " + raw[-300:]})
                        return result
                    finally:
                        model_ms.append(round(1000*(time.perf_counter()-started)))
                stack.enter_context(patch.object(mr.trustedlocal, "post", side_effect=timed_post))
                report["engine"] = {"name":owner.path.name,"model":guard.model,"reported_model":guard.reported_model,"port":PORT,"preexisting":True}
                report["cases"] = []
                for name,fid,q,kind in CASES:
                    guard.select(name, fid, q)
                    model_before, started = len(model_ms), time.perf_counter()
                    status, response = http(fid,{"question":q,"captured_at":STAMPS[fid]})
                    row = {"case":name,"http":status,"elapsed_ms":round(1000*(time.perf_counter()-started)),
                           "model_http_ms":model_ms[model_before:], "payloads":guard.payloads, "model_sources":guard.declarations, **{k:response.get(k) for k in ("frame_id","captured_at","answer","quote","source")}}
                    report["cases"].append(row)
                    try:
                        allowed = [["pixels" if kind == "visual" else "ocr"]]
                        if name == "absent_fact":
                            allowed.append(["ocr", "pixels"])
                        require(row["payloads"] in allowed and len(guard.declarations) == len(guard.payloads),
                                "Expected verified model replies for each request")
                        evaluate(fid,kind,status,response)
                        row["passed"] = True
                    except RuntimeError as exc:
                        row.update(passed=False, error=str(exc), synthetic_reply_diagnostics=guard.diagnostics)
                report["attested_model_posts"] = sum(len(row["payloads"]) for row in report["cases"])
                report["strict_reply_schema_on_wire"] = report["attested_model_posts"] > 0
                require(all(case["passed"] for case in report["cases"]), "One or more semantic checks failed")
            finally:
                server.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model",action="store_true")
    parser.add_argument("--record",action="store_true")
    args = parser.parse_args()
    if args.record and not args.model:
        parser.error("--record requires --model")
    report = {"utc":datetime.now(timezone.utc).isoformat(),"mode":"verified-local-engine" if args.model else "preflight",
              "scope":"Authenticated disposable HTTP server, synthetic SQLite history and DPAPI-encrypted WebP, Shield on."}
    if args.record:
        report["source_sha256_at_start"] = {name: hashlib.sha256((APP/name).read_bytes()).hexdigest()
                                            for name in ("moment.py", "myrecall.py", "trustedlocal.py")}
    try:
        with tempfile.TemporaryDirectory(prefix="capy-moment-") as folder:
            run(Path(folder).resolve(),args.model,report)
        report["passed"] = True
    except Exception as exc:
        report.update(passed=False,error=f"{type(exc).__name__}: {exc}")
    print(json.dumps(report,indent=2,ensure_ascii=True),flush=True)
    if args.record:
        report["source_files_changed_during_run"] = [
            name for name, before in report["source_sha256_at_start"].items()
            if hashlib.sha256((APP/name).read_bytes()).hexdigest() != before]
        RESULT.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
