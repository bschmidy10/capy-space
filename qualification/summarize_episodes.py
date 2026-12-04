"""Summarize matched runs from model_episodes.py, including timeouts in quality denominators."""
import argparse
import json
import itertools
import math
from collections import Counter, defaultdict
from pathlib import Path


def percentile(values, fraction):
    ordered = sorted(v for v in values if v is not None)
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)] if ordered else None


def timings(rows, key):
    values = [row.get(key) for row in rows]
    return {"samples": sum(v is not None for v in values),
            "p50_ms": percentile(values, .50), "p95_ms": percentile(values, .95)}


def summarize(rows):
    return {
        "trials": len(rows), "correct": sum(r["ok"] for r in rows),
        "false_ui_completions": sum(r.get("state") == "done" and not r["ok"] for r in rows),
        "errors": sum("error" in r or r.get("state") == "error" for r in rows),
        "model_calls": sum(len(r.get("model_calls_ms", [])) + (1 if r.get("state") == "error" and "timed out" in r.get("last", "").lower() else 0) for r in rows),
        "outcomes": dict(Counter(r.get("state", "error") for r in rows)),
        "first_decision": timings(rows, "first_step_ms"),
        "verified_completion": timings([r for r in rows if r["ok"]], "completion_ms"),
        "all_terminal": timings(rows, "completion_ms"),
    }


def report(paths):
    profiles, paired = {}, {}
    by_case = defaultdict(dict)
    for path in paths:
        run = json.loads(path.read_text(encoding="utf-8"))
        grouped = defaultdict(list)
        for row in run["episodes"]:
            grouped[row["power"]].append(row)
        for power, rows in grouped.items():
            profile = f"{run['backend']} / {run['model']} / {power}"
            role = "baseline" if run["revision"] != "working-tree" else "candidate"
            case_rows = defaultdict(list)
            for row in rows:
                case_rows[row["case"]].append(row)
            destination = profiles.setdefault(profile, {})
            if role in destination:
                raise ValueError(f"duplicate {role} for {profile}")
            destination[role] = {"source": path.name, "agent_sha256": run["agent_sha256"],
                "load_seconds": run["load_seconds"], **summarize(rows),
                "by_family": {case: summarize(samples) for case, samples in case_rows.items()}}
            by_case[profile][role] = case_rows
    for profile, runs in by_case.items():
        if set(runs) != {"baseline", "candidate"}:
            continue
        common = []
        for case, before in runs["baseline"].items():
            after = runs["candidate"].get(case, [])
            common.extend((x,y) for x,y in zip(before,after) if x["ok"] and y["ok"])
        effects = {}
        for case, before in runs["baseline"].items():
            matches = list(zip(before, runs["candidate"].get(case, [])))
            if matches:
                effects[case] = sum(int(y["ok"]) - int(x["ok"]) for x,y in matches) / len(matches)
        pair = {"matched_correct_pairs": len(common), "paired_success_difference_by_family": effects}
        # Exhaustive cluster resampling is feasible for this four-family pilot. Repeated
        # prompts stay together. The spread describes sensitivity to which families were sampled.
        if 1 <= len(effects) <= 6:
            changes = list(effects.values())
            means = [sum(draw)/len(draw) for draw in itertools.product(changes, repeat=len(changes))]
            pair["family_resample_95pct_range"] = [percentile(means,.025), percentile(means,.975)]
        for key in ("first_step_ms", "completion_ms"):
            left, right = [timings([p[i] for p in common], key) for i in (0,1)]
            pair[key] = {"baseline": left, "candidate": right,
                         "within_target": (right["p95_ms"] <= left["p95_ms"] * 1.1 + 250)
                          if common and left["p95_ms"] is not None and right["p95_ms"] is not None else None}
        paired[profile] = pair
    return {"format": 1, "percentile_method": "nearest rank", "profiles": profiles, "paired": paired}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = json.dumps(report(args.runs), indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(result + "\n", encoding="utf-8")
    else:
        print(result)
