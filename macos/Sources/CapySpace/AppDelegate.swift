import AppKit
import CoreGraphics
import ServiceManagement
import CapyCore
import UserNotifications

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

/// The menu-bar item, the global hotkeys, capy: links, and the local server's lifecycle. Replaces tray.py's tray
/// icon and the startup task on Windows.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate, UNUserNotificationCenterDelegate {
    private let paths = CapyPaths.current()
    private var overlay: OverlayController?
    private var client: HubClient?
    private var hotKey: GlobalHotKey?
    private var commandTapShortcut: GlobalCommandTap?
    private var commandTapItem: NSMenuItem?
    private var commandTapPermissionItem: NSMenuItem?
    private static let commandTapPreference = "DoubleCommandTap"
    private var clipboardHotKey: GlobalHotKey?
    private var captionsHotKey: GlobalHotKey?
    private var captions: CaptionPanel?
    private var models: ModelSetup?
    private var modelsItem: NSMenuItem?
    private var imageModelsItem: NSMenuItem?
    private var supervisor: ServiceSupervisor?
    private var control: ControlServer?
    private var serviceItem: NSMenuItem?
    private var loginItem: NSMenuItem?
    private var terminating = false
    private var hotkeySpec = HotkeySpec(HotkeySpec.defaultSpec)!
    private var statusItem: NSStatusItem?
    private var openItem: NSMenuItem?
    private var stateItem: NSMenuItem?
    private var pauseItem: NSMenuItem?
    private var paused = false
    private var hotkeyTaken = false
    /// Links that arrive before launch finished (the app was started by opening one).
    private var queuedLinks: [URL] = []

    /// Opened straight from the disk image (or from Downloads, which macOS runs from a temporary read-only copy):
    /// "Open at login" would point at a copy that disappears.
    private var runningOutsideApplications: Bool {
        let path = Bundle.main.bundlePath
        return path.contains("/AppTranslocation/") || path.hasPrefix("/Volumes/")
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        #if arch(x86_64)
        if ServiceSupervisor.bundledRuntime != nil {  // the disk image carries Python and llama.cpp for Apple silicon only
            fail("This download of Capy Space is for Macs with Apple silicon (M1 or later). On an Intel Mac, install it from the repository with install-mac.sh instead.")
            return
        }
        #endif
        if runningOutsideApplications && !askToContinueOutsideApplications() { NSApp.terminate(nil); return }
        UNUserNotificationCenter.current().delegate = self
        try? FileManager.default.createDirectory(at: paths.token.deletingLastPathComponent(), withIntermediateDirectories: true)
        guard let hub = HubOrigin.fromConfig(at: paths.config) else {
            fail("Capy Space couldn't read web_port in \(paths.config.path). Fix or remove the setting, then open Capy Space again.")
            return
        }
        hotkeySpec = HotkeySpec.fromConfig(data: try? Data(contentsOf: paths.config))
        let supervisor = ServiceSupervisor(paths: paths, port: hub.port)
        let client = HubClient(origin: hub) { [weak supervisor] in supervisor?.token }
        self.client = client
        captions = CaptionPanel(client: client)

        let overlay = OverlayController(paths: paths, hub: hub, client: client)
        overlay.onAvailabilityChange = { [weak self] up in self?.availabilityChanged(up) }
        self.overlay = overlay

        // The server is this app's child: it starts with the app and stops when you quit it.
        supervisor.onChange = { [weak self] status in self?.serviceChanged(status) }
        self.supervisor = supervisor
        let models = ModelSetup(paths: paths, installer: supervisor.installer)
        models.onChange = { [weak self] text in
            guard let self else { return }
            if let text { self.stateItem?.title = text } else { self.availabilityChanged(self.overlay?.isReady ?? false) }
            self.refreshModelsItem()
        }
        models.onFinished = { [weak supervisor] target, ok in
            if (target == .core || target == .photo) && ok { supervisor?.restart() }
        }
        overlay.onMediaSetup = { [weak models] in models?.offerMedia() }
        overlay.onPrivacySetup = { [weak self] in self?.openPrivacySettings() }
        self.models = models
        buildStatusItem()
        supervisor.start()
        // The disk-image build has everything but the models: offer them once the menu-bar item is up.
        if ServiceSupervisor.bundledRuntime != nil && models.modelsMissing {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in self?.models?.offer() }
        }

        // The server shows and hides the panel through this socket (wake word, popping out to a window, ...).
        let control = ControlServer(socket: paths.root.appendingPathComponent("data/overlay.sock")) { [weak self] command in
            self?.run(command)
        }
        if !control.start() { overlay.log("control socket unavailable") }
        self.control = control

        hotKey = GlobalHotKey(hotkeySpec) { [weak self] in
            MainActor.assumeIsolated { self?.overlay?.toggle() }
        }
        if hotKey == nil {
            hotkeyTaken = true
            overlay.log("hotkey \(hotkeySpec) unavailable (another app may use it)")
            openItem?.keyEquivalent = ""
            stateItem?.title = "Shortcut \(hotkeySpec) is taken: set mac_hotkey in config.json"
        }
        refreshCommandTapShortcut()
        if commandTapEnabled {
            overlay.log(commandTapShortcut == nil ? "Double-tap Command shortcut unavailable"
                                                  : "Double-tap Command shortcut ready")
        }

        let clipboardSpec = HotkeySpec.clipboardFromConfig(data: try? Data(contentsOf: paths.config))
        if let clipboardSpec {
            clipboardHotKey = GlobalHotKey(clipboardSpec) { [weak self] in
                MainActor.assumeIsolated { self?.overlay?.toggle(view: "clipboard") }
            }
            if clipboardHotKey == nil { overlay.log("clipboard hotkey \(clipboardSpec) unavailable") }
        }

        if let captionsSpec = HotkeySpec.captionsFromConfig(data: try? Data(contentsOf: paths.config)) {
            captionsHotKey = GlobalHotKey(captionsSpec) { [weak self] in
                MainActor.assumeIsolated { self?.captions?.toggle() }
            }
            if captionsHotKey == nil { overlay.log("captions hotkey \(captionsSpec) unavailable") }
        }

        overlay.boot()
        let links = queuedLinks
        queuedLinks = []
        links.forEach(handle)
    }

    // MARK: Commands from the server, and quitting

    private func run(_ command: OverlayCommand) {
        guard let overlay else { return }
        switch command.verb {
        case .show: overlay.show(view: command.view)
        case .toggle: overlay.toggle(view: command.view)
        case .hide, .quit: overlay.hide(restoreFocus: true)
        case .prep: break
        case .captions: captions?.toggle()
        case .imageReady: postActivity("A Capy image is ready", view: "create")
        case .scoreFinal: postActivity("A game you follow has a final score", view: "scoreboard")
        }
    }

    private func postActivity(_ title: String, view: String) {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { allowed, _ in
            guard allowed else { return }
            DispatchQueue.main.async {
                let content = UNMutableNotificationContent()
                content.title = "Capy Space"
                content.body = title
                content.userInfo = ["view": view]
                let request = UNNotificationRequest(identifier: "capy-" + view, content: content, trigger: nil)
                UNUserNotificationCenter.current().add(request)
            }
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                           withCompletionHandler completionHandler: @escaping () -> Void) {
        let view = response.notification.request.content.userInfo["view"] as? String
        DispatchQueue.main.async { [weak self] in
            if view == "create" || view == "scoreboard", let view { self?.overlay?.show(view: view) }
            completionHandler()
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let supervisor, !terminating else { return .terminateNow }
        terminating = true
        commandTapShortcut = nil
        overlay?.hide(restoreFocus: true)
        captions?.hide()
        models?.cancel()
        control?.stop()
        // Give the server time to save meeting notes and stop its model servers.
        supervisor.stop { DispatchQueue.main.async { NSApp.reply(toApplicationShouldTerminate: true) } }
        return .terminateLater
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
        add(menu, "Screen history", #selector(openHistory))
        add(menu, "Find files", #selector(openFiles))
        add(menu, "Clipboard", #selector(openClipboard))
        menu.addItem(.separator())
        let toolsItem = NSMenuItem(title: "Tools", action: nil, keyEquivalent: "")
        let tools = NSMenu(title: "Tools")
        add(tools, "Meeting notes", #selector(openMeetings))
        add(tools, "Live Captions", #selector(toggleCaptions))
        add(tools, "Image Creator", #selector(openCreate))
        add(tools, "Sports scores", #selector(openScoreboard))
        toolsItem.submenu = tools
        menu.addItem(toolsItem)
        add(menu, "Settings & privacy", #selector(openPrefs))
        menu.addItem(.separator())
        commandTapItem = add(menu, "Double-tap ⌘ to show or hide Capy Space", #selector(toggleCommandTapShortcut))
        commandTapPermissionItem = add(menu, "Allow double-tap shortcut in Input Monitoring…",
                                       #selector(requestCommandTapPermission))
        add(menu, "Check shortcuts…", #selector(checkShortcuts))
        menu.addItem(.separator())
        pauseItem = add(menu, "Pause screen history", #selector(togglePause))
        menu.addItem(.separator())
        let state = NSMenuItem(title: "Waiting for the Capy Space service…", action: nil, keyEquivalent: "")
        state.isEnabled = false
        menu.addItem(state)
        stateItem = state
        serviceItem = add(menu, "Restart the Capy Space service", #selector(restartService))
        let download = add(menu, "Download AI models…", #selector(downloadModels))
        download.isHidden = !(models?.canInstall ?? false) || !(models?.modelsMissing ?? false)
        modelsItem = download
        imageModelsItem = add(menu, "Media setup…", #selector(downloadImageModels))
        add(menu, "Switch between overlay and window", #selector(toggleWorkspace))
        refreshModelsItem()
        add(menu, "Screen Recording & Accessibility settings…", #selector(openPrivacySettings))
        add(menu, "Show logs in Finder", #selector(showLogs))
        loginItem = add(menu, "Open at login", #selector(toggleLogin))
        menu.addItem(.separator())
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
        if up { supervisor?.markRunning() }
        pauseItem?.isEnabled = up
        if !hotkeyTaken && !(models?.isRunning ?? false), up || supervisor?.status == .starting {
            stateItem?.title = up ? "Ready (\(hotkeySpec))" : "Waiting for the Capy Space service…"
        }
        if let image = Bundle.main.image(forResource: up ? "tray-normal" : "tray-starting") {
            image.size = NSSize(width: 18, height: 18)
            statusItem?.button?.image = image
        }
    }

    private func serviceChanged(_ status: ServiceSupervisor.Status) {
        switch status {
        case .running, .external:
            if overlay?.isReady != true { overlay?.reload() }
        case .stopped, .crashed:
            overlay?.serviceUnavailable()
        case .starting:
            if overlay?.isReady == true { overlay?.serviceUnavailable() }
        case .portInUse:
            overlay?.serviceUnavailable(message: "This port is already in use. Restart Capy’s service after freeing the port.")
        default:
            break
        }
        guard !hotkeyTaken else { return }
        switch status {
        case .notInstalled:
            stateItem?.title = "Not installed: download Capy Space from the GitHub release, or run install-mac.sh"
        case .crashed:
            stateItem?.title = "The service stopped: see data/console.log"
        case .portInUse:
            stateItem?.title = "Local port is already in use"
        case .waitingForKeychain:
            stateItem?.title = "Waiting for the Capy Space data key in Keychain…"
        case .starting:
            stateItem?.title = "Starting the Capy Space service…"
        case .running, .external, .stopped:
            break
        }
        serviceItem?.title = status == .external ? "Service started outside the app (./myrecall.sh)" : "Restart the Capy Space service"
        serviceItem?.isEnabled = status != .external
    }

    private func refreshModelsItem() {
        modelsItem?.isHidden = models.map { !$0.canInstall || !$0.modelsMissing || $0.isRunning } ?? true
        imageModelsItem?.isHidden = !(models?.canInstall ?? false)
    }

    func menuWillOpen(_ menu: NSMenu) {
        refreshCommandTapShortcut()
        refreshModelsItem()
        loginItem?.state = SMAppService.mainApp.status == .enabled ? .on : .off
        // tray.py polls /api/status; here it's enough to refresh when the menu opens (menus update while open).
        client?.call("/api/status") { [weak self] status in
            guard let self, let status else { return }
            self.paused = status["paused"] as? Bool ?? false
            self.pauseItem?.title = self.paused ? "Resume screen history" : "Pause screen history"
        }
    }

    @objc private func openHome() { overlay?.show(view: "home") }
    @objc private func openHistory() { overlay?.show(view: "timeline") }
    @objc private func openFiles() { overlay?.show(view: "files") }
    @objc private func openCreate() { overlay?.show(view: "create") }
    @objc private func openScoreboard() { overlay?.show(view: "scoreboard") }
    @objc private func openClipboard() { overlay?.show(view: "clipboard") }
    @objc private func openMeetings() { overlay?.show(view: "meetings") }
    @objc private func openPrefs() { overlay?.show(view: "prefs") }
    @objc private func toggleCaptions() { captions?.toggle() }

    private var commandTapEnabled: Bool {
        UserDefaults.standard.object(forKey: Self.commandTapPreference) as? Bool ?? true
    }

    private func refreshCommandTapShortcut() {
        let enabled = commandTapEnabled
        if !enabled || !GlobalCommandTap.isPermitted {
            commandTapShortcut = nil
        } else if commandTapShortcut?.isActive != true {
            commandTapShortcut = GlobalCommandTap { [weak self] in
                self?.overlay?.toggle()
            }
        }
        commandTapItem?.state = enabled ? .on : .off
        commandTapPermissionItem?.isHidden = !enabled || commandTapShortcut != nil
    }

    @objc private func toggleCommandTapShortcut() {
        UserDefaults.standard.set(!commandTapEnabled, forKey: Self.commandTapPreference)
        refreshCommandTapShortcut()
    }

    @objc private func checkShortcuts() {
        refreshCommandTapShortcut()
        let command = !commandTapEnabled ? "Off" : commandTapShortcut != nil ? "Ready" : "Needs Input Monitoring"
        let primary = hotKey == nil ? "Unavailable" : "Ready"
        let alert = NSAlert()
        alert.messageText = "Capy Space keyboard shortcuts"
        alert.informativeText = "\(hotkeySpec) — \(primary)\nDouble-tap ⌘ — \(command)"
        alert.addButton(withTitle: "Done")
        if commandTapEnabled && commandTapShortcut == nil {
            alert.addButton(withTitle: "Open Input Monitoring")
        }
        if alert.runModal() == .alertSecondButtonReturn { requestCommandTapPermission() }
    }

    @objc private func requestCommandTapPermission() {
        if CGRequestListenEventAccess() {
            refreshCommandTapShortcut()
            return
        }
        guard let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent")
        else { return }
        NSWorkspace.shared.open(url)
    }

    @objc private func togglePause() {
        client?.call(paused ? "/api/resume" : "/api/pause", body: [:]) { [weak self] reply in
            guard let self, reply != nil else { return }
            self.paused.toggle()
            self.pauseItem?.title = self.paused ? "Resume screen history" : "Pause screen history"
        }
    }

    @objc private func quit() { NSApp.terminate(nil) }

    @objc private func restartService() { supervisor?.restart() }

    @objc private func downloadModels() { models?.offer() }
    @objc private func downloadImageModels() { models?.offerMedia() }
    @objc private func toggleWorkspace() { overlay?.toggleWorkspace() }

    @objc private func openPrivacySettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func showLogs() {
        let data = paths.root.appendingPathComponent("data")
        NSWorkspace.shared.activateFileViewerSelecting([data.appendingPathComponent("myrecall.log")])
    }

    private func askToContinueOutsideApplications() -> Bool {
        let alert = NSAlert()
        alert.messageText = "Move Capy Space to your Applications folder"
        alert.informativeText = "Capy Space is running from the disk image or a temporary copy. Quit, drag Capy Space into Applications, and open it from there. Otherwise “Open at login” can't work and macOS may ask for permissions again."
        alert.addButton(withTitle: "Quit")
        alert.addButton(withTitle: "Continue Anyway")
        NSApp.activate(ignoringOtherApps: true)
        return alert.runModal() == .alertSecondButtonReturn
    }

    @objc private func toggleLogin() {
        if runningOutsideApplications {
            if !askToContinueOutsideApplications() { NSApp.terminate(nil) }
            return
        }
        let service = SMAppService.mainApp
        do {
            if service.status == .enabled { try service.unregister() } else { try service.register() }
        } catch {
            overlay?.log("open at login: \(error.localizedDescription)")
        }
        loginItem?.state = service.status == .enabled ? .on : .off
    }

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
