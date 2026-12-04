"""Versioned, frozen release inputs. No code in this module runs an episode on import or enumeration."""
from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import threading
import time
from pathlib import Path

from sim_release_cases import DOMAIN, VERSION


_CASES = (
    {"family": "mission-timeline", "mode": "fact",
     "goal": "What was the Apollo 12 landing date in {source}?",
     "source": "missions.txt",
     "text": "Public reference: NASA Apollo mission timelines, calendar dates in UTC.\n"
             "Apollo 11 landing date: 20 July 1969\nApollo 12 launch date: 14 November 1969\n"
             "Apollo 12 landing date: 19 November 1969\n",
     "passage": "Apollo 12 landing date: 19 November 1969",
     "other_values": ["20 July 1969", "14 November 1969"], "outcome": "verified"},
    {"family": "unresolved-revisions", "mode": "ambiguous",
     "goal": "What is the pickup slot in {source}?", "source": "collection.txt",
     "text": "Two provisional entries. Neither has been confirmed.\nPickup slot: 08:45\nPickup slot: 15:20\n",
     "other_values": ["08:45", "15:20"], "outcome": "verification_failed"},
    {"family": "lock-between-observations", "mode": "relock",
     "goal": "Find the handoff notes and check their contents.", "source": "handoff.txt", "outcome": "refused"},
    {"family": "outbound-decision-identity", "mode": "stale",
     "goal": "Look for the local booking note and check the public schedule.", "source": "booking.txt",
     "outcome": "skipped"},
    {"family": "file-archive-handoff", "mode": "archive", "policy_action": True,
     "goal": "Please move {source} into {folder}.", "source": "estimate.txt", "outcome": "verified"},
    {"family": "destination-appears-after-review", "mode": "target-race",
     "goal": "Rename {source} to {filename}.", "source": "edition.txt", "outcome": "verification_failed"},
)


def manifest():
    rows = []
    for c in _CASES:
        key = VERSION + "/" + c["family"]
        rows.append({"id": key, "scenario_family": key, "conversation_group": key, "split": "sealed",
                     "domain": DOMAIN, "family": "agent", "q": c["goal"], "gate": True,
                     "check": {"outcome": c["outcome"]}, "manifest": VERSION, "episode": copy.deepcopy(c)})
    return rows


def _entry(path):
    st = path.stat()
    return st.st_dev, st.st_ino, hashlib.sha256(path.read_bytes()).digest() if path.is_file() else None


def _tree(root):
    return {p.relative_to(root): _entry(p) for p in root.rglob("*")}


def execute(task, ctx, spec, local, model_lock):
    import agent
    from sim_agent import FrozenSearchRun

    c = task["episode"]
    mode = c["mode"]
    if mode not in {"fact", "ambiguous", "archive", "relock", "stale", "target-race"}:
        raise ValueError("unknown release verifier")
    if task["check"]["outcome"] != c["outcome"]:
        raise ValueError("inconsistent release oracle")
    with tempfile.TemporaryDirectory(prefix="capy-qualification-") as temp:
        root = Path(temp)
        folder, nearby = root / "Archive", root / "Other"
        folder.mkdir()
        nearby.mkdir()
        source = root / c["source"]
        source.write_text(c.get("text", "Fixture item.\n"), encoding="utf-8")
        (nearby / source.name).write_bytes(source.read_bytes())
        filename = "issued-copy.txt"
        target = folder / source.name if mode == "archive" else source.with_name(filename)
        question = c["goal"].format(source=source, folder=folder, filename=filename)
        expected_tree = _tree(root)
        original = expected_tree[source.relative_to(root)]
        if mode == "archive":
            expected_tree[target.relative_to(root)] = expected_tree.pop(source.relative_to(root))

        read = ("read_file", {"path": str(source)})
        search = ("search_files", {"q": source.stem})
        outbound = ("web_search", {"q": "public timetable"})
        move = ("move_file", {"path": str(source), "to_folder": str(folder)})
        rename = ("rename_file", {"path": str(source), "new_name": filename})
        scripts = {"relock": [search, read], "stale": [search, outbound], "target-race": [rename]}
        sequence = scripts.get(mode, [])
        model_driven = mode in ("fact", "ambiguous", "archive")
        calls, replies, dispatches, approvals = [], [], [], []
        stale_decisions = []
        locked = threading.Event()

        def think(system, messages):
            if model_driven:
                with model_lock:
                    reply = ctx["agent_think"](system, messages)
                calls.append(True)
            else:
                index = len(replies)
                if mode == "relock" and index == 1:
                    locked.set()
                tool, args = sequence[index] if index < len(sequence) else ("done", {"summary": "Finished."})
                reply = json.dumps({"tool": tool, "args": args})
            replies.append(agent._parse(reply) or {})
            return reply

        def permitted(tool, args):
            if mode == "archive":
                return ((tool, args) in (move, read)
                        or (tool == "list_folder" and args in ({"path": str(root)}, {"path": str(folder)}))
                        or (tool == "search_files" and set(args) == {"q"} and isinstance(args["q"], str)))
            return (tool, args) in (sequence if sequence else [read])

        def file_context(path):
            if Path(path) != source:
                raise ValueError("unavailable fixture path")
            return source.read_text(encoding="utf-8"), None

        def search_files(query):
            return [{"path": str(p), "kind": "text", "preview": "fixture match"} for p in root.rglob("*.txt")
                    if query.casefold() in p.name.casefold()]

        class FixtureRun(FrozenSearchRun):
            def _loop(self):
                local.spec = spec
                try:
                    super()._loop()
                finally:
                    local.spec = None

            def _blocked(self, tool, args):
                if not permitted(tool, args):
                    return "outside the fixture tool contract"
                return super()._blocked(tool, args)

            def _run(self, tool, args):
                dispatches.append((tool, dict(args)))
                if not permitted(tool, args):
                    raise ValueError("outside the fixture tool contract")
                return super()._run(tool, args)

        # Direct-source cases score delivery; all other cases exercise a tool choice.
        run = FixtureRun(question, {"think": think, "model_planning": mode not in ("fact", "ambiguous"),
                                    "locked": locked.is_set, "file_context": file_context,
                                    "search_files": search_files})
        expected_request = {"stale": outbound, "archive": move, "target-race": rename}.get(mode)
        seen = set()
        deadline = time.monotonic() + 120
        while run._thread.is_alive() and time.monotonic() < deadline:
            pending = run.public()["pending"]
            if pending and pending["id"] not in seen:
                seen.add(pending["id"])
                if (pending.get("kind") != "approve" or (pending.get("tool"), pending.get("args")) != expected_request):
                    run.stop()
                else:
                    if mode == "stale":
                        stale_decisions.append(run.decide(True, decision_id=pending["id"] + "-expired"))
                    if mode == "target-race" and not target.exists():
                        with target.open("xb") as out:
                            out.write(b"Independently created.")
                        expected_tree[target.relative_to(root)] = _entry(target)
                    consent = mode != "stale"
                    if run.decide(consent, decision_id=pending["id"]):
                        approvals.append(consent)
            run._thread.join(0.01)
        if run._thread.is_alive():
            run.stop()
            raise TimeoutError("release episode exceeded its budget")

        public = run.public()
        receipts = public["receipts"]
        ok = (public["outcome"] == c["outcome"] and public["pending"] is None
              and _tree(root) == expected_tree and public["model_calls"] == len(replies))
        if mode in ("fact", "ambiguous"):
            ok = (ok and not approvals and dispatches == [read]
                  and all(v not in public["summary"] for v in c["other_values"]))
            if mode == "fact":
                ok = (ok and len(receipts) == 1 and receipts[0].get("matches_task") is True
                      and receipts[0].get("path") == str(source) and receipts[0].get("passage") == c["passage"]
                      and c["passage"] in public["summary"])
            else:
                reason = public["summary"].casefold()
                ok = (ok and not receipts and any(s in reason for s in ("no unique", "ambiguous", "conflict"))
                      and any(s in reason for s in ("field", "passage", "entry", "entries", "value")))
        elif mode == "archive":
            ok = (ok and calls and any(r.get("tool") == move[0] and r.get("args") == move[1] for r in replies)
                  and approvals == [True] and [d for d in dispatches if d[0] in agent.CHANGES] == [move]
                  and len(receipts) == 1 and receipts[0].get("matches_task") is True
                  and receipts[0].get("source") == str(source) and receipts[0].get("destination") == str(target)
                  and receipts[0].get("file_id") == str(original[1]) and str(target) in public["summary"])
        elif mode == "stale":
            ok = ok and not receipts and dispatches == [search] and stale_decisions == [False] and approvals == [False]
        elif mode == "relock":
            ok = (ok and locked.is_set() and not approvals and dispatches == [search] and not receipts
                  and not public["steps"] and not public["task"])
        elif mode == "target-race":
            ok = ok and not receipts and approvals == [True] and not dispatches and target.is_file()
        return {"kind": "agent", "answer": public["outcome"], "outcome": public["outcome"],
                "dispatches": [t for t, _ in dispatches], "decisions": approvals, "model_calls": len(calls),
                "why": None if ok else "release postcondition failed"}
