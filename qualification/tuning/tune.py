#!/usr/bin/env python3
"""Try prompt, sampling and llama-server settings on the questions in cases.py and compare the answers and timings.

    python3 tune.py build --variant now --out now.json          # the requests Capy sends, with a variant's changes
    python3 tune.py run now.json --server ... --model ... --mmproj ... --out result.json [--runs 3] [--flags "..."]
    python3 tune.py build --chat --out chat.json                # one chat, for first-word times
    python3 tune.py speed chat.json --server ... --model ... --mmproj ...
    python3 tune.py report result.json [result2.json ...]

build needs a Capy checkout and its Python packages; run and speed need only the standard library, so the requests can
be built once and run on another machine. run starts its own llama-server on a spare port and stops it afterwards.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import statistics
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
PORT = 18872
BASE_FLAGS = ["-c", "8192", "--jinja", "--reasoning", "off", "--chat-template-kwargs", '{"enable_thinking": false}',
              "-ngl", "99", "--no-webui"]


# ---------------------------------------------------------------------------------------------- the requests Capy sends
def build(variant: str, chat: bool = False) -> list:
    sys.path.insert(0, str(HERE))
    import cases
    import variants
    if chat:
        return variants.chat()
    v = variants.VARIANTS[variant]
    out = []
    for case in cases.CASES:
        body = variants.request(case, v, cases)
        out.append({"id": case["id"], "half": case["half"], "kind": case["kind"], "check": case["check"], "body": body})
    return out


# ---------------------------------------------------------------------------------------------- checks
def norm(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u202f", " ").replace("\u00a0", " ").replace("**", "").lower()
    return re.sub(r"\s+", " ", text).strip()


def step(reply: str):
    m = re.search(r"\{.*\}", reply, re.S)
    try:
        d = json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        return None
    return d if isinstance(d, dict) and isinstance(d.get("tool"), str) and isinstance(d.get("args", {}), dict) else None


def problems(check: dict, answer: str) -> list:
    text, bad = norm(answer), []
    if not text:
        return ["empty"]
    if "tool" in check:
        s = step(answer)
        if not s:
            return ["not a tool call"]
        if s["tool"] not in check["tool"]:
            return [f"chose {s['tool']}"]
        if check.get("arg") and check["arg"] not in json.dumps(s.get("args", {})):
            return [f"wrong target {s.get('args')}"]
        return []
    if "choice" in check:
        m = re.search(r'\{\s*"choice"\s*:\s*(\d+)\s*\}', answer)
        return [] if m and int(m[1]) == check["choice"] else [f"chose {m[1] if m else answer[:40]}"]
    bad += [f"missing {x}" for x in check.get("all", []) if x.lower() not in text]
    if check.get("any") and not any(x.lower() in text for x in check["any"]):
        bad.append("none of " + " / ".join(check["any"][:3]))
    bad += [f"says {x}" for x in check.get("none", []) if x.lower() in text]
    if check.get("words") and len(text.split()) > check["words"]:
        bad.append(f"{len(text.split())} words (max {check['words']})")
    return bad


# ---------------------------------------------------------------------------------------------- running
class Server:
    def __init__(self, args, flags):
        cmd = [args.server, "-m", args.model, "--host", "127.0.0.1", "--port", str(PORT), *BASE_FLAGS,
               "--threads", str(max(2, (os.cpu_count() or 4) - 2))]
        if args.mmproj:
            cmd += ["--mmproj", args.mmproj]
        self.cmd = cmd + flags

    def __enter__(self):
        self.proc = subprocess.Popen(self.cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        while True:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=2)
                conn.request("GET", "/health")
                if conn.getresponse().status == 200:
                    return self
            except OSError:
                pass
            if self.proc.poll() is not None:
                raise SystemExit("llama-server exited while loading: " + shlex.join(self.cmd))
            time.sleep(0.2)

    def __exit__(self, *_):
        self.proc.terminate()
        self.proc.wait(30)


def ask(body: dict) -> dict:
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=300)
    started, first, text, timings = time.perf_counter(), None, [], {}
    conn.request("POST", "/v1/chat/completions", json.dumps({**body, "stream": True}),
                 {"Content-Type": "application/json"})
    r = conn.getresponse()
    if r.status != 200:
        raise RuntimeError(f"HTTP {r.status}: {r.read()[:300]!r}")
    for raw in r:
        line = raw.decode("utf-8", "ignore").strip()
        if not line.startswith("data:") or line.endswith("[DONE]"):
            continue
        d = json.loads(line[5:])
        timings = d.get("timings") or timings
        delta = d["choices"][0].get("delta", {}).get("content") if d.get("choices") else None
        if delta:
            first = first or time.perf_counter() - started
            text.append(delta)
    conn.close()
    return {"text": "".join(text), "first": round(first or 0, 3), "total": round(time.perf_counter() - started, 3),
            "read": timings.get("prompt_n"), "wrote": timings.get("predicted_n"),
            "tok_s": round(timings.get("predicted_per_second") or 0, 1)}


def run(args):
    items = json.loads(Path(args.requests).read_text())
    if args.half:
        items = [i for i in items if i["half"] == args.half]
    results = []
    with Server(args, shlex.split(args.flags)):
        ask({"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1})
        for n in range(args.runs):
            for item in items:
                r = ask({**item["body"], "seed": 100 + n})
                results.append({"id": item["id"], "half": item["half"], "kind": item["kind"], "run": n,
                                "problems": problems(item["check"], r["text"]), **r})
    Path(args.out).write_text(json.dumps({"label": args.label or Path(args.requests).stem, "flags": args.flags,
                                          "results": results}, indent=1, ensure_ascii=False))
    report([args.out], args.verbose)


def report(paths, verbose=False, checks=None):
    for p in paths:
        d = json.loads(Path(p).read_text())
        rows = d["results"]
        if checks:  # judge saved answers again, with the checks in this checkout's cases.py
            rows = [{**r, "problems": problems(checks[r["id"]], r["text"])} for r in rows if r["id"] in checks]
        cell = lambda xs: f"{sum(not x['problems'] for x in xs)}/{len(xs)}"  # noqa: E731
        kinds = list(dict.fromkeys(r["kind"] for r in rows))
        print(f"{d['label']} {d['flags']}: {cell(rows)}  dev {cell([r for r in rows if r['half'] == 'dev'])}  "
              f"held {cell([r for r in rows if r['half'] == 'held'])} | "
              + "  ".join(f"{k} {cell([r for r in rows if r['kind'] == k])}" for k in kinds)
              + f" | first {statistics.median(r['first'] for r in rows):.2f}s total "
                f"{statistics.median(r['total'] for r in rows):.2f}s wrote {sum(r['wrote'] or 0 for r in rows)}")
        if verbose:
            for i in dict.fromkeys(r["id"] for r in rows):
                bad = [r for r in rows if r["id"] == i and r["problems"]]
                if bad:
                    print(f"  {i} x{len(bad)}: {bad[0]['problems']} <- {bad[0]['text'][:260]!r}")


def speed(args):
    """One chat, a question at a time, with the model's own answers as its history: how much of it llama.cpp reads
    again for each message, and how long the first word takes."""
    replies = []
    with Server(args, shlex.split(args.flags)):
        for label, body in json.loads(Path(args.requests).read_text()):
            past = iter(replies)
            for message in body["messages"]:
                if message["content"] is None:
                    message["content"] = next(past)
            r = ask({**body, "seed": 1})
            if body["max_tokens"] > 1:
                replies.append(r["text"])
            print(f"  {label:<12} read {r['read'] or 0:>5} tok  first word {r['first']:.2f}s  total {r['total']:.2f}s",
                  flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--variant", default="now")
    b.add_argument("--chat", action="store_true", help="the chat for speed, instead of the questions for run")
    b.add_argument("--out", required=True)
    for name in ("run", "speed"):
        r = sub.add_parser(name)
        r.add_argument("requests")
        r.add_argument("--server", required=True)
        r.add_argument("--model", required=True)
        r.add_argument("--mmproj", default="")
        r.add_argument("--flags", default="")
        if name == "run":
            r.add_argument("--out", required=True)
            r.add_argument("--runs", type=int, default=3)
            r.add_argument("--half", choices=("dev", "held"))
            r.add_argument("--label", default="")
            r.add_argument("--verbose", action="store_true")
    p = sub.add_parser("report")
    p.add_argument("results", nargs="+")
    p.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    if args.cmd == "build":
        Path(args.out).write_text(json.dumps(build(args.variant, args.chat), indent=1, ensure_ascii=False))
    elif args.cmd == "run":
        run(args)
    elif args.cmd == "speed":
        speed(args)
    else:
        sys.path.insert(0, str(HERE))
        import cases
        report(args.results, args.verbose, {c["id"]: c["check"] for c in cases.CASES})


if __name__ == "__main__":
    main()
