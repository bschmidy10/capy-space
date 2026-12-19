#!/usr/bin/env python3
"""Compare two folders of page screenshots from tools/visual/shoot.cjs and flag what changed.

    python3 tools/visual/compare.py BASE_DIR HEAD_DIR OUT_DIR

Writes OUT_DIR/report.md (also appended to the GitHub job summary when there is one) and, for each picture that
changed, OUT_DIR/changed/<name>.png: before, after, and the after picture with the changed pixels in red. A visual
change is reported, not failed: most are intended. The exit code is 1 only when a page that rendered before now raises a
script error or fails to render, which no intended change does.
"""
import json
import os
from pathlib import Path
import sys

from PIL import Image, ImageChops

TOLERANCE = 24          # per-channel difference ignored as anti-aliasing noise
MIN_CHANGED = 40        # pixels: fewer than this is noise, not a visual change


def changed_pixels(before: Image.Image, after: Image.Image):
    if before.size != after.size:
        return None, before.size[0] * before.size[1]
    diff = ImageChops.difference(before.convert("RGB"), after.convert("RGB")).convert("L")
    mask = diff.point(lambda v: 255 if v > TOLERANCE else 0)
    return mask, mask.histogram()[255]


def evidence(before: Image.Image, after: Image.Image, mask: Image.Image | None) -> Image.Image:
    w, h = max(before.width, after.width), max(before.height, after.height)
    marked = after.convert("RGB")
    if mask is not None:
        faded = Image.blend(marked, Image.new("RGB", marked.size, "white"), 0.6)
        marked = Image.composite(Image.new("RGB", marked.size, (230, 30, 30)), faded, mask)
    sheet = Image.new("RGB", (w * 3 + 40, h), "white")
    for i, im in enumerate((before.convert("RGB"), after.convert("RGB"), marked)):
        sheet.paste(im, (i * (w + 20), 0))
    return sheet


def errors(folder: Path) -> dict:
    try:
        pages = json.loads((folder / "manifest.json").read_text())["pages"]
    except (OSError, ValueError, KeyError):
        return {}
    return {name: page.get("errors", []) for name, page in pages.items()}


def main(base: Path, head: Path, out: Path) -> int:
    (out / "changed").mkdir(parents=True, exist_ok=True)
    before = {p.name: p for p in base.glob("*.png")}
    after = {p.name: p for p in head.glob("*.png")}
    rows, added = [], sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    for name in sorted(set(before) & set(after)):
        a, b = Image.open(before[name]), Image.open(after[name])
        mask, count = changed_pixels(a, b)
        if count >= MIN_CHANGED:
            rows.append((name, count, count / (b.width * b.height)))
            evidence(a, b, mask).save(out / "changed" / name)
    for name in added:
        Image.open(after[name]).convert("RGB").save(out / "changed" / name)

    was, now = errors(base), errors(head)
    broken = {name: errs for name, errs in now.items() if errs and not was.get(name)}
    lines = ["## Page screenshots", ""]
    total = len(after)
    if not rows and not added and not removed:
        lines.append(f"No visual changes in {total} screenshots.")
    else:
        lines.append(f"{len(rows)} of {total} screenshots changed. Before, after and the changed pixels in red are in "
                     "the **page-screenshots** artifact, under `changed/`.")
        if rows:
            lines += ["", "| Screenshot | Changed pixels |", "| --- | --- |"]
            lines += [f"| {name[:-4]} | {count:,} ({share:.1%}) |" for name, count, share in sorted(rows, key=lambda r: -r[1])]
        if added:
            lines += ["", "New: " + ", ".join(n[:-4] for n in added)]
        if removed:
            lines += ["", "No longer taken: " + ", ".join(n[:-4] for n in removed)]
    if broken:
        lines += ["", "### Pages that stopped rendering cleanly", ""]
        lines += [f"- **{name}**: {errs[0]}" for name, errs in broken.items()]
    report = "\n".join(lines) + "\n"
    (out / "report.md").write_text(report, encoding="utf-8")
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(report)
    return 1 if broken else 0


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])))
