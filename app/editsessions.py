"""Photo editor sessions (select, erase, remove or blur the background, restyle, upscale, undo) and one-off upscales.

Moved out of myrecall.py. The web routes live in myrecall.make_handler; `describe` is how a restyle describes the
current photo (myrecall passes its local vision model).
"""
from __future__ import annotations

import io
import json
import logging
import os
import secrets
import threading
import time

from PIL import Image, ImageChops, ImageOps

log = logging.getLogger("myrecall")


_upscaled: dict[str, bytes] = {}
_upscale_lock = threading.Lock()


def do_upscale(raw: bytes, scale: int, mode: str) -> dict:
    import upscale as up  # loads onnxruntime-qnn only when first used
    try:
        source = Image.open(io.BytesIO(raw))
    except OSError as exc:
        raise ValueError("Choose a readable image to upscale.") from exc
    with source, _upscale_lock:
        out, info = up.upscale(source, scale=scale, mode=mode)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=False, compress_level=3)
    rid = secrets.token_hex(8)
    while len(_upscaled) >= 6:
        _upscaled.pop(next(iter(_upscaled)))
    _upscaled[rid] = buf.getvalue()
    return {"id": rid, **info, "bytes": len(_upscaled[rid])}


# --------------------------------------------------------------------------- photo editor sessions


class EditSession:
    MAX_SIDE = 4096

    def __init__(self, img: Image.Image, name: str):
        if img.getexif().get(274) in range(2, 9):
            img = ImageOps.exif_transpose(img)
        transparent = "A" in img.getbands() or "transparency" in img.info
        img = img.convert("RGBA" if transparent else "RGB")
        if max(img.size) > self.MAX_SIDE:
            img.thumbnail((self.MAX_SIDE, self.MAX_SIDE), Image.LANCZOS)
        self.original = img
        self.history = [img]
        self.history_labels = ["Original"]
        self.version = 1
        self.upscale_progress = None
        self.lock = threading.Lock()
        self.name = name
        self.touched = time.time()

    @property
    def current(self) -> Image.Image:
        return self.history[-1]

    def push(self, img: Image.Image, label="Edit"):
        self.history = (self.history + [img])[-12:]
        self.history_labels = (self.history_labels + [label])[-12:]
        self.version += 1

    def state(self):
        return {"version": self.version, "can_undo": len(self.history) > 1,
                "w": self.current.width, "h": self.current.height, "history": list(self.history_labels)}


EDITS: dict[str, EditSession] = {}
_edit_sessions_lock = threading.Lock()
_edit_lock = threading.Lock()


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=3)
    return buf.getvalue()


def edit_action(sid: str, action: str, body: bytes, qs: dict, describe) -> dict:
    import base64
    import photoedit as pe
    s = EDITS.get(sid)
    if not s:
        raise ValueError("This edit session expired - load the image again.")
    s.touched = time.time()
    t0 = time.time()

    def check_version():
        if EDITS.get(sid) is not s:
            raise ValueError("This edit session expired - load the image again.")
        if "version" in qs and qs["version"] != [str(s.version)]:
            raise ValueError("The photo has changed since this edit was requested.")

    if action == "restyle":  # long GPU job: keep the same snapshot for description and generation
        with s.lock:
            check_version()
            cur = s.current
        import imagegen
        p = json.loads(body or b"{}")
        desc = ""
        try:
            desc = describe(cur, "In one sentence, describe the main subjects and setting of "
                            "this image for an artist (no style words).", 60)
        except Exception as e:
            log.warning("restyle description failed: %s", e)
        job = imagegen.start_restyle(cur, str(p.get("style", "watercolor")), float(p.get("strength", 0.6)),
                                     desc, bool(p.get("quick")))
        return {"job": job["id"], "description": desc}
    # History changes use this session's lock alone, even while another photo is running inference.
    from contextlib import nullcontext
    model_lock = nullcontext() if action in ("undo", "reset", "restore") else _edit_lock
    with s.lock, model_lock:
        check_version()
        cur = s.current
        if action == "select":
            p = json.loads(body or b"{}")
            mask, score = pe.select_object(cur.convert("RGB"), [(float(p["x"]), float(p["y"]))])
            return {"mask": "data:image/png;base64," + base64.b64encode(_png(mask)).decode(), "score": round(score, 2),
                    "seconds": round(time.time() - t0, 2)}
        if action == "upscale":
            import upscale
            if "version" not in qs:
                raise ValueError("Choose the current photo before upscaling.")
            scale = int(qs.get("scale", ["4"])[0])
            mode = qs.get("mode", ["quality"])[0]

            def progress(fraction):
                s.upscale_progress = (s.version, fraction)

            with _upscale_lock:
                progress(0)
                try:
                    out, info = upscale.upscale(cur, scale=scale, mode=mode, progress=progress)
                    s.push(out, "Upscale")
                finally:
                    s.upscale_progress = None
        elif action == "adopt":
            import imagegen
            name = os.path.basename(json.loads(body or b"{}").get("name", ""))
            path = imagegen.OUT_DIR / name
            if not path.is_file():
                raise ValueError("result not found")
            with Image.open(path) as im:
                s.push(im.convert("RGB").resize(cur.size, Image.LANCZOS), "Restyle")
        elif action == "erase":
            mask = Image.open(io.BytesIO(body)).convert("L")
            out = pe.erase(cur.convert("RGB"), mask)
            if cur.mode == "RGBA":
                out.putalpha(cur.getchannel("A"))
            s.push(out, "Erase selection")
        elif action == "removebg":
            out = pe.remove_background(cur.convert("RGB"))
            if cur.mode == "RGBA":
                out.putalpha(ImageChops.multiply(out.getchannel("A"), cur.getchannel("A")))
            s.push(out, "Remove background")
        elif action == "blur":
            amount = float(qs.get("amount", ["0.6"])[0])
            out = pe.blur_background(cur.convert("RGB"), max(0.0, min(1.0, amount)))
            if cur.mode == "RGBA":
                out.putalpha(cur.getchannel("A"))
            s.push(out, "Blur background")
        elif action == "undo":
            if len(s.history) > 1:
                s.history.pop()
                s.history_labels.pop()
                s.version += 1
        elif action == "restore":
            index = json.loads(body or b"{}").get("index")
            if type(index) is not int or not 0 <= index < len(s.history):
                raise ValueError("Choose an available edit.")
            s.push(s.history[index], "Restore " + s.history_labels[index][:48])
        elif action == "reset":
            s.history = [s.original]
            s.history_labels = ["Original"]
            s.version += 1
        else:
            raise ValueError("unknown action")
        return {"ok": True, **s.state(), "transparent": s.current.mode == "RGBA",
                "seconds": round(time.time() - t0, 2), **({"device": info["device"]} if action == "upscale" else {})}
