"""The privacy dashboard: what Capy records right now, what it never records, how much disk each part of its data
uses, and every connection beyond this computer that Capy Shield let through since the service started.

Read-only. It reports settings and sizes; it never opens history, notes or other recorded content.
"""
from __future__ import annotations

import os
from pathlib import Path
import threading
import time
from typing import Any

import historyrules
import shieldpolicy

# Top-level names in the data folder, grouped into the parts people recognize. Anything else counts as "Other".
_PARTS = (
    ("snapshots", "Screen snapshots", ("frames",)),
    ("history", "Screen history text and search", ("myrecall.db", "myrecall.db-wal", "myrecall.db-shm")),
    ("files", "File search index", ("files.db", "files.db-wal", "files.db-shm")),
    ("meetings", "Meeting notes", ("meetings",)),
    ("captions", "Saved caption transcripts", ("captions",)),
    ("chats", "Saved chats", ("saved-chats",)),
    ("received", "Files received from your devices", ("capysend",)),
    ("web", "Web answer cache", ("webimg",)),
    ("reports", "Reports", ("reports",)),
)
_LOG_SUFFIXES = (".log", ".log.1", ".log.2", ".log.3")
_CACHE_SECONDS = 60
_cache: dict[str, Any] = {"at": 0.0, "key": None, "value": None}
_cache_lock = threading.Lock()


def _size(path: Path) -> int:
    """Bytes on disk under path, without following links. A file that vanishes mid-walk is skipped."""
    try:
        if path.is_symlink():
            return 0
        if path.is_file():
            return path.stat().st_size
    except OSError:
        return 0
    total = 0
    stack = [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def storage(root: Path) -> dict:
    """Bytes per part of Capy's folder: recorded data, logs, AI models and settings. Cached for a minute."""
    root = Path(root)
    with _cache_lock:
        if _cache["key"] == str(root) and time.monotonic() - _cache["at"] < _CACHE_SECONDS:
            return _cache["value"]
    data = root / "data"
    owner = {}
    for key, _, names in _PARTS:
        for name in names:
            owner[name] = key
    sizes = {key: 0 for key, _, _ in _PARTS}
    logs = other = 0
    try:
        children = list(data.iterdir())
    except OSError:
        children = []
    for child in children:
        name = child.name
        if name in owner:
            sizes[owner[name]] += _size(child)
        elif name.endswith(_LOG_SUFFIXES):
            logs += _size(child)
        else:
            other += _size(child)
    parts: list[dict[str, Any]] = [{"id": key, "label": label, "bytes": sizes[key]} for key, label, _ in _PARTS]
    parts.append({"id": "logs", "label": "Logs", "bytes": logs})
    parts.append({"id": "other", "label": "Other app data (settings, state, temporary files)", "bytes": other})
    models = _size(root / "models")
    parts.append({"id": "models", "label": "AI models", "bytes": models})
    chat = Path.home() / ".cache" / "geniex" / "models" / "local"
    chat_models = sum(_size(chat / name) for name in ("capy-chat-vl", "capy-chat-small"))
    if chat_models:
        parts.append({"id": "chat_models", "label": "Chat models (~/.cache/geniex)", "bytes": chat_models})
    value = {"folder": str(root), "parts": parts, "total": sum(part["bytes"] for part in parts)}
    with _cache_lock:
        _cache.update(at=time.monotonic(), key=str(root), value=value)
    return value


def _row(key, label, on, detail):
    return {"id": key, "label": label, "on": bool(on), "detail": detail}


def recording(cfg: dict, *, paused: bool, capture_available: bool, mac: bool) -> list[dict]:
    """What Capy keeps, as it is set right now."""
    history_on = not paused and capture_available
    if paused:
        history = "Paused. Nothing new is saved until you resume it."
    elif not capture_available:
        history = "Waiting for Screen Recording permission."
    else:
        history = (f"Pictures and text of the screen every {cfg.get('interval_seconds', 3)} seconds, "
                   f"kept for {cfg.get('retention_days', 30)} days.")
        own = historyrules.history_rules_summary(cfg)
        if own:
            history += f" Kept for their own time: {own}."
    detect = cfg.get("meetings_detect", "ask")
    clipboard_extra = [label for key, label in (("clipboard_images", "images"), ("clipboard_media", "formatting"))
                       if cfg.get(key)]
    return [
        _row("screen_history", "Screen history", history_on, history),
        _row("clipboard", "Clipboard history", cfg.get("clipboard_history"),
             "Text you copy" + (f", with {' and '.join(clipboard_extra)}" if clipboard_extra else "")
             + ". Passwords, secrets and private windows are skipped."),
        _row("files", "File search", cfg.get("fileindex"), "An index of documents and photos in the folders you chose."),
        _row("meetings", "Meeting notes", detect != "off",
             {"ask": "Offered when a call app uses the microphone. Nothing records until you say yes.",
              "auto": "Start by themselves when a call app uses the microphone.",
              "off": "Only when you start them."}.get(detect, "Only when you start them.")),
        _row("captions", "Caption transcripts", cfg.get("captions_save_transcript"),
             "Live Captions text is saved after captions close."),
        _row("wake_word", "“Hey Capy”", cfg.get("wake_word"),
             "Listens on this " + ("Mac" if mac else "PC") + " for the wake word. Audio is not saved."),
        _row("memory", "Capy’s memory", cfg.get("capy_memory"),
             "Things you ask Capy to remember" + (", and facts it notices in chats" if cfg.get("capy_learn") else "") + "."),
        _row("window_context", "Window context", cfg.get("screen_aware"),
             "Reads the window you were using when you ask about it. Not saved."),
        _row("activity_images", "Activity pictures", cfg.get("activity_images"), "Pictures for activity updates."),
    ]


def exclusions(cfg: dict) -> dict:
    """What Capy never records, and the protections applied before anything is saved."""
    return {
        "apps": [str(app) for app in cfg.get("exclude_processes") or []],
        "titles": [str(word) for word in cfg.get("exclude_title_keywords") or []],
        "sites": [str(site) for site in cfg.get("exclude_sites") or []],
        "private_windows": cfg.get("exclude_private", True) is not False,
        "redact_secrets": cfg.get("redact_secrets", True) is not False,
        "locked": cfg.get("lock_with_hello", True) is not False,
    }


def network(cfg: dict) -> dict:
    """Shield's state, the features that may go online, and every connection it allowed since the service started."""
    status = shieldpolicy.status()
    log = shieldpolicy.allowed_requests()
    return {
        "shield": status["enabled"],
        "healthy": status["healthy"],
        "web_answers": bool(cfg.get("web_auto", True)),
        "model_update_checks": bool(cfg.get("model_updates", True)),
        "since": log["since"],
        "limit": log["limit"],
        "requests": log["requests"],
    }


def ai_apps() -> dict:
    """Other AI apps' requests to search Capy's memory (aiaccess.py): who, what kind, when and your answer. The
    search text stays in Capy Shield, which needs unlocking."""
    import aiaccess
    if aiaccess.BROKER is None:
        return {"enabled": False, "requests": []}
    return aiaccess.BROKER.summary()


def summary(cfg: dict, *, root: Path, paused: bool, capture_available: bool, mac: bool) -> dict:
    return {
        "recording": recording(cfg, paused=paused, capture_available=capture_available, mac=mac),
        "excluded": exclusions(cfg),
        "storage": storage(root),
        "network": network(cfg),
        "ai_apps": ai_apps(),
    }
