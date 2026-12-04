"""Offline, Windows-only Capy Find embedding comparison. Run with the project's venv and -B."""
from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import random
import socket
import statistics
import subprocess
import sys
import threading
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import embedfmt
import trustedlocal

MODELS = ("embeddinggemma-300M-Q8_0.gguf", "embeddinggemma-2-Q8_0.gguf")
EXE = ROOT / "bin" / "llama-server.exe"
OUTPUT = ROOT / "qualification/results/utilities-embedding-comparison.json"
FLAGS = ["--embedding", "--pooling", "mean", "--host", "127.0.0.1", "-c", "2048",
         "-b", "2048", "-ub", "2048", "--threads", "3", "--offline", "--no-webui"]

# Each entry is a synthetic file stem plus one passage. A query has exactly one
# intended file, fixed before either server is started. Blank queries are distractors.
CASES = [
    ("leaveA", "Going home: Birth parents can split paid leave into two blocks within the first year.", "paraphrase", "Where does it say I can divide my time off after having a baby?"),
    ("leaveB", "Leave handbook 2024: Family caregivers may take six paid weeks to support a relative.", "year_detail", "Find the 2024 allowance for looking after a sick relative."),
    ("leaveC", "Family guide: Adoptive parents receive a placement stipend for school supplies.", "cross_language", "¿Qué ayuda cubre los materiales escolares cuando adoptamos a un niño?"),
    ("leaveD", "Leave handbook 2025: Family caregivers may take eight paid weeks to support a relative.", "", ""),
    ("trainA", "Fare notes: Passengers who miss the last connecting train can claim an overnight room.", "paraphrase", "Which note says the railway pays for a hotel if my connection is gone?"),
    ("trainB", "Valley timetable 2025: Sunday trains depart from Bay Four during track repairs.", "year_detail", "Which Sunday platform does the 2025 Valley schedule list?"),
    ("trainC", "Billets vélo: Un emplacement pour bicyclette doit être réservé avant de monter dans le train.", "cross_language", "Which file explains reserving space on the train for my bicycle?"),
    ("trainD", "Valley timetable 2026: Sunday trains depart from Bay Seven during track repairs.", "", ""),
    ("waterA", "Facilities memo: A floating sensor closes the basement inlet when the sump fills.", "paraphrase", "Where is the description of how rising water shuts off the basement supply?"),
    ("waterB", "Water checks: East Annex drinking fountains are sampled for lead every April.", "year_detail", "Which schedule covers lead sampling at the east annex fountains?"),
    ("waterC", "Stormwater map: Roof runoff drains into the buried cistern behind the pottery studio.", "cross_language", "Wo wird das Regenwasser vom Dach der Töpferei gesammelt?"),
    ("waterD", "Water checks: West Annex drinking fountains are sampled for lead every September.", "", ""),
    ("kitA", "Tool library: Worn saw blades can be exchanged without returning the entire kit.", "paraphrase", "Can I swap out just the dull cutting part of a borrowed saw?"),
    ("kitB", "Repair fund 2024: The tool library budget assigned 350 credits to damaged drills.", "year_detail", "Find the 2024 allocation for fixing the lending library's drills."),
    ("kitC", "Manual de préstamo: Las llaves dinamométricas deben devolverse con su certificado de calibración.", "cross_language", "What paperwork has to come back with a borrowed torque wrench?"),
    ("kitD", "Repair fund 2023: The tool library budget assigned 250 credits to damaged drills.", "", ""),
    ("marketA", "Stallholder notes: A substitute seller must bring a signed letter from the permit holder.", "paraphrase", "Which file explains how someone else can run my market booth for a day?"),
    ("marketB", "Vendor map 2026: Frozen goods enter via the north gate on market mornings.", "year_detail", "Which entrance is for frozen deliveries on the 2026 market map?"),
    ("marketC", "Vendor map 2025: Frozen goods enter via the east gate on market mornings.", "year_detail", "Find last year's map labeled 2025 for bringing frozen goods to the market."),
    ("marketD", "Vendor map 2026: Dry goods enter via the east gate on market mornings.", "", ""),
    ("stageA", "House operations: A vibrating pager alerts the stage crew when the curtain is stuck.", "paraphrase", "How do backstage workers get a silent warning about a jammed curtain?"),
    ("stageB", "Theatre booking: Matinee rehearsals use the small studio during the winter term.", "year_detail", "Find the rehearsal room assignment for winter matinees."),
    ("stageC", "Theatre booking: Evening rehearsals use the main auditorium during the winter term.", "year_detail", "Where do winter evening rehearsals take place?"),
    ("stageD", "Theatre booking: Matinee rehearsals use the main auditorium during the summer term.", "", ""),
    ("seedA", "Propagation notes: Damp paper towels in a sealed bag wake up dormant bean seeds.", "paraphrase", "How did the gardeners get sleeping beans to sprout without soil?"),
    ("seedB", "Seed census 2022: Volunteers counted 84 packets of yellow beans in the archive.", "year_detail", "Which bean inventory records the yellow packets for 2022?"),
    ("seedC", "Seed census 2023: Volunteers counted 62 packets of purple beans in the archive.", "year_detail", "Find the 2023 count for purple bean packets."),
    ("seedD", "Seed census 2023: Volunteers counted 91 packets of yellow beans in the archive.", "", ""),
    ("boatA", "Dock notes: A hand-cranked winch lifts stranded dinghies onto the slipway.", "paraphrase", "Which equipment pulls a beached little boat onto the ramp without electricity?"),
    ("boatB", "Ferry rota autumn 2025: Fuel inspections take place on Tuesdays at the lower pier.", "year_detail", "Find the lower pier fuel check schedule for autumn 2025."),
    ("boatC", "Ferry rota spring 2025: Fuel inspections take place on Mondays at the upper pier.", "year_detail", "Which rota covers spring 2025 fuel checks on the upper pier?"),
    ("boatD", "Ferry rota autumn 2024: Fuel inspections take place on Fridays at the lower pier.", "", ""),
]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_ready(proc, port):
    deadline = time.monotonic() + 65
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Server exited with code {proc.returncode} before readiness")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            conn.connect()
            conn.auto_open = False
            pid, exe = trustedlocal._server_identity(conn.sock)
            if pid != proc.pid or exe != EXE:
                raise RuntimeError("Port owner did not match the launched process")
            conn.request("GET", "/health")
            reply = conn.getresponse()
            if reply.status == 200 and json.loads(reply.read(4096)).get("status") == "ok":
                return
        except (ConnectionError, TimeoutError):
            pass
        finally:
            conn.close()
        time.sleep(0.05)
    raise TimeoutError("No healthy response within 65 seconds")


def working_set(proc):
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("peak_ws", "ws", "peak_paged", "paged",
                "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    handle = wintypes.HANDLE(int(proc._handle))
    if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
        return {"end_working_set_mib": round(counters.ws / 2**20, 1),
                "peak_working_set_mib": round(counters.peak_ws / 2**20, 1)}
    return {}


def vectors(proc, port, model, texts):
    data = trustedlocal.post(port, "/v1/embeddings", {"input": embedfmt.adapt(texts, model)},
                             [EXE], lambda: True, proc, timeout=15)
    rows = sorted(data["data"], key=lambda row: row["index"])
    if [row["index"] for row in rows] != list(range(len(texts))):
        raise ValueError("Unexpected embedding indices")
    mat = np.array([row["embedding"] for row in rows], dtype=np.float32)
    lengths = np.linalg.norm(mat, axis=1, keepdims=True)
    if mat.ndim != 2 or not np.all(np.isfinite(lengths) & (lengths > 0)):
        raise ValueError("Invalid embedding vector")
    return mat / lengths


def metrics(ranks):
    return {"n": len(ranks), "top1_hits": ranks.count(1), "top3_hits": sum(r <= 3 for r in ranks),
            "mrr": round(statistics.mean(1 / r for r in ranks), 4)}


def evaluate(proc, port, model, docs, queries):
    batches = [vectors(proc, port, model, ["search_document: " + row[1] for row in docs[i:i+4]])
               for i in range(0, len(docs), 4)]
    matrix = np.concatenate(batches)
    vectors(proc, port, model, ["search_query: Where is the rehearsal note?"])
    observations = []
    for key, _, group, question in queries:
        start = time.perf_counter()
        vec = vectors(proc, port, model, ["search_query: " + question])[0]
        elapsed = (time.perf_counter() - start) * 1000
        scores = matrix @ vec
        order = np.argsort(-scores, kind="stable")
        rank = next(i for i, pos in enumerate(order, 1) if docs[pos][0] == key)
        observations.append({"id": key, "group": group, "rank": rank, "query_ms": round(elapsed, 3)})
    times = sorted(row["query_ms"] for row in observations)
    groups = sorted({row["group"] for row in observations})
    return {"dimension": matrix.shape[1], "overall": metrics([r["rank"] for r in observations]),
            "by_group": {g: metrics([r["rank"] for r in observations if r["group"] == g]) for g in groups},
            "warm_query_median_ms": round(statistics.median(times), 2),
            "warm_query_p95_ms": round(times[math.ceil(0.95 * len(times))-1], 2),
            **working_set(proc), "observations": observations}


def run_model(model, docs, queries, env):
    path = ROOT / "models" / model
    result = {"model": model, "bytes": path.stat().st_size}
    port = free_port()
    log = deque(maxlen=45)
    start = time.perf_counter()
    with subprocess.Popen([str(EXE), "-m", str(path), "--port", str(port), *FLAGS],
                          creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS,
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace") as proc:
        reader = threading.Thread(target=lambda: log.extend(proc.stdout), daemon=True)
        reader.start()
        try:
            wait_ready(proc, port)
            result["process_to_healthy_ms"] = round((time.perf_counter() - start) * 1000, 2)
            result.update(evaluate(proc, port, model, docs, queries))
            result["status"] = "ok"
        except Exception as exc:
            result.update(status="error", error=str(exc))
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)
            reader.join(timeout=2)
        if result["status"] == "error":
            result["server_diagnostic"] = [s.strip().replace(str(ROOT), "<root>") for s in log
                                            if any(t in s.lower() for t in ("error", "failed", "unsupported", "unknown"))][-6:]
    return result


def main():
    docs = CASES.copy()
    queries = [row for row in CASES if row[3]]
    rng = random.Random(7381)
    rng.shuffle(docs)
    rng.shuffle(queries)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("LLAMA_")}
    env["HF_HUB_OFFLINE"] = "1"
    build = subprocess.run([str(EXE), "--version"], capture_output=True, text=True, env=env, check=True)
    report = {
        "server_version": (build.stdout + build.stderr).strip().splitlines(), "flags": FLAGS,
        "docs": len(docs), "queries": len(queries),
        "fixtures_sha256": hashlib.sha256(json.dumps(CASES, ensure_ascii=True).encode()).hexdigest(),
        "method": [
            "One fresh local CPU process per model, sequential in listed order, below-normal priority. OS file cache and competing system load uncontrolled.",
            "Process-to-healthy runs from before Popen until verified child /health reports ok; 50 ms between polls. A single startup per model.",
            "Eight topics, four one-passage synthetic files per topic, one gold file per query. Seed 7381 shuffles files then questions identically for both models.",
            "The cross-language group has ES-to-EN, EN-to-FR, DE-to-EN and EN-to-ES questions. Detail cases include same-topic wrong-year and wrong-attribute distractors.",
            "App embedfmt.adapt uses title: none | text: for documents and task: search result | query: for queries. Index batches of 4, then one unscored query warmup.",
            "One timed request per distinct question. Timings include prefix adaptation, PID ownership verification, loopback HTTP, inference, JSON decoding and float32 L2 normalization. Excludes cosine ranking.",
            "Stable descending cosine over all files. Top-k hits count gold ranks <= k; MRR is mean reciprocal rank. Median and nearest-rank p95 over the 24 warm requests.",
            "Memory is Windows GetProcessMemoryInfo working set, including resident shared/mapped pages. End and lifetime peak are for the owned server only.",
            "Small authored fixture, no live user index, lexical fusion, result cutoffs, file access, or power adjustment. Process-cold does not imply disk-cold.",
        ],
        "models": [],
    }
    for model in MODELS:
        result = run_model(model, docs, queries, env)
        report["models"].append(result)
        print(json.dumps({k: v for k, v in result.items() if k not in ("observations", "by_group", "server_diagnostic")}),
              flush=True)
    OUTPUT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
