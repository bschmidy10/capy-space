"""Capy Space AI photo editing on the Snapdragon NPU (Qualcomm AI Hub models via onnxruntime-qnn).

  erase(img, mask)              Generative Erase - LaMa-Dilated fills the masked area (float model, fp16 on HTP)
  remove_background(img)        U2Net salient-object mask -> transparent PNG
  blur_background(img, amount)  Depth-Anything-V2 depth map -> depth-aware lens blur (subject stays sharp)
  select_object(img, x, y)      Segment-Anything-2 click-to-select -> mask (feeds erase or cut-out)
Compiled NPU graphs are cached in models\\npu-cache so later loads take ~1 s.
"""
from __future__ import annotations

import os
import threading
from importlib.util import find_spec
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

import osenv

ROOT = osenv.data_root(Path(os.environ["LOCALAPPDATA"]) / "MyRecall")
EDIT = ROOT / "models" / "edit"
CACHE = ROOT / "models" / "npu-cache"
MODELS = {
    "lama": EDIT / "LaMa-Dilated",
    "u2net": EDIT / "U2Net-Segmentation",
    "depth": EDIT / "Depth-Anything-V2",
    "sam_enc": EDIT / "Segment-Anything-Model-2",
    "sam_dec": EDIT / "Segment-Anything-Model-2",
}
_lock = threading.Lock()
_sess: dict[str, object] = {}


def _onnx_path(key: str) -> Path:
    name = {"sam_enc": "encoder.onnx", "sam_dec": "decoder.onnx"}.get(key)
    files = [f for f in MODELS[key].rglob(name or "*.onnx") if not f.name.endswith("_ctx.onnx")] \
        if MODELS[key].is_dir() else []
    if not files:
        if key == "u2net" and osenv.IS_MAC:
            raise ValueError("Choose Download photo editing in Media setup… from the Capy Space menu.")
        raise ValueError("Photo editing isn't installed on this computer (its models are missing).")
    return files[0]


def available_actions() -> list[str]:
    if find_spec("onnxruntime") is None:
        return []
    actions = []
    for action, models in (("erase", ("lama",)), ("select", ("sam_enc", "sam_dec")),
                           ("removebg", ("u2net",)), ("blur", ("depth",))):
        try:
            for model in models:
                _onnx_path(model)
        except (ValueError, OSError):
            continue
        actions.append(action)
    return actions


def _session(key: str):
    import onnxruntime as ort
    import npudevice
    with _lock:
        if key in _sess:
            return _sess[key]
        ort.set_default_logger_severity(3)
        npu = npudevice.devices(ort)
        src = _onnx_path(key)
        if npu:
            CACHE.mkdir(parents=True, exist_ok=True)
            ctx = CACHE / f"{key}_{src.stem}_ctx.onnx"
            so = ort.SessionOptions()
            so.add_provider_for_devices(npu, {"htp_performance_mode": "burst", "enable_htp_fp16_precision": "1"})
            if ctx.exists():
                s = ort.InferenceSession(str(ctx), sess_options=so)
            else:
                so.add_session_config_entry("ep.context_enable", "1")
                so.add_session_config_entry("ep.context_file_path", str(ctx))
                so.add_session_config_entry("ep.context_embed_mode", "1")
                s = ort.InferenceSession(str(src), sess_options=so)
        else:
            s = ort.InferenceSession(str(src), providers=["CPUExecutionProvider"])
        _sess[key] = s
        return s


def _q(x, scale, zp=0, dtype=np.uint8):
    hi = np.iinfo(dtype).max
    return np.clip(np.rint(x / scale + zp), 0, hi).astype(dtype)


def _dq(x, scale, zp=0):
    return (x.astype(np.float32) - zp) * scale


def _chw(img: Image.Image, size) -> np.ndarray:
    a = np.asarray(img.convert("RGB").resize(size, Image.BICUBIC), dtype=np.float32) / 255.0
    return a.transpose(2, 0, 1)[None]


# --------------------------------------------------------------------------- segmentation / depth


def subject_mask(img: Image.Image) -> Image.Image:
    """U2Net salient-object probability, as an 'L' mask at the image size."""
    s = _session("u2net")
    out = s.run(None, {"image": _q(_chw(img, (320, 320)), 0.003928265068680048)})[0]
    m = _dq(out[0, 0], 0.00390625)
    m = (m - m.min()) / max(1e-6, m.max() - m.min())
    return Image.fromarray((m * 255).astype(np.uint8)).resize(img.size, Image.BICUBIC)


def remove_background(img: Image.Image) -> Image.Image:
    mask = subject_mask(img)
    # tighten the soft edge a little: values below ~25% become transparent
    a = np.asarray(mask, dtype=np.float32) / 255.0
    a = np.clip((a - 0.25) / 0.6, 0, 1)
    out = img.convert("RGBA")
    out.putalpha(Image.fromarray((a * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8)))
    return out


def depth_map(img: Image.Image) -> np.ndarray:
    """Relative inverse depth (bigger = closer), normalised to 0..1, at the image size."""
    s = _session("depth")
    out = s.run(None, {"image": _q(_chw(img, (518, 518)), 2.101432801282499e-05, 9979, np.uint16)})[0]
    d = _dq(out[0, 0], 0.000200810085516423)
    d = (d - d.min()) / max(1e-6, d.max() - d.min())
    return np.asarray(Image.fromarray((d * 255).astype(np.uint8)).resize(img.size, Image.BICUBIC), dtype=np.float32) / 255.0


def blur_background(img: Image.Image, amount: float = 0.6) -> Image.Image:
    """Depth-aware lens blur: the subject (U2Net) stays sharp, blur grows with distance (Depth-Anything)."""
    rgb = img.convert("RGB")
    d = depth_map(rgb)
    subj = np.asarray(subject_mask(rgb), dtype=np.float32) / 255.0
    focus = float(np.percentile(d[subj > 0.5], 50)) if (subj > 0.5).any() else float(d.max())
    dist = np.clip(np.abs(focus - d) / max(0.15, focus), 0, 1)          # 0 at the focus plane, 1 far away
    dist = np.minimum(dist, 1 - np.clip(subj * 1.4, 0, 1))              # never blur the subject itself
    radius = max(2.0, min(rgb.size) * 0.018 * (0.4 + amount))
    levels = [rgb] + [rgb.filter(ImageFilter.GaussianBlur(radius * f)) for f in (0.35, 0.7, 1.0)]
    stack = np.stack([np.asarray(l, dtype=np.float32) for l in levels])  # 4 x H x W x 3
    pos = dist * (len(levels) - 1)
    lo = np.floor(pos).astype(int)
    hi = np.minimum(lo + 1, len(levels) - 1)
    t = (pos - lo)[..., None]
    h, w = dist.shape
    yy, xx = np.mgrid[0:h, 0:w]
    out = stack[lo, yy, xx] * (1 - t) + stack[hi, yy, xx] * t
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


# --------------------------------------------------------------------------- generative erase (LaMa)


def erase(img: Image.Image, mask: Image.Image, progress=None, refine: bool = False) -> Image.Image:
    # refine=True (Real-ESRGAN on the fill) was tested: it sharpens textured fills but turns smooth areas such as
    # sky into visible blobs, so it stays off by default.
    """Fill the white area of `mask`. LaMa works at 512x512, so we inpaint a padded crop around the mask
    and paste back only the masked pixels - the rest of the photo keeps its full resolution."""
    s = _session("lama")
    rgb = img.convert("RGB")
    m = np.asarray(mask.convert("L").resize(rgb.size), dtype=np.uint8) > 127
    if not m.any():
        return rgb
    # grow the mask slightly so object edges and shadows go too
    m_img = Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(9))
    m = np.asarray(m_img) > 127
    ys, xs = np.where(m)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    side = int(max(y1 - y0, x1 - x0) * 2.2) + 32  # context around the hole
    side = max(side, 256)
    cy, cx = (y0 + y1) // 2, (x0 + x1) // 2
    W, H = rgb.size
    side = min(side, max(W, H))
    bx0 = int(np.clip(cx - side // 2, 0, max(0, W - side)))
    by0 = int(np.clip(cy - side // 2, 0, max(0, H - side)))
    box = (bx0, by0, min(W, bx0 + side), min(H, by0 + side))
    crop, mcrop = rgb.crop(box), m_img.crop(box)
    x = _chw(crop, (512, 512))
    mk = (np.asarray(mcrop.resize((512, 512), Image.NEAREST), dtype=np.float32) / 255.0 > 0.5).astype(np.float32)[None, None]
    out = s.run(None, {"image": (x * (1 - mk)).astype(np.float32), "mask": mk})[0][0]
    filled = Image.fromarray(np.clip(out.transpose(1, 2, 0) * 255, 0, 255).astype(np.uint8))
    if refine and max(crop.size) > 600:
        # LaMa paints at 512px; for big holes, enlarge its fill with Real-ESRGAN (NPU, ~0.1 s) instead of a plain
        # resize so the patch keeps texture instead of looking soft next to the full-resolution photo
        try:
            import upscale
            filled, _ = upscale.upscale(filled, scale=4, mode="fast")
        except Exception:
            pass
    filled = filled.resize(crop.size, Image.LANCZOS)
    soft = mcrop.filter(ImageFilter.GaussianBlur(2))  # feather the seam
    result = rgb.copy()
    result.paste(Image.composite(filled, crop, soft), box[:2])
    return result


# --------------------------------------------------------------------------- click to select (SAM 2)


def select_object(img: Image.Image, points: list[tuple[float, float]]) -> tuple[Image.Image, float]:
    """Mask of the object under 1-2 clicked pixels. Returns (L mask at image size, confidence 0..1).

    SAM 2 conventions (verified empirically against this quantized export): the image is resized straight to
    1024x1024 (no padding), click coordinates are normalised by the ORIGINAL width/height, and the quantized
    label value 255 means "include this point". A single click is sent twice to fill the 2-point input."""
    enc, dec = _session("sam_enc"), _session("sam_dec")
    W, H = img.size
    pts = [(float(x), float(y)) for x, y in points][:2] or [(W / 2, H / 2)]
    if len(pts) == 1:
        pts = pts * 2
    image = _q(_chw(img, (1024, 1024)), 0.0039278301410377026)
    coords = np.array([[[x / W, y / H] for x, y in pts]], dtype=np.float32)
    feeds = {"image": image, "unnorm_coords": _q(coords, 0.003761707106605172),
             "labels": np.array([[255, 255]], dtype=np.uint8)}
    outs = dict(zip([o.name for o in enc.get_outputs()], enc.run(None, feeds)))
    # requantise encoder outputs to the decoder's input scales
    enc_q = {"image_embeddings": (0.01555386558175087, 127), "high_res_features1": (0.006028203293681145, 153),
             "high_res_features2": (0.009150342084467411, 127), "sparse_embedding": (0.009721294045448303, 126)}
    dec_q = {i.name: None for i in dec.get_inputs()}
    dec_scales = {"image_embeddings": (0.015590406022965908, 127), "high_res_features1": (0.00604527723044157, 153),
                  "high_res_features2": (0.009155631996691227, 127), "sparse_embedding": (0.008828836493194103, 125)}
    for k in dec_q:
        v = _dq(outs[k], *enc_q[k])
        dec_q[k] = _q(v, *dec_scales[k])
    masks, scores = dec.run(None, dec_q)
    logits = _dq(masks[0, 0], 0.4182583689689636, 178)
    score = float(_dq(scores, 0.00390625).ravel()[0])
    prob = 1 / (1 + np.exp(-logits))  # 256x256 covering the whole (stretched) image
    m = Image.fromarray((prob * 255).astype(np.uint8)).resize((W, H), Image.BILINEAR).point(lambda v: 255 if v > 127 else 0)
    return m, score
