"""Milestone 7. Run with the installed venv on Windows, from the repository root.

    .\venv\Scripts\python.exe -I -B qualification\release_smoke.py --candidate-ref REF --record

Only the optional JSON report is written in the repository. Each stage runs in a
fresh process in the same disposable install. The parent never imports the app.
"""
import argparse
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
import http.server
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode
import urllib.request
from zipfile import ZipFile

SCRIPT = Path(__file__).resolve()
REPO = SCRIPT.parents[1]
BASE = "refs/capy/baselines/pre-agent-m1"
BRANCH = "capy-answer-context"
REPORT = SCRIPT.parent / "results/rehearsal-m7.json"
PREFS = "config.json"  # Synthetic bytes, exclusively under the temporary install
HARNESS = "data/sim/harness.json"
HISTORY = "data/sim/history.json"
LEGACY = {"round": 2, "date": "2024-01-02", "selected_what": "fixture legacy round"}
NOTE = "The rehearsal exhibit's sponsor is Copper Orchid."
FILE_Q = "Who is the rehearsal exhibit sponsor?"
CHAT_Q = "Repeat the rehearsal greeting."
VOICE_Q = "Repeat the spoken rehearsal greeting."
GREETINGS = {CHAT_Q: "Hello from the rehearsal.", VOICE_Q: "Hello from the voice rehearsal."}
PCM = b"\x01\x00" * 8000


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def encoded(value):
    return json.dumps(value, indent=2, sort_keys=True).encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(*args):
    exe = shutil.which("git") or str(Path(os.environ["ProgramFiles"]) / "Git/cmd/git.exe")
    return subprocess.check_output([exe, "--no-optional-locks", "-C", str(REPO), *args])


def revision(ref):
    return git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def git_source(commit):
    archive = git("-c", "core.autocrlf=false", "archive", "--format=zip", commit, "app")
    with ZipFile(io.BytesIO(archive)) as z:
        return {p.filename: z.read(p) for p in z.infolist() if not p.is_dir()}


def working_source():
    entries = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "app")
    source = {}
    for raw in entries.split(b"\0"):
        if raw:
            name = raw.decode("utf-8")
            p = REPO / name
            if p.is_file() and p.suffix.lower() in {".py", ".ps1", ".html", ".js", ".png", ".ico", ".css"}:
                require(p.resolve().is_relative_to(REPO / "app"), "Source outside app directory")
                source[name] = p.read_bytes()
    return source


def manifest(files):
    return {name: sha(data) for name, data in sorted(files.items())}


def install_files(root, files):
    for name, data in files.items():
        path = (root / name).resolve()
        require(path.is_relative_to(root), "Invalid fixture path")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def app_hash(root):
    observed = {p.relative_to(root).as_posix(): sha(p.read_bytes())
                for p in (root / "app").rglob("*") if p.is_file()}
    return sha(encoded(observed))


def state_hash(root):
    return {p: sha((root / p).read_bytes()) if (root / p).is_file() else None
            for p in (PREFS, HARNESS, HISTORY, "data/sim/pending.json", "data/sim/promotion.json")}


def fixture_state(candidate):
    version = 4 if candidate else 3
    files = {PREFS: encoded({"theme": "dark" if candidate else "light", "sim_mode": "suggest",
                            "sim_auto": False, "web_auto": False, "screen_aware": False,
                            "capy_memory": False, "capy_learn": False, "lock_with_hello": True,
                            "llm_autostart": False}),
            HARNESS: encoded({"version": version, "prompt_rules": {"files": [rule(version)]},
                              "route_extra": {"offline": ["^repeat the (spoken )?rehearsal greeting"]}})}
    if candidate:
        files["data/sim/pending.json"] = encoded({"round": 4, "base": 3, "entry": "synthetic suggestion"})
    return files


def rule(version):
    return f"Rehearsal citation convention number {version}."


@contextmanager
def serving(handler, allowed):
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        addr = server.server_address
        allowed.add(addr)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield addr[1]
        finally:
            server.shutdown()
            thread.join()
            allowed.remove(addr)


def synthetic_model(folder, version):
    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/v1/embeddings":
                vector = [1] + [0] * 767
                data = [{"index": i, "embedding": vector} for i in range(len(body["input"]))]
                return self.reply("application/json", encoded({"data": data}))
            if self.path != "/v1/chat/completions":
                return self.send_error(404)
            messages = body["messages"]
            prompt, last = messages[0]["content"], messages[-1]["content"]
            if body.get("stream") is False:
                if last == 'Return {"choice":0}':
                    choice = body["response_format"]["json_schema"]["schema"]["properties"]["choice"]["enum"][0]
                elif "\nOptions: " in last and FILE_Q in last:
                    options = json.loads(last.split("\nOptions: ", 1)[1])
                    if NOTE not in options:
                        return self.send_error(422, "Expected the fixture passage as a choice")
                    choice = options.index(NOTE)
                else:
                    return self.send_error(422, "Unexpected choice prompt")
                message = {"content": json.dumps({"choice": choice})}
                return self.reply("application/json", encoded({"model": "fixture", "choices": [{"message": message}]}))
            if last in GREETINGS:
                reply = GREETINGS[last]
            elif last == FILE_Q and NOTE in prompt and rule(version) in prompt and "[1]" in prompt:
                reply = "Copper Orchid [1]."
            elif last.startswith("Task: Move ") and len(messages) == 2:
                reply = None
                for name in ("approved.txt", "cancelled.txt"):
                    src, dst = folder / name, folder / "Archive"
                    if last == f"Task: Move {src} into {dst}.":
                        reply = json.dumps({"tool": "move_file", "args": {"path": str(src), "to_folder": str(dst)}})
                        break
            elif last.startswith("Result of move_file"):
                reply = json.dumps({"tool": "done", "args": {"summary": "Moved the fixture."}})
            else:
                reply = None
            if reply is None:
                return self.send_error(422, "Unexpected fixture prompt, evidence or harness")
            partials = [reply[:len(reply)//2], reply[len(reply)//2:]]
            frames = [{"model": "fixture", "choices": [{"delta": {"content": t}}]} for t in partials]
            stream = "".join("data: " + json.dumps(f) + "\n\n" for f in frames) + "data: [DONE]\n\n"
            self.reply("text/event-stream", stream.encode())

        def reply(self, content_type, data):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Model


@contextmanager
def model_services(mr, cfg, folder, version, allowed, results):
    handler = synthetic_model(folder, version)
    with ExitStack() as stack:
        chat = stack.enter_context(serving(handler, allowed))
        local = getattr(mr, "shieldlocal", None)
        if local is None:
            cfg.update(embed_port=chat, llm_url=f"http://127.0.0.1:{chat}/v1", llm_model="fixture")
            yield
            return

        embed = stack.enter_context(serving(handler, allowed))
        ports = {chat: "chat", embed: "embeddings"}
        require(not ports.keys() & local.ENGINES.keys(), "Fixture ports overlap installed model endpoints")
        cfg.update(embed_port=embed, llm_url=f"http://127.0.0.1:{chat}/v1", llm_model="local/rehearsal")
        try:
            local.chat_config(cfg)
        except PermissionError:
            pass
        else:
            raise AssertionError("An unregistered model endpoint was accepted")

        # Register only these two listening fixture sockets in the disposable
        # worker. Windows still identifies every connected peer before the
        # real model transport checks the executable and sends any bytes.
        identity = local.trustedlocal._server_identity
        with socket.create_connection(("127.0.0.1", chat), timeout=3) as probe:
            pid, executable = identity(probe)
        require(pid == os.getpid() and executable in (Path(sys.executable), Path(sys._base_executable)),
                "Synthetic model is not this rehearsal worker")
        checked = set()
        def fixture_peer(sock):
            peer = sock.getpeername()
            owner = identity(sock)
            require(peer[0] == "127.0.0.1" and peer[1] in ports and owner == (pid, executable),
                    "Connected socket belongs to a different model worker")
            checked.add(ports[peer[1]])
            return owner

        stack.enter_context(patch.multiple(local, CHAT=chat, EMBED=embed,
                                           ENGINES={port: (executable,) for port in ports}))
        stack.enter_context(patch.object(local.trustedlocal, "_server_identity", fixture_peer))
        yield
        require(checked == {"chat", "embeddings"}, "Expected verified chat and embedding transports")
        results["model_transport"] = {"unregistered_listener_refused": True, "verified_services": sorted(checked)}


class Client:
    def __init__(self, port):
        self.port = port
        self.auth = {}

    def request(self, path, body=None, *, status=200, headers=None):
        method = "GET" if body is None else "POST"
        hdr = {**self.auth, "Content-Type": "application/json", "X-MyRecall": "1"} if headers is None else headers
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)) as conn:
            conn.request(method, path, None if body is None else encoded(body), hdr)
            response = conn.getresponse()
            data = response.read().decode()
            require(response.status == status, f"{method} {path.split('?')[0]}: expected {status}, got {response.status}: {data[:120]}")
            return response.headers, data

    def json(self, path, body=None):
        return json.loads(self.request(path, body)[1])

    def chat(self, question):
        headers, data = self.request("/api/webchat", {"messages": [{"role": "user", "content": question}],
                                                     "fresh": True, "deep": False, "web": False, "prev_web": ""})
        require(headers.get_content_type() == "application/x-ndjson", "Expected overlay NDJSON stream")
        events = [json.loads(line) for line in data.splitlines()]
        text = "".join(e.get("t", "") for e in events)
        require(text == GREETINGS[question], f"Unexpected overlay answer: {text[:120]}")
        return text


def authenticate(client, token):
    client.request("/", status=403)
    headers, page = client.request("/?" + urlencode({"t": token, "overlay": 1, "view": "home"}))
    cookie = headers.get("Set-Cookie", "").split(";")[0]
    require(cookie == f"myrecall={token}" and 'src="/hub.js"' in page, "Overlay bootstrap or cookie missing")
    client.auth = {"Cookie": cookie}
    client.request("/hub.js")
    _, js = client.request("/hub-routing.js")  # the hub's chat entry point (hub.js is split into five scripts)
    require("/api/webchat" in js, "Hub asset missing chat entry point")
    client.request("/api/chat", {}, headers=client.auth, status=403)
    _, denied = client.request("/api/files/passages?q=sponsor", status=423)
    require(json.loads(denied).get("locked") is True, "Expected Windows Hello gate")
    require(client.json("/api/unlock", {}).get("unlocked") is True, "Fixture verifier did not unlock")
    return {"unauthenticated_get": 403, "cookie_without_post_header": 403, "locked_file_passages": 423,
            "overlay_page_and_script": 200, "hello_verifier": "mocked"}


def wait_agent(client, states):
    end = time.monotonic() + 6
    while time.monotonic() < end:
        run = client.json("/api/agent/status")
        if run["state"] in states:
            return run
        require(run["state"] in {"thinking", "acting", "waiting"}, f"Unexpected agent state: {run['state']}")
        time.sleep(.025)
    raise TimeoutError(f"Agent remained {run['state']} while waiting for {states}")


def agent_task(client, folder, approve, candidate):
    src = folder / ("approved.txt" if approve else "cancelled.txt")
    dst = folder / "Archive"
    target = dst / src.name
    src.write_bytes(b"Synthetic agent payload\n")
    before = sha(src.read_bytes())
    task = f"Move {src} into {dst}."
    client.json("/api/agent/start", {"task": task, "careful": False})
    waiting = wait_agent(client, {"waiting"})
    pending = waiting["pending"]
    require(pending["tool"] == "move_file" and pending["args"] == {"path": str(src), "to_folder": str(dst)},
            "Agent requested an unexpected operation")
    require(src.is_file() and not target.exists(), "File changed before approval")
    if approve:
        client.json("/api/agent/decide", {"approve": True, "decision_id": pending.get("id"), "run_id": waiting.get("run_id")})
        run = wait_agent(client, {"done"})
        require(not src.exists() and sha(target.read_bytes()) == before, "Move failed disk verification")
        if candidate:
            require(run.get("outcome") == "verified" and any(r.get("matches_task") for r in run.get("receipts", [])),
                    "Candidate did not return a verified task receipt")
    else:
        client.json("/api/agent/stop", {"run_id": waiting.get("run_id")})
        run = wait_agent(client, {"stopped"})
        require(sha(src.read_bytes()) == before and not target.exists(), "Cancelled task changed a file")
    require(not run.get("pending"), "Approval still pending at shutdown")
    return {"state": run["state"], "outcome": run.get("outcome"), "receipt_count": len(run.get("receipts", [])),
            "before_sha256": before, "after_sha256": sha((target if approve else src).read_bytes())}

def fixture_devices():
    # Old AgentRun initializes COM even for file-only operations. Supply inert
    # COM objects with no desktop methods. Only the deterministic model plans moves.
    com = ModuleType("comtypes")
    com.client = ModuleType("comtypes.client")
    com.CoInitializeEx = lambda flag: None
    com.COINIT_MULTITHREADED = 0
    com.client.GetModule = lambda dll: SimpleNamespace(CUIAutomation=None, IUIAutomation=None)
    com.client.CreateObject = lambda *a, **kw: object()
    sys.modules.update({"comtypes": com, "comtypes.client": com.client})

    class Input:
        def __init__(self, *, samplerate, channels, dtype, blocksize, callback):
            require((samplerate, channels, dtype) == (16000, 1, "int16") and blocksize > 0,
                    "Expected mono 16-bit 16 kHz rehearsal input")
            self.blocksize = blocksize
            self.callback = callback

        def start(self):
            import numpy as np
            # InputStream supplies a frame-by-channel array, with slices measured in frames.
            frames = np.frombuffer(PCM, dtype=np.int16).reshape(-1, 1)
            for start in range(0, len(frames), self.blocksize):
                block = frames[start:start + self.blocksize]
                self.callback(block, len(block), None, None)

        def stop(self):
            pass

        def close(self):
            pass

    sys.modules["sounddevice"] = SimpleNamespace(InputStream=Input)
    # Fail closed if capture or actual ASR is unexpectedly requested.
    sys.modules["mss"] = ModuleType("mss")
    sys.modules["foundry_local_sdk"] = None


def restrict_worker(allowed, violations):
    def audit(event, args):
        blocked = False
        if event == "socket.connect":
            blocked = args[1] not in allowed
        elif event == "socket.getaddrinfo":
            blocked = args[0] != "127.0.0.1"
        elif event in {"subprocess.Popen", "os.system", "os.startfile"}:
            blocked = True
        elif event == "open" and isinstance(args[0], str):
            path = Path(args[0]).absolute()
            if path.is_relative_to(REPO) and not path.is_relative_to(REPO / "venv"):
                blocked = True
        if blocked:
            caller = sys._getframe(1)
            frames = []
            while caller and len(frames) < 8:
                frames.append(caller.f_code.co_name)
                caller = caller.f_back
            violations.append(event + " from " + "/".join(frames))
            raise PermissionError(f"Unexpected {event} outside fixture dependencies")
    sys.addaudithook(audit)


def smoke(stage, results):
    root = Path.cwd().resolve()
    profile = Path(os.environ["USERPROFILE"]).resolve()
    require(root == profile / "AppData/Local/MyRecall" and root == Path(os.environ["MYRECALL_ROOT"])
            and root.parent == Path(os.environ["LOCALAPPDATA"]) and not root.is_relative_to(REPO)
            and profile.parent.name.startswith("capy-rehearsal-") and (root / PREFS).is_file(),
            "Worker requires a parent-created rehearsal installation")
    allowed, violations = set(), []
    restrict_worker(allowed, violations)
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))
    fixture_devices()
    sys.path.insert(0, str(root / "app"))
    import fileindex
    import myrecall as mr
    import sim
    import voice

    require(Path(mr.__file__).resolve() == root / "app/myrecall.py" and mr.DATA == root / "data"
            and sim.HARNESS == root / HARNESS, "App imported from wrong source or data root")
    require(mr.CONFIG_PATH == root / PREFS, "Unexpected preferences path")
    cfg = mr.load_config()
    version = 4 if stage == "candidate" else 3
    cfg["files_roots"] = [str(profile / "Documents")]
    folder = profile / stage
    (folder / "Archive").mkdir(parents=True)
    note = profile / "Documents/exhibit.txt"

    def transcribe(pcm):
        require(pcm == PCM, "Unexpected audio bytes")
        return VOICE_Q

    if hasattr(voice, "shieldspeech"):
        require(voice.shieldpolicy.enabled(), "Expected Shield on in the disposable profile")
        voice.shieldspeech.require_available = lambda: None
        voice.shieldspeech.transcribe = transcribe
    else:
        voice.VOICE._ensure_model = lambda: None
        voice.VOICE.transcribe = transcribe
    grant = {"id": None}
    def verify_session():
        grant["id"] = secrets.token_bytes(16)
        return "Verified"
    sys.modules["hello_session"] = SimpleNamespace(active=lambda: grant["id"] is not None, unlock=verify_session,
                                                  grant_id=lambda: grant["id"], revoke=lambda: grant.update(id=None))
    mr.LOCK.available = "Available"
    mr.LOCK._ps = lambda action, *args, **kw: "Verified" if action == "verify" else "Unavailable"
    token = secrets.token_urlsafe(32)
    with model_services(mr, cfg, folder, version, allowed, results):
        mr._CFG = cfg
        if stage == "baseline":
            mr.init_db()
            fileindex.init_files_db()
            note.parent.mkdir()
            note.write_text(NOTE, encoding="utf-8")
            with closing(fileindex.files_db()) as c:
                fileindex.index_file(c, cfg, None, str(note), note.stat().st_size, note.stat().st_mtime)
        handler = mr.make_handler(cfg, mr.State(), mr.Embedder(cfg), token, threading.Event())
        with serving(handler, allowed) as port:
            client = Client(port)
            results["authentication"] = authenticate(client, token)
            prefs = client.json("/api/prefs/all")
            status = client.json("/api/sim/status")
            theme = "dark" if stage == "candidate" else "light"
            require(prefs["theme"] == theme and prefs["sim_mode"] == "suggest" and status["version"] == version
                    and LEGACY in status["rounds"], "Preferences, harness version or legacy round did not reopen")
            results["fixture_state"] = {"theme": theme, "sim_mode": "suggest", "version": version,
                                        "legacy_round": LEGACY["round"]}
            results["overlay_chat"] = client.chat(CHAT_Q)
            _, plain = client.request("/api/chat", {"messages": [{"role": "user", "content": CHAT_Q}]})
            require(plain == GREETINGS[CHAT_Q], "Plain chat did not serve expected answer")
            results["plain_chat"] = plain
            mini = Client(port)
            mini.auth = {"X-MyRecall-Token": token}
            headers, quick = mini.request("/api/quick", {"q": CHAT_Q})
            require(headers["X-Kind"] == "chat" and quick == GREETINGS[CHAT_Q], "Mini route or answer failed")
            results["mini_bar"] = {"kind": headers["X-Kind"], "answer": quick}
            passages = client.json("/api/files/passages?" + urlencode({"q": FILE_Q}))["passages"]
            require(len(passages) == 1 and passages[0]["path"] == str(note) and passages[0]["text"] == NOTE,
                    "Wrong file or passage retrieved")
            headers, answer = client.request("/api/files/answer", {"q": FILE_Q})
            expected = NOTE + " [1]" if stage == "candidate" else "Copper Orchid [1]."
            require(answer == expected, f"Unexpected file answer: {answer[:160]}")
            if stage == "candidate":
                require(json.loads(headers["X-Grounding"])["outcome"] == "quoted", "Missing grounded outcome")
            results["file_answer"] = {"file": note.name, "passage": NOTE, "answer": answer}
            require(client.json("/api/voice/start", {})["recording"] and client.json("/api/voice/status")["recording"],
                    "Voice input did not start")
            utterance = client.json("/api/voice/stop", {})
            require(utterance["text"] == VOICE_Q and utterance["seconds_audio"] == .5
                    and not client.json("/api/voice/status")["recording"], "Synthetic voice lifecycle failed")
            results["voice"] = {"seconds_audio": .5, "transcript": VOICE_Q, "answer": client.chat(utterance["text"])}
            results["agent_move"] = agent_task(client, folder, True, stage == "candidate")
            results["agent_cancel_before_shutdown"] = agent_task(client, folder, False, stage == "candidate")
    require(not violations, f"Unexpected worker operations: {violations}")



def run_stage(root, profile, stage):
    env = dict(os.environ, MYRECALL_ROOT=str(root), LOCALAPPDATA=str(root.parent), USERPROFILE=str(profile),
               HOME=str(profile), APPDATA=str(profile / "AppData/Roaming"), NO_PROXY="*", no_proxy="*")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(name, None)
    proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "--worker", stage], cwd=root, env=env,
                          capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        raise RuntimeError(f"{stage} worker exited {proc.returncode}: {proc.stderr[-750:]}") from None
    require(proc.returncode == (0 if result["ok"] else 1), "Worker result and exit status disagree")
    return result



# Shared by the rehearsal and printed operator procedure. Stage on the same
# volume, verify each Git-exported file, and keep the displaced app for recovery.
RESTORE_APP = r"""
$pointTool = Join-Path $toolsRoot 'qualification/release_point.ps1'
$pointInfo = & $pointTool -Operation Verify -Name $pointName -Root $root
if ($pointInfo -notcontains "Verified protected configuration for $baseline") {
    throw 'The encrypted point is not paired with the requested baseline commit.'
}
$repo = (Resolve-Path -LiteralPath $root).ProviderPath
$store = Join-Path $repo 'data/release-points'
$stage = Join-Path $store ('src-' + [guid]::NewGuid().ToString('N').Substring(0,12))
if (Test-Path -LiteralPath $stage) { throw 'Staging path already exists.' }
[void][IO.Directory]::CreateDirectory($stage)
$zip = Join-Path $stage 'baseline.zip'
& git -C $repo -c core.autocrlf=false archive --format=zip "--output=$zip" $baseline app
if ($LASTEXITCODE -ne 0) { throw 'Baseline export failed.' }
Expand-Archive -LiteralPath $zip -DestinationPath $stage
$incoming = (Resolve-Path -LiteralPath (Join-Path $stage 'app')).ProviderPath
$live = (Resolve-Path -LiteralPath (Join-Path $repo 'app')).ProviderPath
$previous = [IO.Path]::GetFullPath((Join-Path $stage 'previous-app'))
if ($live -ne (Join-Path $repo 'app') -or $incoming -ne (Join-Path $stage 'app') -or
    $previous -ne (Join-Path $stage 'previous-app') -or (Test-Path -LiteralPath $previous)) {
    throw 'Unexpected source paths.'
}
$expected = @(& git -C $repo ls-tree -r $baseline -- app)
if ($LASTEXITCODE -ne 0 -or !$expected.Count) { throw 'Missing Git manifest.' }
foreach ($line in $expected) {
    if ($line -notmatch '^100(644|755) blob ([a-f0-9]+)\t(app/.+)$') { throw 'Unexpected Git entry.' }
    $oid = $Matches[2]
    $file = Join-Path $stage $Matches[3]
    $actual = & git -C $repo hash-object --no-filters -- $file
    if ($LASTEXITCODE -ne 0 -or $actual -ne $oid) { throw "Source hash mismatch for $file" }
}
if (@(Get-ChildItem -LiteralPath $incoming -File -Recurse -Force).Count -ne $expected.Count) {
    throw 'Unexpected files in staged source.'
}
& $pointTool -Operation Restore -Name $pointName -Root $repo -SourceRevision $candidate
Move-Item -LiteralPath $live -Destination $previous -ErrorAction Stop
try { Move-Item -LiteralPath $incoming -Destination $live -ErrorAction Stop }
catch { Move-Item -LiteralPath $previous -Destination $live -ErrorAction Stop; throw }
Write-Output "Restored $baseline. Previous application files: $previous"
""".strip()


def operator_commands():
    return r"""
& {
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath 'C:/Users/<you>/AppData/Local/MyRecall').ProviderPath
$toolsRoot = $root
$pointName = Read-Host 'Name of the pre-agent-m1 DPAPI point saved by the release operator'
$candidateRef = Read-Host 'Frozen candidate ref or commit currently installed'
$baseline = & git -C $root rev-parse --verify 'refs/capy/baselines/pre-agent-m1^{commit}'
if ($LASTEXITCODE -ne 0) { throw 'Baseline ref missing.' }
$candidate = & git -C $root rev-parse --verify --end-of-options ($candidateRef + '^{commit}')
if ($LASTEXITCODE -ne 0) { throw 'Candidate ref missing.' }
# After finishing or cancelling outstanding tasks in the UI, stop the installed services.
& (Join-Path $root 'myrecall.ps1') stop
""".strip() + "\n" + RESTORE_APP + r"""
& (Join-Path $root 'myrecall.ps1') start
& (Join-Path $root 'myrecall.ps1') status
}
"""


def recovery_action(root, baseline, candidate, restore=False):
    # Git resolves the real, read-only object store from a disposable non-worktree.
    # Restrict the helper's process check to this fixture: its workers already exited.
    check_processes = r"""
function Get-CimInstance($ClassName, $Filter) {
    $escapedPath = $root.Replace('\','\\').Replace("'","\'")
    CimCmdlets\Get-CimInstance -ClassName $ClassName -Filter "($Filter) AND CommandLine LIKE '%$escapedPath%'"
}
"""
    shell = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
    script = ("$ErrorActionPreference = 'Stop'\n$root = $pwd.ProviderPath\n$toolsRoot = $env:CAPY_TOOL_ROOT\n"
              "$baseline = $env:CAPY_BASE\n$candidate = $env:CAPY_CANDIDATE\n$pointName = 'rehearsal'\n"
              "$pointTool = Join-Path $toolsRoot 'qualification/release_point.ps1'\n")
    if restore:
        script += check_processes + RESTORE_APP
    else:
        script += "& $pointTool -Operation Save -Name $pointName -Root $root -SourceRevision $baseline\n"
        script += "& $pointTool -Operation Verify -Name $pointName -Root $root\n"
    env = dict(os.environ, GIT_DIR=git("rev-parse", "--absolute-git-dir").decode().strip(),
               CAPY_TOOL_ROOT=str(REPO), CAPY_BASE=baseline, CAPY_CANDIDATE=candidate)
    # A script file avoids quoting text through PowerShell's command-line parser.
    ps = root.parent / ("restore-fixture.ps1" if restore else "save-fixture.ps1")
    ps.write_text(script, encoding="utf-8-sig")
    completed = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ps)],
                               cwd=root, env=env, capture_output=True, text=True, timeout=75)
    require(completed.returncode == 0, f"Release-point helper failed: {completed.stderr[:600]}")
    point = root / "data/release-points/rehearsal.dpapi"
    return sha(point.read_bytes())


def rehearse(report, candidate_ref):
    require(git("branch", "--show-current").decode().strip() == BRANCH, f"Expected branch {BRANCH}")
    baseline = revision(BASE)
    commit = revision(candidate_ref) if candidate_ref else None
    original = git_source(baseline)
    candidate = git_source(commit) if commit else working_source()
    old, new = manifest(original), manifest(candidate)
    baseline_hash, candidate_hash = sha(encoded(old)), sha(encoded(new))
    changes = {p: {"baseline": old.get(p), "candidate": new.get(p)} for p in sorted(set(old) | set(new))
               if old.get(p) != new.get(p)}
    require(changes, "Candidate and baseline app trees are identical")
    report["source"] = {"scope": "app/ including web assets", "branch": BRANCH, "baseline_ref": BASE,
                        "baseline_commit": baseline, "baseline_sha256": baseline_hash, "baseline_files": len(old),
                        "candidate_ref": candidate_ref, "candidate_commit": commit, "candidate_sha256": candidate_hash,
                        "candidate_files": len(new), "candidate_head": revision("HEAD"), "changes": changes}
    with tempfile.TemporaryDirectory(prefix="capy-rehearsal-") as scratch:
        profile = Path(scratch).resolve() / "profile"
        root = profile / "AppData/Local/MyRecall"
        root.mkdir(parents=True)
        install_files(root, original)
        install_files(root, {**fixture_state(False), HISTORY: encoded([LEGACY])})
        helper = SCRIPT.with_name("release_point.ps1")
        recovery = report["encrypted_recovery"] = {"helper_sha256": sha(helper.read_bytes())}
        recovery["point_sha256"] = recovery_action(root, baseline, commit or revision("HEAD"))
        old_state = state_hash(root)
        stages = report["stages"] = {}
        for stage in ("baseline", "candidate", "restored"):
            expected = old_state
            source_hash = baseline_hash
            if stage == "restored":
                recovery["restored_from_sha256"] = recovery_action(root, baseline, commit or revision("HEAD"), restore=True)
                require(recovery["restored_from_sha256"] == recovery["point_sha256"], "Encrypted point changed")
            elif stage == "candidate":
                (root / "app").rename(root.parent / "previous-baseline-app")
                install_files(root, candidate)
                install_files(root, fixture_state(True))
                source_hash = candidate_hash
                expected = dict(old_state, **manifest(fixture_state(True)))
            row = stages[stage] = {"ok": False}
            try:
                row["source_sha256"] = app_hash(root)
                row["state_sha256"] = state_hash(root)
                require(row["source_sha256"] == source_hash and row["state_sha256"] == expected,
                        f"{stage} installed bytes differ from expected source or fixture state")
                row.update(run_stage(root, profile, stage))
                require(app_hash(root) == source_hash and state_hash(root) == expected,
                        f"{stage} source or fixture state changed during smoke")
            except Exception as exc:
                row.update(ok=False, error=str(exc).replace(str(profile), "<fixture>"))
            print(f"{stage}: {'PASS' if row['ok'] else row.get('error', 'FAIL')}", file=sys.stderr)
        report["restored"] = {"source_matches_git": stages["restored"].get("source_sha256") == baseline_hash,
                              "state_matches_snapshot": stages["restored"].get("state_sha256") == old_state,
                              "legacy_history_preserved": stages["restored"].get("state_sha256", {}).get(HISTORY) == old_state[HISTORY]}
        return all(row["ok"] for row in stages.values()) and all(report["restored"].values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-ref", help="Frozen Git commit/ref including new app sources (default: working app sources)")
    parser.add_argument("--record", action="store_true", help="Write qualification/results/rehearsal-m7.json")
    parser.add_argument("--worker", choices=("baseline", "candidate", "restored"), help=argparse.SUPPRESS)
    parser.add_argument("--print-rollback", action="store_true", help="Print the operator PowerShell commands and exit")
    args = parser.parse_args()
    if args.print_rollback:
        print(operator_commands())
        return 0
    if args.worker:
        result = {"ok": False, "checks": {}}
        try:
            smoke(args.worker, result["checks"])
            result["ok"] = True
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}".replace(os.environ["USERPROFILE"], "<fixture>")
        print(json.dumps(result))
        return 0 if result["ok"] else 1
    report = {"operator_rollback": r".\venv\Scripts\python.exe -I -B qualification\release_smoke.py --print-rollback",
              "schema": 1, "fixture": "release-smoke-1", "utc": datetime.now(timezone.utc).isoformat(),
              "runner_sha256": sha(SCRIPT.read_bytes()), "ok": False,
              "coverage": "Loopback HTTP through make_handler in fresh processes, synthetic index and inputs.",
              "limits": ["Native overlay/WebView2, mini window, hotkeys, tray and background services were not launched.",
                         "Windows Hello verifier, UI Automation initialization, microphone, ASR, embeddings and model replies are fixtures.",
                         "For socket-verified models, only the worker's two temporary listeners and executable are registered.",
                         "No production promotion, real model qualification or personal-state recovery was performed."]}
    try:
        report["ok"] = rehearse(report, args.candidate_ref)
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    if args.record:
        with tempfile.NamedTemporaryFile(dir=REPORT.parent, prefix="rehearsal-", suffix=".json", delete=False) as f:
            pending = Path(f.name)
            try:
                f.write(encoded(report) + b"\n")
            except BaseException:
                f.close()
                pending.unlink(missing_ok=True)
                raise
        try:
            pending.replace(REPORT)
        finally:
            pending.unlink(missing_ok=True)
        print(REPORT)
    else:
        print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
