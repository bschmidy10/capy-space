import Foundation

/// One clipboard history entry as the menu-bar clipboard list shows it (from /api/clips/manager).
public struct ClipboardEntry: Equatable, Sendable {
    public enum Kind: String, Sendable { case text, rich, files, image }

    public let id: Int64
    public let date: Date
    public let app: String
    public let text: String
    public let kind: Kind
    public let pinned: Bool
    public let pinKey: String?
    public let imageText: String
    public static let shortcutKeys = "abcdefghijklmnopqrstuvwxyz[];',./-=\\"


    public init(id: Int64, date: Date, app: String = "", text: String, kind: Kind = .text, pinned: Bool = false, pinKey: String? = nil, imageText: String = "") {
        self.id = id
        self.date = date
        self.app = app
        self.text = text
        self.kind = kind
        self.pinned = pinned
        self.pinKey = pinKey.flatMap { pinned && $0.count == 1 && Self.shortcutKeys.contains($0) ? $0 : nil }
        self.imageText = kind == .image ? imageText : ""
    }

    /// nil for anything that isn't a well-formed clip, so one bad row never hides the rest.
    public init?(json: [String: Any]) {
        guard let id = ClipboardMenu.integer(json["id"]), id > 0,
              let kindName = json["kind"] as? String, let kind = Kind(rawValue: kindName) else { return nil }
        let seconds = ClipboardMenu.double(json["ts"]) ?? 0
        self.init(id: id, date: Date(timeIntervalSince1970: seconds.isFinite ? seconds : 0),
                  app: json["app"] as? String ?? "", text: json["text"] as? String ?? "", kind: kind,
                  pinned: json["pinned"] as? Bool ?? false, pinKey: json["pin_key"] as? String,
                  imageText: json["image_text"] as? String ?? "")
    }

    /// The row's one line: the first non-blank line of text, whitespace collapsed, shortened with an ellipsis.
    /// Files show the first file's name and how many more there are; images show "Image · 800 × 600".
    public var title: String {
        switch kind {
        case .files:
            let paths = text.split(whereSeparator: \.isNewline).map(String.init).filter { !$0.isEmpty }
            guard let first = paths.first else { return "Files" }
            let name = (first as NSString).lastPathComponent
            return ClipboardMenu.preview(paths.count > 1 ? "\(name) + \(paths.count - 1) more" : name)
        case .image:
            return text.isEmpty ? "Image" : ClipboardMenu.preview(text)
        case .text, .rich:
            return ClipboardMenu.preview(text)
        }
    }

    /// The clip's own words, for Fix and snippets: an image's are the ones read from it. Nil for files, or no words.
    public var words: String? {
        let own = kind == .files ? "" : kind == .image ? imageText : text
        return own.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : own
    }

    /// VoiceOver: what the row is and where it came from, without repeating a long clip.
    public func accessibilityLabel(now: Date = Date()) -> String {
        var parts = [pinned ? "Pinned" : nil, kind == .image ? nil : kindName, title].compactMap { $0 }
        if !app.isEmpty { parts.append("from " + app) }
        parts.append(ClipboardMenu.age(of: date, now: now, spoken: true))
        return parts.joined(separator: ", ")
    }

    private var kindName: String? {
        switch kind {
        case .files: return "Files"
        case .rich: return "Formatted text"
        case .text, .image: return nil
        }
    }
}

/// The rules of the clipboard list in the menu-bar popover: parsing, search paths, previews, ages, shortcuts and
/// keyboard selection, and the paste stack. Foundation only, so it is unit-tested; the AppKit view is ClipboardMenuView.
public enum ClipboardMenu {
    /// How many clips one fetch asks for. The list scrolls; ⌘1–⌘9 reach the first nine.
    public static let pageSize = 40
    public static let maxQuery = 300

    /// The history request for a search (blank for the most recent): pins first, then newest first.
    public static func path(query: String, limit: Int = pageSize) -> String {
        let trimmed = String(query.trimmingCharacters(in: .whitespacesAndNewlines).replacingOccurrences(of: "\0", with: "")
            .prefix(maxQuery))
        var components = URLComponents()
        components.path = "/api/clips/manager"
        components.queryItems = [URLQueryItem(name: "limit", value: String(max(1, min(limit, 200))))]
        if !trimmed.isEmpty { components.queryItems?.insert(URLQueryItem(name: "q", value: trimmed), at: 0) }
        // URLComponents leaves "+" alone, which the server's query parser would read as a space.
        let encoded = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B") ?? ""
        return components.path + "?" + encoded
    }

    public static func imagePath(_ id: Int64) -> String { "/api/clips/\(id)/image" }
    public static func copyPath(_ id: Int64) -> String { "/api/clips/\(id)/copy" }
    public static func pinPath(_ id: Int64) -> String { "/api/clips/\(id)/pin" }
    public static func deletePath(_ id: Int64) -> String { "/api/clips/\(id)/delete" }

    public struct Page: Equatable, Sendable {
        public var entries: [ClipboardEntry]
        /// The server's note on why nothing is being saved ("Clipboard history is off."), or empty.
        public var notice: String
        public var historyOn: Bool
        public var imagesOn: Bool

        public init(entries: [ClipboardEntry], notice: String = "", historyOn: Bool = true, imagesOn: Bool = true) {
            self.entries = entries
            self.notice = notice
            self.historyOn = historyOn
            self.imagesOn = imagesOn
        }
    }

    public static func page(from reply: [String: Any]?) -> Page? {
        guard let reply, let items = reply["items"] as? [Any] else { return nil }
        let capture = reply["capture"] as? [String: Any] ?? [:]
        var seen = Set<Int64>()
        let entries = items.compactMap { ($0 as? [String: Any]).flatMap(ClipboardEntry.init(json:)) }
            .filter { seen.insert($0.id).inserted }
        return Page(entries: entries, notice: capture["reason"] as? String ?? "",
                    historyOn: capture["history"] as? Bool ?? true, imagesOn: capture["images"] as? Bool ?? true)
    }

    /// One line, at most `limit` characters: the first line with text, inner whitespace collapsed.
    public static func preview(_ text: String, limit: Int = 90) -> String {
        let line = text.split(whereSeparator: \.isNewline)
            .first { !$0.trimmingCharacters(in: .whitespaces).isEmpty } ?? ""
        let collapsed = line.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard collapsed.count > limit else { return collapsed }
        return String(collapsed.prefix(max(1, limit - 1))).trimmingCharacters(in: .whitespaces) + "…"
    }

    /// How long ago, short: "now", "4m", "3h", "2d", "5w", or the date for older clips.
    public static func age(of date: Date, now: Date = Date(), spoken: Bool = false) -> String {
        let seconds = max(0, now.timeIntervalSince(date))
        let minute = 60.0, hour = 3600.0, day = 86400.0
        func unit(_ value: Double, _ short: String, _ long: String) -> String {
            let count = Int(value)
            return spoken ? "\(count) \(long)\(count == 1 ? "" : "s") ago" : "\(count)\(short)"
        }
        switch seconds {
        case ..<minute: return spoken ? "just now" : "now"
        case ..<hour: return unit(seconds / minute, "m", "minute")
        case ..<day: return unit(seconds / hour, "h", "hour")
        case ..<(7 * day): return unit(seconds / day, "d", "day")
        case ..<(35 * day): return unit(seconds / (7 * day), "w", "week")
        default:
            let formatter = DateFormatter()
            formatter.setLocalizedDateFormatFromTemplate(spoken ? "MMMMdyyyy" : "MMMd")
            return formatter.string(from: date)
        }
    }

    /// ⌘1…⌘9 pick the first nine rows: the row index for a key, or nil.
    public static func shortcutRow(for characters: String?, count: Int) -> Int? {
        guard let characters, characters.count == 1, let digit = Int(characters), (1...9).contains(digit),
              digit <= count else { return nil }
        return digit - 1
    }

    /// The label shown at the end of the first nine rows.
    public static func shortcutLabel(row: Int) -> String? { (0..<9).contains(row) ? "⌘\(row + 1)" : nil }

    /// Arrow keys: move and stop at either end; the first press from no selection picks the first or last row.
    public static func move(_ selection: Int?, by step: Int, count: Int) -> Int? {
        guard count > 0 else { return nil }
        guard let selection, (0..<count).contains(selection) else { return step >= 0 ? 0 : count - 1 }
        return min(count - 1, max(0, selection + step))
    }

    /// After the list reloads, keep the same clip selected if it is still there, else the same position.
    public static func reselect(_ id: Int64?, previous: Int?, in entries: [ClipboardEntry]) -> Int? {
        guard !entries.isEmpty else { return nil }
        if let id, let index = entries.firstIndex(where: { $0.id == id }) { return index }
        guard let previous else { return 0 }
        return min(max(0, previous), entries.count - 1)
    }

    /// What Return does in the list's field.
    public enum ReturnAction: Equatable, Sendable {
        /// Copy (or paste) this row.
        case pick(Int)
        /// Hand the typed text to Quick Ask (the hub's field asks as well as searches).
        case ask(String)
        case nothing
    }

    /// Return copies the clip chosen with ↑↓. With no clip chosen, typed text in the hub's field goes to Quick Ask;
    /// otherwise Return copies the first clip (the newest, or the best match), as it always has.
    public static func returnAction(query: String, arrowed: Int?, count: Int, asks: Bool) -> ReturnAction {
        if let arrowed, (0..<count).contains(arrowed) { return .pick(arrowed) }
        let text = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if asks, !text.isEmpty { return .ask(text) }
        return count > 0 ? .pick(0) : .nothing
    }

    /// The list without a clip that was just deleted (it stays hidden while Undo is offered, even across reloads).
    public static func hiding(_ id: Int64?, from entries: [ClipboardEntry]) -> [ClipboardEntry] {
        guard let id else { return entries }
        return entries.filter { $0.id != id }
    }

    /// What Return (or a click) does, by the modifier keys held, as in other clipboard managers:
    /// plain copies, ⌥ also pastes into the app you were in, ⇧ drops formatting.
    public struct Pick: Equatable, Sendable {
        public var paste: Bool
        public var plain: Bool
        public init(paste: Bool, plain: Bool) { self.paste = paste; self.plain = plain }
    }

    public static func pick(option: Bool, shift: Bool) -> Pick { Pick(paste: option, plain: shift) }

    /// ⌘1–⌘9 paste straight into the app you were in, as in Maccy; ⇧ drops formatting.
    public static func numberPick(shift: Bool) -> Pick { Pick(paste: true, plain: shift) }

    /// Text copied again and again that isn't a snippet yet (app/clipsuggest.py).
    public struct Suggestion: Equatable, Sendable {
        public let id: Int64
        public let text: String
        public let copies: Int

        public init?(json: Any?) {
            guard let json = json as? [String: Any], let id = ClipboardMenu.integer(json["id"]), id > 0,
                  let text = json["text"] as? String, !text.isEmpty, let copies = ClipboardMenu.integer(json["copies"]) else { return nil }
            self.id = id
            self.text = text
            self.copies = Int(copies)
        }

        public var question: String { "You’ve copied “\(ClipboardMenu.preview(text, limit: 40))” \(copies) times. Keep it as a snippet?" }
    }

    public static func declineSnippetPath(_ id: Int64) -> String { "/api/clips/\(id)/no-snippet" }

    /// What to say after "Make a Snippet" (a /api/snippets/quick reply).
    public static func snippetNote(from reply: [String: Any]?) -> String {
        guard let typed = reply?["typed"] as? String, !typed.isEmpty else {
            return reply?["error"] as? String ?? "Capy Space couldn’t save that snippet. Try again."
        }
        let saved = reply?["new"] as? Bool == false ? "Already a snippet." : "Saved as a snippet."
        return saved + (reply?["on"] as? Bool == false ? " Turn on Snippets in Settings › Toolbox to use it."
            : " Type \(typed) in any app to insert it.")
    }

    // MARK: Paste stack

    /// The queued clip ids (GET) or a new queue (POST {"ids": […]}), and the route that takes the next one off.
    public static let stackPath = "/api/clips/stack"
    public static let stackNextPath = "/api/clips/stack/next"
    public static let stackLimit = 50

    /// ⌥S on a row: add the clip to the end of the stack, or take it out if it is already queued.
    public static func toggled(_ stack: [Int64], _ id: Int64) -> [Int64] {
        if stack.contains(id) { return stack.filter { $0 != id } }
        return stack.count >= stackLimit ? stack : stack + [id]
    }

    /// The ids in a stack reply, or nil when it isn't one.
    public static func stackIDs(from reply: [String: Any]?) -> [Int64]? {
        guard let ids = reply?["ids"] as? [Any] else { return nil }
        let parsed = ids.compactMap(integer)
        return parsed.count == ids.count ? parsed : nil
    }

    /// The next clip to paste from a /api/clips/stack/next reply, or nil when the stack is empty.
    public static func nextID(from reply: [String: Any]?) -> Int64? { integer(reply?["id"]).flatMap { $0 > 0 ? $0 : nil } }

    static func integer(_ value: Any?) -> Int64? {
        switch value {
        case let value as Int64: return value
        case let value as Int: return Int64(value)
        case let value as NSNumber: return value.int64Value
        default: return nil
        }
    }

    static func double(_ value: Any?) -> Double? {
        switch value {
        case let value as Double: return value
        case let value as Int: return Double(value)
        case let value as NSNumber: return value.doubleValue
        default: return nil
        }
    }
}
