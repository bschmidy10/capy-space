import Foundation

/// One thing Capy can do with the text selected in another app (TextFixer.swift, POST /api/textfix). The ids are
/// app/textfix.py's ACTIONS.
public struct TextFixAction: Equatable, Sendable {
    public let id: String
    public let title: String
    /// Other words that find it.
    public let words: String
    public let language: String
    public let instruction: String

    public init(id: String, title: String, words: String = "", language: String = "", instruction: String = "") {
        self.id = id
        self.title = title
        self.words = words
        self.language = language
        self.instruction = instruction
    }

    /// app/clickactions.py LANGS.
    public static let languages = ["English", "Spanish", "French", "German", "Italian", "Portuguese", "Japanese", "Chinese", "Korean"]

    public static let all: [TextFixAction] = [
        TextFixAction(id: "fix", title: "Fix spelling and grammar", words: "correct proofread typos punctuation"),
        TextFixAction(id: "shorten", title: "Make it shorter", words: "shorten cut trim concise"),
        TextFixAction(id: "formal", title: "Make it more formal", words: "professional polite"),
        TextFixAction(id: "friendly", title: "Make it friendlier", words: "casual warm"),
        TextFixAction(id: "reply_yes", title: "Reply yes", words: "draft a answer respond accept agree"),
        TextFixAction(id: "reply_no", title: "Reply no", words: "draft a answer respond decline"),
        TextFixAction(id: "reply_later", title: "Reply that you’ll get back to them", words: "draft a answer respond"),
        TextFixAction(id: "summarize", title: "Summarize", words: "summary bullet key points tldr"),
        TextFixAction(id: "explain", title: "Explain", words: "meaning what code error"),
        TextFixAction(id: "table", title: "Make a table for a spreadsheet", words: "cells columns rows excel numbers"),
    ] + languages.map { TextFixAction(id: "translate", title: "Translate to \($0)", words: "language", language: $0) }

    /// The rows for what's typed: actions with every word typed at the start of one of theirs, then the typed words
    /// themselves as an instruction ("turn this into bullet points").
    public static func matching(_ query: String) -> [TextFixAction] {
        let typed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let wanted = split(typed)
        guard !wanted.isEmpty else { return all }
        let hits = all.filter { action in
            let own = split(action.title + " " + action.words)
            return wanted.allSatisfy { word in own.contains { $0.hasPrefix(word) } }
        }
        return hits + [TextFixAction(id: "custom", title: "“\(typed)”", instruction: String(typed.prefix(300)))]
    }

    /// The body for POST /api/textfix.
    public func body(text: String) -> [String: Any] {
        ["action": id, "text": text, "language": language, "instruction": instruction]
    }

    /// A reply, a summary or an explanation goes somewhere else, so Return copies it. Everything else takes the
    /// selection's place.
    public var replaces: Bool { !id.hasPrefix("reply_") && !["summarize", "explain"].contains(id) }

    /// The selection on one line, to show what Capy is about to work on.
    public static func excerpt(_ text: String, limit: Int = 90) -> String {
        let line = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return line.count > limit ? String(line.prefix(limit)) + "…" : line
    }

    private static func split(_ text: String) -> [String] {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
            .split(whereSeparator: { !$0.isLetter && !$0.isNumber }).map(String.init)
    }
}
