"""Paired synthetic escalation and replay-finalist trials for MyRecall.

--check exercises the resolver, frozen paths and actual mini-bar render with a scripted
transport on a private desktop. --measure requires a human-granted physical slot.
Use the project venv with -B. Output names are restricted to new escalation-*.json
files in qualification/results. No production service, config, index or SIM ledger.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import http.client
import itertools
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import sys
import tempfile
import threading
import time
import uuid
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RESULTS = HERE / "results"
REPLAY = RESULTS / "replay-qwen-to-gemma.json"
INVENTORY = RESULTS / "hardware-inventory-m1.json"
ESCALATIONS = ("clarification", "second_source", "stronger_model", "verified_partial")
SPORT_ARMS = (*ESCALATIONS, "base_model")  # matched model-size control
FINALISTS = ("fixed_direct", "fixed_lookup", "adaptive")
FAMILIES = ("historical", "correction", "missing", "latest")
CONDITIONS = ("fresh_process", "warm", "warm_contended")
BUDGET = dict(model_calls=3, tokens_per_call=96, second_sources=1, clarification_turns=1,
              final_steps=3, timeout_per_call_s=45, temperature=0.35)
CLOCK = time.perf_counter


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def elapsed(start):
    return round((CLOCK() - start) * 1000, 3)


@dataclass(frozen=True)
class SportsCase:
    family: str
    question: str
    wanted: str
    primary_record: str = ""
    source: str = "none"
    clarification: str = ""
    conflict: bool = False
    authorized: bool = True


SPORTS = (
    SportsCase("clear", "Their record afterward?", "past", "8-4"),
    SportsCase("ambiguous", "Their tally?", "ask"),
    SportsCase("time_hint", "Their tally now?", "current", clarification="Their current record?"),
    SportsCase("missing_primary", "Their record afterward?", "past", source="match"),
    SportsCase("mismatched_event", "Their record afterward?", "partial", source="other"),
    SportsCase("failed_verifier", "Their scoreline?", "unavailable", conflict=True),
    SportsCase("source_disabled", "Their record afterward?", "disabled", authorized=False),
)
ASK = "Do you mean the final score, their record after the game, or their current record?"
LIMIT = "I couldn't verify the requested detail."
PAST = "After the 2025-06-01 game, Oaks's record was 8-4 (ESPN game record)."
CURRENT = "Oaks's current season record is 22-11 (ESPN)."


def event():
    return dict(id="fixture-73", league="mlb", date="2025-06-01T12:00:00Z", state="post",
                completed=True, away=dict(id="oak", name="Oaks", full="Local Oaks", score="3", winner=True),
                home=dict(id="pine", name="Pines", full="Local Pines", score="1", winner=False))


@contextmanager
def fixture_apps(folder):
    """No already-imported app module may carry a live Store or a live root."""
    names = ("websearch", "llmbackend", "qualify_sim_replay", "sim_replay", "sim", "minibar", "redact")
    if any(name in sys.modules for name in names):
        raise RuntimeError("Use a fresh fixture interpreter")
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=str(folder), USERPROFILE=str(folder),
                                      MYRECALL_ROOT=str(folder / "MyRecall")))
        stack.enter_context(patch.object(sys, "path", [str(ROOT / "app"), *sys.path]))
        stack.callback(lambda: [sys.modules.pop(n, None) for n in names])
        import websearch as web
        import llmbackend as backend
        import qualify_sim_replay as replay
        # Compare the existing web policies against synthetic sources while Shield is off.
        # The fixture session below still refuses all live provider traffic.
        stack.enter_context(patch.object(web.shieldpolicy, "_state", return_value=(False, "fixture")))
        stack.callback(web.STORE.c.close)
        stack.enter_context(patch.object(web._S, "request", side_effect=AssertionError("No live providers")))
        stack.enter_context(patch.object(web, "lookup", side_effect=AssertionError("Outside fixture scope")))
        yield web, backend, replay


def load_paths(path=REPLAY):
    """Only read the observed replay decisions. Never select using fresh outcomes."""
    report = json.loads(path.read_text(encoding="utf-8"))["route_experiment"]
    paths = {}
    for item in report["pairs"]:
        family, policy, trace = item["family"], item["policy"], item["replay"]
        ids, count = trace["trial_ids"], trace["attempts"]
        if (family not in FAMILIES or policy not in FINALISTS or (family, policy) in paths
                or not trace["supported"] or count not in (2, 3) or len(ids) != count
                or any(not re.fullmatch("[a-f0-9]{64}", x) for x in ids)
                or (policy == "fixed_direct" and count != 2) or (policy == "fixed_lookup" and count != 3)):
            raise ValueError("Invalid or unsupported route in replay report")
        paths[family, policy] = dict(steps=["direct", *(["lookup"] if count == 3 else []), "deliver"],
                                     trial_ids=ids)
    if set(paths) != set(itertools.product(FAMILIES, FINALISTS)):
        raise ValueError("Incomplete replay path matrix")
    return paths


class Display:
    """Observe output from the production mini-bar queue pump on a fixture desktop."""
    def __init__(self, stack):
        import minibar
        import native_smoke
        if not native_smoke.current_desktop().startswith("CapyEscalation-"):
            raise RuntimeError("Fixture desktop required")
        root = minibar.tk.Tk()
        stack.callback(root.destroy)
        root.withdraw()
        self.root = root
        self.bar = minibar.MiniBar(root)
        with patch.object(minibar, "_screenshot_data_url", return_value=None):
            self.bar.show()
        root.update()

    def show(self, message):
        bar = self.bar
        bar.out.configure(state="normal")
        bar.out.delete("1.0", "end")
        bar.out.pack(fill="both", expand=True)
        bar.w.deiconify()
        bar.q.put(("text", message, True))
        deadline = CLOCK() + 3
        while CLOCK() < deadline:
            self.root.update()
            if bar.out.winfo_viewable() and bar.out.get("1.0", "end-1c") == message:
                self.root.update_idletasks()
                return
            time.sleep(0.002)
        raise TimeoutError("Mini-bar render was not observed")


class Observation:
    def __init__(self, row, display, save):
        self.row, self.display, self.save = row, display, save
        self.start = CLOCK()
        row.update(start_utc=datetime.now(timezone.utc).isoformat(), status="attempting", steps=[], calls=[], renders=[], unnecessary_escalations=0,
                   unsupported_claims=0, verified=False, verified_completion_ms=None, first_visible_ms=None,
                   first_useful_ms=None)
        save()

    def step(self, name):
        self.row["steps"].append(name)

    def render(self, message, verdict, supported, *, terminal=True, useful=None):
        self.display(message)
        ms = elapsed(self.start)
        row = self.row
        row["renders"].append(dict(kind=verdict, ms=ms, supported=supported, terminal=terminal))
        if row["first_visible_ms"] is None:
            row["first_visible_ms"] = ms
        if (supported if useful is None else useful) and row["first_useful_ms"] is None:
            row["first_useful_ms"] = ms
        if terminal:
            row.update(outcome=verdict, status="delivered")


def sports_trial(case, arm, web, backend, endpoint_for, obs):
    game = event()
    game["conflict"] = case.conflict
    game["away"]["postgame_record"] = case.primary_record
    team = dict(id="oak", name="Oaks", league="mlb")
    token = uuid.uuid4().hex
    web.STORE.put("turn:" + token, dict(kind="sports", team=team, event=game, q="Oaks game"))
    source_enabled = False
    lookups = 0

    def board(league, day):
        nonlocal lookups
        if not source_enabled:
            obs.step("secondary_unavailable_to_this_attempt")
            return []
        if lookups or not case.authorized or league != team["league"] or day.date() != web._local(game["date"]).date():
            raise RuntimeError("Source budget or scope violation")
        lookups += 1
        obs.step("dated_scoreboard")
        found = copy.deepcopy(game)
        found["away"]["postgame_record"] = "8-4"
        if case.source == "other":
            found["id"] = "other-fixture"
            found["away"]["postgame_record"] = "31-8"
        return [found] if case.source != "none" else []

    def standings(team_arg):
        if not case.authorized or team_arg != team:
            raise RuntimeError("Out-of-scope current standings")
        obs.step("current_standings")
        return {"record": "22-11"}

    def resolve(question, decide=None):
        req = web.resolve_request(question, token, scope="public")
        return web.grounded_lookup(req, {"web_auto": case.authorized}, decide=decide)

    def choose(q, options, work):
        ep = endpoint_for()
        # The endpoint owns sampling and the assessed transport, the app owns schema,
        # option validation and its single format-repair policy.
        with ep.decisions(obs, backend):
            return backend.bounded_choice(q, options, lambda _: ep.descriptor, work,
                {ep.descriptor["model"]: {"repairs": 1, "timeout": BUDGET["timeout_per_call_s"]}})

    def partial():
        if web.verified_score(game, team) and game["state"] == "post":
            return web.game_line(game) + ". " + LIMIT
        return LIMIT

    def classify(text):
        if text == PAST:
            return "past"
        if text == CURRENT:
            return "current"
        if text == ASK or text in ("Which final game should I check?", "Which team and game did you mean?"):
            return "ask"
        if text == "Web answers are off, so I can't verify that fact.":
            return "disabled"
        if (not case.conflict and re.fullmatch(
                r"Final \([^)]+\): Local Oaks 3, Local Pines 1 - Local Oaks won\. " + re.escape(LIMIT), text)):
            return "partial"
        if text == LIMIT or text == "I found the final game on 2025-06-01, but couldn't verify Oaks's record afterward.":
            return "unavailable"
        if not case.conflict and re.fullmatch(r"Final \([^)]+\): Local Oaks 3, Local Pines 1 - Local Oaks won", text):
            return "score"
        return "unsupported"

    with patch.object(web, "scoreboard", board), patch.object(web, "team_info", standings):
        obs.step("primary")
        info = resolve(case.question)
        message = info["answer"] or info["need"]
        obs.row["initial_reason"] = info["outcome"]
        if not info["answer"] and case.authorized:
            obs.step(arm)
            if arm == "clarification":
                message = ASK if info["outcome"] == "ambiguous_identity" else "Which final game should I check?"
                if case.clarification:
                    obs.render(message, "ask", True, terminal=False)
                    obs.step("synthetic_user_turn")
                    info = resolve(case.clarification)
                    message = info["answer"] or info["need"]
            elif arm == "second_source":
                source_enabled = True
                info = resolve(case.question)
                message = info["answer"] or info["need"]
            elif arm in ("stronger_model", "base_model"):
                if web.resolve_request(case.question, token).detail == "resolve":
                    info = resolve(case.question, decide=choose)
                    message = info["answer"] or info["need"]
                else:
                    choice = choose(case.question + " The primary source lacks the requested detail.",
                                    ["return verified portion", "clarify"], [])
                    message = partial() if choice == "return verified portion" else ASK if choice == "clarify" else LIMIT
            elif arm == "verified_partial":
                message = partial()
            else:
                raise ValueError("Unknown escalation")
        kind = classify(message)
        # Single-claim output grammar; a fact needs the right entity, time, and source.
        # Independent fixture labels exclude a true-but-unrequested statistic.
        factual = kind in ("past", "current", "score", "unsupported")
        supported = (kind != "unsupported" and (not factual or kind == case.wanted))
        if kind == "past" and not (case.primary_record == "8-4" or (lookups and case.source == "match")):
            supported = False
        correct = supported and (kind == case.wanted or (case.wanted == "unavailable" and kind == "ask"))
        obs.row["unsupported_claims"] = int(not supported)
        obs.row["unnecessary_escalations"] = int(
            (case.wanted == "ask" and (lookups or len(obs.row["calls"]) > 0)) or
            (arm in obs.row["steps"] and (case.primary_record or not case.authorized)))
        obs.render(message, kind, supported, useful=supported and (correct or kind == "partial"))
        obs.row["verified"] = correct
        if correct:
            obs.row["verified_completion_ms"] = elapsed(obs.start)

class Model:
    def __init__(self, descriptor, scripted=False):
        self.descriptor, self.scripted = descriptor, scripted

    def call(self, obs, phase, prompt, *, schema=None, foreground=False, submitted=None, system=None):
        calls = obs.row["calls"]
        if sum(c["foreground"] == foreground for c in calls) >= (1 if foreground else BUDGET["model_calls"]):
            raise RuntimeError("Exceeded live call budget")
        seed = obs.row["seed"] + (100000 if foreground else sum(not c["foreground"] for c in calls))
        started = CLOCK()
        call = dict(phase=phase, foreground=foreground, seed=seed, identity=self.descriptor["attribution"],
                    start_ms=elapsed(obs.start), status="attempting", ms=None, end_ms=None)
        calls.append(call)
        obs.save()
        started = CLOCK()
        try:
            if self.scripted:
                if submitted:
                    submitted.set()
                if phase == "schema_probe":
                    result = json.dumps({"choice": schema["properties"]["choice"]["enum"][0]})
                elif phase in ("decision", "repair"):
                    result = '{"choice":1}' if "tally now" in prompt else '{"choice":0}'
                else:
                    result = str(prompt["rows"][0][2]) if prompt["rows"] else "missing"
            else:
                u = urlsplit(self.descriptor["url"])
                if u.scheme != "http" or u.hostname != "127.0.0.1" or u.port in (18181, 18190):
                    raise RuntimeError("An isolated model listener is required")
                body = dict(model=self.descriptor["model"], seed=seed, temperature=BUDGET["temperature"],
                            stream=False, max_tokens=12 if system else BUDGET["tokens_per_call"],
                            chat_template_kwargs={"enable_thinking": False},
                            messages=[{"role": "user", "content": prompt if isinstance(prompt, str)
                                       else json.dumps(prompt, separators=(",", ":"))}])
                if system:
                    body["messages"].insert(0, {"role": "system", "content": system})
                if schema:
                    body["response_format"] = {"type": "json_schema", "json_schema": {
                        "name": "decision", "strict": True, "schema": schema}}
                conn = http.client.HTTPConnection(u.hostname, u.port, timeout=BUDGET["timeout_per_call_s"])
                try:
                    conn.request("POST", u.path + "/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
                    call["sent_ms"] = elapsed(obs.start)
                    if submitted:
                        submitted.set()
                    response = conn.getresponse()
                    call["http_status"] = response.status
                    if response.status != 200:
                        raise OSError("Local model HTTP failure")
                    record = json.loads(response.read(1048576))
                    if record.get("model") != self.descriptor["model"]:
                        raise ValueError("Unconfirmed response model")
                    usage = record.get("usage") or {}
                    call["usage"] = {k: usage[k] for k in ("prompt_tokens", "completion_tokens") if type(usage.get(k)) is int}
                    timings = record.get("timings") or {}
                    call["server_timings_ms"] = {k:timings[k] for k in ("prompt_ms", "predicted_ms")
                                                 if type(timings.get(k)) in (int,float) and timings[k] >= 0}
                    result = record["choices"][0]["message"]["content"]
                    if not isinstance(result, str) or not result.strip():
                        raise ValueError("Empty response")
                finally:
                    conn.close()
            call["status"] = "returned"
            return result.strip()
        except Exception as exc:
            call.update(status="failed", error_type=type(exc).__name__)
            raise
        finally:
            call.update(ms=elapsed(started), end_ms=elapsed(obs.start))
            obs.save()

    @contextmanager
    def decisions(self, obs, backend):
        def completion(endpoint, prompt, schema, work, phase, profile):
            try:
                value = json.loads(self.call(obs, phase, prompt, schema=schema))
                return value
            finally:
                work.append(dict(phase=phase, status=obs.row["calls"][-1]["status"]))
        # Identical schema-probe nonce for both model arms of a paired seed.
        nonce = SimpleNamespace(randbelow=random.Random(obs.row["seed"]).randrange)
        with patch.object(backend, "_completion", completion), patch.object(backend, "secrets", nonce):
            yield


def final_trial(pair, arm, replay, paths, model, obs):
    family, facts, expected = replay.case(pair, 31)
    tile = "Teal" if "tile Teal" in facts["question"] else "Amber"
    subset = [r for r in facts["rows"] if r[0] == tile]
    latest = max(subset, key=lambda r: r[1])
    tick = 6 if "tick 6" in facts["question"] else latest[1] if "latest" in facts["question"] else 5
    path = paths[family, arm]
    obs.row["replay_trial_ids"] = path["trial_ids"]
    drafts = []
    for action in path["steps"]:
        obs.step(action)
        if action == "deliver":
            break
        rows = [latest] if action == "direct" else [r for r in subset if r[1] == tick]
        prompt = dict(previous=facts["previous"], question=facts["question"], rows=rows, columns=facts["columns"],
                      instruction="Read the supplied fixture row. Return only its count, or missing if there is no row.")
        try:
            raw = model.call(obs, action, prompt).casefold()
        except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError, TypeError):
            raw = ""
        scalar = raw if re.fullmatch(r"[0-9]{1,9}|missing", raw) else None
        # 'missing' requires an exhaustive, exact lookup; matching a scalar by luck is insufficient.
        supported = (scalar == expected and ((rows and rows[0][1] == tick and str(rows[0][2]) == scalar)
                                             or (not rows and action == "lookup" and scalar == "missing")))
        drafts.append((scalar, bool(supported)))
    scalar, supported = drafts[-1]
    obs.row["unnecessary_escalations"] = int(len(drafts) == 2 and drafts[0][1])
    obs.row["unsupported_claims"] = int(scalar is not None and not supported)
    obs.row["invalid_drafts"] = sum(value is None for value, _ in drafts)
    obs.render(scalar or LIMIT, "answer" if scalar is not None else "no_valid_answer", supported)
    obs.row["verified"] = supported
    if supported:
        obs.row["verified_completion_ms"] = elapsed(obs.start)


def contended(model, obs, run):
    submitted = threading.Event()
    prompt = dict(rows=[["Blue", 2, 14]], instruction="Return just the count in the row.")
    def probe():
        try:
            model.call(obs, "foreground_probe", prompt, foreground=True, submitted=submitted)
        except (OSError, ValueError, http.client.HTTPException, KeyError, IndexError, TypeError):
            pass
        finally:
            submitted.set()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(probe)
        if not submitted.wait(BUDGET["timeout_per_call_s"] + 1):
            raise TimeoutError("Foreground probe did not submit")
        run()
        future.result()
    fg = next(c for c in obs.row["calls"] if c["foreground"])
    overlaps = [max(0, min(fg["end_ms"], c["end_ms"]) - max(fg["sent_ms"], c["sent_ms"]))
                for c in obs.row["calls"] if not c["foreground"] and "sent_ms" in c and "sent_ms" in fg]
    obs.row["client_request_overlap_ms"] = round(sum(overlaps), 3)
    obs.row["observed_contention"] = (fg["status"] == "returned" and sum(overlaps) > 0)


def percentile(values, q):
    if not values:
        return None
    values = sorted(values)
    i = (len(values) - 1) * q
    return round(values[math.floor(i)] + (i % 1) * (values[math.ceil(i)] - values[math.floor(i)]), 3)


def counts(rows):
    completed = [r for r in rows if r.get("status") == "delivered"]
    result = dict(planned=len(rows), delivered=len(completed), verified=sum(r["verified"] for r in completed),
                  status=dict(Counter(r["status"] for r in rows)), outcomes=dict(Counter(r["outcome"] for r in completed)),
                  attempted_steps=sum(len(r.get("steps", [])) for r in rows),
                  partial_replies=sum(r.get("outcome") == "partial" for r in rows),
                  unsupported_claims=sum(r.get("unsupported_claims", 0) for r in rows),
                  unnecessary_escalations=sum(r.get("unnecessary_escalations", 0) for r in rows))
    calls = [c for r in rows for c in r.get("calls", [])]
    result.update(model_calls=len(calls), foreground_calls=sum(c["foreground"] for c in calls),
                  call_outcomes=dict(Counter(c["status"] for c in calls)),
                  observed_overlap_trials=sum(bool(r.get("observed_contention")) for r in rows))
    result["false_completion"] = sum(r.get("outcome") in ("answer", "past", "current", "score", "unsupported") and
                                     not r["verified"] for r in completed)
    result["by_dispatched_model"] = {}
    for identity in sorted({c["identity"]["model"] for c in calls}):
        these = [c for c in calls if c["identity"]["model"] == identity]
        durations = [c["ms"] for c in these if c["ms"] is not None]
        server_ms = [v["prompt_ms"] + v["predicted_ms"] for c in these
                     if {"prompt_ms", "predicted_ms"} <= (v := c.get("server_timings_ms", {})).keys()]
        result["by_dispatched_model"][identity] = dict(calls=len(these), timed=len(durations),
            server_compute_n=len(server_ms), server_compute_p50_ms=percentile(server_ms,.5),
            server_compute_p95_ms=percentile(server_ms,.95), sum_http_ms=round(sum(durations), 3), p50_http_ms=percentile(durations, .5), p95_http_ms=percentile(durations, .95))
    for field in ("first_visible_ms", "first_useful_ms", "verified_completion_ms", "client_request_overlap_ms"):
        sample = [r[field] for r in rows if r.get(field) is not None]
        result[field] = dict(n=len(sample), p50=percentile(sample, .5), p95=percentile(sample, .95))
    return result


def summarize(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[r["suite"], r["profile"], r["condition"], r["family"]].append(r)
    result = []
    for (suite, profile, condition, family), group in sorted(groups.items()):
        arms = {"escalation": SPORT_ARMS, "final": FINALISTS, "screen_final": ("fixed","adaptive")}[suite]
        by_arm = {arm: [r for r in group if r["arm"] == arm] for arm in arms}
        comparisons = []
        for a, b in itertools.combinations(arms, 2):
            def by_seed(arm):
                return {r["seed"]: r for r in by_arm[arm]}
            lhs, rhs = by_seed(a), by_seed(b)
            # Same synthetic question each repeat. Do not bootstrap unstarted pairs
            # or call deterministic repeats independent questions.
            deltas = [int(rhs[s].get("verified", False)) - int(lhs[s].get("verified", False))
                      for s in sorted(lhs.keys() & rhs.keys())
                      if all(x[s]["status"] in ("delivered", "error") for x in (lhs, rhs))]
            samples = []
            if len(deltas) >= 2:
                rng = random.Random(419)
                samples = [statistics.mean(rng.choices(deltas, k=len(deltas))) for _ in range(1000)]
            comparisons.append(dict(a=a, b=b, paired_seeds=len(deltas), planned=len(by_arm[a]),
                                    success_difference_b_minus_a=statistics.mean(deltas) if deltas else None,
                                    exact_matched=exact_matched(deltas),
                                    paired_seed_bootstrap_95=[percentile(samples, .025), percentile(samples, .975)]))
        result.append(dict(suite=suite, profile=profile, condition=condition, family=family,
                           arms={k: counts(v) for k, v in by_arm.items()}, comparisons=comparisons))
    return result


def schedule(repeats, base):
    rows = []
    def add(suite, family, arm, condition, seed, profile):
        rows.append(dict(suite=suite, family=family, arm=arm, condition=condition, seed=seed,
                         profile=profile, status="not_started"))
    for i in range(repeats):
        seed = 731 + i
        rng = random.Random(seed)
        for case in rng.sample(SPORTS, len(SPORTS)):
            for arm in rng.sample(SPORT_ARMS, len(SPORT_ARMS)):
                add("escalation", case.family, arm, "on_demand", seed, base + "+inkling")
        for family in rng.sample(FAMILIES, len(FAMILIES)):
            for arm in rng.sample(FINALISTS, len(FINALISTS)):
                # Same process and question for fresh -> warm -> overlapping. Alternate
                # the two warm conditions to balance cache and within-process order.
                for condition in [CONDITIONS[0], *CONDITIONS[1:][::1 if i % 2 == 0 else -1]]:
                    add("final", family, arm, condition, seed, base)
        for family in rng.sample(FAMILIES, len(FAMILIES)):
            for arm in rng.sample(("fixed", "adaptive"), 2):
                add("screen_final", family, arm, "fresh_process", seed, "gemma-cpu")
    return rows

def fixture_model():
    return Model(dict(model="scripted-fixture", url="http://127.0.0.1:1/v1", instance=uuid.uuid4().hex,
                      attribution=dict(model="scripted-fixture", device="fixture", backend="none")), scripted=True)


@contextmanager
def owned_model(name, folder, hw, inv, loads, row, save):
    kind, weight, _ = hw.PROFILES[name]
    if kind != "cpu":
        raise ValueError("This runner qualifies isolated CPU listeners")
    meta = {}
    load = dict(profile=name, family=row["family"], seed=row["seed"], arm=row["arm"], status="attempting")
    loads.append(load)
    save()
    start = CLOCK()
    try:
        hw.verify_inventory(inv, name)
        with hw.owned_server(name, folder, meta) as (endpoint, model):
            # owned_server checks listener PID against its spawned PID, /models against GGUF.
            command = meta["command"]
            if command[command.index("-ngl") + 1] != "0":
                raise RuntimeError("CPU dispatch not confirmed")
            weight_info = inv["weights"]["gemma" if name == "gemma-cpu" else name]
            engine_info = next(f for f in inv["engines"][kind] if Path(f["path"]) == Path(command[0]))
            quant = re.search(r"[-_]((?:I?Q|F)\d[\w]*)\.gguf$", weight.name, re.I)
            identity = dict(model=Path(model).name, artifact=weight.name, artifact_sha256=weight_info["sha256"],
                            backend=Path(command[0]).name, backend_sha256=engine_info["sha256"],
                            device="CPU", quantization=quant[1] if quant else None,
                            threads=command[command.index("--threads") + 1], context=command[command.index("-c") + 1])
            load.update(status="ready", ms=elapsed(start), listener_ready_ms=1000 * meta["listener_load_seconds"],
                        identity=identity, process_start="new owned PID, OS file cache uncontrolled")
            save()
            yield Model(dict(model=model, url=endpoint, instance=meta["owned_pid"], attribution=identity))
    finally:
        if load["status"] == "attempting":
            load.update(status="failed", ms=elapsed(start))
        save()


def run_rows(report, web, backend, replay, paths, display, acquire, save, power=None):
    prior = json.loads(REPLAY.read_text(encoding="utf-8"))
    rules = {(p["family"], arm): p["arms"][arm]["rule"] for p in prior["pairs"] for arm in ("fixed", "adaptive")}
    rows = report["trials"]
    by_family = {case.family: case for case in SPORTS}
    # The ordered conditions of each final path share one new server. Escalation
    # arms get a fresh, lazy endpoint and pay only for work actually dispatched.
    key = lambda r: (r["suite"], r["family"], r["arm"], r["seed"])
    for (suite, family, arm, _), same in itertools.groupby(rows, key=key):
        with ExitStack() as stack:
            model = None
            warm = False
            for row in same:
                if power and not power():
                    report["status"] = "power_interrupted"
                    return
                obs = Observation(row, display, save)
                def endpoint():
                    nonlocal model
                    if model is None:
                        name = "inkling" if arm == "stronger_model" else row["profile"].split("+")[0]
                        model = stack.enter_context(acquire(name, row))
                    return model
                try:
                    if suite == "escalation":
                        sports_trial(by_family[family], arm, web, backend, endpoint, obs)
                    elif suite == "screen_final":
                        pair = FAMILIES.index(family)
                        _, facts, target = replay.case(pair, 4)
                        rule = rules[family, arm]
                        obs.step("validate_" + rule)
                        system = replay.ANSWER_SYSTEM + " Rule: " + replay.RULES[rule]
                        raw = endpoint().call(obs, "fresh_validation", facts, system=system).casefold()
                        scalar = raw if re.fullmatch(r"[0-9]{1,9}|missing", raw) else None
                        ok = scalar == target
                        row["unsupported_claims"] = int(scalar is not None and not ok)
                        obs.render(scalar or LIMIT, "answer" if scalar is not None else "no_valid_answer", ok)
                        row["verified"] = ok
                        row["verified_completion_ms"] = elapsed(obs.start) if ok else None
                    elif row["condition"] != "fresh_process" and not warm:
                        row["status"] = "unavailable_warm_prerequisite"
                    else:
                        engine = endpoint()
                        def run():
                            final_trial(FAMILIES.index(family), arm, replay, paths, engine, obs)
                        if row["condition"] == "warm_contended":
                            contended(engine, obs, run)
                        else:
                            run()
                        warm = any(c["status"] == "returned" and not c["foreground"] for c in row["calls"])
                except Exception as exc:
                    row.update(status="error", error_type=type(exc).__name__, verified=False, verified_completion_ms=None)
                finally:
                    row["total_ms"] = elapsed(obs.start)
                    save()
    report["status"] = "finished"



def exact_matched(deltas):
    """Exact conditional McNemar test and conservative 95% paired risk-difference CI.

    Two simultaneous Clopper-Pearson bounds (Bonferroni) on the discordant cell
    probabilities cover their difference, including when no discordance is observed.
    """
    n = len(deltas)
    wins, losses = deltas.count(1), deltas.count(-1)
    discordant = wins + losses
    if not n:
        return dict(n=0, wins=0, losses=0, ties=0, difference=None, ci95=None, exact_p=None)
    def lower(k):
        if k == 0:
            return 0.
        a, b = 0., 1.
        for _ in range(54):
            p = (a+b)/2
            tail = sum(math.comb(n, j)*p**j*(1-p)**(n-j) for j in range(k, n+1))
            if tail < .0125:
                a = p
            else:
                b = p
        return (a+b)/2
    pval = min(1., 2*sum(math.comb(discordant, i) for i in range(min(wins, losses)+1))/2**discordant)
    return dict(n=n, wins=wins, losses=losses, ties=n-discordant, difference=(wins-losses)/n,
                ci95=[max(-1., lower(wins)+lower(n-losses)-1), min(1., 1-lower(n-wins)-lower(losses))],
                exact_p=pval)


def archived_audit():
    """Pair only inside a source/profile/fixture. Export aggregate numbers, never raw prompts or paths."""
    sources, cells = {}, defaultdict(lambda: defaultdict(dict))
    def read(name):
        path = RESULTS / name
        sources[name] = digest(path)
        return json.loads(path.read_text(encoding="utf-8"))
    def add(group, arm, repeat, ok, ms):
        bucket = cells[group][arm]
        if repeat in bucket or type(ok) is not bool:
            raise ValueError("Duplicate repeat or invalid archived verdict")
        bucket[repeat] = ok, ms
    left = read("baseline-gemma-cpu-ac.json")
    right = read("candidate-gemma-cpu-ac.json")
    if (left["model"], left["backend"]) != (right["model"], right["backend"]):
        raise ValueError("Different episode profiles")
    for arm, run in (("baseline", left), ("candidate", right)):
        idx = Counter()
        for row in run["episodes"]:
            family = row["case"]
            group = ("episodes", Path(run["model"]).name + "/" + run["backend"] + "/" + row["power"], family,
                     "first agent step observed by episode runner")
            add(group, arm, idx[group], row["ok"], row.get("first_step_ms"))
            idx[group] += 1

    def policies(profile, continuation, routes):
        for row in continuation:
            # Each item is its own matched fixture. Five outcomes from one proposal
            # must not become five independent seeds for a pooled weather estimate.
            labels = ("week-cedar", "week-bramble", "week-elm", "now-fir", "tomorrow-ash")
            if len(row["fresh"]) != len(labels):
                raise ValueError("Unknown weather fixture version")
            for family, ok in zip(labels, row["fresh"]):
                add(("continuation", profile, family, "no per-item output timestamp"), row["mode"], row["seed"], ok, None)
        for repeat, row in routes:
            for arm in ("fixed", "bounded"):
                add(("routing", profile, row["case"], "resolver return"), arm, repeat,
                    row[arm]["correct"], row[arm]["ms"])

    for name in ("policies-gemma-cpu-ac.json", "policies-geniex.json"):
        prior = read(name)
        occurrences = Counter()
        routes = []
        for row in prior["routing"]:
            routes.append((occurrences[row["case"]], row))
            occurrences[row["case"]] += 1
        policies(name, prior["continuation"], routes)
    hardware = read("hardware-v3-qwen-policies-ac.json")
    blocks = [row for a in hardware["profiles"]["qwen"]["arms"] for row in a["rows"]]
    policies("hardware-v3-qwen-policies-ac.json", [r for r in blocks if "fresh" in r],
             [(r["key"], row) for r in blocks if r["key"].startswith("routing/") for row in r["rows"]])
    source = read(REPLAY.name)
    for p in source["pairs"]:
        for arm in ("fixed", "adaptive"):
            row = p["arms"][arm]
            add(("scheduling", REPLAY.name, p["family"], "fresh validation callback elapsed"),
                arm, p["pair"], row["verified"], row["validation"]["elapsed_ms"])
    comparisons = []
    for (suite, profile, family, observable), arms in cells.items():
        for a, b in itertools.combinations(arms, 2):
            x, y = arms[a], arms[b]
            common = sorted(x.keys() & y.keys())
            def stats(rows):
                ms = [v[1] for v in rows.values() if v[1] is not None]
                return dict(n=len(rows), verified=sum(v[0] for v in rows.values()),
                            first_observable_ms=dict(n=len(ms), p50=percentile(ms,.5), p95=percentile(ms,.95)),
                            first_visible_ms=dict(n=0, p50=None, p95=None))
            comparisons.append(dict(suite=suite, source_profile=profile, family=family, observable=observable,
                                    a=a, b=b, a_stats=stats(x), b_stats=stats(y),
                                    matched=exact_matched([int(y[k][0])-int(x[k][0]) for k in common])))
    return dict(sources=sources, comparisons=comparisons,
                chronological_order="Full historical sequence cannot be reconstructed from reports without timestamps. "
                "Legacy unseeded episode and routing rows paired by within-case occurrence. New trials record dispatch order.",
                scheduling_costs={k:source[k] for k in ("discovery","summary","adaptive_including_discovery")},
                scheduling_reuse="One paired original validation per family, temperature zero. "
                "New seeded redraws validate the frozen arm-specific rules separately; no pooling across sampling settings.")


def output_path(filename):
    if not re.fullmatch(r"escalation-[A-Za-z0-9_-]+\.json", filename):
        raise ValueError("Choose a new escalation-*.json basename")
    return RESULTS / filename


def worker(args):
    import native_smoke
    folder = Path(os.environ["MYRECALL_ROOT"]).parent
    if (not native_smoke.current_desktop().startswith("CapyEscalation-") or not folder.resolve().is_relative_to(RESULTS)
            or ROOT / "data" in folder.parents):
        raise RuntimeError("Disposable qualification root required")
    measured = args.measure
    report = dict(version=1, mode="measured" if measured else "fixture_check", status="started",
                  budget=BUDGET, replay_sha256=digest(REPLAY), fixtures="synthetic-only",
                  observation="Actual mapped mini-bar Text on private desktop after Tk paint; no human or speech latency.",
                  uncertainty="Within-family paired-seed percentile bootstrap, one fixed question per family.",
                  contention="Parallel synthetic foreground request to the same owned CPU listener; client intervals only.",
                  source={p.name: digest(p) for p in
                          [Path(__file__), HERE/"hardware_matrix.py", HERE/"model_episodes.py", HERE/"native_smoke.py",
                           *(ROOT/"app"/n for n in ("minibar.py", "websearch.py", "qualify_sim_replay.py", "llmbackend.py"))]},
                  trials=schedule(args.repeats, args.base), loads=[])
    path = output_path(args.output)
    guard = threading.Lock()
    def save():
        with guard:
            stage = folder / "checkpoint.json"
            stage.write_text(json.dumps(report, ensure_ascii=True, separators=(",", ":")), encoding="utf-8")
            # Windows readers can temporarily deny delete sharing while inspecting progress.
            for attempt in range(51):
                try:
                    os.replace(stage, path)
                    break
                except PermissionError:
                    if attempt == 50:
                        raise
                    time.sleep(.04)
    save()
    try:
        paths = load_paths()
        with ExitStack() as stack:
            web, backend, replay = stack.enter_context(fixture_apps(folder))
            screen = Display(stack)
            from contextlib import nullcontext
            acquire = lambda name, row: nullcontext(fixture_model())
            power = None
            if measured:
                import hardware_matrix as hw
                # Hardware inventory resolves Gemma through the live user's installation;
                # the private worker's USERPROFILE deliberately points at an empty fixture.
                kind, gguf, n = hw.PROFILES["gemma-cpu"]
                installed = ROOT.parents[2] / gguf.relative_to(Path.home())
                hw.PROFILES["gemma-cpu"] = kind, installed, n
                inv = json.loads(INVENTORY.read_text(encoding="utf-8"))
                report["inventory_sha256"] = digest(INVENTORY)
                events = stack.enter_context(hw.monitor_power("AC"))
                report["supply"] = events
                power = lambda: all(x["source"] == "AC" and not x["battery_saver"] for x in events) and (
                    (s := hw.supply())["source"] == "AC" and not s["battery_saver"])
                acquire = lambda name, row: owned_model(name, folder, hw, inv, report["loads"], row, save)
            run_rows(report, web, backend, replay, paths, screen.show, acquire, save, power)
        if measured and not power():
            report["status"] = "power_interrupted"
    except BaseException as exc:
        report.update(status="interrupted", error_type=type(exc).__name__)
        raise
    finally:
        report["archive_audit"] = archived_audit()
        if measured:
            report["by_family"] = summarize(report["trials"])
            report["all_outcomes"] = counts(report["trials"])
            report["process_load"] = {}
            for name in sorted({l["profile"] for l in report["loads"]}):
                loads = [l for l in report["loads"] if l["profile"] == name]
                ready = [l["listener_ready_ms"] for l in loads if l["status"] == "ready"]
                report["process_load"][name] = dict(status=dict(Counter(l["status"] for l in loads)),
                    n=len(ready), p50_listener_ready_ms=percentile(ready,.5), p95_listener_ready_ms=percentile(ready,.95))
        else:
            # Fixture transport and timings are not model measurements. Preserve only
            # structural checks and delivery coverage in the published dry run.
            report["fixture_status_counts"] = dict(Counter(r["status"] for r in report["trials"]))
            report["fixture_outcomes"] = dict(Counter(r.get("outcome", "none") for r in report["trials"]))
            report["rendered_replies"] = sum(len(r.get("renders", [])) for r in report["trials"])
            report["real_model_calls"] = 0
            if report["status"] == "finished" and report["fixture_status_counts"] != {"delivered": len(report["trials"])}:
                report["status"] = "fixture_failure"
            del report["trials"]
        save()
    return report["status"] == "finished"


@contextmanager
def shared_slot():
    # Lock the very same byte as hardware_matrix.slot(). Read-only open avoids
    # creating a lock or writing any file outside the project.
    import msvcrt
    lock = Path(os.environ["TEMP"]) / "capy-physical-matrix.lock"
    with lock.open("rb") as handle:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--measure", action="store_true")
    parser.add_argument("--slot-granted", action="store_true", help="Parent/Harvey explicitly handed off the slot")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--base", choices=("qwen", "gemma-cpu"), default="qwen")
    parser.add_argument("--output", required=True, help="New result basename under qualification/results")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.measure and not args.slot_granted:
        parser.error("Measured execution requires a coordinated hardware handoff")
    if args.repeats < 2:
        parser.error("At least two matched seeds required")
    path = output_path(args.output)
    sys.path.insert(0, str(HERE))
    if args.worker:
        try:
            return 0 if worker(args) else 1
        except Exception as exc:
            import traceback
            frames = traceback.extract_tb(exc.__traceback__)
            note = dict(error_type=type(exc).__name__, frames=[(Path(f.filename).name, f.lineno) for f in frames])
            (Path.cwd() / "worker-stop.json").write_text(json.dumps(note), encoding="utf-8")
            return 1
    import native_smoke
    with ExitStack() as stack:
        if args.measure:
            stack.enter_context(shared_slot())
        with path.open("x", encoding="utf-8") as file:
            json.dump(dict(status="starting", mode="measured" if args.measure else "fixture_check"), file)
        directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="escalation-", dir=RESULTS))
        folder = Path(directory)
        env = native_smoke.fixture_env(folder)
        desktop = "CapyEscalation-" + uuid.uuid4().hex
        stack.enter_context(native_smoke.private_desktop(desktop))
        cmd = [sys.executable, "-I", "-B", Path(__file__), *(sys.argv[1:] if argv is None else argv), "--worker"]
        with native_smoke.component_process(cmd, env, folder, desktop) as alive:
            while alive():
                time.sleep(.1)
        result = json.loads(path.read_text(encoding="utf-8"))
        if result["status"] in ("starting", "started", "interrupted"):
            note = folder / "worker-stop.json"
            result["worker_stop"] = json.loads(note.read_text()) if note.exists() else {"error_type":"worker_exited"}
            result["status"] = "interrupted"
            if "trials" in result:
                result["all_outcomes"] = counts(result["trials"])
            path.write_text(json.dumps(result), encoding="utf-8")
            print(result["worker_stop"])
        print(result["status"], path.name)
        return 0 if result["status"] == "finished" else 1


if __name__ == "__main__":
    raise SystemExit(main())
