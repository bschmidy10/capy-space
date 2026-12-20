"""History reads through capy_history.dll, with SQLite compatibility for unstaged and transactional callers."""
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
import ctypes
from functools import lru_cache
import json
import os
import stat
from pathlib import Path, PureWindowsPath
import re
import sqlite3


class UnsafeFramePath(ValueError):
    pass


class Locked(PermissionError):
    pass


_current = ContextVar("capy_history_grant", default=None)


def check():
    current = _current.get()
    if current is not None and not current():
        raise Locked("History access expired.")


@contextmanager
def grant(get_grant, *, expected=None):
    def live():
        try:
            return get_grant()
        except Exception:
            return None

    initial = expected if expected is not None else live()
    if not initial:
        raise Locked("History is locked.")
    token = _current.set(lambda: live() == initial)
    try:
        check()
        yield
    finally:
        _current.reset(token)


def write_body(stream, body):
    if _current.get() is None:
        stream.write(body)
        return True
    view = memoryview(body)
    for start in range(0, len(view), 64 * 1024):
        try:
            check()
        except Locked:
            return False
        stream.write(view[start:start + 64 * 1024])
    return True


def private_get(path):
    return path in ("/api/timeline", "/api/today", "/api/history/apps", "/api/history/sites", "/api/history/week", "/api/search", "/api/rewind", "/api/life/sources") or bool(
        re.fullmatch(r"/(?:api/frame/[0-9]+|img/[0-9]+(?:_t)?)", path))


class Connection(sqlite3.Connection):
    """Only the application's explicitly registered main file may be reopened by Rust."""
    def __init__(self, path, *args, **kwargs):
        super().__init__(path, *args, **kwargs)
        self.history_path = None if kwargs.get("uri") or str(path).startswith("file:") or str(path) in (":memory:", "") else Path(path).absolute()
        self.history_authorizer = False

    def set_authorizer(self, authorizer, /):
        super().set_authorizer(authorizer)
        self.history_authorizer = authorizer is not None


# These SELECTs also serve in-memory connections and callers with an open transaction.
# In those cases reopening the file would lose the caller's SQLite read/write snapshot.
_SQL = {
    "timeline": """SELECT id,ts,app,title FROM frames WHERE ts<=?1 AND (ts<?1 OR id<?2)
        ORDER BY ts DESC,id DESC LIMIT min(200,max(0,?3))""",
    "detail": """SELECT f.id,f.ts,f.app,f.title,f.text,f.width,f.height,
        (SELECT id FROM frames WHERE ts<f.ts ORDER BY ts DESC,id DESC LIMIT 1),
        (SELECT id FROM frames WHERE ts>f.ts ORDER BY ts,id LIMIT 1)
        FROM frames f WHERE f.id=?""",
    "selected": """SELECT ts,path,CASE WHEN ?2 IS NULL THEN text ELSE substr(text,1,?2) END
        FROM frames WHERE id=?1""",
    "identity": "SELECT ts,path FROM frames WHERE id=?",
    "rewind": "SELECT id,ts,app FROM frames ORDER BY ts,id",
    "stats": """SELECT (SELECT count(*) FROM frames),(SELECT min(ts) FROM frames),
        (SELECT max(ts) FROM frames),(SELECT count(*) FROM frames WHERE emb IS NULL)""",
    "matches": """SELECT f.id,snippet(frames_fts,0,'[[',']]',' … ',18) FROM frames_fts
        JOIN frames f ON f.id=frames_fts.rowid WHERE frames_fts MATCH ?1
        AND (?2 IS NULL OR f.ts>=?2) ORDER BY bm25(frames_fts,1.0,2.0,0.5) LIMIT 100""",
    "matches_filtered": """SELECT f.id,snippet(frames_fts,0,'[[',']]',' … ',18) FROM frames_fts
        JOIN frames f ON f.id=frames_fts.rowid WHERE frames_fts MATCH ?1
        AND (?2 IS NULL OR f.ts>=?2) AND (?3 IS NULL OR f.ts<?3) AND (?4 IS NULL OR f.app=?4 COLLATE NOCASE)
        AND (?5 IS NULL OR f.site=?5 OR f.site LIKE '%.'||?5) ORDER BY bm25(frames_fts,1.0,2.0,0.5) LIMIT 100""",
    "filtered": """SELECT id,ts,app,title FROM frames WHERE ts<?1 AND (?2 IS NULL OR ts>=?2)
        AND (?3 IS NULL OR app=?3 COLLATE NOCASE) AND (?4 IS NULL OR site=?4 OR site LIKE '%.'||?4)
        ORDER BY ts DESC,id DESC LIMIT min(200,max(0,?5))""",
    "filter_meta": "SELECT id,ts,app,site FROM frames WHERE id IN (SELECT value FROM json_each(?))",
    "search_meta": """SELECT id,ts,app,title,substr(text,1,400) FROM frames
        WHERE id IN (SELECT value FROM json_each(?))""",
    "timestamps": "SELECT id,ts FROM frames WHERE id IN (SELECT value FROM json_each(?))",
    "evidence": "SELECT id,ts,app,title,text FROM frames WHERE id IN (SELECT value FROM json_each(?))",
    "has_vectors": """SELECT EXISTS(SELECT 1 FROM frames WHERE typeof(emb)='blob'
        AND length(emb)>0 AND length(emb)%4=0)""",
    "vectors": "SELECT id,emb FROM frames WHERE typeof(emb)='blob' AND length(emb)=? ORDER BY id",
    "last_before": "SELECT max(ts) FROM frames WHERE ts<?",
    "day": "SELECT app,title,ts FROM frames WHERE ts>=? AND ts<? ORDER BY ts,id",
    "time_spent": "SELECT app,site,ts FROM frames WHERE ts>=? AND ts<? ORDER BY ts,id",
}

_Emit = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)


class Native:
    def __init__(self, path):
        self.dll = ctypes.CDLL(str(path.resolve(strict=True)), winmode=0x100 | 0x800)
        self.read = self.dll.capy_history_read_v1
        self.read.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, _Emit)
        self.read.restype = ctypes.c_uint32

    def batches(self, path, op, args, consume):
        import shieldpolicy
        shieldpolicy.require_local_storage_path(path)
        encoded_path = str(path).encode("utf-8")
        request = json.dumps({"op": op, "args": args}, allow_nan=False).encode("utf-8")
        failure = []

        @_Emit
        def emit(data, length, packed, size):
            try:
                check()
                rows = json.loads(ctypes.string_at(data, length))
                if size != (len(rows) * args[0] if op == "vectors" else 0):
                    raise OSError("Inconsistent native History batch.")
                consume(rows, ctypes.string_at(packed, size) if size else b"")
                return 1
            except BaseException as exc:
                failure.append(exc)
                return 0

        check()
        code = self.read(encoded_path, len(encoded_path), request, len(request), emit)
        if failure:
            raise failure[0]
        check()
        if code:
            raise sqlite3.DatabaseError(f"Native History read failed ({code}).")


@lru_cache(maxsize=1)
def _installed():
    path = Path(__file__).resolve().parent.parent / "bin" / "capy_history.dll"
    try:
        path.stat()
    except FileNotFoundError:
        return None
    return Native(path)


def _batches(c, op, args, consume):
    check()
    path = c.history_path if isinstance(c, Connection) and not c.in_transaction and not c.history_authorizer else None
    native = _installed() if path else None
    if native is not None:
        native.batches(path, op, args, consume)
    else:
        cursor = c.execute(_SQL[op], args)
        try:
            while batch := cursor.fetchmany(128):
                check()
                if op == "vectors":
                    consume([(r[0],) for r in batch], b"".join(r[1] for r in batch))
                else:
                    consume([tuple(row) for row in batch], b"")
        finally:
            cursor.close()
    check()


def rows(c, op, *args):
    result = []
    _batches(c, op, args, lambda batch, _: result.extend(batch))
    return result


def vectors(c, dimensions):
    ids, packed = [], bytearray()

    def collect(batch, data):
        ids.extend(r[0] for r in batch)
        packed.extend(data)

    if type(dimensions) is not int or not 0 < dimensions <= (2**31 - 1) // 4:
        raise ValueError("Invalid embedding dimension.")
    _batches(c, "vectors", (4 * dimensions,), collect)
    return ids, packed


def model_current(c, model):
    path = getattr(c, "history_path", None)
    if path is None or not isinstance(model, str) or not model:
        return True
    try:
        indexed = (path.parent / "embed_model.txt").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        # This is the existing pre-marker identity in reembed_if_model_changed().
        indexed = "models/nomic-embed-text-v1.5.Q4_K_M.gguf"
    return indexed == model


def timeline(c, before, limit, before_id=None):
    return [dict(zip(("id", "ts", "app", "title"), row))
            for row in rows(c, "timeline", before, before_id, limit)]


_SITE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")


def site_key(value):
    """A website as History stores and filters it: the lowercase host name without "www.", or None.
    Accepts a bare host ("github.com") or a pasted address ("https://www.github.com/x")."""
    if not isinstance(value, str):
        return None
    host = value.strip().lower()
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].rsplit("@", 1)[-1]
    if host.startswith("[") or host.count(":") > 1:
        return None  # IP-literal addresses are not websites to filter by
    host = host.split(":", 1)[0].rstrip(".")
    host = host[4:] if host.startswith("www.") else host
    return host if 0 < len(host) <= 253 and _SITE.fullmatch(host) else None


def site_matches(stored, site):
    return bool(stored) and (stored == site or stored.endswith("." + site))


def filtered(c, before, since=None, until=None, app=None, site=None, limit=96):
    """Newest-first snapshots inside a filter, older than the cursor (and the range's end)."""
    end = before if until is None else min(before, until)
    return [dict(zip(("id", "ts", "app", "title"), row))
            for row in rows(c, "filtered", end, since, app or None, site or None, limit)]


def detail(c, fid):
    found = rows(c, "detail", fid)
    fields = ("id", "ts", "app", "title", "text", "width", "height", "prev", "next")
    return dict(zip(fields, found[0])) if found else None


def selected(c, fid, *, text_limit=None):
    found = rows(c, "selected", fid, text_limit)
    return tuple(found[0]) if found else None


def identity(c, fid):
    found = rows(c, "identity", fid)
    return tuple(found[0]) if found else None


def by_ids(c, op, ids):
    ids = list(map(int, ids))
    if not ids:
        return {}
    fields = {"timestamps": ("id", "ts"), "search_meta": ("id", "ts", "app", "title", "t"),
              "evidence": ("id", "ts", "app", "title", "text"), "filter_meta": ("id", "ts", "app", "site")}[op]
    return {row[0]: dict(zip(fields, row)) for row in rows(c, op, json.dumps(ids))}


def raster(root, stored, decrypt, *, thumbnail=False):
    """Read only an original or thumbnail belonging to the supplied frame root."""
    import capyfind
    import shieldpolicy
    if not isinstance(stored, str):
        raise UnsafeFramePath("Invalid saved frame path.")
    relative = PureWindowsPath(stored)
    if (not relative.parts or relative.anchor or ".." in relative.parts
            or any(":" in p or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved() for p in relative.parts)):
        raise UnsafeFramePath("Invalid saved frame path.")
    path = (root / (stored + ("_t.bin" if thumbnail else ".bin"))).absolute()
    check()
    shieldpolicy.require_local_storage_path(path)
    with ExitStack() as pins:
        for entry in (*reversed(path.parents), path):
            pins.enter_context(capyfind._pin(entry))
        check()
        shieldpolicy.require_local_storage_path(path)
        with path.open("rb") as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise UnsafeFramePath("Invalid saved frame file.")
            raw = source.read(before.st_size + 1)
            after = os.fstat(source.fileno())
            if len(raw) != before.st_size or after.st_mtime_ns != before.st_mtime_ns:
                raise UnsafeFramePath("Saved frame changed.")
        check()
        image = decrypt(raw)
    check()
    return image

