import Foundation

/// What the menu-bar icon shows besides Capy itself, highest priority first: one small badge at a time.
public enum MenuBarActivity: Equatable, Sendable {
    /// Click to Do froze the screen and is reading its text (a few seconds).
    case clickToDo
    /// Meeting notes are being taken. Above the answer badges: it is the cue that audio is being recorded.
    case notes
    /// The reply finished while Ask Capy was closed; the popover offers to open it.
    case answerReady(preview: String)
    /// Capy is still writing a reply that Ask Capy no longer shows (it was closed mid-answer).
    case answering
    /// Screen history can't record because Screen Recording isn't allowed.
    case needsPermission
    /// Screen history is paused.
    case paused

    /// For VoiceOver: "Capy Space, <this>".
    public var summary: String {
        switch self {
        case .clickToDo: return "Click to Do is reading the screen"
        case .answering: return "Capy is answering"
        case .answerReady(let preview): return preview.isEmpty ? "Capy’s reply is ready" : "Capy’s reply is ready: " + preview
        case .notes: return "Taking meeting notes"
        case .needsPermission: return "Screen history needs Screen Recording access"
        case .paused: return "Screen history is paused"
        }
    }

    /// For the tooltip, which shows on hover and in screen shares: the same without the reply's words.
    public var shortSummary: String {
        if case .answerReady = self { return "Capy’s reply is ready" }
        return summary
    }

    /// The badge's color family. Red is kept for recording alone.
    public enum Tone: Equatable, Sendable { case accentRing, accent, recording, warning, quiet }

    public var tone: Tone {
        switch self {
        case .clickToDo, .answering: return .accentRing
        case .answerReady: return .accent
        case .notes: return .recording
        case .needsPermission: return .warning
        case .paused: return .quiet
        }
    }
}

/// Whether Capy's local service is answering, as the icon shows it (dimmed while it isn't).
public enum MenuBarServiceState: Equatable, Sendable {
    case up, starting, down

    /// Named in the tooltip and VoiceOver label; nil while it is up.
    public var summary: String? {
        switch self {
        case .up: return nil
        case .starting: return "Starting"
        case .down: return "The Capy Space service isn’t running"
        }
    }
}

/// Everything the icon knows. `current` picks the badge; it is a pure function so the rules are unit-tested.
public struct MenuBarActivityModel: Equatable, Sendable {
    public enum Answer: Equatable, Sendable { case none, streaming, ready(String) }

    public var answer: Answer = .none
    public var clickToDoReading = false
    public var notes = false
    public var historyPaused = false
    public var needsPermission = false
    /// Ask Capy is on screen, so the answer needs no badge.
    public var askVisible = false
    public var service = MenuBarServiceState.up

    public init() {}

    public var current: MenuBarActivity? {
        if clickToDoReading { return .clickToDo }
        if notes { return .notes }
        if !askVisible {
            switch answer {
            case .ready(let preview): return .answerReady(preview: preview)
            case .streaming: return .answering
            case .none: break
            }
        }
        if needsPermission { return .needsPermission }
        if historyPaused { return .paused }
        return nil
    }

    /// A reply is waiting to be read (also while the notes badge hides its dot): the popover offers it at the top.
    public var readyPreview: String? {
        if case .ready(let preview) = answer, !askVisible { return preview }
        return nil
    }

    /// The service stopped or is restarting: an answer it was writing will never finish, and Click to Do's read is
    /// over, so their badges go (an answer-end message can't arrive from a page that is gone).
    public mutating func serviceChanged(_ state: MenuBarServiceState) {
        service = state
        if state != .up {
            if answer == .streaming { answer = .none }
            clickToDoReading = false
        }
    }

    /// VoiceOver's name for the icon: "Capy Space", then the service state and the badge when there are any.
    public var accessibilityLabel: String {
        (["Capy Space"] + [service.summary, current?.summary].compactMap { $0 }).joined(separator: ", ")
    }

    /// The tooltip: the same, without a reply's words.
    public var tooltip: String {
        let parts = [service.summary, current?.shortSummary].compactMap { $0 }
        return parts.isEmpty ? "Capy Space" : "Capy Space — " + parts.joined(separator: " · ")
    }

    /// One line for the tooltip: markdown marks and extra space removed, cut at a word near `limit` characters.
    public static func preview(_ text: String, limit: Int = 90) -> String {
        let firstLine = text.split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .first { !$0.isEmpty && !$0.allSatisfy { "#*-_>`|=".contains($0) } } ?? ""
        var line = firstLine.replacingOccurrences(of: #"^(#+|[-*>]|\d+[.)])\s+"#, with: "", options: .regularExpression)
        line = line.replacingOccurrences(of: #"[*_`]+"#, with: "", options: .regularExpression)
        line = line.replacingOccurrences(of: #"\[(\d+|#\d+)\]"#, with: "", options: .regularExpression)
        line = line.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        line = String(line.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) })
        guard line.count > limit else { return line }
        let cut = line.prefix(limit)
        let end = cut.lastIndex(of: " ").map { cut[..<$0] } ?? cut
        return end.trimmingCharacters(in: CharacterSet(charactersIn: " ,;:.")) + "…"
    }
}
