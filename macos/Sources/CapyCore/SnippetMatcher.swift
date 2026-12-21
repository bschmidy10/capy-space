import Foundation

/// Watches typed characters for a text snippet trigger (such as ";sig"). Feed it each typed character; it returns
/// the trigger the moment the text typed so far ends with one. A trigger that starts with a letter or digit only
/// fires at the start of a word, so "btw" doesn't fire inside "abtw". Mirrors TriggerMatcher in app/snippets.py.
///
/// Only the last `maxTrigger` characters are kept, in memory, and never leave the matcher.
public struct SnippetMatcher {
    public static let maxTrigger = 32

    public private(set) var triggers: Set<String> = []
    private var lastCharacters: Set<Character> = []
    private var buffer: [Character] = []

    public init(triggers: [String] = []) {
        setTriggers(triggers)
    }

    public var isEmpty: Bool { triggers.isEmpty }

    public mutating func setTriggers(_ list: [String]) {
        triggers = Set(list.filter { (2...Self.maxTrigger).contains($0.count) })
        lastCharacters = Set(triggers.compactMap(\.last))
        reset()
    }

    public mutating func reset() {
        buffer.removeAll(keepingCapacity: true)
    }

    public mutating func backspace() {
        if !buffer.isEmpty { buffer.removeLast() }
    }

    /// Characters typed by one key press. Returns the trigger that now ends the typed text, if any.
    public mutating func feed(_ typed: String) -> String? {
        guard !typed.isEmpty, !triggers.isEmpty else { return nil }
        if typed.unicodeScalars.contains(where: { $0.properties.generalCategory == .control
            || $0.properties.generalCategory == .format && $0 != "\u{200D}" }) {
            reset()  // Return, Tab, Escape…: a new start
            return nil
        }
        buffer.append(contentsOf: typed)
        if buffer.count > Self.maxTrigger + 1 { buffer.removeFirst(buffer.count - Self.maxTrigger - 1) }
        guard let last = buffer.last, lastCharacters.contains(last) else { return nil }
        var size = min(buffer.count, Self.maxTrigger)
        while size >= 2 {
            let candidate = String(buffer.suffix(size))
            if triggers.contains(candidate) {
                let before = buffer.count > size ? buffer[buffer.count - size - 1] : nil
                if let first = candidate.first, Self.wordy(first), let before, Self.wordy(before) {
                    size -= 1
                    continue
                }
                reset()
                return candidate
            }
            size -= 1
        }
        return nil
    }

    static func wordy(_ character: Character) -> Bool {
        character.isLetter || character.isNumber || character == "_"
    }

    /// How text goes in: short single lines are typed, anything else is pasted (and the clipboard put back).
    public static func shouldPaste(_ text: String) -> Bool {
        text.count > 200 || text.contains(where: \.isNewline)
    }

    /// The text as chunks of at most 20 UTF-16 units, the most one synthesized key event carries, never splitting
    /// a character.
    public static func typingChunks(_ text: String, limit: Int = 20) -> [String] {
        var chunks: [String] = []
        var current = ""
        for character in text {
            if current.utf16.count + character.utf16.count > limit, !current.isEmpty {
                chunks.append(current)
                current = ""
            }
            current.append(character)
        }
        if !current.isEmpty { chunks.append(current) }
        return chunks
    }
}

/// One fill-in a snippet asks for before it goes in (from /api/snippets/expand).
public struct SnippetField: Equatable {
    public let name: String
    public let defaultValue: String
    public let options: [String]?
    public let kind: String

    public init(name: String, defaultValue: String = "", options: [String]? = nil, kind: String = "field") {
        self.name = name
        self.defaultValue = defaultValue
        self.options = options
        self.kind = kind
    }

    public static func parse(_ reply: [String: Any]) -> [SnippetField] {
        guard let raw = reply["fields"] as? [[String: Any]] else { return [] }
        return raw.prefix(12).compactMap { item in
            guard let name = item["name"] as? String, !name.isEmpty else { return nil }
            if let options = item["options"] as? [String], options.count >= 2 {
                return SnippetField(name: name, options: options)
            }
            return SnippetField(name: name, defaultValue: item["default"] as? String ?? "",
                                kind: item["kind"] as? String ?? "field")
        }
    }
}
