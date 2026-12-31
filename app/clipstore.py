"""Local clipboard storage. Manager search uses local text only, including eligible image transcripts."""
import hashlib
import json
import string
import unicodedata

import clipprivacy
import clipsuggest
import nativeclipboard

KINDS = {"text", "rich", "files", "image"}
MAX_BYTES = 4 * 1024 * 1024
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 24 * 1024 * 1024
MAX_IMAGE_SIDE = 16_384
MAX_TEXT = 20_000
MAX_UNPINNED = 1000
MAX_UNPINNED_BYTES = 64 * 1024 * 1024
PNG = b"\x89PNG\r\n\x1a\n"
FIELDS = "id, ts, app, text, pinned, kind, pin_key, image_text"
ORDER = " ORDER BY pinned DESC, pin_order, ts DESC, id DESC"
COST = """length(cast(text AS blob)) + length(cast(lookup AS blob)) +
    length(cast(coalesce(title,'') AS blob)) + length(cast(coalesce(app,'') AS blob)) +
    CASE kind WHEN 'text' THEN 3072 ELSE 0 END + 80"""
TABLE = f"""CREATE TABLE clips(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, app TEXT, title TEXT, text TEXT NOT NULL,
    emb BLOB, pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0,1)),
    pin_key TEXT, pin_order INTEGER, kind TEXT NOT NULL CHECK(kind IN ('text','rich','files','image')),
    digest BLOB NOT NULL UNIQUE, lookup TEXT NOT NULL, legacy INTEGER NOT NULL DEFAULT 0,
    image_text TEXT, cost INTEGER GENERATED ALWAYS AS ({COST}) STORED)"""


def _fold(text):
    return unicodedata.normalize("NFKC", text or "").casefold()


def _lookup(app, text):
    return _fold(app) + "\n" + _fold(text)


def _digest(kind, text, payload=None):
    api = nativeclipboard.installed()
    if api is not None and kind in KINDS and (payload is None or isinstance(payload, bytes)):
        return api.prepare(kind, text, payload)[1]
    return _python_digest(kind, text, payload)


def _python_digest(kind, text, payload=None):
    encoded = text.encode("utf-8")
    h = hashlib.sha256(kind.encode("ascii") + b"\0" + len(encoded).to_bytes(4, "big"))
    h.update(encoded)
    if payload:
        h.update(payload)
    return h.digest()


def _create_aliases(c):
    c.execute("CREATE TABLE clip_aliases(id INTEGER PRIMARY KEY, clip_id INTEGER NOT NULL, ts REAL NOT NULL, app TEXT)")
    c.execute("CREATE INDEX clip_alias_target ON clip_aliases(clip_id,ts)")
    c.execute("CREATE TRIGGER clip_alias_delete AFTER DELETE ON clips BEGIN DELETE FROM clip_aliases WHERE clip_id=old.id; END")


def initialize(c):
    """Upgrade the old text table atomically, preserving its oldest ID and newest source per copy."""
    with clipprivacy.writer(c, truncate=True, compact=False):
        c.execute("BEGIN IMMEDIATE")
        old = {r[1] for r in c.execute("PRAGMA table_xinfo(clips)")}
        if "digest" in old:
            if "image_text" not in old:
                c.execute("ALTER TABLE clips ADD COLUMN image_text TEXT")
            if "pin_key" not in old:
                c.execute("ALTER TABLE clips ADD COLUMN pin_key TEXT")
                c.execute("ALTER TABLE clips ADD COLUMN pin_order INTEGER")
                for order, (cid,) in enumerate(c.execute("SELECT id FROM clips WHERE pinned=1 ORDER BY ts,id").fetchall(), 1):
                    key = string.ascii_lowercase[order - 1] if order <= 26 else None
                    c.execute("UPDATE clips SET pin_order=?,pin_key=? WHERE id=?", (order, key, cid))
                c.execute("DROP INDEX IF EXISTS clips_order")
                c.execute("CREATE INDEX clips_order ON clips(pinned DESC,pin_order,ts DESC,id DESC)")
                c.execute("CREATE UNIQUE INDEX clips_letters ON clips(pin_key) WHERE pin_key IS NOT NULL")
            if "legacy" not in old:
                c.execute("ALTER TABLE clips ADD COLUMN legacy INTEGER NOT NULL DEFAULT 0")
                c.execute("UPDATE clips SET legacy=1")
            if "cost" not in old:
                c.execute(f"ALTER TABLE clips ADD COLUMN cost INTEGER GENERATED ALWAYS AS ({COST}) VIRTUAL")
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='clip_aliases'").fetchone():
                _create_aliases(c)
                c.execute("INSERT INTO clip_aliases SELECT id,id,ts,app FROM clips")
            clipsuggest.initialize(c)
            clipprivacy.configure_fts(c, existing=True)
            return
        if old:
            for trigger in ("clips_ai", "clips_ad"):
                c.execute("DROP TRIGGER IF EXISTS " + trigger)
            c.execute("DROP TABLE IF EXISTS clips_fts")
            c.execute("ALTER TABLE clips RENAME TO clips_legacy")
        c.execute(TABLE)
        _create_aliases(c)
        if old:
            high = c.execute("SELECT coalesce(max(id),0) FROM clips_legacy").fetchone()[0]
            c.create_function("clip_digest", 1, lambda text: _digest("text", text))
            c.create_function("clip_lookup", 2, _lookup)
            try:
                emb = "emb" if "emb" in old else "NULL AS emb"
                c.execute(f"""INSERT INTO clips(id,ts,app,title,text,emb,kind,digest,lookup,legacy)
                    SELECT oldest,ts,app,title,body,emb,'text',clip_digest(body),clip_lookup(app,body),1
                    FROM (SELECT min(id) OVER (PARTITION BY coalesce(text,'')) AS oldest,
                        row_number() OVER (PARTITION BY coalesce(text,'') ORDER BY ts DESC,id DESC) AS recent,
                        ts,app,title,coalesce(text,'') AS body,{emb} FROM clips_legacy) WHERE recent=1""")
            finally:
                c.create_function("clip_digest", 1, None)
                c.create_function("clip_lookup", 2, None)
            c.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name='clips'", (high,))
            c.execute("""INSERT INTO clip_aliases(id,clip_id,ts,app)
                SELECT id,min(id) OVER (PARTITION BY coalesce(text,'')),ts,app FROM clips_legacy""")
            c.execute("DROP TABLE clips_legacy")
        c.execute("CREATE INDEX clips_order ON clips(pinned DESC,pin_order,ts DESC,id DESC)")
        c.execute("CREATE UNIQUE INDEX clips_letters ON clips(pin_key) WHERE pin_key IS NOT NULL")
        c.execute("CREATE INDEX clips_expiry ON clips(ts) WHERE pinned=0")
        c.execute("CREATE INDEX clips_pending ON clips(id) WHERE kind='text' AND emb IS NULL")
        c.execute("CREATE TABLE clip_payloads(id INTEGER PRIMARY KEY, protected BLOB NOT NULL)")
        c.execute("CREATE TRIGGER clip_payload_delete AFTER DELETE ON clips BEGIN DELETE FROM clip_payloads WHERE id=old.id; END")
        clipsuggest.initialize(c)
        c.execute("CREATE VIEW clip_text_search AS SELECT id,text,app FROM clips WHERE kind='text'")
        c.execute("""CREATE VIRTUAL TABLE clips_fts USING fts5(text,app,content='clip_text_search',
                     content_rowid='id',tokenize='unicode61 remove_diacritics 2')""")
        c.execute("""CREATE TRIGGER clips_ai AFTER INSERT ON clips WHEN new.kind='text' BEGIN
            INSERT INTO clips_fts(rowid,text,app) VALUES(new.id,new.text,new.app); END""")
        c.execute("""CREATE TRIGGER clips_ad AFTER DELETE ON clips WHEN old.kind='text' BEGIN
            INSERT INTO clips_fts(clips_fts,rowid,text,app) VALUES('delete',old.id,old.text,old.app); END""")
        c.execute("""CREATE TRIGGER clips_au AFTER UPDATE OF app,text ON clips WHEN old.kind='text'
                     AND (new.app IS NOT old.app OR new.text IS NOT old.text) BEGIN
            INSERT INTO clips_fts(clips_fts,rowid,text,app) VALUES('delete',old.id,old.text,old.app);
            INSERT INTO clips_fts(rowid,text,app) VALUES(new.id,new.text,new.app); END""")
        clipprivacy.configure_fts(c)
        if old:
            c.execute("INSERT INTO clips_fts(clips_fts) VALUES('rebuild')")


def file_paths(payload):
    paths = json.loads(payload.decode("utf-8"))
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p and "\0" not in p for p in paths):
        raise ValueError("Invalid file list.")
    return paths


def command_body(raw):
    """Require an explicit object and reject ambiguous duplicate fields on manager writes."""
    def unique(pairs):
        parsed = dict(pairs)
        if len(parsed) != len(pairs):
            raise ValueError("Duplicate clipboard command field.")
        return parsed

    result = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(result, dict):
        raise ValueError("Invalid clipboard command.")
    return result


def canonical_id(c, cid):
    alias = c.execute("SELECT clip_id FROM clip_aliases WHERE id=?", (cid,)).fetchone()
    return alias[0] if alias else cid


def timeline(c):
    return c.execute("""SELECT id,ts,app FROM clip_aliases UNION ALL
        SELECT id,ts,app FROM clips c WHERE NOT EXISTS
        (SELECT 1 FROM clip_aliases a WHERE a.clip_id=c.id AND a.ts=c.ts AND a.app IS c.app)
        ORDER BY ts,id""").fetchall()


def prune(c):
    if c.in_transaction:
        return _prune(c)
    with clipprivacy.writer(c) as checkpoint:
        c.execute("BEGIN IMMEDIATE")
        count = _prune(c)
        if count:
            checkpoint()
        return count


def _prune(c):
    # Older installations retain their configured age policy. Pins consume no rolling-history budget.
    api = nativeclipboard.installed()
    if api is not None:
        c.execute(api.sql[nativeclipboard.PRUNE], (MAX_UNPINNED, MAX_UNPINNED_BYTES))
        return c.execute("SELECT changes()").fetchone()[0]
    c.execute("""WITH usage AS (
        SELECT c.id, row_number() OVER recent AS n,
               sum(c.cost + coalesce(length(p.protected),0)) OVER recent AS bytes
        FROM clips c LEFT JOIN clip_payloads p ON p.id=c.id WHERE c.pinned=0 AND c.legacy=0
        WINDOW recent AS (ORDER BY c.ts DESC,c.id DESC ROWS UNBOUNDED PRECEDING))
        DELETE FROM clips WHERE id IN (SELECT id FROM usage WHERE n>? OR bytes>?)""",
        (MAX_UNPINNED, MAX_UNPINNED_BYTES))
    return c.execute("SELECT changes()").fetchone()[0]


def record(c, kind, text, payload, ts, app, title, protect):
    if kind not in KINDS or not isinstance(text, str) or not text.strip() or len(text.encode("utf-16-le")) > 2 * MAX_TEXT:
        return
    if kind == "text":
        if payload is not None:
            return
    else:
        limit = MAX_IMAGE_BYTES if kind == "image" else MAX_BYTES
        if not isinstance(payload, bytes) or not 0 < len(payload) <= limit:
            return
        if kind == "image" and not payload.startswith(PNG):
            return
    if kind != "text":
        title = None
    api = nativeclipboard.installed()
    prepared = api.prepare(kind, text, payload, file_label=True) if api is not None else None
    if prepared is not None:
        text, digest = prepared
    else:
        if kind == "files":
            paths = file_paths(payload)
            text = "\n".join(path.replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1] for path in paths)
        digest = _python_digest(kind, text, payload)
    lookup = _lookup(app, text)
    with clipprivacy.writer(c) as checkpoint:
        c.execute("BEGIN IMMEDIATE")
        if kind == "image":
            existing = c.execute("SELECT image_text FROM clips WHERE digest=?", (digest,)).fetchone()
            if existing and existing[0]:
                lookup += "\n" + _fold(existing[0])
        if api is not None:
            cid, cleanup = api.record(c, kind, text, payload, ts, app, title, digest, lookup, protect,
                                      (MAX_UNPINNED, MAX_UNPINNED_BYTES))
            if cleanup:
                checkpoint()
            return cid
        row = c.execute("SELECT id,app,title FROM clips WHERE digest=?", (digest,)).fetchone()
        if row:
            c.execute("""UPDATE clips SET ts=?,title=?,lookup=?,emb=CASE WHEN app IS ? THEN emb END,app=?
                         WHERE id=? AND ts<=?""", (ts, title, lookup, app, app, row[0], ts))
            if prune(c) or row[1] != app or row[2] != title:
                checkpoint()
            return row[0]
        cid = c.execute("""INSERT INTO clips(ts,app,title,text,kind,digest,lookup) VALUES(?,?,?,?,?,?,?)""",
                        (ts, app, title, text, kind, digest, lookup)).lastrowid
        if payload is not None:
            c.execute("INSERT INTO clip_payloads VALUES(?,?)", (cid, protect(payload)))
        if prune(c):
            checkpoint()
        return cid


def expire(c, cutoff):
    with clipprivacy.writer(c) as checkpoint:
        api = nativeclipboard.installed()
        sql = api.sql[nativeclipboard.EXPIRE] if api is not None else "DELETE FROM clips WHERE pinned=0 AND ts<?"
        deleted = c.execute(sql, (cutoff,)).rowcount
        if deleted:
            checkpoint()
        return deleted


def _remove(c, op, fallback, args):
    api = nativeclipboard.installed()
    sql = api.sql[op] if api is not None else fallback
    if c.in_transaction:
        # The HTTP owner already holds clipprivacy.writer(truncate=True) and has checked its grant.
        if c.execute("PRAGMA main.secure_delete").fetchone()[0] != 1:
            raise RuntimeError("Clipboard deletion requires a secure writer.")
        return c.execute(sql, args).rowcount
    with clipprivacy.writer(c) as checkpoint:
        c.execute("BEGIN IMMEDIATE")
        count = c.execute(sql, args).rowcount
        if count:
            checkpoint()
        return count


def delete(c, cid):
    """Delete one canonical or legacy ID. An outer transaction must own a truncating privacy writer."""
    return _remove(c, nativeclipboard.DELETE,
                   "DELETE FROM clips WHERE id=coalesce((SELECT clip_id FROM clip_aliases WHERE id=?1),?1)", (cid,))


def clear(c, keep_pinned=False):
    """Clear records. An outer transaction must own a truncating privacy writer."""
    if type(keep_pinned) is not bool:
        raise ValueError("Invalid clipboard clear option.")
    op = nativeclipboard.CLEAR_UNPINNED if keep_pinned else nativeclipboard.CLEAR_ALL
    return _remove(c, op, "DELETE FROM clips WHERE pinned=0" if keep_pinned else "DELETE FROM clips", ())


def set_pin(c, cid, pinned):
    """Called in the caller's write transaction. Repeating a pin never reshuffles the row or its key."""
    if not c.in_transaction:
        c.execute("BEGIN IMMEDIATE")
    api = nativeclipboard.installed()
    if api is not None and nativeclipboard.SET_PIN in api.sql:
        row = c.execute(api.sql[nativeclipboard.PIN_STATE], (cid,)).fetchone()
        if row is None:
            raise KeyError(cid)
        if bool(row[1]) == pinned:
            return row[2]
        key = c.execute(api.sql[nativeclipboard.SET_PIN], (int(pinned), row[0])).fetchone()[0]
        if not pinned:
            prune(c)
        return key
    cid = canonical_id(c, cid)
    row = c.execute("SELECT pinned,pin_key FROM clips WHERE id=?", (cid,)).fetchone()
    if row is None:
        raise KeyError(cid)
    if bool(row[0]) == pinned:
        return row[1]
    key = order = None
    if pinned:
        used = {r[0] for r in c.execute("SELECT pin_key FROM clips WHERE pin_key IS NOT NULL")}
        key = next((letter for letter in string.ascii_lowercase if letter not in used), None)
        order = c.execute("SELECT coalesce(max(pin_order),0)+1 FROM clips WHERE pinned=1").fetchone()[0]
    c.execute("UPDATE clips SET pinned=?,pin_key=?,pin_order=? WHERE id=?", (int(pinned), key, order, cid))
    if not pinned:
        prune(c)
    return key


def page(c, query="", limit=50, offset=0, cid=None):
    """Stable pins first; recent exact substrings precede ordered-character matches in the history."""
    def public(row):
        result = {**dict(row), "pinned": bool(row["pinned"])}
        if row["kind"] != "image" or not row["image_text"]:
            del result["image_text"]
        return result

    select = "SELECT " + FIELDS + " FROM clips"
    if cid is not None:
        row = c.execute(select + " WHERE id=?", (canonical_id(c, cid),)).fetchone()
        return {"items": [public(row)] if row else [], "more": False}
    query = _fold(query.strip())
    if not query:
        rows = c.execute(select + ORDER + " LIMIT ? OFFSET ?", (limit + 1, offset)).fetchall()
    else:
        # Stream ordered groups and apply paging once, without ranking/copying every matching body.
        exact = "instr(lookup,?)>0"
        fuzzy = "lookup LIKE ? ESCAPE '\\'"
        pattern = None
        if 2 <= len(query) <= 40:
            escaped = [ch.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for ch in query if not ch.isspace()]
            pattern = "%" + "%".join(escaped) + "%"
        pins = select + " WHERE pinned=1 AND (" + exact + (" OR " + fuzzy if pattern else "") + ") ORDER BY pin_order,id"
        recent = select + " WHERE pinned=0 AND " + exact + " ORDER BY ts DESC,id DESC"
        groups = [pins, recent]
        args = [query, pattern, query] if pattern else [query, query]
        if pattern:
            groups.append(select + " WHERE pinned=0 AND " + fuzzy + " AND instr(lookup,?)=0 ORDER BY ts DESC,id DESC")
            args.extend((pattern, query))
        sql = " UNION ALL ".join("SELECT * FROM (" + group + ")" for group in groups)
        rows = c.execute(sql + " LIMIT ? OFFSET ?", (*args, limit + 1, offset)).fetchall()
    return {"items": [public(r) for r in rows[:limit]], "more": len(rows) > limit}


def number(value, minimum, maximum):
    if not isinstance(value, str) or len(value) > 19 or not value.isascii() or not value.isdecimal():
        raise ValueError("Invalid clipboard number.")
    result = int(value)
    if not minimum <= result <= maximum:
        raise ValueError("Clipboard number out of range.")
    return result


def manager_args(qs):
    if any(key not in {"q", "limit", "offset", "id"} or len(values) != 1 for key, values in qs.items()):
        raise ValueError("Invalid clipboard search.")
    q = qs.get("q", [""])[0]
    if len(q) > 300 or "\0" in q:
        raise ValueError("Invalid clipboard search.")
    return (q, number(qs.get("limit", ["50"])[0], 1, 200),
            number(qs.get("offset", ["0"])[0], 0, 2**63-1),
            number(qs["id"][0], 1, 2**63-1) if "id" in qs else None)


def entry(c, cid, unprotect):
    row = c.execute("""SELECT kind,text,protected FROM clips LEFT JOIN clip_payloads USING(id)
                       WHERE id=?""", (cid,)).fetchone()
    if row is None:
        return None
    kind, text, protected = row
    if kind != "text" and protected is None:
        raise ValueError("Clipboard payload is unavailable.")
    payload = unprotect(protected) if protected is not None else None
    if kind == "files":
        text = "\n".join(file_paths(payload))
    return kind, text, payload


PIN_KEYS = string.ascii_lowercase + "[];',./-=\\"


class PinConflict(ValueError):
    pass


def manage_pin(c, cid, body):
    """Mutate one pin under the caller's writer lock. Never swap key bindings on reorder."""
    row = c.execute("SELECT app,kind,text FROM clips WHERE id=? AND pinned=1", (cid,)).fetchone()
    if not row:
        raise KeyError(cid)
    if set(body) == {"key"}:
        key = body["key"]
        if not isinstance(key, str) or (key and (len(key) != 1 or key not in PIN_KEYS)):
            raise ValueError
        if key and c.execute("SELECT 1 FROM clips WHERE pin_key=? AND id<>?", (key, cid)).fetchone():
            raise PinConflict("That shortcut is assigned to another pin.")
        c.execute("UPDATE clips SET pin_key=? WHERE id=?", (key or None, cid))
    elif set(body) == {"text", "previous"}:
        import redact
        text = body["text"]
        if row[1] != "text" or not isinstance(text, str) or not text.strip() or "\0" in text or len(text.encode("utf-16-le")) > MAX_TEXT * 2:
            raise ValueError
        if body["previous"] != row[2]:
            raise PinConflict("This pin changed. Reload before editing.")
        if redact.unsafe_copy(text):
            raise PinConflict("Capy cannot save sensitive text in a pin.")
        digest = _digest("text", text)
        if c.execute("SELECT 1 FROM clips WHERE digest=? AND id<>?", (digest, cid)).fetchone():
            raise PinConflict("An identical clip already exists.")
        c.execute("UPDATE clips SET text=?,digest=?,lookup=?,emb=NULL WHERE id=?",
                  (text, digest, _lookup(row[0], text), cid))
    elif set(body) == {"target"} and type(body["target"]) is int:
        ids = [r[0] for r in c.execute("SELECT id FROM clips WHERE pinned=1 ORDER BY pin_order,id")]
        if body["target"] not in ids:
            raise PinConflict("The destination pin is no longer available.")
        start, end = ids.index(cid), ids.index(body["target"])
        ids.insert(end, ids.pop(start))
        c.executemany("UPDATE clips SET pin_order=? WHERE id=?", enumerate(ids, 1))
    else:
        raise ValueError
