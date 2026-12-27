"""Which engine runs Capy's chat model on this PC - the first piece of running Capy Space beyond Snapdragon.

  geniex    Snapdragon X (Hexagon NPU) through Qualcomm's GenieX: what this PC uses.
  llamacpp  Everything else: llama.cpp's llama-server with the same Gemma GGUF (+ vision projector), on the GPU when the
            build has a GPU backend (Vulkan/CUDA/OpenCL) or else the CPU. On macOS the llama.cpp build in bin/ is the
            Metal build (Apple's GPU, all layers offloaded); Apple Silicon's unified memory makes that the fast path. Intel/AMD NPU engines (OpenVINO GenAI,
            AMD Lemonade/ONNX) can slot in here later: they also serve an OpenAI-style /v1/chat/completions.

Everything above this file talks to the model the same way (OpenAI-style HTTP on cfg["llm_url"]), so switching
engines only changes how the server is started.
"""
from __future__ import annotations

import functools
import hashlib
import http.client
import json
import os
import platform
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from osenv import EXE, IS_MAC, IS_WINDOWS, bin_dir, data_root

ROOT = data_root(Path(os.environ["LOCALAPPDATA"]) / "MyRecall")
LLAMA = f"llama-server{EXE}"


@functools.lru_cache(maxsize=1)
def hardware() -> dict:
    """CPU vendor/arch, NPUs (Windows lists them as ComputeAccelerator devices) and GPUs. Cached for the process."""
    hw = {"arch": (os.environ.get("PROCESSOR_ARCHITECTURE") or platform.machine()).upper(), "cpu": "", "npu": [], "gpu": []}
    if not IS_WINDOWS:
        return _posix_hardware(hw)
    try:
        ps = ("$c = (Get-CimInstance Win32_Processor | Select -First 1).Name;"
              "$g = @(Get-CimInstance Win32_VideoController | % Name);"
              "$n = @(Get-CimInstance Win32_PnPEntity | ? { $_.PNPClass -eq 'ComputeAccelerator' } | % Name);"
              "@{cpu=$c; gpu=$g; npu=$n} | ConvertTo-Json -Compress")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30,
                           creationflags=0x08000000)
        j = json.loads(r.stdout or "{}")
        hw.update(cpu=j.get("cpu") or "", gpu=[x for x in (j.get("gpu") or []) if x], npu=[x for x in (j.get("npu") or []) if x])
    except Exception:
        pass
    s = " ".join([hw["cpu"]] + hw["npu"]).lower()
    hw["npu_kind"] = ("qualcomm" if "hexagon" in s or "snapdragon" in s else "intel" if "ai boost" in s or "intel" in s and hw["npu"]
                      else "amd" if ("amd" in s or "ryzen" in s) and hw["npu"] else None)
    return hw


def _posix_hardware(hw: dict) -> dict:
    """macOS: the CPU name from sysctl; Apple Silicon always has a Metal GPU. Its Neural Engine is not an LLM target
    for llama.cpp, so npu_kind stays None and the chat model runs on llama.cpp (Metal)."""
    if IS_MAC:
        try:
            hw["cpu"] = subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                                       text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        if hw["arch"] == "ARM64":
            hw["gpu"] = ["Apple GPU (Metal)"]
    else:
        try:
            hw["cpu"] = next((ln.split(":", 1)[1].strip() for ln in Path("/proc/cpuinfo").read_text().splitlines()
                              if ln.startswith("model name")), "")
        except OSError:
            pass
    hw["npu_kind"] = None
    return hw


def metal() -> bool:
    """llama.cpp's macOS arm64 build has Metal compiled in: offload every layer to the GPU."""
    return IS_MAC and hardware()["arch"] == "ARM64"


def choose(cfg) -> str:
    """cfg llm_backend: 'auto' (default), 'geniex' or 'llamacpp'.
    Auto on Snapdragon: measured 2026-11-27 with the same Gemma GGUF, llama.cpp on the Oryon CPU writes ~26 tok/s vs
    ~14 on the NPU (whole answers ~25% sooner) but draws far more power. So: plugged in and not in a battery power
    mode -> CPU (fast); on battery or in Battery efficiency / Max battery saver -> NPU (frugal)."""
    want = cfg.get("llm_backend", "auto")
    if want in ("geniex", "llamacpp"):
        return want
    if hardware()["npu_kind"] == "qualcomm" and Path(cfg.get("geniex_exe", "")).exists():
        if cfg.get("llm_fast_cpu", True) and gguf_paths(cfg)[0] and (bin_dir(ROOT) / LLAMA).exists():
            try:
                import power
                import powermodes
                s = powermodes.load()
                eff = powermodes.effective_mode(s) if s["mode"] != "windows" else "windows"
                if (power.status().get("ac", True) and eff not in ("efficiency", "saver")) or eff == "performance":
                    return "llamacpp"  # (Max performance asks for speed even on battery)
            except Exception:
                pass
        return "geniex"
    return "llamacpp"


def llamacpp_exe(cfg) -> Path:
    """A GPU build if one is installed (bin\\llama-vulkan, bin\\llama-cuda, bin\\llama-opencl), else the CPU build.
    macOS: always bin/llama-server, which is the Metal build there."""
    if IS_MAC:
        return bin_dir(ROOT) / LLAMA
    dirs = cfg.get("llama_gpu_dirs")
    for sub in ("llama-vulkan", "llama-cuda", "llama-opencl") if dirs is None else dirs:  # [] = CPU only
        p = bin_dir(ROOT) / sub / LLAMA
        if p.exists():
            return p
    return bin_dir(ROOT) / LLAMA


# The optional smarter chat model for Apple Silicon, downloaded on request by install-mac.sh --smart-model-only into its
# own folder so it never replaces the standard E4B/E2B chat model. Once installed it is used instead of the standard
# model unless llm_smart is false. Which one is offered depends on memory (install-mac.sh and ModelSetup.swift use the
# same tiers):
#   48 GB or more: Qwen4-35B-A3B (MoE, ~3B active; Unsloth UD-Q4_K_XL, ~36 GB on disk in two parts, ~21-25 GB in use:
#                  the second part is an n-gram embedding table llama.cpp reads from disk on demand)
#   32 GB or more: Gemma 4 26B A4B (MoE, ~4B active; Google's QAT Q4_0, ~15.6 GB with its vision projector)
# Gemma 4 12B, which this replaced on 32 GB Macs, is still used where it is installed and nothing newer is.
SMART_TIERS = (  # the best tier first: the first one installed and supported is used
    {"label": "Qwen4-35B-A3B", "folder": "chat-35b", "min_ram": 48 * 2**30,
     "model": "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
     "parts": ("Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf",),
     "mmproj": "mmproj-Qwen4-35B-A3B-F16.gguf", "min_bytes": 24_000_000_000,
     # The makers' settings for answers without thinking (a request's own temperature still wins).
     "args": ["--temp", "0.7", "--top-p", "0.8", "--top-k", "20", "--min-p", "0.0", "--presence-penalty", "1.5"]},
    {"label": "Gemma 4 26B A4B", "folder": "chat-26b", "min_ram": 32 * 2**30,
     "model": "gemma-4-26B-A4B-it-qat-Q4_0.gguf", "parts": (),
     "mmproj": "mmproj-gemma-4-26B-A4B-it.gguf", "min_bytes": 14_000_000_000, "args": []},
    {"label": "Gemma 4 12B", "folder": "chat-12b", "min_ram": 32 * 2**30, "legacy": True,
     "model": "gemma-4-12b-it-Q4_0.gguf", "parts": (),
     "mmproj": "mmproj-gemma-4-12b-it-F16.gguf", "min_bytes": 6_000_000_000, "args": []},
)
SMART_ROOT = ROOT / "models"
SMART_MIN_RAM = min(t["min_ram"] for t in SMART_TIERS)


def total_ram() -> int:
    """Physical memory in bytes (0 when unknown). Only needed on a Mac here."""
    if not IS_MAC:
        return 0
    try:
        return int(subprocess.run(["/usr/sbin/sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                  timeout=5).stdout.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def smart_supported() -> bool:
    """Apple Silicon with at least 32 GB of unified memory: a smarter model's weights, their context and the rest of
    Capy fit without pushing other apps into swap."""
    return metal() and total_ram() >= SMART_MIN_RAM


def smart_offer() -> dict | None:
    """The smarter model this Mac would download: the best tier its memory holds (never the legacy 12B)."""
    if not metal():
        return None
    ram = total_ram()
    return next((t for t in SMART_TIERS if not t.get("legacy") and ram >= t["min_ram"]), None)


def _tier_installed(t) -> bool:
    folder = SMART_ROOT / t["folder"]
    try:
        return ((folder / t["model"]).stat().st_size >= t["min_bytes"]
                and all((folder / p).stat().st_size > 0 for p in t["parts"])
                and (folder / t["mmproj"]).stat().st_size > 0 and not (folder / "downloading").exists())
    except OSError:
        return False


def smart_tier() -> dict | None:
    """The best smarter model that is installed completely and that this Mac's memory holds."""
    if not metal():
        return None
    ram = total_ram()
    return next((t for t in SMART_TIERS if ram >= t["min_ram"] and _tier_installed(t)), None)


def smart_installed() -> bool:
    return smart_tier() is not None


def smart_active(cfg) -> bool:
    """Use a smarter model: one is installed, this Mac can hold it, the user hasn't turned it off, and no explicit
    llm_gguf override is set."""
    return not cfg.get("llm_gguf") and cfg.get("llm_smart") is not False and smart_supported() and smart_installed()


# Deep think: the reasoning model loaded on request ("think hard", Deep Think in the agent, the SIM reviewer). This is
# the one place that names its files, so trying another GGUF means changing DEEP here and the DEEP_* pins in
# install-mac.sh. The alias is only the name Capy's own server answers to; it can stay when the files change.
DEEP = {
    "folder": "inkling2-mini",
    "model": "Inkling-2-Mini-UD-Q4_K_XL.gguf",       # Unsloth dynamic 4-bit, 17.6 GB
    "mmproj": "mmproj-F16.gguf",                      # optional: reads images
    "draft": "dspark-Inkling-2-Mini-Q8_0.gguf",       # optional: DSpark speculative drafter
    "draft_args": ["--spec-type", "draft-dspark", "--spec-draft-n-max", "2"],
    "alias": "inkling-2-mini",
    "min_bytes": 17_000_000_000,                      # anything smaller is a partial copy
    "sampling": ["--temp", "1.0", "--top-p", "1.0", "--top-k", "0", "--min-p", "0.0"],  # the makers' settings
}
# On a Mac the weights live in unified memory beside the chat model, embeddings and speech: 36 GB holds them with a
# 16K context (Metal may wire about two thirds of RAM there); 48 GB and up gets the full 32K.
DEEP_MIN_RAM_MAC = 36 * 2**30
DEEP_FULL_CONTEXT_RAM = 48 * 2**30


def deep_supported_mac() -> bool:
    return metal() and total_ram() >= DEEP_MIN_RAM_MAC


def deep_context(ram: int) -> int:
    return 32768 if not IS_MAC or ram == 0 or ram >= DEEP_FULL_CONTEXT_RAM else 16384


def deep_command(folder: Path, port: int, cfg: dict, ram: int) -> list[str]:
    """llama-server for deep think. Windows: the CPU with 10 threads (the Adreno GPU measured no faster). A Mac: every
    layer of the model and its drafter on the GPU through Metal."""
    cmd = [str(bin_dir(ROOT) / LLAMA), "-m", str(folder / DEEP["model"]), "--host", "127.0.0.1", "--port", str(port),
           "-c", str(deep_context(ram)), "--jinja", "--no-webui", *DEEP["sampling"], "--alias", DEEP["alias"]]
    gpu = metal()
    cmd += ["-ngl", "99"] if gpu else ["-t", "10"]
    if (folder / DEEP["mmproj"]).exists():
        cmd += ["--mmproj", str(folder / DEEP["mmproj"])]
    if (folder / DEEP["draft"]).exists() and cfg.get("deep_draft", True):
        cmd += ["--model-draft", str(folder / DEEP["draft"]), *DEEP["draft_args"]]
        if gpu:
            cmd += ["--n-gpu-layers-draft", "99"]
    return cmd


# The smaller chat model for low-power mode on a Mac (Gemma 4 E2B, install-mac.sh --low-power-model). Its own folder,
# so the main model's folder never holds two projectors.
SMALL_CHAT_DIR = Path.home() / ".cache" / "geniex" / "models" / "local" / "capy-chat-small"


def small_model() -> tuple[Path | None, Path | None]:
    m, v = SMALL_CHAT_DIR / "capy-chat-small-Q4_0.gguf", SMALL_CHAT_DIR / "capy-chat-small-mmproj-Q8_0.gguf"
    return (m, v if v.is_file() else None) if m.is_file() else (None, None)


def gguf_paths(cfg) -> tuple[Path | None, Path | None]:
    """The chat model and its vision projector for llama.cpp: cfg llm_gguf / llm_mmproj, else GenieX's cached copy.
    On a Mac in low-power mode: the smaller model, when it's installed. Otherwise on a Mac with 32 GB or more that
    has one: the optional smarter model."""
    m = Path(cfg["llm_gguf"]) if cfg.get("llm_gguf") else None
    v = Path(cfg["llm_mmproj"]) if cfg.get("llm_mmproj") else None
    if not m and IS_MAC:
        import power
        if power.mode(cfg) == "saver":
            small, proj = small_model()
            if small:
                return small, proj
    if not m and smart_active(cfg):
        t = smart_tier()
        return SMART_ROOT / t["folder"] / t["model"], SMART_ROOT / t["folder"] / t["mmproj"]
    if not m:
        name = str(cfg.get("llm_model", "")).split(":")[0].replace("/", os.sep)
        d = Path.home() / ".cache" / "geniex" / "models" / name
        if d.is_dir():
            ggufs = sorted(d.glob("*.gguf"), key=lambda p: p.stat().st_size, reverse=True)
            m = next((p for p in ggufs if not "mmproj" in p.name.lower()), None)
            v = v or next((p for p in ggufs if "mmproj" in p.name.lower()), None)
    if not m:
        ggufs = [p for p in (ROOT / "models").glob("gemma*.gguf")
                 if "embedding" not in p.name.lower() and "mmproj" not in p.name.lower()]
        m = max(ggufs, key=lambda p: p.stat().st_size) if ggufs else None
        if m and not v:  # its vision projector, if one was dropped next to it
            projectors = sorted((ROOT / "models").glob("mmproj*gemma*.gguf")) + \
                sorted(p for p in (ROOT / "models").glob("gemma*mmproj*.gguf"))
            projectors = [p for p in projectors if "embedding" not in p.name.lower()]
            v = projectors[0] if projectors else None
    return m, v


def setup_state(cfg) -> dict:
    """Whether Capy's chat model is on this device yet, for Ask Capy's first-run card and the reply to a question asked
    too early: {"state": "ready" | "downloading" | "missing", "part": "chat" | "other", "percent": 0-99 or None}.
    The Mac app downloads the models after it opens (install-mac.sh --models-only)."""
    ready = {"state": "ready", "part": "", "percent": None}
    if not local_url(cfg.get("llm_url", "")) or choose(cfg) == "geniex":
        return ready
    model, projector = gguf_paths(cfg)
    if model and projector:
        return ready
    now = time.time()

    def fresh(path, seconds=120):  # curl gives up after 90 s without data, so an older file is a stopped download
        try:
            return now - path.stat().st_mtime < seconds
        except OSError:
            return False

    progress = ROOT / "data" / "setup-progress.tsv"
    try:
        line = progress.read_text(encoding="utf-8").strip()
    except OSError:
        line = ""
    if line == "stopped":  # install-mac.sh was told to stop (Quit or Cancel); starting again removes this
        return ready if model else {"state": "missing", "part": "", "percent": None}
    try:
        label, total, part = line.split("\t")
        part, total = Path(part), int(float(total))
    except ValueError:
        label, total, part = "", 0, None
    # Another download (photo search, the smarter model) writes the same file, but not while the chat model is missing.
    core = label.startswith(("search model", "chat model")) or label.endswith("vision projector")
    if core and (fresh(part) or fresh(progress)):
        done = part.stat().st_size if part.is_file() else 0
        return {"state": "downloading", "part": "chat" if label.startswith("chat model") else "other",
                "percent": max(0, min(99, done * 100 // total)) if total > 0 else None}
    # Between two files, or while a finished one is being checked, there is no progress line for a few seconds.
    chat = Path.home() / ".cache" / "geniex" / "models" / "local" / "capy-chat-vl"
    between = [*(ROOT / "models").glob("embeddinggemma-300M-Q8_0.gguf*"), *chat.glob("capy-chat-*.gguf"),
               *chat.glob("*.part")]
    if IS_MAC and any(fresh(path, 60) for path in between):
        return {"state": "downloading", "part": "other", "percent": None}
    return ready if model else {"state": "missing", "part": "", "percent": None}


def setup_message(cfg) -> str:
    """What Capy says to a question it can't answer because its chat model isn't here yet."""
    setup = setup_state(cfg)
    if setup["state"] == "downloading":
        done = f" ({setup['percent']}% of the current file)" if setup["percent"] is not None else ""
        return f"Capy’s chat model is still downloading{done}. Ask again when it’s done. Math and dates already work."
    if IS_MAC:
        return ("Capy needs its chat model to answer this. Choose Help › Download AI models… in Capy’s menu-bar menu. "
                "Math and dates already work.")
    return "Capy needs its chat model to answer this. Run the Capy Space installer again to download it."


def llama_context(cfg):
    size = cfg.get("llm_context_tokens")
    return size if type(size) is int and 4096 <= size <= 32768 else 8192


def command(cfg, port: int, npu_mode: str = "burst") -> tuple[list[str], dict]:
    """The command line that starts the chat model server for this PC, and its environment."""
    env = dict(os.environ)
    if choose(cfg) == "geniex":
        env["GGML_HEXAGON_HOSTBUF"] = "0"
        return ([cfg["geniex_exe"], "serve", "--host", f"127.0.0.1:{port}", "--model", cfg["llm_model"], "-c", "npu",
                 "--vit-compute", "CPU",  # vision encoder on the CPU: on a second NPU session it runs out of NPU memory
                 "--nctx", "8192", "--think=false", "--skip-update",
                 "--keepalive", str(cfg.get("llm_keepalive", 14400)),  # stay loaded for hours: no cold first answer
                 "--spec-type", cfg.get("llm_spec", "ngram-simple"),  # free speculative decoding: +15% when quoting sources
                 "--power-mode", npu_mode], env)
    # on Snapdragon the GPU (OpenCL) build is slower than the CPU and can't load Gemma 4: CPU build there
    exe = llamacpp_exe(dict(cfg, llama_gpu_dirs=[]) if hardware()["npu_kind"] == "qualcomm" and cfg.get("llama_gpu_dirs") is None else cfg)
    model, mmproj = gguf_paths(cfg)
    if not model:
        raise FileNotFoundError("no chat model (GGUF) found for llama.cpp - set llm_gguf in config.json")
    gpu = metal() or (exe.parent.name.startswith("llama-") and exe.parent != bin_dir(ROOT))
    threads = cfg.get("llm_threads")
    if type(threads) is not int or not 1 <= threads <= (os.cpu_count() or 4):
        threads = max(2, (os.cpu_count() or 4) - 2)
    cmd = [str(exe), "-m", str(model), "--host", "127.0.0.1", "--port", str(port), "-c", str(llama_context(cfg)), "--jinja",
           "--reasoning", "off", "--chat-template-kwargs", '{"enable_thinking": false}',  # like GenieX's --think=false
           "-ngl", "99" if gpu else "0", "--threads", str(threads)]
    if mmproj:
        cmd += ["--mmproj", str(mmproj)]
    tier = smart_tier() if smart_active(cfg) else None
    if tier and model == SMART_ROOT / tier["folder"] / tier["model"]:
        cmd += tier["args"]
    if cfg.get("llamacpp_spec"):
        cmd += ["--spec-type", "ngram-simple"]
    return cmd, env


def local_url(url):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
                and parsed.username is None and parsed.password is None and not parsed.query and not parsed.fragment)
    except (ValueError, TypeError):
        return False


def attribution(proc=None, response_model=None):
    """Only report launch settings for a live process we own. GPU offload is a request, not device telemetry."""
    cmd = proc.args if proc is not None and proc.poll() is None else []
    def arg(flag):
        return cmd[cmd.index(flag) + 1] if flag in cmd and cmd.index(flag) + 1 < len(cmd) else None
    backend = Path(cmd[0]).stem.lower() if cmd else None
    model = arg("-m") or arg("--model")
    artifact = Path(model).name if model else None
    quant = re.search(r"(?:^|[-.:_])((?:I?Q|F)\d[\w]*)(?:\.gguf|$)", artifact or "", re.I)
    cpu_build = bool(cmd and Path(cmd[0]) == bin_dir(ROOT) / LLAMA) and not metal()
    return {"model": response_model or artifact, "artifact": artifact, "quantization": quant[1] if quant else None,
            "backend": {"llama-server": "llamacpp", "geniex": "geniex"}.get(backend),
            "device": ("CPU" if arg("-ngl") == "0" or cpu_build else "NPU" if arg("-c") == "npu"
                       else "GPU (Metal)" if backend == "llama-server" and metal() else None),
            "context": arg("--nctx") or (arg("-c") if backend == "llama-server" else None),
            "settings": {flag: arg(flag) for flag in ("--spec-type", "--power-mode", "-ngl", "--threads", "-t", "--reasoning")
                         if flag in cmd}}


def launch_files(cmd):
    """Remember file identity at dispatch. A selector in GenieX's model registry is not an observed GGUF path."""
    paths = {"backend_build_sha256": Path(cmd[0])}
    if "-m" in cmd:
        model = Path(cmd[cmd.index("-m") + 1])
        if model.suffix.lower() == ".gguf":
            paths["artifact_sha256"] = model
    stamps = {}
    for key, path in paths.items():
        try:
            s = path.stat()
            stamps[key] = (path, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        except OSError:
            pass
    return stamps


@functools.lru_cache(maxsize=24)
def _file_hash(path, inode, size, modified, created):
    def matches():
        s = path.stat()
        return (s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) == (inode, size, modified, created)
    if matches():
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if matches():
            return digest
    return None


def sim_identity(proc):
    """SIM only. Streaming multi-GB model hashes must stay off the interactive answer path."""
    result = {"artifact_sha256": None, "backend_build_sha256": None}
    if proc is not None and proc.poll() is None:
        for key, stamp in getattr(proc, "launch_files", {}).items():
            try:
                result[key] = _file_hash(*stamp)
            except OSError:
                pass
    return result


def runtime_profile(proc, url, response_model=None):
    """Use the dispatched process, or metadata advertised by an already-running loopback server."""
    profile = attribution(proc, response_model)
    if profile["backend"] or not local_url(url):
        return profile
    parsed = urlsplit(url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=1)
    try:
        conn.request("GET", "/props")
        response = conn.getresponse()
        if response.status != 200:
            return profile
        props = json.loads(response.read(131072))
        if not isinstance(props, dict):
            return profile
        server = (response.getheader("Server") or "").lower()
        path = str(props.get("model_path") or "")
        artifact = Path(path).name or None
        model = response_model or props.get("model_alias") or artifact
        quant = re.search(r"(?:^|[-.:_])((?:I?Q|F)\d[\w]*)(?:\.gguf|$)", artifact or str(model or ""), re.I)
        profile.update(model=model, artifact=artifact, quantization=quant[1] if quant else None,
                       backend="geniex" if "geniex" in server else "llamacpp" if "llama.cpp" in server else None,
                       context=(props.get("default_generation_settings") or {}).get("n_ctx"))
    except (OSError, ValueError, http.client.HTTPException, AttributeError):
        pass
    finally:
        conn.close()
    return profile


def _completion(endpoint, prompt, schema, work, phase, profile):
    url = endpoint["url"]
    if not local_url(url):
        raise ValueError("Structured decisions require a loopback endpoint.")
    from urllib.request import Request
    import shieldlocal
    timeout = min(60, max(1, float(profile.get("timeout", 15))))
    start = time.monotonic()
    observed = dict(endpoint["attribution"], phase=phase, status="failed")
    try:
        body = {"model": endpoint["model"], "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 96, "temperature": 0, "stream": False}
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "decision", "strict": True, "schema": schema}}
        req = Request(url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode())
        with shieldlocal.open_model(req, timeout=timeout) as response:
            data = json.loads(response.read(65537))
        observed.update(model=data.get("model") or observed.get("model"), status="returned")
        return json.loads(data["choices"][0]["message"]["content"])
    finally:
        observed["ms"] = round(1000 * (time.monotonic() - start))
        work.append(observed)


_schema_cache = {}
_schema_lock = threading.Lock()


def _schema(values):
    return {"type": "object", "properties": {"choice": {"type": "integer", "enum": values}},
            "required": ["choice"], "additionalProperties": False}


def schema_supported(endpoint, work, profile):
    # A server may accept and silently ignore response_format. Ask for a deliberately incompatible value.
    key = (endpoint["url"], endpoint["model"], endpoint.get("instance"))
    with _schema_lock:
        hit = _schema_cache.get(key)
    if hit and time.monotonic() - hit[0] < 300:
        return hit[1]
    nonce = 10000 + secrets.randbelow(90000)
    try:
        value = _completion(endpoint, 'Return {"choice":0}', _schema([nonce]), work, "schema_probe", profile)
        supported = value == {"choice": nonce} and type(value["choice"]) is int
    except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError, TypeError):
        supported = False
    with _schema_lock:
        if len(_schema_cache) >= 32:
            _schema_cache.clear()
        _schema_cache[key] = time.monotonic(), supported
    return supported


def bounded_choice(question, choices, endpoint_for, work, profiles=None):
    """One choice and at most one repair. Choice text is supplied by the harness, never generated arguments."""
    if not choices or len(choices) > 64:
        return None
    for attempt in range(2):
        endpoint = endpoint_for(attempt)
        if not endpoint or not local_url(endpoint["url"]):
            return None
        profile = (profiles or {}).get(endpoint["model"], {})
        if attempt == 0:
            allow_repair = profile.get("repairs", 1) != 0
        size = min(12000, max(256, int(profile.get("context_chars", 6000))))
        options = json.dumps(choices, ensure_ascii=False)
        prompt = (str(profile.get("instruction", "Select the option that answers the request."))[:300] +
                  ' Return only {"choice":N} using the zero-based option index.' +
                  (" Correct the invalid format or index." if attempt else "") +
                  "\nRequest: " + question[:1000] + "\nOptions: " + options)
        if len(prompt) > size:
            return None
        supported = schema_supported(endpoint, work, profile)
        try:
            reply = _completion(endpoint, prompt, _schema(list(range(len(choices)))) if supported else None,
                                work, "repair" if attempt else "decision", profile)
            if (isinstance(reply, dict) and set(reply) == {"choice"} and type(reply["choice"]) is int
                    and 0 <= reply["choice"] < len(choices)):
                return choices[reply["choice"]]
        except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError, TypeError):
            pass
        if not allow_repair or any(w.get("phase") == "repair" for w in work):
            break
    return None


def describe(cfg) -> dict:
    hw = hardware()
    b = choose(cfg)
    out = {"backend": b, **hw}
    if b == "llamacpp":
        m, v = gguf_paths(cfg)
        out.update(exe=str(llamacpp_exe(cfg)), model=str(m) if m else None, vision=bool(v), metal=metal())
    return out
