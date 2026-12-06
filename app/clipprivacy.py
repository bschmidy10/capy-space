"""Clipboard-scoped SQLite erasure and non-waiting WAL cleanup."""
from contextlib import closing, contextmanager
from functools import lru_cache
import logging
import os
import sqlite3
import capydb
import threading

_log = logging.getLogger(__name__)
_pending = set()
_lock = threading.Lock()


@lru_cache(maxsize=1)
def _native_fts_erasure():
    # 3.45.1 accepts the command but can leave an invalid empty segment. Check the
    # loaded FTS5 implementation once, entirely in memory, using the same external-content mode.
    if sqlite3.sqlite_version_info < (3, 42, 0):
        return False
    with closing(sqlite3.connect(":memory:")) as probe:
        try:
            probe.executescript("""
                CREATE TABLE docs(id INTEGER PRIMARY KEY, text TEXT);
                CREATE VIRTUAL TABLE idx USING fts5(text,content='docs',content_rowid='id');
                INSERT INTO idx(idx,rank) VALUES('secure-delete',1);
                INSERT INTO docs VALUES(1,'first'),(2,'second');
                INSERT INTO idx(rowid,text) VALUES(1,'first');
                INSERT INTO idx(rowid,text) VALUES(2,'second');
                BEGIN;
                DELETE FROM docs WHERE id=1;
                INSERT INTO idx(idx,rowid,text) VALUES('delete',1,'first');
                COMMIT;
                INSERT INTO idx(idx,rank) VALUES('integrity-check',1);
            """)
        except sqlite3.DatabaseError:
            return False
    return True


def configure_fts(c, *, existing=False):
    if sqlite3.sqlite_version_info < (3, 42, 0):
        return
    mode = int(_native_fts_erasure())
    row = c.execute("SELECT v FROM clips_fts_config WHERE k='secure-delete'").fetchone()
    if row is not None and row[0] == mode:
        return
    c.execute("INSERT INTO clips_fts(clips_fts,rank) VALUES('secure-delete',?)", (mode,))
    if existing:
        # Discard old delete keys and rebuild from surviving text when changing modes.
        c.execute("INSERT INTO clips_fts(clips_fts) VALUES('rebuild')")


def _checkpoint(c, requested):
    with _lock:
        if not requested and not _pending:
            return
    file = c.execute("SELECT file FROM pragma_database_list WHERE name='main'").fetchone()[0]
    if not file:  # In-memory database.
        return
    key = os.path.normcase(file)
    with _lock:
        if not requested and key not in _pending:
            return
        # Claim before attempting. A concurrent failed attempt can schedule another retry.
        _pending.discard(key)
    timeout = c.execute("PRAGMA busy_timeout").fetchone()[0]
    try:
        c.execute("PRAGMA busy_timeout=0")
        busy = c.execute("PRAGMA main.wal_checkpoint(TRUNCATE)").fetchone()[0]
    except capydb.errors() as exc:
        busy = True
        if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            _log.warning("Clipboard WAL cleanup deferred (%s)", getattr(exc, "sqlite_errorname", "SQLite error"))
    finally:
        c.execute(f"PRAGMA busy_timeout={timeout:d}")
    if busy:
        # Retry after the next successful clipboard write, including the retention sweep.
        with _lock:
            _pending.add(key)


@contextmanager
def writer(c, *, truncate=False, compact=True):
    """Own the transaction like 'with c'. Call the yielded hook if a conditional deletion occurs."""
    original = c.execute("PRAGMA main.secure_delete").fetchone()[0]
    if original != 1 and c.execute("PRAGMA main.secure_delete=ON").fetchone()[0] != 1:
        raise sqlite3.OperationalError("SQLite clipboard secure deletion is unavailable.")

    def request_checkpoint():
        nonlocal truncate
        truncate = True

    try:
        with c:
            yield request_checkpoint
            if compact and truncate and c.in_transaction and not _native_fts_erasure():
                # Merge away the clipboard FTS delete keys before the same transaction commits.
                c.execute("INSERT INTO clips_fts(clips_fts) VALUES('optimize')")
    finally:
        if original != 1:
            c.execute("PRAGMA main.secure_delete=" + ("FAST" if original == 2 else "OFF"))
    _checkpoint(c, truncate)
