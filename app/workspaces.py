"""Encrypted bookmarks and user-saved search filters."""
from datetime import date
import json
import math
import os
import tempfile
import threading

import history


_lock = threading.Lock()
_MAX_BYTES = 64 * 1024
_MAX_ENCRYPTED_BYTES = _MAX_BYTES * 4 // 3 + 2048


def _read(path, decrypt):
    if not path.is_file():
        return {"history": {}, "files": {}, "bookmarks": {}}
    with path.open("rb") as stream:
        blob = stream.read(_MAX_ENCRYPTED_BYTES + 1)
    if len(blob) > _MAX_ENCRYPTED_BYTES:
        raise ValueError("The saved workspace is too large.")
    payload = decrypt(blob)
    if len(payload) > _MAX_BYTES:
        raise ValueError("The saved workspace is too large.")
    return json.loads(payload)


def _day(value):
    """'' or a calendar day written YYYY-MM-DD."""
    if value == "":
        return True
    try:
        return isinstance(value, str) and len(value) == 10 and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _filter(kind, value):
    if not isinstance(value, dict):
        raise ValueError("Choose a valid search filter.")
    if kind == "history":
        app, days = value.get("app", ""), value.get("days", 0)
        site, start, end = value.get("site", ""), value.get("from", ""), value.get("to", "")
        if (isinstance(app, str) and len(app) <= 120 and type(days) is int and days in (0, 1, 7, 30)
                and isinstance(site, str) and (not site.strip() or history.site_key(site))
                and all(_day(d) for d in (start, end)) and not (start and end and end < start)):
            extra = {"site": history.site_key(site) or "", "from": start, "to": end}
            return {"app": app.strip(), "days": 0 if start or end else days, **{k: v for k, v in extra.items() if v}}
    else:
        query, mode, sort, order = (value.get(key) for key in ("query", "mode", "sort", "order"))
        if (isinstance(query, str) and len(query) <= 200 and mode in ("name", "path", "semantic")
                and sort in ("name", "path", "mtime", "size", "extension", "kind") and order in ("asc", "desc")):
            return {"query": query, "mode": mode, "sort": sort, "order": order}
    raise ValueError("Choose a valid search filter.")


def update(data, decrypt, encrypt, check, body=None, *, frame=None):
    path = data / "workspace.capy"
    with _lock:
        check()
        state = _read(path, decrypt)
        check()
        if body is None:
            return state
        kind, action = body.get("kind"), body.get("action")
        if kind not in ("bookmarks", "history", "files") or action not in ("save", "remove"):
            raise ValueError("Choose a workspace action.")
        name = body.get("name")
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 80 or any(ord(ch) < 32 for ch in name):
            raise ValueError("Enter a label up to 80 characters.")
        name = name.strip()
        entries = state[kind]
        if action == "remove":
            entries.pop(name, None)
        elif kind == "bookmarks":
            fid, ts = body.get("id"), body.get("ts")
            if (type(fid) is not int or not 0 < fid < 2**63 or type(ts) not in (float, int)
                    or not math.isfinite(ts) or frame is None or not frame(fid, ts)):
                raise ValueError("The screenshot is no longer available.")
            entries[name] = {"id": fid, "ts": ts}
        else:
            entries[name] = _filter(kind, body.get("value"))
        payload = json.dumps(state, ensure_ascii=False).encode()
        if len(entries) > (100 if kind == "bookmarks" else 30) or len(payload) > _MAX_BYTES:
            raise ValueError("Remove an existing entry before adding another.")
        with tempfile.NamedTemporaryFile(dir=data, prefix=".workspace-", delete=False) as stream:
            staging = stream.name
            try:
                stream.write(encrypt(payload))
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                check()
                os.replace(staging, path)
            finally:
                if os.path.exists(staging):
                    os.unlink(staging)
        return state
