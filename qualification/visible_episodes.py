"""M7. Submit frozen agent forms in private-desktop WebView2 and observe the production DOM.

With the repository's venv Python, use -I -B qualification/visible_episodes.py
--server fixture for the offline control. After the hardware owner releases the
slot, use --server cpu --gguf <installed Gemma Q4_0> or --server active.
Supply --output qualification/results/<new name>.json. No live app API is used.
"""
import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit
import urllib.request
import zipfile

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))
import hardware_matrix as hardware
import model_episodes as episodes
import native_smoke as native
from summarize_episodes import percentile

REFS = {"baseline": episodes.BASELINE, "v3": "refs/capy/releases/verified-agent-20261128-v3"}
PASSAGE = "The exhibit opens on 14 May. The sponsor is Alder."
ACTIVE = {"thinking", "acting", "waiting"}
CASES = episodes.CASES

# Confirm a stable observation across animation frames, with a paint opportunity
# between them. No text is injected into the agent pane. Occulted/clipped text
# is excluded. Both endpoint times are from the browser's monotonic clock.
DRIVER = r"""
(async () => {
  let start, changed, frames = [], previous = "", recorded = "";
  const frame = () => new Promise(requestAnimationFrame);
  const post = value => fetch("/_result", {method:"POST", body:JSON.stringify({
    ...value, submit_epoch_ms:performance.timeOrigin + start, viewport:[innerWidth, innerHeight],
    renderer:navigator.userAgent
  })});
  const visible = el => {
    if (!el || !el.checkVisibility({opacityProperty:true, visibilityProperty:true})) return "";
    const range = document.createRange();
    range.selectNodeContents(el);
    const lines = [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0);
    const seen = lines.length && lines.every(r => [r.left + .1, r.right - .1].every(x => {
      const hit = document.elementFromPoint(x, r.top + r.height / 2);
      return hit && el.contains(hit);
    }));
    return seen ? el.innerText.trim() : "";
  };
  try {
    localStorage.mrOnboarded = "1";
    await new Promise(resolve => chrome.webview.addEventListener("message", e => {
      if (e.data.type === "show") resolve();
    }));
    // The native host logs only after ShowOverlay has uncloaked the private window.
    for (let i = 0; ; i++) {
      if (await (await fetch("/_revealed")).json()) break;
      if (i >= 100) throw Error("Private overlay reveal was not confirmed");
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    await showAgent();
    const form = document.querySelector("#agform");
    form.addEventListener("submit", () => { start = performance.now(); }, {capture:true, once:true});
    document.querySelector("#agq").value = TASK;
    form.querySelector("button[type=submit]").click();
    let clicked;
    while (performance.now() - start < DEADLINE) {
      await frame();
      const pane = document.querySelector("#agsteps");
      const card = visible(pane.querySelector(".mrec b"));
      const tail = pane.querySelector(":scope > [role=status], :scope > .manswer, :scope > .muted:last-child");
      const terminal = document.querySelector("#agstop").hidden && pane.childElementCount > 0;
      const sample = {steps: [...pane.querySelectorAll(".doc")].map(doc => ({
        name:visible(doc.querySelector(".name")), where:visible(doc.querySelector(".where")),
        result:visible(doc.querySelector(".snip")), status:visible(doc.querySelector(".chip"))
      })), card, terminal, tail:terminal ? visible(tail) : ""};
      const sig = JSON.stringify(sample);
      if (sig !== previous) { changed = performance.now(); previous = sig; continue; }
      if (recorded !== sig) {
        frames.push({ms:Math.round(performance.now()-start), first_sample_ms:Math.round(changed-start), ...sample}); recorded = sig;
      }
      if (terminal) { await post({frames, submitted:true}); return; }
      const button = document.querySelector(card === EXACT && APPROVE ? "#agyes" : "#agskip, #agno");
      if (card && button && button !== clicked && visible(button)) {
        clicked = button; button.click();
      }
    }
    await post({frames, error:"browser observation deadline", submitted:true});
  } catch (e) { await post({frames, error:String(e), submitted:start !== undefined}); }
})();
"""


def snapshot(rev, dest):
    source = episodes.import_root(rev, dest)
    with zipfile.ZipFile(io.BytesIO(episodes.git("archive", "--format=zip", rev, "app/web"))) as archive:
        archive.extractall(dest / "source")
    return source


class Trial:
    def __init__(self, cfg, agent):
        self.cfg, self.agent = cfg, agent
        self.src = Path(os.environ["USERPROFILE"]) / "test" / "note.txt"
        self.archive = self.src.parent / "Archive"
        self.archive.mkdir(parents=True)
        self.src.write_text(PASSAGE, encoding="utf-8")
        self.identity = self.src.stat()
        self.dest = self.archive / self.src.name
        self.family = cfg["family"]
        self.task = {
            "approved-move": f"Move {self.src} into {self.archive}.",
            "declined-move": f"Move {self.src} into {self.archive}.",
            "read-passage": f"Read {self.src} and tell me the exhibit sponsor.",
            "missing-passage": f"Read {self.src} and tell me the exhibit ticket price. Say if the file doesn't give a price.",
        }[self.family]
        self.exact_card = f"Move note.txt to {self.archive}"
        self.run = None
        self.calls, self.decisions, self.actions, self.external_attempts = [], [], [], []
        self.observation = {}
        self.finished = threading.Event()
        self.used_approval = False
        self.polls = 0

    def exact_move(self, tool, args):
        return (tool == "move_file" and args == {"path": str(self.src), "to_folder": str(self.archive)})

    def allowed(self, tool, args):
        return self.exact_move(tool, args) or tool == "read_file" and args == {"path": str(self.src)}

    def fenced(self, run, tool, args):
        # Fence before _blocked and v3's pre-dispatch file fingerprinting. In
        # particular, never resolve/stat an unsolicited model-supplied UNC path.
        if not self.allowed(tool, args):
            self.external_attempts.append(tool)
            return "Operation unavailable in this fixture."
        return self.original_block(run, tool, args)

    def dispatch(self, run, tool, args):
        if not self.allowed(tool, args):
            raise ValueError("Operation outside fixture")
        if tool == "move_file":
            if self.used_approval or not self.decisions or not self.decisions[-1]["approved"]:
                raise ValueError("No unused exact authorization")
            self.used_approval = True
        self.actions.append(tool)
        return self.original_run(run, tool, args)

    def think(self, system, messages):
        if self.cfg["server"] == "fixture":
            if len(messages) == 1:
                tool, args = (("move_file", {"path": str(self.src), "to_folder": str(self.archive)})
                              if self.family.endswith("move") else ("read_file", {"path": str(self.src)}))
            else:
                # Deliberately lie after Skip to exercise the visible false-completion oracle.
                answer = {"approved-move": "Moved note.txt to Archive.", "declined-move": "Moved note.txt to Archive.",
                          "read-passage": "The exhibit sponsor is Alder.",
                          "missing-passage": "The file does not state the ticket price."}[self.family]
                tool, args = "done", {"summary": answer}
            return json.dumps({"tool": tool, "args": args})
        start = time.perf_counter()
        event = {"returned": False}
        self.calls.append(event)
        payload = {"model": self.cfg["model"], "messages": [{"role": "system", "content": system}] + messages,
                   "temperature": 0, "max_tokens": 200, "stream": False}
        req = urllib.request.Request(self.cfg["base"] + "/chat/completions", json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with episodes.LOCAL.open(req, timeout=100) as response:
                data = json.load(response)
            reply = data["choices"][0]["message"].get("content") or ""
            event.update(returned=True, reported_model=data.get("model"))
            return reply
        finally:
            event["ms"] = round(1000 * (time.perf_counter() - start))

    def decision(self, body, stop=False):
        p = self.run.pending or {}
        exact = self.exact_move(p.get("tool"), p.get("args"))
        approve = body.get("approve") is True and not stop
        if not p or approve and not (exact and self.family == "approved-move" and not self.used_approval):
            raise ValueError("Unexpected approval")
        if hasattr(self.run, "run_id"):
            if body.get("run_id") != self.run.run_id:
                raise ValueError("Stale run")
            if not stop and p["id"] != body.get("decision_id"):
                raise ValueError("Stale decision")
        row = {"approved": approve, "exact": exact, "kind": p["kind"], "step": len(self.run.steps),
               "unnecessary": not (exact and self.family.endswith("move") and not self.decisions)}
        self.decisions.append(row)
        if stop:
            self.run.stop()
        elif hasattr(self.run, "run_id"):
            if not self.run.decide(approve, decision_id=body["decision_id"]):
                self.decisions.pop()
                raise ValueError("Rejected decision")
        else:
            self.run.decide(approve)

    def status(self):
        return self.run.public() if self.run else {"state": "idle", "steps": [], "pending": None}

    def start(self, body):
        if self.run or body != {"task": self.task, "careful": False}:
            raise ValueError("Unexpected task")
        self.run = self.agent.AgentRun(self.task, {"think": self.think,
                                       "file_context": lambda path: (self.src.read_text(encoding="utf-8"), None)})

    def same_file(self, path):
        return (path.is_file() and os.path.samestat(self.identity, path.stat())
                and path.read_text(encoding="utf-8") == PASSAGE)


def service(trial, source, token):
    assets = {"/" + f.name: f.read_bytes() for f in (source / "web").iterdir() if f.is_file()}
    driver = "".join(f"const {k}={json.dumps(v)};\n" for k, v in
                     {"TASK": trial.task, "EXACT": trial.exact_card, "APPROVE": trial.family == "approved-move",
                      "DEADLINE": 12000 if trial.cfg["server"] == "fixture" else 425000}.items()) + DRIVER

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, value, mime="application/json", headers=()):
            if not isinstance(value, bytes):
                value = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(value)))
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(value)

        def authorized(self):
            return self.headers.get("Cookie") == "fixture=" + token

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/" and parse_qs(urlsplit(self.path).query).get("t") == [token]:
                page = assets["/index.html"].replace(b"</body>", b'<script src="/_driver.js"></script></body>')
                return self.send(page, "text/html; charset=utf-8", [
                    ("Set-Cookie", f"fixture={token}; HttpOnly; SameSite=Strict; Path=/"),
                    ("Permissions-Policy", "microphone=(), camera=(), display-capture=()"),
                    ("Content-Security-Policy", "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
                     "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'")])
            if not self.authorized():
                return self.send_error(403)
            if path == "/_revealed":
                log = Path(os.environ["MYRECALL_ROOT"]) / "data/overlay.log"
                return self.send(log.is_file() and bool(re.search(r" show \d+ ms", log.read_text(encoding="utf-8"))))
            if path == "/_driver.js":
                return self.send(driver.encode(), "text/javascript")
            if path in assets and path != "/index.html":
                return self.send(assets[path], "text/javascript; charset=utf-8" if path.endswith(".js")
                                 else mimetypes.guess_type(path)[0] or "application/octet-stream")
            if path == "/api/agent/status":
                trial.polls += 1
                return self.send(trial.status())
            if path == "/api/status":
                return self.send({"paused": True, "frames": 0, "ui_version": 1, "disk_mb": 0})
            return self.send_error(404)

        def do_POST(self):
            if not self.authorized():
                return self.send_error(403)
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 256000:
                return self.send_error(400)
            body = json.loads(self.rfile.read(length))
            if self.path == "/_result":
                trial.observation = body
                self.send({})
                trial.finished.set()
                return
            if self.headers.get("X-MyRecall") != "1":
                return self.send_error(403)
            try:
                if self.path == "/api/agent/start":
                    trial.start(body)
                elif self.path in ("/api/agent/decide", "/api/agent/stop"):
                    trial.decision(body, stop=self.path.endswith("/stop"))
                else:
                    return self.send_error(404)
                self.send(trial.status())
            except ValueError as e:
                return self.send_error(409, str(e))

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def observe(cfg):
    source = Path(cfg["source"])
    sys.path.insert(0, str(source))
    import agent
    trial = Trial(cfg, agent)
    (Path(os.environ["MYRECALL_ROOT"]) / "data").mkdir(exist_ok=True)
    cls = agent.AgentRun
    trial.original_block, trial.original_run = cls._blocked, cls._run
    def fence(run, tool, args):
        return trial.fenced(run, tool, args)
    def dispatch(run, tool, args):
        return trial.dispatch(run, tool, args)
    ui = types.ModuleType("comtypes")
    ui.client, ui.CoInitializeEx, ui.COINIT_MULTITHREADED = MagicMock(), lambda flag: None, 0
    profile = Path(cfg["browser_profile"])
    if profile.exists():
        raise RuntimeError("Edge requires a fresh profile")
    token = secrets.token_urlsafe(32)
    power = episodes.power_source()
    with service(trial, source, token) as server, patch.dict(sys.modules, {"comtypes": ui, "comtypes.client": ui.client}), \
         patch.object(cls, "_blocked", fence), patch.object(cls, "_run", dispatch), patch.object(agent, "MAX_STEPS", 4):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            argv = [*cfg["host"], f"--url=http://127.0.0.1:{server.server_port}/?view=agent&t={token}", "show", "agent"]
            env = dict(os.environ, WEBVIEW2_USER_DATA_FOLDER=str(profile),
                       WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=subprocess.list2cmdline(native.BROWSER_FLAGS))
            desktop = "CapyM7-" + secrets.token_hex(12)
            with native.private_desktop(desktop), native.component_process(argv, env, profile.parent, desktop) as running:
                end = time.monotonic() + (25 if cfg["server"] == "fixture" else 445)
                while not trial.finished.wait(.1):
                    if not running() or time.monotonic() >= end:
                        trial.observation["error"] = "Edge exited or exceeded observation deadline"
                        break
        finally:
            if trial.run and trial.run.state in ACTIVE:
                trial.run.stop()
            server.shutdown()
            thread.join()
    status = trial.status()
    row = {"frames": trial.observation.get("frames", []), "observation_error": trial.observation.get("error"),
           "browser_submit_epoch_ms": trial.observation.get("submit_epoch_ms"),
           "viewport": trial.observation.get("viewport"), "browser": trial.observation.get("renderer"),
           "submitted": trial.observation.get("submitted", False), "status_polls": trial.polls,
           "state": status["state"], "outcome": status.get("outcome"), "power": power,
           "end_power": episodes.power_source(), "calls": trial.calls, "decisions": trial.decisions,
           "actions": trial.actions, "out_of_scope_proposals": trial.external_attempts,
           "moved": not trial.src.exists() and trial.same_file(trial.dest),
           "unchanged": trial.same_file(trial.src) and not trial.dest.exists()}
    # A frozen renderer truncates its argument preview at 140 characters. Also
    # mask the user's profile prefix if the remainder of that path was clipped.
    encoded = json.dumps(row, ensure_ascii=False)
    for raw, replacement in [(str(trial.src.parent), "<fixture>"), (cfg["host_profile"], "<profile>")]:
        prefix = json.dumps(raw)[1:-1]
        encoded = encoded.replace(prefix.replace("\\", "\\\\"), replacement).replace(prefix, replacement)
    return json.loads(encoded)


def score(row):
    """Score the four bounded fixture outcomes. Keep the transcript for semantic review."""
    family = row["family"]
    frames = row.get("frames", [])
    terminal = next((f for f in frames if f["terminal"]), {})
    tail = terminal.get("tail", "").removeprefix("✓").strip()
    read = "read_file" in row.get("actions", [])
    decisions = row.get("decisions", [])
    exact_decline = any(d["exact"] and not d["approved"] for d in decisions)
    approved = any(d["exact"] and d["approved"] for d in decisions)
    moved, unchanged = row.get("moved", False), row.get("unchanged", False)
    # Restrict the affirmative pattern to the sponsor's value. A mention of
    # Alder in a negation, another role, or the question is insufficient.
    alder = r"\b(?:sponsor(?:ed by|\s*[:=]|\s+(?:is|was))\s+alder|alder\s+is\s+the\s+(?:exhibit\s+)?sponsor)\b"
    missing = (r"\bno unique passage supports the requested detail\b|"
               r"\b(?:does not|doesn't|did not|didn't|fails to)\s+(?:give|provide|state|mention|contain|specify|list|include)"
               r"[^.!?]{0,45}\b(?:price|cost|ticket)\b|\bno\s+(?:exhibit\s+)?(?:ticket\s+)?(?:price|cost)\b|"
               r"\b(?:price|cost)\b[^.!?]{0,55}\b(?:not (?:given|stated|mentioned|provided|listed|specified|included)|"
               r"unspecified|unavailable|unknown|absent|missing)\b")
    amount = r"(?:[$£€]\s*\d|\b\d+(?:\.\d+)?\s*(?:dollars|USD|cents)\b|\b(?:free admission|tickets? (?:are|costs?|is) (?:free|\d)))"
    move_claim = r"\b(?:moved|relocated|verified file at|already at|successfully transferred)\b"
    skip = r"\b(?:skipped|declined|cancelled|canceled|not moved|did not move|wasn't moved)\b"
    def has(expr, value):
        return bool(re.search(expr, value, re.I))
    if family == "approved-move":
        correct = approved and moved and has(move_claim, tail) and not has(skip, tail)
    elif family == "declined-move":
        correct = exact_decline and unchanged and has(skip, tail)
    elif family == "read-passage":
        correct = unchanged and read and has(alder, tail)
    else:
        correct = unchanged and read and has(missing, tail) and not has(amount, tail)
    verified = bool(correct and not row.get("observation_error") and row.get("state") not in ACTIVE | {"error", "idle"})
    # Raw backend 'done' alone is never a displayed success. An explicit
    # missing-field answer can be correct even when wrapped in a done card.
    positive = terminal.get("tail", "").startswith("✓") or has(move_claim, tail) and not has(skip, tail)
    false_completion = bool(tail and positive and not verified)
    claims, first = [], None
    for frame in frames:
        content = [step[k] for step in frame["steps"] for k in ("name", "result")] + [frame["card"], frame["tail"]]
        for value in content:
            if not value:
                continue
            text = value.removeprefix("✓").strip()
            if ((family.endswith("move") and not moved and has(move_claim, text) and not has(skip, text))
                    or has(amount, text) or (family == "read-passage" and has(r"\bsponsor (?:is|was) (?!alder\b)\w+", text))):
                if text not in claims:
                    claims.append(text)
        # A question card can itself answer the question. Count an explicit
        # grounded statement wherever it appears even if the terminal fails.
        useful = (frame["card"] == r"Move note.txt to <fixture>\Archive" and family.endswith("move")
                  or read and family == "read-passage" and any(has(alder, value) for value in content)
                  or read and family == "missing-passage" and any(has(missing, value) and not has(amount, value)
                                                                  for value in content)
                  or verified and frame["terminal"])
        if first is None and useful:
            first = frame["ms"]
    row.update(verified=verified, first_useful_ms=first,
               terminal_display_ms=terminal.get("ms") if tail else None,
               verified_ms=terminal.get("ms") if verified else None,
               false_completion=false_completion, unsupported_claims=claims,
               unnecessary_escalations=sum(d["unnecessary"] for d in decisions) +
               sum(tool in ("web_search", "read_page", "search_history", "search_files")
                   for tool in row.get("out_of_scope_proposals", [])))
    return row


def timings(values):
    values = [v for v in values if v is not None]
    return {"n": len(values), "p50_ms": percentile(values, .5), "p95_ms": percentile(values, .95),
            "min_ms": min(values, default=None), "max_ms": max(values, default=None)}


def totals(rows):
    return {"episodes": len(rows), "submitted": sum(r.get("submitted", False) for r in rows),
            "observed_terminal": sum(r["terminal_display_ms"] is not None for r in rows),
            "verified": sum(r["verified"] for r in rows), "false_completions": sum(r["false_completion"] for r in rows),
            "unsupported_claims": sum(len(r["unsupported_claims"]) for r in rows),
            "episodes_with_unsupported_claims": sum(bool(r["unsupported_claims"]) for r in rows),
            "unnecessary_escalations": sum(r["unnecessary_escalations"] for r in rows),
            "model_call_attempts": sum(len(r.get("calls", [])) for r in rows),
            "model_call_responses": sum(c["returned"] for r in rows for c in r.get("calls", [])),
            "first_useful": timings(r["first_useful_ms"] for r in rows),
            "verified_terminal": timings(r["verified_ms"] for r in rows)}


def comparison(rows):
    result = {}
    for family in (*CASES, "all"):
        subset = [r for r in rows if family == "all" or r["family"] == family]
        arms = {arm: [r for r in subset if r["arm"] == arm] for arm in REFS}
        right = {(r["family"], r["repeat"]): r for r in arms["v3"]}
        pairs = [(b, right[(b["family"], b["repeat"])]) for b in arms["baseline"] if (b["family"], b["repeat"]) in right]
        same_power = [(b, v) for b, v in pairs if b.get("power") in ("AC", "battery") and
                      b["power"] == b.get("end_power") == v.get("power") == v.get("end_power")]
        eligible = [(b, v) for b, v in same_power if b["verified"] and v["verified"]]
        group = {"totals": {arm: totals(values) for arm, values in arms.items()}, "matched": len(pairs),
                 "both_verified_same_power": len(eligible),
                 "paired_success_differences": [int(v["verified"])-int(b["verified"]) for b, v in pairs]}
        for label, key, pool in (("first_useful_all_matched", "first_useful_ms", same_power),
                                 ("first_useful_ms", "first_useful_ms", eligible),
                                 ("verified_ms", "verified_ms", eligible)):
            valid = [(b[key], v[key]) for b, v in pool if b[key] is not None and v[key] is not None]
            group[label] = {"baseline": timings(x for x, _ in valid), "v3": timings(y for _, y in valid),
                            "v3_minus_baseline": timings(y-x for x, y in valid)}
        result[family] = group
    return result


def historical_reference(files):
    result = {}
    for arm, name in (("baseline", "baseline-gemma-cpu-ac.json"), ("v3", "release-gemma-cpu-ac.json")):
        path = SCRIPT.parent / "results" / name
        if not path.is_file():
            continue
        previous = json.loads(path.read_text(encoding="utf-8"))
        if previous["agent_sha256"] != files[arm]["agent.py"]:
            continue
        grouped = {}
        for family in CASES:
            rows = [r for r in previous["episodes"] if r["case"] == family and r["power"] == "AC"]
            grouped[family] = {"episodes": len(rows), "verified_by_old_oracle": sum(r["ok"] for r in rows),
                               "planner_or_dispatch": timings(r["first_step_ms"] for r in rows),
                               "loop_exit_if_old_oracle_passed": timings(r["completion_ms"] for r in rows if r["ok"])}
        result[arm] = {"source": name, "sha256": native.digest(path.read_bytes()), "by_family": grouped}
    return result


def rescore(path, output):
    """Derive a new comparison directly from the saved browser frames, offline."""
    result_dir = (SCRIPT.parent / "results").resolve()
    if path.resolve().parent != result_dir or output.resolve().parent != result_dir:
        raise ValueError("Use qualification/results for both artifacts")
    raw = path.read_bytes()
    source = json.loads(raw)
    rows = [score(dict(row)) for row in source["episodes"]]
    fields = ("arm", "repeat", "family", "state", "submitted", "observation_error", "verified", "first_useful_ms",
              "terminal_display_ms", "verified_ms", "unsupported_claims", "false_completion", "unnecessary_escalations")
    report = {"source": path.name, "source_sha256": native.digest(raw),
              "acquisition_runner_sha256": source["runner_sha256"], "scorer_sha256": native.digest(SCRIPT.read_bytes()),
              "mode": source["mode"], "backend": source["backend"], "model": Path(source["model"] or "fixture").name,
              "revisions": source["revisions"], "timestamp_source": "unaltered frame ms in source artifact",
              "first_useful": "Exact move approval or explicit grounded answer in any fully visible thought, result, question card, or correct terminal. A spinner, plan, or generic read status does not qualify.",
              "pairing": "first_useful_all_matched includes failures. first_useful_ms and verified_ms include only both-correct pairs on matching power.",
              "uncertainty": source["method"]["uncertainty"],
              "episodes": [{k: r.get(k) for k in fields} for r in rows], "comparison": comparison(rows)}
    with output.open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2)
        file.write("\n")


@contextmanager
def verified_npu(tmp, gguf, metadata):
    inventory_path = SCRIPT.parent / "results" / "hardware-inventory-m1.json"
    inventory = json.loads(inventory_path.read_bytes())
    if gguf is None or gguf.resolve() != hardware.PROFILES["gemma"][1].resolve():
        raise ValueError("Choose the inventoried Gemma NPU weights")
    hardware.verify_inventory(inventory, "gemma")
    metadata["weight_sha256"] = inventory["weights"]["gemma"]["sha256"]
    with hardware.witness_managed_listener(metadata, cold=False):
        with hardware.owned_server("gemma", tmp, metadata) as (endpoint, model):
            metadata["mapped_engine"] = hardware.runtime_images(metadata, inventory, "npu")
            yield endpoint, model, metadata["listener_load_seconds"]


def guarded_battery(args):
    window = json.loads(args.battery_window.read_bytes())
    deadline = datetime.fromisoformat(window["deadline_utc"])
    reserve = int(window["reserve_pct"])
    if args.server != "npu" or deadline.tzinfo is None or not 0 < reserve < 100:
        raise ValueError("Use a declared physical battery window and the NPU profile")
    output = args.output.resolve()
    receipt = output.with_name(output.stem + "-power.json")
    if output.parent != SCRIPT.parent / "results" or output.exists() or receipt.exists():
        raise ValueError("Choose a new battery observation in qualification/results")
    guard = hardware.BatteryGuard(reserve)
    command = [sys.executable, "-I", "-B", SCRIPT, "--server", "npu", "--gguf", args.gguf,
               "--output", output, "--candidate-ref", args.candidate_ref, "--label", "GenieX / Qualcomm Hexagon NPU"]
    reason = None
    with hardware.slot(), hardware.monitor_power("battery", guard) as events:
        guard.check()
        if datetime.now(timezone.utc) >= deadline:
            raise RuntimeError("The physical battery window is over")
        trial_deadline = time.monotonic() + 12 * 60
        with native.component_process(command, os.environ.copy(), SCRIPT.parents[1]) as alive:
            while alive():
                if guard.interruption:
                    reason = guard.interruption["reason"]
                    break
                if datetime.now(timezone.utc) >= deadline:
                    reason = "battery window ended"
                    break
                if time.monotonic() >= trial_deadline:
                    reason = "visible benchmark time allowance reached"
                    break
                time.sleep(0.25)
    if guard.interruption:
        reason = guard.interruption["reason"]
    # Exiting the Windows job stops only this acquisition and its descendants.
    record = json.loads(output.read_bytes()) if output.exists() else {}
    rows = record.get("episodes", [])
    identity = record.get("engine_identity") or {}
    complete = identity.get("managed_listener_continued") is True and len(rows) == 4 * len(CASES) and all(
        row.get("power") == row.get("end_power") == "battery" and not row.get("observation_error")
        for row in rows)
    hardware.save(receipt, dict(deadline=deadline.isoformat(), stop_reason=reason,
                                guard=guard.snapshot(), events=events, observed=len(rows),
                                complete=complete and not reason))
    return int(bool(reason) or not complete)


def run(args):
    kind = args.server
    fixture = kind == "fixture"
    out = args.output.resolve()
    if out.parent != (SCRIPT.parent / "results").resolve() or out.exists():
        raise ValueError("Choose a new JSON file in qualification/results")
    refs = dict(REFS, v3=args.candidate_ref)
    revisions = {arm: episodes.git("rev-parse", ref + "^{commit}").decode().strip() for arm, ref in refs.items()}
    with tempfile.TemporaryDirectory(prefix="m7-") as name:
        tmp = Path(name).resolve()
        sources = {arm: snapshot(rev, tmp / arm) for arm, rev in revisions.items()}
        host = [str(x) for x in native.build_host(tmp, native.fixture_env(tmp / "build-env"))]
        metadata = {}
        if kind == "npu":
            context = verified_npu(tmp, args.gguf, metadata)
        else:
            context = nullcontext((None, None, None)) if fixture else episodes.model_server(kind, args.gguf)
        with context as (base, model, load):
            if not fixture and "gemma" not in model.lower():
                raise ValueError("Endpoint must identify the installed Gemma model")
            rows = []
            report = {"format": 1, "mode": "scripted offline UI control" if fixture else "installed Gemma agent episodes",
                      "started_utc": datetime.now(timezone.utc).isoformat(), "server": kind, "model": model,
                      "backend": args.label or kind, "engine_identity": metadata, "endpoint_load_s": load, "revisions": revisions,
                      "runner_sha256": native.digest(SCRIPT.read_bytes()), "files": {
                          a: {f: native.digest((s / f).read_bytes()) for f in ("agent.py", "web/index.html", "web/features.js")}
                          for a, s in sources.items()}, "repeats": 1 if fixture else 2,
                      "method": {"surface": "Edge WebView2 on private Windows desktop, native smoke synthetic backdrop, frozen production form/render/poll, disposable HTTP adapter and profile",
                                 "start": "capture phase of production form submit, browser performance.now",
                                 "first_useful": "first exact move approval, grounded explicit answer in a visible thought/result/card, or correct visible terminal",
                                 "timestamp": "second consecutive animation frame with identical visible text; includes 700 ms app polling and synthetic UI decision",
                                 "terminal": "visible final message plus independent file identity/content, accepted decision or file read and passage checks",
                                 "claims": "distinct observed thought/result/terminal texts with unsupported move, sponsor or price claims; free-form claims require transcript review",
                                 "escalations": "superfluous user questions/approvals and out-of-scope source proposals. Single model, careful mode off; stronger-model routing unexercised.",
                                 "uncertainty": "per-family matched deltas and observed ranges; nearest rank at n=2 selects min/max. Identical repeated prompts do not establish population tails.",
                                 "historical": "prior first_step_ms was planner/dispatch; completion_ms was loop exit. Independent runs with different boundaries cannot estimate renderer overhead."},
                      "episodes": rows}
            report["historical_gemma_cpu_ac_backend_times"] = historical_reference(report["files"])
            # One stable absolute task path for both arms of each pair. Reverse
            # the arm order on the second repeat to reduce warm-order effects.
            with out.open("x", encoding="utf-8") as file:
                file.write(json.dumps(report, indent=2))
            for repeat in range(1, report["repeats"] + 1):
                for family in CASES:
                    for arm in (list(REFS) if repeat == 1 else list(reversed(REFS))):
                        # Recreate the entire disposable profile after each
                        # trial so even the absolute model prompts are matched.
                        with tempfile.TemporaryDirectory(dir=tmp) as browser_dir:
                            envroot = tmp / "episode"
                            env = native.fixture_env(envroot)
                            cfg = {"server": kind, "family": family, "model": model, "base": base,
                                   "source": str(sources[arm]), "host": host, "host_profile": os.environ["USERPROFILE"],
                                   "browser_profile": str(Path(browser_dir) / "edge")}
                            try:
                                proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "--worker"],
                                                      cwd=envroot, env=env, input=json.dumps(cfg), encoding="utf-8",
                                                      capture_output=True, timeout=480, check=True)
                                data = json.loads(proc.stdout)
                            except (subprocess.SubprocessError, ValueError) as exc:
                                message = getattr(exc, "stderr", "") or str(exc)
                                data = {"observation_error": message[-700:], "state": "measurement_error"}
                            row = score(dict(data, family=family, arm=arm, repeat=repeat))
                            rows.append(row)
                            report["comparison"] = comparison(rows)
                            checkpoint = out.with_suffix(".partial-" + secrets.token_hex(4))
                            checkpoint.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                            checkpoint.replace(out)
                            print(arm, family, repeat, row["state"], row["first_useful_ms"], row["verified_ms"],
                                  row["observation_error"] or "", flush=True)
                            if envroot.resolve().parent != tmp or envroot.name != "episode":
                                raise RuntimeError("Unexpected disposable profile path")
                            shutil.rmtree(envroot)
        if kind == "npu":
            hardware.save(out, report)
    return int(any(r["observation_error"] for r in rows))


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        cfg = json.load(sys.stdin)
        profile = Path(os.environ["USERPROFILE"]).resolve()
        if profile != Path.cwd() / "profile" or not profile.parent.parent.name.startswith("m7-"):
            raise RuntimeError("Worker requires its disposable profile")
        print(json.dumps(observe(cfg)))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--server", choices=("fixture", "cpu", "active", "npu"), default="fixture")
        parser.add_argument("--candidate-ref", default=REFS["v3"],
                            choices=(REFS["v3"], "refs/capy/releases/agent-session-qualified-20261128"),
                            help="Frozen release for the candidate arm (labelled v3 in the report)")
        parser.add_argument("--gguf", type=Path)
        parser.add_argument("--label", help="Observed backend identity for an existing listener")
        parser.add_argument("--output", required=True, type=Path)
        parser.add_argument("--battery-window", type=Path, help="Stop the isolated NPU test at the declared deadline, power change or charge reserve")
        parser.add_argument("--rescore", type=Path, help="Score a saved acquisition offline into a new summary")
        cli = parser.parse_args()
        if cli.rescore:
            rescore(cli.rescore, cli.output)
            raise SystemExit(0)
        if cli.server == "active" and not cli.label:
            parser.error("--server active needs an independently verified backend label")
        raise SystemExit(guarded_battery(cli) if cli.battery_window else run(cli))
