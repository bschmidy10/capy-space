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

    /// The table in the text, as rows of equally many cells; nil when the text isn't laid out as one. Vision may read a
    /// row as one line or as a line for each cell, so a wide gap between two words starts a new cell either way.
    public static func table(_ lines: [ScreenLine]) -> [[String]]? {
        guard let (rows, columns) = grid(lines) else { return nil }
        return rows.map { row in
            placed(row, in: columns).map { cells in
                cells.map { $0.text.replacingOccurrences(of: "\t", with: " ") }.joined(separator: " ")
            }
        }
    }

    /// All the text in reading order: paragraph by paragraph, and a table row by row with a tab between its cells.
    public static func reading(_ lines: [ScreenLine]) -> String {
        func paragraphs(_ lines: [ScreenLine]) -> [String] { blocks(lines).map(\.text) }
        // Two columns of writing side by side also line up in rows, so only short cells count as a table here.
        guard let rows = table(lines), let boxes = grid(lines)?.rows.joined().map(\.box), let first = boxes.first else {
            return paragraphs(lines).joined(separator: "\n\n")
        }
        let cells = rows.joined().filter { !$0.isEmpty }
        let words = cells.map { $0.split(separator: " ").count }
        guard (words.max() ?? 0) <= 8, words.reduce(0, +) <= cells.count * 3 else { return paragraphs(lines).joined(separator: "\n\n") }
        let area = boxes.dropFirst().reduce(first) { $0.union($1) }
        let above = lines.filter { $0.box.midY < area.minY }, below = lines.filter { $0.box.midY > area.maxY }
        return (paragraphs(above) + [rows.map { $0.joined(separator: "\t") }.joined(separator: "\n")] + paragraphs(below))
            .joined(separator: "\n\n")
    }

    private struct Cell { var text: String; var box: CGRect }

    /// One row's cells in the column each shares the most width with.
    private static func placed(_ row: [Cell], in columns: [ClosedRange<CGFloat>]) -> [[Cell]] {
        var out: [[Cell]] = Array(repeating: [], count: columns.count)
        for cell in row.sorted(by: { $0.box.minX < $1.box.minX }) {
            func shared(_ column: ClosedRange<CGFloat>) -> CGFloat { min(column.upperBound, cell.box.maxX) - max(column.lowerBound, cell.box.minX) }
            out[columns.indices.max { shared(columns[$0]) < shared(columns[$1]) } ?? 0].append(cell)
        }
        return out
    }

    /// Where a table has no text in a column of numbers. Text recognition can miss a digit standing alone, so these
    /// places are worth a closer look. Each stays short of the next column, and of a line drawn between the two.
    public static func gaps(_ lines: [ScreenLine]) -> [CGRect] {
        guard let (rows, columns) = grid(lines) else { return [] }
        let cells = rows.map { placed($0, in: columns) }
        return columns.indices.flatMap { column -> [CGRect] in
            let filled = cells.compactMap { $0[column].first?.text }
            guard filled.contains(where: isNumber), filled.filter(isNumber).count * 2 >= filled.count - 1 else { return [] }
            return cells.compactMap { row -> CGRect? in
                let boxes = row.joined().map(\.box)
                guard row[column].isEmpty, boxes.count > 1, let first = boxes.first else { return nil }
                let band = boxes.dropFirst().reduce(first) { $0.union($1) }
                let left = column > 0 ? columns[column].lowerBound - columns[column - 1].upperBound : .infinity
                let right = column + 1 < columns.count ? columns[column + 1].lowerBound - columns[column].upperBound : .infinity
                let from = columns[column].lowerBound - min(band.height, left * 0.4)
                let to = columns[column].upperBound + min(band.height, right * 0.4)
                return CGRect(x: from, y: band.minY - band.height * 0.15, width: to - from, height: band.height * 1.3)
            }
        }
    }

    /// Only digits with the marks that go with them, such as "3", "$4.50", "-12" or "80%".
    public static func isNumber(_ text: String) -> Bool {
        text.range(of: #"^[-+−]?[$€£¥]?\d[\d.,]*%?$"#, options: .regularExpression) != nil
    }

    /// The lines with a word found later put back where it stands: inside the line that spans it, or after the one to
    /// its left.
    public static func adding(_ word: ScreenWord, to lines: [ScreenLine]) -> [ScreenLine] {
        var out = lines
        let level = lines.indices.filter { lines[$0].box.minY < word.box.midY && word.box.midY < lines[$0].box.maxY }
        if let index = level.first(where: { lines[$0].box.minX < word.box.minX && word.box.maxX < lines[$0].box.maxX }) {
            let words = (lines[index].words + [word]).sorted { $0.box.minX < $1.box.minX }
            out[index] = ScreenLine(text: words.map(\.text).joined(separator: " "), words: words)
        } else {
            let left = level.filter { lines[$0].box.maxX <= word.box.minX }.max { lines[$0].box.maxX < lines[$1].box.maxX }
            out.insert(ScreenLine(text: word.text, words: [word]), at: left.map { $0 + 1 } ?? level.first ?? lines.count)
        }
        return out
    }

    private static func grid(_ lines: [ScreenLine]) -> (rows: [[Cell]], columns: [ClosedRange<CGFloat>])? {
        var cells: [Cell] = []
        for line in lines {
            var open: Cell?
            for word in line.words {
                if let last = open, word.box.minX - last.box.maxX <= max(word.box.height, last.box.height) {
                    open = Cell(text: last.text + " " + word.text, box: last.box.union(word.box))
                } else {
                    if let open { cells.append(open) }
                    open = Cell(text: word.text, box: word.box)
                }
            }
            if let open { cells.append(open) }
        }
        var rows: [[Cell]] = []
        for cell in cells.sorted(by: { $0.box.midY < $1.box.midY }) {
            if let first = rows.last?.first, abs(cell.box.midY - first.box.midY) < min(cell.box.height, first.box.height) * 0.6 {
                rows[rows.count - 1].append(cell)
            } else {
                rows.append([cell])
            }
        }
        // Titles above and notes below have one cell. A lone cell between rows of several belongs to the table.
        guard let top = rows.firstIndex(where: { $0.count > 1 }), let bottom = rows.lastIndex(where: { $0.count > 1 }) else { return nil }
        rows = Array(rows[top...bottom])
        let full = rows.filter { $0.count > 1 }
        guard full.count > 1, full.count * 2 >= rows.count else { return nil }
        // A column is a stretch of the width that cells share.
        var columns: [ClosedRange<CGFloat>] = []
        for box in full.joined().map(\.box).sorted(by: { $0.minX < $1.minX }) {
            if let last = columns.last, box.minX < last.upperBound {
                columns[columns.count - 1] = last.lowerBound...max(last.upperBound, box.maxX)
            } else {
                columns.append(box.minX...max(box.minX, box.maxX))
            }
        }
        guard columns.count > 1 else { return nil }
        return (rows, columns)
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
