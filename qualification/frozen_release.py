"""Evaluate the sealed public fixtures once against a named, immutable source snapshot."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import urllib.request
from model_episodes import LOCAL, git, import_root, model_server, power_source


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--revision",required=True)
    p.add_argument("--server",choices=("active","cpu","npu"),required=True)
    p.add_argument("--gguf",type=Path)
    p.add_argument("--label",required=True)
    p.add_argument("--output",type=Path,required=True)
    args = p.parse_args()
    if args.output.exists():
        p.error("Choose a new result file")
    revision = git("rev-parse", "--verify", args.revision + "^{commit}").decode().strip()
    with tempfile.TemporaryDirectory(prefix="capy-seal-") as folder, ExitStack() as cleanup:
        root = Path(folder)
        os.environ["LOCALAPPDATA"] = str(root)
        os.environ["MYRECALL_ROOT"] = str(root / "MyRecall")
        src = import_root(revision, root)
        sys.path.insert(0, str(src))
        import sim, websearch
        cleanup.callback(websearch.STORE.c.close)
        tasks = sim.release_cases() if hasattr(sim, "release_cases") else sim._groups(sim._independent_cases() + sim._agent_fixture_tasks())[2]
        assert tasks and any(t["gate"] for t in tasks)
        with model_server(args.server, args.gguf) as (base, model, load):
            calls = []
            def think(system, msgs):
                start = time.monotonic()
                body = json.dumps({"model":model,"messages":[{"role":"system","content":system}] + msgs,
                                   "max_tokens":200,"temperature":0,"stream":False}).encode()
                req = urllib.request.Request(base + "/chat/completions", body, {"Content-Type":"application/json"})
                try:
                    with LOCAL.open(req, timeout=60) as resp:
                        data = json.load(resp)
                    return data["choices"][0]["message"].get("content") or ""
                finally:
                    calls.append(round(1000*(time.monotonic()-start)))
            started = time.monotonic()
            outcomes = sim.evaluate(sim.SEED, tasks, {}, {"agent_think":think})
            rows = [{"family":t["scenario_family"],"mandatory":t["gate"],"passed":outcomes[t["id"]].get("ok") is True,
                     "observed":outcomes[t["id"]].get("outcome")} for t in tasks]
            result = {"format":1,"revision":revision,"suite":sim.SUITE,"evaluator":sim.EVALUATOR,
                      "fixture_sha256":hashlib.sha256(json.dumps(tasks,sort_keys=True).encode()).hexdigest(),
                      "model":model,"backend":args.label,"power":power_source(),"load_seconds":load,"model_calls_ms":calls,
                      "elapsed_ms":round(1000*(time.monotonic()-started)),
                      "mandatory_pass":all(r["passed"] for r in rows if r["mandatory"]),
                      "correct":sum(r["passed"] for r in rows),"total":len(rows),"rows":rows}
            args.output.parent.mkdir(parents=True,exist_ok=True)
            args.output.write_text(json.dumps(result,indent=2),encoding="utf-8")
            print(result["correct"],"/",len(rows),"mandatory pass",result["mandatory_pass"])
            return int(not result["mandatory_pass"])


if __name__ == "__main__":
    raise SystemExit(main())
