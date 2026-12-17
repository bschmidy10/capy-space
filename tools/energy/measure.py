#!/usr/bin/env python3
"""Measure Capy Space's energy use on a Mac, repeatably, without sudo.

    python3 tools/energy/measure.py --minutes 10 --label "idle, overlay hidden" --out energy.json

For the length of the run it records, for every process Capy Space is responsible for (the menu-bar app, the Python
service, the llama.cpp model servers, and its WebKit web-content and GPU processes):

  - CPU time and macOS's own per-process energy estimate (proc_pid_rusage ri_energy_nj, what Activity Monitor's
    Energy tab is built on), plus package idle wakeups;
  - GPU time per process where macOS reports it (IOGPUDeviceUserClient accumulatedGPUTime: Metal rendering such as
    the web views; llama.cpp compute does not show there), and whole-GPU utilization;
  - whole-Mac power from the battery controller's telemetry (about one reading a minute, so use runs of 5+ minutes;
    it includes everything else running on the Mac);
  - keyboard/mouse idle time, AC or battery, and the file-index and photo-description passes Capy logged.

Then it prints a table and, with --out, writes JSON that --compare can put side by side with another run:

    python3 tools/energy/measure.py --compare before.json after.json

Stdlib only; runs with the system python3 or Capy's bundled one. Nothing here needs admin rights, and it only reads.
"""
from __future__ import annotations

import argparse
import ctypes as C
import json
import os
import platform
import plistlib
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

APP = Path("/Applications/Capy Space.app")
DATA = Path.home() / "Library/Application Support/MyRecall/data"
LOG = DATA / "myrecall.log"

_FIELDS = ("user_time system_time pkg_idle_wkups interrupt_wkups pageins wired_size resident_size phys_footprint "
           "proc_start_abstime proc_exit_abstime child_user_time child_system_time child_pkg_idle_wkups "
           "child_interrupt_wkups child_pageins child_elapsed_abstime diskio_bytesread diskio_byteswritten "
           "cpu_time_qos_default cpu_time_qos_maintenance cpu_time_qos_background cpu_time_qos_utility "
           "cpu_time_qos_legacy cpu_time_qos_user_initiated cpu_time_qos_user_interactive billed_system_time "
           "serviced_system_time logical_writes lifetime_max_phys_footprint instructions cycles billed_energy "
           "serviced_energy interval_max_phys_footprint runnable_time flags user_ptime system_ptime pinstructions "
           "pcycles energy_nj penergy_nj").split()


class _RusageV6(C.Structure):
    _fields_ = [("uuid", C.c_uint8 * 16)] + [(n, C.c_uint64) for n in _FIELDS] + [("reserved", C.c_uint64 * 14)]


class _Timebase(C.Structure):
    _fields_ = [("numer", C.c_uint32), ("denom", C.c_uint32)]


_libc = C.CDLL(None)
_libc.proc_pid_rusage.argtypes = [C.c_int, C.c_int, C.c_void_p]
_responsible = _libc.responsibility_get_pid_responsible_for_pid
_responsible.restype, _responsible.argtypes = C.c_int, [C.c_int]
_tb = _Timebase()
_libc.mach_timebase_info(C.byref(_tb))
_NS_PER_TICK = _tb.numer / _tb.denom


def _run(*cmd) -> str:
    return subprocess.run(cmd, capture_output=True, text=True).stdout


# --------------------------------------------------------------------------- what to watch

def capy_main() -> int | None:
    out = _run("pgrep", "-f", str(APP / "Contents/MacOS/CapySpace"))
    pids = [int(p) for p in out.split()]
    return pids[0] if pids else None


def capy_processes(main: int) -> dict[int, str]:
    """pid -> short role for every process macOS holds Capy Space responsible for."""
    procs = {}
    for line in _run("ps", "-axo", "pid=,comm=").splitlines():
        m = re.match(r"\s*(\d+)\s+(.*)", line)
        if not m:
            continue
        pid, comm = int(m[1]), m[2]
        if pid == main or _responsible(pid) == main:
            procs[pid] = role(pid, comm)
    return procs


def role(pid: int, comm: str) -> str:
    args = _run("ps", "-o", "args=", "-p", str(pid)).strip()
    if "llama-server" in comm:
        if "--embedding" in args:
            return "photo embedder" if "--mmproj" in args else "text embedder"
        return "chat model"
    if "myrecall.py" in args:
        return "Python service"
    if "WebKit.GPU" in args:
        return "WebKit GPU"
    if "WebKit.WebContent" in args:
        return "WebKit content"
    if "WebKit.Networking" in args:
        return "WebKit network"
    if comm.endswith("/CapySpace"):
        return "menu-bar app"
    return Path(comm).name


def rusage(pid: int) -> dict | None:
    r = _RusageV6()
    if _libc.proc_pid_rusage(pid, 6, C.byref(r)) != 0:
        return None
    return {"cpu_s": (r.user_time + r.system_time) * _NS_PER_TICK / 1e9, "energy_j": r.energy_nj / 1e9,
            "idle_wakeups": r.pkg_idle_wkups, "footprint_mb": r.phys_footprint / 1e6}


def gpu_seconds() -> dict[int, float]:
    out = _run("ioreg", "-r", "-c", "IOGPUDeviceUserClient", "-l", "-w0")
    totals, pid = {}, None
    for line in out.splitlines():
        m = re.search(r'"IOUserClientCreator" = "pid (\d+),', line)
        if m:
            pid = int(m[1])
        for g in re.findall(r'"accumulatedGPUTime"=(\d+)', line):
            if pid is not None:
                totals[pid] = totals.get(pid, 0) + int(g) / 1e9
    return totals


def gpu_utilization() -> int | None:
    m = re.search(r'"Device Utilization %"=(\d+)', _run("ioreg", "-r", "-c", "IOAccelerator", "-d", "1"))
    return int(m[1]) if m else None


def system_load() -> tuple[int, int] | None:
    """(accumulated mW samples, sample count) from the battery controller; their deltas give average watts."""
    out = _run("ioreg", "-r", "-c", "AppleSmartBattery", "-w0")
    if '"PowerTelemetryData"' not in out:
        return None
    blob = out.split('"PowerTelemetryData"', 1)[1].split("}", 1)[0]
    d = dict((k, int(v)) for k, v in re.findall(r'"(\w+)"=(\d+)', blob))
    return d.get("AccumulatedSystemLoad"), d.get("SystemLoadAccumulatorCount")


def hid_idle_seconds() -> float:
    m = re.search(r'"HIDIdleTime" = (\d+)', _run("ioreg", "-c", "IOHIDSystem", "-d", "4"))
    return int(m[1]) / 1e9 if m else 0.0


def on_ac() -> bool:
    return "AC Power" in _run("pmset", "-g", "batt")


def app_version() -> str:
    try:
        with open(APP / "Contents/Info.plist", "rb") as f:
            return plistlib.load(f).get("CFBundleShortVersionString", "?")
    except OSError:
        return "?"


def log_passes(since: datetime) -> dict:
    """File-index and photo-description passes Capy logged since `since`."""
    out = {"index_passes": 0, "files_indexed": 0, "index_seconds": 0, "describe_passes": 0, "images_described": 0,
           "describe_seconds": 0}
    try:
        lines = LOG.read_text(errors="replace").splitlines()[-20000:]
    except OSError:
        return out
    for line in lines:
        try:
            at = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if at < since.replace(microsecond=0):
            continue
        m = re.search(r"fileindex indexed (\d+) files, removed \d+, in (\d+)s", line)
        if m:
            out["index_passes"] += 1
            out["files_indexed"] += int(m[1])
            out["index_seconds"] += int(m[2])
        m = re.search(r"fileindex described (\d+) images in (\d+)s", line)
        if m:
            out["describe_passes"] += 1
            out["images_described"] += int(m[1])
            out["describe_seconds"] += int(m[2])
    return out


def overlay(cmd: str) -> bool:
    """Show or hide the Ask Capy panel through the app's control socket (the verbs app/hubmac.py sends)."""
    import socket
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            s.connect(str(DATA / "overlay.sock"))
            s.sendall(cmd.encode() + b"\n")
            return s.recv(16).startswith(b"ok")
    except OSError:
        return False


# --------------------------------------------------------------------------- one run

def measure(minutes: float, interval: float, label: str) -> dict:
    main = capy_main()
    if main is None:
        raise SystemExit(f"Capy Space isn't running ({APP}).")
    started, t0 = datetime.now(), time.monotonic()
    procs = capy_processes(main)
    before = {pid: rusage(pid) for pid in procs}
    gpu0, load0 = gpu_seconds(), system_load()
    util, idle, ac = [], [], []
    end = t0 + minutes * 60
    while time.monotonic() < end:
        util.append(gpu_utilization())
        idle.append(hid_idle_seconds())
        ac.append(on_ac())
        for pid, name in capy_processes(main).items():
            if pid in procs:
                continue
            procs[pid] = name  # a model server that started mid-run: count it from its start
            before[pid] = {"cpu_s": 0.0, "energy_j": 0.0, "idle_wakeups": 0, "footprint_mb": 0.0}
        time.sleep(min(interval, max(0.0, end - time.monotonic())))
    secs = time.monotonic() - t0
    after = {pid: rusage(pid) for pid in procs}
    gpu1, load1 = gpu_seconds(), system_load()

    rows = {}
    for pid, name in procs.items():
        a, b = after.get(pid), before.get(pid)
        if not a or not b:  # exited during the run: its last stretch isn't counted
            continue
        r = rows.setdefault(name, {"cpu_pct": 0.0, "energy_w": 0.0, "wakeups_per_s": 0.0, "gpu_pct": 0.0,
                                   "footprint_mb": 0.0, "pids": []})
        r["cpu_pct"] += (a["cpu_s"] - b["cpu_s"]) / secs * 100
        r["energy_w"] += (a["energy_j"] - b["energy_j"]) / secs
        r["wakeups_per_s"] += (a["idle_wakeups"] - b["idle_wakeups"]) / secs
        r["gpu_pct"] += max(0.0, gpu1.get(pid, 0) - gpu0.get(pid, 0)) / secs * 100
        r["footprint_mb"] += a["footprint_mb"]
        r["pids"].append(pid)
    total = {k: sum(r[k] for r in rows.values()) for k in ("cpu_pct", "energy_w", "wakeups_per_s", "gpu_pct",
                                                           "footprint_mb")}
    watts = None
    if load0 and load1 and load1[1] > load0[1]:
        watts = (load1[0] - load0[0]) / (load1[1] - load0[1]) / 1000
    utils = [u for u in util if u is not None]
    return {
        "label": label, "version": app_version(), "started": started.isoformat(timespec="seconds"),
        "seconds": round(secs), "mac": platform.mac_ver()[0], "machine": _run("sysctl", "-n", "machdep.cpu.brand_string").strip(),
        "on_ac": all(ac) if ac else None, "user_idle_min_s": round(min(idle), 1) if idle else None,
        "user_idle_max_s": round(max(idle), 1) if idle else None,
        "processes": rows, "capy_total": total,
        "gpu_utilization_avg_pct": round(sum(utils) / len(utils), 1) if utils else None,
        "system_watts_avg": None if watts is None else round(watts, 1),
        "log": log_passes(started),
    }


# --------------------------------------------------------------------------- output

def table(run: dict) -> str:
    lines = [f"Capy Space {run['version']} - {run['label']} - {run['seconds']} s from {run['started']}",
             f"{'process':<16}{'CPU %':>8}{'energy mW':>10}{'wakeups/s':>11}{'GPU %':>8}{'memory MB':>11}"]
    for name, r in sorted(run["processes"].items(), key=lambda kv: -kv[1]["energy_w"]):
        lines.append(f"{name[:15]:<16}{r['cpu_pct']:>8.2f}{r['energy_w'] * 1000:>10.1f}{r['wakeups_per_s']:>11.1f}"
                     f"{r['gpu_pct']:>8.1f}{r['footprint_mb']:>11.0f}")
    t = run["capy_total"]
    lines.append(f"{'Capy total':<16}{t['cpu_pct']:>8.2f}{t['energy_w'] * 1000:>10.1f}{t['wakeups_per_s']:>11.1f}"
                 f"{t['gpu_pct']:>8.1f}{t['footprint_mb']:>11.0f}")
    lines.append(f"whole GPU busy {run['gpu_utilization_avg_pct']}% avg; whole Mac {run['system_watts_avg']} W avg "
                 f"(everything running); on AC: {run['on_ac']}; keyboard/mouse idle {run['user_idle_min_s']}-"
                 f"{run['user_idle_max_s']} s")
    lg = run["log"]
    lines.append(f"log: {lg['index_passes']} index passes ({lg['files_indexed']} files, {lg['index_seconds']} s), "
                 f"{lg['describe_passes']} photo-description passes ({lg['images_described']} images, "
                 f"{lg['describe_seconds']} s)")
    return "\n".join(lines)


def compare(paths: list[str]) -> str:
    runs = [json.loads(Path(p).read_text()) for p in paths]
    names = sorted({n for r in runs for n in r["processes"]})
    head = f"{'':<16}" + "".join(f"{(r['version'] + ' ' + r['label'])[:22]:>24}" for r in runs)
    out = [head]
    for metric, fmt in (("energy_w", "{:.4f} W"), ("cpu_pct", "{:.2f}% CPU"), ("wakeups_per_s", "{:.1f} wk/s"),
                        ("gpu_pct", "{:.1f}% GPU")):
        out.append(f"-- {metric}")
        for n in names + ["Capy total"]:
            vals = [(r["capy_total"] if n == "Capy total" else r["processes"].get(n, {})).get(metric) for r in runs]
            out.append(f"{n[:15]:<16}" + "".join(f"{(fmt.format(v) if v is not None else '-'):>24}" for v in vals))
    out.append(f"{'whole Mac W':<16}" + "".join(f"{str(r['system_watts_avg']):>24}" for r in runs))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--interval", type=float, default=5, help="seconds between GPU/idle samples")
    ap.add_argument("--label", default="as is")
    ap.add_argument("--out", help="write the run as JSON here")
    ap.add_argument("--overlay", choices=("shown", "hidden"),
                    help="first show Ask Capy, then (hidden) hide it again after 10 s, so a run measures one state")
    ap.add_argument("--compare", nargs="+", metavar="JSON", help="print saved runs side by side and exit")
    a = ap.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("macOS only.")
    if a.compare:
        print(compare(a.compare))
        return
    if a.overlay:
        if not overlay("show"):
            raise SystemExit("Couldn't reach Capy Space's control socket to show Ask Capy.")
        time.sleep(10)
        if a.overlay == "hidden":
            overlay("hide")
            time.sleep(5)
    try:
        run = measure(a.minutes, a.interval, a.label)
    finally:
        if a.overlay == "shown":
            overlay("hide")
    print(table(run))
    if a.out:
        Path(a.out).write_text(json.dumps(run, indent=2))


if __name__ == "__main__":
    main()
