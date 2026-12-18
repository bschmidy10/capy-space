import Foundation

/// "Shake while dragging" for the drop shelf: a few quick back-and-forth swings of the pointer, sideways or up and
/// down, while the mouse button is held. Fed with pointer positions in points; it fires once per drag. The same rule
/// runs on Windows (app/shake.py), so the gesture feels the same on both.
public struct ShakeGesture: Sendable {
    /// Direction changes needed, each after at least `minTravel` points in one direction, all inside `window` seconds.
    public var reversals: Int
    public var window: TimeInterval
    public var minTravel: Double

    private struct Axis: Sendable {
        var last: Double?
        var direction = 0
        var travel = 0.0
        var turns: [TimeInterval] = []
    }

    private struct Rule: Sendable {
        let reversals: Int
        let window: TimeInterval
        let minTravel: Double
    }

    private var x = Axis()
    private var y = Axis()
    private var fired = false

    public init(reversals: Int = 4, window: TimeInterval = 1.0, minTravel: Double = 28) {
        self.reversals = reversals
        self.window = window
        self.minTravel = minTravel
    }

    /// Start over, for a new drag.
    public mutating func reset() {
        x = Axis()
        y = Axis()
        fired = false
    }

    /// One pointer sample. True exactly once per drag, on the sample that completes the shake.
    public mutating func feed(time: TimeInterval, x px: Double, y py: Double) -> Bool {
        guard !fired else { return false }
        let rule = Rule(reversals: reversals, window: window, minTravel: minTravel)  // copied first: no overlapping access
        let shook = Self.step(&x, px, time, rule) || Self.step(&y, py, time, rule)
        if shook { fired = true }
        return shook
    }

    private static func step(_ axis: inout Axis, _ value: Double, _ time: TimeInterval, _ rule: Rule) -> Bool {
        defer { axis.last = value }
        guard let last = axis.last else { return false }
        let delta = value - last
        guard abs(delta) >= 1 else { return false }
        let direction = delta > 0 ? 1 : -1
        if direction == axis.direction {
            axis.travel += abs(delta)
        } else {
            if axis.direction != 0 && axis.travel >= rule.minTravel { axis.turns.append(time) }
            else if axis.direction != 0 { axis.turns.removeAll() }  // a small wobble isn't a shake
            axis.direction = direction
            axis.travel = abs(delta)
        }
        axis.turns.removeAll { time - $0 > rule.window }
        return axis.turns.count >= rule.reversals
    }
}
