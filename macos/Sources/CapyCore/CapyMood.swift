import Foundation

/// Capy's mood in the menu-bar hub's header, the same moods the web page shows beside the brand name: one at a time,
/// most important first. It is a pure function of the icon's model so the rules are unit-tested.
public enum CapyMood: String, Equatable, Sendable {
    case idle, thinking, listening, offline, asleep

    public static func current(_ model: MenuBarActivityModel) -> CapyMood {
        if model.service == .down { return .offline }
        if model.notes { return .listening }
        if model.clickToDoReading || model.answer == .streaming { return .thinking }
        if model.historyPaused { return .asleep }
        return .idle
    }

    /// The short line beside "Capy Space"; nil when Capy is idle.
    public var caption: String? {
        switch self {
        case .idle: return nil
        case .thinking: return "Thinking…"
        case .listening: return "Listening"
        case .offline: return "Offline"
        case .asleep: return "Asleep"
        }
    }

    /// For VoiceOver and the tooltip.
    public var summary: String? {
        switch self {
        case .idle: return nil
        case .thinking: return "Capy is thinking"
        case .listening: return "Capy is listening to a meeting"
        case .offline: return "Capy is offline"
        case .asleep: return "Capy is asleep while screen history is paused"
        }
    }

    /// The SF Symbol badged on Capy's corner.
    public var symbol: String? {
        switch self {
        case .idle: return nil
        case .thinking: return "ellipsis.circle.fill"
        case .listening: return "waveform.circle.fill"
        case .offline: return "xmark.circle.fill"
        case .asleep: return "moon.zzz.fill"
        }
    }

    /// How strongly Capy is drawn: dimmer while it can't help.
    public var iconAlpha: Double {
        switch self {
        case .offline: return 0.45
        case .asleep: return 0.7
        default: return 1
        }
    }

    /// Whether the badge pulses (only with Reduce Motion off).
    public var pulses: Bool { self == .thinking || self == .listening }
}
