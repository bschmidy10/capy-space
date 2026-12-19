import Foundation

/// The Toolbox's shortcuts as the Mac app registers them: data/toolbox-mac.json, which the server writes from
/// Settings › Toolbox (app/toolbox.py, `publish`). Reading a small local file keeps registration synchronous, so a
/// tool's shortcut works as soon as the app is up and never waits on the server.
public struct ToolboxBinding: Equatable, Sendable {
    /// The tool's id ("snap") and, for one of its extra shortcuts, that shortcut's id ("left"); "" opens the tool.
    public let tool: String
    public let shortcut: String
    public let spec: HotkeySpec
    /// The hub page that shows the tool, when it has one and no native handler.
    public let page: String

    public init(tool: String, shortcut: String = "", spec: HotkeySpec, page: String = "") {
        self.tool = tool
        self.shortcut = shortcut
        self.spec = spec
        self.page = page
    }

    /// "snap" or "snap.left": the name native handlers are registered under (ToolboxHub.handle).
    public var handlerID: String { shortcut.isEmpty ? tool : "\(tool).\(shortcut)" }
}

public enum ToolboxBindings {
    public static func file(in root: URL) -> URL { root.appendingPathComponent("data/toolbox-mac.json") }

    /// Every well-formed binding; a bad row is skipped so it never hides the rest. Nil data gives none.
    public static func parse(_ data: Data?) -> [ToolboxBinding] {
        guard let data, let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rows = object["bindings"] as? [Any] else { return [] }
        var seen = Set<String>()
        return rows.compactMap { row -> ToolboxBinding? in
            guard let row = row as? [String: Any], let tool = row["tool"] as? String, isID(tool),
                  let keys = row["keys"] as? String, let spec = HotkeySpec(keys) else { return nil }
            let shortcut = row["shortcut"] as? String ?? ""
            guard shortcut.isEmpty || isID(shortcut) else { return nil }
            let binding = ToolboxBinding(tool: tool, shortcut: shortcut, spec: spec, page: row["page"] as? String ?? "")
            return seen.insert(binding.handlerID).inserted ? binding : nil
        }
    }

    /// True when Settings › Toolbox switched the tool off (`"toolbox": {"<id>": {"on": false}}` in config.json).
    public static func isSwitchedOff(_ tool: String, config: Data?) -> Bool {
        let object = config.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
        let box = object?["toolbox"] as? [String: Any]
        return (box?[tool] as? [String: Any])?["on"] as? Bool == false
    }

    /// The hub route that opens a tool without a native handler.
    public static func openPath(_ tool: String) -> String { "/api/toolbox/\(tool)/open" }

    public static func isID(_ value: String) -> Bool {
        guard let first = value.unicodeScalars.first, ("a"..."z").contains(first), value.count <= 32 else { return false }
        return value.unicodeScalars.allSatisfy { ("a"..."z").contains($0) || ("0"..."9").contains($0) || $0 == "-" || $0 == "_" }
    }
}
