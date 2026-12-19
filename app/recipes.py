"""Saved "Do it for me" recipes: a task that finished and was verified, kept for one-click reuse.

A recipe is the task and the steps that worked. Running one starts an ordinary agent run with those steps as a guide
for the planner, so every change still waits for Approve: a recipe saves typing and planning, never an approval.
Recipes are sealed with Capy's data key in data/recipes.bin.
"""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path

MAX_RECIPES = 50
MAX_STEPS = 30
MAX_NAME = 80
_lock = threading.Lock()
# Steps that change nothing, or that ended the run, add nothing to a guide.
_SKIP = {"done", "ask_user", "error"}
_KEPT = {"verified", "ok", "unverified"}


def _file(data: Path) -> Path:
    return data / "recipes.bin"


def _load(data, decrypt) -> list[dict]:
    try:
        blob = _file(data).read_bytes()
    except FileNotFoundError:
        return []
    return json.loads(decrypt(blob))


def _store(data, rows, encrypt):
    path = _file(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".recipes-", delete=False) as file:
        staging = Path(file.name)
        try:
            file.write(encrypt(json.dumps(rows, ensure_ascii=False).encode("utf-8")))
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(staging, path)
        finally:
            staging.unlink(missing_ok=True)


def _name(value) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= MAX_NAME:
        raise ValueError(f"Enter a name up to {MAX_NAME} characters.")
    return " ".join(value.split())


def _public(row) -> dict:
    return {k: row[k] for k in ("id", "name", "task", "created", "last_run", "runs")} | {
        "steps": [{"tool": s["tool"], "thought": s["thought"]} for s in row["steps"]]}


def steps_from_run(status: dict) -> list[dict]:
    """The steps of a finished run worth repeating: what was done and why, without private (_) arguments."""
    out = []
    for step in status.get("steps") or []:
        if step.get("tool") in _SKIP or step.get("status") not in _KEPT:
            continue
        args = {k: (v[:200] if isinstance(v, str) else v) for k, v in (step.get("args") or {}).items()
                if not str(k).startswith("_") and isinstance(v, (str, int, float, bool))}
        out.append({"tool": str(step["tool"])[:40], "args": args, "thought": str(step.get("thought") or "")[:200]})
    return out[:MAX_STEPS]


def guide(steps: list[dict]) -> str:
    """The note the planner reads before its first step."""
    lines = [f"{i}. {s['tool']} {json.dumps(s.get('args') or {}, ensure_ascii=False)[:200]}"
             + (f" ({s['thought']})" if s.get("thought") else "") for i, s in enumerate(steps[:MAX_STEPS], 1)]
    return ("\n\nThis is a saved recipe. Last time these steps finished the task:\n" + "\n".join(lines)
            + "\nFollow them while they still fit what you see. If a window, file or control has changed, look again "
              "and adapt. The user still approves each change.")


def list_recipes(data, decrypt) -> list[dict]:
    with _lock:
        rows = _load(data, decrypt)
    return [_public(r) for r in sorted(rows, key=lambda r: r.get("last_run") or r["created"], reverse=True)]


def get(data, recipe_id, decrypt) -> dict:
    with _lock:
        for row in _load(data, decrypt):
            if row["id"] == recipe_id:
                return row
    raise KeyError(recipe_id)


def save_run(data, status, name, encrypt, decrypt) -> dict:
    if status.get("outcome") != "verified" or not status.get("task"):
        raise ValueError("Only a task that finished and was checked can be saved as a recipe.")
    steps = steps_from_run(status)
    if not steps:
        raise ValueError("This task didn't take any steps worth saving.")
    now = time.time()
    row = {"id": secrets.token_hex(8), "name": _name(name), "task": status["task"][:1000], "steps": steps,
           "created": now, "last_run": None, "runs": 0}
    with _lock:
        rows = _load(data, decrypt)
        if len(rows) >= MAX_RECIPES:
            raise ValueError("Delete a recipe before saving another.")
        rows.append(row)
        _store(data, rows, encrypt)
    return _public(row)


def _update(data, recipe_id, change, encrypt, decrypt):
    with _lock:
        rows = _load(data, decrypt)
        for i, row in enumerate(rows):
            if row["id"] == recipe_id:
                result = change(rows, i)
                _store(data, rows, encrypt)
                return result
    raise KeyError(recipe_id)


def rename(data, recipe_id, name, encrypt, decrypt) -> dict:
    name = _name(name)

    def change(rows, i):
        rows[i]["name"] = name
        return _public(rows[i])
    return _update(data, recipe_id, change, encrypt, decrypt)


def delete(data, recipe_id, encrypt, decrypt) -> dict:
    return _update(data, recipe_id, lambda rows, i: rows.pop(i) and {"ok": True}, encrypt, decrypt)


def mark_run(data, recipe_id, encrypt, decrypt):
    def change(rows, i):
        rows[i]["last_run"] = time.time()
        rows[i]["runs"] = rows[i].get("runs", 0) + 1
    try:
        _update(data, recipe_id, change, encrypt, decrypt)
    except KeyError:
        pass
