import Foundation

/// When the Active Overlay looks up the window under the pointer. `CGWindowListCopyWindowInfo` walks every window
/// on screen, so it runs once the pointer has rested for `restSeconds`, not on every move. One timer serves a whole
/// burst of moves: when it fires early (the pointer moved again since), it is set again for the time left.
public struct CompanionRest: Sendable {
    public static let restSeconds: TimeInterval = 0.12

    public enum Next: Equatable, Sendable {
        /// Nothing to do until the pointer moves.
        case idle
        /// Look up the window under the pointer now.
        case lookUp
        /// Check again after this many seconds.
        case wait(TimeInterval)
    }

    private var movedAt: TimeInterval?

    public init() {}

    /// The pointer moved. True when no timer is waiting yet and one should be started for `restSeconds`.
    public mutating func moved(at now: TimeInterval) -> Bool {
        let start = movedAt == nil
        movedAt = now
        return start
    }

    /// The timer fired: look up now, or wait for the rest of the pause.
    public mutating func fire(at now: TimeInterval) -> Next {
        guard let movedAt else { return .idle }
        let left = movedAt + Self.restSeconds - now
        if left > 0.005 { return .wait(left) }
        self.movedAt = nil
        return .lookUp
    }

    /// Following stopped (panel opened, mode off, displays asleep): forget the pending lookup.
    public mutating func reset() { movedAt = nil }
}

/// How often the companion re-reads /api/active-overlay/status. The server already tells the app when the mode or a
/// command changes (control socket "companion"), so this only catches a missed message or a lock that happened while
/// the panel is open.
public enum CompanionPolling {
    public static func interval(panelOpen: Bool) -> (every: TimeInterval, tolerance: TimeInterval) {
        panelOpen ? (1.5, 0.3) : (30, 10)
    }
}
