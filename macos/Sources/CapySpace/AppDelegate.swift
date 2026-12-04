import AppKit
import CapyCore

@main
enum CapySpaceMain {
    @MainActor
    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.accessory)  // menu-bar only: no Dock icon (LSUIElement in Info.plist, too)
        withExtendedLifetime(delegate) { app.run() }
    }
}

/// The menu-bar item, the global hotkey and capy: links. Replaces tray.py's tray icon on Windows.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let paths = CapyPaths.current()
    private var overlay: OverlayController?
    private var client: HubClient?
    private var hotKey: GlobalHotKey?
    private var hotkeySpec = HotkeySpec(HotkeySpec.defaultSpec)!
    private var statusItem: NSStatusItem?
    private var openItem: NSMenuItem?
    private var stateItem: NSMenuItem?
    private var pauseItem: NSMenuItem?
    private var paused = false
    private var hotkeyTaken = false
    /// Links that arrive before launch finished (the app was started by opening one).
    private var queuedLinks: [URL] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        try? FileManager.default.createDirectory(at: paths.token.deletingLastPathComponent(), withIntermediateDirectories: true)
        guard let hub = HubOrigin.fromConfig(at: paths.config) else {
            fail("Capy Space couldn't read web_port in \(paths.config.path). Fix or remove the setting, then open Capy Space again.")
            return
        }
        hotkeySpec = HotkeySpec.fromConfig(data: try? Data(contentsOf: paths.config))
        client = HubClient(paths: paths, origin: hub)

        let overlay = OverlayController(paths: paths, hub: hub)
        overlay.onAvailabilityChange = { [weak self] up in self?.availabilityChanged(up) }
        self.overlay = overlay
        buildStatusItem()

        hotKey = GlobalHotKey(hotkeySpec) { [weak self] in
            MainActor.assumeIsolated { self?.overlay?.toggle() }
        }
        if hotKey == nil {
            hotkeyTaken = true
            overlay.log("hotkey \(hotkeySpec) unavailable (another app may use it)")
            openItem?.keyEquivalent = ""
            stateItem?.title = "Shortcut \(hotkeySpec) is taken: set mac_hotkey in config.json"
        }

        overlay.boot()
        let links = queuedLinks
        queuedLinks = []
        links.forEach(handle)
    }

    // MARK: capy: links

    func application(_ application: NSApplication, open urls: [URL]) {
        guard overlay != nil else { queuedLinks += urls; return }
        urls.forEach(handle)
    }

    private func handle(_ url: URL) {
        guard let overlay, let question = CapyLink.question(from: url.absoluteString) else { return }
        guard !question.isEmpty, let client else { overlay.show(view: "home"); return }
        client.inject(question: question) { _ in overlay.show(view: "home") }
    }

    // MARK: Menu bar

    private func buildStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = item.button {
            if let image = Bundle.main.image(forResource: "tray-normal") {
                image.size = NSSize(width: 18, height: 18)
                button.image = image
            } else {
                button.image = NSImage(systemSymbolName: "pawprint.fill", accessibilityDescription: "Capy Space")
            }
            button.toolTip = "Capy Space"
        }

        let menu = NSMenu()
        menu.delegate = self
        menu.autoenablesItems = false

        let open = add(menu, "Open Capy Space", #selector(openHome))
        if hotkeySpec.modifiers != 0 && !(hotkeySpec.key.hasPrefix("f") && hotkeySpec.key.count > 1) {
            open.keyEquivalent = hotkeySpec.key == "space" ? " " : hotkeySpec.key
            open.keyEquivalentModifierMask = modifierMask(hotkeySpec)
        }
        openItem = open
        add(menu, "Clipboard", #selector(openClipboard))
        add(menu, "Meeting notes…", #selector(openMeetings))
        menu.addItem(.separator())
        pauseItem = add(menu, "Pause recording", #selector(togglePause))
        add(menu, "Preferences & privacy", #selector(openPrefs))
        menu.addItem(.separator())
        let state = NSMenuItem(title: "Waiting for the Capy Space service…", action: nil, keyEquivalent: "")
        state.isEnabled = false
        menu.addItem(state)
        stateItem = state
        add(menu, "Quit Capy Space", #selector(quit), key: "q")

        item.menu = menu
        statusItem = item
        availabilityChanged(false)
    }

    @discardableResult
    private func add(_ menu: NSMenu, _ title: String, _ action: Selector, key: String = "") -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.target = self
        menu.addItem(item)
        return item
    }

    private func modifierMask(_ spec: HotkeySpec) -> NSEvent.ModifierFlags {
        var mask: NSEvent.ModifierFlags = []
        if spec.modifiers & HotkeySpec.command != 0 { mask.insert(.command) }
        if spec.modifiers & HotkeySpec.shift != 0 { mask.insert(.shift) }
        if spec.modifiers & HotkeySpec.option != 0 { mask.insert(.option) }
        if spec.modifiers & HotkeySpec.control != 0 { mask.insert(.control) }
        return mask
    }

    private func availabilityChanged(_ up: Bool) {
        pauseItem?.isEnabled = up
        if !hotkeyTaken {
            stateItem?.title = up ? "Ready (\(hotkeySpec))" : "Waiting for the Capy Space service…"
        }
        if let image = Bundle.main.image(forResource: up ? "tray-normal" : "tray-starting") {
            image.size = NSSize(width: 18, height: 18)
            statusItem?.button?.image = image
        }
    }

    func menuWillOpen(_ menu: NSMenu) {
        // tray.py polls /api/status; here it's enough to refresh when the menu opens (menus update while open).
        client?.call("/api/status") { [weak self] status in
            guard let self, let status else { return }
            self.paused = status["paused"] as? Bool ?? false
            self.pauseItem?.title = self.paused ? "Resume recording" : "Pause recording"
        }
    }

    @objc private func openHome() { overlay?.show(view: "home") }
    @objc private func openClipboard() { overlay?.show(view: "clipboard") }
    @objc private func openMeetings() { overlay?.show(view: "meetings") }
    @objc private func openPrefs() { overlay?.show(view: "prefs") }

    @objc private func togglePause() {
        client?.call(paused ? "/api/resume" : "/api/pause", body: [:]) { [weak self] reply in
            guard let self, reply != nil else { return }
            self.paused.toggle()
            self.pauseItem?.title = self.paused ? "Resume recording" : "Pause recording"
        }
    }

    @objc private func quit() { NSApp.terminate(nil) }

    private func fail(_ message: String) {
        let alert = NSAlert()
        alert.messageText = "Capy Space can't start"
        alert.informativeText = message
        alert.alertStyle = .critical
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
        NSApp.terminate(nil)
    }
}
