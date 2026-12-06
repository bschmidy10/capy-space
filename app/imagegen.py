"""Capy Space Image Creator - text-to-image on this PC.

Two engines:
  * "fast": Stable Diffusion 1.5 on the NPU (Qualcomm AI Hub w8a16 build), 512x512 in ~5 s
  * "best": Z-Image Turbo via stable-diffusion.cpp on Apple Metal, Adreno OpenCL, or CPU
Jobs run in the background; images are saved to Pictures\\MyRecall Creations with the prompt in PNG metadata.
"""
from __future__ import annotations

import io
import json
import os
import re
import secrets
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from PIL import Image, PngImagePlugin
import osenv
import power

ROOT = osenv.data_root(Path(os.environ["LOCALAPPDATA"]) / "MyRecall")
OUT_DIR = Path(os.environ["USERPROFILE"]) / "Pictures" / "MyRecall Creations"
SD_CLI_GPU = ROOT / "bin" / "sd-cli-gpu.exe"
SD_CLI_METAL = osenv.bin_dir(ROOT) / "diffusion" / "sd-cli"
ZDIR = ROOT / "models" / "z-image"
ZFILES = {"diffusion": ZDIR / "z_image_turbo-Q4_0.gguf", "llm": ZDIR / "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
          "vae": ZDIR / "ae.safetensors"}
ZFILES_LIGHT = {**ZFILES, "diffusion": ZDIR / "z_image_turbo-Q2_K.gguf",
                "llm": ZDIR / "Qwen3-4B-Instruct-2507-Q2_K.gguf"}

STYLES = {
    "none": "",
    "photo": ", professional photograph, natural lighting, sharp focus, high detail",
    "cinematic": ", cinematic film still, dramatic lighting, shallow depth of field, 35mm",
    "oil": ", oil painting, visible brush strokes, rich colors, fine art",
    "watercolor": ", watercolor painting, soft washes, paper texture",
    "anime": ", anime style illustration, clean line art, vibrant colors",
    "3d": ", 3D render, octane render, soft studio lighting, highly detailed",
    "pixel": ", pixel art, 16-bit retro game style",
    "sketch": ", pencil sketch, detailed linework, graphite on paper",
}
SD_NEGATIVE = "blurry, low quality, deformed, disfigured, extra limbs, bad anatomy, watermark, text, jpeg artifacts"

JOBS: dict[str, dict] = {}
_zlock = threading.Lock()
_jobs_lock = threading.Lock()
_generation_slot = threading.Lock()
_ACTIVE = ("queued", "running")


def _renderer():
    if osenv.IS_MAC:
        return SD_CLI_METAL, "Metal"
    if osenv.IS_WINDOWS and SD_CLI_GPU.is_file():
        return SD_CLI_GPU, "Adreno GPU"
    return osenv.bin_dir(ROOT) / ("sd-cli" + osenv.EXE), "CPU"


def engines() -> dict:
    cli, _ = _renderer()
    executable = cli.is_file() and os.access(cli, os.X_OK)
    return {"fast": osenv.IS_WINDOWS and (ROOT / "models" / "sd15").is_dir(),
            "best": executable and all(p.is_file() for p in ZFILES.values()),
            "light": osenv.IS_MAC and executable and all(p.is_file() for p in ZFILES_LIGHT.values())}


def capabilities() -> dict:
    cli, device = _renderer()
    available = engines()
    setup = ""
    if osenv.IS_MAC and not (available["best"] or available.get("light")):
        setup = ("Choose Download image models in Media setup… from the Capy Space menu." if cli.is_file() and os.access(cli, os.X_OK)
                 else "This build needs Capy Space’s Metal image renderer to create or restyle images.")
    return {"engines": available, "styles": list(STYLES), "fast_supported": osenv.IS_WINDOWS,
            "best_device": device, "setup": setup}


def _save(img: Image.Image, prompt: str, info: dict) -> str:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", prompt.lower()).strip("-")[:48] or "image"
    name = f"{datetime.now():%Y%m%d-%H%M%S}-{slug}-{info['seed']}-{secrets.token_hex(4)}.png"
    meta = PngImagePlugin.PngInfo()
    meta.add_text("parameters", json.dumps({"prompt": prompt, **info}))
    meta.add_text("Description", prompt)
    temporary = (OUT_DIR / name).with_suffix(".partial")
    try:
        img.save(temporary, format="PNG", pnginfo=meta)
        temporary.rename(OUT_DIR / name)
    finally:
        temporary.unlink(missing_ok=True)
    return name


def _check_cancelled(job):
    if job.get("cancelled"):
        raise InterruptedError("Image creation cancelled.")


def _publish(job, img, info):
    with _jobs_lock:
        _check_cancelled(job)
        job["images"].append({"name": _save(img, job["prompt"], info), **info})


def _run_fast(job):
    import sd15
    job["phase"] = "loading model" if sd15.SD15._instance is None else "generating"
    sd = sd15.SD15.get()
    job["phase"] = "generating"
    for k in range(job["count"]):
        seed = job["seed"] + k if job["seed"] >= 0 else -1
        _check_cancelled(job)
        def progress(fraction):
            _check_cancelled(job)
            job["progress"] = (k + fraction) / job["count"]
        img, info = sd.generate(job["full_prompt"], job["negative"] or SD_NEGATIVE, job["steps"], job["guidance"], seed,
                                progress=progress)
        _publish(job, img, info)


def _render_image(command, job, index):
    with _jobs_lock:
        _check_cancelled(job)
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   encoding="utf-8", errors="replace", creationflags=0x08000000 | 0x00004000)
        job["proc"] = process
    tail = []
    try:
        for line in process.stdout:
            tail = (tail + [line.strip()])[-15:]
            match = re.search(r"\|\s*(\d+)/(\d+)\s*-", line)
            if match and int(match.group(2)) == job["steps"]:
                done, total = int(match.group(1)), int(match.group(2))
                job["phase"] = f"step {done} of {total}"
                job["progress"] = (index + 0.92 * done / total) / job["count"]
            elif "sampling completed" in line:
                job["phase"] = "decoding the image"
        return process.wait(), tail
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
        with _jobs_lock:
            job.pop("proc", None)


def _run_best(job):
    cli, device = _renderer()
    models = ZFILES_LIGHT if job["engine"] == "light" else ZFILES
    with _zlock:  # one diffusion job at a time
        for k in range(job["count"]):
            seed = (job["seed"] + k) if job["seed"] >= 0 else secrets.randbelow(2**31 - 1)
            tmp = ROOT / "data" / f"zimg-{job['id']}-{k}.png"
            size = job["size"]
            w, h = job.get("width", size), job.get("height", size)
            cmd = [str(cli), "--diffusion-model", str(models["diffusion"]), "--llm", str(models["llm"]),
                   "--vae", str(models["vae"]), "-p", job["full_prompt"], "--cfg-scale", "1.0",
                   "--steps", str(job["steps"]), "-H", str(h), "-W", str(w), "--seed", str(seed),
                   "-o", str(tmp), "--threads", str(job.get("threads", 10))]
            if job.get("init"):  # restyle: start from the user's photo instead of noise
                cmd += ["-i", str(job["init"]), "--strength", f"{job['strength']:.2f}"]
            options = []
            if device == "Adreno GPU":
                options = ["--backend", "vae=cpu"]
            elif device == "CPU (fallback)":
                options = ["--backend", "cpu", "--vae-tiling"]
            elif device == "Metal":
                options = ["--vae-tiling"]
                if job["engine"] == "light":
                    options += ["--params-backend", "disk"]
            t0 = time.time()
            try:
                job["phase"] = "retrying on CPU" if device == "CPU (fallback)" else "loading model"
                exit_code, tail = _render_image(cmd + options, job, k)
                _check_cancelled(job)
                first_failure = ""
                metal_initialization_failed = exit_code == 1 and any(
                    "failed to initialize backend 'MTL'" in line or "ggml_metal_init: error:" in line
                    for line in tail
                )
                if device == "Metal" and (exit_code in (-11, -6, -9) or metal_initialization_failed):
                    first_failure = f"Metal renderer stopped (status {exit_code}). "
                    device = "CPU (fallback)"
                    options = ["--backend", "cpu", "--vae-tiling"]
                    tmp.unlink(missing_ok=True)
                    job.update(phase="retrying on CPU", progress=k / job["count"])
                    exit_code, tail = _render_image(cmd + options, job, k)
                    _check_cancelled(job)
                if exit_code != 0 or not tmp.exists():
                    detail = next((line for line in reversed(tail) if re.search(r"\berror\b|\bfailed\b", line, re.I)), "")
                    raise RuntimeError(f"{first_failure}{device} renderer exited with status {exit_code}."
                                       + (f" {detail[:240]}" if detail else ""))
                with Image.open(tmp) as saved:
                    img = saved.copy()
                info = {"seed": seed, "steps": job["steps"], "guidance": 1.0, "seconds": round(time.time() - t0, 1),
                        "model": "Z-Image Turbo" + (" Light" if job["engine"] == "light" else "") + (" restyle" if job.get("init") else ""),
                        "device": device, "size": [w, h]}
                _publish(job, img, info)
            finally:
                tmp.unlink(missing_ok=True)


def start_job(prompt: str, engine: str = "auto", style: str = "none", negative: str = "", steps: int | None = None,
              guidance: float = 7.5, seed: int = -1, count: int = 1, size: int = 1024, *,
              preview=False, on_ac=False) -> dict:
    prompt = prompt.strip()[:800]
    if not prompt:
        raise ValueError("Type a description first.")
    info = capabilities()
    if engine == "auto":
        engine = next((name for name in ("fast", "best", "light") if info["engines"].get(name)), "best")
    if not info["engines"].get(engine):
        raise ValueError(info["setup"] or f"The '{engine}' engine isn't installed.")
    jid = secrets.token_hex(6)
    job = {"id": jid, "engine": engine, "prompt": prompt, "full_prompt": prompt + STYLES.get(style, ""),
           "negative": negative.strip()[:400], "steps": 4 if preview else max(1, min(50, int(steps or (20 if engine == "fast" else 8)))),
           "guidance": float(guidance), "seed": int(seed), "count": max(1, min(4 if engine == "fast" else 2, int(count))),
           "size": int(size) if int(size) in (512, 768, 1024) else 1024, "status": "running", "progress": 0.0,
           "phase": "starting", "images": [], "started": time.time()}
    job["on_ac"] = on_ac is True
    if preview is True:
        job.update(size=512, count=1)
    return _start(job)


def _start(job):
    with _jobs_lock:
        # An active job must remain addressable to polling clients and Cancel.
        if sum(v["status"] in _ACTIVE for v in JOBS.values()) >= 8:
            raise ValueError("There are already eight active image jobs.")
        expired = [k for k,v in JOBS.items() if v["status"] not in _ACTIVE]
        for key in expired[:max(0, len(JOBS) - 29)]:
            JOBS.pop(key)
        job.update(status="queued", phase="queued")
        JOBS[job["id"]] = job

    def run():
        acquired = False
        try:
            while not acquired:
                _check_cancelled(job)
                if job.get("on_ac") and not power.status()["ac"]:
                    job["phase"] = "waiting for power"
                    time.sleep(2)
                else:
                    job["phase"] = "queued"
                    acquired = _generation_slot.acquire(timeout=0.25)
            with _jobs_lock:
                _check_cancelled(job)
                job.update(status="running", phase="loading model")
            (_run_fast if job["engine"] == "fast" else _run_best)(job)
            with _jobs_lock:
                if not job.get("cancelled"):
                    job.update(status="done", finished_at=time.time())
        except Exception as exc:
            with _jobs_lock:
                if not job.get("cancelled"):
                    job.update(status="error", error=str(exc), finished_at=time.time())
        finally:
            if acquired:
                _generation_slot.release()
            if job.get("init"):
                job["init"].unlink(missing_ok=True)
            job["seconds"] = round(time.time() - job["started"], 1)

    threading.Thread(target=run, daemon=True, name="imagegen-" + job["id"]).start()
    return public(job)


RESTYLES = {
    "watercolor": "watercolor painting, soft washes of color, visible paper texture",
    "oil": "oil painting, thick visible brush strokes, rich colors, fine art",
    "anime": "anime illustration, clean line art, cel shading, vibrant colors",
    "sketch": "detailed pencil sketch, graphite on paper, cross-hatching",
    "comic": "comic book art, bold ink outlines, halftone shading, vivid flat colors",
    "cyberpunk": "cyberpunk digital art, neon lights, futuristic city glow",
    "clay": "3D claymation style, soft clay figures, studio lighting",
    "pixel": "pixel art, 16-bit retro video game style",
}


def start_restyle(img: Image.Image, style: str, strength: float = 0.6, description: str = "", quick: bool = False) -> dict:
    """Restyle a photo with Z-Image image-to-image: keeps the layout, changes the look."""
    info = capabilities()
    engine = "best" if info["engines"].get("best") else "light"
    if not info["engines"].get(engine):
        raise ValueError(info["setup"] or "Restyle needs the Z-Image engine.")
    if style not in RESTYLES:
        raise ValueError("unknown style")
    longest = 512 if quick else 768
    s = longest / max(img.size)
    w, h = max(256, round(img.width * s / 16) * 16), max(256, round(img.height * s / 16) * 16)
    jid = secrets.token_hex(6)
    init = ROOT / "data" / f"restyle-{jid}.png"
    img.convert("RGB").resize((w, h), Image.LANCZOS).save(init)
    subject = description.strip() or "the same scene, same composition and subjects"
    prompt = f"{RESTYLES[style]}: {subject}"
    job = {"id": jid, "engine": engine, "prompt": f"{style} restyle: {subject}"[:300], "full_prompt": prompt, "negative": "",
           "steps": 8, "guidance": 1.0, "seed": -1, "count": 1, "size": max(w, h), "width": w, "height": h,
           "init": init, "strength": max(0.3, min(0.9, float(strength))), "status": "running", "progress": 0.0,
           "phase": "starting", "images": [], "started": time.time()}
    try:
        return _start(job)
    except Exception:
        init.unlink(missing_ok=True)
        raise


def cancel(jid: str):
    with _jobs_lock:
        job = JOBS.get(jid)
        if job is None:
            return None
        if job["status"] in _ACTIVE and len(job["images"]) < job["count"]:
            job.update(cancelled=True, status="cancelled", phase="cancelled")
            proc = job.get("proc")
            if proc and proc.poll() is None:
                proc.terminate()
        return public(job)


def public(job: dict) -> dict:
    return {k: (str(v) if isinstance(v, Path) else v) for k, v in job.copy().items() if k != "proc"}


def active_jobs():
    with _jobs_lock:
        return [{k: v[k] for k in ("id", "status", "phase", "progress")} for v in JOBS.values() if v["status"] in _ACTIVE]


def menu_activity():
    with _jobs_lock:
        jobs = list(JOBS.values())
        active = [job for job in jobs if job["status"] in _ACTIVE]
        recent = jobs[-1] if jobs else None
        if active:
            job = next((job for job in active if job["status"] == "running"), active[-1])
            return len(active), job["id"], False
        if recent and recent["status"] == "error" and time.time() - recent["finished_at"] < 600:
            return 0, recent["id"], True
        return 0, None, False


def clean_png(path):
    output = io.BytesIO()
    with Image.open(path) as image:
        pixels = Image.frombytes(image.mode, image.size, image.tobytes()) if image.mode in ("RGB", "RGBA") else image.convert("RGBA")
        pixels.info.clear()
        pixels.save(output, format="PNG")
    return output.getvalue()


def recent(limit=24) -> list[dict]:
    if not OUT_DIR.exists():
        return []
    files = sorted(OUT_DIR.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    out = []
    for p in files:
        try:
            with Image.open(p) as im:
                meta = json.loads(im.info.get("parameters", "{}"))
        except Exception:
            meta = {}
        out.append({"name": p.name, "prompt": meta.get("prompt", ""), "model": meta.get("model", ""),
                    "seconds": meta.get("seconds"), "seed": meta.get("seed")})
    return out


def completed_jobs():
    with _jobs_lock:
        return [{"id": job["id"], "finished_at": job["finished_at"]}
                for job in JOBS.values() if job["status"] == "done" and "finished_at" in job]
