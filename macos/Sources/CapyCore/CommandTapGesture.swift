import Foundation

/// Recognizes two short, consecutive taps on the same Command key.
public struct CommandTapGesture {
    public enum Side: Equatable { case left, right }

    private var commandIsDown = false
    private var down: (side: Side, time: TimeInterval)?
    private var previous: (side: Side, time: TimeInterval)?

    public init() {}

    public mutating func interrupt() {
        down = nil
        previous = nil
    }

    public mutating func commandChanged(side: Side, held: Bool, modifiersPresent: Bool,
                                        at time: TimeInterval) -> Bool {
        if held {
            // The combined Command flag also stays set when the other Command key changes.
            if commandIsDown || modifiersPresent {
                interrupt()
            } else {
                down = (side, time)
            }
            commandIsDown = true
            return false
        }

        commandIsDown = false
        guard let press = down, press.side == side, !modifiersPresent,
              (0...0.25).contains(time - press.time) else {
            interrupt()
            return false
        }
        down = nil
        if let first = previous, first.side == side, (0...0.4).contains(time - first.time) {
            previous = nil
            return true
        }
        previous = (side, time)
        return false
    }
}
