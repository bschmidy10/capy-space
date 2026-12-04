"""Summarize one run without importing the app or running inference."""
import json
import math
from pathlib import Path
from statistics import median

OUT = Path(__file__).resolve().parent / "results"


def counts(rows, *, pixels=False):
    full_key = "full" if pixels else "fully_masked"
    private = [r for r in rows if not r["safe"]]
    safe = [r for r in rows if r["safe"]]
    full = sum(r[full_key] for r in private)
    partial = sum(not r[full_key] and r["touched"] for r in private)
    return dict(private=len(private), full=full, partial=partial,
                missed=len(private)-full-partial, safe=len(safe),
                safe_touched=sum(r["touched"] for r in safe))


def timing(rows):
    ordered = sorted(row["seconds"] for row in rows)
    return dict(n=len(ordered), median_seconds=round(median(ordered), 3),
                p95_seconds=ordered[math.ceil(0.95 * len(ordered))-1])


def summarize(data):
    summary = {"text": {}, "images": {}}
    for mode in ("rules", "smart"):
        rows = [v[mode] for v in data["text"].values()]
        fields = [field for row in rows for field in row["annotations"]]
        classes = sorted({r["label"] for r in fields if not r["safe"]})
        summary["text"][mode] = dict(
            **counts(fields), timing=timing(rows), extra_chars=sum(r["extra_chars"] for r in rows),
            classes={c: counts([r for r in fields if r["label"] == c]) for c in classes},
            cases={k: counts(v[mode]["annotations"]) for k,v in data["text"].items()},
            fallback=[k for k,v in data["text"].items() if mode=="smart" and
                      v[mode]["method"]!="rules+local-model"])
    images = data["images"]
    for stage in ("editor", "final"):
        fields = [f for img in images.values() for f in img[stage]["fields"]]
        summary["images"][stage] = dict(**counts(fields, pixels=True), cases={
            name: counts(img[stage]["fields"], pixels=True) for name,img in images.items()})
    summary["image_route_timing"] = timing(images.values())
    summary["gate_assertions_passed"] = len(data["gates"])
    summary["captured_wire_bodies"] = data["wire"]
    return summary


if __name__ == "__main__":
    result = summarize(json.loads((OUT/"benchmark.json").read_text(encoding="utf-8")))
    (OUT/"summary.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
