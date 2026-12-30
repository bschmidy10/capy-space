"""energy.py questions.json out.json --server S --model M [--mmproj P] [--flags "..."] [--runs N] [--label L]

Asks the questions like tune.py run, and measures the GPU's energy and the server's memory on a Mac, without sudo. The
counter covers the whole GPU, so other apps add to it: compare medians. An M3 Pro on this macOS reports nothing for the
CPU, so that is given as CPU seconds."""
import argparse, ctypes, ctypes.util, json, re, shlex, statistics, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tune

cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
io = ctypes.CDLL("/usr/lib/libIOReport.dylib")
P, U = ctypes.c_void_p, ctypes.c_uint64


def sig(f, res, *args):
    f.restype, f.argtypes = res, list(args)
    return f


cfstr = sig(cf.CFStringCreateWithCString, P, P, ctypes.c_char_p, ctypes.c_uint32)
S = lambda s: cfstr(None, s.encode(), 0x08000100)  # noqa: E731
getstr = sig(cf.CFStringGetCString, ctypes.c_bool, P, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32)
value = sig(cf.CFDictionaryGetValue, P, P, P)
count = sig(cf.CFArrayGetCount, ctypes.c_long, P)
at = sig(cf.CFArrayGetValueAtIndex, P, P, ctypes.c_long)
channels = sig(io.IOReportCopyChannelsInGroup, P, P, P, U, U, U)
subscribe = sig(io.IOReportCreateSubscription, P, P, P, ctypes.POINTER(P), U, P)
sample = sig(io.IOReportCreateSamples, P, P, P, P)
delta = sig(io.IOReportCreateSamplesDelta, P, P, P, P)
name = sig(io.IOReportChannelGetChannelName, P, P)
unit = sig(io.IOReportChannelGetUnitLabel, P, P)
integer = sig(io.IOReportSimpleGetIntegerValue, ctypes.c_int64, P, ctypes.c_int32)


def text(s):
    b = ctypes.create_string_buffer(256)
    return b.value.decode() if s and getstr(s, b, 256, 0x08000100) else ""


class Energy:
    """Joules used since the last read, by part of the chip."""
    def __init__(self):
        ch = channels(S("Energy Model"), None, 0, 0, 0)
        self.sub_ch = P()
        self.sub = subscribe(None, ch, ctypes.byref(self.sub_ch), 0, None)
        self.last = sample(self.sub, self.sub_ch, None)

    def read(self):
        now = sample(self.sub, self.sub_ch, None)
        items = value(delta(self.last, now, None), S("IOReportChannels"))
        self.last, out = now, {}
        for i in range(count(items)):
            c = at(items, i)
            n, u = text(name(c)), text(unit(c)).strip()
            k = ("cpu" if n.endswith("CPU Energy") else "gpu" if n == "GPU Energy" else "ane" if n.startswith("ANE")
                 else "dram" if n.startswith("DRAM") else None)
            if k:
                out[k] = out.get(k, 0) + integer(c, 0) * {"mJ": 1e-3, "uJ": 1e-6, "nJ": 1e-9}[u]
        return out


def cpu_seconds(pid):
    t = subprocess.run(["ps", "-o", "cputime=", "-p", str(pid)], capture_output=True, text=True).stdout.strip() or "0"
    return sum(float(x) * 60**i for i, x in enumerate(reversed(t.split(":"))))


def footprint(pid):
    rss = int(subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout or 0) / 2**20
    out = subprocess.run(["footprint", str(pid)], capture_output=True, text=True).stdout
    m = re.search(r"Footprint:\s*([\d.]+)\s*(KB|MB|GB)", out)
    return rss, float(m[1]) * {"KB": 2**-20, "MB": 2**-10, "GB": 1}[m[2]] if m else 0


a = argparse.ArgumentParser()
a.add_argument("requests"); a.add_argument("out")
for f in ("server", "model", "mmproj", "flags", "label"):
    a.add_argument("--" + f, default="")
a.add_argument("--runs", type=int, default=2)
a = a.parse_args()
items = json.loads(Path(a.requests).read_text())
e = Energy()
time.sleep(5)
idle = sum(e.read().values()) / 5
t0 = time.time()
rows, watts = [], []
with tune.Server(a, shlex.split(a.flags)) as server:
    load = time.time() - t0
    tune.ask({"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1})
    warm = time.time() - t0
    cpu0 = cpu_seconds(server.proc.pid)
    for n in range(a.runs):
        for it in items:
            e.read()
            r = tune.ask({**it["body"], "seed": 100 + n})
            j = e.read()
            rows.append({"id": it["id"], "half": it["half"], "kind": it["kind"], "run": n, "joules": round(sum(j.values()), 2),
                         "parts": j, "problems": tune.problems(it["check"], r["text"]), **r})
    cpu = (cpu_seconds(server.proc.pid) - cpu0) / len(rows)
    rss, foot = footprint(server.proc.pid)
med = lambda k: statistics.median(r[k] for r in rows)  # noqa: E731
busy = sum(r["total"] for r in rows)
net = sorted(r["joules"] - idle * r["total"] for r in rows)
Path(a.out).write_text(json.dumps({"label": a.label, "flags": a.flags, "idle_w": idle, "load": load, "rss": rss, "foot": foot, "results": rows}, ensure_ascii=False, indent=1))
kinds = list(dict.fromkeys(r["kind"] for r in rows))
cell = lambda x: f"{sum(not r['problems'] for r in x)}/{len(x)}"  # noqa: E731
print(f"{a.label}: {cell(rows)} | " + " ".join(f"{k} {cell([r for r in rows if r['kind'] == k])}" for k in kinds))
print(f"  first {med('first'):.2f}s total {med('total'):.2f}s mean {busy / len(rows):.2f}s tok/s {med('tok_s'):.0f} | GPU {statistics.median(net):.1f} J median {net[int(len(net) * .9)]:.1f} J p90, idle {idle:.1f} W | CPU {cpu:.2f} s/answer | rss {rss:.1f} GB footprint {foot:.1f} GB | load {load:.1f}s warm {warm:.1f}s", flush=True)
