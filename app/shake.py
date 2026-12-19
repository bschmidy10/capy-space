""""Shake while dragging" for the drop shelf on Windows: the same rule as the Mac app's ShakeGesture.swift.

A few quick back-and-forth swings of the pointer, sideways or up and down, while the mouse button is held. Fed with
pointer positions (logical pixels); fires once per drag.
"""
from __future__ import annotations


class _Axis:
    __slots__ = ("last", "direction", "travel", "turns")

    def __init__(self):
        self.last: float | None = None
        self.direction = 0
        self.travel = 0.0
        self.turns: list[float] = []


class ShakeGesture:
    def __init__(self, reversals: int = 4, window: float = 1.0, min_travel: float = 28):
        self.reversals, self.window, self.min_travel = reversals, window, min_travel
        self.reset()

    def reset(self) -> None:
        self._x, self._y, self._fired = _Axis(), _Axis(), False

    def feed(self, t: float, x: float, y: float) -> bool:
        """One pointer sample. True exactly once per drag, on the sample that completes the shake."""
        if self._fired:
            return False
        shook = self._step(self._x, x, t) or self._step(self._y, y, t)
        self._fired = shook
        return shook

    def _step(self, axis: _Axis, value: float, t: float) -> bool:
        last, axis.last = axis.last, value
        if last is None:
            return False
        delta = value - last
        if abs(delta) < 1:
            return False
        direction = 1 if delta > 0 else -1
        if direction == axis.direction:
            axis.travel += abs(delta)
        else:
            if axis.direction and axis.travel >= self.min_travel:
                axis.turns.append(t)
            elif axis.direction:
                axis.turns.clear()  # a small wobble isn't a shake
            axis.direction, axis.travel = direction, abs(delta)
        axis.turns = [turn for turn in axis.turns if t - turn <= self.window]
        return len(axis.turns) >= self.reversals
