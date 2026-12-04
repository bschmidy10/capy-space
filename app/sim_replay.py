"""Observed SIM fixture decisions. No default storage path, server, tool registry or dispatch.

Record only opt-in, non-personal development/validation fixtures. The caller supplies
frozen input digests and a model profile for the runtime that actually did the work.
Use a distinct episode/sample for independent draws. Pass an existing trial ID in the
selected SIM memory attempt. SQLite transactions are atomic; payloads use Capy's
current-user Windows DPAPI (including journaled data). No reads of assistant memory.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

if __package__:
    from .sim import _dpapi
else:
    from sim import _dpapi


VERSION = 1
APP_ID = 0x53494D52
ROLES = ("proposer", "reviewer", "evaluator")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def fingerprint(value):
    """SHA-256 of canonical JSON. Hash actual file bytes separately for artifact_sha256."""
    return hashlib.sha256(_json(value)).hexdigest()


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def model_profile(*, artifact_sha256, backend, quantization, device, context, settings, power):
    """backend should include its build, device its hardware; settings include sampling/template."""
    if not _digest(artifact_sha256):
        raise ValueError("artifact_sha256 must be a lowercase SHA-256")
    if not all(isinstance(x, str) and x.strip() for x in (backend, quantization, device, power)):
        raise ValueError("incomplete model profile")
    if type(context) is not int or context < 1 or not isinstance(settings, dict):
        raise ValueError("invalid context/settings")
    return dict(artifact_sha256=artifact_sha256, backend=backend, quantization=quantization,
                device=device, context=context, settings=settings, power=power)


def _state(state):
    if state.get("split") not in ("development", "validation") or not state.get("episode"):
        raise ValueError("only named development/validation fixture episodes are supported")
    if not all(_digest(state.get(key)) for key in ("fixture", "harness", "tools", "prompt")):
        raise ValueError("missing fixture, harness, tools or prompt digest")
    if "visible" not in state or not isinstance(state["options"], list):
        raise ValueError("missing visible decision state/options")
    opts = state["options"]
    if any(not isinstance(a, dict) or not isinstance(a.get("name"), str)
           or not isinstance(a.get("args"), dict) for a in opts):
        raise ValueError("each option needs a name and args")
    if len({fingerprint(a) for a in opts}) != len(opts):
        raise ValueError("duplicate decision option")


def _key(source, profile, state, action, parent):
    if source not in ("public", "synthetic"):
        raise ValueError("only public/synthetic fixtures may be persisted")
    model_profile(**profile)
    _state(state)
    if _json(action) not in [_json(a) for a in state["options"]]:
        raise ValueError("action is outside the visible options")
    return fingerprint([VERSION, source, profile, state, action, parent])


def _outcome(out):
    if out.get("status") not in ("observed", "rejected", "unsupported", "error"):
        raise ValueError("unknown observation status")
    if type(out.get("verified")) is not bool or not isinstance(out.get("evidence"), str):
        raise ValueError("a verifier decision and evidence reference are required")
    if set(out["calls"]) != set(ROLES) or any(type(n) is not int or n < 0 for n in out["calls"].values()):
        raise ValueError("attribute all model calls to roles")
    if type(out["elapsed_ms"]) not in (int, float) or out["elapsed_ms"] < 0:
        raise ValueError("invalid elapsed_ms")
    for key in ("predicted", "fixed", "regressed"):
        if not isinstance(out.get(key), list) or not all(isinstance(x, str) for x in out[key]):
            raise ValueError(f"invalid {key}")
    if out["status"] != "observed" and (out["verified"] or out.get("next_state") is not None):
        raise ValueError("unsuccessful trials cannot verify or extend a branch")
    if out.get("next_state") is not None:
        _state(out["next_state"])


class TrialLedger:
    """Append-only observations with stable IDs. One writer can reserve a fixture call."""

    def __init__(self, path):
        self.path = Path(path)
        with self._transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            app = db.execute("PRAGMA application_id").fetchone()[0]
            if (app, version) == (0, 0) and not db.execute("SELECT name FROM sqlite_master").fetchone():
                db.execute("CREATE TABLE trials (id TEXT PRIMARY KEY, payload BLOB NOT NULL)")
                db.execute("CREATE TABLE pending (id TEXT PRIMARY KEY)")
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute(f"PRAGMA user_version={VERSION}")
            elif (app, version) != (APP_ID, VERSION):
                raise ValueError("unknown ledger format")

    @contextmanager
    def _transaction(self):
        if getattr(self, "_readonly", False):
            raise ValueError("read-only replay ledger")
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _get(db, trial_id):
        row = db.execute("SELECT payload FROM trials WHERE id=?", (trial_id,)).fetchone()
        return json.loads(_dpapi(row[0], False)) if row else None

    @classmethod
    def open_readonly(cls, path):
        """Open a previously collected ledger for playback without initialization or writes."""
        ledger = cls.__new__(cls)
        ledger.path = Path(path)
        with closing(ledger._reader()) as db:
            if (db.execute("PRAGMA application_id").fetchone()[0] != APP_ID or
                    db.execute("PRAGMA user_version").fetchone()[0] != VERSION):
                raise ValueError("unknown ledger format")
        ledger._readonly = True
        return ledger

    def _reader(self):
        return sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)

    def trial(self, trial_id):
        with closing(self._reader()) as db:
            return self._get(db, trial_id)

    def _parent(self, db, source, profile, state, parent):
        if parent is None:
            return
        node = self._get(db, parent)
        if (not node or node["source"] != source or _json(node["profile"]) != _json(profile)
                or _json(node["outcome"].get("next_state")) != _json(state)):
            raise ValueError("parent did not reveal this compatible state")

    def record(self, *, source, profile, state, action, outcome, parent=None):
        """Idempotent for identical measurements; a different observation needs a new episode."""
        trial_id = _key(source, profile, state, action, parent)
        _outcome(outcome)
        decision_id = trial_id
        # Keep negative coverage receipts auditable after a later fixture collection.
        if outcome["status"] == "unsupported":
            trial_id = fingerprint(["unsupported", decision_id])
        entry = dict(version=VERSION, id=trial_id, source=source, profile=profile, state=state,
                     action=action, outcome=outcome, parent=parent)
        encoded = _json(entry)
        with self._transaction() as db:
            self._parent(db, source, profile, state, parent)
            old = self._get(db, trial_id)
            if old is None:
                db.execute("INSERT INTO trials VALUES (?, ?)", (trial_id, _dpapi(encoded, True)))
            elif _json(old) != encoded:
                raise ValueError("conflicting retry; use a new episode for a new measurement")
            db.execute("DELETE FROM pending WHERE id=?", (decision_id,))
        return trial_id

    def replay(self, *, source, profile, state, action, parent=None):
        """Exact observed edge or None. No live fallback, writes, callbacks or tool dispatch."""
        trial_id = _key(source, profile, state, action, parent)
        entry = self.trial(trial_id)
        if entry is None or entry["outcome"]["status"] == "unsupported":
            return None
        return {"id": trial_id, "outcome": entry["outcome"]}

    def _reserve(self, request):
        trial_id = _key(**request)
        with self._transaction() as db:
            self._parent(db, request["source"], request["profile"], request["state"], request["parent"])
            if node := self._get(db, trial_id):
                return {"id": trial_id, "outcome": node["outcome"]}
            if not db.execute("INSERT OR IGNORE INTO pending VALUES (?)", (trial_id,)).rowcount:
                raise InterruptedError(f"in-flight/uncertain fixture call {trial_id}; use a new episode after a crash")
        return None


class ReplaySession:
    """step(state, action, parent) reveals only the chosen observed edge."""
    def __init__(self, ledger, *, source, profile):
        self.ledger, self.source, self.profile = ledger, source, profile
        self._revealed = {}
        self.requested = self.matched = 0
        self.elapsed_ms = 0.0

    def step(self, state, action, parent=None):
        start = time.perf_counter()
        result = None
        if parent is None or self._revealed.get(parent) == fingerprint(state):
            result = self.ledger.replay(source=self.source, profile=self.profile, state=state,
                                        action=action, parent=parent)
        if result and result["outcome"].get("next_state") is not None:
            self._revealed[result["id"]] = fingerprint(result["outcome"]["next_state"])
        self.elapsed_ms += (time.perf_counter() - start) * 1000
        self.requested += 1
        self.matched += int(result is not None)
        return result

    def coverage(self):
        return dict(requested=self.requested, matched=self.matched, unsupported=self.requested - self.matched,
                    fraction=self.matched / self.requested if self.requested else None, elapsed_ms=self.elapsed_ms)


class FixtureSession:
    """Same step interface; only an explicitly supplied fixture executor can incur work.

    A pause before an action leaves all completed steps resumable. On process death
    during inference the reservation stays uncertain: never silently bill a retry.
    A caller that knows the actual outcome may finish it with ledger.record.
    """
    def __init__(self, ledger, *, source, profile, execute, may_continue=lambda: True):
        self.ledger, self.source, self.profile = ledger, source, profile
        self.execute, self.may_continue = execute, may_continue

    def step(self, state, action, parent=None):
        args = dict(source=self.source, profile=self.profile, state=state, action=action, parent=parent)
        if not self.may_continue():
            raise InterruptedError("paused at a fixture decision boundary")
        if cached := self.ledger._reserve(args):
            return cached
        outcome = self.execute(state, action)
        trial_id = self.ledger.record(**args, outcome=outcome)
        return {"id": trial_id, "outcome": outcome}


def legacy_trials(memory, history=()):
    """Read decoded SIM records in memory. None means unknown, never zero or replayable."""
    def convert(item, round_no, problem, origin):
        fixed = item.get("fixed")
        if fixed is not None:
            fixed = list(dict.fromkeys([*fixed, *item.get("also_fixed", [])]))
        return dict(version=0, origin=origin, round=round_no, problem=problem, parent=None,
                    profile=None, state=None, policy=item.get("policy"), calls=None, elapsed_ms=None,
                    action=item.get("edits"), rationale=item.get("what"), predicted=item.get("predicted"),
                    fixed=fixed, missed=item.get("missed"), regressed=item.get("regressed"),
                    accepted=item.get("accepted"), result=item.get("passed"), verified=None,
                    evidence=item.get("trial_id"), replayable=False)
    records = [convert(a, a.get("round"), p.get("id"), "memory")
               for p in memory.get("problems", []) for a in p.get("attempts", [])]
    records.extend(convert(c, r.get("round"), c.get("problem"), "history")
                   for r in history for c in r.get("candidates", []))
    return records


def fixed_policy(options, observations=None):
    """Use the fixture's predeclared screen order."""
    return list(options)


def adaptive_policy(options, observations):
    """Order by previously revealed verifier results; preserve fixed order for unseen ties."""
    def score(option):
        results = observations.get(fingerprint(option), ())
        return sum(results) / len(results) if results else -1
    return sorted(options, key=score, reverse=True)


def screen(session, state, policy, observations, budget):
    """Screen ordered roots, extend passing leaves, select only a confirmed finalist.

    Each step spends one slot including misses. Adaptive stops on confirmation;
    fixed spends its remaining slots. A failed confirmation cannot be delivered.
    """
    if budget < 0:
        raise ValueError("negative screen budget")
    steps, finalist = [], None
    for option in policy(state["options"], observations):
        if len(steps) >= budget:
            break
        edge = session.step(state, option)
        steps.append(edge)
        if not edge or not edge["outcome"]["verified"] or len(steps) == budget:
            continue
        child = edge["outcome"].get("next_state")
        if child is None:
            continue
        confirm = session.step(child, child["options"][0], edge["id"])
        steps.append(confirm)
        if confirm and confirm["outcome"]["verified"] and finalist is None:
            finalist = option
            if policy is adaptive_policy:
                break
    return finalist, steps
