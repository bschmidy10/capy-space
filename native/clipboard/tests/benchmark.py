"""Time production clipstore writes against synthetic WAL/FTS databases. Prints aggregate JSON."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import platform
import random
import sqlite3
import statistics
import sys
import tempfile
from time import perf_counter_ns
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app"))
import clipstore
import nativeclipboard
from PIL import Image, PngImagePlugin


def workload(folder, images, encrypt):
    samples = defaultdict(list)
    def timed(name, fn):
        start = perf_counter_ns()
        value = fn()
        samples[name].append((perf_counter_ns() - start) / 1000)
        return value
    with closing(sqlite3.connect(folder / "fixture.db")) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        clipstore.initialize(c)
        seed = [("Paper", f"Example {i}") for i in range(256)]
        with c:
            c.executemany("INSERT INTO clips(ts,app,text,kind,digest,lookup) VALUES(0,?,?,'text',?,?)",
                          ((app,t,clipstore._python_digest("text",t),clipstore._lookup(app,t)) for app,t in seed))
        def copy(kind, label, raw, stamp):
            return clipstore.record(c,kind,label,raw,stamp,"Paper",None,encrypt)
        # Warm statement caches before timing.
        dup = copy("text","Common sample",None,1)
        for i in range(60):
            timed("insert_text",lambda: copy("text",f"Sample {i}",None,2+i))
            assert timed("duplicate_text",lambda: copy("text","Common sample",None,2+i)) == dup
        for i, raw in enumerate(images):
            cid = timed("insert_png_dpapi",lambda: copy("image","Sample pixels",raw,100+i))
            assert timed("duplicate_png",lambda: copy("image","Sample pixels",raw,100+i)) == cid
        with patch.object(clipstore,"MAX_UNPINNED",200):
            timed("over_budget_insert",lambda: copy("text","Prune sample",None,500))
        assert c.execute("SELECT count(*) FROM clips").fetchone()[0] == 200
        assert timed("expire_all",lambda: clipstore.expire(c,501)) == 200
    return samples


def main():
    img = Image.frombytes("RGB", (512,512), random.Random(82).randbytes(512*512*3))
    images = []
    for i in range(6):
        meta = PngImagePlugin.PngInfo()
        meta.add_text("sample",str(i))
        buf = BytesIO()
        img.save(buf,"PNG",pnginfo=meta)
        images.append(buf.getvalue())
    paths = {"candidate": ROOT / "native/target/release/capy_clipboard.dll", "staged": nativeclipboard._DLL}
    assert paths["candidate"].is_file()
    totals = {name:defaultdict(list) for name in paths}
    with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, MYRECALL_ROOT=root):
        import myrecall
        for i in range(6):
            for name in (["candidate","staged"] if i % 2 == 0 else ["staged","candidate"]):
                with tempfile.TemporaryDirectory(dir=root) as folder, patch.object(nativeclipboard,"_DLL",paths[name]):
                    batch = workload(Path(folder), images, myrecall.encrypt)
                    for op, times in batch.items():
                        totals[name][op].extend(times)
    result = {"utc":datetime.now(timezone.utc).isoformat(timespec="seconds"),"architecture":platform.machine(),
              "python":platform.python_version(),"python_sqlite":sqlite3.sqlite_version,
              "workload":"six alternating passes, disposable WAL/NORMAL FTS5, 256 seeded unpinned rows, six generated RGB PNGs per pass, current-user history DPAPI",
              "png_bytes":len(images[0]),"unit":"microseconds","profiles":{}}
    for name, path in paths.items():
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        result["profiles"][name] = {"dll_sha256":digest, "backend":"Rust DLL" if digest else "Python fallback",
            "operations":{op:{"n":len(t),"median":round(statistics.median(t),1),
                              "p95":round(sorted(t)[math.ceil(.95*len(t))-1],1)} for op,t in totals[name].items()}}
    print(json.dumps(result,indent=2))


if __name__ == "__main__":
    main()
