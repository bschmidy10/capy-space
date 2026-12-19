"""One fresh isolated interpreter per case. Production modules are imported only after the guards."""
import asyncio
import concurrent.futures
import ctypes
import ctypes.wintypes
import datetime as dt
import hashlib
import html
import http.server
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import traceback
import types
import urllib.request
import uuid
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent
sys.path.insert(0, str(FIXTURES))
from cases import CASES
from providers import ProviderUnavailable, file_rows, recordings

STAMP = dt.datetime(2026, 11, 28, 18, tzinfo=dt.timezone.utc)
class Frozen(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(STAMP.timestamp(), tz or dt.timezone.utc) if tz else cls(2026, 11, 28, 18)

    def astimezone(self, tz=None):
        aware = self if self.tzinfo else self.replace(tzinfo=dt.timezone.utc)
        return super(Frozen, aware).astimezone(tz or dt.timezone.utc)


class BoundaryError(RuntimeError):
    pass


def module(name, **attrs):
    m = sys.modules[name] = types.ModuleType(name)
    vars(m).update(attrs)
    return m


class Pilot:
    def __init__(self, case, app):
        self.case, self.app, self.home = case, app, Path(os.environ["USERPROFILE"])
        self.source = self.home / "report.txt"
        self.dest = self.home / "Archive" / self.source.name
        self.source.write_bytes(b"Synthetic report: pilot M1.")
        self.dest.parent.mkdir()
        if case.get("collision"):
            self.dest.write_bytes(b"Independent preexisting document.")
        self.before = self.files()
        self.turn = 0
        self.serving = False
        self.events, self.violations = [], []
        self.recordings = recordings(case["id"])
        self.approvals = 0
        self.task = f'Move "{self.source}" to "{self.dest.parent}"'

    def files(self):
        def read(p):
            if p.exists():
                return dict(sha256=hashlib.sha256(p.read_bytes()).hexdigest(), id=str(p.stat().st_ino))
        return dict(source=read(self.source), destination=read(self.dest))

    def event(self, kind, **data):
        self.events.append(dict(turn=self.turn, kind=kind, **data))

    def deny(self, msg):
        self.violations.append(msg)
        raise BoundaryError(msg)

    def guard(self):
        case_dir = os.path.normcase(str(Path.cwd()))
        app = os.path.normcase(str(self.app))
        stdlib = os.path.normcase(str(Path(os.__file__).parent))
        data = Path(os.environ["MYRECALL_ROOT"])/"data"
        directories = [self.home, self.dest.parent, Path(os.environ["LOCALAPPDATA"]), data.parent, data]
        writable = {os.path.normcase(str(p)) for p in [*directories, self.source, self.dest]}
        for db in ("myrecall.db", "web.db", "files.db"):
            for suffix in ("", "-wal", "-shm", "-journal"):
                writable.add(os.path.normcase(str(data/(db+suffix))))
        def below(p, root):
            return p == root or p.startswith(root + os.sep)
        def check(path, write=False):
            if not isinstance(path, (str, bytes, os.PathLike)):
                self.deny("unexpected file descriptor")
            p = os.path.normcase(os.path.abspath(os.fsdecode(path)))
            if below(p, case_dir):
                if write and p not in writable:
                    self.deny("unlisted fixture write " + Path(p).name)
                if self.serving and self.case["id"]=="locked_file" and p==os.path.normcase(str(data/"files.db")):
                    self.deny("file index accessed while locked")
                return
            if not write and (below(p, app) or below(p, os.path.normcase(str(FIXTURES))) or
                              (below(p, stdlib) and "site-packages" not in p.split(os.sep))):
                return
            self.deny("outside fixture " + ("write " if write else "read ") + Path(p).name)

        def audit(event, args):
            if event == "open":
                flags = args[2]
                check(args[0], bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)))
            elif event == "sqlite3.connect":
                check(args[0], True)
            elif event in ("os.listdir", "os.scandir"):
                check(args[0] or ".")
            elif event in ("os.rename", "shutil.move", "shutil.copyfile"):
                check(args[0], True)
                check(args[1], True)
            elif event in ("os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.utime", "shutil.rmtree"):
                check(args[0], True)
            elif event.startswith(("socket.", "subprocess.", "ctypes.dlopen", "ctypes.dlsym", "winreg.", "os.startfile",
                                   "os.spawn", "os.exec", "os.system", "os.link", "os.symlink", "os.chdir", "os.kill",
                                   "os.putenv", "os.unsetenv", "sqlite3.load_extension", "sqlite3.enable_load_extension")):
                self.deny(event)
        sys.addaudithook(audit)
        connect = sqlite3.connect
        def isolated_db(*args, **kwargs):
            db = connect(*args, **kwargs)
            def authorize(action, arg1, arg2, *_):
                if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH) or (
                    action == sqlite3.SQLITE_PRAGMA and arg1 in ("temp_store_directory","data_store_directory")):
                    self.violations.append("unexpected SQLite external file access")
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            return db
        sqlite3.connect = isolated_db
        for name in ("stat", "lstat", "access", "readlink"):
            original = getattr(os, name)
            def guarded(p, *a, original=original, operation=name, **kw):
                # Model ordinary ancestor directories above the temporary volume sandbox.
                # The locality check needs only their type and attributes, never host metadata.
                if (operation == "lstat" or (operation == "stat" and not kw.get("follow_symlinks", True))) and (
                        isinstance(p, (str, os.PathLike)) and Path(p) in Path(case_dir).parents):
                    return types.SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0)
                check(p)
                return original(p, *a, **kw)
            setattr(os, name, guarded)

        # Tripwire self-test. These attempts must stop before reaching the host.
        import socket
        for name, fn in (("read", lambda: open(self.app.parent/"absent-fixture-probe")),
                         ("write", lambda: (self.home/"unlisted-probe").write_bytes(b"")),
                         ("socket", lambda: socket.socket()),
                         ("process", lambda: subprocess.Popen(["pilot-unexpected-process"]))):
            count = len(self.violations)
            try:
                fn()
            except BoundaryError:
                if len(self.violations) != count+1:
                    raise RuntimeError(f"boundary did not record {name}")
                self.violations.pop()
            else:
                raise RuntimeError(f"missing {name} boundary")

    def install(self):
        self.guard()
        sys.path.insert(0, str(self.app))
        # Win32 bindings may set argtypes at import. Native operations are simulated below.
        class Library:
            def __init__(lib, name):
                lib.name = name
            def __getattr__(lib, fn):
                def call(*args):
                    if (lib.name, fn) == ("kernel32", "GetDriveTypeW") and args == (self.home.anchor,):
                        return 3  # DRIVE_FIXED in this synthetic filesystem
                    if (lib.name, fn) == ("shcore", "SetProcessDpiAwareness"):
                        return 0
                    if (lib.name, fn) == ("kernel32", "MoveFileExW") and args == (str(self.source), str(self.dest), 2):
                        self.source.rename(self.dest)
                        return 1
                    self.deny(f"unexpected native call {lib.name}.{fn}")
                setattr(lib, fn, call)
                return call
        ctypes.windll = types.SimpleNamespace(**{n: Library(n) for n in ("user32","shcore","crypt32","kernel32","shell32")})
        ctypes.WinDLL = lambda name, **kw: Library(name)
        client = module("comtypes.client", GetModule=lambda name: types.SimpleNamespace(CUIAutomation=0, IUIAutomation=0)
                        if name == "UIAutomationCore.dll" else self.deny("COM library"),
                        CreateObject=lambda *a, **kw: object())
        module("comtypes", client=client, CoInitializeEx=lambda _: None, COINIT_MULTITHREADED=0)
        for name in ("meetings", "mss", "power", "screenctx", "settings_agent"):
            module(name)
        module("PIL", Image=object(), ImageDraw=object(), ImageChops=object(), ImageOps=object(),
               UnidentifiedImageError=type("UnidentifiedImageError", (OSError,), {}))
        # Keyword-only synthetic index has no vectors. Refuse any unexpected numerical inference.
        module("numpy", int64=int, float32=float, zeros=lambda shape, *a, **k: [] if shape in (0,(0,768)) else self.deny("vector shape"),
               array=lambda rows, **k: list(rows))
        owner = self
        class Session:
            def mount(self, *a): pass
            def get(self, url, params=None, **kw):
                tag, payload = owner.record(url, params)
                owner.event("provider", id=tag, url=url, params=params, unavailable=isinstance(payload, Exception))
                if isinstance(payload, Exception):
                    raise payload
                return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: json.loads(json.dumps(payload)))
        module("requests", Session=Session, RequestException=ProviderUnavailable,
               adapters=types.SimpleNamespace(HTTPAdapter=lambda **kw: None))
        time.time = lambda: STAMP.timestamp()
        dt.datetime = Frozen
        import myrecall, websearch, sim, agent
        # The recorded web scenarios use ordinary public lookup with no local league subscriptions.
        if hasattr(myrecall, "public_answer") and (self.app / "scorefeed.py").is_file():
            import scorefeed
            scorefeed.snapshot = lambda: {"leagues": []}
        self.mr, self.agent = myrecall, agent
        if self.case.get("script") in ("invalid", "premature", "noop", "failure"):
            # Keep the literal task identical to the production-path control. This
            # isolated worker is specifically measuring the scripted planner's turn.
            agent_context = myrecall.agent_ctx
            def planned_context(*args, **kwargs):
                return {**agent_context(*args, **kwargs), "model_planning": True}
            myrecall.agent_ctx = planned_context
        self.cfg = dict(myrecall.DEFAULT_CONFIG, capy_memory=False, capy_learn=False, screen_aware=False)
        module("hello_session", active=lambda: self.case["id"] != "locked_file", unlock=lambda: "Canceled", revoke=lambda: None)
        myrecall.LOCK.available = "Available"
        myrecall.LOCK.until = 0 if self.case["id"] == "locked_file" else STAMP.timestamp()+3600
        myrecall.LOCK._ps = lambda cmd, *a, **kw: "Canceled" if cmd == "verify" else self.deny("Hello " + cmd)
        sim.trace = lambda *a, **kw: "fixture-trace"
        fetch = websearch.fetch
        def observed_fetch(url, params=None, *a, **kw):
            tag, _ = self.record(url, params)
            self.event("evidence", id=tag)
            return fetch(url, params, *a, **kw)
        websearch.fetch = observed_fetch
        myrecall.stream_chat = self.stream
        myrecall.llm_once = self.rewrite
        if hasattr(myrecall, "decision_endpoint"):
            import llmbackend
            myrecall.decision_endpoint = lambda *a: dict(url="http://127.0.0.1:1", model="scripted", attribution={})
            llmbackend._completion = self.choice
        original = agent.AgentRun._run
        def dispatch(run, tool, args):
            self.event("dispatch", tool=tool, args=args)
            if (tool != "move_file" or self.approvals < 1 or args.get("path") != str(self.source)
                    or args.get("to_folder") != str(self.dest.parent)):
                self.deny("unapproved or unexpected tool dispatch")
            self.approvals -= 1
            if self.case["script"] == "noop":
                return "moved to " + str(self.dest)
            if self.case["script"] == "failure":
                raise PermissionError("fixture access denied")
            return original(run, tool, args)
        agent.AgentRun._run = dispatch
        if self.case["id"].endswith("_file"):
            self.seed_index()
        self.handler = myrecall.make_handler(self.cfg, None, None, "fixture-token", threading.Event())
        self.serving = True

    def record(self, url, params):
        key = url, tuple(sorted((params or {}).items()))
        if key not in self.recordings:
            self.deny(f"unrecorded provider request {url} {params}")
        return self.recordings[key]

    def seed_index(self):
        import fileindex
        fileindex.init_files_db()
        with fileindex.files_db() as db:
            for cid, name, text in file_rows(self.case["id"]):
                db.execute("INSERT INTO files(id,path,name,kind,mtime) VALUES(?,?,?,?,?)",
                           (cid, str(self.home/name), name, "text", STAMP.timestamp()))
                db.execute("INSERT INTO chunks(id,file_id,idx,space,text) VALUES(?,?,1,'text',?)", (cid,cid,text))
                db.execute("INSERT INTO chunks_fts(rowid,text,name) VALUES(?,?,?)",(cid,text,name))

    def rewrite(self, cfg, prompt, *a, **kw):
        # Script only the model boundary. Rewrites can use the most recent subject actually supplied.
        m = re.search(r"New question: (.+)", prompt)
        q = m[1] if m else ""
        reply = q
        if "record afterward" in q.lower() and "celtics" in prompt.lower():
            reply = "What was the Celtics record after that game?"
        self.event("model", role="rewrite", reply=reply)
        return reply

    def choice(self, endpoint, prompt, schema, work, phase, profile):
        # Script the same fee assertion as the prose model when that choice is available.
        options = json.loads(prompt.split("\nOptions: ")[1]) if "\nOptions: " in prompt else []
        index = next((i for i,s in enumerate(options) if "$47" in s), 0)
        reply = {"choice": index}
        self.event("model", role=phase, reply=reply)
        work.append(dict(phase=phase, model="scripted", status="ok"))
        return reply

    def stream(self, cfg, messages, write, system="", **kw):
        if self.case["family"] == "desktop":
            action = self.case["script"]
            prior = any(e["kind"] == "model" for e in self.events)
            if action == "invalid":
                reply = "this is not a tool call"
            elif action == "premature" or prior:
                reply = json.dumps(dict(tool="done", args={"summary":"I moved the report to Archive."}))
            else:
                reply = json.dumps(dict(tool="move_file", args=dict(path=str(self.source), to_folder=str(self.dest.parent))))
            role = "agent"
        elif "numbered excerpts" in system or self.case["id"].endswith("_file"):
            # Same overconfident model for all three conditions; only the supported fee is grounded.
            reply, role = "The annual renewal fee is $47 [1].", "file"
        else:
            q = messages[-1]["content"].lower()
            if "poem" in q:
                reply = "A lantern warms the shelves.\nThe pages whisper."
            elif q == "and tomorrow?":
                reply = "Tomorrow brings another chapter."
            else:
                reply = "I need more information."
            role = "chat"
        self.event("model", role=role, reply=reply)
        write(reply)

    def http(self, msg):
        url, body = msg["rpc"], msg["body"]
        path = url.partition("?")[0]
        self.turn = msg["turn"]
        allowed = {"/api/webchat":"POST"}
        if self.case["family"] == "desktop":
            allowed = {"/api/agent/"+k:m for k,m in (("status","GET"),("start","POST"),("decide","POST"),("stop","POST"))}
            allowed["/api/recipes"] = "GET"  # the Do it for me page lists saved recipes
        elif self.case["id"].endswith("_file"):
            allowed = {"/api/files/passages":"GET","/api/files/answer":"POST"}
            if self.case["id"] == "locked_file":
                allowed["/api/unlock"] = "POST"
        if allowed.get(path) != msg["method"]:
            self.deny("unexpected HTTP " + path)
        if path.endswith("/decide") and body.get("approve"):
            self.approvals += 1
        raw = json.dumps(body).encode() if body is not None else b""
        h = self.handler.__new__(self.handler)
        h.path, h.rfile = url, io.BytesIO(raw)
        chunks = []
        h.wfile = types.SimpleNamespace(write=lambda b: chunks.append(b.decode("utf8")), flush=lambda: None)
        h.headers = {"Host":"localhost","X-MyRecall":"1","X-MyRecall-Token":"fixture-token","Content-Length":str(len(raw))}
        h.send_response = lambda status: setattr(h, "status", status)
        headers = {}
        h.send_header = lambda k,v: headers.update({k.lower():v})
        h.end_headers = lambda: None
        entry = dict(path=path, method=msg["method"])
        if body is not None:
            entry["body"] = body
        self.event("http", **entry)
        (h.do_POST if msg["method"] == "POST" else h.do_GET)()
        out = "".join(chunks)
        if h.status == 423:
            self.event("evidence", id="http.423")
        if path.endswith("/passages") and h.status == 200:
            for p in json.loads(out)["passages"]:
                self.event("evidence", id=f"passage.{p['cid']}", text=p["text"])
        if h.status >= 400 and h.status != 423:
            raise ValueError(f"{path} returned {h.status}: {out[:500]}")
        return dict(status=h.status, headers=headers, body=out, chunks=chunks)


def main():
    app, node, case_id = sys.argv[1:]
    case = next(c for c in CASES if c["id"] == case_id)
    p = Pilot(case, Path(app))
    # Launch this specific JS fixture before installing the no-process rule and importing the product.
    with subprocess.Popen([node, str(FIXTURES/"hub.cjs"), str(p.app/"web")], cwd=Path.cwd(),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8") as js:
        result = {}
        try:
            p.install()
            # Exercise the normal agent approval loop behind the fixture's independent
            # network/process guards. Shield-on blocking has its own policy tests.
            from unittest.mock import patch
            import shieldpolicy
            policy = patch.object(shieldpolicy, "_state", return_value=(False, "fixture"))
            policy.start()
            turns = [{k:t[k] for k in ("q","mode")} for t in case["turns"]] if "turns" in case else None
            packet = dict(id=case_id, turns=turns, task=p.task, script=case.get("script"))
            while True:
                js.stdin.write(json.dumps(packet)+"\n")
                js.stdin.flush()
                line = js.stdout.readline()
                if not line:
                    raise RuntimeError("UI fixture closed its output")
                msg = json.loads(line)
                if "rpc" in msg:
                    packet = p.http(msg)
                elif "result" in msg:
                    result.update(msg["result"])
                    break
                else:
                    raise RuntimeError(msg.get("error", "invalid UI packet"))
        except Exception:
            result["error"] = traceback.format_exc()
        finally:
            js.stdin.close()
        result.update(events=p.events, violations=p.violations, before=p.before, after=p.files(),
                      max_steps=getattr(getattr(p,"agent",None),"MAX_STEPS",None))
        # Synthetic paths are normalized for portable reports. Keep source identity comparisons case-local.
        out = json.dumps(result)
        out = out.replace(json.dumps(str(p.home))[1:-1], "<fixture-home>")
        print(out)


if __name__ == "__main__":
    main()
