# Measuring Capy Space's energy use on a Mac

`measure.py` gives a repeatable energy reading of the installed Capy Space. It needs no admin rights and only reads. Run it before and after a change, or before and after an update, and compare the results.

```bash
python3 tools/energy/measure.py --minutes 10 --label "everyday" --out before.json
# …update or change something…
python3 tools/energy/measure.py --minutes 10 --label "everyday" --out after.json
python3 tools/energy/measure.py --compare before.json after.json
```

`--overlay shown` measures with Ask Capy open. `--overlay hidden` opens it, hides it, then measures, which checks that a hidden panel costs nothing.

## What it records

It records each process Capy Space is responsible for: the menu-bar app, the Python service, each llama.cpp model server, and its WebKit processes.

| Column | Source |
|---|---|
| CPU % | `proc_pid_rusage` user + system time, as a share of one core |
| energy mW | `proc_pid_rusage` `ri_energy_nj`, macOS's own per-process energy estimate (the basis of Activity Monitor's Energy tab) |
| wakeups/s | package idle wakeups, which keep the CPU from sleeping |
| GPU % | `IOGPUDeviceUserClient` `accumulatedGPUTime`. This covers Metal rendering such as the web views. llama.cpp compute doesn't show here, so use the energy column for the models. |
| memory MB | physical footprint at the end |

It also records:
- How busy the whole GPU was.
- Whole-Mac watts from the battery controller's telemetry. This updates about once a minute and includes everything else running, so use it for runs of 5 minutes or more on a quiet Mac.
- Keyboard and mouse idle time.
- AC or battery power.
- The file-index and photo-description passes Capy logged during the run.

`powermetrics` would give per-component watts but needs `sudo`. This script deliberately avoids it.

## Baseline: v0.1.11 on an M3 Pro (Dec 16, 2026)

These were measured before the energy fixes (PRs 27 and 29 to 35), with one-off tools that have since become this script:

- **Over 2 h 21 min of normal use:** the Python service averaged 5.0% of a core, the text embedder 3.4%, and the chat model 3.1%. Capy totalled about 12% of a core around the clock.
- **Indexing never went idle:** in 12 days the log showed 31.6 h of file indexing and 8.7 h of photo descriptions. 31,934 files changed per day under the index roots.
- **Photo descriptions:** whole-Mac power went from about 24 W to 48–59 W while they ran.
- **A 10-minute rescan with nothing new:** about 19 s of Python CPU, mostly the folder walk and reading the encrypted file list.
- **Capy's WebKit GPU process with Ask Capy hidden:** 30–57% of the GPU.
- **A loaded, idle chat model:** about 1% CPU and 3–5 wakeups/s.
- **Screen history while in use:** about 4–5% of a core, mostly OCR and WebP encoding of each saved frame.

Results for later versions are in `results.md`.
