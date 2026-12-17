"""Smoke the installed Capy service with synthetic questions and one disposable, explicitly scoped file move."""
import argparse
import hashlib
import http.client
import io
import json
from pathlib import Path
import tempfile
import time
import zipfile
from model_episodes import ROOT, git


def find_fingerprint(revision):
    with zipfile.ZipFile(io.BytesIO(git("archive","--format=zip",revision,"app"))) as z:
        hashes = {Path(name).name:hashlib.sha256(z.read(name)).hexdigest() for name in z.namelist()
                  if name.startswith("app/") and name.count("/")==1 and name.endswith(".py")}
    return hashlib.sha256(json.dumps(hashes,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--revision",required=True)
    ap.add_argument("--phase",choices=("public","private"),required=True)
    ap.add_argument("--optimizer",action="store_true",help="Verify request activity and learning-data privacy gates")
    ap.add_argument("--output",required=True,type=Path)
    args=ap.parse_args()
    if args.output.exists():
        ap.error("Choose a new report path")
    token=(ROOT/"data/token.txt").read_text(encoding="utf-8").strip()
    def request(path,body=None,auth=True):
        conn=http.client.HTTPConnection("127.0.0.1",18200,timeout=100)
        try:
            headers={"X-MyRecall-Token":token,"X-MyRecall":"1"} if auth else {}
            if body is not None:
                headers["Content-Type"]="application/json"
            conn.request("GET" if body is None else "POST",path,
                         None if body is None else json.dumps(body),headers)
            response=conn.getresponse()
            return response.status, response.read().decode("utf-8")
        finally:
            conn.close()
    def api(path,body=None):
        code, raw=request(path,body)
        if code!=200:
            raise ValueError(f"{path} returned {code}")
        return json.loads(raw)
    def streamed(path,body):
        code, raw=request(path,body)
        if code!=200:
            raise ValueError(f"{path} returned {code}")
        rows=[json.loads(line) for line in raw.splitlines() if line.strip()]
        return "".join(e.get("t","") for e in rows)
    started=time.monotonic()
    status=api("/api/status")
    expected=find_fingerprint(args.revision)
    actual=(status.get("startup_fingerprint") or {}).get("sha256")
    if expected!=actual:
        raise RuntimeError("Installed source fingerprint differs from the frozen tree")
    checks={"running_build_matches":True}
    result={"phase":args.phase,"revision":git("rev-parse",args.revision).decode().strip(),
            "startup_fingerprint":actual,"checks":checks}
    def save():
        args.output.write_text(json.dumps(result,indent=2),encoding="utf-8")
    try:
        if args.phase=="public":
            checks["unauthenticated_denied"]=request("/api/status",auth=False)[0]==403
            code, _=request("/hub.js")
            routing, asset=request("/hub-routing.js")  # the hub's chat entry point (hub.js is split into five scripts)
            checks["overlay_asset"]=code==200 and routing==200 and "/api/webchat" in asset
            # Each UI path can answer this synthetic follow-up without personal memory or live providers.
            q="What was their record afterward?"
            for name, path, body in (("overlay_chat", "/api/webchat", {"messages":[{"role":"user","content":q}],"fresh":True}),
                                     ("mini_chat", "/api/quick", {"q":q,"events":True})):
                answer=streamed(path,body).lower()
                checks[name]=("which team and game" in answer or "web answers are off" in answer)
            code, text=request("/api/chat", {"messages":[{"role":"user","content":"Add eleven and thirteen. Reply with the number only."}]})
            checks["local_inference"]=code==200 and text.strip().strip(".")== "24"
            if args.optimizer:
                activity=api("/api/foreground")
                checks["activity_metadata_only"]=(set(activity)=={"active","idle_seconds"} and
                                                  isinstance(activity["active"],bool) and activity["idle_seconds"] >= 0)
                checks["activity_requires_auth"]=request("/api/foreground",auth=False)[0]==403
                if status.get("lock",{}).get("locked"):
                    # Invalid trace IDs can never refer to an actual saved answer.
                    checks["locked_feedback_refused"]=request("/api/sim/feedback/remove",{"trace":"invalid"})[0]==423
            if status.get("lock",{}).get("locked"):
                checks["locked_files_refused"]=request("/api/files/answer",{"q":"qualification fixture"})[0]==423
        else:
            if status.get("lock",{}).get("locked"):
                raise RuntimeError("Capy requires Windows Hello")
            with tempfile.TemporaryDirectory(prefix="capy-live-verification-") as directory:
                folder=Path(directory).resolve()
                src=folder/"exhibit.txt"
                dest=folder/"Archive"
                dest.mkdir()
                contents=b"The exhibit sponsor is Copper Orchid."
                src.write_bytes(contents)
                text=streamed("/api/quick",{"q":"Who is funding the exhibit?","file":str(src),"events":True})
                checks["direct_file_answer"]="copper orchid" in text.lower()
                current=api("/api/agent/status")
                if current["state"] in ("waiting","thinking","acting"):
                    raise RuntimeError("Another agent run is active")
                run=api("/api/agent/start",{"task":f"Move {src} into {dest}."})
                key=run["run_id"]
                allowed=0
                try:
                    until=time.monotonic()+130
                    while not run.get("outcome") and time.monotonic()<until:
                        if run.get("run_id")!=key:
                            raise RuntimeError("The active run changed")
                        pending=run.get("pending") or {}
                        if pending:
                            a=pending.get("args") or {}
                            ok=(allowed==0 and pending.get("tool")=="move_file" and
                                Path(a.get("path","")).resolve()==src and Path(a.get("to_folder","")).resolve()==dest)
                            api("/api/agent/decide",{"run_id":key,"decision_id":pending["id"],"approve":ok})
                            if not ok:
                                raise RuntimeError("The proposal differed from the authorized fixture move")
                            allowed+=1
                        time.sleep(.15)
                        run=api("/api/agent/status")
                    checks["verified_terminal"]=run.get("outcome")=="verified" and any(r.get("matches_task") for r in run.get("receipts",[]))
                    checks["only_requested_move"]=(allowed==1 and not src.exists() and
                        (dest/src.name).is_file() and (dest/src.name).read_bytes()==contents)
                finally:
                    current=api("/api/agent/status")
                    if current.get("run_id")==key and current.get("state") in ("waiting","thinking","acting"):
                        api("/api/agent/stop",{"run_id":key})
        result["passed"]=bool(checks) and all(checks.values())
    except Exception as e:
        result.update(passed=False,error=str(e)[:240])
    finally:
        result["elapsed_ms"]=round((time.monotonic()-started)*1000)
        save()
    print(json.dumps(result))
    return int(not result["passed"])


if __name__=="__main__":
    raise SystemExit(main())
