"""Stable Diffusion 1.5 on the Snapdragon X Elite NPU.

Uses Qualcomm AI Hub's precompiled w8a16 QNN models (text encoder, UNet, VAE decoder) through onnxruntime-qnn.
All model inputs/outputs are uint16-quantized; this module quantizes/dequantizes with the scales in metadata.json.
Sampler: DPM-Solver++(2M) over "leading" timesteps (max 951, inside the UNet's quantized timestep range).
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
PKG = ROOT / "models" / "sd15" / "stable_diffusion_v1_5-precompiled_qnn_onnx-w8a16-qualcomm_snapdragon_x_elite"
TOKENIZER = ROOT / "models" / "clip-tokenizer" / "tokenizer.json"
BOS, EOS, MAXLEN = 49406, 49407, 77


class Quant:
    def __init__(self, spec):
        q = spec.get("quantization_parameters") or {}
        self.scale = float(q.get("scale", 1.0))
        self.zp = float(q.get("zero_point", 0))

    def q(self, x):
        return np.clip(np.rint(x / self.scale + self.zp), 0, 65535).astype(np.uint16)

    def dq(self, x):
        return (x.astype(np.float32) - self.zp) * self.scale


class SD15:
    _instance = None
    _lock = threading.Lock()

    @classmethod
    def get(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        import onnxruntime as ort
        import npudevice
        from tokenizers import Tokenizer
        ort.set_default_logger_severity(3)
        npu = npudevice.devices(ort)
        if not npu:
            raise RuntimeError("Snapdragon NPU (QNN) not available")
        meta = {Path(m["filename"]).stem: m for m in json.loads((PKG / "metadata.json").read_text())["model_files"]}
        t0 = time.time()

        def load(name):
            so = ort.SessionOptions()
            so.add_provider_for_devices(npu, {"htp_performance_mode": "burst"})
            return ort.InferenceSession(str(PKG / f"{name}_onnx" / f"{name}.onnx"), sess_options=so)

        self.te, self.unet, self.vae = load("text_encoder"), load("unet"), load("vae")
        self.load_seconds = time.time() - t0
        te, un, va = meta["text_encoder"], meta["unet"], meta["vae"]
        self.q_te_out = Quant(te["outputs"][0])
        self.q_lat, self.q_t, self.q_emb = (Quant(i) for i in un["inputs"])
        self.q_eps = Quant(un["outputs"][0])
        self.q_vae_in, self.q_img = Quant(va["inputs"][0]), Quant(va["outputs"][0])
        self.tok = Tokenizer.from_file(str(TOKENIZER))
        betas = np.linspace(0.00085 ** 0.5, 0.012 ** 0.5, 1000, dtype=np.float64) ** 2  # scaled_linear
        self.alphas_cumprod = np.cumprod(1.0 - betas)
        self.lock = threading.Lock()

    def encode(self, text: str) -> np.ndarray:
        ids = self.tok.encode(text or "").ids
        ids = [i for i in ids if i not in (BOS, EOS)][: MAXLEN - 2]
        ids = [BOS] + ids + [EOS]
        ids = ids + [EOS] * (MAXLEN - len(ids))  # SD 1.5 pads with the end token
        out = self.te.run(None, {"tokens": np.array([ids], dtype=np.int32)})[0]
        return self.q_te_out.dq(out)

    def eps(self, x_in: np.ndarray, t: int, emb_q: np.ndarray) -> np.ndarray:
        out = self.unet.run(None, {"latent": self.q_lat.q(x_in), "timestep": self.q_t.q(np.array([[t]], np.float32)),
                                   "text_emb": emb_q})[0]
        return self.q_eps.dq(out)

    def generate(self, prompt: str, negative: str = "", steps: int = 20, guidance: float = 7.5, seed: int | None = None,
                 progress=None) -> tuple[Image.Image, dict]:
        with self.lock:
            if progress:
                progress(0.0)
            t0 = time.time()
            seed = int(seed if seed is not None and seed >= 0 else np.random.randint(0, 2**31 - 1))
            rng = np.random.default_rng(seed)
            cond = self.q_emb.q(self.encode(prompt))
            uncond = self.q_emb.q(self.encode(negative))
            steps = int(max(4, min(50, steps)))
            ratio = 1000 // steps
            timesteps = (np.arange(0, steps) * ratio)[::-1] + 1  # "leading" spacing, steps_offset=1 (max 951 @20)
            ac = self.alphas_cumprod
            sigmas = np.sqrt((1 - ac[timesteps]) / ac[timesteps])
            sigmas = np.append(sigmas, 0.0)
            x = rng.standard_normal((1, 64, 64, 4)).astype(np.float64) * np.sqrt(sigmas[0] ** 2 + 1)
            old_denoised, h_last = None, None
            for i, t in enumerate(timesteps):
                s, s_next = sigmas[i], sigmas[i + 1]
                x_in = (x / np.sqrt(s * s + 1)).astype(np.float32)
                e_c = self.eps(x_in, int(t), cond)
                e = e_c if guidance <= 1.0 else (lambda e_u: e_u + guidance * (e_c - e_u))(self.eps(x_in, int(t), uncond))
                # epsilon -> denoised sample (k-diffusion parameterisation: x = x0 + sigma*eps)
                denoised = x - s * e.astype(np.float64)
                if s_next == 0:
                    x = denoised
                else:
                    h = np.log(s) - np.log(s_next)
                    if old_denoised is None:
                        x = (s_next / s) * x - np.expm1(-h) * denoised
                    else:
                        r = h_last / h
                        d = (1 + 1 / (2 * r)) * denoised - (1 / (2 * r)) * old_denoised
                        x = (s_next / s) * x - np.expm1(-h) * d
                    h_last = h
                old_denoised = denoised
                if progress:
                    progress((i + 1) / steps)
            # Qualcomm's VAE wrapper applies the 1/0.18215 latent scaling itself
            img = self.q_img.dq(self.vae.run(None, {"latent": self.q_vae_in.q(x.astype(np.float32))})[0])
            arr = np.clip(img[0] * 255.0, 0, 255).astype(np.uint8)
            info = {"seed": seed, "steps": steps, "guidance": guidance, "seconds": round(time.time() - t0, 2),
                    "model": "Stable Diffusion 1.5", "device": "NPU", "size": [512, 512]}
            return Image.fromarray(arr), info


if __name__ == "__main__":
    import sys
    t = time.time()
    sd = SD15.get()
    print(f"loaded on NPU in {sd.load_seconds:.1f}s")
    prompt = sys.argv[1] if len(sys.argv) > 1 else "a photo of a red fox in a snowy forest, golden hour, highly detailed"
    out = sys.argv[2] if len(sys.argv) > 2 else "sd15_test.png"
    img, info = sd.generate(prompt, "blurry, low quality, deformed", steps=20, guidance=7.5, seed=42,
                            progress=lambda f: print(f"\r{f:.0%}", end="", flush=True))
    img.save(out)
    print("\n", info)
