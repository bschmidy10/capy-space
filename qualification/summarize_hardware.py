"""Summarize observed hardware-matrix rows by task, profile and actual power supply."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from summarize_episodes import summarize, timings

FAMILIES = ("approved-move", "declined-move", "read-passage", "missing-passage")


def metrics(rows):
    result = summarize(rows)
    if rows and all("attempts" in row for row in rows):
        result["model_calls"] = sum(len(row["attempts"]) for row in rows)
    return result


def groups(rows):
    return {family: metrics([row for row in rows if row["case"] == family]) for family in FAMILIES}


def paired_latency(baseline, candidate):
    pairs = [(before, after) for before, after in zip(baseline, candidate)
             if before["ok"] and after["ok"]]
    result = {"both_verified": len(pairs)}
    for key in ("first_step_ms", "completion_ms"):
        timed = [(before, after) for before, after in pairs
                 if before.get(key) is not None and after.get(key) is not None]
        left = timings([before for before, _ in timed], key)
        right = timings([after for _, after in timed], key)
        result[key] = {"baseline": left, "candidate": right,
                       "within_p95_budget": right["p95_ms"] <= 1.10 * left["p95_ms"] + 250 if timed else None}
    return result


def combine(paths):
    result = {"format":1, "latency":"engine first decision and terminal outcome, nearest-rank milliseconds",
              "visible_comparison":"m7-visible-gemma-cpu-ac-scored.json", "profiles":[], "excluded":[]}
    for path in paths:
        raw = path.read_bytes()
        run = json.loads(raw)
        for name, profile in run.get("profiles", {}).items():
            source = {"matrix":path.name, "sha256":hashlib.sha256(raw).hexdigest(), "name":name,
                      "supply":run.get("requested_power"), "candidate_revision":run.get("candidate_commit"),
                      "weight_sha256":profile.get("weight_sha256")}
            source["status"] = profile.get("status")
            source["candidate_agent_sha256"] = (run.get("source") or {}).get("app/agent.py")
            if profile.get("managed_listener_continued") is False:
                result["excluded"].append(dict(source, reason="Managed listener changed during this trial"))
                continue
            rows = defaultdict(list)
            planned = defaultdict(int)
            for arm in profile["arms"]:
                label = arm["arm"]
                if label not in ("baseline","candidate"):
                    continue
                planned[label] += arm["planned"]
                for row in arm["rows"]:
                    if row.get("excluded_reason"):
                        continue
                    observed = [p for p in (row.get("power"), (row.get("power_before") or {}).get("source"),
                                            (row.get("power_after") or {}).get("source")) if p]
                    if not observed or any(p != source["supply"] for p in observed):
                        continue
                    case = row.get("case") or row.get("key")
                    if case not in FAMILIES:
                        raise ValueError(f"Unknown episode in {path.name}/{name}")
                    rows[label].append(dict(row, case=case))
            archive = profile.get("archived_baseline")
            if "candidate" in rows and "baseline" not in rows and archive:
                archived = (path.parent / archive["path"]).read_bytes()
                if hashlib.sha256(archived).hexdigest() != archive["sha256"]:
                    raise ValueError("Archived baseline digest changed")
                entries = json.loads(archived)["episodes"]
                if any(row["power"] != source["supply"] for row in entries):
                    raise ValueError("Archived rows mix physical power sources")
                rows["baseline"] = entries
                planned["baseline"] = len(entries)
                source["archived_baseline"] = archive["path"]
            if not planned:
                continue
            source["arms"] = {arm: dict(metrics(rows[arm]), planned=count, unobserved=count-len(rows[arm]),
                                        by_family=groups(rows[arm])) for arm,count in planned.items()}
            # A missing repeat must not shift all subsequent comparisons.
            source["paired_by_family"] = {}
            matched_baseline, matched_candidate = [], []
            for family in FAMILIES:
                before, after = ([row for row in rows[role] if row["case"] == family]
                                 for role in ("baseline", "candidate"))
                if (all(planned[role] == len(rows[role]) for role in ("baseline", "candidate"))
                        and len(before) == len(after)):
                    source["paired_by_family"][family] = paired_latency(before, after)
                    matched_baseline.extend(before)
                    matched_candidate.extend(after)
            source["paired_overall"] = paired_latency(matched_baseline, matched_candidate)
            source["load_to_listener_s"] = profile.get("listener_load_seconds")
            source["verified_cold_first_answer_s"] = profile.get("cold_to_first_answer_seconds")
            result["profiles"].append(source)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = combine(args.runs)
    args.output.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(len(output["profiles"]), "episode profiles,", len(output["excluded"]), "incomplete profiles excluded")
