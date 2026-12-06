"""Sample system-wide Mac battery draw for matched Capy on/off runs."""

import argparse
import json
import re
import statistics
import subprocess
import time
from math import ceil
from pathlib import Path


def battery():
    result = subprocess.run(["/usr/sbin/ioreg", "-r", "-c", "AppleSmartBattery", "-l", "-w0"],
                            check=True, capture_output=True, text=True, timeout=4)
    keys = r'"(InstantAmperage|Voltage|ExternalConnected)"\s*=\s*(-?\d+|Yes|No)'
    values = dict(re.findall(keys, result.stdout))
    if len(values) != 3:
        raise RuntimeError("The Mac battery is unavailable.")
    milliamps = int(values["InstantAmperage"])
    if milliamps >= 1 << 63:
        milliamps -= 1 << 64
    return values["ExternalConnected"] == "Yes", -milliamps * int(values["Voltage"]) / 1_000_000


def cpu_percent(pids):
    result = subprocess.run(["/bin/ps", "-p", ",".join(map(str, pids)), "-o", "%cpu="],
                            check=True, capture_output=True, text=True, timeout=4)
    values = [float(line) for line in result.stdout.splitlines() if line.strip()]
    if len(values) != len(pids):
        raise RuntimeError("One of the measured processes stopped.")
    return sum(values)


def overlay_percentiles(log):
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - 1024 * 1024))
        entries = stream.read().decode("utf-8", errors="replace")
    metrics = {}
    for name in ("visible_ms", "composer_ready_ms"):
        matches = re.findall(rf"\b{name}=([0-9]+)$", entries, re.M)[-60:]
        samples = sorted(map(int, matches))
        if samples:
            metrics[name] = {"samples": len(samples), "median": statistics.median(samples),
                             "p95": samples[ceil(len(samples) * 0.95) - 1]}
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--interval", type=int, default=5)
    parser.add_argument("--pid", type=int, action="append", default=[], help="Capy process ID to sample for idle CPU. Repeat for the service.")
    parser.add_argument("--overlay-log", type=Path, help="Optional Capy overlay-mac.log for reveal and composer timing percentiles.")
    args = parser.parse_args()
    if not 5 <= args.seconds <= 3600 or not 1 <= args.interval <= args.seconds:
        parser.error("Choose 5 to 3600 seconds and a positive sampling interval.")
    if any(pid < 1 for pid in args.pid) or len(set(args.pid)) != len(args.pid):
        parser.error("Provide distinct positive process IDs.")
    began = time.monotonic()
    deadline = began + args.seconds
    samples = []
    process_samples = []
    while time.monotonic() < deadline:
        external, watts = battery()
        if external:
            raise SystemExit("The charger is connected. Use runs with the same battery conditions.")
        samples.append(watts)
        if args.pid:
            process_samples.append(cpu_percent(args.pid))
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(remaining, args.interval))
    report = {"label": args.label, "samples": len(samples),
              "median_system_watts": round(statistics.median(samples), 2),
              "mean_system_watts": round(statistics.mean(samples), 2),
              "lowest_system_watts": round(min(samples), 2),
              "highest_system_watts": round(max(samples), 2)}
    if process_samples:
        report["median_capy_cpu_percent"] = round(statistics.median(process_samples), 2)
        report["peak_capy_cpu_percent"] = round(max(process_samples), 2)
    if args.overlay_log:
        report["overlay"] = overlay_percentiles(args.overlay_log)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
