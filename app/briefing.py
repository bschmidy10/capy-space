"""Capy's morning briefing and nudges.

Briefing ("good morning", "brief me", "what's my day", "Hey Capy, good morning", or by itself the first time you open
Capy Space in the morning): your weather, headlines on your topics, what you worked on yesterday (from screen history - only while unlocked), your reminders, and a short warm intro
from Capy (Gemma on the NPU). Live data is fetched in parallel; the intro is the only model call.

Nudges (a toast from the tray, muted by Do not disturb / presenting / full screen): rain coming at home in the
next few hours, and - if you set a time - "your briefing is ready".
Nothing here sends anything about you anywhere: a forecast city is all that's fetched.
"""
from __future__ import annotations

import shieldpolicy

import collections
import json
import logging
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from osenv import profile_root

log = logging.getLogger("briefing")
STATE = profile_root() / "data" / "nudges.json"
NUDGES: collections.deque = collections.deque(maxlen=20)  # read by the tray through /api/status
_nid = [int(time.time())]
_cache: dict = {}

BRIEF_RE = re.compile(r"^\s*(?:hey,?\s+)?(?:capy(?: space)?,?\s+)?(good morning|morning|gm|brief me|morning brief(?:ing)?|daily brief(?:ing)?|"
                      r"(?:my|today'?s) briefing|what'?s (?:on )?my day|what'?s up today|catch me up)\b", re.I)
APPS = {"msedge": "Edge", "chrome": "Chrome", "firefox": "Firefox", "claude": "Claude", "explorer": "File Explorer",
        "winword": "Word", "excel": "Excel", "powerpnt": "PowerPoint", "outlook": "Outlook", "olk": "Outlook", "code": "VS Code",
        "ms-teams": "Teams", "teams": "Teams", "slack": "Slack", "zoom": "Zoom", "spotify": "Spotify", "notepad": "Notepad",
        "windowsterminal": "Terminal", "acrobat": "Acrobat", "onenote": "OneNote", "telegram": "Telegram", "discord": "Discord"}


def is_request(q: str) -> bool:
    return bool(BRIEF_RE.match(q or ""))


def app_name(exe: str) -> str:
    base = re.sub(r"(?i)\.exe$", "", exe or "")
    return APPS.get(base.lower(), base)


def _load() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(s: dict):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s), encoding="utf-8")


def nudge(title: str, text: str, kind: str = ""):
    _nid[0] += 1
    NUDGES.append({"id": _nid[0], "title": title, "text": text, "kind": kind, "t": time.time()})
    log.info("nudge: %s", kind or "note")  # not the text: it can hold your name or city


# --------------------------------------------------------------------------- the briefing

def build(cfg: dict, ctx: dict, intro: bool = True) -> dict:
    """ctx: unlocked() -> bool, day_summary() -> dict | None, reminders() -> [ {id,text} ], llm(prompt) -> str, name() -> str."""
    protected = shieldpolicy.enabled()
    if not protected:
        import websearch as w
    t0 = time.time()
    now = datetime.now()
    name = ctx["name"]() or ""
    city = cfg.get("web_home_city") or ""
    unlocked = ctx["unlocked"]()
    yesterday, reminders = None, []
    if unlocked:
        try:
            yesterday = ctx["day_summary"]()
        except Exception as e:
            log.info("day summary: %s", e)
        if ctx["unlocked"]():
            reminders = ctx["reminders"]()
        unlocked = ctx["unlocked"]()
        if not unlocked:
            yesterday, reminders = None, []
    # Saved reminders, the profile, or yesterday's records can change within the cache lifetime.
    locked_at_lookup = not unlocked
    key = (now.strftime("%Y-%m-%d %H"), locked_at_lookup, intro, protected, name, city, cfg.get("web_units", "us"),
           tuple(cfg.get("web_topics") or ()), yesterday, reminders)
    hit = _cache.get("v")
    if hit and hit[0] == key and time.time() - hit[1] < 600 and (not unlocked or ctx["unlocked"]()):
        return hit[2]
    lines, cards = [], []

    def weather():
        if not city:
            return None
        return w.weather(f"weather in {city}", city, cfg.get("web_units", "us"))

    def headlines():
        topics = (cfg.get("web_topics") or [])[:3]
        items = []
        if topics:
            for tp in topics:
                try:
                    items += [dict(i, topic=tp) for i in w.news(f"{tp} news")["cards"][0]["items"][:2]]
                except Exception:
                    pass
        else:
            try:
                items = w.news("top news")["cards"][0]["items"][:5]
            except Exception:
                pass
        return items[:6]
    feeds = () if protected else (("weather", weather), ("news", headlines))
    jobs = {k: w.POOL.submit(f) for k, f in feeds}
    res = {}
    for k, f in jobs.items():
        try:
            res[k] = f.result(timeout=12)
        except Exception as e:
            log.info("briefing %s: %s", k, e)
            res[k] = None
    wr = res.get("weather")
    if wr and wr.get("cards"):
        c = wr["cards"][0]
        cards.append(c)
        t = c["days"][0] if c.get("days") else {}
        lines.append(f"Weather in {c['place']}: {c['temp']}{c['deg']} and {c['cond'].lower()} now; today high {t.get('hi')}{c['deg']}, "
                     f"low {t.get('lo')}{c['deg']}, {t.get('rain')}% chance of rain.")
    news = res.get("news") or []
    if news:
        cards.append({"type": "news", "title": "Your topics" if cfg.get("web_topics") else "Top headlines", "items": news})
        lines.append("General news headlines (stories in the news - NOT about the user or their plans): " +
                     "; ".join(f"{i['title']} ({i['source']})" for i in news[:4]))
    public_lines = len(lines)
    unlocked = unlocked and ctx["unlocked"]()
    if unlocked:
        if yesterday and yesterday.get("apps"):
            lines.append(f"{yesterday['label']} the user mostly used " + ", ".join(f"{a} ({m} min)" for a, m in yesterday["apps"][:3]) +
                         (f"; the last thing open was “{yesterday['last']}”" if yesterday.get("last") else "") +
                         (f"; meetings: {', '.join(yesterday['meetings'])}" if yesterday.get("meetings") else "") + ".")
        if reminders:
            lines.append("Reminders: " + "; ".join(r["text"].replace("Reminder: ", "").rstrip(".") for r in reminders))
    else:
        yesterday, reminders = None, []
    hello = ("Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 18 else "Good evening") + (f", {name}" if name else "")
    out = {"hello": hello, "date": f"{now:%A, %B} {now.day}", "cards": cards, "yesterday": yesterday, "reminders": reminders,
           "locked": not unlocked, "setup": [x for x, ok in (("home city", city), ("news topics", cfg.get("web_topics"))) if not ok],
           "text": "\n".join(lines)}
    out["intro"] = ""
    personal = [x for x in lines if not x.startswith("General news")]
    if intro and personal:  # only worth a model call when there's something about *your* day
        try:
            out["intro"] = (ctx["llm"](
                "Summarize the most relevant item from this briefing in one or two plain sentences. "
                "The interface already shows the greeting. Label headlines as news. "
                "Use only the supplied facts, and omit lists and emojis:\n" + "\n".join(lines))
                or "").strip().replace("⁣", "")
        except Exception as e:
            log.info("briefing intro: %s", e)
    if unlocked and not ctx["unlocked"]():
        # The local opener may take seconds. Discard everything derived from the private inputs.
        del lines[public_lines:]
        personal = [x for x in lines if not x.startswith("General news")]
        out.update(locked=True, yesterday=None, reminders=[], text="\n".join(lines), intro="")
    if not out["intro"]:
        out["intro"] = "" if personal or lines else "No briefing items available yet."
    out["ms"] = round(1000 * (time.time() - t0))
    if out["locked"] == locked_at_lookup:
        _cache["v"] = (key, time.time(), out)
    return out


def headline(b: dict) -> str:
    """One line for a toast: weather · reminders."""
    parts = []
    for c in b["cards"]:
        if c["type"] == "weather":
            d = (c.get("days") or [{}])[0]
            parts.append(f"{c['temp']}{c['deg']} {c['cond'].lower()}, high {d.get('hi')}")
    if b.get("reminders"):
        parts.append(f"{len(b['reminders'])} reminder{'s' if len(b['reminders']) > 1 else ''}")
    return " · ".join(parts) or "Open Capy Space for your day at a glance."


# --------------------------------------------------------------------------- NPU engine watch

ENGINE_COMMIT = "e0f884d4058d7acc117eb768a0a1c5290d0a8b94"  # llama.cpp: ggml-hexagon 2.0 (faster NPU prefill + decode)
ENGINE_NAME = "ggml-hexagon 2.0"


def _gh(path: str):
    import urllib.request
    req = urllib.request.Request("https://api.github.com/" + path, headers={  # public release info only, nothing of yours is sent
        "User-Agent": "CapySpace-engine-check", "Accept": "application/vnd.github+json"})
    with shieldpolicy.unprotected_operation(), urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def installed_engine(cfg) -> dict:
    """GenieX version + the llama.cpp commit it bundles, from `geniex version`."""
    import subprocess
    out = subprocess.run([cfg["geniex_exe"], "version", "--skip-update"], capture_output=True, text=True, timeout=30,
                         creationflags=0x08000000).stdout
    v = re.search(r"CLI Version:\s*v?([\w.\-]+)", out)
    h = re.search(r"LlamaCPP Runtime Hash:\s*([0-9a-f]{6,40})", out)
    return {"version": v.group(1) if v else "", "llama": h.group(1) if h else ""}


def engine_check(cfg) -> dict:
    """Has GenieX shipped a release whose llama.cpp includes the new NPU engine? Returns what it found."""
    shieldpolicy.require_unprotected()
    have = installed_engine(cfg)
    rel = _gh("repos/qualcomm/GenieX/releases/latest")
    tag = rel.get("tag_name", "").lstrip("v")
    m = re.search(r"llama\.cpp\s*@\s*`?([0-9a-f]{6,40})", rel.get("body") or "")
    found = {"installed": have["version"], "installed_llama": have["llama"], "latest": tag,
             "latest_llama": m.group(1) if m else "", "has_engine": False, "url": rel.get("html_url", "")}
    for side in ("installed", "latest"):  # does that llama.cpp contain the engine commit?
        h = found[side + "_llama"]
        if h:
            st = _gh(f"repos/ggml-org/llama.cpp/compare/{ENGINE_COMMIT}...{h}").get("status")
            found[side + "_has_engine"] = st in ("ahead", "identical")
    found["has_engine"] = bool(found.get("latest_has_engine"))
    found["update_ready"] = found["has_engine"] and not found.get("installed_has_engine")
    return found


# --------------------------------------------------------------------------- nudges

def _update_source(cfg) -> str | None:
    """Where updates come from: config update_source, else the public repository if this copy was cloned from it."""
    if cfg.get("update_source"):
        return cfg["update_source"]
    import shutil
    import subprocess
    root = Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
    if not (root / ".git").exists():  # set up by the Windows installer: updates come from its release repository
        try:
            repo = json.loads((root / "capy-release.json").read_text(encoding="utf-8")).get("repo")
        except (OSError, ValueError, AttributeError):
            return None
        return f"https://github.com/{repo}" if isinstance(repo, str) and re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", repo) else None
    git = shutil.which("git") or str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "cmd" / "git.exe")
    try:
        origin = subprocess.run([git, "-C", str(root), "remote", "get-url", "origin"], capture_output=True, text=True,
                                timeout=15, creationflags=0x08000000).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return origin if origin.removesuffix(".git") == "https://github.com/bschmidy10/capy-space" else None


def recap_due(cfg, now, last_sent) -> bool:
    import recap
    return recap.due_now(cfg, now, last_sent)


def evening_recap(cfg, ctx) -> bool:
    """The optional end-of-day notification: Day in review is ready. On a Mac a fixed event name crosses to the app
    (which opens the page when clicked); on Windows the tray shows counts and app names, only while unlocked."""
    if cfg.get("dnd"):
        return False
    if sys.platform == "darwin":
        import activity
        return activity.allowed(cfg) and activity.announce("recap-ready")
    line = None
    if ctx.get("recap_headline") and ctx["unlocked"]():
        try:
            line = ctx["recap_headline"]()
        except Exception as e:
            log.info("recap headline: %s", type(e).__name__)
    nudge("Your day in review", (line + " " if line else "") + "Open Capy Space › Day in review to see it.", "recap")
    return True


def nudge_loop(get_cfg, make_ctx, idle_seconds, stop: threading.Event):
    """Every few minutes: rain coming at home, and the briefing toast."""
    import websearch as w
    stop.wait(60)
    st = _load()
    while not stop.is_set():
        try:
            cfg = get_cfg()
            if cfg.get("nudges", True):
                now = datetime.now().astimezone()
                city = cfg.get("web_home_city")
                today = now.strftime("%Y-%m-%d")
                if city and not shieldpolicy.enabled() and st.get("rain") != today and 6 <= now.hour <= 20:
                    c = (w.weather(f"weather in {city}", city, cfg.get("web_units", "us")) or {}).get("cards", [{}])[0]
                    for h in (c.get("hours") or [])[:2]:  # the next ~4 hours
                        if (h.get("rain") or 0) >= 60:
                            wet = "Snow" if "❄" in (h.get("icon") or "") or "🌨" in (h.get("icon") or "") else "Rain"
                            nudge(f"{wet} coming in {c.get('place', city).split(',')[0]}", f"{wet} likely around {h['h']} "
                                  f"({h['rain']}% chance). Maybe grab an umbrella.", "weather")
                            st["rain"] = today
                            break
                bt = cfg.get("briefing_time") or ""
                if re.fullmatch(r"\d{1,2}:\d{2}", bt) and st.get("brief") != today:
                    hh, mm = map(int, bt.split(":"))
                    due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                    if due <= now <= due + timedelta(hours=3) and idle_seconds() < 600:  # you're at the PC
                        b = build(cfg, make_ctx(), intro=False)
                        nudge(f"{b['hello']} ☀️", headline(b) + " - say “good morning” to Capy for the full briefing.", "briefing")
                        st["brief"] = today
                if recap_due(cfg, datetime.now(), st.get("recap")) and idle_seconds() < 600:  # you're at the computer
                    st["recap"] = today
                    evening_recap(cfg, make_ctx())
                if not shieldpolicy.enabled() and cfg.get("engine_watch", True) and st.get("engine") != today:  # once a day: faster NPU engine out yet?
                    st["engine"] = today
                    try:
                        e = engine_check(cfg)
                        if e["update_ready"] and st.get("engine_told") != e["latest"]:
                            nudge("Faster NPU engine is out ⚡", f"GenieX v{e['latest']} includes {ENGINE_NAME} (faster answers "
                                  f"on the NPU). You have v{e['installed']}. Ask Claude to install it for Capy.", "engine")
                            st["engine_told"] = e["latest"]
                        log.info("engine check: %s", e)
                    except Exception as ex:
                        log.info("engine check failed: %s", ex)
                if not shieldpolicy.enabled() and _update_source(cfg) and st.get("update") != today:  # once a day: new Capy Space version?
                    st["update"] = today
                    try:
                        import subprocess
                        shieldpolicy.require_unprotected()
                        r = subprocess.run(["pwsh", "-NoProfile", "-File", str(Path(os.environ["LOCALAPPDATA"]) / "MyRecall" / "update.ps1"),
                                            "-Check"], capture_output=True, text=True, timeout=120, creationflags=0x08000000)
                        u = json.loads((r.stdout or "{}").strip().splitlines()[-1] or "{}")
                        if u.get("available") and st.get("update_told") != u.get("changes"):
                            nudge("Capy Space update available", f"{u['new']} change(s): " + "; ".join(u.get("changes") or [])[:160]
                                  + ". Run update.ps1 to install (it asks first, and rolls back if anything fails).", "update")
                            st["update_told"] = u.get("changes")
                    except Exception as ex:
                        log.info("update check failed: %s", type(ex).__name__)
                _save(st)
        except Exception:
            log.exception("nudges")
        stop.wait(240)
