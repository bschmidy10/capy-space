"""Compare local proposers and bounded source selection on public, synthetic tasks."""
import argparse
from contextlib import ExitStack
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import urllib.request
from model_episodes import LOCAL, ROOT, model_server, power_source

# Only development questions enter proposer prompts. All comparisons use the same checkpoint.
DEV = [("Give me the seven-day outlook for Orchard Bay.", "week"),
       ("Seven day outlook for Linden Point?", "week")]
FRESH = [("What is the 7-day outlook for Cedar Bend?", "week"),
         ("Seven-day outlook in Bramble Falls?", "week"),
         ("Weather next week in Elm Crossing?", "week"),
         ("Is it warm in Fir Hollow now?", "now"),
         ("Weather tomorrow in Ash Vale?", "tomorrow")]
ROUTES = [("Their record afterward?", "7-4"), ("Their current record?", "22-11"),
          ("Their win-loss tally afterward?", "7-4"), ("Their scoreline?", "Local Oaks 3"),
          ("Their tally?", "clarification")]


def intents(sim, web, spec, rows):
    sim._local.spec = spec
    try:
        return [web.weather_intent(q)["name"] == answer for q, answer in rows]
    finally:
        sim._local.spec = None


def continuation(sim, web, base, history, mode, seed, endpoint, model):
    failures = [
        dict(id=("weather:orchard-bay","weather:linden-point")[i], q=q, check={"intent":target}, kind="weather", intent="now",
             domain="fixture-intent", family="weather", answer="current conditions",
             why="incorrect forecast period", data="synthetic intent test")
        for i,(q,target) in enumerate(DEV)
    ]
    prompt = sim.proposer_prompt(base, failures, [], history, [], 1, mode)
    system = sim.PROPOSER_SYSTEM
    started = time.perf_counter()
    row = {"mode":mode, "seed":seed, "prompt_chars":len(prompt) + len(system),
           "prompt_sha256":hashlib.sha256((system+prompt).encode()).hexdigest(), "calls":1}
    try:
        body = json.dumps({"model":model,"messages":[{"role":"system","content":system},{"role":"user","content":prompt}],
                           "max_tokens":320,"temperature":0.35,"seed":seed,"stream":False}).encode()
        req = urllib.request.Request(endpoint + "/chat/completions", body, {"Content-Type":"application/json"})
        with LOCAL.open(req,timeout=120) as response:
            obj = json.load(response)
        row["usage"] = obj.get("usage")
        candidates = sim._parse(obj["choices"][0]["message"].get("content") or "")
        if not candidates:
            raise ValueError("No parseable proposal")
        proposal = candidates[0]["edits"]
        spec, problems = sim.apply_edits(copy.deepcopy(base), copy.deepcopy(proposal))
        why = sim.too_specific(proposal, failures)
        if problems or why:
            raise ValueError("Ineligible candidate: " + str(problems or why))
        row.update(edits=proposal, dev=intents(sim, web, spec, DEV), fresh=intents(sim, web, spec, FRESH))
    except Exception as exc:
        row.update(error=str(exc)[:200], dev=intents(sim, web, base, DEV), fresh=intents(sim, web, base, FRESH))
    row["ms"] = round((time.perf_counter()-started)*1000)
    return row


def prior(sim, web, base):
    # Reproduce an earlier overly broad change on a different public fixture. Compact and full
    # views receive exactly this same measured record. New towns and fresh prompts stay out.
    change = [{"op":"set_weather_intent","name":"week","mode":"template","pattern":"outlook"}]
    old, _ = sim.apply_edits(copy.deepcopy(base), change)
    past = [("Weather outlook in Stone Bridge?", "week"), ("Weather next week in Rock Elm?", "week")]
    before, after = intents(sim, web, base, past), intents(sim, web, old, past)
    attempt = dict(trial_id="synthetic-outlook/0", round=1, what="Replaced a forecast period pattern.",
                   edits=change, predicted=["prior-0"], fixed=[f"prior-{i}" for i in range(2) if after[i] and not before[i]],
                   regressed=[f"prior-{i}" for i in range(2) if before[i] and not after[i]], accepted=False,
                   note="Preserve working forecast durations when extending vocabulary.",
                   observations=[dict(question=q, expected=t, old_ok=a, new_ok=b) for (q,t),a,b in zip(past,before,after)])
    return {"problems":[{"id":"P1","name":"Forecast period classification","attempts":[attempt]}]}


def routing(backend, endpoint, model, seed):
    import websearch as web
    from unittest.mock import patch
    team = {"id":"oak","name":"Oaks","league":"mlb"}
    event = {"id":"fixture-game","date":"2025-06-01T19:00:00Z","state":"post","completed":True,"league":"mlb",
             "away":{"id":"oak","name":"Oaks","full":"Local Oaks","score":"3","winner":True,"postgame_record":"7-4"},
             "home":{"id":"pine","name":"Pines","full":"Local Pines","score":"1","winner":False,"postgame_record":"4-7"}}
    prior = {"kind":"sports","q":"Oaks game","team":team,"event":event}
    trials = []
    with patch.object(web,"prior_turn",return_value=prior), patch.object(web,"team_info",return_value={"record":"22-11"}), \
         patch.object(web,"scoreboard",return_value=[]), patch.object(web,"lookup",side_effect=AssertionError("outside fixture")):
        for question, expected in ROUTES:
            row = {"case":question, "expected":expected}
            for policy in ("fixed","bounded"):
                ep = {"url":endpoint,"model":model,"instance":(os.getpid(),seed),"attribution":{"model":model}}
                def choose(q, options, work):
                    return backend.bounded_choice(q, options, lambda attempt: ep, work, {model:{"repairs":1,"timeout":30}})
                start = time.perf_counter()
                info = web.grounded_lookup(web.resolve_request(question, "fixture"),{},
                                           decide=choose if policy=="bounded" else None)
                answer = info.get("answer") or info.get("need") or ""
                correct = (("?" in answer and not info.get("answer")) if expected=="clarification" else expected in answer)
                row[policy] = {"correct":correct,"calls":len(info["work"]),"answer":answer,"outcome":info["outcome"],
                               "work":info["work"],"ms":round((time.perf_counter()-start)*1000)}
            trials.append(row)
    return trials

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--server",choices=("active","cpu","npu"),required=True)
    p.add_argument("--gguf",type=Path)
    p.add_argument("--repeat",type=int,default=2)
    p.add_argument("--output",required=True,type=Path)
    args=p.parse_args()
    if args.output.exists():
        p.error("Choose a new result file")
    with tempfile.TemporaryDirectory(prefix="capy-policy-") as directory, ExitStack() as cleanup:
        os.environ["LOCALAPPDATA"] = directory
        os.environ["MYRECALL_ROOT"] = str(Path(directory)/"MyRecall")
        sys.path.insert(0,str(ROOT/"app"))
        import sim, websearch, llmbackend
        cleanup.callback(websearch.STORE.c.close)
        base=copy.deepcopy(sim.SEED)
        mem=prior(sim,websearch,base)
        with model_server(args.server,args.gguf) as (endpoint,model,load):
            result={"format":1,"model":model,"backend":args.server,"power":power_source(),"load_seconds":load,
                    "initial_fresh":intents(sim,websearch,base,FRESH),"prior":mem,"continuation":[],"routing":[]}
            def save():
                tmp=args.output.with_suffix(".tmp")
                tmp.write_text(json.dumps(result,indent=2),encoding="utf-8")
                tmp.replace(args.output)
            args.output.parent.mkdir(parents=True,exist_ok=True)
            for i in range(args.repeat):
                modes=["none","full","compact"]
                for mode in modes[i%3:]+modes[:i%3]:
                    row=continuation(sim,websearch,base,mem,mode,421+i,endpoint,model)
                    result["continuation"].append(row)
                    save()
                    print(model,mode,row.get("fresh"),row.get("error",""),flush=True)
                result["routing"].extend(routing(llmbackend,endpoint,model,i))
                save()


if __name__ == "__main__":
    main()
