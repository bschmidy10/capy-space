"""Local metadata search for the authenticated Capy utilities dispatcher.

search {query, limit=50, mode="name"|"path"|"semantic", sort="name", order="asc",
        offset=0} -> {results: [{name,path,kind,ext,size,mtime}], mode, next_offset, notice}.
Limits are 1..200. Sort keys are name, path, extension, kind, size and mtime, with asc/desc
order. Size is bytes (null for folders), mtime is Unix seconds. next_offset is null on the last
page. Semantic results retain provider rank and use only paths in the applied metadata
index. status {} is read-only. browse {path?} lists local folders for the root picker.
reveal {path} selects a verified indexed item in Windows Explorer. resume {} re-arms only
previously enabled live updates on opening the view. stop() cancels background workers.
apply {roots: [absolute local directory,...], live: bool} replaces the entire scope.
refresh {} starts a rescan. Apply an empty list to clear. Live workers use native change notifications with timed fallback scans.
"""
from __future__ import annotations

from contextlib import closing, contextmanager, ExitStack
import ctypes
from ctypes import wintypes
from functools import lru_cache
from itertools import chain, islice
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
import sys
import threading
import time

from capyfind_query import SORTS, compile_query, path_glob

_DB = "capyfind.sqlite3"
_INTERVAL = 60
_WATCH_TICK = 1.0
_NATIVE_DLL = Path(__file__).resolve().parents[1] / "bin" / "capy_find.dll"
_NATIVE_SKIP = (r"\\(node_modules|\.git|\.svn|\.venv|venv|__pycache__|AppData|\$Recycle\.Bin|site-packages|"
                r"\.cache|\.idea|\.vs|bin\\Debug|obj)(\\|$)")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_DEFAULT = dict(roots=[], live=False, count=0, skipped=0, inaccessible=0, last_scan=None)
_COLUMNS = "path,name,root,kind,ext,size,mtime,name_key,path_key"
_INSERT_SEEN = f"INSERT OR REPLACE INTO seen({_COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?)"
_PUBLIC = "name,path,kind,ext,size,mtime"
_SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entries (
 id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, name TEXT NOT NULL, root TEXT NOT NULL,
 kind TEXT NOT NULL, ext TEXT NOT NULL, size INTEGER, mtime REAL NOT NULL,
 name_key TEXT NOT NULL, path_key TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS by_name ON entries(name_key,path_key);
CREATE INDEX IF NOT EXISTS by_path ON entries(path_key);
CREATE INDEX IF NOT EXISTS by_ext ON entries(ext);
CREATE INDEX IF NOT EXISTS by_size ON entries(size,path_key);
CREATE INDEX IF NOT EXISTS by_mtime ON entries(mtime,path_key);
CREATE VIRTUAL TABLE IF NOT EXISTS names USING fts5(name_key,content='entries',content_rowid='id',
 tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS names_insert AFTER INSERT ON entries BEGIN
 INSERT INTO names(rowid,name_key) VALUES(new.id,new.name_key); END;
CREATE TRIGGER IF NOT EXISTS names_delete AFTER DELETE ON entries BEGIN
 INSERT INTO names(names,rowid,name_key) VALUES('delete',old.id,old.name_key); END;
"""

# Load the extractor lazily. A running native worker must see rule changes.
@lru_cache(maxsize=1)
def _policy_source():
    import fileindex
    return fileindex


def _policy():
    source = _policy_source()
    return source.CLOUD_ONLY | source.HIDDEN_SYSTEM | stat.FILE_ATTRIBUTE_REPARSE_POINT, source.SKIP_DIRS


# Existing isolated installations reset the lazy import when changing installation roots.
_policy.cache_clear = _policy_source.cache_clear


def _checkpoint(unlocked):
    try:
        if unlocked():
            return
    except Exception:
        pass
    raise PermissionError("Unlock Capy to use Find.")


class _Excluded(OSError):
    pass


class _Cancelled(Exception):
    pass


@lru_cache(maxsize=1)
def _windows():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFinalPathNameByHandleW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    kernel.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    return kernel


class _Overlapped(ctypes.Structure):
    _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                ("offset", wintypes.DWORD), ("offset_high", wintypes.DWORD), ("event", wintypes.HANDLE)]


class _Watch:
    """One cancellable ReadDirectoryChangesW request per local root. No journal or service."""
    def __init__(self, root, data):
        self.path = _local_path(root)
        self.kernel = k = _windows()
        ptr = ctypes.c_void_p
        k.CreateEventW.argtypes = (ptr, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
        k.CreateEventW.restype = wintypes.HANDLE
        k.ResetEvent.argtypes = (wintypes.HANDLE,)
        k.ReadDirectoryChangesW.argtypes = (wintypes.HANDLE, ptr, wintypes.DWORD, wintypes.BOOL,
                                             wintypes.DWORD, ptr, ptr, ptr)
        k.GetOverlappedResult.argtypes = (wintypes.HANDLE, ptr, ptr, wintypes.BOOL)
        k.CancelIoEx.argtypes = (wintypes.HANDLE, ptr)
        self.buffer = ctypes.create_string_buffer(65536)
        self.ov = _Overlapped()
        self.pending = False
        with _safe_directory(self.path, data) as info:
            self.identity = info
            # FILE_LIST_DIRECTORY, all sharing, BACKUP_SEMANTICS | OPEN_REPARSE_POINT | OVERLAPPED.
            self.handle = k.CreateFileW(root, 1, 7, None, 3, 0x42200000, None)
            if self.handle == wintypes.HANDLE(-1).value:
                raise OSError("Directory notifications unavailable.")
        try:
            self.ov.event = k.CreateEventW(None, True, False, None)
            if not self.ov.event:
                raise OSError("Directory notifications unavailable.")
            self.arm()
        except BaseException:
            self.close()
            raise

    def arm(self):
        self.kernel.ResetEvent(self.ov.event)
        if not self.kernel.ReadDirectoryChangesW(self.handle, self.buffer, len(self.buffer), True,
                                                  0x1f, None, ctypes.byref(self.ov), None):
            raise OSError("Directory notifications unavailable.")
        self.pending = True

    def read(self):
        """An empty set means idle. None requests a full rescan after notification overflow."""
        size = wintypes.DWORD()
        if not self.kernel.GetOverlappedResult(self.handle, ctypes.byref(self.ov), ctypes.byref(size), False):
            code = ctypes.get_last_error()
            if code == 996:  # ERROR_IO_INCOMPLETE
                return set()
            self.pending = False
            if code == 1022:  # ERROR_NOTIFY_ENUM_DIR
                self.arm()
                return None
            raise OSError("Directory watch interrupted.")
        self.pending = False
        raw = self.buffer.raw[:size.value]
        self.arm()
        if not raw:
            return None
        paths = set()
        offset = 0
        while offset + 12 <= len(raw):
            following, action, length = struct.unpack_from("<III", raw, offset)
            if length % 2 or offset + 12 + length > len(raw):
                return None
            name = raw[offset + 12:offset + 12 + length].decode("utf-16-le", "surrogatepass")
            p = Path(name)
            if not p.parts or p.anchor or ".." in p.parts or re.search(r"~\d", name):
                return None
            paths.add(self.path / (p.parent if action in (4, 5) else p))
            if not following:
                return paths
            if following < 12 + length:
                return None
            offset += following
        return None

    def close(self):
        if self.pending:
            done = wintypes.DWORD()
            self.kernel.CancelIoEx(self.handle, ctypes.byref(self.ov))
            self.kernel.GetOverlappedResult(self.handle, ctypes.byref(self.ov), ctypes.byref(done), True)
            self.pending = False
        if self.ov.event:
            self.kernel.CloseHandle(self.ov.event)
        self.kernel.CloseHandle(self.handle)


def _local_path(value):
    if not isinstance(value, str) or not value or len(value) > 32760 or "\0" in value or _SURROGATE.search(value):
        raise ValueError("Enter an absolute local folder path.")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Use an absolute local path without parent traversal.")
    if os.name == "nt":
        if not re.fullmatch(r"[a-zA-Z]:", path.drive) or any(
            p.rstrip(". ") != p or ":" in p or Path(p).is_reserved() for p in path.parts[1:]
        ):
            raise ValueError("Choose a folder on a local drive.")
        if _windows().GetDriveTypeW(path.anchor) not in (2, 3, 6):
            raise ValueError("Choose an available local fixed, removable or RAM drive.")
    return path


def _allowed(path, attributes, is_dir, data):
    mask, skip_dirs = _policy()
    if os.name == "nt" and path.name and (path.name.rstrip(". ") != path.name or path.is_reserved()):
        return False
    if path == data or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or _SURROGATE.search(path.name):
        return False
    if not path.name:  # A local volume root can itself carry hidden/system flags.
        return True
    if attributes & mask:
        return False
    if is_dir:
        component = "\\" + path.parent.name + "\\" + path.name
        return not path.name.startswith(".") and not skip_dirs.search(component)
    return True


@contextmanager
def _pin(path):
    # Pin the actual item against deletion/rename. OPEN_REPARSE_POINT opens a link itself.
    if os.name != "nt":
        if path.resolve(strict=True) != path:
            raise _Excluded("Path alias excluded.")
        yield
        return
    kernel = _windows()
    handle = kernel.CreateFileW(str(path), 0x80, 3, None, 3, 0x02200000, None)
    if handle == wintypes.HANDLE(-1).value:
        if ctypes.get_last_error() in (2, 3):
            raise FileNotFoundError("Item unavailable.")
        raise OSError("Item unavailable.")
    try:
        buf = ctypes.create_unicode_buffer(32768)
        n = kernel.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
        if not 0 < n < len(buf) or Path(buf.value.removeprefix("\\\\?\\")) != path:
            raise _Excluded("Path alias excluded.")
        yield
    finally:
        kernel.CloseHandle(handle)


@contextmanager
def _directory(path, data):
    with _pin(path):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or not _allowed(path, getattr(info, "st_file_attributes", 0), True, data):
            raise _Excluded("Folder excluded.")
        yield info


def _ancestors(path):
    return [*reversed(path.parents), path]


@contextmanager
def _safe_directory(path, data):
    with ExitStack() as stack:
        for part in _ancestors(path):
            info = stack.enter_context(_directory(part, data))
        yield info


def _roots(values, data, unlocked):
    if not isinstance(values, list) or len(values) > 32:
        raise ValueError("Provide a list of up to 32 local roots.")
    paths = set()
    for value in values:
        _checkpoint(unlocked)
        p = _local_path(value)
        try:
            with _safe_directory(p, data):
                paths.add(p)
        except OSError:
            raise ValueError("A selected root is unavailable, excluded or linked.") from None
    return sorted(str(p) for p in paths if not any(parent in paths for parent in p.parents))


def _browse(body, data, unlocked):
    raw = body.get("path", "")
    if raw == "":
        drives = [Path("/")]
        if os.name == "nt":
            mask = _windows().GetLogicalDrives()
            drives = [Path(chr(65 + i) + ":\\") for i in range(26) if mask & (1 << i)]
            drives = [p for p in drives if _windows().GetDriveTypeW(str(p)) in (2, 3, 6)]
        return dict(path="", parent="", folders=[str(p) for p in drives], truncated=False)
    path = _local_path(raw)
    folders = []
    try:
        with _safe_directory(path, data), os.scandir(path) as children:
            for i, child in enumerate(children):
                if not i % 32:
                    _checkpoint(unlocked)
                try:
                    info = child.stat(follow_symlinks=False)
                except OSError:
                    continue
                p = Path(child.path)
                if stat.S_ISDIR(info.st_mode) and _allowed(p, getattr(info, "st_file_attributes", 0), True, data):
                    folders.append(str(p))
                    if len(folders) > 250:
                        break
    except PermissionError:
        raise PermissionError("Unlock Capy or choose an accessible folder.") from None
    except OSError:
        raise ValueError("Folder unavailable or excluded.") from None
    return dict(path=str(path), parent=str(path.parent) if path.name else "",
                folders=sorted(folders[:250], key=str.casefold), truncated=len(folders) > 250)


def _connect(db):
    con = sqlite3.connect(db, timeout=15)
    con.row_factory = sqlite3.Row
    con.create_function("path_glob", 2, path_glob, deterministic=True)
    return con


def _save(con, info):
    con.execute("INSERT OR REPLACE INTO settings VALUES(1,?)", (json.dumps(info),))


def _record(path, info, root):
    folder = stat.S_ISDIR(info.st_mode)
    return _metadata_row(path, root, folder, None if folder else info.st_size, info.st_mtime)


def _metadata_row(path, root, folder, size, mtime):
    name = path.name or str(path)
    return (str(path), name, root, "folder" if folder else "file", "" if folder else path.suffix[1:].casefold(),
            size, mtime, name.casefold(), str(path).replace("/", "\\").casefold())


class _NativeUnavailable(RuntimeError):
    """The entire root must be retried using the authoritative walker."""


def _native_policy():
    mask, skip = _policy()
    return (mask == 0x441406 and type(skip) is re.Pattern and skip.pattern == _NATIVE_SKIP
            and skip.flags == (re.I | re.UNICODE))


_CheckScan = ctypes.CFUNCTYPE(ctypes.c_int)
_PermitEntry = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int)
_ReceiveRows = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t)


@lru_cache(maxsize=1)
def _scanner():
    if os.name != "nt":
        return None
    try:
        dll = ctypes.CDLL(str(_NATIVE_DLL), winmode=0x100 | 0x800)
        scan = dll.capy_find_batches_v1
    except (OSError, AttributeError):
        return None
    scan.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32,
                     _CheckScan, _PermitEntry, _ReceiveRows)
    scan.restype = ctypes.c_int
    return scan


def _native_full(con, root, data, check, progress):
    scan = _scanner()
    if scan is None or not _native_policy():
        raise _NativeUnavailable()
    base = _local_path(root)
    prefix = root.rstrip("\\") + "\\"
    allowed_dirs = set()
    directories = set()
    count = 0
    skipped_leaves = 0
    data_leaf = data.name.lower()
    failure = []
    last_checked = time.monotonic()

    def current():
        nonlocal last_checked
        check()
        last_checked = time.monotonic()
        return 1

    def permit(address, length, attributes, folder):
        if time.monotonic() - last_checked >= .025:
            current()
        if not address or not 0 < length <= 131_040:
            raise _NativeUnavailable()
        path = Path(ctypes.string_at(address, length).decode("utf-8"))
        within = path.is_relative_to(base)
        if not within and not (folder and base.is_relative_to(path)):
            raise _NativeUnavailable()
        if not _allowed(path, attributes, bool(folder), data):
            return 0
        if within and folder:
            allowed_dirs.add(path)
        return 1

    def receive(address, length):
        nonlocal count, skipped_leaves
        current()
        if not address or not 0 < length <= 4 * 1024 * 1024:
            raise _NativeUnavailable()
        try:
            batch = json.loads(ctypes.string_at(address, length))
        except (ValueError, RecursionError):
            raise _NativeUnavailable() from None
        if not isinstance(batch, list) or not 0 < len(batch) <= 512:
            raise _NativeUnavailable()
        rows = []
        for entry in batch:
            if not isinstance(entry, list) or len(entry) != 4:
                raise _NativeUnavailable()
            relative, size, ticks, check_leaf = entry
            folder = size is None
            if (type(relative) is not str or type(check_leaf) is not bool or type(ticks) is not int
                    or not 0 <= ticks < 2**64):
                raise _NativeUnavailable()
            parent, _, name = relative.rpartition("\\")
            if not relative and count == 0 and not rows and folder:
                path, name = root, base.name or root
            elif (parent in directories and name and name not in (".", "..") and relative[0] != "\\"
                  and not any(c in relative for c in ("/", ":", "\0"))):
                path = prefix + relative
            else:
                raise _NativeUnavailable()
            if folder:
                if Path(path) not in allowed_dirs or relative in directories:
                    raise _NativeUnavailable()
                directories.add(relative)
            elif type(size) is not int or not 0 <= size < 2**63:
                raise _NativeUnavailable()
            elif (check_leaf or name.lower() == data_leaf) and not _allowed(Path(path), 0, False, data):
                skipped_leaves += 1
                continue
            # Python owns Unicode case folding and all special filename/suffix semantics.
            stem, dot, ext = name.rpartition(".")
            ext = ext.casefold() if stem and dot and not folder else ""
            if not folder and name.startswith("."):
                ext = Path(name).suffix[1:].casefold()
            sec, fraction = divmod(ticks - 116444736000000000, 10_000_000)
            rows.append((path, name, root, "folder" if folder else "file", ext, size,
                         sec + fraction / 10_000_000, name.casefold(), path.casefold()))
        con.executemany(_INSERT_SEEN, rows)
        count += len(rows)
        progress(count)
        return 1

    def callback(fn):
        # ctypes otherwise prints and suppresses callback exceptions. Abort the
        # current call and re-raise on the worker after Rust drops its pins.
        def wrapped(*args):
            if failure:
                return -1
            try:
                return fn(*args)
            except BaseException as exc:
                failure.append(exc)
                return -1
        return wrapped

    raw_root, raw_data = root.encode("utf-8"), str(data).encode("utf-8")
    check()
    con.execute("SAVEPOINT native_root")
    try:
        with _safe_directory(base, data) as identity:
            skipped = scan(raw_root, len(raw_root), raw_data, len(raw_data), _policy()[0],
                           _CheckScan(callback(current)), _PermitEntry(callback(permit)), _ReceiveRows(callback(receive)))
            if failure:
                raise failure[0]
            if skipped < 0 or "" not in directories:
                raise _NativeUnavailable()
            current()
    except BaseException:
        con.execute("ROLLBACK TO native_root")
        raise
    finally:
        con.execute("RELEASE native_root")
    return count, skipped + skipped_leaves, identity


def _walk(root, data, check, stats, subtree=None):
    # Keep only the current branch's handles and scandir iterators open, including ancestors
    # of the chosen root. An indexed child directory is pinned before following its path.
    path = subtree if subtree is not None else _local_path(root)
    with ExitStack() as branch:
        def descend(directory, guard):
            owned = ExitStack()
            try:
                info = owned.enter_context(guard)
                entries = owned.enter_context(os.scandir(directory))
            except BaseException:
                owned.close()
                raise
            return owned, entries, _record(directory, info, root)

        try:
            first = descend(path, _safe_directory(path, data))
        except OSError:
            stats["inaccessible"] += 1
            return
        stack = [first]
        # A generator can be closed (Hello lock, superseding Apply or DB failure) mid-walk.
        def close_branch():
            while stack:
                stack.pop()[0].close()
        branch.callback(close_branch)
        yield first[2]
        steps = 0
        while stack:
            if steps % 32 == 0:
                check()
            steps += 1
            try:
                child = next(stack[-1][1])
            except (StopIteration, OSError) as exc:
                if isinstance(exc, OSError):
                    stats["inaccessible"] += 1
                stack.pop()[0].close()
                continue
            try:
                p = Path(child.path)
                info = child.stat(follow_symlinks=False)
                folder = stat.S_ISDIR(info.st_mode)
                if not _allowed(p, getattr(info, "st_file_attributes", 0), folder, data):
                    stats["skipped"] += 1
                elif folder:
                    item = descend(p, _directory(p, data))
                    stack.append(item)
                    yield item[2]
                elif stat.S_ISREG(info.st_mode):
                    yield _record(p, info, root)
            except _Excluded:
                stats["skipped"] += 1
            except OSError:
                stats["inaccessible"] += 1


def _changed_rows(path, root, data, check, stats):
    _local_path(root)
    if path == Path(root):
        yield from _walk(root, data, check, stats)
        return
    try:
        with _safe_directory(path.parent, data) as parent_stat:
            # Child creation/deletion also changes the parent directory's mtime.
            yield _record(path.parent, parent_stat, root)
            info = path.lstat()
            folder = stat.S_ISDIR(info.st_mode)
            if not _allowed(path, getattr(info, "st_file_attributes", 0), folder, data):
                stats["skipped"] += 1
            elif folder:
                yield from _walk(root, data, check, stats, path)
            elif stat.S_ISREG(info.st_mode):
                yield _record(path, info, root)
    except FileNotFoundError:
        pass  # The absent entry and its former descendants are removed on commit.
    except OSError:
        stats["inaccessible"] += 1


def _complete_walk(root, data, check, stats):
    before = stats["inaccessible"]
    yield from _walk(root, data, check, stats)
    if stats["inaccessible"] != before:
        raise _NativeUnavailable("Incomplete full scan.")


def _scan_access(ctx, roots):
    """Bind native scans and any fallback to the original service-side grant."""
    unlocked = ctx["unlocked"]
    backend = ctx.get("find_scan_backend", "auto")
    if backend not in ("auto", "python", "native"):
        raise ValueError("Unknown Find scan backend.")
    grant_id = ctx.get("grant_id")
    if backend == "python":
        return unlocked, "python"
    if backend == "auto":
        if not roots or not callable(grant_id) or _scanner() is None:
            return unlocked, "python"
        # The DLL pins the entire ancestor chain from the drive. Never launch it
        # on known excluded ancestors, even for a caller using a virtual root.
        if isinstance(roots, list) and len(roots) <= 32 and all(
                isinstance(root, str) and len(root) <= 32760 and _policy()[1].search(root) for root in roots):
            return unlocked, "python"
    if not callable(grant_id):
        raise PermissionError("Find needs a current session grant.")
    owner = grant_id()
    if owner is None:
        raise PermissionError("Unlock Capy to use Find.")
    revoked = False

    def current():
        nonlocal revoked
        if not revoked:
            try:
                revoked = not unlocked() or grant_id() != owner
            except Exception:
                revoked = True
        return not revoked

    return current, backend


def _stage_rows(con, rows, check, progress):
    count = 0
    while batch := list(islice(rows, 512)):
        check()
        con.executemany(_INSERT_SEEN, batch)
        count += len(batch)
        progress(count)
    return count


def _stage_full(con, root, data, check, stats, progress, probe):
    if probe:
        # Finish small or folder-heavy new selections with the walker already in hand.
        probe_stats = dict(skipped=0, inaccessible=0)
        with closing(_complete_walk(root, data, check, probe_stats)) as rows:
            sample = list(islice(rows, 64))
            if len(sample) < 64 or sum(row[3] == "file" for row in sample) < 48:
                total = _stage_rows(con, chain(sample, rows), check, progress)
                stats["skipped"] += probe_stats["skipped"]
                return total, None
    try:
        total, skipped, identity = _native_full(con, root, data, check, progress)
    except _NativeUnavailable:
        check()
        with closing(_complete_walk(root, data, check, stats)) as rows:
            return _stage_rows(con, rows, check, progress), None
    stats["skipped"] += skipped
    return total, identity


def _relevant(path, root, data):
    parts = path.relative_to(root).parts
    _, excluded = _policy()
    return (not path.is_relative_to(data) and not excluded.search("\\" + "\\".join(parts))
            and not any(part.startswith(".") for part in parts[:-1]))


def _cover(paths):
    """Windows can report both a renamed subtree and individual entries within it."""
    return [p for p in paths if not any(parent in paths for parent in p.parents)]


class _Index:
    def __init__(self, data):
        self.data = data
        self.db = data / _DB
        self.lock = threading.RLock()
        self.info = dict(_DEFAULT)
        if self.db.is_file():
            with closing(_connect(self.db)) as con:
                saved = con.execute("SELECT value FROM settings WHERE id=1").fetchone()
            if saved:
                self.info.update(json.loads(saved[0]))
        self.cancel = threading.Event()
        self.worker = None
        self.phase = "idle"
        self.scanned = 0
        self.monitor = "off"
        self.epoch = 0

    def status(self):
        return {**self.info, "phase": self.phase, "scanned": self.scanned, "interval_seconds": _INTERVAL,
                "monitor": self.monitor}

    def apply(self, roots, live, unlocked, backend="python"):
        with self.lock:
            _checkpoint(unlocked)
            self.cancel.set()
            self.phase, self.monitor = "idle", "off"
            self.data.mkdir(parents=True, exist_ok=True)
            with closing(_connect(self.db)) as con:
                con.executescript(_SCHEMA)
                with con:
                    marks = ",".join("?" for _ in roots)
                    con.execute(f"DELETE FROM entries WHERE root NOT IN ({marks})", roots)
                    count = con.execute("SELECT count(*) FROM entries").fetchone()[0]
                    info = {**_DEFAULT, "roots": roots, "live": live and bool(roots), "count": count}
                    _save(con, info)
                    _checkpoint(unlocked)
            self.info = info
            self.epoch += 1
            self._start(unlocked, backend)
            return self.status()

    def resume(self, unlocked, backend="python"):
        with self.lock:
            _checkpoint(unlocked)
            if self.info["live"] and self.phase in ("idle", "locked", "error"):
                self.cancel.set()
                self._start(unlocked, backend)
            return self.status()

    def refresh(self, unlocked, backend="python"):
        with self.lock:
            _checkpoint(unlocked)
            if not self.info["roots"]:
                raise ValueError("Apply at least one root first.")
            if self.phase != "scanning":
                self.cancel.set()
                self._start(unlocked, backend)
            return self.status()

    def _start(self, unlocked, backend):
        self.cancel = threading.Event()
        self.monitor = "off"
        self.scanned = 0
        if not self.info["roots"]:
            self.phase = "idle"
            self.worker = None
            return
        self.phase = "scanning"
        policy = _policy() if backend != "python" else None
        self.worker = threading.Thread(target=self._run, args=(self.cancel, unlocked, self.info, backend, policy),
                                       daemon=True, name="Capy Find")
        self.worker.start()

    def _run(self, cancel, unlocked, config, backend, policy):
        def check():
            if cancel.is_set():
                raise _Cancelled()
            _checkpoint(unlocked)
            if policy is not None and _policy() != policy:
                raise _NativeUnavailable("Find exclusion policy changed.")

        watches = {}
        fallback = set()
        overflowed = set()
        try:
            pending = {root: {Path(root)} for root in config["roots"]}
            if config["live"]:
                for root in config["roots"]:
                    check()
                    try:
                        if os.name == "nt":
                            watches[root] = _Watch(root, self.data)
                        elif sys.platform == "darwin":
                            from findwatch_mac import MacFindWatch
                            path = _local_path(root)
                            with _safe_directory(path, self.data) as identity:
                                watches[root] = MacFindWatch(path, identity)
                        else:
                            raise OSError
                    except (OSError, ValueError):
                        fallback.add(root)
            next_fallback = time.monotonic() + _INTERVAL
            while True:
                check()
                started = time.monotonic()
                with self.lock:
                    check()
                    self.phase, self.scanned = "scanning", 0
                    if watches:
                        self.monitor = "mixed" if fallback else "macos" if sys.platform == "darwin" else "windows"
                    else:
                        self.monitor = "timer" if fallback else "off"
                self._publish(pending, check, config, backend)
                if not config["live"]:
                    return
                if any(root in fallback for root in pending):
                    next_fallback = time.monotonic() + max(_INTERVAL, 4 * (time.monotonic() - started))
                pending = {}
                while not pending and not cancel.wait(min(_WATCH_TICK, _INTERVAL)):
                    check()
                    periodic = time.monotonic() >= next_fallback
                    for root, watch in list(watches.items()):
                        try:
                            if periodic:
                                _local_path(root)
                                with _safe_directory(Path(root), self.data) as info:
                                    if not os.path.samestat(info, watch.identity):
                                        raise OSError
                            changes = watch.read()
                            if changes is None:
                                if root in overflowed:
                                    raise OSError("Repeated notification overflow.")
                                overflowed.add(root)
                                pending[root] = {Path(root)}
                            elif changes:
                                overflowed.discard(root)
                                relevant = {p for p in changes if _relevant(p, Path(root), self.data)}
                                if relevant:
                                    pending[root] = {Path(root)} if len(relevant) > 256 else relevant
                        except (OSError, ValueError):
                            watch.close()
                            del watches[root]
                            fallback.add(root)
                            pending[root] = {Path(root)}
                    if periodic:
                        pending.update({root: {Path(root)} for root in fallback})
                        next_fallback = time.monotonic() + _INTERVAL
                check()
        except _Cancelled:
            return
        except Exception as exc:
            with self.lock:
                if self.cancel is cancel:
                    self.phase = "locked" if isinstance(exc, PermissionError) else "error"

        finally:
            for watch in watches.values():
                watch.close()

    def _publish(self, pending, check, config, backend="python"):
        stats = dict(skipped=0, inaccessible=0)
        targets = [(root, p) for root, paths in pending.items() for p in _cover(paths)]
        native_roots = {}
        with closing(_connect(self.db)) as con:
            if backend != "python":
                con.execute("PRAGMA temp_store=MEMORY")
            con.execute("CREATE TEMP TABLE seen AS SELECT * FROM entries LIMIT 0")
            con.execute("CREATE UNIQUE INDEX temp.seen_path ON seen(path)")
            scanned = 0

            def progress(n):
                self.scanned = scanned + n

            for root, path in targets:
                check()
                native = backend != "python" and path == Path(root)
                try:
                    if native:
                        known_large = len(config["roots"]) == 1 and config["count"] >= 256
                        total, identity = _stage_full(con, root, self.data, check, stats, progress,
                                                      probe=backend == "auto" and not known_large)
                        if identity is not None:
                            native_roots[root] = identity
                    else:
                        with closing(_changed_rows(path, root, self.data, check, stats)) as rows:
                            total = _stage_rows(con, rows, check, progress)
                    scanned += total
                except ValueError:  # The selected drive became unavailable or changed type.
                    if native:
                        raise
                    stats["inaccessible"] += 1
            with self.lock, ExitStack() as pins:
                check()
                last_check = time.monotonic()
                def interrupted():
                    nonlocal last_check
                    if native_roots and time.monotonic() - last_check < .025:
                        return 0
                    try:
                        check()
                        last_check = time.monotonic()
                        return 0
                    except (PermissionError, _Cancelled, _NativeUnavailable):
                        return 1
                con.set_progress_handler(interrupted, 16000)
                try:
                    for root, path in targets:
                        if path == Path(root):
                            where, args = "root=?", (root,)
                        else:
                            prefix = str(path) + os.sep
                            end = str(path) + chr(ord(os.sep) + 1)
                            where, args = "(path=? OR (path>=? AND path<?))", (str(path), prefix, end)
                        con.execute(f"DELETE FROM entries WHERE {where} AND NOT EXISTS "
                                    "(SELECT 1 FROM seen WHERE seen.path=entries.path)", args)
                    con.execute(f"INSERT INTO entries({_COLUMNS}) SELECT {_COLUMNS} FROM seen WHERE true "
                                "ON CONFLICT(path) DO UPDATE SET root=excluded.root,kind=excluded.kind,"
                                "size=excluded.size,mtime=excluded.mtime,ext=excluded.ext "
                                "WHERE entries.root!=excluded.root OR entries.kind!=excluded.kind "
                                "OR entries.size IS NOT excluded.size OR entries.mtime!=excluded.mtime")
                    count = con.execute("SELECT count(*) FROM entries").fetchone()[0]
                    info = {**config, **stats, "count": count, "last_scan": time.time()}
                    _save(con, info)
                    for root, identity in native_roots.items():
                        check()
                        actual = pins.enter_context(_safe_directory(_local_path(root), self.data))
                        if not os.path.samestat(actual, identity):
                            raise _NativeUnavailable("Find root changed.")
                    check()
                    con.commit()
                except sqlite3.OperationalError:
                    check()
                    raise
                self.info = info
                self.scanned = scanned
                self.phase = "waiting" if config["live"] else "idle"


_indexes = {}
_registry = threading.Lock()


def _visible_stat(row, data, parents):
    path = Path(row["path"])
    try:
        # Revalidate indexed paths before returning even a cached hit. Hold the last
        # parent's chain across adjacent results so a page of siblings is inexpensive.
        parent = path.parent
        if parents["path"] != parent:
            parents["stack"].close()
            parents["path"] = None
            parents["stack"].enter_context(_safe_directory(parent, data))
            parents["path"] = parent
        info = path.lstat()
        folder = stat.S_ISDIR(info.st_mode)
        if (folder == (row["kind"] == "folder") and (folder or stat.S_ISREG(info.st_mode))
                and _allowed(path, getattr(info, "st_file_attributes", 0), folder, data)):
            return info
    except OSError:
        pass
    return None


def _select_in_explorer(path):
    if os.name != "nt":  # macOS: Finder (open -R); Linux: the folder
        import capyplatform
        capyplatform.reveal(path)
        return
    ole = ctypes.windll.ole32
    shell = ctypes.windll.shell32
    shell.ILCreateFromPathW.argtypes = (wintypes.LPCWSTR,)
    shell.ILCreateFromPathW.restype = ctypes.c_void_p
    shell.SHOpenFolderAndSelectItems.argtypes = (ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD)
    ole.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    hr = ole.CoInitializeEx(None, 2)
    if hr < 0 and hr != -2147417850:  # RPC_E_CHANGED_MODE means COM already uses another apartment.
        raise LookupError("Explorer is unavailable.")
    try:
        pidl = shell.ILCreateFromPathW(str(path))
        if not pidl:
            raise LookupError("Explorer could not locate the indexed item.")
        try:
            # cidl=0 selects the PIDL in its parent. No default verb, filename launch or shell command.
            if shell.SHOpenFolderAndSelectItems(pidl, 0, None, 0) < 0:
                raise LookupError("Explorer could not select the indexed item.")
        finally:
            ole.CoTaskMemFree(pidl)
    finally:
        if hr >= 0:
            ole.CoUninitialize()


def _reveal(index, body, unlocked):
    value = body.get("path")
    if not isinstance(value, str) or not value or len(value) > 32760 or "\0" in value or _SURROGATE.search(value):
        raise ValueError("Choose an indexed result.")
    with index.lock:
        if not index.info["roots"]:
            raise LookupError("Choose an indexed result.")
        with closing(_connect(index.db)) as con:
            row = con.execute("SELECT path,root,kind FROM entries WHERE path=?", (value,)).fetchone()
        if row is None or row["root"] not in index.info["roots"]:
            raise LookupError("Choose an indexed result.")
        path = _local_path(row["path"])
        if not path.is_relative_to(Path(row["root"])):
            raise LookupError("Item outside the applied roots.")
        try:
            with _safe_directory(path.parent, index.data), _pin(path):
                info = path.lstat()
                folder = stat.S_ISDIR(info.st_mode)
                if (folder != (row["kind"] == "folder") or not (folder or stat.S_ISREG(info.st_mode))
                        or not _allowed(path, getattr(info, "st_file_attributes", 0), folder, index.data)):
                    raise _Excluded()
                _checkpoint(unlocked)
                _select_in_explorer(path)
        except PermissionError:
            raise PermissionError("Unlock Capy and choose an accessible result.") from None
        except OSError:
            raise LookupError("The result moved or is no longer accessible.") from None
    return {"revealed": True}


def stop():
    """Parent's normal shutdown hook. Wake idle watches and roll back any partial pass."""
    with _registry:
        indexes = list(_indexes.values())
        for index in indexes:
            index.cancel.set()
    for index in indexes:
        worker = index.worker
        if worker and worker is not threading.current_thread():
            worker.join(5)
        with index.lock:
            if index.worker is worker and not (worker and worker.is_alive()):
                index.phase, index.monitor = "idle", "off"


def _number(body, key, default, low, high):
    n = body.get(key, default)
    if type(n) is not int or not low <= n <= high:
        raise ValueError(f"{key} must be an integer from {low} to {high}.")
    return n


class SemanticUnavailable(LookupError):
    """Public reason that a scoped semantic search cannot currently run."""


def _same_indexed_file(source, indexed, data):
    """Accept different Windows path spellings only when both identify the same local file."""
    if source == indexed:
        return True
    if os.name != "nt":
        return False
    try:
        a, b = _local_path(source), _local_path(indexed)
        if a != b:
            return False
        with _safe_directory(a.parent, data), _pin(a), _safe_directory(b.parent, data), _pin(b):
            a_stat, b_stat = a.lstat(), b.lstat()
            return (stat.S_ISREG(a_stat.st_mode) and stat.S_ISREG(b_stat.st_mode)
                    and _allowed(a, a_stat.st_file_attributes, False, data)
                    and _allowed(b, b_stat.st_file_attributes, False, data)
                    and os.path.samestat(a_stat, b_stat))
    except (OSError, ValueError):
        return False


def scoped_semantic(query, limit, index_path, *, files_db, file_vectors, private_vectors, model, unlocked):
    """Rank only vectors for files in the applied Find index, in a single SQLite snapshot.

    FileVectors.get reads the unqualified chunks table. Give its loader a private instance
    and a connection-local chunks view so unrelated blobs are never fetched and the shared
    FILEVEC matrices used by general file search cannot be replaced with a scoped subset.
    """
    import numpy as np

    data = index_path.parent
    _checkpoint(unlocked)
    if not (data / "files.db").is_file():
        raise SemanticUnavailable("The local semantic file index has not been built.")
    marker = data / "embed_model.txt"
    try:
        indexed_model = marker.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        # This is the legacy index identity used by myrecall.reembed_if_model_changed.
        indexed_model = "models/nomic-embed-text-v1.5.Q4_K_M.gguf"
    if indexed_model != model:
        raise SemanticUnavailable("The local file index is switching embedding models.")

    if not index_path.is_file():
        raise SemanticUnavailable("The Find metadata index is unavailable.")
    with closing(files_db()) as con:
        # On a Mac files.db is encrypted and Find's index isn't. An attached file takes the connection's key unless
        # it gets one of its own, and an empty key means a plain file. Ordinary SQLite ignores it.
        con.execute("ATTACH DATABASE ? AS scope KEY ''", (str(index_path),))
        con.execute("BEGIN")
        # Drive letters and folder casing may differ between the two enumerations. Use
        # Find's path-key index, and check alternate spellings on disk before admitting them.
        con.create_function("find_path_key", 1, lambda p: p.replace("/", "\\").casefold(), deterministic=True)
        con.execute("CREATE TEMP TABLE eligible(file_id INTEGER PRIMARY KEY)")
        rows = con.execute("SELECT f.id,f.path,e.path,e.root FROM main.files AS f "
                           "JOIN scope.entries AS e ON e.path_key=find_path_key(f.path) WHERE e.kind='file'")
        eligible = {}
        for i, (fid, source, indexed, root) in enumerate(rows):
            if i % 512 == 0:
                _checkpoint(unlocked)
            if _same_indexed_file(source, indexed, data):
                eligible[fid] = (indexed, root)
        con.executemany("INSERT INTO eligible VALUES(?)", ((fid,) for fid in eligible))
        if not eligible:
            if con.execute("SELECT 1 FROM main.files LIMIT 1").fetchone() is None:
                raise SemanticUnavailable("The local semantic file index is empty.")
            return []

        _checkpoint(unlocked)
        try:
            q = np.asarray(private_vectors(["search_query: " + query]), dtype=np.float32)
        except PermissionError:
            raise
        except Exception:
            raise SemanticUnavailable("The configured local embedding provider is unavailable.") from None
        _checkpoint(unlocked)
        if q.ndim != 2 or q.shape[0] != 1 or not q.shape[1]:
            raise SemanticUnavailable("The local embedding provider returned an invalid query vector.")
        norm = np.linalg.norm(q[0])
        if not np.isfinite(norm) or norm <= 0:
            raise SemanticUnavailable("The local embedding provider returned an invalid query vector.")
        q = q[0] / norm
        # Image captions, OCR and names use the configured text model. Raw vision rows
        # were generated by nomic-embed-vision-v1.5, aligned with nomic-embed-text-v1.5.
        visual = bool(re.fullmatch(r"nomic-embed-text-v1\.5(?:[-.].*)?", Path(model).name, re.I))
        spaces = "('text','image')" if visual else "('text')"
        con.execute("CREATE TEMP VIEW chunks AS SELECT c.id,c.file_id,c.space,c.emb FROM eligible AS e "
                    "CROSS JOIN main.chunks AS c ON c.file_id=e.file_id "
                    f"WHERE c.space IN {spaces} AND length(c.emb)={int(q.nbytes)}")
        best = {}

        def score(ids, matrix):
            _checkpoint(unlocked)
            values = matrix @ q  # fileindex stores normalized float32 vectors
            valid = np.isfinite(values) & np.any(matrix != 0, axis=1)
            for fid, value in zip(ids[valid].tolist(), values[valid].tolist()):
                if value > best.get(fid, float("-inf")):
                    best[fid] = value

        use_loader = len(q) == 768 and con.execute("SELECT 1 FROM temp.chunks LIMIT 1 OFFSET 4096").fetchone() is None
        if use_loader:
            loader = type(file_vectors)()
            for ids, matrix in loader.get(con):
                for start in range(0, len(ids), 2048):
                    score(ids[start:start + 2048], matrix[start:start + 2048])
        else:
            # Bound working memory for large scopes and permit other matching float32 widths.
            cursor = con.execute("SELECT file_id,emb FROM temp.chunks")
            while rows := cursor.fetchmany(512):
                ids = np.array([row[0] for row in rows], dtype=np.int64)
                matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype=np.float32).reshape(-1, len(q))
                score(ids, matrix)
        if not visual:  # photos by look, in EmbeddingGemma 2's shared space (only when the photos were indexed with it)
            import imagesearch
            _checkpoint(unlocked)
            qi = imagesearch.query_vector(query)
            _checkpoint(unlocked)
            if qi is not None:
                qi = np.asarray(qi, dtype=np.float32)
                rows = con.execute("SELECT c.file_id,c.emb FROM eligible AS e CROSS JOIN main.chunks AS c ON c.file_id=e.file_id "
                                   "WHERE c.space='image' AND length(c.emb)=?", (int(qi.nbytes),)).fetchall()
                if rows:
                    ids = np.array([row[0] for row in rows], dtype=np.int64)
                    values = np.frombuffer(b"".join(row[1] for row in rows), dtype=np.float32).reshape(-1, len(qi)) @ qi
                    cutoff = float(np.median(values) + 1.5 * values.std()) if len(values) > 4 else float("-inf")
                    for fid, value in zip(ids.tolist(), values.tolist()):  # only this query's clear leaders
                        if np.isfinite(value) and value >= cutoff and value > best.get(fid, float("-inf")):
                            best[fid] = value
    if not best:
        raise SemanticUnavailable("The applied files have no compatible local embeddings yet.")

    # Visibility may have changed since the last metadata scan. Skip stale or unsafe
    # candidates before taking the limit so they cannot displace accessible matches.
    results = []
    with ExitStack() as stack:
        parents = {"stack": stack, "path": None}
        valid_roots = set()
        for raw in {eligible[fid][1] for fid in best}:
            try:
                valid_roots.add(_local_path(raw))
            except ValueError:
                continue
        for i, fid in enumerate(sorted(best, key=lambda k: (-best[k], eligible[k][0]))):
            if i % 32 == 0:
                _checkpoint(unlocked)
            path, root = eligible[fid]
            if Path(root) not in valid_roots or not Path(path).is_relative_to(Path(root)):
                continue
            if _visible_stat({"path": path, "kind": "file"}, data, parents):
                results.append({"path": path})
                if len(results) == limit:
                    break
    _checkpoint(unlocked)
    return results


def _search(index, body, ctx):
    from attachments import file_result_id
    query = body.get("query", "")
    if not isinstance(query, str) or len(query) > 1024 or "\0" in query or _SURROGATE.search(query):
        raise ValueError("Use up to 1024 characters of search text.")
    mode = body.get("mode", "name")
    sort, order = body.get("sort", "name"), body.get("order", "asc")
    if mode not in ("name", "path", "semantic") or sort not in tuple(SORTS) or order not in ("asc", "desc"):
        raise ValueError("Unsupported search mode or sort order.")
    limit = _number(body, "limit", 50, 1, 200)
    offset = _number(body, "offset", 0, 0, 2**31 - 1)
    result = dict(results=[], mode=mode, next_offset=None, notice="")
    predicate = compile_query(query, mode) if mode != "semantic" else None
    epoch, roots = index.epoch, index.info["roots"]
    if not roots or (mode == "semantic" and not query.strip()):
        return result
    unlocked = ctx["unlocked"]
    ranked = None
    if mode == "semantic":
        if offset:
            raise ValueError("Semantic search returns a single ranked page.")
        try:
            provider = ctx.get("semantic")
            if not callable(provider) or ctx["cfg"].get("fileindex") is False:
                raise LookupError()
            _checkpoint(unlocked)
            ranked = provider(query, limit, index.db)
            if not isinstance(ranked, list):
                raise LookupError()
        except PermissionError:
            raise PermissionError("Local semantic search requires an unlocked session.") from None
        except Exception as exc:
            ranked = None
            reason = str(exc) if isinstance(exc, SemanticUnavailable) else "Local semantic search is unavailable."
            result.update(mode="name", notice=reason + " Showing filename matches.")
            predicate = ("instr(name_key, ?) > 0", [query.casefold()])
        _checkpoint(unlocked)
    allowed_roots = set()
    for root in roots:
        try:
            allowed_roots.add(_local_path(root))
        except ValueError:
            continue
    with closing(_connect(index.db)) as con, ExitStack() as stack:
        parents = {"stack": stack, "path": None}
        if ranked is None:
            where, args = predicate
            column = SORTS[sort]
            direction = order.upper()
            rows = con.execute(f"SELECT id,{_PUBLIC},root FROM entries WHERE {where} "
                               f"ORDER BY {column} {direction},path_key {direction},id {direction} LIMIT -1 OFFSET ?",
                               [*args, offset])
        else:
            def hits():
                seen = set()
                for item in ranked[:200]:
                    raw = item.get("path") if isinstance(item, dict) else None
                    if not isinstance(raw, str) or not raw or raw in seen:
                        continue
                    seen.add(raw)
                    row = con.execute(f"SELECT id,{_PUBLIC},root FROM entries WHERE path=?", (raw,)).fetchone()
                    if row is not None:
                        yield row
            rows = hits()
        for i, row in enumerate(rows):
            if not i % 16:
                _checkpoint(unlocked)
            root = Path(row["root"])
            if root not in allowed_roots or not Path(row["path"]).is_relative_to(root):
                continue
            info = _visible_stat(row, index.data, parents)
            if info is None:
                continue
            if len(result["results"]) == limit:
                if ranked is None:
                    result["next_offset"] = offset + i
                break
            item = {k: row[k] for k in ("name", "path", "kind", "ext", "size", "mtime")}
            if row["kind"] == "file":
                token = file_result_id(row, info)
                if token is not None:
                    item["id"] = token
            result["results"].append(item)
    if epoch != index.epoch:
        raise LookupError("The applied roots changed. Search again.")
    return result


def dispatch(action, body, ctx):
    unlocked = ctx["unlocked"]
    _checkpoint(unlocked)
    if not isinstance(body, dict):
        raise ValueError("Provide a JSON object.")
    data = Path(ctx["data"])
    try:
        if action == "browse":
            result = _browse(body, data, unlocked)
        else:
            with _registry:
                if data not in _indexes:
                    _indexes[data] = _Index(data)
                index = _indexes[data]
            if action == "status":
                result = index.status()
            elif action == "apply":
                live = body.get("live", False)
                if type(live) is not bool:
                    raise ValueError("Live updates must be true or false.")
                unlocked, backend = _scan_access(ctx, body.get("roots"))
                result = index.apply(_roots(body.get("roots"), data, unlocked), live, unlocked, backend)
            elif action == "resume":
                unlocked, backend = _scan_access(ctx, index.info["roots"])
                result = index.resume(unlocked, backend)
            elif action == "reveal":
                result = _reveal(index, body, unlocked)
            elif action == "refresh":
                unlocked, backend = _scan_access(ctx, index.info["roots"])
                result = index.refresh(unlocked, backend)
            elif action == "search":
                result = _search(index, body, ctx)
            else:
                raise LookupError("Unknown Find action.")
    except sqlite3.Error:
        raise LookupError("The Find index is unavailable. Try Refresh or Apply again.") from None
    _checkpoint(unlocked)
    return result
