import Foundation

/// The pure parts of the mini bar (macos/Sources/CapySpace/MiniBarPanel.swift), the Mac counterpart of app/minibar.py:
/// reading /api/quick's streamed events, cleaning the text for a plain label, and choosing the buttons under an answer.
public enum QuickAnswer {
    /// One line of /api/quick's `application/x-ndjson` reply.
    public enum Event {
        case text(String)
        case metadata([String: Any])
    }

    /// Nil for blank or malformed lines, which the stream skips.
    public static func parse(line: String) -> Event? {
        guard let data = line.data(using: .utf8),
              let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return nil }
        if let text = object["t"] as? String { return .text(text) }
        return .metadata(object)
    }

    /// The answer is shown as plain text: drop Markdown bold and the invisible "thinking" marker (U+2063) that the
    /// server writes before a reasoning model's answer starts.
    public static func clean(_ text: String) -> String {
        text.replacingOccurrences(of: "**", with: "").replacingOccurrences(of: "\u{2063}", with: "")
    }

    /// "model · device" for the hint under an answer, from the stream's model_work or the last grounding step.
    public static func modelLabel(_ extra: [String: Any]) -> String {
        let grounding = extra["grounding"] as? [String: Any] ?? [:]
        let work = extra["model_work"] as? [String: Any]
            ?? (grounding["work"] as? [[String: Any]])?.last
            ?? [:]
        return [work["model"], work["device"]]
            .compactMap { value -> String? in
                guard let value, !(value is NSNull) else { return nil }
                let text = "\(value)"
                return text.isEmpty ? nil : text
            }
            .joined(separator: " · ")
    }

    public enum Action: Equatable, Sendable {
        case unlock, openSettings, openInCapy, copy
    }

    /// The buttons under a finished answer, first one primary when `primary` says so. Same rules as minibar.py's
    /// _buttons; Settings links only open on a Mac when the server hands back a System Settings address.
    public static func actions(kind: String, settingsURI: String?) -> [Action] {
        var actions: [Action] = []
        if kind == "locked" { actions.append(.unlock) }
        if kind == "settings", let uri = settingsURI, isMacSettingsURI(uri) { actions.append(.openSettings) }
        if ["create", "settings", "files", "recall", "meeting", "chat", "vision", "web"].contains(kind) {
            actions.append(.openInCapy)
        }
        actions.append(.copy)
        return actions
    }

    /// Which action is drawn as the primary (filled) button.
    public static func isPrimary(_ action: Action, kind: String) -> Bool {
        switch action {
        case .unlock, .openSettings: return true
        case .openInCapy: return kind == "create"
        case .copy: return false
        }
    }

    public static func isMacSettingsURI(_ uri: String) -> Bool {
        uri.hasPrefix("x-apple.systempreferences:")
    }

    /// Questions are capped like the server's (q[:1000]).
    public static let maxQuestion = 1000
}
