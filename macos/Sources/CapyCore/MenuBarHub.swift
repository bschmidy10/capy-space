import Foundation

/// One button in the menu-bar hub's tool grid (StatusPopover.swift).
public struct HubTile: Equatable, Sendable {
    /// What a click does. A Toolbox tool runs the way its shortcut would; the other cases are Capy's own features,
    /// which aren't Toolbox tools, so the app runs them directly.
    public enum Action: Equatable, Sendable {
        case tool(String)
        case clickToDo
        case captions
        case meetings
        case history
        case images
    }

    public let id: String
    /// The name under the icon: the tool's canonical name ("Scrolling screenshot"), on up to two lines.
    public let title: String
    /// The name the menu's Tools list, the tooltip and VoiceOver use (the same as `title` for every tool today).
    public let name: String
    public let summary: String
    /// An SF Symbols name.
    public let symbol: String
    /// How the tool's shortcut reads ("⌃⌥S"), or "" when it has none.
    public let shortcut: String
    /// The hub page that shows the tool, when it has one ("snippets").
    public let page: String
    public let action: Action
    public let order: Int

    public init(id: String, title: String, name: String? = nil, summary: String = "", symbol: String, shortcut: String = "", page: String = "",
                action: Action, order: Int) {
        self.id = id
        self.title = title
        self.name = name ?? title
        self.summary = summary
        self.symbol = symbol
        self.shortcut = shortcut
        self.page = page
        self.action = action
        self.order = order
    }

    /// "Screenshot  ⌃⌥S" over what the tool does, for the tooltip.
    public var tooltip: String {
        let head = shortcut.isEmpty ? name : name + "  " + shortcut
        return summary.isEmpty ? head : head + "\n" + summary
    }
}

/// The menu-bar hub's rules: which tiles the grid shows and in what order, read from Settings › Toolbox
/// (GET /api/toolbox, app/toolbox.py) so a tool added to the registry shows up here without touching the app.
/// Kept free of AppKit so the rules are unit-tested.
public enum MenuBarHub {
    /// Tiles per row. With 74 pt tiles this fills the popover's 314 pt content width.
    public static let columns = 4

    /// Tools the hub already shows another way: the clipboard is the popover's list, and the launcher is the
    /// Ask Capy row at the top.
    public static let shownElsewhere: Set<String> = ["clipboard", "launcher"]

    /// Icons for the tools in app/toolbox_tools. A tool that isn't listed gets `fallbackSymbol`.
    public static let symbols: [String: String] = [
        "screenshot": "camera.viewfinder",
        "scrollshot": "arrow.down.doc",
        "snippets": "text.cursor",
        "snap": "rectangle.split.2x1",
        "switcher": "rectangle.stack",
        "filefix": "wand.and.stars",
        "dropshelf": "tray.and.arrow.down",
        "keep-awake": "cup.and.saucer",
        "app-uninstaller": "trash",
    ]
    public static let fallbackSymbol = "wrench.and.screwdriver"

    /// Tiles used too rarely for the grid: they stay in the menu's Tools list. The window switcher is held-key driven
    /// (⌥Tab), so a tile would mostly take room from tools you click; screen history has its own switch row in the
    /// popover, so a tile for it would show it twice.
    public static let menuOnly: Set<String> = ["app-uninstaller", "switcher", "history"]

    /// One name per destination, the same in the hub, the menu and the web app (DESIGN.md: Naming). The Toolbox's own
    /// name is used for a tool that isn't listed.
    public static let canonicalNames: [String: String] = [
        "snippets": "Snippets",
        "screenshot": "Screenshot",
        "scrollshot": "Scrolling screenshot",
        "snap": "Window layouts",
        "switcher": "Window switcher",
        "filefix": "Quick file fixes",
        "dropshelf": "Drop shelf",
        "keep-awake": "Keep awake",
        "app-uninstaller": "Uninstall apps",
    ]

    /// The tools in app/toolbox_tools at the time of writing, with their default shortcuts: what the grid shows
    /// before the service has answered once (the first open after installing). The service's list replaces it.
    public static var knownTools: [[String: Any]] { [
        ["id": "snippets", "name": "Text snippets", "summary": "Type a short trigger like ;sig and Capy types the rest.",
         "on": true, "label": "Off", "page": "snippets", "order": 30],
        ["id": "screenshot", "name": "Screenshot", "summary": "Capture an area or window, mark it up, copy its text or pin it on top.",
         "on": true, "label": "⌃⌥S", "page": "", "order": 40],
        ["id": "scrollshot", "name": "Scrolling screenshot", "summary": "Capture a long page while it scrolls, as one tall image.",
         "on": true, "label": "⌃⌥R", "page": "", "order": 41],
        ["id": "snap", "name": "Window snapping", "summary": "Snap windows to halves, thirds and corners, and keep layouts.",
         "on": true, "label": "Off", "page": "", "order": 60],
        ["id": "switcher", "name": "Window switcher", "summary": "Hold ⌥ and press Tab to see every window with a preview, then let go to switch.",
         "on": true, "label": "⌥Tab", "page": "", "order": 61],
        ["id": "filefix", "name": "Quick file fixes", "summary": "Shrink, resize and convert pictures, videos and PDFs, and rename files in bulk.",
         "on": true, "label": "Off", "page": "filefix", "order": 70],
        ["id": "dropshelf", "name": "Drop shelf", "summary": "Shake the pointer while dragging files to park them, then drag them out anywhere.",
         "on": true, "label": "Off", "page": "", "order": 80],
        ["id": "keep-awake", "name": "Keep awake", "summary": "Stop your computer sleeping for a while, or while you download, call or present.",
         "on": true, "label": "Off", "page": "", "order": 90],
        ["id": "app-uninstaller", "name": "App uninstaller", "summary": "Remove an app and the files it left behind, with undo.",
         "on": true, "label": "Off", "page": "appcleaner", "order": 95],
    ] }

    /// The rows of a GET /api/toolbox reply, or nil when it isn't one (the service is down or locked).
    public static func toolRows(_ reply: [String: Any]?) -> [[String: Any]]? {
        guard let rows = reply?["tools"] as? [Any] else { return nil }
        return rows.compactMap { $0 as? [String: Any] }
    }

    /// The tiles for the Toolbox's switched-on tools, in Settings order. Rows without an order keep their place
    /// after the ones before them.
    public static func toolTiles(_ rows: [[String: Any]]) -> [HubTile] {
        var last = 0
        var seen = Set<String>()
        return rows.compactMap { row in
            guard let id = row["id"] as? String, isID(id) else { return nil }
            let order = (row["order"] as? NSNumber)?.intValue ?? last
            last = order
            guard row["on"] as? Bool != false, !shownElsewhere.contains(id), seen.insert(id).inserted else { return nil }
            let name = canonicalNames[id] ?? (row["name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? id
            let label = row["label"] as? String ?? ""
            let summary = row["summary"] as? String ?? ""
            return HubTile(id: id, title: name, name: name, summary: summary,
                           symbol: symbols[id] ?? fallbackSymbol, shortcut: label == "Off" ? "" : label,
                           page: row["page"] as? String ?? "", action: .tool(id), order: order)
        }
    }

    /// Capy's own features, which sit in the grid between the tools by `order`. Click to Do is left out while it
    /// is switched off (its shortcut is "off" or Preferences turned it off).
    public static func coreTiles(clickToDo: HotkeySpec?, captions: HotkeySpec?) -> [HubTile] {
        var tiles: [HubTile] = []
        if let clickToDo {
            tiles.append(HubTile(id: "clicktodo", title: "Click to Do",
                                 summary: "Act on anything on screen: copy text, look it up, summarize or ask.",
                                 symbol: "cursorarrow.rays", shortcut: clickToDo.description, action: .clickToDo, order: 20))
        }
        tiles.append(HubTile(id: "captions", title: "Live captions",
                             summary: "Caption and translate any audio playing on this Mac.",
                             symbol: "captions.bubble", shortcut: captions?.description ?? "", action: .captions, order: 45))
        tiles.append(HubTile(id: "meetings", title: "Meeting notes",
                             summary: "Take notes from a call, and read the ones you took.",
                             symbol: "waveform", page: "meetings", action: .meetings, order: 50))
        tiles.append(HubTile(id: "history", title: "Screen history",
                             summary: "Scroll back through what was on your screen.",
                             symbol: "clock.arrow.circlepath", page: "timeline", action: .history, order: 55))
        tiles.append(HubTile(id: "create", title: "Image Creator",
                             summary: "Make or edit a picture from a description, on this Mac.",
                             symbol: "photo.on.rectangle", page: "create", action: .images, order: 58))
        return tiles
    }

    /// Core tiles and tool tiles together, by order (ties keep core first, then the Toolbox's order). The grid
    /// leaves out `menuOnly` tiles; the menu's Tools list passes `includeMenuOnly`.
    public static func tiles(tools rows: [[String: Any]], core allCore: [HubTile], includeMenuOnly: Bool = false) -> [HubTile] {
        let tools = toolTiles(rows).filter { includeMenuOnly || !menuOnly.contains($0.id) }
        let core = allCore.filter { includeMenuOnly || !menuOnly.contains($0.id) }
        let all = core.enumerated().map { (0, $0.offset, $0.element) }
            + tools.enumerated().map { (1, $0.offset, $0.element) }
        return all.sorted { ($0.2.order, $0.0, $0.1) < ($1.2.order, $1.0, $1.1) }.map(\.2)
    }

    /// The grid as rows of `columns` tiles; the last row may be short.
    public static func grid(_ tiles: [HubTile]) -> [[HubTile]] {
        stride(from: 0, to: tiles.count, by: columns).map { Array(tiles[$0..<min($0 + columns, tiles.count)]) }
    }

    /// The tool rows to remember between launches (UserDefaults), so the grid is complete the moment the popover
    /// opens, before the service answers. Only the fields the grid reads are kept.
    public static func encodeCache(_ rows: [[String: Any]]) -> Data? {
        let keys = ["id", "name", "summary", "on", "label", "page", "order"]
        let slim = rows.map { row in row.filter { keys.contains($0.key) } }
        return try? JSONSerialization.data(withJSONObject: slim)
    }

    public static func decodeCache(_ data: Data?) -> [[String: Any]]? {
        guard let data, let rows = try? JSONSerialization.jsonObject(with: data) as? [Any] else { return nil }
        let found = rows.compactMap { $0 as? [String: Any] }
        return found.isEmpty ? nil : found
    }

    /// The Keep awake tile's caption from GET /api/keepawake: nil while it is off.
    public static func keepAwakeStatus(_ reply: [String: Any]?, now: Date = Date(),
                                       format: (Date) -> String = { DateFormatter.localizedString(from: $0, dateStyle: .none, timeStyle: .short) }) -> String? {
        guard let reply, reply["active"] as? Bool == true else { return nil }
        let manual = reply["manual"] as? [String: Any]
        let until = (manual?["until"] as? NSNumber)?.doubleValue ?? 0
        if manual != nil, until > now.timeIntervalSince1970 {
            return "Until " + format(Date(timeIntervalSince1970: until))
        }
        return manual != nil ? "On" : "By a rule"
    }

    /// `capy://menubar` opens the hub under the menu-bar icon and `capy://menubar/clipboard` the clipboard alone
    /// (for Shortcuts, scripts and screenshots). Returns "hub" or "clipboard", or nil for any other link.
    public static func linkMode(from link: String) -> String? {
        guard let url = URL(string: link), url.scheme?.lowercased() == "capy", url.host?.lowercased() == "menubar",
              url.query == nil, url.fragment == nil else { return nil }
        switch url.path.lowercased() {
        case "", "/": return "hub"
        case "/clipboard": return "clipboard"
        default: return nil
        }
    }

    private static func isID(_ text: String) -> Bool {
        guard let first = text.unicodeScalars.first, ("a"..."z").contains(first), text.count <= 32 else { return false }
        return text.unicodeScalars.allSatisfy { ("a"..."z").contains($0) || ("0"..."9").contains($0) || $0 == "-" || $0 == "_" }
    }
}
