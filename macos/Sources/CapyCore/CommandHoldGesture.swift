import Foundation

/// Recognizes a bare hold of one Command key, for push-to-talk. Command must go down alone and stay down for
/// `threshold` seconds before the hold begins, so ordinary ⌘ shortcuts (pressed together) and taps never start it.
/// Any other key, modifier or click cancels it: before the threshold quietly, after it with `.cancelled`.
public struct CommandHoldGesture {
    public typealias Side = CommandTapGesture.Side

    public enum Output: Equatable {
        case none
        /// Command went down alone: call `thresholdReached(at:)` once `threshold` seconds have passed.
        case armed
        /// The hold began: start listening.
        case began
        /// Command was released after the hold began: use what was heard.
        case ended
        /// Another key, modifier or click arrived during the hold: discard what was heard.
        case cancelled
    }

    public static let defaultThreshold: TimeInterval = 0.4

    private enum State: Equatable {
        case idle
        case pressed(side: Side, time: TimeInterval)
        case holding(side: Side)
        /// Command is still down after a cancel or a chord: wait for it to come up before arming again.
        case spent
    }

    public let threshold: TimeInterval
    private var state = State.idle
    private var commandIsDown = false

    public var isHolding: Bool { if case .holding = state { return true } else { return false } }

    public init(threshold: TimeInterval = defaultThreshold) {
        self.threshold = threshold
    }

    /// Another key, modifier, click, or secure input: ends a pending press or the hold.
    public mutating func interrupt() -> Output {
        let wasHolding = isHolding
        state = commandIsDown ? .spent : .idle
        return wasHolding ? .cancelled : .none
    }

    /// The event tap was reset (disabled by the system, or recreated): forget everything.
    public mutating func reset() -> Output {
        let wasHolding = isHolding
        state = .idle
        commandIsDown = false
        return wasHolding ? .cancelled : .none
    }

    public mutating func commandChanged(side: Side, held: Bool, modifiersPresent: Bool,
                                        at time: TimeInterval) -> Output {
        if held {
            // The combined Command flag stays set when the other Command key changes, so a second Command is a chord.
            let alreadyDown = commandIsDown
            commandIsDown = true
            if alreadyDown || modifiersPresent || state != .idle { return interrupt() }
            state = .pressed(side: side, time: time)
            return .armed
        }

        commandIsDown = false
        switch state {
        case .holding(let holdSide):
            state = .idle
            return holdSide == side && !modifiersPresent ? .ended : .cancelled
        default:
            state = .idle
            return .none
        }
    }

    /// The timer started on `.armed` fired. Begins the hold if Command is still down alone and long enough.
    public mutating func thresholdReached(at time: TimeInterval) -> Output {
        guard case .pressed(let side, let pressed) = state else { return .none }
        // A small allowance for the timer firing a moment early.
        guard time - pressed >= threshold - 0.02 else { return .none }
        state = .holding(side: side)
        return .began
    }
}
