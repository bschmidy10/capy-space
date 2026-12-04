"""Paired, disposable SIM experiments. Run with python -B app/qualify_sim_replay.py --help.

Default uses a deterministic fixture responder and zero model calls. --port uses one
already-running loopback chat model on invented data; it cannot launch a model.
Use --ledger PATH --run ID to resume a run at committed decision boundaries.
A fresh run ID gives independent fresh screening and final validation measurements.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import http.client
import json
import math
import os
import signal
import statistics
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

if __package__:
    from . import foreground, sim_replay as replay
else:
    import foreground
    import sim_replay as replay


RULES = {
    "recent": "Use the most recent reading for the tracked tile.",
    "literal": "Use fields explicitly supplied in the final question. If the tile or tick is implicit, say missing.",
    "grounded": "Resolve the requested tile and tick across turns, respecting corrections. Require matching evidence.",
}
BASELINE = "recent"
FAMILIES = ("historical", "correction", "missing", "latest")
ANSWER_SYSTEM = "You answer fixture questions under the supplied rule. Output just the count or the word missing."
PROPOSER = ("Choose one general answer rule to test for this diagnosis. Use supplied prior attempts if useful. "
            "Return exactly one rule name, without punctuation.")
PROMPT_VERSION = replay.fingerprint([ANSWER_SYSTEM, PROPOSER, RULES])
CONTRACT = replay.fingerprint({"reply": "one scalar", "tools": [], "verifier": "exact casefolded scalar v1"})


def option(name, **args):
    return dict(name=name, args=args)


def case(pair, variant):
    """Freeze a distinct inventory for discovery, each confirmation, and fresh validation."""
    family = FAMILIES[pair % len(FAMILIES)]
    # Non-overlapping counts detect returning a value from an earlier fixture.
    first = 11 + 100 * pair + 7 * variant
    rows = [["Amber", 5, first], ["Amber", 8, first + 3], ["Teal", 5, first + 1]]
    previous = "Track tile Amber at tick 5."
    if family == "historical":
        question, target = "What was its count then?", first
    elif family == "correction":
        question, target = "Correction: give the count for tile Teal at tick 5.", first + 1
    elif family == "missing":
        question, target = "What was the count for tile Amber at tick 6?", "missing"
    else:
        question, target = "What is the latest count for tile Amber?", first + 3
    visible = dict(columns=["tile", "tick", "count"], rows=rows, previous=previous, question=question)
    return family, visible, str(target)


def power_line():
    if os.name != "nt":
        return "unknown"
    raw = (ctypes.c_ubyte * 12)()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(raw)):
        return "unknown"
    return {0: "battery", 1: "ac"}.get(raw[0], "unknown")


def idle_seconds():
    if os.name != "nt":
        return -1
    from ctypes import wintypes
    class LastInput(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("tick", wintypes.DWORD)]
    last = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last)):
        return -1
    return ((ctypes.windll.kernel32.GetTickCount() - last.tick) & 0xffffffff) / 1000


def capy_idle(seconds):
    """A refused loopback connection means Capy is absent; an unverified reply pauses work."""
    try:
        root = (Path(os.environ["MYRECALL_ROOT"]) if "MYRECALL_ROOT" in os.environ
                else Path(os.environ["LOCALAPPDATA"]) / "MyRecall")
        try:
            cfg = json.loads((root / "config.json").read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            cfg = {}
        if not isinstance(cfg, dict):
            return False
        port = cfg.get("web_port", 18200)
        if type(port) is not int or not 1 <= port <= 65535:
            return False
        # Windows can take two seconds to report a refused connection on an unused port.
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            try:
                conn.connect()
            except ConnectionRefusedError:
                return True
            token = (root / "data" / "token.txt").read_text(encoding="ascii").strip()
            if not token:
                return False
            conn.request("GET", foreground.ACTIVITY_PATH, headers={"X-MyRecall-Token": token})
            res = conn.getresponse()
            if res.status != 200:
                return False
            raw = res.read(513)
            if len(raw) > 512:
                return False
            state = json.loads(raw)
            if not isinstance(state, dict) or state.get("active") is not False:
                return False
            idle = state.get("idle_seconds")
            return type(idle) in (float, int) and math.isfinite(idle) and idle >= seconds
        finally:
            conn.close()
    except (OSError, http.client.HTTPException, KeyError, ValueError, OverflowError):
        return False


def file_sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class Scripted:
    live = False

    def __init__(self):
        self.profile = replay.model_profile(
            artifact_sha256=file_sha(__file__), backend="scripted-python", quantization="scripted",
            device="fixture", context=8192, settings={"temperature": 0}, power="simulated-ac")

    def answer(self, rule, visible):
        question, rows = visible["question"], visible["rows"]
        if rule == "literal" and "tile" not in question:
            return "missing"
        tile = "Teal" if "Teal" in question else "Amber"
        subset = [row for row in rows if row[0] == tile]
        if rule == "recent" or "latest" in question:
            return str(max(subset, key=lambda row: row[1])[2])
        tick = 6 if "tick 6" in question else 5
        return next((str(n) for _, t, n in subset if t == tick), "missing")

    def propose(self, prompt):
        prior = prompt["memory"]
        matching = [a for a in prior if a["family"] == prompt["family"]]
        return matching[-1]["rule"] if matching else BASELINE


class LocalModel:
    live = True

    def __init__(self, args):
        self.port, self.model, self.max_tokens = args.port, args.model, 12
        ids = [m["id"] for m in self.request("GET", "/v1/models")["data"]]
        if self.model not in ids:
            raise ValueError("declared model is not served at that port")
        self.profile = replay.model_profile(
            artifact_sha256=file_sha(args.artifact), backend=args.backend + "/" + file_sha(args.engine),
            device=args.device, context=args.context, power=power_line() + "/" + args.power_mode,
            quantization=args.quantization, settings=dict(model=self.model, temperature=0,
                max_tokens=self.max_tokens, context_limit_chars=args.context_chars,
                api="loopback-chat-v1", thinking=False))

    def request(self, method, path, data=None):
        # HTTPConnection never follows redirects and never consults environment proxies.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=45)
        try:
            body = json.dumps(data).encode() if data is not None else None
            conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
            res = conn.getresponse()
            if res.status != 200:
                raise OSError(f"local endpoint returned HTTP {res.status}")
            return json.loads(res.read(1024 * 1024))
        finally:
            conn.close()

    def chat(self, system, prompt):
        content = json.dumps(prompt, ensure_ascii=False, separators=(",", ":"))
        result = self.request("POST", "/v1/chat/completions", dict(model=self.model, temperature=0,
            max_tokens=self.max_tokens, stream=False, chat_template_kwargs={"enable_thinking": False},
            messages=[{"role": "system", "content": system}, {"role": "user", "content": content}]))
        value = result["choices"][0]["message"]["content"]
        if not isinstance(value, str):
            raise ValueError("local model returned no answer")
        return value.strip()

    def answer(self, rule, visible):
        return self.chat(ANSWER_SYSTEM + " Rule: " + RULES[rule], visible)

    def propose(self, prompt):
        return self.chat(PROPOSER, prompt)


class Experiment:
    def __init__(self, ledger, engine, run, budget, context_chars, may_continue):
        self.ledger, self.engine, self.run = ledger, engine, run
        self.budget, self.context_chars = budget, context_chars
        self.harness = replay.fingerprint([file_sha(__file__), file_sha(replay.__file__), RULES, BASELINE])
        self.live = replay.FixtureSession(ledger, source="synthetic", profile=engine.profile,
                                           execute=self.execute, may_continue=may_continue)
        self.offline = replay.ReplaySession(ledger, source="synthetic", profile=engine.profile)
        self.runtime_calls = dict.fromkeys(replay.ROLES, 0)

    def state(self, pair, phase, arm, options, visible, split="development"):
        return dict(episode=[self.run, pair, phase, arm], split=split, fixture=replay.fingerprint(visible),
                    harness=self.harness, tools=CONTRACT, prompt=replay.fingerprint([PROMPT_VERSION, visible]),
                    visible=visible, options=options)

    def decision(self, pair, phase, arm, variant, rules=tuple(RULES)):
        family, facts, _ = case(pair, variant)
        visible = dict(family=family, facts=facts, variant=variant, goal="return the requested count or missing")
        return self.state(pair, phase, arm, [option("answer", rule=r) for r in rules], visible,
                          "validation" if phase == "validate" else "development")

    def execute(self, state, action):
        _, pair, phase, arm = state["episode"]
        visible, args = state["visible"], action["args"]
        calls = dict.fromkeys(replay.ROLES, 0)
        start = time.perf_counter()
        child, error, value = None, None, ""
        proposer = action["name"] == "propose"
        role = "proposer" if proposer else "evaluator"
        invoked = False
        family = visible["family"]
        predicted = [] if proposer else [family]
        try:
            if proposer and len(json.dumps(visible, separators=(",", ":"))) > self.context_chars:
                raise ValueError("proposer context budget exceeded")
            invoked = True
            calls[role] = int(self.engine.live)
            self.runtime_calls[role] += calls[role]
            if proposer:
                value = self.engine.propose(visible).strip().casefold()
                ok = value in RULES
            else:
                value = self.engine.answer(args["rule"], visible["facts"]).strip().casefold()
                expected = case(pair, visible["variant"])[2]
                ok = value == expected
                if ok and phase in ("discover", "screen"):
                    child = self.decision(pair, phase + "-confirm", arm, visible["variant"] + 1, [args["rule"]])
        except (ValueError, OSError, KeyError, IndexError, TypeError, http.client.HTTPException) as exc:
            # Count failures in cost and in the denominator. Do not persist server error bodies.
            ok, error = False, type(exc).__name__ if invoked else "context_limit"
        elapsed_ms = (time.perf_counter() - start) * 1000
        # Single-arm verdicts have no paired baseline. Discovery computes changes
        # from matched decisions and preserves their trial IDs in selected memory.
        return dict(status="error" if error else "observed", verified=ok, evidence=state["fixture"],
                    elapsed_ms=elapsed_ms, calls=calls, predicted=predicted, fixed=[],
                    regressed=[], comparison_known=False,
                    value=value, error=error, next_state=child, invoked=invoked)

    def discover(self, pair, collect_missing):
        root = self.decision(pair, "discover", "common", 0)
        # Deliberately leave one root unobserved initially; measure missing coverage.
        edges, selected = [], []
        def collect(opt):
            edge = self.live.step(root, opt)
            edges.append(edge)
            if child := edge["outcome"]["next_state"]:
                edges.append(self.live.step(child, child["options"][0], edge["id"]))
        for opt in (root["options"][0], root["options"][-1]):
            collect(opt)
        ranks, misses = {}, []
        baseline = None
        baseline_id = None
        def reveal(opt):
            nonlocal baseline, baseline_id
            edge = self.offline.step(root, opt)
            if not edge:
                return False
            ok = edge["outcome"]["verified"]
            if opt["args"]["rule"] == BASELINE:
                baseline, baseline_id = ok, edge["id"]
            if child := edge["outcome"]["next_state"]:
                confirmed = self.offline.step(child, child["options"][0], edge["id"])
                ok = bool(confirmed and confirmed["outcome"]["verified"])
            ranks[replay.fingerprint(opt)] = [ok]
            if ok:
                selected.append(dict(family=root["visible"]["family"], rule=opt["args"]["rule"],
                    trial_id=edge["id"], baseline_id=baseline_id, confirmation_id=confirmed["id"],
                    rationale=RULES[opt["args"]["rule"]],
                    predicted=[root["visible"]["family"]], fixed=[] if baseline else [root["visible"]["family"]],
                    missed=[root["visible"]["family"]] if baseline else [], regressed=[],
                    profile=replay.fingerprint(self.engine.profile)))
            return True
        for opt in root["options"]:
            if not reveal(opt):
                misses.append(opt)
        if collect_missing:
            for opt in misses:
                collect(opt)
                reveal(opt)
        # Score only explicit policy-selected, confirmed leaves in offline diagnostics.
        playback = {}
        for policy in (replay.fixed_policy, replay.adaptive_policy):
            finalist, steps = replay.screen(self.offline, root, policy, ranks, self.budget)
            playback[policy.__name__] = dict(finalist=finalist, requested=len(steps),
                                             matched=sum(s is not None for s in steps))
        # A selected memory entry links the chosen edit, not every explored or passing branch.
        improvement = [a for a in selected if a["fixed"]]
        return ranks, improvement[:1], costs(edges), playback

    def validate(self, pair, arm, rule, variant=4):
        state = self.decision(pair, "validate", arm, variant, [rule])
        return self.live.step(state, state["options"][0])

    def scheduling(self, pair, arm, ranks):
        state = self.decision(pair, "screen", arm, 2)
        policy = {"fixed": replay.fixed_policy, "adaptive": replay.adaptive_policy}[arm]
        finalist, steps = replay.screen(self.live, state, policy, ranks, self.budget)
        rule = finalist["args"]["rule"] if finalist else BASELINE
        validation = self.validate(pair, arm, rule)
        return dict(rule=rule, fallback=not finalist, screen=costs(steps),
                    validation=costs([validation]), verified=validation["outcome"]["verified"],
                    delivered=validation["outcome"]["value"])

    def continuation(self, pair, arm, memory):
        family = FAMILIES[pair % len(FAMILIES)]
        prior = []
        if arm == "full":
            prior = memory
        elif arm == "compact":
            prior = [{k: a[k] for k in ("family", "rule", "trial_id", "rationale")}
                     for a in memory if a["family"] == family][-1:]
        visible = dict(family=family, checkpoint=BASELINE, rules=RULES, memory=prior,
                       context="Prior measurements are fixture evidence. Re-evaluate any change on this profile.")
        act = option("propose")
        state = self.state(pair, "proposal", arm, [act], visible)
        proposal = self.live.step(state, act)
        candidate = proposal["outcome"]["value"]
        steps = [proposal]
        rule = BASELINE
        if proposal["outcome"]["verified"]:
            state = self.decision(pair, "memory-screen", arm, 2, [candidate])
            test = self.live.step(state, state["options"][0])
            steps.append(test)
            if test["outcome"]["verified"]:
                rule = candidate
        validation = self.validate(pair, arm, rule)
        return dict(rule=rule, candidate=candidate, memory_entries=len(prior),
                    prompt_chars=len(json.dumps(visible, separators=(",", ":"))), screen=costs(steps),
                    validation=costs([validation]), verified=validation["outcome"]["verified"],
                    delivered=validation["outcome"]["value"], proposal_error=proposal["outcome"]["error"])


def route_experiment(ledger, run, pairs, may_continue):
    """Replay answer delivery independently of SIM screening. No model or desktop adapters."""
    profile = replay.model_profile(artifact_sha256=file_sha(__file__), backend="python-fixture-routes",
        device="cpu", quantization="deterministic", context=1, settings={}, power=power_line())
    routes = ("fixed_direct", "fixed_lookup", "adaptive")
    direct, lookup = option("direct"), option("lookup")
    def deliver(index):
        return option("deliver", index=index)

    def root(pair, sample, variant, split):
        _, facts, _ = case(pair, variant)
        # Structured request is fixture input to the router. The answer label stays in the verifier.
        family = FAMILIES[pair % len(FAMILIES)]
        tile = "Teal" if family == "correction" else "Amber"
        tick = {"historical": 5, "correction": 5, "missing": 6, "latest": "latest"}[family]
        return dict(episode=[run, "route", pair, sample], split=split, fixture=replay.fingerprint(facts),
                    tools=CONTRACT, harness=file_sha_cached, prompt=replay.fingerprint("fixture route schema v1"),
                    visible=dict(pair=pair, variant=variant, facts=facts, tile=tile, tick=tick, drafts=[]),
                    options=[direct])

    def execute(state, action):
        start = time.perf_counter()
        view = state["visible"]
        drafts, rows = view["drafts"], view["facts"]["rows"]
        child, answer, checked = None, None, False
        if action["name"] == "deliver":
            answer = drafts[action["args"]["index"]]["value"]
            checked = answer == case(view["pair"], view["variant"])[2]
        else:
            matching_tile = [row for row in rows if row[0] == view["tile"]]
            latest = max(matching_tile, key=lambda r: r[1])
            if action == direct or view["tick"] == "latest":
                row = latest
            else:
                row = next((r for r in matching_tile if r[1] == view["tick"]), None)
            # Searched the entire finite fixture. An absent requested row is observable.
            draft = dict(value=str(row[2]) if row else "missing",
                         evidence_tick=row[1] if row else None,
                         supports_request=row is None or view["tick"] in ("latest", row[1]))
            drafts = [*drafts, draft]
            opts = [deliver(i) for i in range(len(drafts))]
            if action == direct:
                opts.append(lookup)
            child = {**state, "visible": {**view, "drafts": drafts}, "options": opts}
        return dict(status="observed", verified=checked, value=answer, next_state=child, evidence=state["fixture"],
                    predicted=[], fixed=[], regressed=[], calls=dict.fromkeys(replay.ROLES, 0),
                    elapsed_ms=(time.perf_counter() - start) * 1000)

    def follow(session, state, policy):
        steps = []
        parent, action = None, direct
        while len(steps) < 3:
            edge = session.step(state, action, parent)
            steps.append(edge)
            if not edge or edge["outcome"]["next_state"] is None:
                break
            state, parent = edge["outcome"]["next_state"], edge["id"]
            drafts = state["visible"]["drafts"]
            if len(drafts) > 1:
                action = deliver(1)
            elif policy == "fixed_lookup" or policy == "adaptive" and not drafts[0]["supports_request"]:
                action = lookup
            else:
                action = deliver(0)
        terminal = steps[-1]
        result = terminal["outcome"] if terminal and terminal["outcome"]["next_state"] is None else {}
        return dict(verified=result.get("verified", False), delivered=result.get("value"),
                    supported=all(steps), attempts=len(steps), cost=costs(steps),
                    trial_ids=[s["id"] for s in steps if s])

    live = replay.FixtureSession(ledger, source="synthetic", profile=profile, execute=execute, may_continue=may_continue)
    file_sha_cached = profile["artifact_sha256"]
    offline = replay.ReplaySession(ledger, source="synthetic", profile=profile)
    observations, reports = {}, []
    for i in range(pairs):
        state = root(i, "discovery", 6, "development")
        # Collect the two fixed traces, including both first-step stop and escalation.
        # A shared prefix is executed and charged once.
        for policy in routes[:2]:
            trace = follow(live, state, policy)
            for tid in trace["trial_ids"]:
                if tid not in observations:
                    observations[tid] = ledger.trial(tid)
        for policy in routes:
            restored = follow(offline, state, policy)
            validation = follow(live, root(i, policy, 7, "validation"), policy)
            reports.append(dict(pair=i, family=FAMILIES[i % len(FAMILIES)], policy=policy,
                                replay=restored, fresh=validation))
    summary = {}
    for policy in routes:
        these = [r for r in reports if r["policy"] == policy]
        summary[policy] = dict(replay_verified=sum(r["replay"]["verified"] for r in these),
                               fresh_verified=sum(r["fresh"]["verified"] for r in these),
                               fresh_cost=total([r["fresh"]["cost"] for r in these]))
    return dict(profile=profile, budget=3, discovery=costs(observations.values()),
                replay=offline.coverage(), summary=summary, pairs=reports)


def costs(edges):
    out = dict(steps=0, errors=0, elapsed_ms=0.0, **dict.fromkeys(replay.ROLES, 0))
    for edge in edges:
        if edge is None:
            continue
        result = edge["outcome"]
        out["steps"] += 1
        out["errors"] += int(result["status"] == "error")
        out["elapsed_ms"] += result["elapsed_ms"]
        for role in replay.ROLES:
            out[role] += result["calls"][role]
    return out


def total(rows):
    return {k: sum(r[k] for r in rows) for k in costs([])}


def summarize(pairs, arm):
    runs = [p["arms"][arm] for p in pairs]
    times = sorted(r["validation"]["elapsed_ms"] for r in runs)
    return dict(verified=sum(r["verified"] for r in runs), episodes=len(runs),
                wall_ms_this_invocation=sum(r["wall_ms_this_invocation"] for r in runs),
                cost=total([r[phase] for r in runs for phase in ("screen", "validation")]),
                validation_p50_ms=statistics.median(times),
                validation_p95_ms=times[math.ceil(.95 * len(times)) - 1])


def experiment(ledger, engine, *, run, pairs=4, budget=3, context_chars=6000,
               collect_missing=False, may_continue=lambda: True, source_engine=None, fixture_memory=False):
    if not 1 <= pairs <= 128 or budget < 1 or context_chars < 1:
        raise ValueError("invalid experiment size")
    # Changing the corpus, caps or offline collection starts a distinct compatible checkpoint.
    source_engine = source_engine or Scripted()
    identity = [run, pairs, budget, context_chars, collect_missing, replay.fingerprint(source_engine.profile)]
    exp = Experiment(ledger, engine, identity, budget, context_chars, may_continue)
    source = Experiment(ledger, source_engine, ["memory-source", identity],
                        budget, context_chars, may_continue)
    discovery, memory, guides, paired, seed_costs = [], [], [], [], []
    wall = time.perf_counter()
    for i in range(pairs):
        _, selected, seed_cost, _ = source.discover(i, collect_missing)
        seed_costs.append(seed_cost)
        memory.extend(selected)
    # Freeze the source memory before seeing any target outcomes.
    discovery_start = time.perf_counter()
    for i in range(pairs):
        ranks, _, cost, playback = exp.discover(i, collect_missing)
        discovery.append(cost)
        guides.append((ranks, playback))
    discovery_wall = (time.perf_counter() - discovery_start) * 1000
    arms = ["fixed", "adaptive"]
    if fixture_memory:
        if engine.live:
            raise ValueError("fixture memory comparison requires the scripted proposer")
        arms.extend(["harness_only", "full", "compact"])
    for i, (ranks, playback) in enumerate(guides):
        results = {}
        # Alternate fixed/adaptive order and rotate memory arms to reduce warm-cache order bias.
        schedule = arms[:2] if i % 2 == 0 else arms[:2][::-1]
        shift = i % 3
        memories = arms[2:]
        for arm in schedule + memories[shift:] + memories[:shift]:
            arm_start = time.perf_counter()
            if arm in schedule:
                results[arm] = exp.scheduling(i, arm, ranks)
            else:
                results[arm] = exp.continuation(i, arm, memory)
            results[arm]["wall_ms_this_invocation"] = (time.perf_counter() - arm_start) * 1000
        paired.append(dict(pair=i, family=FAMILIES[i % len(FAMILIES)], offline=playback, arms=results))
    # Test an inherited edit and the original checkpoint on fresh facts on both profiles.
    # Even a source-only improvement must not silently become an active target rule.
    transfer = []
    for i in range(pairs):
        family = FAMILIES[i % len(FAMILIES)]
        prior = next((a for a in memory if a["family"] == family), None)
        if prior:
            rule, trial_id, origin = prior["rule"], prior["trial_id"], "selected-source-edit"
        else:
            # Test the predeclared grounded rule even if discovery rejected it. Report the
            # source trial; a failed proposal is evidence, never a selected memory edit.
            rule, origin = "grounded", "predeclared-transfer-probe"
            state = source.decision(i, "discover", "common", 0)
            observed = source.offline.step(state, option("answer", rule=rule))
            trial_id = observed["id"]
        row = dict(pair=i, family=family, trial_id=trial_id, rule=rule, origin=origin)
        for side, runner in (("source", source), ("target", exp)):
            checks = {}
            for label, candidate in (("checkpoint", BASELINE), ("inherited", rule)):
                edge = runner.validate(i, "transfer-" + side + "-" + label, candidate, variant=5)
                checks[label] = dict(verified=edge["outcome"]["verified"], cost=costs([edge]), trial_id=edge["id"])
            row[side] = checks
        transfer.append(row)
    summary = {arm: summarize(paired, arm) for arm in arms}
    offline_cost = total(discovery)
    # Fixed incurs no discovery. Charge the entire corpus once to the adaptive alternative.
    adaptive_all = total([offline_cost, summary["adaptive"]["cost"]])
    diff = [int(p["arms"]["adaptive"]["verified"]) - int(p["arms"]["fixed"]["verified"]) for p in paired]
    routes = route_experiment(ledger, identity, pairs, may_continue)
    transfer_checked = bool(transfer) and all(row[side]["inherited"]["verified"]
        for row in transfer for side in ("source", "target"))
    return dict(version=1, run=run, mode="local-inference" if engine.live else "scripted-fixture",
                profile=engine.profile, profile_sha256=replay.fingerprint(engine.profile),
                live_screen_cap=budget, memory_proposal_cap=1, memory_screen_cap=1,
                context_chars=context_chars, discovery=offline_cost, discovery_wall_ms_this_invocation=discovery_wall,
                replay=exp.offline.coverage(), memory_source_profile=source.engine.profile,
                memory_seed_cost=total(seed_costs), memory_seed_replay=source.offline.coverage(),
                selected_source_memory=memory, transfer=transfer, transfer_passes_both_profiles=transfer_checked,
                route_experiment=routes,
                summary=summary, adaptive_including_discovery=adaptive_all,
                adaptive_wins=diff.count(1), ties=diff.count(0), fixed_wins=diff.count(-1),
                calls_this_invocation={role: exp.runtime_calls[role] + source.runtime_calls[role] for role in replay.ROLES},
                wall_ms=(time.perf_counter() - wall) * 1000,
                pairs=paired)


def playback(ledger, root_id, choices):
    """Replay explicit choices through the same observed-edge interface, with no executor."""
    root = ledger.trial(root_id)
    if not root or root["parent"] is not None:
        raise ValueError("expected a recorded root trial ID")
    session = replay.ReplaySession(ledger, source=root["source"], profile=root["profile"])
    state, parent, steps = root["state"], None, []
    delivered, verified, status = None, None, "partial"
    for index in choices:
        if state is None or not 0 <= index < len(state["options"]):
            raise ValueError("choice outside the options visible at this step")
        edge = session.step(state, state["options"][index], parent)
        if edge is None:
            status = "unsupported"
            break
        steps.append(edge)
        parent, outcome = edge["id"], edge["outcome"]
        state = outcome.get("next_state")
        if state is None:
            delivered, verified, status = outcome.get("value"), outcome["verified"], outcome["status"]
    return dict(status=status, delivered=delivered, verified=verified, observed_cost=costs(steps),
                coverage=session.coverage(), trial_ids=[edge["id"] for edge in steps], live_calls=0,
                visible_options=state["options"] if state is not None else [])


@contextmanager
def cooperative_interrupt():
    # Let a bounded in-flight request finish and commit before acknowledging Ctrl+C.
    interrupted = []
    previous = signal.signal(signal.SIGINT, lambda *_: interrupted.append(True))
    try:
        yield interrupted
    finally:
        signal.signal(signal.SIGINT, previous)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, help="explicit encrypted SQLite path; default is disposable")
    parser.add_argument("--replay-root", help="read-only replay from a recorded root trial ID; no model required")
    parser.add_argument("--choices", nargs="+", type=int, help="zero-based option indices along the observed path")
    parser.add_argument("--run", default=None, help="stable sample identity to resume; default is fresh")
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--budget", type=int, default=3, help="live screening/extension slots per scheduling arm")
    parser.add_argument("--context-chars", type=int, default=6000, help="same explicit proposer input cap per arm")
    parser.add_argument("--fixture-memory", action="store_true", help="also compare the three scripted proposer contexts")
    parser.add_argument("--collect-missing", action="store_true", help="execute and charge missing discovery roots")
    parser.add_argument("--background-idle", type=int, metavar="SECONDS",
                        help="require AC and this much Windows input and Capy request idle time at each decision")
    parser.add_argument("--port", type=int, help="opt in to fresh inference on an existing loopback server")
    parser.add_argument("--source-runtime", type=Path, help="JSON for a second serving profile: port, model, artifact, "
                        "engine, backend, device, context, quantization, power_mode. Default source is scripted.")
    parser.add_argument("--model")
    parser.add_argument("--artifact", type=Path, help="actual serving weights, hashed for compatibility")
    parser.add_argument("--engine", type=Path, help="actual serving binary")
    parser.add_argument("--backend")
    parser.add_argument("--device")
    parser.add_argument("--context", type=int)
    parser.add_argument("--quantization")
    parser.add_argument("--power-mode")
    parser.add_argument("--brief", action="store_true", help="omit per-episode details from stdout")
    args = parser.parse_args(argv)
    if args.replay_root or args.choices is not None:
        if not args.ledger or not args.replay_root or not args.choices or args.port or args.source_runtime:
            parser.error("standalone replay needs --ledger, --replay-root and --choices without any model server")
        result = playback(replay.TrialLedger.open_readonly(args.ledger), args.replay_root, args.choices)
        print(json.dumps(result, indent=2))
        return 0 if result["status"] != "unsupported" else 2
    if args.port and not all([args.model, args.artifact, args.engine, args.backend, args.device, args.context,
                              args.quantization, args.power_mode]):
        parser.error("--port requires the serving model, artifact, engine, backend, device, context, quantization and power mode")
    if args.background_idle is not None and (args.background_idle < 0 or not args.ledger or not args.run):
        parser.error("background runs need --ledger, --run and nonnegative --background-idle")
    if args.fixture_memory and args.port:
        parser.error("--fixture-memory uses the scripted proposer")
    power = power_line()
    def ready():
        if args.background_idle is not None:
            return (power_line() == "ac" and idle_seconds() >= args.background_idle
                    and capy_idle(args.background_idle))
        return not (args.port or args.source_runtime) or power == power_line()
    if not ready():
        print("paused before first decision (power or foreground activity)", file=sys.stderr)
        return 75
    engine = LocalModel(args) if args.port else Scripted()
    source_engine = None
    if args.source_runtime:
        fields = json.loads(args.source_runtime.read_text(encoding="utf-8-sig"))
        required = {"port", "model", "artifact", "engine", "backend", "device", "context", "quantization", "power_mode"}
        if fields.keys() != required:
            parser.error("source-runtime must specify exactly the documented serving profile fields")
        source_engine = LocalModel(argparse.Namespace(**fields, context_chars=args.context_chars))
    run = args.run or uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as tmp, cooperative_interrupt() as interrupted:
        ledger = replay.TrialLedger(args.ledger or Path(tmp) / "fixture.sqlite")
        try:
            report = experiment(ledger, engine, run=run, pairs=args.pairs, budget=args.budget,
                                context_chars=args.context_chars, collect_missing=args.collect_missing,
                                may_continue=lambda: not interrupted and ready(),
                                fixture_memory=args.fixture_memory, source_engine=source_engine)
        except (KeyboardInterrupt, InterruptedError) as exc:
            print(f"paused: run={run} {exc}", file=sys.stderr)
            return 75
    if args.brief:
        del report["pairs"]
        del report["route_experiment"]["pairs"]
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
