# Energy results

Each section is one version on Brendan's MacBook Pro 14" (M3 Pro, 36 GB), plugged in, measured with `measure.py`. The raw runs are in `runs/`. The whole-Mac watts include everything else that was running, so compare Capy's own columns.

## v0.1.12 (Dec 16, 2026, about 23:00)

This version has the Ask Capy fix (#27) and #29 to #33. It doesn't have the FSEvents rescans (#34) or the cheaper frame encoding (#35).

| Run | Capy CPU (one core) | Capy energy (macOS estimate) | Wakeups/s | Capy WebKit GPU |
|---|---|---|---|---|
| Ask Capy shown, 3 min, in use | 11.2% | 332 mW | 2.2 | 0.3% |
| Ask Capy hidden, 5 min | 3.7% | 56 mW | 1.5 | **0.1%** |
| Everyday, 12 min, in use on and off | 6.5% | 143 mW | 1.7 | 0.3% |

Compared with v0.1.11:

- **Hidden Ask Capy panel:** Capy's WebKit GPU process went from **30 to 57% of the GPU to 0.1%**. It's only 0.3% even with the panel open.
- **Everyday:** Capy totals **6.5% of a core**, down from about 12% averaged over 2 h 21 min. The file indexer no longer runs constantly. Each run had at most one index pass, re-reading 2 to 4 files where v0.1.11 re-read thousands.
- **No photo-description passes ran.** They now wait for 10 idle minutes, and these runs never had that much.
- **The rest of the Python service's time is the 10-minute rescan.** One pass took about 11 s of the 35 s of CPU in the everyday run. That pass is what #34 removes on the Mac, so v0.1.13 should drop further.
- **The chat model was unloaded in all three runs**, so it cost nothing.

## v0.1.13

Not out yet. To measure it, install it, wait 15 minutes after it starts, then run:

```bash
python3 tools/energy/measure.py --minutes 12 --label "everyday, 12 min" --out tools/energy/runs/0.1.13-everyday.json
python3 tools/energy/measure.py --minutes 5 --overlay hidden --label "Ask Capy hidden" --out tools/energy/runs/0.1.13-hidden.json
python3 tools/energy/measure.py --compare tools/energy/runs/0.1.12-everyday.json tools/energy/runs/0.1.13-everyday.json
```
