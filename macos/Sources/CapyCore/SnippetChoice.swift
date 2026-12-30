import Foundation

/// One row of the snippet picker (type ";;" in any app), from GET /api/snippets.
public struct SnippetChoice: Equatable {
    /// What /api/snippets/expand is asked for.
    public let trigger: String
    /// What the person types: the group's prefix and the trigger.
    public let shortcut: String
    public let title: String
    public let preview: String
    public let uses: Int

    public init(trigger: String, shortcut: String, title: String, preview: String, uses: Int = 0) {
        self.trigger = trigger
        self.shortcut = shortcut
        self.title = title
        self.preview = preview
        self.uses = uses
    }

    /// The snippets that are on and allowed in the app in front (`apps`: its name, bundle id and executable), the
    /// most used first.
    public static func list(from reply: [String: Any], apps: [String]) -> [SnippetChoice] {
        let rows = reply["snippets"] as? [[String: Any]] ?? []
        let usage = reply["usage"] as? [String: Any] ?? [:]
        let choices: [SnippetChoice] = rows.compactMap { row in
            guard row["enabled"] as? Bool == true, let trigger = row["trigger"] as? String else { return nil }
            let rule = row["group"] as? [String: Any]
            guard allowed(rule, apps: apps) else { return nil }
            let body = oneLine(row["body"] as? String ?? "")
            let name = row["name"] as? String ?? ""
            let named = !name.isEmpty && name != trigger
            let counts = usage[row["id"] as? String ?? ""] as? [Int]
            return SnippetChoice(trigger: trigger, shortcut: (rule?["prefix"] as? String ?? "") + trigger,
                                 title: named ? name : body, preview: named ? body : "", uses: counts?.first ?? 0)
        }
        return ranked(choices) { -$0.uses }
    }

    /// The rows for what's typed so far: a trigger or title that starts with it, then a word that does, then the rest
    /// that contain every word typed. Nothing typed lists them all.
    public static func matching(_ query: String, in choices: [SnippetChoice]) -> [SnippetChoice] {
        let words = fold(query).split(whereSeparator: \.isWhitespace).map(String.init)
        guard let first = words.first else { return choices }
        let hits = choices.filter { choice in
            let text = fold("\(choice.shortcut) \(choice.title) \(choice.preview)")
            return words.allSatisfy { text.contains($0) }
        }
        return ranked(hits) { choice in
            let shortcut = fold(choice.shortcut), title = fold(choice.title)
            if shortcut.hasPrefix(first) || shortcut.drop(while: { !$0.isLetter && !$0.isNumber }).hasPrefix(first)
                || title.hasPrefix(first) { return 0 }
            return title.split(whereSeparator: { !$0.isLetter && !$0.isNumber }).contains { $0.hasPrefix(first) } ? 1 : 2
        }
    }

    private static func allowed(_ rule: [String: Any]?, apps: [String]) -> Bool {
        guard let rule else { return true }
        guard rule["enabled"] as? Bool != false else { return false }
        let mode = rule["mode"] as? String ?? "all"
        if mode == "all" { return true }
        guard !apps.isEmpty else { return false }
        let names = rule["apps"] as? [String] ?? []
        let hit = names.contains { name in apps.contains { $0.caseInsensitiveCompare(name) == .orderedSame } }
        return mode == "only" ? hit : !hit
    }

    /// Sorted by `score`, keeping the given order among equals.
    private static func ranked(_ choices: [SnippetChoice], by score: (SnippetChoice) -> Int) -> [SnippetChoice] {
        choices.enumerated().map { (index: $0.offset, score: score($0.element), choice: $0.element) }
            .sorted { ($0.score, $0.index) < ($1.score, $1.index) }.map { $0.choice }
    }

    private static func fold(_ text: String) -> String {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
    }

    /// A body on one line, with placeholders as [Name] or [date] rather than their full syntax.
    static func oneLine(_ body: String) -> String {
        let steps = [("(?<!\\{)\\{(?:field|choice|multiline|pickdate|optional):([^{}=]+)[^{}]*\\}", "[$1]"), ("\\{end\\}", ""),
                     ("(?<!\\{)\\{([a-z]+)[^{}]*\\}", "[$1]"), ("\\{\\{", "{"), ("\\}\\}", "}"), ("\\s+", " ")]
        let text = steps.reduce(String(body.prefix(400))) {
            $0.replacingOccurrences(of: $1.0, with: $1.1, options: .regularExpression)
        }
        return String(text.trimmingCharacters(in: .whitespaces).prefix(120))
    }
}
