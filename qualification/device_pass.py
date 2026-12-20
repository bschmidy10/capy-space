"""Record an attended regression pass. Never read capture, clipboard or conversation content."""
import argparse
import json
import platform
import sys
import time
from pathlib import Path

CASES = {
    "upgrade": "Install over the previous signed build. Check version, permissions, favorites and a synthetic saved chat.",
    "shortcuts": "Use Check shortcuts and test each enabled trigger. Then open/close 10 times. No window chooser.",
    "escape": "Use Escape from Home, a menu, composition and a dialog. Verify focus returns to the previous app.",
    "modes": "Type a synthetic draft. Cycle panel, window and overlay 12 times. Confirm focus and no blank screen.",
    "sleep": "Sleep, wake and unlock. Check the first shortcut, draft, lock state and stale previews.",
    "displays": "Dock on the external screen, disconnect and reconnect it. Verify the panel is reachable and fits.",
    "permissions": "On a test account with capture denied, check recovery guidance and absence of captured test text.",
    "private": "Pause for 15 minutes, copy synthetic test text, restart and resume. Verify no saved copy or snapshot.",
    "remote": "Copy a synthetic phrase in a supported remote viewer. Confirm absence from both histories.",
    "forget": "On a disposable profile, preview, cancel, then confirm. Check pinned and older fixtures survive.",
    "recovery": "On a test build simulate an unresponsive view. Verify bounded recovery and no temporary draft restore.",
}


def run(ask=input):
    answers = {}
    for name, prompt in CASES.items():
        while True:
            answer = ask(f"{prompt} [pass/fail/skip] ").strip().lower()
            if answer in ("pass", "fail", "skip"):
                answers[name] = answer
                break
    return answers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    results = run()
    report = dict(build=args.build, os=platform.system(), version=platform.release(),
                  architecture=platform.machine(), checked_at=int(time.time()), results=results)
    with args.output.open("x", encoding="utf8") as file:
        json.dump(report, file, indent=2)
    return 1 if "fail" in results.values() else 2 if "skip" in results.values() else 0


if __name__ == "__main__":
    sys.exit(main())
