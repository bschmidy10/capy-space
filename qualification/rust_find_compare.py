"""Compare the Rust metadata batch with Capy's Python walker on a new disposable Windows tree."""
import argparse
from contextlib import closing
import ctypes
import json
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import capyfind as find


def native(executable, manifest, *, reject=False):
    result = subprocess.run([str(executable)], input=json.dumps(manifest).encode(), capture_output=True, timeout=180)
    if reject:
        if not result.returncode or result.stdout:
            raise AssertionError("Rejected manifest produced a batch")
        return None
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    return json.loads(result.stdout)


def python_rows(root, data):
    stats = {"skipped": 0, "inaccessible": 0}
    return {p: (kind, size, mt) for p, _, _, kind, _, size, mt, _, _ in
            find._walk(str(root), data, lambda: None, stats)}


def comparable(batch):
    def metadata(row):
        sec, frac = divmod(row["filetime"] - 116444736000000000, 10_000_000)
        return row["kind"], row["size"], sec + frac / 10_000_000
    return {p: metadata(r) for p, r in batch["entries"].items()}


def compare(actual, expected):
    if actual.keys() != expected.keys():
        raise AssertionError(f"Different row sets: {len(actual.keys() ^ expected.keys())} paths")
    for path, (kind, size, mtime) in actual.items():
        other = expected[path]
        if (kind, size, mtime) != other:
            raise AssertionError(f"Different metadata for synthetic item {Path(path).name}")


def publish(con, batch):
    """Apply the replace scopes and upserts in one transaction, preserving surviving entry IDs."""
    root = batch["root"]
    with con:
        con.execute("DELETE FROM incoming")
        def records():
            for path, (kind, size, mtime) in comparable(batch).items():
                p = Path(path)
                name = p.name or path
                ext = p.suffix[1:].casefold() if kind == "file" else ""
                yield (path, name, root, kind, ext, size, mtime, name.casefold(), path.casefold())
        con.executemany(f"INSERT INTO incoming({find._COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?)", records())
        for scope in batch["replace"]:
            prefix = scope.rstrip("\\") + "\\"
            con.execute("""DELETE FROM entries WHERE root=? AND (path=? OR substr(path,1,length(?))=?)
                           AND NOT EXISTS(SELECT 1 FROM incoming i WHERE i.path=entries.path)""",
                        (root, scope, prefix, prefix))
        con.execute(f"""INSERT INTO entries({find._COLUMNS}) SELECT {find._COLUMNS} FROM incoming WHERE true
                    ON CONFLICT(path) DO UPDATE SET kind=excluded.kind, size=excluded.size, ext=excluded.ext,
                    mtime=excluded.mtime WHERE entries.kind!=excluded.kind OR entries.size IS NOT excluded.size
                    OR entries.mtime!=excluded.mtime""")




def full_scans(root, args, data):
    # Use the same excluded app-data directory for both backends and compare persisted rows
    # after every pass. Time Apply/Refresh through worker exit (includes SQLite publication).
    generation = ["fixture-owner"]
    ctx = dict(data=data, cfg={}, unlocked=lambda: True, grant_id=lambda: generation[0])

    def run(action, body, expect="idle"):
        start = time.perf_counter()
        find.dispatch(action, body, ctx)
        index = find._indexes[data]
        index.worker.join(120)
        duration = 1000 * (time.perf_counter() - start)
        assert not index.worker.is_alive() and index.phase == expect, (index.phase, expect)
        return duration

    def rows():
        with closing(find._connect(data / find._DB)) as con:
            return {p: (kind, size, mt) for p, kind, size, mt in con.execute("SELECT path,kind,size,mtime FROM entries")}

    def indices():
        with closing(find._connect(data / find._DB)) as con:
            return sorted(tuple(r) for r in con.execute("SELECT * FROM entries"))

    backends = ("python", "native", "auto")
    durations = {f"{backend}_{action}_ms": [] for backend in backends for action in ("refresh", "apply")}
    cold = {}
    native_full = find._native_full
    created = {"roots": [str(root)], "live": False}
    expected = python_rows(root, data)
    expected_stats = {"skipped": 0, "inaccessible": 0}
    expected_fields = sorted(find._walk(str(root), data, lambda: None, expected_stats))
    for backend in ("python", "native"):
        ctx["find_scan_backend"] = backend
        with patch.object(find, "_native_full", wraps=native_full) as scanned, \
                patch.object(find, "_complete_walk", side_effect=AssertionError("unexpected retry")):
            cold[backend + "_apply_ms"] = round(run("apply", created), 2)
            assert scanned.call_count == (1 if backend == "native" else 0)
        compare(rows(), expected)
        if backend == "python":
            # Clear via the real interface for an empty-index native Apply.
            find.dispatch("apply", {"roots": [], "live": False}, ctx)
    for i in range(args.runs):
        order = backends[i % 3:] + backends[:i % 3]
        for backend in order[::1 if i % 2 == 0 else -1]:
            if backend == "auto":
                ctx.pop("find_scan_backend", None)
            else:
                ctx["find_scan_backend"] = backend
            with patch.object(find, "_native_full", wraps=native_full) as scanned:
                find.dispatch("apply", {"roots": [], "live": False}, ctx)
                durations[backend + "_apply_ms"].append(run("apply", created))
                state = find._indexes[data].info
                assert state["skipped"] == expected_stats["skipped"] and state["inaccessible"] == 0
                with closing(find._connect(data / find._DB)) as con:
                    actual = sorted(tuple(row) for row in con.execute(f"SELECT {find._COLUMNS} FROM entries"))
                assert actual == expected_fields, "Published fields differ from Python, including Unicode keys"
                original = indices()
                durations[backend + "_refresh_ms"].append(run("refresh", {}))
                if backend == "auto" and len(expected) < 64:
                    scanned.assert_not_called()
                if backend == "auto" and len(expected) >= 256:
                    assert scanned.called
            assert indices() == original, "Refresh changed an unchanged SQLite row or ID"

    ctx["find_scan_backend"] = "native"
    hit = find.dispatch("search", {"query": "file: stable"}, ctx)["results"]
    assert len(hit) == 1 and isinstance(hit[0]["id"], str)
    hit = find.dispatch("search", {"query": "file: résumé ext:été"}, ctx)["results"]
    assert len(hit) == 1 and isinstance(hit[0]["id"], str) and hit[0]["name"] == "résumé.ÉTÉ"

    # No native launch for unrepresented policies. Retry the actual Python walker under the original grant.
    mask, skip = find._policy()
    strict = find.re.compile(skip.pattern + r"|\\project(\\|$)", skip.flags)
    forbidden = Mock(side_effect=AssertionError("unexpected DLL scan"))
    policy_source = sys.modules["fileindex"]
    with patch.object(policy_source, "SKIP_DIRS", strict), patch.object(find, "_scanner", return_value=forbidden):
        run("refresh", {})
        assert str(root / "project") not in rows()
        forbidden.assert_not_called()

    # Stage a fictitious row and make the DLL decline the root. Its savepoint
    # must disappear even when the Python retry subsequently succeeds.
    def partial(raw, length, data_raw, data_len, mask, check, permit, receive):
        assert check() == permit(raw, length, 16, 1) == 1
        values = json.dumps([["", None, 123, False], ["unpublished.txt", 0, 123, False]]).encode()
        assert receive(values, len(values)) == 1
        return -1

    stable = root / "stable.txt"
    with patch.object(find, "_scanner", return_value=partial):
        run("refresh", {})
        compare(rows(), expected)
    before = indices()

    def incomplete(root_name, data_path, check, stats):
        stats["inaccessible"] += 1
        yield find._record(stable, stable.lstat(), root_name)
    with patch.object(find, "_scanner", return_value=partial), patch.object(find, "_walk", incomplete):
        run("refresh", {}, "error")
        assert indices() == before

    # Withdraw the grant after a real batch has reached SQLite, before returning from Rust.
    scanner = find._scanner()
    def rotated(raw, length, data_raw, data_len, mask, check, permit, receive):
        def after_batch(address, size):
            assert receive(address, size) == 1
            generation[0] = "second-owner"
            return check()
        return scanner(raw, length, data_raw, data_len, mask, check, permit, find._ReceiveRows(after_batch))
    with patch.object(find, "_scanner", return_value=rotated), \
            patch.object(find, "_complete_walk", side_effect=AssertionError("retried after revocation")):
        run("refresh", {}, "locked")
        assert indices() == before

    # The SQL merge and settings write have executed, but the transaction is still reversible.
    added = root / "unpublished-at-commit.txt"
    added.touch()
    original_save = find._save
    for change in ("grant", "policy"):
        def invalidate_at_commit(connection, info):
            original_save(connection, info)
            if change == "grant":
                generation[0] = "third-owner"
            else:
                policy_source.SKIP_DIRS = strict
        with patch.object(policy_source, "SKIP_DIRS", skip), \
                patch.object(find, "_save", side_effect=invalidate_at_commit):
            run("refresh", {}, "locked" if change == "grant" else "error")
            assert indices() == before and str(added) not in rows()
    added.unlink()

    index = find._indexes[data]
    with patch.object(find, "_native_full", side_effect=AssertionError("incremental native scan")), \
            patch.object(find, "_changed_rows", wraps=find._changed_rows) as changed:
        index._publish({str(root): {stable}}, lambda: None, index.info, "native")
        changed.assert_called_once()
    run("refresh", {})
    compare(rows(), python_rows(root, data))

    def stable_id():
        with closing(find._connect(data / find._DB)) as con:
            return con.execute("SELECT id FROM entries WHERE path=?", (str(stable),)).fetchone()[0]
    stable_key = stable_id()
    old = root / "Ébauche.txt"
    new = root / "改訂.txt"
    old.touch()
    run("refresh", {})
    old.rename(new)
    new.write_bytes(b"updated fixture")
    run("refresh", {})
    hits = find.dispatch("search", {"query": "file: 改訂"}, ctx)["results"]
    assert len(hits) == 1 and hits[0]["size"] == 15 and hits[0]["id"] and str(old) not in rows()
    new.unlink()
    run("refresh", {})
    assert stable_id() == stable_key and not find.dispatch("search", {"query": "file: 改訂"}, ctx)["results"]

    # Superseding Apply cancels the same worker even while it holds an uncommitted batch.
    ready = threading.Event()
    def suspended(raw, length, data_raw, data_len, mask, check, permit, receive):
        def wait_after_batch(address, size):
            if receive(address, size) != 1:
                return -1
            stopped = index.cancel
            ready.set()
            if not stopped.wait(5):
                return -1
            return check()
        return scanner(raw, length, data_raw, data_len, mask, check, permit, find._ReceiveRows(wait_after_batch))
    with patch.object(find, "_scanner", return_value=suspended):
        find.dispatch("refresh", {}, ctx)
        worker = index.worker
        assert ready.wait(5)
        find.dispatch("apply", {"roots": [], "live": False}, ctx)
        worker.join(5)
        assert not worker.is_alive() and index.phase == "idle" and not rows()
    return cold, durations


def replaced_root(folder):
    data = folder / "second-fixture-db"
    a, b = folder / "first-root", folder / "second-root"
    for path in (a, b):
        path.mkdir()
        (path / "original.txt").touch()
    scope = {"roots": [str(a), str(b)], "live": False}
    ctx = dict(data=data, cfg={}, unlocked=lambda: True, grant_id=lambda: b"fixture", find_scan_backend="native")
    find.dispatch("apply", scope, ctx)
    index = find._indexes[data]
    index.worker.join(5)
    assert index.phase == "idle" and index.info["count"] == 4
    def snapshot():
        with closing(find._connect(index.db)) as con:
            return [list(map(tuple, con.execute(sql))) for sql in
                    ("SELECT * FROM entries ORDER BY id", "SELECT value FROM settings")]
    original = snapshot()
    (a / "pending.txt").touch()
    save = find._save
    def replace_before_commit(con, info):
        save(con, info)
        b.rename(folder / "displaced-root")
        b.mkdir()
    with patch.object(find, "_save", side_effect=replace_before_commit):
        find.dispatch("refresh", {}, ctx)
        index.worker.join(5)
    assert index.phase == "error" and snapshot() == original
    ctx.pop("find_scan_backend")
    ctx["grant_id"] = lambda: None
    try:
        find.dispatch("refresh", {}, ctx)
    except PermissionError:
        pass
    else:
        raise AssertionError("Automatic scan started without the original grant")


def exercise(folder, args):
    import _winapi
    root = folder / ("Dépôt" if args.unicode_names else "library")
    data = root / ("Données" if args.unicode_names else "application-data")
    outside = folder / "outside"
    for sub in [data, outside, root / "project", root / ".private", root / "obj",
                root / "node_modules", root / "sub/bin/Debug", root / "AppData", root / "ſite-packages",
                root / "Mélange" / "日本語"]:
        sub.mkdir(parents=True, exist_ok=True)
        (sub / "sample.txt").write_bytes(b"fixture")
    hidden = root / "hidden.txt"
    hidden.touch()
    if not ctypes.windll.kernel32.SetFileAttributesW(str(hidden), 2):
        raise ctypes.WinError()
    _winapi.CreateJunction(str(outside), str(root / "junction"))
    stale = root / "old.txt"
    stale.touch()
    stable = root / "stable.txt"
    stable.touch()
    os.utime(stable, ns=(123456789987654300, 123456789987654300))
    for name in ("résumé.ÉTÉ", "Straße.txt", ".multi.dot.İ", "🗂.txt"):
        (root / "Mélange" / name).touch()
    for i in range(args.files):
        group_title = "写真" if args.unicode_names else "group"
        file_title = "Straße-写真" if args.unicode_names else "receipt"
        group = root / f"{group_title}-{i // args.per_directory:03}"
        if i % args.per_directory == 0:
            group.mkdir()
        (group / f"{file_title}-{i:05}.txt").touch()

    manifest = dict(version=1, root=str(root), data_dir=str(data), excluded_paths=[], excluded_dir_names=[])
    def rust(**changes):
        return native(args.binary, {**manifest, **changes})
    expected = python_rows(root, data)
    compare(comparable(rust()), expected)  # warm both walkers and fail early on a mismatch
    times = {"python_walk_ms": [], "rust_process_and_json_ms": []}
    for i in range(args.runs):
        scanners = [("python_walk_ms", lambda: python_rows(root, data)),
                    ("rust_process_and_json_ms", lambda: comparable(rust()))]
        for name, scan in scanners[::1 if i % 2 == 0 else -1]:
            start = time.perf_counter()
            rows = scan()
            times[name].append(1000 * (time.perf_counter() - start))
            compare(rows, expected)

    with patch.object(find, "_NATIVE_DLL", args.dll.resolve()):
        find._scanner.cache_clear()
        try:
            assert find._scanner() is not None, "Build the Find DLL before qualification"
            cold, refresh = full_scans(root, args, data)
            replaced_root(folder)
        finally:
            find._scanner.cache_clear()
    times.update(refresh)

    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript(find._SCHEMA)
        con.execute("CREATE TEMP TABLE incoming AS SELECT * FROM entries LIMIT 0")
        con.execute("CREATE UNIQUE INDEX temp.by_incoming_path ON incoming(path)")
        full = rust()
        assert full["replace"] == [str(root)] and full["inaccessible"] == 0
        publish(con, full)
        key = con.execute("SELECT id FROM entries WHERE path=?", (str(stable),)).fetchone()[0]
        (root / "project").rename(root / "moved")
        stale.unlink()
        stable.write_bytes(b"updated fixture")
        (root / "new.txt").touch()
        changed = ["project", "moved", "moved/sample.txt", "old.txt", "stable.txt", "new.txt"]
        delta = rust(changed=changed)
        assert {Path(p).name for p in delta["replace"]} == set(changed) - {"moved/sample.txt"}
        assert str(root / "moved/sample.txt") in delta["entries"] and str(stale) not in delta["entries"]
        publish(con, delta)
        updated = {p: (kind, size, mt) for p, kind, size, mt in con.execute("SELECT path,kind,size,mtime FROM entries")}
        compare(updated, python_rows(root, data))
        assert con.execute("SELECT id FROM entries WHERE path=?", (str(stable),)).fetchone() == (key,)
        where, arguments = find.compile_query("file: ext:txt stable", "name")
        assert con.execute(f"SELECT path FROM entries WHERE {where}", arguments).fetchall() == [(str(stable),)]
        publish(con, delta)
        assert con.execute("SELECT count(*) FROM entries").fetchone()[0] == len(updated)

    extra = rust(excluded_paths=[str(stable)], excluded_dir_names=["MOVED"])
    expected_extra = {p: r for p, r in updated.items() if Path(p) != stable and not Path(p).is_relative_to(root / "moved")}
    compare(comparable(extra), expected_extra)
    for bad in [{"root": str(root / "junction")}, {"root": str(data)}, {"root": str(root / "AppData")},
                {"changed": [r"..\outside"]}, {"changed": [r"junction\sample.txt"]}]:
        native(args.binary, {**manifest, **bad}, reject=True)
    return {"fixture_files_requested": args.files, "indexed_entries": len(expected), "runs": args.runs,
            "unicode_names": args.unicode_names, "per_directory": args.per_directory, "first_apply_ms": cold,
            "median_ms": {k: round(statistics.median(v), 2) for k, v in times.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--dll", type=Path, help="Defaults to capy_find.dll alongside the executable")
    parser.add_argument("--fixture-parent", required=True, help="Eligible local parent for a new temporary tree")
    parser.add_argument("--files", type=int, default=1024)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--unicode-names", action="store_true")
    parser.add_argument("--per-directory", type=int, default=160, choices=range(1, 1025), metavar="1..1024")
    args = parser.parse_args()
    if args.dll is None:
        args.dll = args.binary.with_name("capy_find.dll")
    if sys.platform != "win32" or not 0 <= args.files <= 20000 or not 1 <= args.runs <= 15:
        parser.error("requires Windows, 0–20000 files and 1–15 runs")
    parent = find._local_path(args.fixture_parent)
    # Import only fileindex's real policy. The extractor's app dependency never initializes the service or user state.
    with patch.dict(sys.modules, {"myrecall": SimpleNamespace(DATA=parent / "unused-fixture-data")}):
        find._policy()
        with find._safe_directory(parent, parent / "unused-fixture-data"):
            with tempfile.TemporaryDirectory(prefix="capy-rust-find-", dir=parent) as directory:
                result = exercise(Path(directory), args)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
