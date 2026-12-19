"""Check that a shipped copy of app/ has every app module its code imports.

    python tools/check_shipped_imports.py --source app --shipped <installed or staged app folder>

The Windows installer leaves dev-only files out (installer/dev-only.txt). If a shipped file imports one of them, the
packaged app fails at that import, possibly at startup, while every test on a full checkout passes. This reads every
.py file under --shipped, collects each import (top level or inside a function) that names a module of the --source
app folder, and fails if that module is missing from --shipped. Third-party and standard-library imports are ignored.
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path


def modules(root: Path) -> set[str]:
    """Top-level module and package names in an app folder: {'myrecall', 'sim', 'toolbox_tools', ...}."""
    names = {p.stem for p in root.glob("*.py")}
    names |= {p.parent.name for p in root.glob("*/__init__.py")}
    return names


def imported(path: Path, root: Path) -> set[str]:
    """App-level module names a file imports, absolute ('import sim') or relative ('from . import sim')."""
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), str(path))
    in_package = path.parent != root
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
            elif node.level == 1 and not in_package:  # 'from . import x' / 'from .x import y' in app/ itself
                found |= {node.module.split(".")[0]} if node.module else {a.name for a in node.names}
    return found


def missing(source: Path, shipped: Path) -> list[str]:
    known, present = modules(source), modules(shipped)
    problems = []
    for path in sorted(shipped.rglob("*.py")):
        for name in sorted((imported(path, shipped) & known) - present):
            problems.append(f"{path.relative_to(shipped)} imports {name}, which is not shipped")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", type=Path, required=True, help="the app folder of the checkout")
    ap.add_argument("--shipped", type=Path, required=True, help="the staged or installed app folder")
    args = ap.parse_args(argv)
    if not (args.shipped / "myrecall.py").is_file():
        print(f"{args.shipped} has no myrecall.py", file=sys.stderr)
        return 1
    problems = missing(args.source, args.shipped)
    for p in problems:
        print(p, file=sys.stderr)
    if not problems:
        print(f"Every app module imported under {args.shipped} is shipped.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
