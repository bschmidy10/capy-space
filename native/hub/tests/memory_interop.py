"""Run the installed Rust hub against memory written by the existing Python app."""
import argparse
import base64
import contextlib
import http.client
import json
import os
import sqlite3
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app"))


def check(binary, directory):
    from unittest.mock import patch
    import capymem
    data = directory / "data"
    data.mkdir()
    bin_dir = directory / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "capy-hub.exe"
    shutil.copy2(binary, exe)
    token = secrets.token_urlsafe(32)
    (data / "token.txt").write_text(token, encoding="ascii")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    (directory / "config.json").write_text(json.dumps({"lock_with_hello": False, "web_port": port}), encoding="utf-8")
    with contextlib.closing(sqlite3.connect(data / "myrecall.db")) as db, db:
        db.execute("CREATE TABLE frames(ts REAL, emb BLOB)")
        db.executemany("INSERT INTO frames VALUES (?,?)", [(7.5,None), (8.5,b"fixture")])
    memory = data / "capy_memory.dat"
    notes = [{"id":str(i), "text":f"Fixture {i} • 🪐", "kind":"note", "source":"you", "created":1,
              "updated":2, "vec":[0,1], "uses":8} for i in range(3)]
    saved = {"profile":{"city":"Example"}, "items":notes}
    with patch.object(capymem, "PATH", memory), patch.object(capymem, "_cache", {}), \
         patch.object(capymem, "_dpapi", capymem._python_dpapi):
        capymem.save(saved)
        expected = capymem.public()
    assert memory.read_bytes() == base64.b64encode(base64.b64decode(memory.read_bytes(), validate=True))

    auth = {"X-MyRecall-Token":token, "X-MyRecall":"1"}
    def fetch(method, route, body=None, headers=None):
        wire = json.dumps(body).encode() if body is not None else None
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
        with contextlib.closing(conn):
            conn.request(method, route, wire, headers if headers is not None else auth)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.getheader("Content-Type", "").startswith("application/json"):
                return resp.status, json.loads(raw)
            return resp.status, None

    with subprocess.Popen([str(exe), "--installed"], cwd=directory, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as child:
        try:
            for _ in range(100):
                try:
                    if fetch("GET", "/api/native/status")[0] == 200:
                        break
                except ConnectionError:
                    pass
                assert child.poll() is None, "fixture hub failed to start"
                time.sleep(0.04)
            status, app = fetch("GET", "/api/status")
            assert status == 200 and app["lock"]["locked"] is False and app["capture_available"] is False
            assert (app["frames"],app["oldest"],app["newest"],app["pending_embeddings"]) == (2,7.5,8.5,1)
            assert fetch("GET", "/api/foreground")[1]["active"] is False
            assert fetch("GET", "/api/memory", headers={})[0] == 403
            assert fetch("GET", "/api/memory") == (200,expected)
            assert fetch("POST", "/api/hub/inject", {"text":"draft","link":True,"nav":"similar","path":"fixture"})[0] == 200
            status, inbox = fetch("GET", "/api/hub/inbox")
            assert status == 200 and len(inbox) == 1
            msg = inbox[0]
            assert msg["link"] is True and msg["voice"] is False and msg["text"] == "draft"
            assert msg["nav"] == "similar" and msg["path"] == "fixture"
            assert fetch("GET", "/api/hub/inbox") == (200, [])
            status, new = fetch("POST", "/api/memory/add", {"text":"  likes   Saturn...  "})
            assert status == 200 and new["ok"] and new["item"]["text"] == "Likes Saturn."
            assert fetch("POST", "/api/memory/add", {"text":"Likes Saturn."}) == (200,new)
            assert fetch("POST", "/api/memory/add", {"text":"my password is a fixture"}) == (200,{"ok":False, "item":None})
            stored=json.loads(capymem._python_dpapi(base64.b64decode(memory.read_bytes()),False))
            assert len(stored["items"])==4 and stored["items"][0]["vec"] == [0,1]
            with patch.object(capymem, "PATH", memory), patch.object(capymem,"_cache",{}):
                expected=capymem.public()
            assert fetch("GET","/api/memory") == (200,expected)
            before = memory.read_bytes()
            assert fetch("POST", "/api/memory/clear", {}, headers={"X-MyRecall-Token":token})[0] == 403
            assert fetch("POST", "/api/memory/clear", {"path":"outside"})[0] == 400
            assert memory.read_bytes() == before
            alias = data / "linked-fixture.dat"
            os.link(memory,alias)
            assert fetch("GET", "/api/memory")[0] == 503
            assert fetch("POST", "/api/memory/clear", {})[0] == 503
            assert alias.read_bytes() == before
            alias.unlink()
            assert fetch("GET", "/api/memory") == (200,expected)
            assert fetch("POST", "/api/memory/clear", {}) == (200,{"ok":True})
            cipher = base64.b64decode(memory.read_bytes(), validate=True)
            assert json.loads(capymem._python_dpapi(cipher, False)) == {"items":[],"profile":{}}
            assert not list(data.glob("capy-memory-*.tmp"))
            memory.write_bytes(b"damaged fixture")
            assert fetch("GET", "/api/memory")[0] == 503 and memory.read_bytes() == b"damaged fixture"
            memory.unlink()
            assert fetch("GET", "/api/memory") == (200, {"items":[],"profile":{}})
            assert fetch("POST", "/api/shutdown", {})[0] == 200
            assert child.wait(timeout=8) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=8)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    binary = parser.parse_args().binary.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="capy-installed-memory-") as directory:
        check(binary, Path(directory))
    print("Native memory matches Python DPAPI, private vectors stay local, damaged file preserved; shortcut inbox delivered once.")
