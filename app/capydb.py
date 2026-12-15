"""Keychain-backed SQLCipher indexes on macOS. Other platforms retain SQLite."""
from __future__ import annotations

from contextlib import closing
import hashlib
import hmac
import os
from pathlib import Path
import sqlite3
import tempfile

_HEADER = b"SQLite format 3\0"
_keys: dict[Path, str] = {}
_driver = None
_lease = None


def errors():
    return (sqlite3.Error, _driver.Error) if _driver else (sqlite3.Error,)


def _keyed(path, key, **options):
    c = _driver.connect(path, **options)
    try:
        # The key is derived in memory and consists exclusively of hex digits.
        c.execute(f'PRAGMA key = "{key}"')
        c.execute("PRAGMA temp_store=MEMORY")
        c.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        return c
    except BaseException:
        c.close()
        raise


def connect(path, *, rows=False, readonly=False, **options):
    path = Path(path).absolute()
    key = _keys.get(path)
    target = path.as_uri() + "?mode=ro" if readonly else str(path)
    if readonly:
        options["uri"] = True
    if key is None:
        driver = sqlite3
        c = driver.connect(target, **options)
    else:
        driver = _driver
        # The Windows native reader's Connection wrapper is only used with normal SQLite.
        options.pop("factory", None)
        c = _keyed(target, key, **options)
    if rows:
        c.row_factory = driver.Row
    return c


def _migrate(path, key, announce):
    import shieldpolicy

    sidecars = [path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal")]
    for file in [path, *sidecars]:
        shieldpolicy.require_local_storage_path(file)
        if file.is_symlink() or (file.exists() and (not file.is_file() or file.stat().st_nlink != 1)):
            raise OSError("Capy’s search index and journals must be ordinary local files.")
    if not path.exists():
        if any(file.exists() for file in sidecars):
            raise OSError("Capy’s search index is missing but still has an old journal.")
        return
    with path.open("rb") as stream:
        header = stream.read(len(_HEADER))
    if header and header != _HEADER:
        with closing(_keyed(str(path), key, timeout=5)):
            return
    if not header:
        if any(file.exists() for file in sidecars):
            raise OSError("Capy’s empty search index has an old journal.")
        return

    if announce is not None:
        announce()
    # The service holds the index lease before starting any readers or writers.
    # Fold committed WAL pages into the source before atomically replacing it.
    with tempfile.TemporaryDirectory(prefix=".capy-index-", dir=path.parent) as work:
        candidate = Path(work) / path.name
        with closing(_driver.connect(str(path), timeout=5)) as source:
            source.execute("PRAGMA temp_store=MEMORY")
            if source.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise OSError("Capy’s existing search index is busy. Close other Capy processes and retry.")
            if source.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise OSError("Capy couldn’t close the existing search index journal.")
            version, = source.execute("PRAGMA user_version").fetchone()
            source.execute("ATTACH DATABASE ? AS encrypted KEY ?", (str(candidate), key))
            source.execute("SELECT sqlcipher_export('encrypted')").fetchone()
            source.execute(f"PRAGMA encrypted.user_version={version:d}")
            source.commit()
            source.execute("DETACH DATABASE encrypted")
        with closing(_keyed(str(candidate), key)) as encrypted:
            if encrypted.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise OSError("Capy couldn’t verify its encrypted search index.")
        with candidate.open("rb") as stream:
            if stream.read(len(_HEADER)) == _HEADER:
                raise OSError("Capy’s search index migration produced an unencrypted file.")
            os.fsync(stream.fileno())
        if any(file.exists() for file in sidecars):
            raise OSError("Capy’s old search index still has an active journal.")
        os.replace(candidate, path)


def configure(data, master, *, announce_migration=None):
    """Run before serving requests. Keep the migration lease until process exit."""
    global _driver, _lease
    import fcntl

    from sqlcipher3 import dbapi2

    if len(master) != 32:
        raise ValueError("Capy needs a valid Keychain key for its search indexes.")
    data = Path(data).absolute()
    lease_path = data / "protected-indexes.lock"
    fd = os.open(lease_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lease = os.fdopen(fd, "rb+")
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _driver = dbapi2
        keys = {}
        for name in ("myrecall.db", "files.db"):
            path = data / name
            domain = ("capy-space/search-index/v1/" + name).encode("ascii")
            key = "x'" + hmac.new(master, domain, hashlib.sha256).hexdigest() + "'"
            _migrate(path, key, announce_migration)
            keys[path] = key
        _keys.update(keys)
        _lease = lease
    except BaseException:
        lease.close()
        raise
