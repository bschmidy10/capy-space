"""Recently deleted: a single deleted moment, clip or saved chat stays restorable for 7 days.

Only one-at-a-time deletes land here. "Delete the last N minutes", "Delete all history" and "Clear clipboard history"
are erasure requests, so they stay permanent and also empty the matching kind from this list.

Each item lives in the history database's recently_deleted table. Its contents (the snapshot's text, the clip, the
chat) are sealed with Capy's data key; only the kind, the times and a snapshot's file name stay readable, so the
retention sweep can purge expired items, and their snapshot files, without unsealing anything.
"""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import chatarchive
import clipprivacy
import clipstore

KEEP_DAYS = 7
KEEP_SECONDS = KEEP_DAYS * 86400
KINDS = ("moment", "clip", "chat")
MAX_LABEL = 120

SCHEMA = """CREATE TABLE IF NOT EXISTS recently_deleted(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL CHECK(kind IN ('moment','clip','chat')),
  deleted_at REAL NOT NULL, item_ts REAL, frame_path TEXT, record BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS recently_deleted_age ON recently_deleted(deleted_at);"""


class Unavailable(LookupError):
    """The item is gone or can no longer be put back."""


def initialize(c):
    c.executescript(SCHEMA)


def _seal(record, encrypt):
    return encrypt(json.dumps(record, ensure_ascii=False).encode("utf-8"))


def _open(blob, decrypt):
    return json.loads(decrypt(blob))


def _short(text):
    text = " ".join(str(text or "").split())
    return text if len(text) <= MAX_LABEL else text[:MAX_LABEL - 1] + "…"


def _insert(c, kind, item_ts, record, encrypt, *, frame_path=None, now=None):
    return c.execute("INSERT INTO recently_deleted(kind,deleted_at,item_ts,frame_path,record) VALUES(?,?,?,?,?)",
                     (kind, time.time() if now is None else now, item_ts, frame_path, _seal(record, encrypt))).lastrowid


# --------------------------------------------------------------------------- moving items in

def trash_frame(c, frame_id, encrypt, *, invalidate=None, now=None) -> int:
    """Move one snapshot's row here. Its image files stay where they are until the item is purged."""
    row = c.execute("SELECT * FROM frames WHERE id=?", (int(frame_id),)).fetchone()
    if row is None:
        return 0
    record = {k: row[k] for k in row.keys() if k not in ("emb", "compacted")}
    with c:
        _insert(c, "moment", row["ts"], record, encrypt, frame_path=row["path"], now=now)
        deleted = c.execute("DELETE FROM frames WHERE id=? AND path IS ?", (row["id"], row["path"])).rowcount
    if invalidate:
        invalidate()
    return deleted


def trash_clip(c, cid, encrypt, decrypt, *, now=None) -> int:
    """Copy one clip here and delete it. The caller owns a clipprivacy writer's transaction, as for clipstore.delete."""
    cid = clipstore.canonical_id(c, cid)
    row = c.execute("""SELECT c.ts,c.app,c.title,c.text,c.kind,c.pinned,p.protected FROM clips c
                       LEFT JOIN clip_payloads p ON p.id=c.id WHERE c.id=?""", (cid,)).fetchone()
    if row is None:
        return 0
    ts, app, title, text, kind, pinned, protected = row
    record = {"ts": ts, "app": app, "title": title, "text": text, "kind": kind, "pinned": bool(pinned),
              "payload": base64.b64encode(decrypt(protected)).decode("ascii") if protected is not None else None}
    _insert(c, "clip", ts, record, encrypt, now=now)
    return clipstore.delete(c, cid)


def trash_chat(c, data, chat_id, encrypt, check, *, now=None):
    """Move a saved chat's sealed file here, then remove the file."""
    path = chatarchive._path(data, chat_id)
    check()
    blob = path.read_bytes()
    with c:
        _insert(c, "chat", None, {"chat_id": chat_id, "file": base64.b64encode(blob).decode("ascii")}, encrypt, now=now)
        chatarchive.delete_chat(data, chat_id, check)


# --------------------------------------------------------------------------- listing

def _label(kind, record, decrypt):
    if kind == "moment":
        return _short(" · ".join(x for x in (record.get("app"), record.get("title")) if x) or "Screen snapshot")
    if kind == "clip":
        if record.get("kind") == "text":
            return _short(record.get("text"))
        return _short(record.get("text") or {"image": "Image", "files": "Files"}.get(record.get("kind"), "Clip"))
    try:
        return _short(json.loads(decrypt(base64.b64decode(record["file"])))["title"])
    except (ValueError, KeyError, TypeError):
        return "Saved chat"


def items(c, decrypt, frames: Path, *, now=None, kind=None) -> list[dict]:
    now = time.time() if now is None else now
    expire(c, frames, now=now)
    sql = "SELECT id,kind,deleted_at,item_ts,record FROM recently_deleted"
    args: tuple = ()
    if kind is not None:
        if kind not in KINDS:
            raise ValueError("Choose moments, clips or chats.")
        sql, args = sql + " WHERE kind=?", (kind,)
    out = []
    for tid, k, deleted_at, item_ts, blob in c.execute(sql + " ORDER BY deleted_at DESC,id DESC", args).fetchall():
        record = _open(blob, decrypt)
        out.append({"id": tid, "kind": k, "label": _label(k, record, decrypt), "deleted_at": deleted_at,
                    "item_ts": item_ts, "expires_at": deleted_at + KEEP_SECONDS,
                    "days_left": max(0, int((deleted_at + KEEP_SECONDS - now + 86399) // 86400))})
    return out


# --------------------------------------------------------------------------- restore

def restore(c, tid, *, data: Path, frames: Path, encrypt, decrypt, check, invalidate=None) -> dict:
    row = c.execute("SELECT kind,record FROM recently_deleted WHERE id=?", (int(tid),)).fetchone()
    if row is None:
        raise Unavailable("That item is no longer in Recently deleted.")
    kind, record = row[0], _open(row[1], decrypt)
    if kind == "moment":
        result = _restore_frame(c, tid, record, frames, invalidate)
    elif kind == "clip":
        result = _restore_clip(c, tid, record, encrypt)
    else:
        result = _restore_chat(c, tid, record, data, check)
    return {"ok": True, "kind": kind, **result}


def _restore_frame(c, tid, record, frames, invalidate):
    path = record.get("path")
    if not path or not (frames / (path + ".bin")).exists():
        with c:
            c.execute("DELETE FROM recently_deleted WHERE id=?", (tid,))
        raise Unavailable("That snapshot's image is gone, so it can't be restored.")
    columns = {r[1] for r in c.execute("PRAGMA table_info(frames)")}
    fields = [k for k in record if k in columns]
    with c:
        if c.execute("SELECT 1 FROM frames WHERE id=?", (record.get("id"),)).fetchone():
            fields = [k for k in fields if k != "id"]
        fid = c.execute(f"INSERT INTO frames({','.join(fields)}) VALUES({','.join('?' * len(fields))})",
                        [record[k] for k in fields]).lastrowid
        c.execute("DELETE FROM recently_deleted WHERE id=?", (tid,))
    if invalidate:
        invalidate()
    return {"frame_id": fid, "ts": record.get("ts")}


def _restore_clip(c, tid, record, encrypt):
    payload = base64.b64decode(record["payload"]) if record.get("payload") else None
    cid = clipstore.record(c, record["kind"], record["text"], payload, record["ts"], record.get("app"),
                           record.get("title"), encrypt)
    if cid is None:
        raise Unavailable("That clip can't be restored.")
    with clipprivacy.writer(c) as checkpoint:
        c.execute("BEGIN IMMEDIATE")
        if record.get("pinned"):
            try:
                clipstore.set_pin(c, cid, True)
            except KeyError:
                pass
        c.execute("DELETE FROM recently_deleted WHERE id=?", (tid,))
        checkpoint()
    return {"clip_id": cid}


def _restore_chat(c, tid, record, data, check):
    path = chatarchive._path(data, record["chat_id"])
    check()
    if path.exists():
        raise Unavailable("A saved chat with that name already exists.")
    folder = path.parent
    folder.mkdir(mode=0o700, exist_ok=True)
    if sum(1 for p in folder.glob("*.chat") if chatarchive._ID.fullmatch(p.stem)) >= chatarchive.MAX_ARCHIVES:
        raise Unavailable("Delete a saved chat before restoring another.")
    staging = folder / (".restore-" + record["chat_id"])
    staging.write_bytes(base64.b64decode(record["file"]))
    try:
        staging.replace(path)
    except OSError:
        staging.unlink(missing_ok=True)
        raise
    with c:
        c.execute("DELETE FROM recently_deleted WHERE id=?", (tid,))
    return {"chat_id": record["chat_id"]}


# --------------------------------------------------------------------------- permanent deletion

def _purge_rows(c, frames: Path, where, args) -> int:
    paths = [p for (p,) in c.execute(f"SELECT frame_path FROM recently_deleted WHERE kind='moment' AND ({where})", args)]
    with clipprivacy.writer(c) as checkpoint:
        c.execute("BEGIN IMMEDIATE")
        count = c.execute(f"DELETE FROM recently_deleted WHERE {where}", args).rowcount
        if count:
            checkpoint()
    for path in paths:
        if not path or c.execute("SELECT 1 FROM frames WHERE path=?", (path,)).fetchone():
            continue  # restored meanwhile, or the name is in use again
        for suffix in ("", "_t"):
            try:
                (frames / (path + suffix + ".bin")).unlink(missing_ok=True)
            except OSError:
                pass  # in use: the file goes with the next sweep of its folder
    return count


def purge(c, tid, frames: Path) -> int:
    return _purge_rows(c, frames, "id=?", (int(tid),))


def empty(c, frames: Path, kind=None) -> int:
    if kind is None:
        return _purge_rows(c, frames, "1=1", ())
    if kind not in KINDS:
        raise ValueError("Choose moments, clips or chats.")
    return _purge_rows(c, frames, "kind=?", (kind,))


def expire(c, frames: Path, *, now=None) -> int:
    cutoff = (time.time() if now is None else now) - KEEP_SECONDS
    if not c.execute("SELECT 1 FROM recently_deleted WHERE deleted_at<? LIMIT 1", (cutoff,)).fetchone():
        return 0
    return _purge_rows(c, frames, "deleted_at<?", (cutoff,))
