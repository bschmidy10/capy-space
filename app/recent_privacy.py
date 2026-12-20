"""Short-lived, single-use preview of one fixed hour. Never log or return the content."""
import secrets
import threading
import time

import capymem
import clipprivacy
import history
import promises
import recentlydeleted
import sim


class Expired(ValueError):
    pass


_lock = threading.Lock()
_pending: dict = {}


def _items(c, start, end):
    def rows(table, extra=""):
        return tuple(c.execute(f"SELECT id,ts FROM {table} WHERE ts BETWEEN ? AND ? {extra} ORDER BY id",
                               (start, end)).fetchall())

    def collect(store, field, include):
        return tuple((r["id"], r[field]) for r in store.load()["items"]
                     if include(r) and start <= r.get(field, 0) <= end)

    history.check()
    result = {
        "moments": rows("frames"),
        "copies": rows("clips", "AND pinned=0"),
        "bin": tuple(c.execute("SELECT id FROM recently_deleted WHERE kind IN ('clip','moment') "
                               "AND item_ts BETWEEN ? AND ? ORDER BY id", (start, end))),
        "memories": collect(capymem, "updated", lambda r: r.get("source") == "learned"),
        "promises": collect(promises, "found", lambda r: r.get("source", {}).get("kind") == "screen"),
        "traces": tuple(t["id"] for t in sim.traces(None) if isinstance(t, dict) and t.get("id")
                        and isinstance(t.get("t"), (int, float)) and start <= t["t"] <= end),
    }
    history.check()
    return result


def preview(c):
    now = time.time()
    token = secrets.token_urlsafe(24)
    with _lock:
        items = _items(c, now - 3600, now)
        _pending.clear()
        _pending[token] = (time.monotonic() + 90, now, items)
    return {"token": token, "end": now, "counts": {k: len(v) for k, v in items.items()}}


def confirm(c, app, token):
    with _lock:
        plan = _pending.pop(token, None) if isinstance(token, str) else None
    if not plan or time.monotonic() >= plan[0]:
        raise Expired()
    _, end, items = plan
    bounds = (end - 3600, end)
    if items != _items(c, *bounds):
        raise Expired()
    history.check()
    with clipprivacy.writer(c, truncate=True):
        c.execute("BEGIN IMMEDIATE")
        for cid, ts in items["copies"]:
            c.execute("DELETE FROM clips WHERE id=? AND ts=? AND pinned=0", (cid, ts))
        history.check()
    app.delete_frames(c, "ts BETWEEN ? AND ?", bounds)
    history.check()
    recentlydeleted._purge_rows(c, app.FRAMES, "kind IN ('clip','moment') AND item_ts BETWEEN ? AND ?", bounds)
    for store, name, field in ((capymem, "memories", "updated"), (promises, "promises", "found")):
        history.check()
        if not items[name]:
            continue
        with store._lock:
            data = store.load()
            removed = set(items[name])
            kept = [r for r in data["items"] if (r["id"], r.get(field)) not in removed]
            store.save({**data, "items": kept})
    history.check()
    if items["traces"]:
        sim.prune_traces(None, remove_ids=items["traces"])
    if any(_items(c, *bounds).values()):
        raise Expired()
    return {"ok": True}
