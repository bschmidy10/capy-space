"""Confirm a known residual in isolation and compare the entire provider body."""
import base64
from contextlib import ExitStack
import http.client
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from unittest.mock import patch

from PIL import Image, ImageChops
from run import OUT, TOKEN, MemoryWire, NumericServer, digest, http_request, loopback_only, save


def verify(tmp):
    os.environ.update(LOCALAPPDATA=str(tmp), MYRECALL_ROOT=str(tmp/"MyRecall"))
    import shieldpolicy
    shieldpolicy._STATE_PATH = tmp/"fixture-policy.json"
    shieldpolicy.install()
    sys.addaudithook(loopback_only)
    import myrecall as mr
    import capyshield

    records = []
    def connect_memory(conn):
        conn.sock = MemoryWire()
        records.append(conn.sock)

    fixture = json.loads((OUT/"benchmark.json").read_text(encoding="utf-8"))
    name = "screen-sideways"
    raw = (OUT/(name+"-input.png")).read_bytes()
    assert digest(raw) == fixture["images"][name]["source_sha256"]
    text = fixture["text"]["linebreak"]["input"]
    with ExitStack() as stack:
        stack.enter_context(patch.object(mr.LOCK, "locked", lambda cfg: False))
        stack.enter_context(patch.object(mr.LOCK, "required", lambda cfg: False))
        stack.enter_context(patch.object(mr, "db", lambda: sqlite3.connect(":memory:")))
        stack.enter_context(patch.object(capyshield, "getenv", lambda *args: "synthetic-only-key"))
        stack.enter_context(patch.object(http.client.HTTPSConnection, "connect", connect_memory))
        server = NumericServer(("127.0.0.1", 0), mr.make_handler({}, None, None, TOKEN, threading.Event()))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        def post(action, body, expected=200):
            status, result = http_request(server.server_port, "/api/utilities/shield/"+action, body)
            assert status == expected, (action, status, result.get("error"))
            return result

        assert shieldpolicy.status() == {"enabled": True, "healthy": True}
        editor = post("image-preview", raw)
        custom = dict(provider="openai", text=text, image=editor["png_b64"])
        protected = post("custom-preview", custom)
        assert protected["token"] is None and not protected["send_allowed"]
        post("confirm", {"token": protected["token"]}, 400)
        assert not records
        post("set-protection", {"enabled": False})
        approved = post("custom-preview", custom)
        assert approved["confirmable"] and approved["body"] == protected["body"] and not records
        assert post("confirm", {"token": approved["token"]})["text"] == "Synthetic receipt."
        post("confirm", {"token": approved["token"]}, 400)
        assert len(records) == 1
        headers, body = bytes(records[0].data).split(b"\r\n\r\n", 1)
        assert headers.startswith(b"POST /v1/chat/completions HTTP/1.1\r\n")
        assert body == approved["body"].encode("utf-8")
        parts = json.loads(body)["messages"][0]["content"]
        assert parts[1]["text"] == text
        png = base64.b64decode(parts[0]["image_url"]["url"].split(",", 1)[1], validate=True)
        source = Image.open(BytesIO(raw)).convert("RGB")
        captured = Image.open(BytesIO(png)).convert("RGB")
        assert source.size == captured.size and ImageChops.difference(source, captured).getbbox() is None
        assert digest(png) == fixture["images"][name]["preview_png_sha256"]
        post("set-protection", {"enabled": True})
        assert shieldpolicy.status() == {"enabled": True, "healthy": True}
    (OUT/"shield-off-residual.body.json").write_bytes(body)
    save("residual-approval.json", dict(case=name, text_case="linebreak", endpoint=approved["endpoint"],
         preview_equals_approved_bytes=True, shield_on_same_body=True, shield_on_token=None,
         captured_png_equals_source_rgb=True, all_private_text_preserved=True, replay_denied=True,
         provider_memory_requests=1, external_sends=0, bytes=len(body), sha256=digest(body)))
    print("Verified unchanged sensitive text and image at the in-memory egress boundary.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="capy-residual-") as name:
        verify(Path(name))
