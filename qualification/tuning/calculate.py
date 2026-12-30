"""How much Capy's calculator (app/workings.py) helps with sums, dates and orderings, and what it costs.

    python3 calculate.py out.json --server .../llama-server --model chat.gguf [--mmproj ...] [--flags "..."]

Needs a Capy checkout and its Python packages on the machine that runs the model."""
import argparse
import json
import shlex
import statistics
import sys

import cases
import tune
import variants

sys.path.insert(0, str(variants.APP))
import capyguide  # noqa: E402
import workings  # noqa: E402


def items():
    for case in cases.CASES:
        if case["kind"] == "chat" and capyguide.needs_working(case["data"]):
            yield "first", case
    for group, name, question, check in [("fresh", *c) for c in cases.FRESH_SUMS] + [("last", *c) for c in cases.LAST_SUMS]:
        yield group, {"id": name, "half": "held", "kind": "chat", "data": question, "check": check}


def beside(body, rule, **changes):
    return {**body, "messages": capyguide.beside_question(body["messages"], rule), **changes}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    for name in ("server", "model", "mmproj", "flags"):
        ap.add_argument("--" + name, default="")
    args = ap.parse_args()
    rows = []
    with tune.Server(args, shlex.split(args.flags)):
        for group, case in items():
            body = variants.request(case, {}, cases)
            for run in (100, 101):
                plain = tune.ask({**body, "seed": run})
                line = tune.ask(beside(body, workings.ASK, max_tokens=workings.TOKENS, temperature=0))
                result = workings.work_out(line["text"])
                answer = tune.ask({**beside(body, workings.rule(line["text"], result)), "seed": run}) if result else plain
                rows.append({"id": case["id"], "group": group, "line": line["text"], "result": result, "text": answer["text"],
                             "plain_ok": not tune.problems(case["check"], plain["text"]),
                             "ok": not tune.problems(case["check"], answer["text"]), "plain_s": plain["total"],
                             "first_s": line["total"] + answer["first"], "total_s": line["total"] + answer["total"]})
    with open(args.out, "w") as f:
        json.dump(rows, f, indent=1, ensure_ascii=False)
    for group in ("first", "fresh", "last"):
        x = [r for r in rows if r["group"] == group]
        mid = lambda k: statistics.median(r[k] for r in x)  # noqa: E731
        print(f"{group}: right {sum(r['plain_ok'] for r in x)} -> {sum(r['ok'] for r in x)} of {len(x)}, calculated "
              f"{sum(bool(r['result']) for r in x)} | median {mid('plain_s'):.1f}s -> {mid('total_s'):.1f}s, first word {mid('first_s'):.1f}s")
    for r in rows:
        if not r["ok"]:
            print(" ", r["id"], "|", r["line"][:160], "|", r["result"], "|", r["text"][:160].replace("\n", " "))


if __name__ == "__main__":
    main()
