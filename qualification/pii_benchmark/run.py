"""Offline synthetic redaction qualification. Run with MyRecall's ARM64 venv."""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FIXTURE = HERE / "fixtures.json"
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "qualification")]
MODEL = Path.home() / ".cache/geniex/models/local/capy-chat-vl/capy-chat-Q4_0.gguf"


def cases():
    result = []
    for name, form, markup in json.loads(FIXTURE.read_text(encoding="utf-8")):
        text, cursor, annotations = "", 0, []
        for m in re.finditer(r"\{(!?)(\w+)\|([^{}]+)\}", markup):
            text += markup[cursor:m.start()]
            annotations.append((len(text), len(text) + len(m[3]), m[2], bool(m[1])))
            text += m[3]
            cursor = m.end()
        text += markup[cursor:]
        assert "{" not in text and "}" not in text
        result.append((name, form, text, annotations))
    return result


def rules(text):
    import shieldredaction as shield
    spans = [(a, b) for a, b, _ in shield.redact.find(text)] + list(shield._patterns(text))
    return [(a, b, "rule") for a, b in spans]


def gemma(stack, kind):
    import model_episodes
    import shieldredaction as shield
    from trustedlocal import _server_identity
    if not MODEL.is_file():
        raise FileNotFoundError("Installed Gemma GGUF unavailable")
    base, model, load_s = stack.enter_context(model_episodes.model_server(kind, MODEL))
    from urllib.parse import urlsplit
    port = urlsplit(base).port
    allowed = {ROOT.parent / "GenieX CLI/geniex.exe", ROOT / "bin/llama-server.exe"}
    meta = {"model": model, "gguf": MODEL.name, "server_start_s": load_s, "requested_device": kind}

    def detect(text):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
        try:
            conn.connect()
            pid, exe = _server_identity(conn.sock)
            if exe not in allowed or "gemma" not in model.lower():
                raise RuntimeError("Unexpected local model server")
            meta.update(engine=exe.name, pid=pid)
            if "runtime" not in meta:
                # GenieX reports device allocation in its versioned response timings when available.
                meta["runtime"] = "GenieX NPU requested; graph placement unverified" if kind == "npu" else "llama.cpp CPU (-ngl 0)"
            payload = {"model": model, "messages": [{"role": "user", "content": shield._QUESTION + json.dumps(text, ensure_ascii=False)}],
                       "temperature": 0, "max_tokens": 650, "stream": False}
            conn.request("POST", "/v1/chat/completions", json.dumps(payload).encode(), {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"Local Gemma HTTP {response.status}")
            raw = json.load(response)["choices"][0]["message"]["content"]
        finally:
            conn.close()
        spans = []
        for phrase in shield._literals(raw, text):
            spans.extend((m.start(), m.end(), "gemma") for m in re.finditer(re.escape(phrase), text))
        return spans
    return detect, meta


def quantiles(numbers):
    a = sorted(numbers)
    if not a:
        return {"n": 0}
    def percentile(p):
        pos = p * (len(a) - 1)
        i = int(pos)
        return round(a[i] + (a[min(i+1, len(a)-1)]-a[i]) * (pos-i), 4)
    return {"n": len(a), "p50_ms": percentile(.50), "p95_ms": percentile(.95)}


def worker(args):
    suite = cases()
    with ExitStack() as stack:
        if args.engine == "rules":
            import shieldredaction
            detect, meta = rules, {"implementation": "redact.find plus shieldredaction._patterns"}
        elif args.engine.startswith("gemma"):
            detect, meta = gemma(stack, "npu" if args.engine == "gemma" else "cpu")
        else:
            import gliner_local as gl
            detect = gl.Detector(HERE / "assets")
            meta = {"providers": detect.session.get_providers(), "threshold": gl.THRESHOLD,
                    "labels": gl.LABELS, "threads": 4, "ort_version": gl.ort.__version__}
        first = detect(suite[0][2])
        # Timestamp before accuracy passes or shutdown and use the parent's monotonic clock.
        first_done = time.perf_counter_ns()
        rows, warm = [], []
        for rep in range(args.warm):
            shuffled = suite.copy()
            random.Random(81 + rep).shuffle(shuffled)
            for name, form, text, annotations in shuffled:
                begin = time.perf_counter_ns()
                error = None
                try:
                    spans = detect(text)
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    # Score malformed model replies as no protection, and count them explicitly.
                    error, spans = type(exc).__name__, []
                ms = (time.perf_counter_ns() - begin) / 1e6
                warm.append({"case": name, "round": rep, "ms": ms, "error": error})
                if rep == 0:
                    if any(not (0 <= a < b <= len(text)) for a,b,_ in spans):
                        raise ValueError("Detector returned invalid offsets")
                    if args.engine == "rules":
                        assert shieldredaction._mask(text, [(a,b) for a,b,_ in spans]) == shieldredaction.sanitize_text(text)
                    rows.append({"case": name, "spans": spans, "error": error})
        return {"first_ns": first_done, "first_spans": first, "meta": meta, "warm": warm, "rows": rows}


def score(rows):
    lookup = {r["case"]: r for r in rows}
    by_class = defaultdict(Counter)
    by_form = defaultdict(Counter)
    total = Counter()
    details = []
    for name, form, text, annotations in cases():
        pred = lookup[name]
        hidden = set()
        for a, b, _ in pred["spans"]:
            hidden.update(range(a,b))
        gold = set()
        missed, false = [], []
        for a,b,label,keep in annotations:
            indices = set(range(a,b))
            counts = Counter()
            if keep:
                over = bool(indices & hidden)
                counts.update(controls=1, false_controls=int(over))
                if over:
                    false.append([label,text[a:b]])
            else:
                gold.update(indices)
                complete = indices <= hidden
                partial = bool(indices & hidden) and not complete
                counts.update(sensitive=1, covered=int(complete), missed=int(not complete), partial=int(partial))
                if not complete:
                    missed.append([label,text[a:b], "partial" if partial else "miss"])
            by_class[label].update(counts)
            by_form[form].update(counts)
            total.update(counts)
        outside = hidden - gold
        over = sorted(i for i in outside if not text[i].isspace())
        total.update(extra_chars=len(over), extra_cases=int(bool(over)), errors=int(bool(pred["error"])))
        details.append(dict(case=name, form=form, missed=missed, false_controls=false,
                            extra_chars=len(over), error=pred["error"], predictions=pred["spans"]))
    return dict(total=total, classes=dict(sorted(by_class.items())), forms=by_form, cases=details)


def run(args):
    resultdir = HERE / "results"
    resultdir.mkdir(exist_ok=True)
    dest = resultdir / (args.engine + ".json")
    cold = []
    for trial in range(args.cold):
        final = trial == args.cold - 1
        cmd = [sys.executable, "-B", str(Path(__file__).resolve()), args.engine, "--worker",
               "--warm", str(args.warm if final else 0)]
        started = time.perf_counter_ns()
        proc = subprocess.run(cmd, capture_output=True, timeout=1800, env=dict(os.environ, PYTHONUTF8="1",
                              HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", LLAMA_ARG_OFFLINE="1"))
        if proc.returncode:
            raise RuntimeError(proc.stderr.decode(errors="replace")[-2500:])
        row = json.loads(proc.stdout)
        cold.append((row["first_ns"] - started)/1e6)
        print(f"{args.engine} fresh worker {trial+1}/{args.cold}: {cold[-1]:.1f} ms", flush=True)
    results = {"engine":args.engine, "fixture_sha256":hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
               "metadata":row["meta"], "cold":quantiles(cold), "cold_samples_ms":cold,
               "warm":quantiles([r["ms"] for r in row["warm"]]), "warm_samples":row["warm"],
               "scoring":score(row["rows"])}
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(results, indent=2, ensure_ascii=False),encoding="utf-8")
    tmp.replace(dest)
    print(json.dumps({k:results[k] for k in ("engine","cold","warm")}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=["rules","gliner","gemma","gemma-cpu"])
    parser.add_argument("--cold", type=int, default=5)
    parser.add_argument("--warm", type=int, default=1)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.cold < 1 or args.warm < (0 if args.worker else 1):
        parser.error("Use positive sample counts")
    if args.worker:
        print(json.dumps(worker(args)))
    else:
        run(args)
