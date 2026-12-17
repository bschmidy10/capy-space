import Foundation

/// What the menu-bar icon shows besides Capy itself, highest priority first: one small badge at a time.
public enum MenuBarActivity: Equatable, Sendable {
    /// Click to Do froze the screen and is reading its text.
    case clickToDo
    /// Capy is still writing a reply that Ask Capy no longer shows (it was closed mid-answer).
    case answering
    /// The reply finished while Ask Capy was closed; clicking the icon opens it.
    case answerReady(preview: String)
    /// Meeting notes are being taken.
    case notes
    /// Screen history is paused because Screen Recording isn't allowed.
    case needsPermission
    /// Screen history is paused.
    case paused

    /// For VoiceOver and the tooltip: "Capy Space, <this>".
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

    public init() {}

    public var current: MenuBarActivity? {
        if clickToDoReading { return .clickToDo }
        if !askVisible {
            switch answer {
            case .ready(let preview): return .answerReady(preview: preview)
            case .streaming: return .answering
            case .none: break
            }
        }
        if notes { return .notes }
        if historyPaused { return needsPermission ? .needsPermission : .paused }
        return nil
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
