"""Capy Space self-check (weekly, or on demand) and model update check (never downloads anything).

Self-check: every AI model actually answers, the data can be decrypted, the databases are intact, shortcuts are
registered, there is disk space, and a recent backup exists. Results go to data/selfcheck.json and the Health page.

Model check: (1) Foundry Local catalog - is there a newer version of a speech model you have? which models are new
in the catalog since last time? (2) Hugging Face public search - newer builds of the Gemma 4 E4B family
and Z-Image. Only model-name search terms leave the PC. Nothing is downloaded; the Health page lists suggestions.
"""
from __future__ import annotations

import shieldlocal
import shieldpolicy

import json
import os
import shutil
import sys
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path


class SelfCheck:
    def __init__(self, data: Path):
        self.path = data / "selfcheck.json"
        self.models_path = data / "model_updates.json"
        self.last = json.loads(self.path.read_text()) if self.path.exists() else None
        self.models = json.loads(self.models_path.read_text()) if self.models_path.exists() else None
        self.running = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ the checks
    def run(self, cfg, embedder, ctx: dict) -> dict:
        if not self._lock.acquire(blocking=False):
            return self.last or {}
        self.running = True
        results = []

        def check(name, fn):
            t = time.time()
            try:
                status, detail = fn()
            except Exception as e:
                status, detail = "fail", f"{type(e).__name__}: {e}"[:200]
            results.append({"name": name, "status": status, "detail": detail, "ms": round((time.time() - t) * 1000)})

        try:
            check("NPU chat model", lambda: self._chat(cfg, ctx))
            check("Image understanding", lambda: self._vision(cfg, ctx))
            check("Search embeddings", lambda: self._embed(embedder))
            check("Screen text reading (OCR)", lambda: self._ocr(ctx))
            check("Speech model", self._speech)
            check("Image creation engines", self._imagegen)
            check("Photo editing models", lambda: self._edit_models(ctx))
            check("Keyboard shortcuts", lambda: self._hotkeys(cfg, ctx))
            check("Background helpers", lambda: self._helpers(cfg, ctx))
            check("Screen history data", lambda: self._history(ctx))
            check("File search index", lambda: self._files(ctx))
            check("Meeting notes data", lambda: self._meetings(ctx))
            check("Disk space", self._disk)
            check("Windows Hello lock", lambda: self._hello(cfg, ctx))
            check("Backups", lambda: self._backups(cfg))
            summary = {s: sum(1 for r in results if r["status"] == s) for s in ("ok", "warn", "fail")}
            self.last = {"time": time.time(), "results": results, "summary": summary}
            self.path.write_text(json.dumps(self.last, indent=1))
            if not shieldpolicy.enabled() and cfg.get("model_updates", True):
                try:
                    self.check_models(ctx)
                except Exception as e:
                    self.models = {"time": time.time(), "error": str(e)[:200], "suggestions": []}
            return self.last
        finally:
            self.running = False
            self._lock.release()

    def _chat(self, cfg, ctx):
        err = ctx["ensure_llm"](cfg)
        if err:
            return "fail", err
        r = self._llm(cfg, [{"role": "user", "content": "Reply with just the word OK."}], 8)
        return ("ok", f"answered “{r[:20]}”") if r else ("fail", "empty answer")

    def _vision(self, cfg, ctx):
        import base64
        import io
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (160, 160), (255, 255, 255))
        ImageDraw.Draw(im).ellipse([30, 30, 130, 130], fill=(220, 30, 30))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        r = self._llm(cfg, [{"role": "user", "content": [{"type": "text", "text": "What colour is the circle? One word."},
                                                         {"type": "image_url", "image_url": {"url": url}}]}], 8)
        return ("ok", f"saw “{r[:20]}”") if "red" in r.lower() else ("warn", f"answered “{r[:30]}” (expected red)")

    @staticmethod
    def _llm(cfg, messages, max_tokens) -> str:
        body = json.dumps({"model": cfg["llm_model"], "messages": messages, "max_tokens": max_tokens, "temperature": 0}).encode()
        req = urllib.request.Request(cfg["llm_url"].rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
        with shieldlocal.open_model(req, timeout=180) as r:
            return json.loads(r.read())["choices"][0]["message"]["content"].strip()

    @staticmethod
    def _embed(embedder):
        v = embedder.embed(["search_query: self check"])[0]
        return ("ok", f"{len(v)}-dimension vectors") if len(v) == 768 else ("fail", f"unexpected size {len(v)}")

    @staticmethod
    def _ocr(ctx):
        from PIL import Image, ImageDraw, ImageFont
        im = Image.new("RGB", (700, 80), (250, 250, 250))
        ImageDraw.Draw(im).text((20, 18), "Capy Space self check 2468", fill=(10, 10, 10), font=ImageFont.truetype("segoeui.ttf", 34))
        t = ctx["ocr"](im)
        return ("ok", "reads text correctly") if "2468" in t and "check" in t.lower() else ("fail", f"read “{t[:40]}”")

    @staticmethod
    def _speech():
        if sys.platform == "darwin":
            return "ok", "Speech uses the Mac's on-device recognizer."
        if shieldpolicy.enabled():
            return "warn", "Speech catalog check paused by Capy Shield."
        import warnings
        warnings.filterwarnings("ignore")
        from foundry_local_sdk import Configuration, FoundryLocalManager
        try:
            FoundryLocalManager.initialize(Configuration(app_name="MyRecall"))
        except Exception:
            pass
        shieldpolicy.require_unprotected()
        m = FoundryLocalManager.instance.catalog.get_model("nemotron-3.5-asr-streaming-0.6b")
        return ("ok", "Nemotron 3.5 ASR downloaded") if m and m.is_cached else ("fail", "speech model not downloaded")

    @staticmethod
    def _imagegen():
        import imagegen
        info = imagegen.capabilities()
        e = info["engines"]
        if not info["fast_supported"]:
            return ("ok", "Z-Image Turbo · " + info["best_device"]) if e["best"] else (
                "warn", info["setup"] or "Z-Image Turbo is unavailable.")
        missing = [k for k, v in e.items() if not v]
        return ("ok", "NPU fast + Z-Image best") if not missing else ("warn", "missing: " + ", ".join(missing))

    @staticmethod
    def _edit_models(ctx):
        d = ctx["ROOT"] / "models" / "edit"
        n = len(list(d.rglob("*.onnx"))) if d.exists() else 0
        return ("ok", f"{n} models present") if n else ("warn", "photo editing models not found")

    @staticmethod
    def _hotkeys(cfg, ctx):
        failed = ctx["hotkey_report"](cfg).get("failed") or []
        return ("ok", "all registered") if not failed else ("warn", "taken by another app: " + ", ".join(failed))

    @staticmethod
    def _helpers(cfg, ctx):
        down = [n for n in ("clicktodo", "livecaptions", "fileindex") if cfg.get(n) and not ctx["helper_alive"](n)]
        return ("ok", "all running") if not down else ("fail", "not running: " + ", ".join(down))

    @staticmethod
    def _history(ctx):
        c = sqlite3.connect(ctx["DB_PATH"], timeout=30)
        try:
            qc = c.execute("PRAGMA quick_check").fetchone()[0]
            row = c.execute("SELECT path FROM frames ORDER BY ts DESC LIMIT 1").fetchone()
            n = c.execute("SELECT count(*) FROM frames").fetchone()[0]
        finally:
            c.close()
        if qc != "ok":
            return "fail", f"database check: {qc}"
        if row:
            ctx["decrypt"]((ctx["FRAMES"] / (row[0] + "_t.bin")).read_bytes())  # raises if it can't be decrypted
        return "ok", f"{n:,} snapshots, database intact, newest decrypts"

    @staticmethod
    def _files(ctx):
        p = ctx["DATA"] / "files.db"
        if not p.exists():
            return "warn", "not indexed yet"
        c = sqlite3.connect(p, timeout=30)
        try:
            qc = c.execute("PRAGMA quick_check").fetchone()[0]
            n = c.execute("SELECT count(*) FROM files").fetchone()[0]
        finally:
            c.close()
        st = json.loads((ctx["DATA"] / "fileindex_status.json").read_text()) if (ctx["DATA"] / "fileindex_status.json").exists() else {}
        if qc != "ok":
            return "fail", f"database check: {qc}"
        age = (time.time() - st.get("updated", 0)) / 3600
        if st.get("state") != "paused" and age > 48:
            return "warn", f"{n} files, but the indexer hasn't reported for {age:.0f} h"
        return "ok", f"{n} files indexed ({st.get('state', '?')})"

    @staticmethod
    def _meetings(ctx):
        d = ctx["DATA"] / "meetings"
        files = list(d.glob("*.mtg")) if d.exists() else []
        for p in files:
            json.loads(ctx["decrypt"](p.read_bytes()))
        return "ok", f"{len(files)} meeting(s), all readable"

    @staticmethod
    def _disk():
        free = shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\").free / 1e9
        return ("ok" if free > 10 else "warn" if free > 3 else "fail"), f"{free:.0f} GB free"

    @staticmethod
    def _hello(cfg, ctx):
        a = ctx["hello"]()
        if not cfg.get("lock_with_hello", True):
            return "warn", "turned off in Preferences"
        return ("ok", "ready (face / fingerprint / PIN)") if a == "Available" else ("warn", f"not available: {a}")

    @staticmethod
    def _backups(cfg):
        import backup
        folder = Path(cfg.get("backup_folder") or backup.default_folder())
        shieldpolicy.require_local_path(folder)
        if shieldpolicy.enabled():
            for entry in folder.glob("*.mrbak"):
                shieldpolicy.require_local_path(entry)
        bs = backup.list_backups(folder)
        if not bs:
            return "warn", "no backup yet - Preferences & privacy → Backup"
        age = (time.time() - (bs[0]["created"] or 0)) / 86400
        return ("ok" if age <= 30 else "warn"), f"newest is {age:.0f} day(s) old"

    # ------------------------------------------------------------------ model updates (no downloads)
    def check_models(self, ctx) -> dict:
        shieldpolicy.require_unprotected()
        sug, seen_prev = [], set((self.models or {}).get("catalog", []))
        # 1) Foundry Local (speech): newer version of what you have, and new catalog entries
        try:
            from foundry_local_sdk import FoundryLocalManager
            cat = FoundryLocalManager.instance.catalog
            shieldpolicy.require_unprotected()
            models = cat.list_models()
            aliases = sorted(m.alias for m in models)
            for m in models:
                if m.is_cached:
                    try:
                        shieldpolicy.require_unprotected()
                        latest = cat.get_latest_version(m)
                        cur = m.id
                        lid = getattr(latest, "id", str(latest))
                        if lid and lid != cur:
                            sug.append({"source": "Foundry Local", "name": m.alias, "why": f"newer version {lid} (you have {cur})",
                                        "kind": "update"})
                    except Exception:
                        pass
            if seen_prev:
                for a in aliases:
                    if a not in seen_prev:
                        sug.append({"source": "Foundry Local", "name": a, "why": "new in the Foundry Local catalog", "kind": "new"})
        except Exception as e:
            aliases = list(seen_prev)
            sug.append({"source": "Foundry Local", "name": "-", "why": f"catalog not reachable: {e}"[:120], "kind": "error"})
        # 2) Hugging Face public search: newer builds of the models Capy Space uses
        llm_file = next(iter(sorted(Path(os.environ["USERPROFILE"], ".cache", "geniex", "models", "local").rglob("*.gguf"))), None)
        llm_date = llm_file.stat().st_mtime if llm_file else 0
        zimg = ctx["ROOT"] / "models" / "z-image" / "z_image_turbo-Q4_0.gguf"
        zdate = zimg.stat().st_mtime if zimg.exists() else 0
        for q, since, label, must in (("gemma-4-E4B gguf", llm_date, "chat/vision model (Gemma 4 E4B)", ("e4b",)),
                                      ("Z-Image", zdate, "image creation (Z-Image)", ("z-image", "z_image"))):
            for m in self._hf(q):
                mod = m.get("lastModified", "")
                ts = time.mktime(time.strptime(mod[:19], "%Y-%m-%dT%H:%M:%S")) if mod else 0
                name = m.get("id", "")
                if ts > since + 86400 and any(k in name.lower() for k in must) and "gguf" in (name.lower() + " ".join(m.get("tags", []))):
                    sug.append({"source": "Hugging Face", "name": name, "why": f"newer {label} build, updated {mod[:10]}",
                                "kind": "new", "likes": m.get("likes", 0), "downloads": m.get("downloads", 0),
                                "url": f"https://huggingface.co/{name}"})
        # strongest first, a short list
        hf = sorted((s for s in sug if s["source"] == "Hugging Face"), key=lambda s: -(s.get("downloads", 0) + 50 * s.get("likes", 0)))
        seen, hf_top = set(), []
        for s in hf:
            if s["name"] not in seen:
                seen.add(s["name"])
                hf_top.append(s)
        out = [s for s in sug if s["source"] != "Hugging Face"] + hf_top[:6]
        self.models = {"time": time.time(), "suggestions": out, "catalog": aliases}
        self.models_path.write_text(json.dumps(self.models, indent=1))
        return self.models

    @staticmethod
    def _hf(query: str) -> list[dict]:
        url = "https://huggingface.co/api/models?" + urllib.parse.urlencode(
            {"search": query, "sort": "lastModified", "direction": "-1", "limit": "25", "full": "false"})
        req = urllib.request.Request(url, headers={"User-Agent": "MyRecall-model-check"})
        with shieldpolicy.unprotected_operation(), urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())

    # ------------------------------------------------------------------ schedule
    def schedule(self, cfg, embedder, ctx, stop: threading.Event):
        """Weekly, when plugged in and you've been away from the keyboard for 5+ minutes."""
        import power
        while not stop.wait(600):
            due = not self.last or time.time() - self.last.get("time", 0) > 7 * 86400
            if due and power.mode(cfg) == "full" and ctx["idle_seconds"]() > 300:
                self.run(cfg, embedder, ctx)
