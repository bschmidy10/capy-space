"""Generate only disposable, known plaintext fixtures for the Rust interop tests."""
import ast
from contextlib import closing
import ctypes
from ctypes import wintypes as wt
import io
import json
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import time

APP = Path(__file__).resolve().parents[3] / "app"
PHRASE = "synthetic café key 🔑"
SAMPLE = b"Capy DPAPI fixture\0\xff"


def dpapi_definitions(profile, helpers=()):
    # Compile the production definitions by name. Importing the whole server would
    # initialize unrelated facilities and point module globals at an installed profile.
    path = APP / {"history":"myrecall.py", "memory":"capymem.py", "sim":"sim.py"}[profile]
    selected = []
    for node in ast.parse(path.read_text(encoding="utf-8-sig")).body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in ("_BLOB", "_dpapi", "_python_dpapi", "encrypt", "decrypt", *helpers):
            selected.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in ("_ENTROPY", "_crypt32", "_kernel32") for t in node.targets
        ):
            selected.append(node)
    scope = {"ctypes": ctypes, "wt": wt, "Path": Path}
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), scope)
    return scope


def dpapi_function(profile):
    scope = dpapi_definitions(profile)
    return scope.get("_python_dpapi", scope["_dpapi"])


def archive():
    sys.path.insert(0, str(APP))
    import backup
    import nativestorage
    from unittest.mock import patch
    try:
        with patch.object(nativestorage, "archive_api", return_value=None), tempfile.TemporaryDirectory(prefix="capy-rust-storage-") as folder:
            root = Path(folder)
            frames, meetings = root / "frames", root / "meetings"
            (frames / "2026-01-12").mkdir(parents=True)
            meetings.mkdir()
            rel = "2026-01-12/fixture01"
            (frames / (rel + ".bin")).write_bytes(b"\xff\x00screen fixture")
            (frames / (rel + "_t.bin")).write_bytes(b"thumb\x01")
            (meetings / "fixture.mtg").write_bytes(b"notes\0fixture")
            settings = root / "fixture-settings.json"
            settings.write_bytes(b'{"theme":"fixture"}')
            db = root / "fixture.sqlite"
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("CREATE TABLE frames(id, ts, app, title, path, width, height, text, emb)")
                conn.execute("INSERT INTO frames VALUES(1, 17.25, ?, NULL, ?, 23, 19, ?, ?)",
                             ("Fixture.exe", rel, "fictitious café", b"\x00\x01\x02\x03"))
                conn.commit()
            ctx = dict(DB_PATH=db, CONFIG_PATH=settings, FRAMES=frames, meetings_dir=meetings, decrypt=bytes)
            backup.create(ctx, PHRASE, str(root))
            deadline = time.monotonic() + 30
            while backup._lock.locked() and time.monotonic() < deadline:
                time.sleep(0.01)
            if backup._lock.locked() or backup.JOB["state"] != "done":
                raise RuntimeError("synthetic production backup failed")
            output = Path(backup.JOB["path"])
            assert output.resolve().parent == root.resolve()
            return output.read_bytes()
    finally:
        sys.path.remove(str(APP))


def signed_bad_end():
    # The writer cannot generate malformed content; use its own CNG implementation
    # to sign a deliberately inconsistent terminal index.
    sys.path.insert(0, str(APP))
    try:
        import backup
        salt = bytes(range(16))
        header = json.dumps({"v": 1, "app": "MyRecall", "cipher": "AES-256-GCM",
                             "kdf": {"alg": "PBKDF2-HMAC-SHA256", "iter": backup.ITERATIONS,
                                     "salt": salt.hex()}, "counts": {"snapshots": 0, "meetings": 0}}).encode()
        data = io.BytesIO()
        data.write(backup.MAGIC + struct.pack("<I", len(header)) + header)
        with closing(backup.Gcm(backup.derive_key(PHRASE, salt))) as gcm:
            records = (backup.CHECK, backup._rec({"type": "config"}, b"{}"), backup._rec({"type":"end", "records": 99}))
            for i, pt in enumerate(records):
                sealed = gcm.seal(pt, struct.pack("<Q", i))
                data.write(struct.pack("<I", len(sealed)) + sealed)
        return data.getvalue()
    finally:
        sys.path.remove(str(APP))


def selftest():
    for profile in ("history", "memory"):
        crypt = dpapi_function(profile)
        assert crypt(crypt(SAMPLE, True), False) == SAMPLE
    source = io.BytesIO(archive())
    import backup
    hdr = backup._header(source)
    assert hdr["counts"] == {"snapshots": 1, "meetings": 1}
    with closing(backup.Gcm(backup.derive_key(PHRASE, bytes.fromhex(hdr["kdf"]["salt"])))) as gcm:
        for i in range(5):
            n, = struct.unpack("<I", source.read(4))
            raw = gcm.open(source.read(n), struct.pack("<Q", i))
            if i == 0:
                assert raw == backup.CHECK
            else:
                meta, blobs = backup._unrec(raw)
                assert meta["type"] == ("config", "frame", "meeting", "end")[i - 1]
                if i == 4:
                    assert meta["records"] == 4 and not blobs
        assert not source.read(1)
    return b"synthetic Python DPAPI and backup fixtures passed\n"


def bridge_test(path):
    """Qualify the DLL supplied by the build, without installing it or importing the server."""
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch
    if path.name.lower() != "capy_storage.dll" or not path.is_absolute():
        raise ValueError("expected an absolute path to the built capy_storage.dll")
    sys.path.insert(0, str(APP))
    try:
        import nativestorage as native
    finally:
        sys.path.remove(str(APP))
    dll = native._Storage(path)
    for name, profile in (("history", native.HISTORY), ("memory", native.MEMORY_AND_SIM)):
        python = dpapi_function(name)
        for sample in (b"", SAMPLE, bytes(range(256)) * 8192):
            assert dll.dpapi(python(sample, True), False, profile) == sample
            assert python(dll.dpapi(sample, True, profile), False) == sample

    def round_trip(i):
        data = i.to_bytes(4, "little") + SAMPLE
        return dll.dpapi(dll.dpapi(data, True, native.HISTORY), False, native.HISTORY) == data

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(round_trip, range(16)))

    with patch.object(native, "_installed", return_value=dll):
        assert native.try_dpapi(native.try_dpapi(b"", True), False) == b""
        try:
            native.try_dpapi(b"invalid fixture", False)
        except OSError:
            pass
        else:
            raise AssertionError("invalid native ciphertext accepted")

    # A Python-side conversion failure must still release the native-owned allocation.
    with patch.object(dll, "release", wraps=dll.release) as release:
        with patch.object(native.ctypes, "string_at", side_effect=MemoryError):
            try:
                dll.dpapi(SAMPLE, True, native.HISTORY)
            except MemoryError:
                pass
            else:
                raise AssertionError("output copy failure lost")
        release.assert_called_once()

    entry = dpapi_definitions("history")
    python = entry["_python_dpapi"]
    with patch.object(native, "_installed", return_value=dll):
        # Ensure the real entry functions neither fall back for empty output nor retry a rejected ciphertext.
        def forbid_fallback(*_):
            raise AssertionError("unexpected fallback")
        with patch.dict(entry, _python_dpapi=forbid_fallback):
            for sample in (SAMPLE, b""):
                assert python(entry["encrypt"](sample), False) == sample
                assert entry["decrypt"](python(sample, True)) == sample
            try:
                entry["decrypt"](b"rejected fixture")
            except OSError:
                pass
            else:
                raise AssertionError("main entry accepted corrupt fixture")
    with patch.object(native, "_installed", return_value=None):
        assert native.try_dpapi(SAMPLE, True) is None
        assert entry["decrypt"](entry["encrypt"](SAMPLE)) == SAMPLE
    for name in ("memory", "sim"):
        entry = dpapi_definitions(name)
        python = entry["_python_dpapi"]
        with patch.object(native, "_installed", return_value=dll), patch.dict(entry, _python_dpapi=forbid_fallback):
            for sample in (b"", SAMPLE, bytes(range(256)) * 8192):
                assert entry["_dpapi"](python(sample, True), False) == sample
                assert python(entry["_dpapi"](sample, True), False) == sample
            try:
                entry["_dpapi"](dll.dpapi(SAMPLE, True, native.HISTORY), False)
            except OSError:
                pass
            else:
                raise AssertionError("no-entropy helper accepted a history ciphertext")
        with patch.object(native, "_installed", return_value=None):
            assert entry["_dpapi"](entry["_dpapi"](SAMPLE, True), False) == SAMPLE
    with tempfile.TemporaryDirectory(prefix="capy-native-profiles-") as folder:
        check_profile_files(Path(folder), dll, native)
    return b"Python/DLL history, memory and SIM parity, persisted files, release and concurrency passed\n"


def check_profile_files(root, dll, native):
    import base64
    import copy
    import os
    import threading
    from unittest.mock import patch

    sample = {"items": [{"text": "generated fixture"}], "profile": {}}
    for profile in ("memory", "sim"):
        memory = profile == "memory"
        scope = dpapi_definitions(profile, ("load", "save") if memory else ("_read", "_write"))
        path = root / ("memory.dat" if memory else "transfer_receipts.json")
        scope.update(base64=base64, os=os, copy=copy, json=json, _lock=threading.RLock(),
                     _cache={}, DIR=root, PATH=path, SECURE={path.name})

        def read():
            scope["_cache"].clear()
            return scope["load"]() if memory else scope["_read"](path, {}, strict=True)

        def write():
            if memory:
                scope["save"](sample)
            else:
                scope["_write"](path, sample)

        # Preserve each helper's existing JSON/base64 envelope and strict SIM receipt read.
        for writer, reader in ((dll, None), (None, dll)):
            with patch.object(native, "_installed", return_value=writer):
                write()
            sealed = base64.b64decode(path.read_bytes(), validate=True)
            assert json.loads(scope["_python_dpapi"](sealed, False)) == sample
            with patch.object(native, "_installed", return_value=reader):
                assert read() == sample


def main(mode):
    if mode == "bridge":
        return bridge_test(Path(sys.argv[2]))
    if mode == "archive":
        return archive()
    if mode == "bad-end":
        return signed_bad_end()
    if mode == "selftest":
        return selftest()
    action, profile = mode.split("-")
    if profile not in ("history", "memory"):
        raise ValueError("unknown fixture")
    crypt = dpapi_function(profile)
    if action == "protect":
        return crypt(SAMPLE, True)
    if action == "unprotect":
        blob = sys.stdin.buffer.read(65_537)
        assert 0 < len(blob) <= 65_536
        assert crypt(blob, False) == SAMPLE
        return b"ok"
    raise ValueError("unknown fixture")


if __name__ == "__main__":
    sys.stdout.buffer.write(main(sys.argv[1]))

