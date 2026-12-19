import AppKit

/// The menu bar menu's Keep Awake submenu, like Amphetamine's: keep the Mac awake indefinitely or for a while, turn
/// it off, and open the rules (downloads, apps, presenting) in Tools › Keep awake. The server holds the power
/// assertion (app/keepawake.py), so a session and the rules work the same from the menu, the hub and a shortcut.
@MainActor
final class KeepAwakeMenu: NSObject, NSMenuDelegate {
    static let times: [(minutes: Int, title: String)] = [
        (0, "Indefinitely"), (30, "For 30 Minutes"), (60, "For 1 Hour"), (120, "For 2 Hours"), (300, "For 5 Hours"),
        (480, "For 8 Hours"),
    ]
    private static let screenKey = "KeepAwakeScreenOn"

    let item = NSMenuItem(title: "Keep Awake", action: nil, keyEquivalent: "")
    private let submenu = NSMenu(title: "Keep Awake")
    private let statusItem = NSMenuItem(title: "Off", action: nil, keyEquivalent: "")
    private var timeItems: [NSMenuItem] = []
    private var offItem: NSMenuItem?
    private var screenItem: NSMenuItem?
    private let client: HubClient
    private let openRules: () -> Void

    init(client: HubClient, openRules: @escaping () -> Void) {
        self.client = client
        self.openRules = openRules
        super.init()
        UserDefaults.standard.register(defaults: [Self.screenKey: true])
        submenu.autoenablesItems = false
        submenu.delegate = self
        statusItem.isEnabled = false
        submenu.addItem(statusItem)
        submenu.addItem(.separator())
        for time in Self.times {
            let entry = NSMenuItem(title: time.title, action: #selector(start(_:)), keyEquivalent: "")
            entry.target = self
            entry.tag = time.minutes
            submenu.addItem(entry)
            timeItems.append(entry)
        }
        let off = NSMenuItem(title: "Turn Off", action: #selector(stop), keyEquivalent: "")
        off.target = self
        submenu.addItem(off)
        offItem = off
        submenu.addItem(.separator())
        let screen = NSMenuItem(title: "Keep the Screen On", action: #selector(toggleScreen), keyEquivalent: "")
        screen.target = self
        submenu.addItem(screen)
        screenItem = screen
        let rules = NSMenuItem(title: "Rules…", action: #selector(showRules), keyEquivalent: "")
        rules.target = self
        submenu.addItem(rules)
        item.submenu = submenu
        show(nil)
    }

    /// Ask the server for the current state (when the menu bar menu or this submenu opens).
    func refresh() {
        client.call("/api/keepawake") { [weak self] reply in self?.show(reply) }
    }

    func menuNeedsUpdate(_ menu: NSMenu) { refresh() }

    private func show(_ reply: [String: Any]?) {
        let keepScreen = UserDefaults.standard.bool(forKey: Self.screenKey)
        screenItem?.state = keepScreen ? .on : .off
        guard let reply else {
            statusItem.title = "Waiting for the Capy Space service…"
            timeItems.forEach { $0.isEnabled = false; $0.state = .off }
            offItem?.isEnabled = false
            item.state = .off
            return
        }
        let active = reply["active"] as? Bool ?? false
        let manual = reply["manual"] as? [String: Any]
        let until = (manual?["until"] as? NSNumber)?.doubleValue ?? 0
        let reasons = reply["reasons"] as? [String] ?? []
        if let error = reply["error"] as? String, !error.isEmpty {
            statusItem.title = error
        } else if active {
            var why = reasons.map { $0 == "Turned on by you" ? "On" : $0 }
            if manual != nil, until > 0, let first = why.firstIndex(of: "On") {
                let time = DateFormatter.localizedString(from: Date(timeIntervalSince1970: until), dateStyle: .none,
                                                         timeStyle: .short)
                why[first] = "On until \(time)"
            }
            statusItem.title = why.joined(separator: " · ")
        } else if let blocked = reply["blocked"] as? String, !blocked.isEmpty {
            statusItem.title = blocked
        } else {
            statusItem.title = "Off"
        }
        item.state = active ? .on : .off
        for entry in timeItems {
            entry.isEnabled = true
            entry.state = manual != nil && entry.tag == 0 && until == 0 ? .on : .off
        }
        offItem?.isEnabled = manual != nil
    }

    @objc private func start(_ sender: NSMenuItem) {
        let minutes: Any = sender.tag == 0 ? NSNull() : sender.tag
        let body: [String: Any] = ["minutes": minutes, "display": UserDefaults.standard.bool(forKey: Self.screenKey)]
        client.call("/api/keepawake/start", body: body, includeErrors: true) { [weak self] reply in self?.show(reply) }
    }

    @objc private func stop() {
        client.call("/api/keepawake/stop", body: [:], includeErrors: true) { [weak self] reply in self?.show(reply) }
    }

    @objc private func toggleScreen() {
        UserDefaults.standard.set(!UserDefaults.standard.bool(forKey: Self.screenKey), forKey: Self.screenKey)
        screenItem?.state = UserDefaults.standard.bool(forKey: Self.screenKey) ? .on : .off
    }

    @objc private func showRules() { openRules() }
}
