"""Keep one long module in several files.

A module can move groups of its definitions into part files (app/<part>.py) and run them with load() at its end. Each
part runs as <module>.<part> and reaches the module's other names through the module object that owner() returns
(``web.fetch``, ``agent.MAC``), so a patch or an assignment on the module reaches every caller, as when the module was
one file. Each load of the module runs its own copies of its parts: tests and qualification load fresh copies of a
module for a clean profile, and a part only ever reads the copy that loaded it.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def load(module_name: str, parts: tuple[str, ...]) -> None:
    """Run each part file in order and copy the names in its __all__ onto the module."""
    module = sys.modules[module_name]
    folder = Path(str(module.__file__)).parent
    for name in parts:
        spec = importlib.util.spec_from_file_location(f"{module_name}.{name}", folder / f"{name}.py")
        if spec is None or spec.loader is None:
            raise ImportError(f"{module_name} has no part {name}")
        part = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = part  # as import does; dataclasses look a class's module up there
        spec.loader.exec_module(part)
        for key in part.__all__:
            setattr(module, key, getattr(part, key))


def owner(part_name: str) -> ModuleType:
    """The module a part file belongs to, from the part's __name__ (<module>.<part>)."""
    return sys.modules[part_name.rpartition(".")[0]]
