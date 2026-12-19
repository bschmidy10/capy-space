"""Compare Capy's standard Mac chat model (Gemma 4 E4B Q4_0) with Gemma 4 12B Q4_0 on this Mac.

Runs the app's own llama-server (Metal, all layers on the GPU) with Capy's launch flags, one model at a time, and
records: load time, resident memory, prompt and generation speed, time to first token, a screenshot question
(vision projector) and a small set of questions with checkable answers. Standard library only.
Usage: python3 bench_12b.py <out.json>   (after install-mac.sh --smart-model-only; set SMART_DIR to use other copies)
Results from an M3 Pro with 36 GB are in results-m3pro-36gb.json.
"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = Path("/Applications/Capy Space.app/Contents/Resources/capy/bin")
SMART = Path(os.environ.get("SMART_DIR") or Path(os.environ.get("MYRECALL_ROOT") or
             Path.home() / "Library/Application Support/MyRecall") / "models/chat-12b")
LOGS = Path(os.environ.get("TMPDIR", "/tmp"))
CHAT = Path.home() / ".cache/geniex/models/local/capy-chat-vl"
MODELS = {
    "Gemma 4 E4B Q4_0 (standard)": (CHAT / "capy-chat-Q4_0.gguf", CHAT / "capy-chat-mmproj-Q8_0.gguf"),
    "Gemma 4 12B Q4_0": (SMART / "gemma-4-12b-it-Q4_0.gguf", SMART / "mmproj-gemma-4-12b-it-F16.gguf"),
}
PORT = 18871

QUESTIONS = [  # (prompt, substrings any of which counts as correct, lowercased)
    ("A bat and a ball cost $1.10 in total. The bat costs $1.00 more than the ball. How much is the ball? "
     "Answer with just the amount.", ["0.05", "5 cents", "five cents"]),
    ("If it takes 5 machines 5 minutes to make 5 widgets, how many minutes would 100 machines take to make 100 "
     "widgets? Answer with just the number.", ["5"]),
    ("I have a meeting at 3:40 PM that lasts 95 minutes. What time does it end? Answer with just the time.",
     ["5:15"]),
    ("Which is larger, 9.11 or 9.9? Answer with just the number.", ["9.9"]),
    ("Sort these words alphabetically and reply with them comma-separated: pear, apple, mango, banana, cherry.",
     ["apple, banana, cherry, mango, pear"]),
    ("A file is 3.5 GB. My disk has 12,800 MB free. After copying the file twice, how many MB are free? Use 1 GB = "
     "1024 MB. Answer with just the number.", ["5632"]),
    ("Tom is older than Ann. Ann is older than Raj. Raj is older than Lee. Who is the second youngest? "
     "Answer with just the name.", ["raj"]),
    ("Extract the date from this note and write it as YYYY-MM-DD: 'Dentist moved to the 3rd of March 2027, 9am.'",
     ["2027-03-03"]),
]


def post(path, body, timeout=600):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def stream(messages, max_tokens=256):
    """Time to first token and the whole answer, streamed like Capy's chat."""
    body = {"messages": messages, "max_tokens": max_tokens, "temperature": 0, "stream": True,
            "stream_options": {"include_usage": True}}
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    start = time.perf_counter(); first = None; text = []; timings = None
    with urllib.request.urlopen(req, timeout=600) as r:
        for raw in r:
            line = raw.decode().strip()
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            chunk = json.loads(line[6:])
            timings = chunk.get("timings") or timings
            for choice in chunk.get("choices") or []:
                piece = (choice.get("delta") or {}).get("content")
                if piece:
                    first = first or time.perf_counter()
                    text.append(piece)
    end = time.perf_counter()
    return {"ttft_s": round((first or end) - start, 3), "total_s": round(end - start, 3), "text": "".join(text),
            "prompt_tok_s": timings and round(timings.get("prompt_per_second", 0), 1),
            "gen_tok_s": timings and round(timings.get("predicted_per_second", 0), 1),
            "gen_tokens": timings and timings.get("predicted_n")}


def rss_mb(pid):
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return round(int(out or 0) / 1024)


def footprint_mb(pid):
    out = subprocess.run(["footprint", "-p", str(pid)], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if "phys_footprint:" in line:
            v, unit = line.split("phys_footprint:")[1].split()[:2]
            return round(float(v) * (1024 if unit.upper().startswith("G") else 1))
    return None


def screenshot():
    """A synthetic invoice window (invoice.png, made for this test), never the real screen."""
    shot = HERE / "invoice.png"
    return shot if shot.exists() else None


def run(label, model, proj):
    cmd = [str(BIN / "llama-server"), "-m", str(model), "--mmproj", str(proj), "--host", "127.0.0.1", "--port",
           str(PORT), "-c", "8192", "--jinja", "--reasoning", "off", "--chat-template-kwargs",
           '{"enable_thinking": false}', "-ngl", "99", "--threads", str(max(2, os.cpu_count() - 2)), "--no-webui"]
    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(LOGS / f"server-{model.stem}.log", "w"))
    try:
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as r:
                    if r.status == 200:
                        break
            except Exception:
                if proc.poll() is not None:
                    raise RuntimeError(f"{label}: server exited, see {LOGS}/server-{model.stem}.log")
                time.sleep(0.25)
        load = round(time.perf_counter() - t0, 2)
        repo_bench = subprocess.run([sys.executable, str(HERE.parent / "model_bench.py"), "--port", str(PORT), "--model",
                                     "capy", "--label", label, "--runs", "3"], capture_output=True, text=True)
        repo_bench = json.loads(repo_bench.stdout) if repo_bench.returncode == 0 else {"error": repo_bench.stderr[-400:]}
        stream([{"role": "user", "content": "Say hi."}], 8)  # warm-up
        long_prompt = ("Summarize the following notes in three bullet points.\n\n" +
                       (Path(__file__).read_text() * 2)[:9000])
        speed = stream([{"role": "user", "content": long_prompt}], 200)
        short = stream([{"role": "user", "content": "In two sentences, what is a capybara?"}], 120)
        mem_loaded = {"rss_mb": rss_mb(proc.pid), "footprint_mb": footprint_mb(proc.pid)}
        answers = []
        for q, ok in QUESTIONS:
            r = stream([{"role": "user", "content": q}], 64)
            answers.append({"q": q[:60], "answer": r["text"].strip()[:120],
                            "correct": any(o in r["text"].lower().replace("$", "") for o in ok), "total_s": r["total_s"]})
        vision = None
        shot = screenshot()
        if shot:
            b64 = base64.b64encode(shot.read_bytes()).decode()
            vision = stream([{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                {"type": "text", "text": "This is a screenshot. What is the total due, and who is it billed to? One short sentence."}]}], 80)
            vision["text"] = vision["text"].strip()[:200]
            vision["correct"] = "382.50" in vision["text"] and "harbor" in vision["text"].lower()
        mem_peak = {"rss_mb": rss_mb(proc.pid), "footprint_mb": footprint_mb(proc.pid)}
        return {"model": label, "file_mb": round(model.stat().st_size / 2**20), "load_s": load,
                "long_prompt": {k: speed[k] for k in ("ttft_s", "total_s", "prompt_tok_s", "gen_tok_s", "gen_tokens")},
                "short_answer": {k: short[k] for k in ("ttft_s", "total_s", "gen_tok_s", "gen_tokens")},
                "memory_after_load": mem_loaded, "memory_after_vision": mem_peak,
                "quiz_correct": sum(a["correct"] for a in answers), "quiz_total": len(answers), "quiz": answers,
                "vision": vision, "model_bench": repo_bench}
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def main():
    hw = {k: subprocess.run(["sysctl", "-n", k], capture_output=True, text=True).stdout.strip()
          for k in ("machdep.cpu.brand_string", "hw.memsize")}
    power = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout.splitlines()[:1]
    version = (BIN / "LLAMA_VERSION").read_text().strip() if (BIN / "LLAMA_VERSION").exists() else None
    results = {"when": time.strftime("%Y-%m-%d %H:%M %Z"), "cpu": hw["machdep.cpu.brand_string"],
               "memory_gb": int(hw["hw.memsize"]) // 2**30, "power": power, "llama_cpp": version, "runs": []}
    for label, (model, proj) in MODELS.items():
        results["runs"].append(run(label, model, proj))
        print(json.dumps(results["runs"][-1], indent=1), flush=True)
    Path(sys.argv[1]).write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
