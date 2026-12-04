"""Sample system-wide Mac battery draw for matched Capy on/off runs."""

import argparse
import json
import re
import statistics
import subprocess
import time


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--interval", type=int, default=5)
    args = parser.parse_args()
    if not 5 <= args.seconds <= 3600 or not 1 <= args.interval <= args.seconds:
        parser.error("Choose 5 to 3600 seconds and a positive sampling interval.")
    began = time.monotonic()
    deadline = began + args.seconds
    samples = []
    while time.monotonic() < deadline:
        external, watts = battery()
        if external:
            raise SystemExit("The charger is connected. Use runs with the same battery conditions.")
        samples.append(watts)
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(remaining, args.interval))
    print(json.dumps({"label": args.label, "samples": len(samples),
                      "median_system_watts": round(statistics.median(samples), 2),
                      "mean_system_watts": round(statistics.mean(samples), 2),
                      "lowest_system_watts": round(min(samples), 2),
                      "highest_system_watts": round(max(samples), 2)}, indent=2))


if __name__ == "__main__":
    main()
