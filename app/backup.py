"""MyRecall encrypted backup and restore.

What's in a backup: screen history (snapshots, their text and search vectors), meeting notes and transcripts, and
settings plus workspace libraries and saved chats. Not included: AI models (re-downloadable), the file-search index (rebuilt from your folders), the hub's
browser profile and logs.

On this PC the data is encrypted with DPAPI, which only this Windows account can read. A backup is re-encrypted with
a passphrase instead, so it can be restored after a reinstall or on another PC:
  * key = PBKDF2-HMAC-SHA256(passphrase, random 16-byte salt, 600 000 rounds) -> 256-bit
  * every record = AES-256-GCM (random 96-bit nonce, record number as associated data, 128-bit tag)
Both come from Windows' own CNG library (bcrypt.dll) - no third-party crypto. Lose the passphrase and the backup is
unreadable; that is the point.

File layout: b"MRBAK001" | u32 header length | header JSON (kdf parameters, created, counts) |
             records: u32 length | nonce | ciphertext | tag ... ; record 0 is a passphrase check, the last is "end".
Restore merges: snapshots and meetings that already exist here are skipped, nothing is deleted.
"""
from __future__ import annotations

from contextlib import closing, contextmanager, ExitStack
import ctypes
import ctypes.wintypes as wt
import json
import os
import sqlite3
import capydb
import backup_workspace
import struct
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import nativestorage

MAGIC = b"MRBAK001"
ITERATIONS = 600_000
CHECK = b"MyRecall backup passphrase check"

# ----------------------------------------------------------------------------- Windows CNG (bcrypt.dll)
_bc = ctypes.windll.bcrypt if os.name == "nt" else None  # elsewhere: the `cryptography` versions below
_H = ctypes.c_void_p


class _AuthInfo(ctypes.Structure):  # BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO
    _fields_ = [("cbSize", wt.ULONG), ("dwInfoVersion", wt.ULONG), ("pbNonce", ctypes.c_void_p), ("cbNonce", wt.ULONG),
                ("pbAuthData", ctypes.c_void_p), ("cbAuthData", wt.ULONG), ("pbTag", ctypes.c_void_p), ("cbTag", wt.ULONG),
                ("pbMacContext", ctypes.c_void_p), ("cbMacContext", wt.ULONG), ("cbAAD", wt.ULONG),
                ("cbData", ctypes.c_ulonglong), ("dwFlags", wt.ULONG)]


def _ok(status, what):
    if status != 0:
        raise OSError(f"{what} failed: NTSTATUS 0x{status & 0xFFFFFFFF:08X}")


def derive_key(passphrase: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:
    alg = _H()
    _ok(_bc.BCryptOpenAlgorithmProvider(ctypes.byref(alg), "SHA256", None, 0x8), "open SHA256")  # HMAC flag
    try:
        pw = passphrase.encode("utf-8")
        out = ctypes.create_string_buffer(32)
        _bc.BCryptDeriveKeyPBKDF2.argtypes = (_H, ctypes.c_char_p, wt.ULONG, ctypes.c_char_p, wt.ULONG,
                                              ctypes.c_ulonglong, ctypes.c_void_p, wt.ULONG, wt.ULONG)
        _ok(_bc.BCryptDeriveKeyPBKDF2(alg, pw, len(pw), salt, len(salt), iterations, out, 32, 0), "PBKDF2")
        return out.raw
    finally:
        _bc.BCryptCloseAlgorithmProvider(alg, 0)


class Gcm:
    def __init__(self, key: bytes):
        self.alg, self.key = _H(), _H()
        _ok(_bc.BCryptOpenAlgorithmProvider(ctypes.byref(self.alg), "AES", None, 0), "open AES")
        mode = "ChainingModeGCM\0".encode("utf-16-le")
        _ok(_bc.BCryptSetProperty(self.alg, "ChainingMode", mode, len(mode), 0), "set GCM")
        self._kb = ctypes.create_string_buffer(key, len(key))
        _ok(_bc.BCryptGenerateSymmetricKey(self.alg, ctypes.byref(self.key), None, 0, self._kb, len(key), 0), "key")

    def _info(self, nonce, aad, tag):
        i = _AuthInfo()
        i.cbSize, i.dwInfoVersion = ctypes.sizeof(_AuthInfo), 1
        i.pbNonce, i.cbNonce = ctypes.cast(nonce, ctypes.c_void_p), 12
        i.pbAuthData, i.cbAuthData = ctypes.cast(aad, ctypes.c_void_p), len(aad.raw)
        i.pbTag, i.cbTag = ctypes.cast(tag, ctypes.c_void_p), 16
        return i

    def seal(self, data: bytes, aad: bytes) -> bytes:
        nonce = ctypes.create_string_buffer(os.urandom(12), 12)
        a = ctypes.create_string_buffer(aad, len(aad))
        tag = ctypes.create_string_buffer(16)
        info = self._info(nonce, a, tag)
        pt = ctypes.create_string_buffer(data, len(data))
        out = ctypes.create_string_buffer(max(1, len(data)))
        n = wt.ULONG()
        _ok(_bc.BCryptEncrypt(self.key, pt, len(data), ctypes.byref(info), None, 0, out, len(data), ctypes.byref(n), 0), "encrypt")
        return nonce.raw + out.raw[:n.value] + tag.raw

    def open(self, blob: bytes, aad: bytes) -> bytes:
        nonce = ctypes.create_string_buffer(blob[:12], 12)
        tag = ctypes.create_string_buffer(blob[-16:], 16)
        ct = blob[12:-16]
        a = ctypes.create_string_buffer(aad, len(aad))
        info = self._info(nonce, a, tag)
        cb = ctypes.create_string_buffer(ct, max(1, len(ct)))
        out = ctypes.create_string_buffer(max(1, len(ct)))
        n = wt.ULONG()
        st = _bc.BCryptDecrypt(self.key, cb, len(ct), ctypes.byref(info), None, 0, out, len(ct), ctypes.byref(n), 0)
        if st != 0:
            raise ValueError("wrong passphrase, or the backup file is damaged")
        return out.raw[:n.value]

    def close(self):
        _bc.BCryptDestroyKey(self.key)
        _bc.BCryptCloseAlgorithmProvider(self.alg, 0)


if _bc is None:
    # macOS / Linux: the same PBKDF2-HMAC-SHA256 and AES-256-GCM (nonce | ciphertext | tag) from the `cryptography`
    # package, so a backup made on a Mac restores on Windows and the other way round.
    def derive_key(passphrase: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:  # noqa: F811
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        return PBKDF2HMAC(hashes.SHA256(), 32, salt, iterations).derive(passphrase.encode("utf-8"))

    class Gcm:  # noqa: F811
        def __init__(self, key: bytes):
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            self._aes = AESGCM(key)

        def seal(self, data: bytes, aad: bytes) -> bytes:
            nonce = os.urandom(12)
            return nonce + self._aes.encrypt(nonce, data, aad)  # ciphertext already ends with the 16-byte tag

        def open(self, blob: bytes, aad: bytes) -> bytes:
            from cryptography.exceptions import InvalidTag
            try:
                return self._aes.decrypt(blob[:12], blob[12:], aad)
            except (InvalidTag, ValueError):
                raise ValueError("wrong passphrase, or the backup file is damaged") from None

        def close(self):
            pass


# ----------------------------------------------------------------------------- jobs
JOB: dict = {"state": "idle"}
_lock = threading.Lock()


def _rec(meta: dict, *blobs: bytes) -> bytes:
    m = json.dumps({**meta, "sizes": [len(b) for b in blobs]}).encode()
    return struct.pack("<I", len(m)) + m + b"".join(blobs)


def _unrec(pt: bytes) -> tuple[dict, list[bytes]]:
    if len(pt) < 4:
        raise ValueError("Incomplete backup record.")
    (ml,) = struct.unpack_from("<I", pt)
    pos = 4 + ml
    if pos > len(pt):
        raise ValueError("Incomplete backup metadata.")
    meta = json.loads(pt[4:pos])
    sizes = meta.get("sizes") if isinstance(meta, dict) else None
    if (not isinstance(sizes, list) or any(type(size) is not int or size < 0 for size in sizes)
            or sum(sizes) != len(pt) - pos):
        raise ValueError("Invalid backup record sizes.")
    blobs = []
    for size in sizes:
        blobs.append(pt[pos:pos + size])
        pos += size
    return meta, blobs


MAX_SEALED_RECORD = 128 * 1024 * 1024
MAX_CONFIG = 4 * 1024 * 1024


def _job_guard(ctx, selected):
    check_path = ctx.get("check_path")
    cancelled = ctx.get("cancelled")
    current = ctx.get("grant_id")
    initial = current() if current is not None else None

    def check():
        if cancelled is not None and cancelled():
            raise PermissionError("Backup operation cancelled.")
        if current is not None and (initial is None or current() != initial):
            raise PermissionError("Backup access expired. Unlock and retry.")
        if check_path is not None:
            check_path(selected)

    check()
    return check


def _bounded_read(path, limit):
    with path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        if size > limit:
            raise ValueError("Backup source record is too large.")
        data = source.read(size + 1)
        if len(data) != size:
            raise ValueError("Backup source record changed. Retry.")
        return data


@contextmanager
def _writer(stream, passphrase, frames, meetings):
    api = nativestorage.archive_api()
    if api is not None:
        with closing(api.open(stream, passphrase, counts=(frames, meetings))) as writer:
            yield writer.put
            writer.finish()
        return
    # Compatibility for a previously installed DPAPI-only DLL.
    salt = os.urandom(16)
    header = json.dumps({"app": "MyRecall", "v": 1, "created": time.time(),
                         "kdf": {"alg": "PBKDF2-HMAC-SHA256", "iter": ITERATIONS, "salt": salt.hex()},
                         "cipher": "AES-256-GCM", "counts": {"snapshots": frames, "meetings": meetings}}).encode()
    def write_block(data):
        if stream.write(data) != len(data):
            raise OSError("Incomplete backup write.")

    write_block(MAGIC + struct.pack("<I", len(header)) + header)
    with closing(Gcm(derive_key(passphrase, salt))) as gcm:
        index = 0

        def seal(raw):
            nonlocal index
            if len(raw) > MAX_SEALED_RECORD - 28:
                raise ValueError("Backup record is too large.")
            ciphertext = gcm.seal(raw, struct.pack("<Q", index))
            write_block(struct.pack("<I", len(ciphertext)))
            write_block(ciphertext)
            index += 1

        def put(meta, *parts):
            seal(_rec(meta, *parts))

        seal(CHECK)
        yield put
        put({"type": "end", "records": index})


def _records(stream, passphrase, hdr, raw_header, check):
    api = nativestorage.archive_api()
    if api is not None:
        with closing(api.open(stream, passphrase, header=raw_header)) as reader:
            while True:
                check()
                raw = reader.next_record()
                check()
                if raw is None:
                    return
                yield _unrec(raw)
                del raw
    else:
        salt = bytes.fromhex(hdr["kdf"]["salt"])
        seen = {"snapshots": 0, "meetings": 0}
        has_config = False
        with closing(Gcm(derive_key(passphrase, salt))) as gcm:
            index = 0
            while True:
                check()
                length = stream.read(4)
                n = int.from_bytes(length, "little")
                if len(length) != 4 or not 28 <= n <= MAX_SEALED_RECORD:
                    raise ValueError("Incomplete or oversized backup record.")
                blob = stream.read(n)
                if len(blob) != n:
                    raise ValueError("The backup is incomplete.")
                raw = gcm.open(blob, struct.pack("<Q", index))
                check()
                if index == 0:
                    if raw != CHECK:
                        raise ValueError("Wrong passphrase.")
                else:
                    meta, parts = _unrec(raw)
                    kind = meta["type"]
                    if kind == "end":
                        if (parts or meta.get("records") != index or stream.read(1)
                                or not has_config or seen != hdr["counts"]):
                            raise ValueError("Invalid backup end marker or record counts.")
                        return
                    if kind == "config":
                        if has_config or len(parts) != 1 or len(parts[0]) > MAX_CONFIG:
                            raise ValueError("Invalid settings record.")
                        has_config = True
                    elif kind in ("frame", "meeting"):
                        key = "snapshots" if kind == "frame" else "meetings"
                        seen[key] += 1
                        if seen[key] > hdr["counts"][key]:
                            raise ValueError("Backup record count exceeds manifest.")
                    yield meta, parts
                index += 1


def _start_job(run, name):
    try:
        threading.Thread(target=run, daemon=True, name=name).start()
    except RuntimeError:
        JOB.update(state="error", error="The backup worker could not start.")
        _lock.release()
        raise
    return dict(JOB)


def default_folder() -> Path:
    return Path(os.environ["USERPROFILE"]) / "Documents" / "MyRecall Backups"


def create(ctx: dict, passphrase: str, folder: str | None = None) -> dict:
    """ctx: DATA, FRAMES, DB_PATH, CONFIG_PATH, decrypt, meetings_dir. Runs in a background thread."""
    if len(passphrase) < 8:
        raise ValueError("Use a passphrase of at least 8 characters.")
    out_dir = Path(folder) if folder else default_folder()
    check = _job_guard(ctx, out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"MyRecall-backup-{datetime.now():%Y-%m-%d-%H%M%S-%f}-{os.urandom(3).hex()}.mrbak"
    if not _lock.acquire(blocking=False):
        raise ValueError("A backup or restore is already running.")
    JOB.clear()
    JOB.update(state="running", kind="backup", phase="preparing", done=0, total=0, path=str(path), started=time.time())

    def run():
        tmp = path.with_suffix(".partial")
        resources = ExitStack()
        owned = False
        try:
            check()
            db = resources.enter_context(closing(capydb.connect(ctx["DB_PATH"], rows=True, timeout=30)))
            db.execute("BEGIN")
            frame_count = db.execute("SELECT count(*) FROM frames").fetchone()[0]
            frames = db.execute("SELECT id, ts, app, title, path, width, height, text, emb FROM frames ORDER BY ts")
            mdir: Path = ctx["meetings_dir"]
            mfiles = sorted(mdir.glob("*.mtg")) if mdir.exists() else []
            JOB.update(total=frame_count + len(mfiles) + 2, phase="deriving the key")
            check()
            with open(tmp, "xb", buffering=0) as stream:
                owned = True
                with _writer(stream, passphrase, frame_count, len(mfiles)) as put:
                    check()
                    config = Path(ctx["CONFIG_PATH"])
                    workspace = backup_workspace.pack(ctx, _bounded_read, check)
                    put({"type": "config", **workspace}, _bounded_read(config, MAX_CONFIG) if config.exists() else b"{}")
                    JOB.update(phase="screen history")
                    for n, row in enumerate(frames, 1):
                        check()
                        blobs = []
                        for target in _frame_targets(ctx["FRAMES"], row["path"]):
                            # DPAPI incurs a small envelope overhead on the original record.
                            data = _bounded_read(target, MAX_SEALED_RECORD + 65536) if target.exists() else None
                            blobs.append(ctx["decrypt"](data) if data is not None else b"")
                        check()
                        meta = {k: row[k] for k in ("ts", "app", "title", "path", "width", "height", "text")}
                        put({"type": "frame", **meta}, *blobs, row["emb"] or b"")
                        JOB["done"] = n
                    JOB.update(phase="meeting notes")
                    for meeting in mfiles:
                        check()
                        if meeting.resolve().parent != mdir.resolve():
                            raise ValueError("Meeting source is outside the meetings folder.")
                        data = ctx["decrypt"](_bounded_read(meeting, MAX_SEALED_RECORD + 65536))
                        check()
                        put({"type": "meeting", "name": meeting.name}, data)
                        JOB["done"] += 1
                    check()
                os.fsync(stream.fileno())
                size = os.fstat(stream.fileno()).st_size
            check()
            JOB.update(phase="verifying the saved records")
            with open(tmp, "rb", buffering=0) as source:
                header, raw = _header(source, with_raw=True)
                with closing(_records(source, passphrase, header, raw, check)) as records:
                    for meta, parts in records:
                        if meta["type"] == "config":
                            if meta.get("workspace_v1") != workspace.get("workspace_v1"):
                                raise ValueError("Backup workspace check failed.")
                            backup_workspace.unpack(meta)
                            if not isinstance(json.loads(parts[0]), dict):
                                raise ValueError("Invalid settings.")
            check()
            tmp.rename(path)  # On Windows an existing backup can never be replaced.
            if "verified" in ctx:
                ctx["verified"]()
            JOB.update(state="done", phase="done", verified=True, size=size, seconds=round(time.time() - JOB["started"], 1))
        except Exception as e:
            JOB.update(state="error", error=str(e))
            if owned:
                tmp.unlink(missing_ok=True)
        finally:
            try:
                resources.close()
            finally:
                _lock.release()

    return _start_job(run, "backup")


def _header(stream, *, with_raw=False):
    if stream.read(8) != MAGIC:
        raise ValueError("That isn't a Capy Space backup file.")
    length = stream.read(4)
    if len(length) != 4 or not 0 < (size := int.from_bytes(length, "little")) <= 65536:
        raise ValueError("The backup header is incomplete or invalid.")
    raw = stream.read(size)
    if len(raw) != size:
        raise ValueError("The backup header is incomplete.")
    try:
        hdr = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("The backup header is unreadable.") from exc
    if not isinstance(hdr, dict):
        raise ValueError("The backup header is invalid.")
    kdf, counts = hdr.get("kdf"), hdr.get("counts")
    if (hdr.get("v") != 1 or hdr.get("cipher") != "AES-256-GCM" or not isinstance(kdf, dict)
            or kdf.get("alg") != "PBKDF2-HMAC-SHA256" or kdf.get("iter") != ITERATIONS):
        raise ValueError("The backup format or encryption settings are unsupported.")
    salt = kdf.get("salt")
    if not isinstance(salt, str) or len(salt) != 32 or any(ch not in "0123456789abcdefABCDEF" for ch in salt):
        raise ValueError("The backup contains an invalid salt.")
    if (not isinstance(counts, dict) or set(counts) != {"snapshots", "meetings"}
            or any(type(n) is not int or n < 0 for n in counts.values())):
        raise ValueError("The backup contains invalid record counts.")
    return (hdr, raw) if with_raw else hdr


def read_header(path: str) -> dict:
    with open(path, "rb") as f:
        return _header(f)


def _frame_targets(root, rel):
    p = Path(rel)
    if (not p.parts or p.anchor or ".." in p.parts
            or any(":" in part or Path(part).is_reserved() for part in p.parts)):
        raise ValueError("Invalid snapshot path in backup.")
    targets = [(root / (str(p) + suffix)).resolve() for suffix in (".bin", "_t.bin")]
    if not all(target.is_relative_to(root.resolve()) for target in targets):
        raise ValueError("The snapshot path is outside the History folder.")
    return targets


def _stage_restore(ctx, records, stage, manifest, db, settings, check):
    """Stage privately until the record iterator verifies the terminal and exact EOF."""
    have = {r[0] for r in db.execute("SELECT path FROM frames")}
    config = None
    workspace = {}
    JOB["phase"] = "checking backup and preparing files"
    for index, (meta, blobs) in enumerate(records, 1):
        check()
        kind = meta["type"]
        if kind == "config" and len(blobs) == 1:
            workspace = backup_workspace.unpack(meta)
            if settings:
                config = json.loads(blobs[0] or b"{}")
                if not isinstance(config, dict):
                    raise ValueError("Invalid backed-up settings.")
        elif kind in ("frame", "meeting"):
            JOB["done"] += 1
            if kind == "frame":
                full, thumb, emb = blobs
                _frame_targets(ctx["FRAMES"], meta["path"])
                keep = meta["path"] not in have
                have.add(meta["path"])
                contents = (full, thumb)
            else:
                name = meta["name"]
                if Path(name).name != name or not name.endswith(".mtg") or ":" in name:
                    raise ValueError("Invalid meeting filename in backup.")
                (meeting,) = blobs
                keep = not (ctx["meetings_dir"] / name).exists()
                contents, emb = (meeting,), b""
            if keep:
                for part, blob in enumerate(contents):
                    if blob or kind == "meeting":
                        (stage / f"{index}-{part}").write_bytes(ctx["encrypt"](blob))
                # Only encrypted metadata and embeddings are written to staging.
                manifest.execute("INSERT INTO records VALUES(?,?)",
                                 (index, ctx["encrypt"](_rec(meta, emb))))
            else:
                JOB["skipped"] += 1
        else:
            raise ValueError("Unrecognized record in backup.")
    return config, workspace


def _write_config(path, content):
    fd, name = tempfile.mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(content)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _publish_restore(ctx, stage, manifest, db, config, check, workspace):
    JOB["phase"] = "merging verified records"
    created = []
    cfg_path = Path(ctx["CONFIG_PATH"])
    previous_config = None
    config_changed = False
    added = 0
    try:
        check()
        db.execute("BEGIN IMMEDIATE")
        have = {r[0] for r in db.execute("SELECT path FROM frames")}
        for index, record in manifest.execute("SELECT n, protected FROM records ORDER BY n"):
            check()
            meta, (emb,) = _unrec(ctx["decrypt"](record))
            if meta["type"] == "frame":
                if meta["path"] in have:
                    JOB["skipped"] += 1
                    continue
                targets = _frame_targets(ctx["FRAMES"], meta["path"])
                db.execute("INSERT INTO frames(ts,app,title,path,width,height,text,emb) VALUES(?,?,?,?,?,?,?,?)",
                           (meta["ts"], meta["app"], meta["title"], meta["path"], meta["width"], meta["height"],
                            meta["text"], emb or None))
                have.add(meta["path"])
            else:
                target = ctx["meetings_dir"] / meta["name"]
                if target.exists():
                    JOB["skipped"] += 1
                    continue
                targets = (target,)
            for part, target in enumerate(targets):
                check()
                incoming = stage / f"{index}-{part}"
                if not incoming.exists():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    # Staging is inside the data directory. Publish the complete file only
                    # if the destination name is still free, on both Windows and POSIX.
                    os.link(incoming, target)
                except FileExistsError:
                    if meta["type"] == "meeting" or ctx["decrypt"](target.read_bytes()) != ctx["decrypt"](incoming.read_bytes()):
                        raise ValueError("A file changed during restore. Retry after other work finishes.") from None
                else:
                    created.append(target)
            added += 1
        n, skipped = backup_workspace.publish(ctx, workspace, stage, created, db, check)
        added += n
        JOB["skipped"] += skipped
        if config is not None:
            check()
            previous_config = cfg_path.read_bytes() if cfg_path.exists() else None
            current = json.loads(previous_config or b"{}")
            for key in ("web_port", "embed_port", "llm_url", "llm_model"):
                config.pop(key, None)
            current.update(config)
            _write_config(cfg_path, json.dumps(current, indent=2).encode("utf-8"))
            config_changed = True
        check()
        db.commit()
    except BaseException:
        db.rollback()
        for path in reversed(created):
            path.unlink(missing_ok=True)
        if config_changed:
            if previous_config is None:
                cfg_path.unlink(missing_ok=True)
            else:
                _write_config(cfg_path, previous_config)
        raise
    JOB["added"] = added


def restore(ctx: dict, path: str, passphrase: str, settings: bool = False) -> dict:
    check = _job_guard(ctx, path)
    hdr = read_header(path)
    total = sum(hdr["counts"].values())
    if not _lock.acquire(blocking=False):
        raise ValueError("A backup or restore is already running.")
    JOB.clear()
    JOB.update(state="running", kind="restore", phase="checking the passphrase", done=0,
               total=total, path=path, started=time.time(), added=0, skipped=0)

    def run():
        try:
            with ExitStack() as resources:
                check()
                source = resources.enter_context(open(path, "rb", buffering=0))
                selected, raw_header = _header(source, with_raw=True)
                if selected != hdr:
                    raise ValueError("The selected backup changed. Select it again.")
                records = resources.enter_context(closing(_records(source, passphrase, selected, raw_header, check)))
                db = resources.enter_context(closing(capydb.connect(ctx["DB_PATH"], timeout=30)))
                stage = Path(resources.enter_context(tempfile.TemporaryDirectory(dir=ctx["DATA"], prefix="restore-")))
                manifest = resources.enter_context(closing(sqlite3.connect(stage / "manifest.db")))
                manifest.execute("CREATE TABLE records(n INTEGER PRIMARY KEY, protected BLOB NOT NULL)")
                config, workspace = _stage_restore(ctx, records, stage, manifest, db, settings, check)
                import projects
                import promises
                with projects._lock, promises._lock:
                    _publish_restore(ctx, stage, manifest, db, config, check, workspace)
                    for store in (projects, promises):
                        if store.PATH.parent == ctx["DATA"] and store.PATH.name in workspace:
                            store._cache.clear()
            if "on_done" in ctx:
                ctx["on_done"]()
            JOB.update(state="done", phase="done", seconds=round(time.time() - JOB["started"], 1))
        except Exception as e:
            JOB.update(state="error", error=str(e))
        finally:
            _lock.release()

    return _start_job(run, "restore")


def list_backups(folder: Path | None = None) -> list[dict]:
    d = folder or default_folder()
    out = []
    for p in sorted(d.glob("*.mrbak"), key=lambda p: p.stat().st_mtime, reverse=True) if d.exists() else []:
        try:
            h = read_header(str(p))
            out.append({"path": str(p), "name": p.name, "size": p.stat().st_size, "created": h.get("created"),
                        "counts": h.get("counts", {})})
        except Exception:
            continue
    return out
