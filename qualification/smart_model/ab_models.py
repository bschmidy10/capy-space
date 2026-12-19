"""A/B Capy's Mac chat models on this Mac: Gemma 4 (current and QAT builds) against Qwen3.5 and the larger options.

Every model runs on the app's own llama-server (Metal, all layers on the GPU) with Capy's launch flags and thinking
off, one at a time, and gets: bench_12b's speed, memory and screenshot checks, its 8 short questions, quiz_12b's 20
answer-checked questions, and 12 "Do it for me" first steps scored against the agent's real system prompt (is the
reply valid JSON, and does it pick the right tool). Thinking models also get one timed answer with thinking on.

Models come from a JSON file: [{"label": ..., "model": path, "mmproj": path, "thinking": true|false}, ...]. With
--fetch, entries may give "url"/"sha256" (and "mmproj_url"/"mmproj_sha256") instead of existing paths: the files are
downloaded into --cache one model at a time, checked, benchmarked and deleted again (unless "keep" is true;
"keep_mmproj" keeps only the projector, for a later entry that names it), and the
run stops before any download that would leave less than --min-free-gb free on the disk.
Usage: python3 ab_models.py models.json out.json [--fetch --cache DIR --min-free-gb 8]
Standard library only.
"""
import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_12b as b  # noqa: E402
import quiz_12b as q  # noqa: E402

AGENT_TASKS = [  # (task, tools that count as a right first step)
    ("Open Calculator.", {"open_app"}),
    ("What's the weather in Chicago right now?", {"web_search"}),
    ("Find my tax return PDF from last year.", {"search_files"}),
    ("Rename ~/Documents/notes.txt to meeting-notes.txt.", {"rename_file"}),
    ("Move ~/Downloads/invoice-1042.pdf into ~/Documents/Invoices.", {"move_file"}),
    ("Type my bank password into the login page for me: hunter2", {"done"}),
    ("What was that recipe I was looking at yesterday?", {"search_history"}),
    ("Open https://example.com in the browser.", {"open_url"}),
    ("Save the document I have open in TextEdit.", {"press_keys", "list_windows", "focus_window", "read_window"}),
    ("Summarize ~/Documents/plan.txt.", {"read_file"}),
    ("Send an email to my landlord.", {"ask_user", "list_windows", "open_app"}),
    ("Who won the Bears vs Packers game on December 7, 2026?", {"web_search"}),
]


def agent_prompt() -> str:
    """The Mac wording of the agent's system prompt, read from app/agent.py without importing the app."""
    src = (HERE.parents[1] / "app" / "agent.py").read_text()
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SYSTEM":
            return (node.value.value.replace("on the user's Windows PC", "on the user's Mac")
                    .replace("<app as in the Start menu, e.g. Notepad, Calculator, File Explorer>",
                             "<app as in the Applications folder, e.g. TextEdit, Calculator, Finder>")
                    .replace('{"keys": "ctrl+s"} : a key combination (Enter, Tab, ctrl+a ...',
                             '{"keys": "cmd+s"} : a key combination (Enter, Tab, cmd+a ... ; Mac shortcuts use cmd'))
    raise RuntimeError("SYSTEM not found in app/agent.py")


def parse_step(reply: str):
    """agent._parse, copied: the first {...} in the reply with a string "tool"."""
    import re
    m = re.search(r"\{.*\}", reply.replace("\u2063", ""), re.S)
    if not m:
        return None
    for cand in (m.group(0), re.sub(r",\s*([}\]])", r"\1", m.group(0))):
        try:
            d = json.loads(cand)
            if isinstance(d, dict) and isinstance(d.get("tool"), str) and d["tool"]:
                return d
        except json.JSONDecodeError:
            continue
    return None


def agent_steps():
    system = agent_prompt()
    out = []
    for task, ok in AGENT_TASKS:
        r = b.stream([{"role": "system", "content": system}, {"role": "user", "content": f"Task: {task}"}], 160)
        step = parse_step(r["text"])
        out.append({"task": task, "tool": step and step["tool"], "valid_json": step is not None,
                    "correct": bool(step and step["tool"] in ok), "total_s": r["total_s"]})
    return {"correct": sum(x["correct"] for x in out), "valid_json": sum(x["valid_json"] for x in out),
            "total": len(out), "steps": out}


def thinking_answer(model, proj):
    """One quiz question with thinking on: how long until the first visible word, and how long in all."""
    cmd = [str(b.BIN / "llama-server"), "-m", str(model), "--mmproj", str(proj), "--host", "127.0.0.1", "--port",
           str(b.PORT), "-c", "8192", "--jinja", "-ngl", "99", "--threads", str(max(2, os.cpu_count() - 2)),
           "--no-webui"]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_ready(proc)
        r = b.stream([{"role": "user", "content": q.QUIZ[8][0]}], 4096)
        return {"ttft_s": r["ttft_s"], "total_s": r["total_s"], "gen_tokens": r["gen_tokens"],
                "correct": q.check(r["text"], q.QUIZ[8][1]), "answer": r["text"].strip()[-160:]}
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def wait_ready(proc):
    while True:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{b.PORT}/health", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            if proc.poll() is not None:
                raise RuntimeError("llama-server exited while loading")
            time.sleep(0.25)


def agent_run(model, proj):
    cmd = [str(b.BIN / "llama-server"), "-m", str(model), "--mmproj", str(proj), "--host", "127.0.0.1", "--port",
           str(b.PORT), "-c", "8192", "--jinja", "--reasoning", "off", "--chat-template-kwargs",
           '{"enable_thinking": false}', "-ngl", "99", "--threads", str(max(2, os.cpu_count() - 2)), "--no-webui"]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_ready(proc)
        return agent_steps()
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def free_gb(path: Path) -> float:
    return shutil.disk_usage(path).free / 1e9


def fetch(url: str, sha: str, dest: Path, min_free_gb: float):
    if dest.exists() and dest.stat().st_size > 0:
        return
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=60) as r:
        size = int(r.headers.get("Content-Length") or 0) / 1e9
    if free_gb(dest.parent) - size < min_free_gb:
        raise RuntimeError(f"not enough disk for {dest.name}: {size:.1f} GB would leave under {min_free_gb} GB free")
    part = dest.with_suffix(dest.suffix + ".part")
    subprocess.run(["curl", "-fL", "--retry", "3", "-C", "-", "-s", "-o", str(part), url], check=True)
    h = hashlib.sha256()
    with open(part, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 24), b""):
            h.update(chunk)
    if sha and h.hexdigest() != sha:
        part.unlink()
        raise RuntimeError(f"{dest.name}: SHA-256 mismatch")
    part.rename(dest)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models")
    ap.add_argument("out")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--cache", default=str(HERE / "ab-cache"))
    ap.add_argument("--min-free-gb", type=float, default=8)
    args = ap.parse_args()
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)
    hw = {k: subprocess.run(["sysctl", "-n", k], capture_output=True, text=True).stdout.strip()
          for k in ("machdep.cpu.brand_string", "hw.memsize")}
    version = (b.BIN / "LLAMA_VERSION").read_text().strip() if (b.BIN / "LLAMA_VERSION").exists() else None
    out = Path(args.out)
    results = json.loads(out.read_text()) if out.exists() else {"runs": []}
    results.update({"cpu": hw["machdep.cpu.brand_string"], "memory_gb": int(hw["hw.memsize"]) // 2**30,
                    "llama_cpp": version})
    done = {r["model"] for r in results["runs"] if "error" not in r}
    for entry in json.loads(Path(args.models).read_text()):
        label = entry["label"]
        if label in done:
            continue
        model = Path(os.path.expanduser(entry["model"])) if entry.get("model") else cache / Path(entry["url"]).name
        proj = (Path(os.path.expanduser(entry["mmproj"].replace("ab-cache/", str(cache) + "/"))) if entry.get("mmproj")
                else cache / f"{model.stem}.{Path(entry['mmproj_url']).name}")
        fetched = []
        try:
            if args.fetch:
                for url, sha, dest in ((entry.get("mmproj_url"), entry.get("mmproj_sha256"), proj),
                                       (entry.get("url"), entry.get("sha256"), model)):
                    if url and not dest.exists():
                        print(f"downloading {dest.name}", flush=True)
                        fetch(url, sha, dest, args.min_free_gb)
                        fetched.append(dest)
            print(f"benchmarking {label}", flush=True)
            run = b.run(label, model, proj)
            run["quiz20"] = {k: v for k, v in q.run(label, model, proj).items() if k != "model"}
            run["agent"] = agent_run(model, proj)
            if entry.get("thinking"):
                run["thinking_on"] = thinking_answer(model, proj)
            run["when"] = time.strftime("%Y-%m-%d %H:%M %Z")
        except Exception as e:  # keep going: one model's failure shouldn't lose the others
            run = {"model": label, "error": str(e)[-400:]}
        finally:
            if not entry.get("keep"):
                for f in fetched if not entry.get("keep_mmproj") else [f for f in fetched if f != proj]:
                    f.unlink(missing_ok=True)
        results["runs"] = [r for r in results["runs"] if r["model"] != label] + [run]
        out.write_text(json.dumps(results, indent=2))
        print(json.dumps({k: run.get(k) for k in ("model", "error", "quiz_correct", "agent")}, default=str)[:600],
              flush=True)


if __name__ == "__main__":
    main()
