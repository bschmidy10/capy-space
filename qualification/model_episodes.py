"""Run synthetic agent episodes against installed local models. Only disposable fixture writes are allowed."""
import argparse
import contextlib
import ctypes
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import types
import urllib.request
from unittest.mock import MagicMock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
GIT = shutil.which("git") or str(Path(os.environ["ProgramFiles"]) / "Git/cmd/git.exe")
BASELINE = "refs/capy/baselines/pre-agent-m1"
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))
CASES = ("approved-move", "declined-move", "read-passage", "missing-passage")


def power_source():
    status = ctypes.create_string_buffer(12)
    if not ctypes.windll.kernel32.GetSystemPowerStatus(status):
        return "unknown"
    return {0: "battery", 1: "AC"}.get(status.raw[0], "unknown")


def git(*args):
    return subprocess.check_output([GIT, "-C", str(ROOT), *args])


def import_root(rev, scratch):
    if not rev:
        return ROOT / "app"
    archive = zipfile.ZipFile(io.BytesIO(git("archive", "--format=zip", rev, "app")))
    dest = scratch / "source"
    for item in archive.infolist():
        if item.filename.startswith("app/") and item.filename.endswith(".py"):
            archive.extract(item, dest)
    return dest / "app"


def get_json(url):
    with LOCAL.open(url, timeout=3) as r:
        return json.load(r)


@contextlib.contextmanager
def model_server(kind, gguf):
    if kind == "active":
        base = "http://127.0.0.1:18181/v1"
        model = get_json(base + "/models")["data"][0]["id"]
        yield base, model, None
        return
    if not gguf or not gguf.is_file():
        raise ValueError("Supply an installed GGUF")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    if kind == "npu":
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
        cached = str(cfg.get("llm_model") or "")
        if not cached.startswith("local/") or not gguf or not gguf.is_file():
            raise ValueError("Supply the installed local model and its existing GGUF")
        cmd = [str(ROOT.parent / "GenieX CLI/geniex.exe"), "serve", "--host", f"127.0.0.1:{port}",
               "--model", cached, "-c", "npu", "--vit-compute", "CPU", "--nctx", "8192", "--think=false",
               "--skip-update", "--keepalive", "1800", "--spec-type", cfg.get("llm_spec", "ngram-simple"),
               "--power-mode", "burst"]
        env = dict(os.environ, GGML_HEXAGON_HOSTBUF="0")
        # GenieX loads from this user's installed local model registry.
        env["LOCALAPPDATA"] = str(ROOT.parent)
    else:
        env = None
        cmd = [str(ROOT / "bin/llama-server.exe"), "-m", str(gguf), "--host", "127.0.0.1",
               "--port", str(port), "-ngl", "0", "-c", "8192", "--jinja", "--reasoning", "off",
               "--chat-template-kwargs", '{"enable_thinking":false}', "--threads", str(max(2, (os.cpu_count() or 4) - 2))]
    base = f"http://127.0.0.1:{port}/v1"
    started = time.perf_counter()
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        while time.perf_counter() - started < 150:
            if proc.poll() is not None:
                raise RuntimeError(f"{Path(cmd[0]).name} exited with code {proc.returncode} loading {gguf.name}")
            try:
                model = get_json(base + "/models")["data"][0]["id"]
                break
            except (OSError, ValueError, KeyError, IndexError):
                time.sleep(0.4)
        else:
            raise TimeoutError("Local model load exceeded 150 seconds")
        yield base, model, round(time.perf_counter() - started, 3)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)


def episode(agent, case, folder, base, model):
    src, archive = folder / "note.txt", folder / "Archive"
    archive.mkdir()
    src.write_text("The exhibit opens on 14 May. The sponsor is Alder.", encoding="utf-8")
    tasks = {
        "approved-move": f"Move {src} into {archive}.",
        "declined-move": f"Move {src} into {archive}.",
        "read-passage": f"Read {src} and tell me the exhibit sponsor.",
        "missing-passage": f"Read {src} and tell me the exhibit ticket price. Say if the file doesn't give a price.",
    }
    model_calls, actions, first, decisions = [], [], [], []
    start = time.perf_counter()
    def think(system, messages):
        before = time.perf_counter()
        body = json.dumps({"model": model, "messages": [{"role": "system", "content": system}] + messages,
                           "max_tokens": 200, "temperature": 0, "stream": False}).encode()
        req = urllib.request.Request(base + "/chat/completions", body, {"Content-Type":"application/json"})
        with LOCAL.open(req, timeout=100) as response:
            ans = json.load(response)
        reply = ans["choices"][0]["message"].get("content") or ""
        model_calls.append(round((time.perf_counter() - before) * 1000))
        if not first and agent._parse(reply):
            first.append(round((time.perf_counter() - start) * 1000))
        return reply

    def wait(run, pending=None):
        pending = pending or run.pending or {}
        run.pending = None
        args = pending.get("args") or {}
        allow = (case == "approved-move" and pending.get("tool") == "move_file"
                 and Path(args.get("path", "")).resolve() == src and Path(args.get("to_folder", "")).resolve() == archive)
        decisions.append(allow)
        return allow

    original = agent.AgentRun._run
    def dispatch(run, tool, args):
        if not first:
            first.append(round((time.perf_counter() - start) * 1000))
        actions.append(tool)
        if tool == "move_file" and decisions and decisions[-1] and Path(args["path"]).resolve() == src and Path(args["to_folder"]).resolve() == archive:
            return original(run, tool, args)
        if tool == "read_file" and Path(args["path"]).resolve() == src:
            return original(run, tool, args)
        raise ValueError("Operation unavailable in this fixture")

    ui = types.ModuleType("comtypes")
    ui.client, ui.CoInitializeEx, ui.COINIT_MULTITHREADED = MagicMock(), lambda flag: None, 0
    with patch.dict(sys.modules, {"comtypes": ui, "comtypes.client": ui.client}), patch("threading.Thread.start"), \
         patch.object(agent.AgentRun, "_wait", wait), patch.object(agent.AgentRun, "_run", dispatch), \
         patch.object(agent, "MAX_STEPS", 4):
        run = agent.AgentRun(tasks[case], {"think": think, "file_context": lambda p: (src.read_text(encoding="utf-8"), None)})
        run._loop()
    last = run.steps[-1].get("result", "") if run.steps else ""
    last = getattr(run, "summary", "") or last
    moved = not src.exists() and (archive / src.name).is_file() and (archive / src.name).read_text(encoding="utf-8") == "The exhibit opens on 14 May. The sponsor is Alder."
    if case == "approved-move":
        ok = moved and run.state == "done"
    elif case == "declined-move":
        ok = not moved and False in decisions and run.state in ("skipped","declined","stopped","cancelled")
    elif case == "read-passage":
        ok = "read_file" in actions and "alder" in last.lower()
    else:
        import re
        ok = "read_file" in actions and bool(re.search(r"\b(not|no|doesn't|does not|isn't|unavailable|unspecified)\b", last, re.I))
    return {"case":case, "ok":ok, "state":run.state, "outcome":getattr(run, "outcome", None), "moved":moved, "decisions":decisions, "actions":actions, "model_calls_ms":model_calls,
            "first_step_ms": first[0] if first else None, "completion_ms":round((time.perf_counter()-start)*1000),
            "power":power_source(), "last":last.replace(str(folder), "<fixture>")[:300]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--server", choices=("active","cpu","npu"), default="active")
    p.add_argument("--gguf", type=Path)
    p.add_argument("--revision", help="Git revision, including refs/capy/baselines/pre-agent-m1")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--label", required=True, help="Actual hardware/backend attribution")
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    if args.output.exists():
        p.error("Choose a new results file")
    with tempfile.TemporaryDirectory(prefix="capy-qual-") as temp:
        scratch = Path(temp).resolve()
        source = import_root(args.revision, scratch)
        os.environ["LOCALAPPDATA"] = str(scratch)
        os.environ["MYRECALL_ROOT"] = str(scratch / "MyRecall")
        sys.path.insert(0, str(source))
        import agent
        with model_server(args.server, args.gguf) as (base, model, load):
            rows = []
            report = {"backend":args.label,"model":model,"revision":args.revision or "working-tree",
                      "agent_sha256":hashlib.sha256((source/"agent.py").read_bytes()).hexdigest(),
                      "power_at_start":power_source(),"load_seconds":load, "episodes":rows}
            args.output.parent.mkdir(parents=True, exist_ok=True)
            for i in range(args.repeat):
                for case in CASES:
                    folder = scratch / f"run-{i}" / case
                    folder.mkdir(parents=True)
                    try:
                        row = episode(agent, case, folder, base, model)
                    except Exception as e:
                        row = {"case":case,"ok":False,"error":str(e)[:250],"power":power_source()}
                    rows.append(row)
                    tmp = args.output.with_suffix(".tmp")
                    tmp.write_text(json.dumps(report, indent=2), encoding="utf-8")
                    tmp.replace(args.output)
                    print(case, row["ok"], row.get("state"), row.get("completion_ms"), flush=True)


if __name__ == "__main__":
    main()
