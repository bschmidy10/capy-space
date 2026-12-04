"""Compare the shipped native labeler and Python reference on synthetic masks only."""
from pathlib import Path
import statistics
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import attachments
import nativepixels


def main():
    if nativepixels._labeler() is None:
        raise SystemExit("Build and stage capy_pixels.dll first.")
    rng = np.random.default_rng(731)
    y, x = np.mgrid[:163, :297]
    diagram = ((x - 83) ** 2 + (y - 78) ** 2 < 47 ** 2) | (
        (x >= 156) & (x <= 255) & (abs(y - (111 - (x - 156) * 54 / 99)) < 4))
    cases = [diagram, diagram[::-1], diagram[:, ::-1], np.zeros((19, 23), bool),
             np.ones((72, 104), bool), np.eye(256, dtype=bool), np.eye(1, dtype=bool)]
    cases.extend(rng.random((48, 71)) < density for density in (0.025, 0.2, 0.4, 0.8))
    for mask in cases:
        expected = attachments._python_ink_components(mask)
        actual = nativepixels.ink_components(mask)
        assert actual is not None and len(actual) == len(expected)
        for left, right in zip(actual, expected):
            np.testing.assert_array_equal(left, right)
    print(f"{len(cases)} synthetic masks matched, including component and pixel visitation order.")
    for name, fn in (("Python", attachments._python_ink_components), ("Rust bridge", nativepixels.ink_components)):
        samples = []
        for _ in range(31):
            start = time.perf_counter_ns()
            fn(diagram)
            samples.append((time.perf_counter_ns() - start) / 1e6)
        warm = samples[1:]
        print(f"{name}: 30 warm runs, median {statistics.median(warm):.3f} ms, p95 {sorted(warm)[28]:.3f} ms")


if __name__ == "__main__":
    main()
