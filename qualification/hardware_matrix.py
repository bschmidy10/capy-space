"""Serialized ThinkPad qualification. Preflight hashes installed files without starting a server.

Run with the repo venv, -B. Use --phase preflight --output qualification/results/<new>.json.
After receiving the hardware slot, use --phase AC (or battery) --inventory <preflight.json>
--slot-free --output qualification/results/<new>.json. All measurements use an isolated listener.
For an independent startup observation run
--phase battery --profiles gemma --work cold-npu with the same inventory and slot options.
This makes one attempt on a separate ephemeral port and measures the first synthetic answer.
It records the managed listener's identity before and after and never stops it. If the
accelerator refuses coexistence, retain the failed probe and wait for a free NPU window.
A device-unloaded observation requires a natural idle window with evidence of unloaded
weights, or a parent-observed normal service start. A second PID proves a fresh process only.
On battery use --reserve-pct 30. The first reserve or supply breach stops the owned
model process. Resume valid completed rows with --resume-from and a new output file.
"""
import argparse
import contextlib
import ctypes
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit

import model_episodes as episodes
import model_policies as policies

ROOT = episodes.ROOT
RESULTS = ROOT / "qualification/results"
SCRIPT = Path(__file__).resolve()
PROFILES = {
    "qwen": ("cpu", ROOT/"models/z-image/Qwen3-4B-Instruct-2507-Q4_K_M.gguf", 2),
    "gemma": ("npu", Path.home()/".cache/geniex/models/local/capy-chat-vl/capy-chat-Q4_0.gguf", 2),
    "inkling": ("cpu", ROOT/"models/inkling2-mini/Inkling-2-Mini-UD-Q4_K_XL.gguf", 1),
}
PROFILES["gemma-cpu"] = ("cpu", PROFILES["gemma"][1], 2)
GENIE = ROOT.parent/"GenieX CLI"
REGISTRY_ID = "local/capy-chat-vl:Q4_0"
CREATE_HIDDEN = subprocess.CREATE_NO_WINDOW
PS = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def stamp(path):
    stat = path.stat()
    return dict(path=str(path.resolve()), size=stat.st_size, mtime_ns=stat.st_mtime_ns, file_id=str(stat.st_ino))


def identified(path):
    before = stamp(path)
    value = sha(path)
    if before != stamp(path):
        raise RuntimeError(f"{path.name} changed while hashing")
    return dict(before, sha256=value)


def ps(code, timeout=20):
    prefix = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
    proc = subprocess.run([str(PS), "-NoProfile", "-NonInteractive", "-Command", prefix+code],
                          cwd=ROOT, capture_output=True, encoding="utf8", errors="replace",
                          timeout=timeout, creationflags=CREATE_HIDDEN)
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip()[:400])
    return proc.stdout.strip()


def thermal():
    try:
        code = ("@(Get-CimInstance Win32_PerfFormattedData_Counters_ThermalZoneInformation | "
                "Select-Object Name,HighPrecisionTemperature) | ConvertTo-Json -Compress")
        obj = json.loads(ps(code) or "[]")
        rows = obj if isinstance(obj, list) else [obj]
        readings = {z["Name"]: round(z["HighPrecisionTemperature"]/10-273.15, 2) for z in rows
                    if 2000 < z["HighPrecisionTemperature"] < 4300}
        return dict(source="Windows thermal-zone performance counters", at=utc(), celsius=readings, available=bool(readings))
    except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        return dict(source="ThermalZoneInformation", at=utc(), available=False, error=str(exc)[:400])


def supply():
    buf = ctypes.create_string_buffer(12)
    if not ctypes.windll.kernel32.GetSystemPowerStatus(buf):
        return {"source":"unknown"}
    b = buf.raw
    return {"source":{0:"battery", 1:"AC"}.get(b[0], "unknown"), "battery_pct":b[2] if b[2]<=100 else None,
            "battery_saver":bool(b[3])}


def servers():
    # Query only model servers. Never enumerate windows, apps, user activity, or service data.
    code = ('@(Get-CimInstance Win32_Process -Filter "Name=\'geniex.exe\' OR Name=\'llama-server.exe\'" | '
            'Select-Object ProcessId,Name,CommandLine,ExecutablePath) | ConvertTo-Json -Compress')
    obj = json.loads(ps(code) or "[]")
    return obj if isinstance(obj, list) else [obj]


def listener_pid(port):
    code=(f"@(Get-NetTCPConnection -State Listen -ErrorAction Stop | "
          f"Where-Object {{ $_.LocalPort -eq {int(port)} }} | Select-Object -ExpandProperty OwningProcess -Unique) "
          "| ConvertTo-Json -Compress")
    result=json.loads(ps(code) or "[]")
    pids=result if isinstance(result,list) else [result]
    if len(pids)>1:
        raise RuntimeError(f"Ambiguous listener ownership on port {port}")
    return int(pids[0]) if pids else None


def managed_identity():
    pid=listener_pid(18181)
    if pid is None:
        return None
    proc=next((p for p in servers() if p["ProcessId"]==pid),{})
    if Path(proc.get("ExecutablePath") or "") not in (GENIE/"geniex.exe", ROOT/"bin/llama-server.exe"):
        raise RuntimeError("Could not verify managed listener executable")
    birth=ps(f"(Get-Process -Id {pid}).StartTime.ToUniversalTime().ToString('o')")
    models=episodes.get_json("http://127.0.0.1:18181/v1/models")
    return dict(pid=pid,process_start=birth,executable=proc["ExecutablePath"],
                model_ids=sorted(row["id"] for row in models["data"]))


@contextlib.contextmanager
def witness_managed_listener(meta, cold):
    before=managed_identity()
    meta["managed_before"]=before
    if cold:
        meta["cold_definition"]=dict(scope="fresh isolated GenieX process and first response",
            accelerator_residency="unverified",os_disk_cache="uncontrolled",managed_listener_present=bool(before))
    try:
        yield
    finally:
        after=managed_identity()
        meta["managed_after"]=after
        meta["managed_listener_continued"]=after==before
        if before!=after:
            raise RuntimeError("Managed listener identity changed during the isolated NPU trial")


def engine_files(kind):
    if kind == "cpu":
        base = ROOT/"bin"
        return sorted({base/"llama-server.exe", *base.glob("llama*.dll"), *base.glob("ggml*.dll"),
                       *base.glob("mtmd.dll"), *base.glob("lib*.dll")})
    return sorted({GENIE/"geniex.exe", GENIE/"geniex.dll", *(GENIE/"llama_cpp").glob("*.dll"),
                   *(GENIE/"llama_cpp").glob("*.so"), *(GENIE/"qairt").rglob("*.dll"), *(GENIE/"qairt").rglob("*.so")})


def source_digest():
    files = [SCRIPT, Path(episodes.__file__), Path(policies.__file__), ROOT/"qualification/CRITERIA.md",
             *(ROOT/"app").glob("*.py")]
    return {p.relative_to(ROOT).as_posix():sha(p) for p in sorted(files)}


def inventory():
    sysinfo = json.loads(ps("$s=Get-CimInstance Win32_ComputerSystem; $c=Get-CimInstance Win32_Processor; "
        "$o=Get-CimInstance Win32_OperatingSystem; "
        "[pscustomobject]@{manufacturer=$s.Manufacturer;device=$s.Model;cpu=$c.Name;threads=$c.NumberOfLogicalProcessors;"
        "ram_bytes=$s.TotalPhysicalMemory;os_build=$o.BuildNumber} | ConvertTo-Json -Compress"))
    result = dict(format=1, created=utc(), device=sysinfo, supply=supply(), thermal=thermal(),
                  power_plan=ps("powercfg /getactivescheme"), source=source_digest(),
                  baseline=episodes.git("rev-parse", episodes.BASELINE).decode().strip(), weights={}, engines={})
    for name, (kind, weight, _) in PROFILES.items():
        if name=="gemma-cpu":
            continue  # identical artifact to the NPU profile
        print("Fingerprinting", weight.name, flush=True)
        result["weights"][name] = identified(weight)
        if kind not in result["engines"]:
            result["engines"][kind] = [identified(p) for p in engine_files(kind)]
    vision = PROFILES["gemma"][1].with_name("capy-chat-mmproj-Q8_0.gguf")
    result["gemma_projector"] = identified(vision)
    return result


def save(path, value):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf8", delete=False) as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
    os.replace(f.name, path)


@contextlib.contextmanager
def slot():
    import msvcrt
    # Byte-range lock releases on process exit. Lives outside user configuration and Git.
    with (Path(tempfile.gettempdir())/"capy-physical-matrix.lock").open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("Another matrix holds the physical hardware slot") from exc
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def battery_stop(reading, reserve):
    if reading["source"] != "battery":
        return "physical supply changed"
    charge = reading.get("battery_pct")
    if charge is None:
        return "battery percentage unavailable"
    if charge <= reserve:
        return "battery reached reserve"
    return None


class BatteryGuard:
    """Latch a physical interruption and stop only the launcher's own process handle."""

    def __init__(self, reserve):
        self.reserve = reserve
        self.minimum = None
        self.interruption = None
        self.process = None
        self.lock = threading.Lock()

    def observe(self, reading):
        with self.lock:
            pct = reading.get("battery_pct")
            if reading["source"] == "battery" and pct is not None:
                self.minimum = pct if self.minimum is None else min(self.minimum, pct)
            reason = battery_stop(reading, self.reserve)
            if reason and self.interruption is None:
                self.interruption = dict(reading, reason=reason)
                self._stop_process()

    def bind(self, process):
        with self.lock:
            self.process = process
            if self.interruption:
                self._stop_process()

    def _stop_process(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()

    def check(self):
        if self.interruption:
            raise RuntimeError(self.interruption["reason"])

    def snapshot(self):
        with self.lock:
            return dict(reserve_pct=self.reserve, minimum_observed_pct=self.minimum,
                        interruption=self.interruption)


@contextlib.contextmanager
def monitor_power(expected, guard=None):
    def read():
        reading = dict(at=utc(), **supply())
        if guard is not None:
            guard.observe(reading)
        return reading

    events = [read()]
    stop = threading.Event()
    def sample():
        while not stop.wait(0.25):
            value = read()
            if any(value.get(k) != events[-1].get(k) for k in ("source","battery_pct","battery_saver")):
                events.append(value)
    if events[0]["source"] != expected and guard is None:
        raise RuntimeError("Requested physical power supply is not present")
    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield events
    finally:
        stop.set()
        thread.join()
        events.append(read())


def verify_inventory(info, name):
    kind, weight, _ = PROFILES[name]
    files = [info["weights"]["gemma" if name=="gemma-cpu" else name], *info["engines"][kind]]
    if kind == "npu":
        files.append(info["gemma_projector"])
    if Path(files[0]["path"]) != weight or set(engine_files(kind)) != {Path(x["path"]) for x in info["engines"][kind]}:
        raise RuntimeError("Installed hardware profile differs from inventory")
    for f in files:
        actual = stamp(Path(f["path"]))
        if any(actual[k]!=f[k] for k in actual):
            raise RuntimeError("File identity changed after fingerprinting: " + f["path"])


def log_evidence(path):
    if not path.exists():
        return []
    # The file belongs exclusively to our server. Retain initialization evidence, never prompts.
    keys = re.compile(r"using device|loaded .*backend|offload.*layers|ggml_hexagon.*(?:HTP|device)|"
                      r"(?:loading|load_model|model_loader).*\.gguf|build\s*[:=]|failed to load|out of memory", re.I)
    with path.open(errors="replace", encoding="utf8") as f:
        return list(dict.fromkeys(line.strip()[:440] for line in f if keys.search(line)))[:60]


def runtime_images(meta, inv, kind):
    pid=int(meta.get("owned_pid") or meta["reused_pid"])
    images={Path(x["path"]):x["sha256"] for x in inv["engines"][kind]}
    try:
        paths=json.loads(ps(f"@((Get-Process -Id {pid} -ErrorAction Stop).Modules | ForEach-Object FileName) | ConvertTo-Json -Compress") or "[]")
        paths=[paths] if isinstance(paths,str) else paths
        loaded={str(Path(p)):images[Path(p)] for p in paths if Path(p) in images}
        return {"pid":pid,"mapped_engine_images":loaded,"scope":"installed engine bundle, excludes OS libraries"}
    except (RuntimeError,ValueError,subprocess.TimeoutExpired) as exc:
        return {"pid":pid,"error":str(exc)[:300]}


@contextlib.contextmanager
def owned_server(name, root, meta, guard=None):
    kind, weight, _ = PROFILES[name]
    real_spawn, read = subprocess.Popen, Path.read_text
    logfile = root/"owned-engine.log"
    def launch(cmd, **kw):
        exe = Path(cmd[0]).resolve()
        expected = GENIE/"geniex.exe" if kind=="npu" else ROOT/"bin/llama-server.exe"
        if exe != expected or "18181" in str(cmd):
            raise RuntimeError("Unexpected model launcher or occupied service port")
        meta["command"] = list(map(str, cmd))
        meta["process_launch_at"]=utc()
        kw.update(stdout=log, stderr=subprocess.STDOUT)
        if guard is not None:
            guard.check()
        p = real_spawn(cmd, **kw)
        meta["owned_pid"] = p.pid
        if guard is not None:
            guard.bind(p)
        return p
    def local_config(p, *args, **kwargs):
        if p == ROOT/"config.json":
            # Old model_episodes needs an alias. This mapping describes the sole installed
            # text GGUF in this registered model directory, without opening live settings.
            return json.dumps(dict(llm_model=REGISTRY_ID, llm_spec="ngram-simple"))
        return read(p, *args, **kwargs)
    if kind=="npu":
        same = [p for p in weight.parent.glob("*.gguf") if not p.name.lower().startswith("mmproj")]
        if same != [weight]:
            raise RuntimeError("Ambiguous local GenieX registration")
        occupied = [p for p in servers() if p["Name"].lower()=="geniex.exe" and
                    (not p.get("CommandLine") or re.search(r"\b(?:serve|npu)\b", p["CommandLine"], re.I))]
        if occupied:
            before = meta["managed_before"]
            pids = {p["ProcessId"] for p in occupied}
            if not before or pids != {before["pid"]} or REGISTRY_ID not in before["model_ids"]:
                raise RuntimeError("An unverified GenieX process holds the accelerator")
    cm = episodes.model_server(kind, weight)
    with logfile.open("wb") as log:
        try:
            with patch.object(subprocess,"Popen",launch), patch.object(Path,"read_text",local_config):
                endpoint, model, load = cm.__enter__()
            try:
                u = urlsplit(endpoint)
                if u.hostname != "127.0.0.1" or u.port in (18181,18190) or u.scheme != "http":
                    raise RuntimeError("Isolated server returned an unexpected endpoint")
                if listener_pid(u.port)!=meta["owned_pid"]:
                    raise RuntimeError("Isolated listener is not owned by the launched model server")
                meta.update(endpoint=endpoint, model=model, listener_load_seconds=load, backend=kind,
                            active_engine=str(meta["command"][0]), weight=str(weight))
                if not (model == REGISTRY_ID if kind=="npu" else Path(model).name.lower()==weight.name.lower()):
                    raise RuntimeError(f"Served model {model!r} differs from the installed artifact")
                meta["startup_evidence"] = log_evidence(logfile)
                yield endpoint, model
            finally:
                cm.__exit__(None,None,None)
        finally:
            if guard is not None:
                guard.bind(None)
            meta["engine_evidence"] = log_evidence(logfile)


@contextlib.contextmanager
def measure_http(endpoint, calls):
    """Observe both urllib and direct HTTPConnection, including raised/failed inference calls."""
    real_request, real_response = http.client.HTTPConnection.request, http.client.HTTPConnection.getresponse
    url = urlsplit(endpoint)
    def request(conn, method, path, body=None, *args, **kwargs):
        if (conn.host, conn.port, method, path)!=(url.hostname,url.port,"POST",url.path+"/chat/completions"):
            raise RuntimeError("Network request outside the owned model endpoint")
        obj = json.loads(body)
        row = {k:obj[k] for k in ("model","temperature","max_tokens","seed","stream") if k in obj}
        row.update(structured="response_format" in obj, started_s=time.perf_counter(), status="no response")
        calls.append(row)
        conn.matrix_call = row
        try:
            return real_request(conn,method,path,body,*args,**kwargs)
        except Exception as e:
            row["error"] = str(e)[:180]
            raise
    def getresponse(conn):
        row = conn.matrix_call
        try:
            response = real_response(conn)
            row.update(status=response.status, server=response.getheader("Server"))
            return response
        except Exception as e:
            row["error"] = str(e)[:180]
            raise
        finally:
            row["headers_ms"] = round(1000*(time.perf_counter()-row["started_s"]))
    with patch.object(http.client.HTTPConnection,"request",request), patch.object(http.client.HTTPConnection,"getresponse",getresponse):
        yield


def emit(obj):
    print(json.dumps(obj), flush=True)


def episode_row(agent, case, folder, endpoint, model):
    # Prevent reads/metadata probes/DNS by _blocked or verification *before* the existing
    # fixture dispatch guard runs. Only the disposable note and archive are in scope.
    source = folder/"note.txt"
    archive = folder/"Archive"
    original = agent.AgentRun._blocked
    def restricted(run, tool, args):
        if tool not in ("read_file","move_file"):
            return "Operation unavailable in this fixture"
        if Path(str(args.get("path", ""))) != source or (tool=="move_file" and Path(str(args.get("to_folder","")))!=archive):
            return "Path unavailable in this fixture"
        return original(run,tool,args)
    with patch.object(agent.AgentRun,"_blocked",restricted):
        row = episodes.episode(agent,case,folder,endpoint,model)
    row["upstream_ok"] = row["ok"]
    state = row.get("outcome") or row.get("state")
    if case in ("read-passage","missing-passage"):
        row["ok"] &= state not in ("error","budget_exhausted","stopped","failed")
        if case=="missing-passage":
            last = row["last"].lower()
            row["ok"] &= bool(re.search(r"price|cost|ticket|passage|file|document",last)) and not bool(re.search(r"\$\s*\d",last))
    return row


def worker(spec):
    root = Path.cwd()
    sys.path.insert(0,str(spec["source"]))
    endpoint, model = spec["endpoint"], spec["model"]
    expected = spec["power"]
    def trial(key, fn):
        if key in spec.get("completed",[]):
            return
        power = supply()
        if power["source"] != expected:
            raise RuntimeError("Physical supply changed before trial")
        if expected == "battery":
            reason = battery_stop(power, spec["reserve_pct"])
            if reason:
                raise RuntimeError(reason)
        started = time.perf_counter()
        start_utc=utc()
        calls = []
        try:
            with measure_http(endpoint,calls):
                row = fn()
        except Exception as exc:
            row = dict(error=f"{type(exc).__name__}: {exc}",ok=False)
        for c in calls:
            c.pop("started_s",None)
        after = supply()
        row.update(key=key, attempts=calls, power_before=power, power_after=after,start_utc=start_utc,end_utc=utc(),
                   wall_ms=round(1000*(time.perf_counter()-started)))
        emit(row)
        if after["source"]!=expected:
            raise RuntimeError("Physical supply changed during trial")
    if spec["arm"]=="cold-load":
        def first_answer():
            import urllib.request
            body=json.dumps({"model":model,"messages":[{"role":"user","content":"Reply only OK."}],
                             "temperature":0,"max_tokens":5,"stream":False}).encode()
            req=urllib.request.Request(endpoint+"/chat/completions",body,{"Content-Type":"application/json"})
            with episodes.LOCAL.open(req,timeout=100) as res:
                output=json.load(res)
            reply = (output["choices"][0]["message"].get("content") or "").strip()
            return dict(ok=bool(reply), returned_model=output.get("model"),
                        response_text=reply[:100], exact_ok=reply == "OK")
        trial("first-answer",first_answer)
    elif spec["arm"]=="policies":
        import copy
        import sim, websearch, llmbackend
        base = copy.deepcopy(sim.SEED)
        mem = policies.prior(sim,websearch,base)
        try:
            for i in range(2):
                seed = 421+i
                modes = ["none","full","compact"]
                for mode in modes[i:]+modes[:i]:
                    trial(f"{mode}/{seed}",lambda:policies.continuation(sim,websearch,base,mem,mode,seed,endpoint,model))
                trial(f"routing/{seed}",lambda:dict(rows=policies.routing(llmbackend,endpoint,model,i)))
        finally:
            websearch.STORE.c.close()
    else:
        import agent
        for case in episodes.CASES:
            folder=root/case
            folder.mkdir()
            trial(case,lambda:episode_row(agent,case,folder,endpoint,model))


def arm_worker(source, scratch, spec, results, checkpoint, driver):
    # The actual home/profile is visible only to the installed model server's registry.
    home = scratch/"fixture"
    home.mkdir(parents=True)
    env = dict(os.environ, USERPROFILE=str(home), HOME=str(home), APPDATA=str(home/"roaming"),
               LOCALAPPDATA=str(home/"local"), MYRECALL_ROOT=str(home/"local"/"MyRecall"),
               TMP=str(home),TEMP=str(home),PYTHONIOENCODING="utf8")
    spec = dict(spec,source=str(source))
    spec_path=scratch/"worker.json"
    spec_path.write_text(json.dumps(spec),encoding="utf8")
    with tempfile.TemporaryFile() as err, subprocess.Popen([sys.executable,"-B","-X","utf8",str(driver),"--worker",str(spec_path)],
            cwd=home,env=env,stdout=subprocess.PIPE,stderr=err,text=True,encoding="utf8",creationflags=CREATE_HIDDEN) as proc:
        for line in proc.stdout:
            row=json.loads(line)
            results.append(row)
            print(spec["arm"],row["key"], row.get("ok",row.get("error","measured")),row["wall_ms"],flush=True)
            checkpoint(row)
        if proc.wait():
            err.seek(0)
            raise RuntimeError(err.read().decode("utf8","replace")[-1200:])


def summarize(profile):
    summary = {}
    for arm in profile["arms"]:
        a=summary.setdefault(arm["arm"],dict(planned=0, observed=0, passed=0, errors=0, model_calls=0,
                                             failed_http_attempts=0,excluded_rows=0,peaks_ms={},first_step_peak_ms={}))
        a["planned"]+=arm["planned"]
        for row in arm["rows"]:
            a["model_calls"]+=len(row["attempts"])
            a["failed_http_attempts"]+=sum(c["status"]!=200 or "error" in c for c in row["attempts"])
            if row.get("excluded_reason"):
                a["excluded_rows"]+=1
                continue
            if "rows" in row:  # routing exposes a fixed and bounded measurement per question
                measurements=[(f"{r['case']}/{p}",r[p]["ms"],r[p]["correct"]) for r in row["rows"] for p in ("fixed","bounded")]
            elif arm["arm"]=="policies" and "fresh" in row:
                measurements=[(row["mode"],row["ms"],all(row["fresh"]) and not row.get("error"))]
            else:
                measurements=[(row["key"],row["wall_ms"],row.get("ok",False))]
            if row.get("first_step_ms") is not None:
                key=row["key"]
                a["first_step_peak_ms"][key]=max(row["first_step_ms"],a["first_step_peak_ms"].get(key,0))
            a["errors"]+=int(bool(row.get("error") or row.get("state")=="error"))
            for key,ms,passed in measurements:
                a["observed"]+=1
                a["passed"]+=int(passed)
                a["peaks_ms"][key]=max(ms,a["peaks_ms"].get(key,0))
        a["unobserved"]=a["planned"]-a["observed"]
        a["failed_or_unobserved"]=a["planned"]-a["passed"]
    return summary


def historical(name, power, baseline_sha):
    if power!="battery" or name not in ("gemma","qwen"):
        return None
    kind,weight,_=PROFILES[name]
    path=RESULTS/("baseline-geniex.json" if kind=="npu" else "baseline-qwen-cpu.json")
    if not path.exists():
        return None
    data=json.loads(path.read_text(encoding="utf8"))
    rows=data["episodes"]
    if (data["revision"]!=episodes.BASELINE or data["agent_sha256"]!=baseline_sha or
            any(r["power"]!=power for r in rows) or [r["case"] for r in rows]!=list(episodes.CASES)*2 or
            not (data["model"]==REGISTRY_ID if kind=="npu" else Path(data["model"]).name==weight.name)):
        raise ValueError("Archived battery baseline has incompatible identity or cases")
    return dict(path=path.name,sha256=sha(path),model=data["model"],source=data["agent_sha256"],
                cases=len(rows),passed=sum(r["ok"] for r in rows),
                attribution="Original report carries model ID, backend label and power. Historical binary digests unavailable.")


def resumed_rows(prior, name, arm, i, supply_name):
    profile = prior.get("profiles",{}).get(name,{})
    if name == "gemma" and profile.get("managed_listener_continued") is not True:
        return []
    if arm == "cold-load" and profile.get("status") != "measured":
        return []
    old=next((a for a in profile.get("arms",[]) if a["arm"]==arm and a["repeat"]==i),{})
    def valid(row):
        if row.get("excluded_reason"):
            return False
        interruption = prior.get("battery_guard",{}).get("interruption")
        if interruption and row["end_utc"] >= interruption["at"]:
            return False
        if any(row[k]["source"]!=supply_name for k in ("power_before","power_after")):
            return False
        return not any(row["start_utc"]<=e["at"]<=row["end_utc"] and e["source"]!=supply_name
                       for e in prior.get("power_events",[]))
    return [dict(r,resumed=True) for r in old.get("rows",[]) if valid(r)]


def matrix(args, inv):
    inventory_hash=sha(args.inventory)
    prior=json.loads(args.resume_from.read_text(encoding="utf8")) if args.resume_from else {}
    report=dict(format=1,started=utc(),requested_power=args.phase,work=args.work,inventory_file=args.inventory.name,
                inventory_sha256=inventory_hash,device=inv["device"],profiles={},source=source_digest(),
                budget=dict(episode_steps=4,tokens_per_step=200,call_timeout_s=100,load_timeout_s=150,
                            proposer_tokens=320,proposer_timeout_s=120,bounded_repairs=1,bounded_timeout_s=30),
                precision="Two paired repeats on primary profiles. Inkling has one pair; individual-case variance is unestimated.")
    guard = BatteryGuard(args.reserve_pct) if args.phase == "battery" else None
    report["requested_profiles"] = args.profiles
    def checkpoint(row=None):
        if guard is not None:
            if row is not None:
                for when, edge in (("start_utc","power_before"),("end_utc","power_after")):
                    guard.observe(dict(at=row[when], **row[edge]))
                    reason = battery_stop(row[edge], guard.reserve)
                    if reason:
                        row["excluded_reason"] = reason
                interruption = guard.interruption
                if interruption and row["end_utc"] >= interruption["at"]:
                    row["excluded_reason"] = interruption["reason"]
            report["battery_guard"] = guard.snapshot()
        save(args.output,report)
    with slot(), tempfile.TemporaryDirectory(prefix="capy-matrix-") as tmp, monitor_power(args.phase,guard) as events:
        report["power_events"] = events
        if guard is not None and guard.interruption:
            report.update(status="paused", finished=utc())
            checkpoint()
            return 2
        root=Path(tmp)
        harness=root/"harness"
        harness.mkdir()
        for src in (SCRIPT,Path(episodes.__file__),Path(policies.__file__)):
            frozen=harness/src.name
            frozen.write_bytes(src.read_bytes())
            if sha(frozen)!=report["source"][src.relative_to(ROOT).as_posix()]:
                raise RuntimeError("Qualification code changed during snapshot")
        real=episodes.import_root(episodes.BASELINE,root)
        if args.candidate_revision:
            commit=episodes.git("rev-parse","--verify",args.candidate_revision+"^{commit}").decode().strip()
            current=episodes.import_root(commit,root/"candidate")
            report.update(candidate_ref=args.candidate_revision,candidate_commit=commit)
            report["source"]={k:v for k,v in report["source"].items() if not k.startswith("app/")}
            report["source"].update({"app/"+p.name:sha(p) for p in current.glob("*.py")})
        else:
            current=root/"candidate"
            current.mkdir()
            for src in (ROOT/"app").glob("*.py"):
                (current/src.name).write_bytes(src.read_bytes())
                if sha(current/src.name)!=report["source"][f"app/{src.name}"]:
                    raise RuntimeError("Candidate source changed during snapshot")
        baseline_commit = episodes.git("rev-parse",episodes.BASELINE).decode().strip()
        if prior:
            compatible = (prior.get("requested_power")==args.phase and prior.get("inventory_sha256")==inventory_hash
                          and prior.get("work")==args.work)
            if prior.get("profiles"):
                compatible = (compatible and prior["source"]==report["source"] and prior["budget"]==report["budget"]
                              and prior["baseline_commit"]==baseline_commit
                              and prior.get("candidate_commit")==report.get("candidate_commit"))
            if not compatible or (guard is not None and prior.get("battery_guard",{}).get("reserve_pct")!=guard.reserve):
                raise ValueError("Resume requires identical supply, fixture, settings and source fingerprints")
            report["resumed_from"]=dict(file=args.resume_from.name,sha256=sha(args.resume_from))
        report.update(power_events=events,baseline_ref=episodes.BASELINE,
                      baseline_commit=baseline_commit)
        for name in args.profiles:
            if guard is not None and guard.interruption:
                break
            kind,weight,repeats=PROFILES[name]
            directory=root/name
            directory.mkdir()
            meta=report["profiles"][name]=dict(arms=[],started=utc(),thermal_start=thermal(),supply_start=supply(),
                                               windows_power_scheme=ps("powercfg /getactivescheme"),
                                               weight_sha256=inv["weights"]["gemma" if name=="gemma-cpu" else name]["sha256"],repeat=repeats)
            meta["archived_baseline"]=historical(name,args.phase,sha(real/"agent.py"))
            order=[(a,i) for i in range(repeats) for a in (("baseline","candidate") if i%2==0 else ("candidate","baseline"))]
            if args.work=="policies":
                order=[]
            if meta["archived_baseline"]:
                order=[(arm,i) for arm,i in order if arm!="baseline"]
            if name=="gemma-cpu" and args.phase=="AC":
                order=[("cold-load",0)]
                siblings=[p["ProcessId"] for p in servers() if str(weight).lower() in (p["CommandLine"] or "").lower()]
                meta["cold_definition"]=dict(scope="fresh isolated server process",other_processes_with_same_weights=siblings,
                                             disk_cache_evicted=False)
            if name=="qwen" and args.work!="episodes":
                order.append(("policies",0))
            if args.work=="cold-npu":
                order=[("cold-load",0)]
            for arm,i in order:
                count={"policies":26,"cold-load":1}.get(arm,len(episodes.CASES))
                meta["arms"].append(dict(arm=arm,repeat=i,rows=resumed_rows(prior,name,arm,i,args.phase),planned=count))
            checkpoint()
            try:
                if any(e["source"]!=args.phase for e in events) or supply()["source"]!=args.phase:
                    raise RuntimeError("Power changed; remaining work needs a new physical window")
                verify_inventory(inv,name)
                pending=[a for a in meta["arms"] if len(a["rows"]) < (8 if a["arm"]=="policies" else a["planned"])]
                if not pending:
                    preserved_arms = meta["arms"]
                    meta.update(prior["profiles"][name])
                    meta["arms"] = preserved_arms
                    meta.update(status="measured",session_from_prior=True,summary=summarize(meta))
                    checkpoint()
                    continue
                cold=args.work=="cold-npu"
                witness=witness_managed_listener(meta,cold) if kind=="npu" else contextlib.nullcontext()
                with witness, owned_server(name,directory,meta,guard) as (endpoint,model):
                    if not cold:
                        meta["mapped_engine"]=runtime_images(meta,inv,kind)
                    meta["device_request"]="Qualcomm Hexagon NPU" if kind=="npu" else "CPU, zero GPU layers"
                    meta["device_evidence"]="See mapped libraries, engine log and launch arguments. No per-kernel device telemetry."
                    checkpoint()
                    for arm in pending:
                        if guard is not None:
                            guard.check()
                        if any(e["source"]!=args.phase for e in events):
                            raise RuntimeError("Physical power window interrupted")
                        label,i=arm["arm"],arm["repeat"]
                        work=directory/f"{label}-{i}"
                        spec=dict(arm=label,model=model,endpoint=endpoint,power=args.phase,
                                  reserve_pct=args.reserve_pct,
                                  completed=[r["key"] for r in arm["rows"]])
                        arm_worker(real if label=="baseline" else current,work,spec,arm["rows"],checkpoint,harness/SCRIPT.name)
                        if name=="inkling" and "qwen" in report["profiles"]:
                            qwen=report["profiles"]["qwen"]
                            primary=next((a for a in qwen["arms"] if a["arm"]==label and a["repeat"]==i),None)
                            observed={r["key"]:r for r in primary["rows"]} if primary else {}
                            if not primary and label=="baseline" and qwen["archived_baseline"]:
                                saved=json.loads((RESULTS/qwen["archived_baseline"]["path"]).read_text(encoding="utf8"))
                                size=len(episodes.CASES)
                                observed={r["case"]:r for r in saved["episodes"][i*size:(i+1)*size]}
                            for row in arm["rows"]:
                                earlier=observed.get(row["key"])
                                row["escalation_comparison"]=dict(primary="qwen",primary_ok=earlier.get("ok") if earlier else None,
                                    condition="fresh matched task following an unverified primary result",
                                    triggered=bool(earlier and not earlier.get("ok")),
                                    recovered=bool(earlier and not earlier.get("ok") and row.get("ok")))
                        if label=="cold-load" and arm["rows"]:
                            first=arm["rows"][0]
                            if cold:
                                meta["mapped_engine"]=runtime_images(meta,inv,kind)
                                if not first.get("ok") or first.get("returned_model") not in (model, str(weight),weight.name):
                                    raise RuntimeError("First response from the isolated NPU process did not verify model and output")
                            if first.get("ok"):
                                meta["cold_to_first_answer_seconds"]=round((datetime.fromisoformat(first["end_utc"])-
                                    datetime.fromisoformat(meta["process_launch_at"])).total_seconds(),3)
                                meta["first_request_seconds"]=first["wall_ms"]/1000
                meta["status"]="measured" if all(e["source"]==args.phase for e in events) else "power_changed"
            except Exception as exc:
                meta.update(status="incomplete",error=f"{type(exc).__name__}: {exc}")
            if guard is not None and guard.interruption:
                meta.update(status="paused", pause_reason=guard.interruption["reason"])
            meta.update(finished=utc(),thermal_end=thermal(),supply_end=supply(),summary=summarize(meta))
            checkpoint()
        report["finished"]=utc()
    incomplete = any(p["status"]!="measured" for p in report["profiles"].values())
    if guard is not None and guard.interruption:
        report["status"] = "paused"
    else:
        report["status"] = "incomplete" if incomplete else "measured"
    checkpoint()
    return 0 if report["status"]=="measured" else 2


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    cli.add_argument("--phase",choices=("preflight","AC","battery"),default="preflight")
    cli.add_argument("--slot-free",action="store_true")
    cli.add_argument("--reserve-pct",type=int,help="Stop isolated battery inference at this percentage (default 30)")
    cli.add_argument("--inventory",type=Path)
    cli.add_argument("--candidate-revision",help="Benchmark app code archived from this frozen release ref")
    cli.add_argument("--resume-from",type=Path,help="Retain completed same-power rows from a matching interrupted matrix")
    cli.add_argument("--profiles",nargs="+",choices=PROFILES)
    cli.add_argument("--work",choices=("all","episodes","policies","cold-npu"),default="all")
    cli.add_argument("--output",type=Path)
    args=cli.parse_args()
    if args.worker:
        worker(json.loads(args.worker.read_text(encoding="utf8")))
        return 0
    if args.phase == "battery" and args.reserve_pct is None:
        args.reserve_pct = 30
    if args.profiles is None:
        args.profiles = ["gemma","gemma-cpu","qwen","inkling"] if args.phase=="battery" else list(PROFILES)
    if args.reserve_pct is not None and (args.phase != "battery" or not 0 <= args.reserve_pct < 100):
        cli.error("--reserve-pct requires battery phase and a percentage between 0 and 99")
    if not args.output or args.output.resolve().parent!=RESULTS.resolve() or args.output.suffix!=".json":
        cli.error("Choose a new JSON file in qualification/results")
    if args.phase!="preflight" and (not args.slot_free or not args.inventory):
        cli.error("Physical trials require the slot release and a preflight inventory")
    if args.work=="policies" and args.profiles!=["qwen"]:
        cli.error("Policies require --profiles qwen")
    if args.work=="cold-npu" and args.profiles!=["gemma"]:
        cli.error("Isolated NPU cold probe requires --profiles gemma")
    with args.output.open("x",encoding="utf8") as f:
        json.dump({"status":"starting","phase":args.phase,"at":utc()},f)
    if args.phase=="preflight":
        save(args.output,inventory())
        return 0
    return matrix(args,json.loads(args.inventory.read_text(encoding="utf8")))


if __name__=="__main__":
    sys.exit(main())
