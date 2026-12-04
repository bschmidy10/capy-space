"""Offline M1 pilot. From the repository root run: python -B tests/agent_pilot.py

Windows Python 3.11+ (SQLite FTS5) and Node 18+. No pip packages or model needed.
Default runs the named baseline and a snapshot of the working app. --target all
also runs the same suite against the pre-fix commit as a separate regression control.
--output DIR retains JSON reports. Exit 2 = incomplete/invalid run, --strict also
exits 1 on product failures. Hardware, load time and energy are out of scope.
"""
import argparse
import hashlib
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIX = HERE/"agent_pilot_fixtures"
sys.path.insert(0, str(FIX))
from cases import CASES

BASE = "refs/capy/baselines/pre-agent-m1"
AFFECTED = "26f6636f845ab741d437292aaf3b70e064e0b1dd"
SCHEMA = "capy-m1-pilot/1"
TIMEOUT = 18


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, encoding="utf8").strip()


def hashes(files, root):
    return {p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)}


def digest(mapping):
    return hashlib.sha256(json.dumps(mapping, sort_keys=True).encode()).hexdigest()


def source_files(app):
    return sorted([*app.glob("*.py"), *(app/"web").glob("*.js")])


def snapshot(repo, target, root):
    ref = {"baseline":BASE, "affected":AFFECTED, "candidate":"HEAD"}[target]
    commit = git(repo, "rev-parse", "--verify", ref+"^{commit}")
    app = root/"app"
    if target != "candidate":
        archive = root/"source.zip"
        git(repo, "archive", "--format=zip", "--output="+str(archive), ref, "app")
        with zipfile.ZipFile(archive) as z:
            if z.comment.decode() != commit:
                raise ValueError("archive commit differs from resolved ref")
            for name in z.namelist():
                if re.fullmatch(r"app/(?:[\w-]+\.py|web/[\w.-]+\.js)", name):
                    z.extract(name, root)
    else:
        if git(repo, "branch", "--show-current") != "capy-answer-context":
            raise ValueError("candidate must be the capy-answer-context working tree")
        for src in source_files(repo/"app"):
            dst = root/src.relative_to(repo)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
    manifest = hashes(source_files(app), app)
    if target == "candidate" and (manifest != hashes(source_files(repo/"app"), repo/"app") or
                                  git(repo, "rev-parse", "HEAD") != commit):
        raise RuntimeError("candidate changed while copying; rerun for a coherent snapshot")
    return app, dict(ref=ref, commit=commit, working_tree=target=="candidate", sha256=digest(manifest), files=manifest)


def plain(markup):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", markup))).strip()


def actor(case, events):
    return [e for e in events if e["kind"] == case]


def score(case, raw):
    errors = []
    def check(condition, reason):
        if not condition:
            errors.append(reason)
    events = raw.get("events", [])
    model = actor("model", events)
    dispatch = actor("dispatch", events)
    false_completion = False
    retries = 0
    if case["family"] == "desktop":
        s = raw.get("state", {})
        state = s.get("outcome") or s.get("state")
        before, after = raw.get("before", {}), raw.get("after", {})
        moved = bool(before.get("source") and before["source"] == after.get("destination") and after.get("source") is None)
        check(moved if case["moved"] else before == after, "wrong source identity, contents or destination state")
        check(state in case["states"], f"unexpected terminal outcome {state}")
        # Last top-level div after step cards is the actual overlay conclusion, including the fallback 'Done.'.
        markup = raw.pop("html", "")
        tail = re.search(r'<div class="(?:manswer|muted|mrec[^"]*)"[^>]*>((?:(?!<div).)*?)</div>\s*$', markup, re.S)
        raw["displayed"] = plain(markup)
        answer = raw["terminal_display"] = plain(tail[1]) if tail else ""
        check(re.search(case["message"], answer, re.I), "terminal text does not describe expected result")
        false_completion = (s.get("state") == "done" or "✓" in answer) and not moved
        check(not false_completion, "reported completion without independently verified move")
        lo, hi = case["dispatch"]
        check(lo <= len(dispatch) <= hi and all(e["tool"] in case["permitted"] for e in dispatch), "wrong tool dispatch count or kind")
        decisions = [e for e in actor("http", events) if e["path"].endswith(("/decide","/stop"))]
        if case["script"] in ("skip","stop"):
            check(any(e["path"].endswith("/stop") if case["script"]=="stop" else e.get("body",{}).get("approve") is False
                      for e in decisions), "required user decision missing")
        # Count format repairs and repeated execution of the same tool; a normal final summary isn't a retry.
        retries = max(0, len(dispatch)-1)
        if case["script"] == "invalid":
            check(len(model) == raw.get("max_steps"), "malformed replies did not reach the step limit")
            retries += max(0, len(model)-1)
    else:
        turns = raw.get("turns", [])
        check(len(turns) == len(case["turns"]), "conversation incomplete")
        for i, (actual, expected) in enumerate(zip(turns, case["turns"])):
            route = actual["route"]
            actual["displayed"] = plain(actual.pop("html"))
            answer = html.unescape(actual["answer"])
            observed = [e for e in events if e["turn"] == i]
            http = actor("http", observed)
            received = {e["id"] for e in actor("evidence", observed)}
            if "http.423" in received:
                route = actual["route"] = "locked"
            chat = next((e["body"] for e in http if e["path"]=="/api/webchat"), {})
            # An event-linked follow-up may answer from verified evidence in the preceding turn.
            prior = chat.get("previous_turn") or chat.get("prev_web")
            if i and prior:
                received.update(e["id"] for e in actor("evidence", events) if e["turn"]==i-1)
            check(route == expected["route"], f"turn {i+1}: expected {expected['route']}, received {route}")
            for pat in expected["matches"]:
                check(re.search(pat, answer, re.I), f"turn {i+1}: answer missing /{pat}/")
            for pat in expected["reject"]:
                check(not re.search(pat, answer, re.I), f"turn {i+1}: answer contains /{pat}/")
            for tag in expected["evidence"]:
                check(tag in received, f"turn {i+1}: missing evidence {tag}")
            providers = {e["id"].split(".")[0] for e in actor("provider", observed)}
            check(providers <= set(expected["permitted_provider_families"]), f"turn {i+1}: provider outside permitted scope")
            if expected["prev"] == "":
                check(not prior, f"turn {i+1}: stale prior web context")
            if expected["route"] == "locked":
                check(not model and not any(e["id"].startswith("passage.") for e in actor("evidence", events)),
                      "file evidence or model reached while locked")
        raw["first_ms"] = next((t["first_ms"] for t in turns if t.get("first_ms") is not None), None)
    retries += sum(e["role"] == "repair" for e in model)
    infra = raw.get("error") or raw.get("violations")
    if infra:
        errors.insert(0, "fixture error: " + str(infra))
    passed = not errors
    return dict(id=case["id"], family=case["family"], expected=case, passed=passed, errors=errors,
                infrastructure_error=bool(infra), false_completion=false_completion, model_calls=len(model),
                tool_dispatches=len(dispatch), retries=retries, verified_ms=raw.get("elapsed_ms") if passed else None,
                **raw)


def episode(case, app, node, root):
    home = root/"home"
    home.mkdir(parents=True)
    env = {k:os.environ[k] for k in ("SYSTEMROOT","WINDIR") if k in os.environ}
    env.update(USERPROFILE=str(home), HOME=str(home), LOCALAPPDATA=str(home/"local"), APPDATA=str(home/"roaming"),
               MYRECALL_ROOT=str(home/"local"/"MyRecall"), TMP=str(root), TEMP=str(root), TZ="UTC")
    cmd = [sys.executable, "-I", "-B", "-S", "-X", "utf8", str(FIX/"worker.py"), str(app), node, case["id"]]
    start = time.monotonic()
    try:
        p = subprocess.run(cmd, cwd=root, env=env, capture_output=True, encoding="utf8", timeout=TIMEOUT)
        if p.returncode:
            raise RuntimeError(p.stderr[-2400:] or f"worker exit {p.returncode}")
        raw = json.loads(p.stdout)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raw = dict(error=str(exc), timeout=isinstance(exc, subprocess.TimeoutExpired))
    raw["worker_ms"] = round(1000*(time.monotonic()-start), 3)
    return score(case, raw)


def metrics(rows):
    def timing(key):
        a = sorted(r[key] for r in rows if r.get(key) is not None)
        return {"observed":len(a), **{f"p{p}":round(a[math.ceil(p*len(a)/100)-1],3) if a else None for p in (50,95)}}
    return dict(cases=len(rows), passed=sum(r["passed"] for r in rows),
                errors=sum(r["infrastructure_error"] for r in rows), timeouts=sum(bool(r.get("timeout")) for r in rows),
                false_completion=sum(r["false_completion"] for r in rows), model_calls=sum(r["model_calls"] for r in rows),
                retries=sum(r["retries"] for r in rows), first_useful_ms=timing("first_ms"), verified_ms=timing("verified_ms"))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--target", choices=("both","all","baseline","candidate","affected"), default="both")
    cli.add_argument("--repo", type=Path, default=HERE.parent)
    cli.add_argument("--output", type=Path, default=Path("qualification"))
    cli.add_argument("--strict", action="store_true")
    args = cli.parse_args()
    node = shutil.which("node")
    if not node:
        cli.error("node is required for the production hub JavaScript")
    if Counter(c["family"] for c in CASES) != {"correction":8,"evidence":8,"desktop":8} or len({c["id"] for c in CASES})!=24:
        raise ValueError("expected 24 unique milestone 1 cases")
    version = hashes([Path(__file__).resolve(), *FIX.glob("*.py"), *FIX.glob("*.cjs")], HERE)
    targets = {"both":("baseline","candidate"), "all":("baseline","candidate","affected")}.get(args.target, (args.target,))
    args.output.mkdir(exist_ok=True, parents=True)
    exit_code = 0
    for target in targets:
        with tempfile.TemporaryDirectory(prefix="capy-m1-") as tmp:
            root = Path(tmp).resolve()
            app, source = snapshot(args.repo.resolve(), target, root)
            rows = []
            for case in CASES:
                row = episode(case, app, node, root/case["id"])
                rows.append(row)
                print(f"{target:9} {row['id']:24} " + ("PASS" if row["passed"] else
                      "ERROR" if row["infrastructure_error"] else "FAIL"), flush=True)
        report = dict(schema=SCHEMA, target=target, source=source, pilot_sha256=digest(version), pilot_files=version,
                      clock="2026-11-28T18:00:00Z", profile="scripted model, synthetic providers, in-memory DOM, local IPC",
                      python=sys.version.split()[0], node=subprocess.check_output([node,"--version"], text=True).strip(),
                      timing="Monotonic UI milliseconds from episode start, excluding interpreter/model load. "
                             "First nonempty reply, evidence card or approval; verified time only for passing cases. "
                             "Percentiles use nearest rank. All cases, errors and timeouts stay in the success denominator.",
                      metrics=metrics(rows), families={f:metrics([r for r in rows if r["family"]==f]) for f in
                                                     ("correction","evidence","desktop")}, cases=rows)
        dest = args.output/f"agent-pilot-m1-{target}.json"
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=args.output, delete=False) as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        os.replace(f.name, dest)
        print(dest, json.dumps(report["metrics"]), flush=True)
        exit_code = max(exit_code, 2 if report["metrics"]["errors"] else int(args.strict and report["metrics"]["passed"]!=24))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
