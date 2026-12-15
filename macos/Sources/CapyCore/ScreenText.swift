import Foundation
import CoreGraphics

/// Click to Do's screen text, independent of how it was read: words and lines with boxes in image pixels (origin top
/// left), grouped into paragraph-like blocks that the overlay draws as boxes. The same rules as group_blocks and
/// text_in_rect in app/clicktodo.py, so a selection reads the same on both platforms.
public struct ScreenWord: Equatable, Sendable {
    public let text: String
    public let box: CGRect
    public init(text: String, box: CGRect) {
        self.text = text
        self.box = box
    }
}

public struct ScreenLine: Equatable, Sendable {
    public let text: String
    public let words: [ScreenWord]
    public let box: CGRect

    public init(text: String, words: [ScreenWord]) {
        self.text = text
        self.words = words
        box = words.dropFirst().reduce(words.first?.box ?? .zero) { $0.union($1.box) }
    }
}

public struct TextBlock: Equatable, Sendable {
    public var lines: [ScreenLine]
    public var box: CGRect
    public var text: String { lines.map(\.text).joined(separator: "\n") }
}

public enum ScreenText {
    /// Merge lines into blocks: close vertically, and overlapping horizontally or starting near the same left edge.
    public static func blocks(_ lines: [ScreenLine]) -> [TextBlock] {
        var blocks: [TextBlock] = []
        for line in lines.filter({ !$0.words.isEmpty }).sorted(by: { ($0.box.minY, $0.box.minX) < ($1.box.minY, $1.box.minX) }) {
            let box = line.box
            let height = box.height
            var merged = false
            for index in blocks.indices.reversed().prefix(6) {
                let other = blocks[index].box
                let gap = box.minY - other.maxY
                let overlap = min(box.maxX, other.maxX) - max(box.minX, other.minX)
                if -height * 0.3 < gap && gap < height * 0.9 && (overlap > 0 || abs(box.minX - other.minX) < height * 2) {
                    blocks[index].lines.append(line)
                    blocks[index].box = other.union(box)
                    merged = true
                    break
                }
            }
            if !merged { blocks.append(TextBlock(lines: [line], box: box)) }
        }
        return blocks
    }

    /// The words whose centres fall inside `rect`, one output line per screen line.
    public static func text(in rect: CGRect, lines: [ScreenLine]) -> String {
        lines.compactMap { line -> String? in
            let words = line.words.filter { rect.contains(CGPoint(x: $0.box.midX, y: $0.box.midY)) }.map(\.text)
            return words.isEmpty ? nil : words.joined(separator: " ")
        }.joined(separator: "\n")
    }

    /// The block under a point, smallest first when blocks overlap.
    public static func block(at point: CGPoint, in blocks: [TextBlock], slop: CGFloat = 4) -> Int? {
        blocks.indices.filter { blocks[$0].box.insetBy(dx: -slop, dy: -slop).contains(point) }
            .min { blocks[$0].box.width * blocks[$0].box.height < blocks[$1].box.width * blocks[$1].box.height }
    }

    public enum Entity: Equatable, Sendable {
        case link(URL)
        case email(String)

        public var label: String {
            switch self {
            case .link(let url): return "Open " + String((url.host ?? url.absoluteString).prefix(28))
            case .email(let address): return "Email " + String(address.prefix(28))
            }
        }

        public var url: URL? {
            switch self {
            case .link(let url): return url
            case .email(let address): return URL(string: "mailto:" + address)
            }
        }
    }

    /// Links and email addresses in the selected text, in order, without repeats (app/clicktodo.py, entities).
    public static func entities(in text: String, limit: Int = 4) -> [Entity] {
        var out: [Entity] = []
        func add(_ entity: Entity) { if !out.contains(entity) { out.append(entity) } }
        for match in matches(#"(?:https?://|www\.)[^\s<>"')]+"#, in: text) {
            let trimmed = match.trimmingCharacters(in: CharacterSet(charactersIn: ".,;:!?"))
            let full = trimmed.lowercased().hasPrefix("http") ? trimmed : "https://" + trimmed
            if let url = URL(string: full), let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https",
               url.host != nil {
                add(.link(url))
            }
        }
        for match in matches(#"[\w.+-]+@[\w-]+\.[\w.-]+"#, in: text) {
            let address = match.trimmingCharacters(in: CharacterSet(charactersIn: ".-"))
            if !address.isEmpty { add(.email(address)) }
        }
        return Array(out.prefix(limit))
    }

    private static func matches(_ pattern: String, in text: String) -> [String] {
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return [] }
        let range = NSRange(text.startIndex..., in: text)
        return regex.matches(in: text, range: range).compactMap { Range($0.range, in: text).map { String(text[$0]) } }
    }
}
