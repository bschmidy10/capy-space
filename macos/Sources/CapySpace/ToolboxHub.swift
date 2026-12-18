import AppKit
import CapyCore

/// Registers the Toolbox's global shortcuts (Settings › Toolbox) and routes each press to its tool.
///
/// A native tool attaches its handler once at launch, by tool id or "tool.shortcut":
///
///     ToolboxHub.shared.handle("snap.left") { snapper.snap(.leftHalf) }
///
/// A press runs that handler on the main thread straight from the Carbon event, with no server round trip, so the
/// tool can be on screen well inside the 100 ms target. A tool without a native handler opens its hub page, or asks
/// the server to open it (POST /api/toolbox/<id>/open). Shortcuts are read from data/toolbox-mac.json, which the
/// server writes when Settings saves; AppDelegate calls `register` at launch and on "reload-shortcuts".
@MainActor
final class ToolboxHub {
    static let shared = ToolboxHub()

    private var handlers: [String: () -> Void] = [:]
    private var hotKeys: [String: GlobalHotKey] = [:]
    private(set) var bindings: [ToolboxBinding] = []

    /// Opens a hub page (AppDelegate: the overlay's `toggle(view:)`).
    var openPage: ((String) -> Void)?
    var client: HubClient?
    var log: ((String) -> Void)?

    /// Attach (or replace) the native handler for a tool or one of its shortcuts.
    func handle(_ id: String, _ action: @escaping () -> Void) { handlers[id] = action }

    /// True when the app runs this tool (or "tool.shortcut") itself, with no server round trip.
    func hasHandler(_ id: String) -> Bool { handlers[id] != nil }

    /// Registers every binding in the file, replacing the ones before. Returns "toolbox.<id>" for each shortcut
    /// another app already holds, the same way registerShortcuts names Capy's own.
    @discardableResult
    func register(root: URL) -> [String] {
        hotKeys = [:]  // dropping a GlobalHotKey unregisters it
        bindings = ToolboxBindings.parse(try? Data(contentsOf: ToolboxBindings.file(in: root)))
        var failed: [String] = []
        for binding in bindings {
            let id = binding.handlerID
            if let hotKey = GlobalHotKey(binding.spec, action: { [weak self] in
                MainActor.assumeIsolated { self?.press(tool: binding.tool, shortcut: binding.shortcut, page: binding.page) }
            }) {
                hotKeys[id] = hotKey
            } else {
                failed.append("toolbox." + id)
                log?("toolbox shortcut \(binding.spec) for \(id) unavailable")
            }
        }
        return failed
    }

    /// Run a tool as its shortcut would (the launcher and menus use this too).
    func open(_ tool: String, shortcut: String = "") {
        let page = bindings.first { $0.tool == tool }?.page ?? ""
        press(tool: tool, shortcut: shortcut, page: page)
    }

    private func press(tool: String, shortcut: String, page: String) {
        let id = shortcut.isEmpty ? tool : "\(tool).\(shortcut)"
        if let handler = handlers[id] {
            handler()
        } else if shortcut.isEmpty, !page.isEmpty, let openPage {
            openPage(page)
        } else {
            client?.call(ToolboxBindings.openPath(tool), body: ["shortcut": shortcut], includeErrors: true) { [weak self] reply in
                if let page = reply?["page"] as? String, !page.isEmpty { self?.openPage?(page) }
            }
        }
    }
}
