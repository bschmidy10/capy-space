"""Time an exact approved move with a synthetic note and the already-running local Gemma listener."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch
import urllib.request

import hardware_matrix as hw

PAYLOAD = b"The exhibit opens on 14 May. The sponsor is Alder."


def trial(agent, root, model, planner):
    source, folder = root / "note.txt", root / "Archive"
    destination = folder / source.name
    folder.mkdir(exist_ok=True)
    source.write_bytes(PAYLOAD)
    identity = source.stat().st_ino
    expected = {"path": str(source), "to_folder": str(folder)}
    calls = []
    original = agent.AgentRun._blocked

    def restrict(run, tool, args):
        if tool != "move_file" or args != expected:
            return "Only the disposable note and Archive are in scope."
        return original(run, tool, args)

    def think(system, messages):
        start = perf_counter()
        body = {"model": model, "messages": [{"role": "system", "content": system}] + messages,
                "max_tokens": 200, "temperature": 0, "stream": False}
        request = urllib.request.Request("http://127.0.0.1:18181/v1/chat/completions", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with hw.episodes.LOCAL.open(request, timeout=100) as response:
            reply = json.load(response)["choices"][0]["message"]["content"]
        calls.append(round(1000 * (perf_counter() - start), 2))
        return reply

    first = None
    approved = None
    before = hw.supply()
    with patch.object(agent.AgentRun, "_blocked", restrict), patch.object(agent, "system_prompt", return_value=agent.SYSTEM), \
            patch.object(agent, "MAX_STEPS", 4), \
            (patch.object(agent, "_literal_move", return_value=None) if planner else nullcontext()):
        start = perf_counter()
        run = agent.AgentRun(f"Move {source} into {folder}.", {"think": think, "locked": lambda: False})
        try:
            while run._thread.is_alive():
                if perf_counter() - start > 120:
                    raise TimeoutError("Move trial exceeded its deadline.")
                state = run.public()
                card = state["pending"]
                if card and first is None:
                    first = perf_counter()
                    if card["kind"] != "approve" or card["tool"] != "move_file" or card["args"] != expected:
                        raise RuntimeError("Unexpected proposed action")
                    if not source.is_file() or destination.exists() or state["receipts"]:
                        raise RuntimeError("Mutation or receipt before approval")
                    approved = perf_counter()
                    if not run.decide(True, decision_id=card["id"]):
                        raise RuntimeError("Approval rejected")
                run._thread.join(.001)
            end = perf_counter()
        finally:
            run.stop()
            run._thread.join(105)
    state = run.public()
    if not (first and state["outcome"] == "verified" and len(state["receipts"]) == 1
            and state["receipts"][0]["file_id"] == str(identity) and state["receipts"][0]["matches_task"]
            and not source.exists() and destination.stat().st_ino == identity and destination.read_bytes() == PAYLOAD):
        raise RuntimeError("The original fixture file did not reach its verified destination.")
    destination.unlink()  # Sole disposable output. Each arm gets the same path, prompt and bytes.
    return {"arm": "planner" if planner else "literal", "approval_ms": round(1000 * (first-start), 2),
            "verified_ms": round(1000 * (end-start), 2), "after_approval_ms": round(1000 * (end-approved), 2),
            "model_calls_ms": calls, "start_power": before, "end_power": hw.supply()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--power", choices=("battery", "AC"), required=True)
    parser.add_argument("--pairs", type=int, choices=range(1, 7), default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new results file.")
    if hw.supply()["source"] != args.power:
        parser.error("The requested physical power source is unavailable.")
    with hw.monitor_power(args.power) as events, tempfile.TemporaryDirectory(prefix="capy-move-") as dirname:
        root = Path(dirname)
        with patch.dict(os.environ, MYRECALL_ROOT=str(root/"MyRecall"), LOCALAPPDATA=dirname, USERPROFILE=dirname):
            sys.path.insert(0, str(hw.ROOT / "app"))
            import agent
            model = hw.episodes.get_json("http://127.0.0.1:18181/v1/models")["data"][0]["id"]
            if model != hw.REGISTRY_ID:
                raise RuntimeError("Unexpected model on the local listener.")
            rows = []
            for i in range(args.pairs):
                for planner in ((True, False) if i % 2 == 0 else (False, True)):
                    if any(e["source"] != args.power for e in events) or hw.supply()["source"] != args.power:
                        raise RuntimeError("Physical power changed.")
                    row = trial(agent, root, model, planner)
                    rows.append(dict(pair=i + 1, **row))
                    print(json.dumps(rows[-1]), flush=True)
    if any(e["source"] != args.power for e in events) or any(
            row[k]["source"] != args.power for row in rows for k in ("start_power", "end_power")):
        raise RuntimeError("Power changed during comparison.")
    result = {"model": model, "prompt": "Move <fixture>\\note.txt into <fixture>\\Archive.",
              "metric": "AgentRun construction to first observed public approval and verified worker completion; "
                        "automatic exact-card approval, 1 ms polling. Excludes renderer, human time, model startup.",
              "control": "Same working agent with literal recognition disabled for planner arms only",
              "power_events": events, "trials": rows}
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
