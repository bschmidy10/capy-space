"""Capy Space AI upscaling - Real-ESRGAN on the Snapdragon NPU (Qualcomm AI Hub w8a8 models via onnxruntime-qnn).

  upscale.py photo.jpg                 -> photo_upscaled_4x.png next to the original (best quality)
  upscale.py photo.jpg --scale 2       -> 2x (4x result downsampled with Lanczos: sharper than a 2x model)
  upscale.py photo.jpg --fast          -> Real-ESRGAN-General-x4v3, ~15x faster, a little softer
Models take 128x128 tiles; images are processed in overlapping tiles and blended back together.
The first NPU load compiles the model (~1.5 min for "quality"); the compiled form is cached for later runs.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

import osenv

ROOT = osenv.data_root(Path(os.environ["LOCALAPPDATA"]) / "MyRecall")
MODELS = {
    "quality": ROOT / "models" / "real_esrgan_x4plus" / "real_esrgan_x4plus-onnx-w8a8" / "real_esrgan_x4plus_onnx" / "real_esrgan_x4plus.onnx",
    "fast": ROOT / "models" / "real_esrgan_general_x4v3" / "real_esrgan_general_x4v3-onnx-w8a8" / "real_esrgan_general_x4v3_onnx" / "real_esrgan_general_x4v3.onnx",
}
CACHE = ROOT / "models" / "npu-cache"
TILE, PAD, SCALE = 128, 12, 4
MAX_OUT_PIXELS = 120_000_000  # ~11k x 11k output

_lock = threading.Lock()
_sessions: dict[str, object] = {}

def available_modes():
    return [mode for mode, path in MODELS.items() if path.is_file()]


def _session(mode: str):
    import npudevice
    import onnxruntime as ort
    ort.set_default_logger_severity(3)  # errors only; the QNN EP is chatty about optional features
    with _lock:
        if mode in _sessions:
            return _sessions[mode]
        src = MODELS[mode]
        if not src.is_file():
            raise ValueError("That upscaling model is missing. Open Media setup to check the required models.")
        npu = npudevice.devices(ort)
        if npu:
            CACHE.mkdir(parents=True, exist_ok=True)
            ctx = CACHE / f"{src.stem}_ctx.onnx"
            so = ort.SessionOptions()
            so.add_provider_for_devices(npu, {"htp_performance_mode": "burst"})
            if ctx.exists():  # precompiled NPU graph: loads in seconds
                sess = ort.InferenceSession(str(ctx), sess_options=so)
            else:
                so.add_session_config_entry("ep.context_enable", "1")
                so.add_session_config_entry("ep.context_file_path", str(ctx))
                so.add_session_config_entry("ep.context_embed_mode", "1")
                sess = ort.InferenceSession(str(src), sess_options=so)
            device = "NPU"
        else:
            sess = ort.InferenceSession(str(src), providers=["CPUExecutionProvider"])
            device = "CPU"
        _sessions[mode] = (sess, device)
        return _sessions[mode]


def upscale(img: Image.Image, scale: int = 4, mode: str = "quality", progress=None) -> tuple[Image.Image, dict]:
    w, h = img.size
    if scale not in (2, 4) or mode not in MODELS or not w or not h:
        raise ValueError("Choose a nonempty image, a 2× or 4× scale, and a supported upscaler.")
    if h * w * SCALE * SCALE > MAX_OUT_PIXELS:
        raise ValueError(f"Image too large to upscale 4x ({w}x{h}); max output is ~{MAX_OUT_PIXELS // 1_000_000} MP.")
    try:
        img.load()
    except OSError as exc:
        raise ValueError("This image is incomplete or damaged. Choose another copy.") from exc
    if img.getexif().get(274) in range(2, 9):
        img = ImageOps.exif_transpose(img)
        w, h = img.size
    sess, device = _session(mode)
    name = sess.get_inputs()[0].name
    alpha = img.convert("RGBA").getchannel("A") if "transparency" in img.info or "A" in img.getbands() else None
    rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
    step = TILE - 2 * PAD
    out = np.empty((h * SCALE, w * SCALE, 3), dtype=np.uint8)
    ys, xs = range(0, h, step), range(0, w, step)
    def reflect(start, length):
        # Mirror outside the image, including single-pixel and very narrow images.
        period = max(1, 2 * (length - 1))
        pos = np.arange(start - PAD, start - PAD + TILE) % period
        return np.minimum(pos, period - pos)
    total, done, t0 = len(ys) * len(xs), 0, time.time()
    s0 = PAD * SCALE
    for y in ys:
        ry = reflect(y, h)
        for x in xs:
            tile = rgb[np.ix_(ry, reflect(x, w))].transpose(2, 0, 1)[None]
            res = sess.run(None, {name: np.ascontiguousarray(tile)})[0][0].transpose(1, 2, 0)
            # keep the centre of each tile (edges of a tile lack context and would show seams)
            height, width = min(step, h - y) * SCALE, min(step, w - x) * SCALE
            out[y * SCALE:y * SCALE + height, x * SCALE:x * SCALE + width] = res[s0:s0 + height, s0:s0 + width]
            done += 1
            if progress and (done % 8 == 0 or done == total):
                progress(done / total)
    result = Image.fromarray(out)
    if alpha is not None:
        result.putalpha(alpha.resize(result.size, Image.BICUBIC))
    if scale != SCALE:
        result = result.resize((w * scale, h * scale), Image.LANCZOS)
    info = {"device": device, "mode": mode, "tiles": total, "seconds": round(time.time() - t0, 2),
            "in": [w, h], "out": list(result.size)}
    return result, info


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    scale = 2 if "--scale" in sys.argv and sys.argv[sys.argv.index("--scale") + 1] == "2" else 4
    mode = "fast" if "--fast" in sys.argv else "quality"
    if "--warmup" in sys.argv:
        for m in ("fast", "quality"):
            t = time.time()
            _, dev = _session(m)
            print(f"{m}: ready on {dev} in {time.time() - t:.1f}s")
        return
    for a in args:
        if a in ("2", "4"):
            continue
        p = Path(a)
        with Image.open(p) as im:
            im.load()
            out, info = upscale(im, scale, mode, progress=lambda f: print(f"\r{p.name}: {f:.0%}", end="", flush=True))
        dest = p.with_name(f"{p.stem}_upscaled_{scale}x.png")
        out.save(dest)
        print(f"\n{p.name} {info['in'][0]}x{info['in'][1]} -> {dest.name} {info['out'][0]}x{info['out'][1]} "
              f"in {info['seconds']}s on the {info['device']} ({info['tiles']} tiles, {mode})")
        if "--reveal" in sys.argv:
            import subprocess
            __import__("capyplatform").reveal(dest)


if __name__ == "__main__":
    main()
