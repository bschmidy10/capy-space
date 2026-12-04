"""Regenerate or check public-wire vectors against the installed Python dispatchers.

Run from the repository with venv/Scripts/python -I -B native/shield/tests/python_vectors.py.
The default is read-only. --write refreshes only the adjacent fixture file.
"""
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "app"))
import capyplugins
import capyshield


def build():
    rows = []
    choices = [("plugins", {"plugin": p.id, "request": r.id}) for p in capyplugins.PLUGINS for r in p.requests]
    choices.append(("shield", {"request": "decision"}))
    with tempfile.TemporaryDirectory() as root, patch("socket.getaddrinfo", side_effect=AssertionError("DNS")), \
            patch("socket.socket", side_effect=AssertionError("socket")), \
            patch.object(capyshield, "getenv", side_effect=AssertionError("credential")), \
            patch.object(capyshield.nativeshield, "try_plugin_wire", return_value=None):
        ctx = {"data": Path(root), "unlocked": lambda: True, "grant_id": lambda: bytes(range(16)),
               "shield_status": lambda: {"healthy": True, "enabled": True}, "shield_revision": lambda: "default"}
        for route, choice in choices:
            dispatch = capyplugins.dispatch if route == "plugins" else capyshield.dispatch
            for model in ("gpt-4.1-mini", "gpt-5.3-codex"):
                request = {**choice, "provider": "openai", "model": model}
                preview = dispatch("preview", request, ctx)
                try:
                    rows.append({"route": route, "request": request,
                                 **{k: preview[k] for k in ("provider", "model", "endpoint", "body")}})
                finally:
                    assert dispatch("discard", {"token": preview["token"]}, ctx) == {"discarded": True}
    return rows


if __name__ == "__main__":
    path = HERE / "public_wire.json"
    vectors = build()
    if sys.argv[1:] == ["--write"]:
        path.write_text(json.dumps(vectors, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    elif sys.argv[1:]:
        raise SystemExit("Expected no arguments or --write")
    if json.loads(path.read_text(encoding="utf-8")) != vectors:
        raise SystemExit("Rust parity vectors differ from Python public previews")
    print(f"{len(vectors)} public preview vectors matched Python. No network or credentials used.")
