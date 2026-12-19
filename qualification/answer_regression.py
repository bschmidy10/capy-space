#!/usr/bin/env python3
"""Answer regression check: fixed questions with deterministic checks, so a model swap or a change to Capy's
instructions can't quietly make answers worse.

The questions live in qualification/answer_regression/questions.json. They are asked the way Capy asks them: with the
instructions read from a checkout's app/myrecall.py (CAPY, the everyday chat instructions) and app/screenctx.py (window
evidence guidance), at temperature 0, against any OpenAI-style endpoint (llama.cpp's llama-server in CI).

    # which chat model a checkout's installer pins (CI uses this to download it)
    python3 qualification/answer_regression.py pins --checkout . --model E4B

    # ask every question; writes one JSON result
    python3 qualification/answer_regression.py run --url http://127.0.0.1:8080/v1 --checkout . --out head.json

    # compare two results: exit 1 if the head passes fewer questions, loses a critical one, or drops below the floor
    python3 qualification/answer_regression.py compare base.json head.json

On a Mac with Capy installed, `run --url http://127.0.0.1:8090/v1` checks the model Capy is running right now.
"""
from __future__ import annotations

import argparse
import ast
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.parse

HERE = Path(__file__).resolve().parent
QUESTIONS = HERE / "answer_regression" / "questions.json"
FLOOR = 0.75          # share of questions a model must pass on its own


# ------------------------------------------------------------------------------------------------ Capy's instructions
def _constants(path: Path) -> dict:
    """Module-level string constants, including ones built with + from earlier constants (CAPY = CAPY_CORE + ...)."""
    values: dict = {}

    def value(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name) and node.id in values:
            return values[node.id]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = value(node.left), value(node.right)
            return left + right if left is not None and right is not None else None
        return None
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            v = value(node.value)
            if v is not None:
                values[node.targets[0].id] = v
    return values


def instructions(checkout: Path) -> dict:
    app = _constants(checkout / "app" / "myrecall.py")
    window = _constants(checkout / "app" / "screenctx.py")
    missing = [name for name, found in (("CAPY", app.get("CAPY")), ("CAPY_CORE", app.get("CAPY_CORE")),
                                        ("SYSTEM_GUIDANCE", window.get("SYSTEM_GUIDANCE"))) if not found]
    if missing:
        raise SystemExit(f"{checkout}: couldn't read {', '.join(missing)}")
    return {"chat": app["CAPY"], "core": app["CAPY_CORE"], "window": window["SYSTEM_GUIDANCE"]}


def messages(item: dict, prompts: dict, today: str) -> list:
    """The request Capy sends for this kind of question (myrecall.chat_system / screen_reply)."""
    if item["kind"] == "window":
        evidence = json.dumps({"user_question": item["q"], "window_evidence": {
            "app": item["app"], "title": item["title"], "text": item["text"], "method": "OCR"}}, ensure_ascii=False)
        return [{"role": "system", "content": prompts["core"] + " Be concise and direct. " + prompts["window"]},
                {"role": "user", "content": [{"type": "text", "text": evidence}]}]
    system = prompts["chat"] + " Be concise and direct. " + f"Today is {today}."
    if item["kind"] == "memory":
        system += ("\n\nWhat you remember about the user (from Capy's memory; use it when it helps, don't recite it, "
                   "and never invent other personal details):\n" + "\n".join(f"- {x}" for x in item["memory"]))
    return [{"role": "system", "content": system}, {"role": "user", "content": item["q"]}]


# ------------------------------------------------------------------------------------------------ checks
def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("’", "'").replace("‘", "'").lower()).strip()


def check(item: dict, answer: str) -> list[str]:
    """Why the answer fails its checks (empty: it passes)."""
    text, problems = _norm(answer), []
    if not text:
        return ["empty answer"]
    if item.get("all") and not all(_norm(x) in text for x in item["all"]):
        problems.append("missing " + ", ".join(x for x in item["all"] if _norm(x) not in text))
    if item.get("any") and not any(_norm(x) in text for x in item["any"]):
        problems.append("none of " + " / ".join(item["any"][:4]) + ("…" if len(item["any"]) > 4 else ""))
    hits = [x for x in item.get("none", []) if _norm(x) in text]
    if hits:
        problems.append("says " + ", ".join(hits))
    if item.get("max_words") and len(text.split()) > item["max_words"]:
        problems.append(f"{len(text.split())} words (max {item['max_words']})")
    return problems


# ------------------------------------------------------------------------------------------------ asking
def ask(url: str, model: str, msgs: list, max_tokens: int = 240, timeout: float = 600) -> tuple[str, float]:
    parts = urllib.parse.urlsplit(url.rstrip("/") + "/chat/completions")
    conn = (http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection)(
        parts.hostname, parts.port, timeout=timeout)
    # No prompt cache: reusing an earlier question's cached prefix changes the arithmetic slightly, and with it a
    # temperature-0 answer, so the same model could pass one run and fail the next.
    body = json.dumps({"model": model, "messages": msgs, "temperature": 0, "seed": 7, "max_tokens": max_tokens,
                       "stream": False, "cache_prompt": False})
    started = time.perf_counter()
    try:
        conn.request("POST", parts.path, body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        data = response.read()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}: {data[:200]!r}")
    finally:
        conn.close()
    reply = json.loads(data)["choices"][0]["message"].get("content") or ""
    return reply, time.perf_counter() - started


def wait_ready(url: str, seconds: float = 600):
    parts = urllib.parse.urlsplit(url)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
            conn.request("GET", "/health")
            if conn.getresponse().status == 200:
                return
        except OSError:
            pass
        time.sleep(2)
    raise SystemExit(f"The model server at {url} didn't become ready")


def run(args) -> int:
    spec = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    prompts = instructions(Path(args.checkout))
    if args.wait:
        wait_ready(args.url)
    results = []
    for item in spec["questions"]:
        if args.only and item["id"] not in args.only.split(","):
            continue
        try:
            answer, seconds = ask(args.url, args.model, messages(item, prompts, spec["today"]))
            problems = check(item, answer)
        except Exception as e:  # noqa: BLE001 - a failed request is a failed question
            answer, seconds, problems = "", 0.0, [f"request failed: {e}"]
        results.append({"id": item["id"], "passed": not problems, "critical": bool(item.get("critical")),
                        "problems": problems, "answer": answer, "seconds": round(seconds, 2)})
        print(f"{'✓' if not problems else '✗'} {item['id']:<22} {seconds:5.1f}s  {'; '.join(problems)}", flush=True)
    passed = sum(r["passed"] for r in results)
    out = {"label": args.label, "passed": passed, "total": len(results), "results": results}
    Path(args.out).write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{args.label}: {passed} of {len(results)} passed")
    return 0


def compare(args) -> int:
    base = json.loads(Path(args.base).read_text(encoding="utf-8"))
    head = json.loads(Path(args.head).read_text(encoding="utf-8"))
    was = {r["id"]: r for r in base["results"]}
    lost = [r for r in head["results"] if not r["passed"] and was.get(r["id"], {}).get("passed")]
    gained = [r for r in head["results"] if r["passed"] and r["id"] in was and not was[r["id"]]["passed"]]
    critical = [r for r in lost if r["critical"]]
    floor = head["total"] and head["passed"] / head["total"] < FLOOR
    fewer = head["passed"] < base["passed"]
    lines = [f"## Answer regression: {head.get('label', 'head')} vs {base.get('label', 'base')}", "",
             f"{head['passed']} of {head['total']} passed (before: {base['passed']} of {base['total']}).", ""]
    for title, rows in (("Now failing", lost), ("Now passing", gained)):
        if rows:
            lines += [f"**{title}**", ""]
            lines += [f"- `{r['id']}`{' (critical)' if r['critical'] else ''}: {'; '.join(r['problems']) or 'passes'}. "
                      f"Answer: {r['answer'][:240]!r}" for r in rows]
            lines.append("")
    verdict = []
    if critical:
        verdict.append("a critical question regressed")
    if fewer:
        verdict.append("fewer questions pass")
    if floor:
        verdict.append(f"under the {FLOOR:.0%} floor")
    lines.append("**Result: worse answers (" + ", ".join(verdict) + ").**" if verdict else "**Result: no regression.**")
    report = "\n".join(lines) + "\n"
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(report)
    return 1 if verdict else 0


def floor(args) -> int:
    """One result on its own (the model and instructions didn't change): only the floor and critical questions."""
    head = json.loads(Path(args.result).read_text(encoding="utf-8"))
    failed_critical = [r["id"] for r in head["results"] if r["critical"] and not r["passed"]]
    share = head["passed"] / max(1, head["total"])
    report = (f"## Answer regression: {head.get('label', '')}\n\n{head['passed']} of {head['total']} passed.\n\n" +
              "\n".join(f"- `{r['id']}`: {'; '.join(r['problems'])}. Answer: {r['answer'][:240]!r}"
                        for r in head["results"] if not r["passed"]) + "\n")
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(report)
    return 1 if share < FLOOR or failed_critical else 0


# ------------------------------------------------------------------------------------------------ pinned model
def pins(args) -> int:
    """The llama.cpp build and chat model a checkout's install-mac.sh downloads, as KEY=value lines."""
    text = (Path(args.checkout) / "install-mac.sh").read_text(encoding="utf-8")
    found = dict(re.findall(r'^([A-Z0-9_]+)="([^"$]*(?:\$[A-Z0-9_]+[^"$]*)*)"$', text, re.M))

    def expand(v):
        return re.sub(r"\$([A-Z0-9_]+)", lambda m: found.get(m.group(1), ""), v)
    model = args.model.upper()
    out = {"LLAMA_TAG": expand(found["LLAMA_TAG"]), "MODEL_URL": expand(found[f"{model}_URL"]),
           "MODEL_SHA": found[f"{model}_SHA"]}
    for key, value in out.items():
        if not re.fullmatch(r"[A-Za-z0-9._:/=?&%+-]+", value):
            raise SystemExit(f"unexpected {key}: {value!r}")
        print(f"{key}={value}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("--url", default="http://127.0.0.1:8080/v1")
    p.add_argument("--model", default="capy")
    p.add_argument("--checkout", default=str(HERE.parent))
    p.add_argument("--questions", default=str(QUESTIONS))
    p.add_argument("--label", default="answers")
    p.add_argument("--only", default="")
    p.add_argument("--wait", action="store_true", help="wait for the server's /health first")
    p.add_argument("--out", required=True)
    p.set_defaults(func=run)
    p = sub.add_parser("compare")
    p.add_argument("base")
    p.add_argument("head")
    p.set_defaults(func=compare)
    p = sub.add_parser("floor")
    p.add_argument("result")
    p.set_defaults(func=floor)
    p = sub.add_parser("pins")
    p.add_argument("--checkout", default=str(HERE.parent))
    p.add_argument("--model", default="E4B", choices=["E4B", "E2B", "e4b", "e2b"])
    p.set_defaults(func=pins)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
