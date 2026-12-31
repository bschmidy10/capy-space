import Foundation

/// The pure parts of the launcher in the mini bar (MiniBarPanel.swift): reading GET /api/launcher's reply
/// (app/launcher.py) and moving the selection. The panel runs the chosen action itself, because opening an app or
/// pasting has to happen in this session.
public enum Launcher {
    public enum Action: Equatable, Sendable {
        /// Open an app, file or folder.
        case open(path: String)
        /// Open a System Settings page.
        case openURL(String)
        /// Put text on the clipboard (math and conversion answers).
        case copy(String)
        /// Paste a clipboard history item back where you were.
        case clip(id: Int)
        /// Put a snippet in the app you were in.
        case snippet(trigger: String)
        /// Open a page of the hub, or continue a question there.
        case hub(view: String?, question: String?)
        /// Run a Toolbox tool's command (ToolboxHub.shared.open).
        case tool(id: String, command: String)
        /// Answer in the bar, as before the launcher.
        case ask(String)
        /// Shown for information only ("Getting exchange rates…").
        case info
    }

    public struct Item: Equatable, Sendable {
        public let id: String
        public let kind: String
        public let title: String
        public let subtitle: String
        public let action: Action

        public init(id: String, kind: String, title: String, subtitle: String, action: Action) {
            self.id = id
            self.kind = kind
            self.title = title
            self.subtitle = subtitle
            self.action = action
        }
    }

    public struct Reply: Equatable, Sendable {
        public let items: [Item]
        /// The server is still fetching something (exchange rates): ask again in a moment.
        public let pending: Bool

        public init(items: [Item], pending: Bool) {
            self.items = items
            self.pending = pending
        }
    }

    /// ⌘1 to ⌘9 reach every row.
    public static let maxItems = 9

    /// The reply, keeping only items whose action this app can run safely. Nil when it isn't a launcher reply.
    public static func parse(_ json: Any?) -> Reply? {
        guard let object = json as? [String: Any], let rows = object["items"] as? [Any] else { return nil }
        let items = rows.compactMap { item($0) }.prefix(maxItems)
        return Reply(items: Array(items), pending: object["pending"] as? Bool ?? false)
    }

    static func item(_ value: Any) -> Item? {
        guard let row = value as? [String: Any], let id = row["id"] as? String, let title = row["title"] as? String,
              let raw = row["action"] as? [String: Any], let action = action(raw) else { return nil }
        return Item(id: id, kind: row["kind"] as? String ?? "", title: String(title.prefix(200)),
                    subtitle: String((row["subtitle"] as? String ?? "").prefix(200)), action: action)
    }

    static func action(_ raw: [String: Any]) -> Action? {
        switch raw["type"] as? String {
        case "open":
            if let path = raw["path"] as? String {
                return path.hasPrefix("/") && !path.contains("\0") ? .open(path: path) : nil
            }
            if let url = raw["url"] as? String, isSettingsURL(url) { return .openURL(url) }
            return nil
        case "copy":
            return (raw["text"] as? String).map { .copy($0) }
        case "clip":
            guard let id = raw["id"] as? Int, id > 0 else { return nil }
            return .clip(id: id)
        case "snippet":
            guard let trigger = raw["trigger"] as? String, !trigger.isEmpty, trigger.count <= 64 else { return nil }
            return .snippet(trigger: trigger)
        case "hub":
            let view = raw["view"] as? String
            let question = raw["q"] as? String
            guard view != nil || question != nil else { return nil }
            return .hub(view: view, question: question)
        case "tool":
            guard let tool = raw["tool"] as? String, isToolID(tool) else { return nil }
            let command = raw["command"] as? String ?? "open"
            return .tool(id: tool, command: String(command.prefix(64)))
        case "ask":
            return .ask(String((raw["q"] as? String ?? "").prefix(QuickAnswer.maxQuestion)))
        case "none":
            return .info
        default:
            return nil
        }
    }

    /// Only System Settings pages: a launcher row never opens an arbitrary link.
    public static func isSettingsURL(_ url: String) -> Bool { QuickAnswer.isMacSettingsURI(url) }

    static func isToolID(_ id: String) -> Bool {
        guard let first = id.unicodeScalars.first, ("a"..."z").contains(first), id.count <= 32 else { return false }
        return id.unicodeScalars.allSatisfy { ("a"..."z").contains($0) || ("0"..."9").contains($0) || $0 == "-" || $0 == "_" }
    }

    /// The selection after ↑ or ↓, wrapping around.
    public static func move(_ selected: Int, by step: Int, count: Int) -> Int {
        guard count > 0 else { return 0 }
        return ((selected + step) % count + count) % count
    }

    /// The Toolbox shortcut id a command runs: "open" opens the tool itself.
    public static func toolShortcut(_ command: String) -> String { command == "open" ? "" : command }

    /// A query string for /api/launcher.
    public static func path(for query: String) -> String {
        var allowed = CharacterSet.urlQueryAllowed
        allowed.remove(charactersIn: "&+=?#")
        let text = String(query.prefix(200))
        return "/api/launcher?q=" + (text.addingPercentEncoding(withAllowedCharacters: allowed) ?? "")
    }
}
