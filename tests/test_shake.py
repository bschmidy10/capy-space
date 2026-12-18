"""The drop shelf's shake gesture (Windows side; the Mac's ShakeGesture.swift follows the same rule)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from shake import ShakeGesture  # noqa: E402


def swings(count, width, steps=6):
    t, x, direction, out = 0.0, 500.0, 1, []
    for _ in range(count):
        for _ in range(steps):
            x += direction * width / steps
            t += 1 / 60
            out.append((t, x))
        direction = -direction
    return out


class ShakeTest(unittest.TestCase):
    def test_quick_shake_fires_once_per_drag(self):
        shake = ShakeGesture()
        self.assertEqual(sum(shake.feed(t, x, 300) for t, x in swings(10, 80)), 1)
        shake.reset()
        self.assertEqual(sum(shake.feed(t, x, 300) for t, x in swings(6, 80)), 1)

    def test_vertical_shake(self):
        shake = ShakeGesture()
        self.assertTrue(any(shake.feed(t, 300, y) for t, y in swings(6, 60)))

    def test_wobbles_slow_swings_and_straight_drags_do_not(self):
        shake = ShakeGesture()
        self.assertFalse(any(shake.feed(t, x, 300) for t, x in swings(20, 12)))
        shake.reset()
        self.assertFalse(any(shake.feed(t, x, 300) for t, x in swings(8, 120, steps=40)))
        shake.reset()
        self.assertFalse(any(shake.feed(i / 60, i * 4, i) for i in range(200)))


if __name__ == "__main__":
    unittest.main()
