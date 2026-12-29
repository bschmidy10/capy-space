import AppKit
import ApplicationServices
import AVFoundation
import CoreGraphics
import ServiceManagement
import CapyCore
import Speech
import UserNotifications
#if canImport(Sparkle)
import Sparkle
#endif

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
    private var permissions: PermissionsCheckup?
    private var problemReport: ProblemReport?
    private var removal: RemoveCapy?
    private var betaItem: NSMenuItem?
    private var permissionsItem: NSMenuItem?
    private static let checkupShownPreference = "PermissionsCheckupShown"
    /// Set when first launch shows the checkup, cleared when Ask Capy has opened by itself. It survives macOS's
    /// "Quit & Reopen" after Screen Recording is allowed.
    private static let firstAskPendingPreference = "FirstAskCapyPending"
    /// Open Ask Capy the next time its page is ready (the service is starting or restarting), if that's by then.
    private var openAskCapyUntil: Date?
    private var overlay: OverlayController?
    private(set) var client: HubClient?
    private weak var shortcutTest: NSTextField?
    private var testedShortcuts = Set<String>()
    private func testing(_ key: String) -> Bool {
        guard let label = shortcutTest else { return false }
        testedShortcuts.insert(key)
        label.stringValue = "Detected  " + testedShortcuts.sorted().joined(separator: "  ·  ")
        return true
    }
    private var hotKey: GlobalHotKey?
    private var commandTapShortcut: GlobalCommandTap?
    private var snippets: SnippetExpander?
    private var commandTapItem: NSMenuItem?
    private var voiceModeItem: NSMenuItem?
    private var voiceMode: VoiceMode?
    private var commandTapPermissionItem: NSMenuItem?
    private enum CommandTapState: String {
        case off = "Off"
        case needsPermission = "Needs Input Monitoring"
        case unavailable = "Listener unavailable"
        case ready = "Ready"
    }
    private static let commandTapPreference = "DoubleCommandTap"
    private static let voiceModePreference = "HoldCommandVoice"
    private var clipboardHotKey: GlobalHotKey?
    private var captionsHotKey: GlobalHotKey?
    private var captions: CaptionPanel?
    private var callPrompt: CallPromptPanel?
    private var clickToDo: ClickToDo?
    private var clickToDoHotKey: GlobalHotKey?
    private var clickToDoItem: NSMenuItem?
    private(set) var keepAwakeMenu: KeepAwakeMenu?
    private(set) var screenshots: ScreenshotTool?
    private var screenshotHotKey: GlobalHotKey?
    private var scrollshotHotKey: GlobalHotKey?
    private var screenshotItem: NSMenuItem?
    private var scrollshotItem: NSMenuItem?
    private var minibarHotKey: GlobalHotKey?
    private var minibarSpec: HotkeySpec?
    private var minibar: MiniBarPanel?
    /// Shake while dragging files (Toolbox "dropshelf").
    private var dropShelf: DropShelf?
    private var windowSnapper: WindowSnapper?
    private var windowSwitcher: WindowSwitcher?
    private var windowLayoutsItem: NSMenuItem?
    private var companion: ActiveCompanion?
    private var menuBarIcon: MenuBarIcon?
    private var widgetFeed: WidgetFeed?
    private var serviceWasUp = false
    private var models: ModelSetup?
    private var modelsItem: NSMenuItem?
    private var imageModelsItem: NSMenuItem?
    private var supervisor: ServiceSupervisor?
    private var control: ControlServer?
    private var serviceItem: NSMenuItem?
    private var loginItem: NSMenuItem?
    private var updatesItem: NSMenuItem?
    /// The menu's first line ("Capy Space is ready (⌥Space)") and the Restart item shown when that helps.
    private var statusLineItem: NSMenuItem?
    private var restartItem: NSMenuItem?
    /// Show Capy Space as ▸ Full-screen overlay / Window / Side panel.
    private var windowModeMenu: NSMenu?
    #if canImport(Sparkle)
    private var updater: SPUStandardUpdaterController?
    private let updateFeed = UpdateFeedDelegate()
    #endif
    private var terminating = false
    private var hotkeySpec = HotkeySpec(HotkeySpec.defaultSpec)!
    private var statusItem: NSStatusItem?
    private var statusMenu: NSMenu?
    private var statusPopover: StatusPopover?
    /// The tools the menu-bar hub and the menu's Tools list show (Settings › Toolbox plus Capy's own).
    private var hubTools: HubToolList?
    private var allToolsMenu: NSMenu?
    private var allToolsTiles: [HubTile] = []
    /// Click to Do's and Live Captions' shortcuts as registered, for their hub tiles (nil when off).
    private var clickToDoSpec: HotkeySpec?
    private var captionsSpec: HotkeySpec?
    private var selectionRequest = 0
    private var openItem: NSMenuItem?
    private var minibarItem: NSMenuItem?
    private var stateItem: NSMenuItem?
    private var pauseItem: NSMenuItem?
    private var paused = false
    private var historyNeedsPermission = false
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
        #if canImport(Sparkle)
        if !runningOutsideApplications, Bundle.main.object(forInfoDictionaryKey: "SUFeedURL") != nil {
            updater = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: updateFeed, userDriverDelegate: nil)
        }
        #endif
        UNUserNotificationCenter.current().delegate = self
        try? FileManager.default.createDirectory(at: paths.token.deletingLastPathComponent(), withIntermediateDirectories: true)
        guard let hub = HubOrigin.fromConfig(at: paths.config) else {
            fail("Capy Space couldn't read web_port in \(paths.config.path). Fix or remove the setting, then open Capy Space again.")
            return
        }
        hotkeySpec = HotkeySpec.fromConfig(data: try? Data(contentsOf: paths.config))
        keepCommandGesturesOnUpgrade()
        let supervisor = ServiceSupervisor(paths: paths, port: hub.port)
        let client = HubClient(origin: hub) { [weak supervisor] in supervisor?.token }
        self.client = client
        NSApp.servicesProvider = self
        captions = CaptionPanel(client: client)
        let callPrompt = CallPromptPanel(client: client)
        callPrompt.onTake = { [weak self] app in
            self?.menuBarIcon?.notesStarted()
            self?.postActivity("Taking notes for your \(app) call. They stop when it ends.", view: "meetings", unique: true)
        }
        self.callPrompt = callPrompt
        let clickToDo = ClickToDo(client: client)
        clickToDo.onNeedsPermission = { [weak self] in self?.clickToDoNeedsPermission() }
        clickToDo.onSearchCapy = { [weak self] query in
            self?.client?.inject(question: query) { _ in self?.overlay?.show(view: "home") }
        }
        self.clickToDo = clickToDo
        let screenshots = ScreenshotTool(client: client)
        screenshots.onNeedsPermission = { [weak self] in self?.clickToDoNeedsPermission(feature: "Screenshots") }
        screenshots.log = { [weak self] in self?.overlay?.log($0) }
        self.screenshots = screenshots
        let minibar = MiniBarPanel(client: client)
        self.minibar = minibar
        let companion = ActiveCompanion(client: client)
        self.companion = companion

        let overlay = OverlayController(paths: paths, hub: hub, client: client)
        overlay.onAvailabilityChange = { [weak self] up in self?.availabilityChanged(up) }
        self.overlay = overlay
        setUpWindowSnapper(overlay: overlay, client: client)
        setUpMenuBarIcon(overlay: overlay, client: client, clickToDo: clickToDo)

        // The server is this app's child: it starts with the app and stops when you quit it.
        supervisor.onChange = { [weak self] status in self?.serviceChanged(status) }
        self.supervisor = supervisor
        let models = ModelSetup(paths: paths, installer: supervisor.installer)
        models.onChange = { [weak self] text in
            guard let self else { return }
            if let text { self.stateItem?.title = text } else { self.availabilityChanged(self.overlay?.isReady ?? false) }
            self.refreshModelsItem()
        }
        models.onFinished = { [weak self] target, ok in
            guard let self, ok, target == .core || target == .photo || target == .smart else { return }
            if target == .core {
                // The restart closes Ask Capy: bring it back if it was open, or say that it's ready.
                if self.overlay?.isShown == true {
                    self.openAskCapyUntil = Date().addingTimeInterval(60)
                } else if self.permissions?.isFirstRunOpen != true {  // closing that window opens Ask Capy anyway
                    // Unless notifications are already allowed, Ask Capy opens instead. Asking for them here would hold
                    // the news back until someone answers macOS's prompt.
                    self.postActivity("Capy is ready. Open it to ask your first question.", view: "home") { [weak self] in
                        self?.openFirstAskCapy(restart: false)
                    }
                }
            }
            self.supervisor?.restart()
        }
        overlay.onMediaSetup = { [weak models] in models?.offerMedia() }
        overlay.onDownloadModels = { [weak models] in models?.offer() }
        overlay.onPrivacySetup = { [weak self] in self?.openPrivacySettings() }
        overlay.onCheckForUpdates = { [weak self] in self?.checkForUpdates(nil) }
        overlay.onCheckShortcuts = { [weak self] in self?.checkShortcuts() }
        overlay.onPermissionsCheckup = { [weak self] in self?.openPermissionsCheckup() }
        overlay.onReportProblem = { [weak self] in self?.reportProblem() }
        overlay.onRemoveCapy = { [weak self] in self?.removeCapy() }
        overlay.onReloadShortcuts = { [weak self] in
            guard let self else { return [] }
            let failed = self.registerShortcuts()
            self.availabilityChanged(self.overlay?.isReady ?? false)  // the menu shows the new shortcut
            self.hubTools?.refresh()  // a Toolbox change shows in the hub and the Tools menu at once
            return failed
        }
        overlay.onToggleCaptions = { [weak self] in self?.captions?.toggle() }
        overlay.onRunTool = { [weak self] id in self?.runToolFromOverlay(id) }
        overlay.captionsShown = { [weak self] in self?.captions?.isShown ?? false }
        // "Open in Capy Space" from the mini bar: the question goes to the hub's inbox, then the hub opens.
        minibar.openInCapy = { [weak self, weak client] question in
            guard let client else { return }
            client.call("/api/hub/inject", body: ["text": question]) { _ in self?.overlay?.show(view: "home") }
        }
        // The launcher's rows: hub pages, and Toolbox commands run the same way as their shortcuts.
        minibar.openView = { [weak self] view in self?.overlay?.show(view: view) }
        minibar.runTool = { tool, shortcut in ToolboxHub.shared.open(tool, shortcut: shortcut) }
        companion.openHub = { [weak self] view in self?.overlay?.show(view: view) }
        let shelf = DropShelf()
        shelf.onFix = { [weak self] urls in self?.openFileFixes(urls.map(\.path)) }
        dropShelf = shelf
        ToolboxHub.shared.handle("dropshelf") { [weak shelf] in shelf?.toggle() }
        // The desktop widget reads a snapshot this app keeps current (only while a widget is on the desktop).
        if let feed = WidgetFeed(client: client) {
            feed.log = { [weak overlay] message in overlay?.log(message) }
            feed.start()
            widgetFeed = feed
        }
        self.models = models
        buildStatusItem()
        supervisor.start()
        // Relaunched partway through first launch ("Quit & Reopen" after allowing Screen Recording).
        let firstAskPending = UserDefaults.standard.bool(forKey: Self.firstAskPendingPreference)
        // The disk-image build has everything but the models: offer them once the menu-bar item is up.
        let offersModels = ServiceSupervisor.bundledRuntime != nil && models.modelsMissing
        if offersModels {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
                self?.models?.offer()  // returns once it's answered; Ask Capy would cover the question
                if firstAskPending { self?.openFirstAskCapy(restart: false) }
            }
        }

        // The server shows and hides the panel through this socket (wake word, popping out to a window, ...).
        let control = ControlServer(socket: paths.root.appendingPathComponent("data/overlay.sock")) { [weak self] command in
            self?.run(command)
        }
        if !control.start() { overlay.log("control socket unavailable") }
        self.control = control

        registerShortcuts()
        for line in systemShortcutClashes() { overlay.log(line) }
        let clashes = shortcutConflicts()
        if !clashes.isEmpty {
            overlay.log("\(hotkeySpec) is also the default shortcut of \(clashes.joined(separator: ", "))")
            // Tell people once per clashing app, not at every launch.
            let key = "shortcutClashNotice-" + clashes.joined(separator: "+")
            if !UserDefaults.standard.bool(forKey: key) {
                UserDefaults.standard.set(true, forKey: key)
                postActivity("\(clashes.joined(separator: " and ")) also use\(clashes.count == 1 ? "s" : "") \(hotkeySpec). "
                             + "If it doesn't open Capy, see Help › Keyboard shortcuts › Check shortcuts… in the menu bar.",
                             view: "home")
            }
        }
        let voice = VoiceMode()
        // Released ⌘: the words go to Ask Capy's inbox as a typed question would, and Ask Capy opens to answer or act.
        voice.onAsk = { [weak self] words in
            guard let self, let client = self.client else { return }
            client.call("/api/hub/inject", body: ["text": words]) { [weak self] _ in self?.overlay?.show(view: "home") }
        }
        voiceMode = voice
        let commandStatus = refreshCommandTapShortcut()
        overlay.log("Double-tap Command: \(commandStatus.rawValue)")
        let snippets = SnippetExpander(client: client)
        snippets.log = { [weak overlay] message in overlay?.log(message) }
        snippets.start()
        self.snippets = snippets
        overlay.log("Hold Command to talk: \(voiceModeEnabled ? commandStatus.rawValue : CommandTapState.off.rawValue)")

        clickToDo.log = { [weak overlay] message in overlay?.log(message) }

        overlay.boot()
        if firstAskPending && !offersModels { openFirstAskCapy(restart: false) }
        offerPermissionsCheckupOnce()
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
        case .companion: companion?.refresh()
        case .promiseFound:
            postActivity("Capy noticed something you promised to do. Ask “what did I promise?” to add it to Reminders.",
                         view: "home")
        case .recapReady: postActivity("Your day in review is ready.", view: "recap")
        case .alertReady:
            let plain = "Something you asked Capy to watch for just happened."
            guard let client else { postActivity(plain, view: "alerts", unique: true); break }
            client.call("/api/alerts/notice", body: [:]) { [weak self] reply in  // no words while Capy is locked
                self?.postActivity((reply?["text"] as? String) ?? plain, view: "alerts", unique: true)
            }
        case .clickToDo: openClickToDo()
        case .dropShelf: dropShelf?.toggle()
        case .screenshot: takeScreenshot()
        case .scrollshot: takeScrollingScreenshot()
        case .dock: overlay.toggleSidePanel()
        case .callPrompt: if let app = command.app { callPrompt?.show(app: app) }
        case .callStarted:
            menuBarIcon?.notesStarted()
            if let app = command.app {
                postActivity("Taking notes for your \(app) call. They stop when it ends.", view: "meetings", unique: true)
            }
        case .callEnded:
            callPrompt?.close()
            menuBarIcon?.notesEnded()
            if let app = command.app {
                postActivity("Your \(app) call ended. Writing the notes on this Mac…", view: "meetings", unique: true)
            }
        // The menu-bar icon's state, pushed by the server whichever surface changed it (hubmac.watch_menubar).
        case .history: updatePauseState(command.state == "paused")
        case .permission:
            historyNeedsPermission = command.state == "missing"
            updatePauseState(paused)
        case .notes:
            if command.state == "on" { menuBarIcon?.notesStarted() } else { menuBarIcon?.notesEnded() }
        case .service:
            if command.state == "stopping" {
                // Dim at once and drop an answer that can't finish; the supervisor brings it back.
                menuBarIcon?.serviceChanged(.starting)
            } else if overlay.isReady != true {
                overlay.reload()
            }
        }
    }

    /// `unique`: a notice for each call, so a newer one doesn't replace an older one in Notification Center.
    /// `ifNotAllowed`: what to do instead when notifications aren't allowed yet, without asking for them.
    private func postActivity(_ title: String, view: String, unique: Bool = false,
                              ifNotAllowed: (@MainActor @Sendable () -> Void)? = nil) {
        if let ifNotAllowed {
            UNUserNotificationCenter.current().getNotificationSettings { settings in
                let allowed = settings.authorizationStatus == .authorized && settings.alertSetting == .enabled
                DispatchQueue.main.async { [weak self] in
                    if allowed { self?.postActivity(title, view: view, unique: unique) } else { ifNotAllowed() }
                }
            }
            return
        }
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { allowed, _ in
            guard allowed else { return }
            DispatchQueue.main.async {
                let content = UNMutableNotificationContent()
                content.title = "Capy Space"
                content.body = title
                content.userInfo = ["view": view]
                let identifier = "capy-" + view + (unique ? "-" + UUID().uuidString : "")
                let request = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
                UNUserNotificationCenter.current().add(request)
            }
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                           withCompletionHandler completionHandler: @escaping () -> Void) {
        let view = response.notification.request.content.userInfo["view"] as? String
        DispatchQueue.main.async { [weak self] in
            if let view, ["home", "meetings", "recap", "alerts"].contains(view) { self?.overlay?.show(view: view) }
            completionHandler()
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let supervisor, !terminating else { return .terminateNow }
        terminating = true
        commandTapShortcut = nil
        snippets?.stop()
        voiceMode?.cancel()
        statusPopover?.close()
        overlay?.hide(restoreFocus: true)
        captions?.hide()
        callPrompt?.close()
        clickToDo?.close()
        minibar?.hide()
        companion?.dismiss()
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
        if let mode = MenuBarHub.linkMode(from: url.absoluteString) {  // capy://menubar[/clipboard]
            if let button = statusItem?.button, let popover = statusPopover, !popover.isShown {
                popover.toggle(from: button, mode: mode == "clipboard" ? .clipboard : .hub)
            }
            return
        }
        if let view = WidgetLink.view(from: url.absoluteString) {  // a desktop widget opening one of Capy's pages
            overlay?.show(view: view)
            return
        }
        guard let overlay, let question = CapyLink.question(from: url.absoluteString) else { return }
        guard !question.isEmpty, let client else { overlay.show(view: "home"); return }
        client.inject(question: question) { _ in overlay.show(view: "home") }
    }

    @objc(askCapyAboutSelection:userData:error:)
    func askCapyAboutSelection(_ pasteboard: NSPasteboard, userData: String?,
                              error: AutoreleasingUnsafeMutablePointer<NSString?>?) {
        let urls = pasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        let paths = urls.isEmpty
            ? pasteboard.propertyList(forType: .init("NSFilenamesPboardType")) as? [String] ?? []
            : urls.compactMap { $0.isFileURL && ($0.host == nil || $0.host == "" || $0.host == "localhost") ? $0.path : nil }
        let body: [String: Any]
        if !paths.isEmpty && paths.count <= 4 && (urls.isEmpty || urls.count == paths.count) {
            body = ["paths": paths]
        } else if paths.isEmpty, let text = pasteboard.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !text.isEmpty, text.unicodeScalars.count <= 16_000 {
            body = ["text": text]
        } else {
            error?.pointee = "Select up to four local files or 16,000 characters of text."
            return
        }
        selectionRequest += 1
        let request = selectionRequest
        Task {
            do {
                let client = try await readyClient()
                guard !terminating, request == selectionRequest else { return }
                let reply = await client.request("/api/native/selection", body: body, includeErrors: true)
                guard !terminating, request == selectionRequest else {
                    if let id = reply?["id"] as? String {
                        client.call("/api/attachments/discard-selection", body: ["id": id])
                    }
                    return
                }
                guard let id = reply?["id"] as? String, let label = reply?["label"] as? String else {
                    throw CapyIntentError.action(reply?["error"] as? String ?? "Capy Space couldn’t open this selection.")
                }
                overlay?.showSelection(["id": id, "label": label, "preview": reply?["preview"] as? String ?? ""])
            } catch {
                guard !terminating, request == selectionRequest else { return }
                let alert = NSAlert()
                alert.messageText = "Couldn’t open selection"
                alert.informativeText = error.localizedDescription
                alert.addButton(withTitle: "OK")
                NSApp.activate(ignoringOtherApps: true)
                alert.runModal()
            }
        }
    }

    // MARK: Finder Quick Actions (Services on a selected file)

    /// The one local file a Finder service was given, or nil with the reason in `error`.
    private func serviceFile(_ pasteboard: NSPasteboard, _ error: AutoreleasingUnsafeMutablePointer<NSString?>?) -> String? {
        let urls = pasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        let paths = urls.compactMap { $0.isFileURL && ($0.host == nil || $0.host == "" || $0.host == "localhost") ? $0.path : nil }
        guard paths.count == 1, urls.count == 1 else {
            error?.pointee = paths.isEmpty ? "Select a file in Finder first." : "Select one file at a time."
            return nil
        }
        return paths[0]
    }

    /// "Summarize with Capy": the mini bar opens with the file attached and summarizes it straight away, as the
    /// Windows Explorer menu does (app/minibar.py's PROMPTS["summarize"]).
    @objc(summarizeFileWithCapy:userData:error:)
    func summarizeFileWithCapy(_ pasteboard: NSPasteboard, userData: String?,
                               error: AutoreleasingUnsafeMutablePointer<NSString?>?) {
        guard let path = serviceFile(pasteboard, error) else { return }
        minibar?.show(file: path, ask: MiniBarPanel.summarizePrompt)
    }

    /// "Ask Capy about this file": the mini bar opens with the file attached, ready for your question.
    @objc(askCapyAboutFile:userData:error:)
    func askCapyAboutFile(_ pasteboard: NSPasteboard, userData: String?,
                          error: AutoreleasingUnsafeMutablePointer<NSString?>?) {
        guard let path = serviceFile(pasteboard, error) else { return }
        minibar?.show(file: path, ask: nil)
    }

    /// "Find similar files with Capy": Ask Capy opens on files like this one from the file index.
    @objc(findSimilarFilesWithCapy:userData:error:)
    func findSimilarFilesWithCapy(_ pasteboard: NSPasteboard, userData: String?,
                                  error: AutoreleasingUnsafeMutablePointer<NSString?>?) {
        guard let path = serviceFile(pasteboard, error) else { return }
        Task {
            guard let client = try? await readyClient(), !terminating else { return }
            client.call("/api/hub/inject", body: ["nav": "similar", "path": path]) { [weak self] _ in
                self?.overlay?.show(view: "home")
            }
        }
    }

    // MARK: Quick file fixes and the drop shelf from Finder

    /// Every local file a Finder service was given, or [] with the reason in `error`.
    private func serviceFiles(_ pasteboard: NSPasteboard, _ error: AutoreleasingUnsafeMutablePointer<NSString?>?) -> [String] {
        let urls = pasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        let paths = urls.compactMap { $0.isFileURL && ($0.host == nil || $0.host == "" || $0.host == "localhost") ? $0.path : nil }
        if paths.isEmpty { error?.pointee = "Select files in Finder first." }
        return paths
    }

    /// Hand files to Quick file fixes and open it (Finder's Quick Actions and the drop shelf's Quick fix).
    func openFileFixes(_ paths: [String], op: String = "") {
        Task {
            guard let client = try? await readyClient(), !terminating else { return }
            client.call("/api/filefix/stage", body: ["paths": Array(paths.prefix(200)), "op": op]) { [weak self] _ in
                self?.overlay?.show(view: "filefix")
            }
        }
    }

    /// "Quick fix with Capy": the selected files open in Quick file fixes.
    @objc(fixFilesWithCapy:userData:error:)
    func fixFilesWithCapy(_ pasteboard: NSPasteboard, userData: String?, error: AutoreleasingUnsafeMutablePointer<NSString?>?) {
        let paths = serviceFiles(pasteboard, error)
        if !paths.isEmpty { openFileFixes(paths) }
    }

    /// "Shrink with Capy": smaller copies are saved beside the originals straight away, then a notification says
    /// how much was saved.
    @objc(shrinkFilesWithCapy:userData:error:)
    func shrinkFilesWithCapy(_ pasteboard: NSPasteboard, userData: String?, error: AutoreleasingUnsafeMutablePointer<NSString?>?) {
        let paths = serviceFiles(pasteboard, error)
        guard !paths.isEmpty else { return }
        Task {
            guard let client = try? await readyClient(), !terminating else { return }
            client.call("/api/filefix/start", body: ["op": "shrink", "paths": Array(paths.prefix(200)),
                                                     "opts": ["level": "balanced"]], includeErrors: true) { [weak self] reply in
                guard let id = reply?["id"] as? String else {
                    self?.postActivity((reply?["error"] as? String) ?? "Capy couldn’t shrink those files.", view: "filefix", unique: true)
                    return
                }
                self?.followShrink(id, client: client, polls: 0)
            }
        }
    }

    private func followShrink(_ id: String, client: HubClient, polls: Int) {
        client.call("/api/filefix/job", body: ["id": id]) { [weak self] reply in
            guard let self, let reply, let state = reply["state"] as? String else { return }
            if state == "queued" || state == "running" {
                guard polls < 7200 else { return }  // an hour of video
                Timer.scheduledTimer(withTimeInterval: 0.5, repeats: false) { [weak self] _ in
                    MainActor.assumeIsolated { self?.followShrink(id, client: client, polls: polls + 1) }
                }
                return
            }
            guard let outcome = ToolboxActions.shrinkOutcome(from: reply) else { return }
            var text = ToolboxActions.shrinkSentence(outcome) { ByteCountFormatter.string(fromByteCount: $0, countStyle: .file) }
            if outcome.failed.count > 1 { text += " Open Quick file fixes to see the others." }
            self.postActivity(text, view: "filefix", unique: true)
        }
    }

    /// "Add to Capy drop shelf": park the selected files on the shelf.
    @objc(addFilesToDropShelf:userData:error:)
    func addFilesToDropShelf(_ pasteboard: NSPasteboard, userData: String?, error: AutoreleasingUnsafeMutablePointer<NSString?>?) {
        let paths = serviceFiles(pasteboard, error)
        if !paths.isEmpty { dropShelf?.add(paths.map { URL(fileURLWithPath: $0) }) }
    }

    func showCapy() { overlay?.show(view: "home") }

    // MARK: Shortcuts, Siri and Spotlight actions (CapyIntents.swift)

    /// Ask Capy Space one question and hand back the whole answer (as the mini bar would show it).
    func answer(_ question: String) async throws -> String {
        let client = try await readyClient()
        let (response, bytes) = try await client.stream("/api/quick", body: ["q": String(question.prefix(QuickAnswer.maxQuestion)),
                                                                            "events": true])
        if response.statusCode == 423 {
            throw CapyIntentError.action("Capy Space is locked. Open it and unlock with Touch ID to ask about your history, files or meetings.")
        }
        guard (200..<300).contains(response.statusCode) else {
            throw CapyIntentError.action("Capy Space couldn’t answer (\(response.statusCode)).")
        }
        var text = ""
        for try await line in bytes.lines {
            if case .text(let piece)? = QuickAnswer.parse(line: line) { text += piece }
        }
        let answer = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !answer.isEmpty else { throw CapyIntentError.action("Capy returned no answer.") }
        return answer
    }

    /// Search screen history or files: the same wording the Windows Command Palette extension uses, so the hub
    /// routes it the same way. Ask Capy opens to show the results.
    func search(_ question: String) async throws {
        let client = try await readyClient()
        guard await client.request("/api/hub/inject", body: ["text": String(question.prefix(1000))]) != nil else {
            throw CapyIntentError.action("Couldn’t reach Capy Space.")
        }
        overlay?.show(view: "home")
    }

    /// Summarize whatever text is on the clipboard with Click to Do's Summarize prompt, on this Mac.
    func summarizeClipboard() async throws -> String {
        let board = NSPasteboard.general
        let types = Set((board.types ?? []).map(\.rawValue))
        guard types.isDisjoint(with: ["org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType"]) else {
            throw CapyIntentError.action("The clipboard holds something marked private, so Capy left it alone.")
        }
        guard let text = board.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else {
            throw CapyIntentError.action("There’s no text on the clipboard to summarize.")
        }
        guard text.unicodeScalars.count <= 16_000 else {
            throw CapyIntentError.action("The clipboard text is too long. Copy at most 16,000 characters.")
        }
        let client = try await readyClient()
        var summary = ""
        if let error = await client.stream("/api/clicktodo/action", body: ["action": "Summarize", "text": text],
                                           onText: { summary += $0 }) {
            throw CapyIntentError.action(error)
        }
        let result = summary.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !result.isEmpty else { throw CapyIntentError.action("Capy returned no summary.") }
        return result
    }

    func readyClient() async throws -> HubClient {
        guard let client else { throw CapyIntentError.unavailable }
        for _ in 0..<10 {
            if terminating { break }
            if CapyStatus(await client.request("/api/native/status")) != nil { return client }
            try await Task.sleep(for: .milliseconds(400))
        }
        throw CapyIntentError.unavailable
    }

    func startMeetingNotes(sources: String) async throws {
        let client = try await readyClient()
        let reply = await client.request("/api/meetings/start", body: ["sources": sources], includeErrors: true)
        guard reply?["recording"] as? Bool == true else {
            throw CapyIntentError.action(reply?["error"] as? String ?? "Couldn’t start taking notes. Check audio permissions in Capy Space.")
        }
        menuBarIcon?.notesStarted()
        overlay?.show(view: "meetings")
    }

    func pauseScreenHistory() async throws {
        let client = try await readyClient()
        guard await client.request("/api/pause", body: [:])?["paused"] as? Bool == true else {
            throw CapyIntentError.action("Couldn’t pause screen history.")
        }
        updatePauseState(true)
    }

    // MARK: Menu bar

    /// The right-click menu, about ten items: what state Capy is in (in plain words, with Restart when that helps),
    /// opening Capy Space and Quick Ask, every tool in one Tools submenu, how Capy Space opens, the screen history
    /// switch, Settings, Help (updates, setup, shortcuts, troubleshooting) and Quit.
    private func buildStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = item.button {
            button.toolTip = "Capy Space"
            button.setAccessibilityLabel("Capy Space")
            button.setAccessibilityHelp("Opens Capy Space’s menu-bar hub. Control-click or right-click for more commands.")
            // VoiceOver's "show menu" (VO-Shift-M) reaches the menu, which a status item with a popover doesn't have.
            button.setAccessibilityCustomActions([
                NSAccessibilityCustomAction(name: "Show menu") { [weak self] in
                    self?.statusPopover?.close()
                    self?.showStatusMenu()
                    return true
                },
            ])
            button.target = self
            button.action = #selector(statusItemPressed)
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
            menuBarIcon?.button = button
        }

        let menu = NSMenu()
        menu.delegate = self
        menu.autoenablesItems = false

        let statusLine = NSMenuItem(title: MenuBarService.starting.statusLine(shortcut: nil), action: nil, keyEquivalent: "")
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        statusLineItem = statusLine
        restartItem = add(menu, "Restart Capy Space", #selector(restartService))
        restartItem?.isHidden = true
        menu.addItem(.separator())

        let open = add(menu, "Open Capy Space", #selector(openHome))
        if hotkeySpec.modifiers != 0 && !(hotkeySpec.key.hasPrefix("f") && hotkeySpec.key.count > 1) {
            open.keyEquivalent = hotkeySpec.key == "space" ? " " : hotkeySpec.key
            open.keyEquivalentModifierMask = modifierMask(hotkeySpec)
        }
        openItem = open
        minibarItem = add(menu, "Quick Ask…", #selector(toggleMinibar))
        refreshMinibarItem()
        if let client {
            let keepAwake = KeepAwakeMenu(client: client) { [weak self] in self?.overlay?.show(view: "keepawake") }
            keepAwakeMenu = keepAwake  // shown inside Tools, while the Keep awake tool is on
        }
        // Every switched-on tool, from the Toolbox registry, so a new tool shows up here without touching this menu.
        allToolsMenu = addSubmenu(menu, "Tools")
        let modes = addSubmenu(menu, "Show Capy Space as")
        for mode in WindowMode.allCases {
            let entry = add(modes, mode.title, #selector(windowModePicked(_:)))
            entry.representedObject = mode.title
        }
        windowModeMenu = modes
        menu.addItem(.separator())
        pauseItem = add(menu, "Pause screen history", #selector(togglePause))
        add(menu, "Settings…", #selector(openPrefs), key: ",")
        let help = addSubmenu(menu, "Help")
        let version = NSMenuItem(title: "Capy Space " + AppBuild.installed.label, action: nil, keyEquivalent: "")
        version.isEnabled = false
        version.isHidden = AppBuild.installed.label.isEmpty
        help.addItem(version)
        updatesItem = add(help, "Check for updates…", #selector(checkForUpdates))
        betaItem = add(help, "Get beta updates", #selector(toggleBetaUpdates))
        help.addItem(.separator())
        permissionsItem = add(help, "Permissions checkup…", #selector(openPermissionsCheckup))
        let shortcuts = addSubmenu(help, "Keyboard shortcuts")
        commandTapItem = add(shortcuts, "Double-tap ⌘ to toggle Capy Space", #selector(toggleCommandTapShortcut))
        voiceModeItem = add(shortcuts, "Hold ⌘ to talk to Capy", #selector(toggleVoiceMode))
        commandTapPermissionItem = add(shortcuts, "Allow Input Monitoring…",
                                       #selector(requestCommandTapPermission))
        add(shortcuts, "Check shortcuts…", #selector(checkShortcuts))
        let download = add(help, "Download AI models…", #selector(downloadModels))
        download.isHidden = !(models?.canInstall ?? false) || !(models?.modelsMissing ?? false)
        modelsItem = download
        imageModelsItem = add(help, "Media setup…", #selector(downloadImageModels))
        refreshModelsItem()
        loginItem = add(help, "Open at login", #selector(toggleLogin))
        help.addItem(.separator())
        // Diagnostics, with the technical detail (log paths, how the service was started), stay down here.
        let support = addSubmenu(help, "Troubleshooting")
        let state = NSMenuItem(title: "Waiting for the Capy Space service…", action: nil, keyEquivalent: "")
        state.isEnabled = false
        support.addItem(state)
        stateItem = state
        serviceItem = add(support, "Restart the Capy Space service", #selector(restartService))
        add(support, "Show logs in Finder", #selector(showLogs))
        add(support, "Report a problem…", #selector(reportProblem))
        help.addItem(.separator())
        add(help, "Remove Capy Space from this Mac…", #selector(removeCapy))
        menu.addItem(.separator())
        add(menu, "Quit Capy Space", #selector(quit), key: "q")
        // Symbols beside the everyday commands, as in macOS's own menus, so they're found at a glance.
        let symbols = ["Open Capy Space": "macwindow", "Quick Ask…": "sparkles", "Tools": "square.grid.2x2",
                       "Show Capy Space as": "macwindow.on.rectangle", "Pause screen history": "pause.circle",
                       "Settings…": "gearshape", "Help": "questionmark.circle",
                       "Restart Capy Space": "arrow.clockwise"]
        for item in menu.items {
            if let name = symbols[item.title] { item.image = NSImage(systemSymbolName: name, accessibilityDescription: nil) }
        }

        statusMenu = menu
        statusItem = item
        installViewMenu()
        if let client {
            let tools = HubToolList(client: client)
            tools.coreTiles = { [weak self] in
                MenuBarHub.coreTiles(clickToDo: self?.clickToDoSpec, captions: self?.captionsSpec)
            }
            hubTools = tools
            let panel = StatusPopover(client: client, tools: tools)
            // The Tools submenu follows a Toolbox change at once, not one menu-open later.
            let popoverFollows = tools.onChange
            tools.onChange = { [weak self] in
                popoverFollows?()
                self?.rebuildAllToolsMenu()
            }
            panel.runTile = { [weak self] tile in self?.runHubTile(tile) }
            panel.quickAsk = { [weak self] text in self?.minibar?.show(typed: text) }
            panel.askShortcut = { [weak self] in self?.minibarSpec?.description }
            panel.windowMenu = { [weak self] in
                guard let snapper = self?.windowSnapper, snapper.settings.enabled else { return nil }
                return snapper.makeMenu()
            }
            panel.isShowing = { [weak self] tile in tile.action == .captions && self?.captions?.isShown == true }
            panel.open = { [weak self] view in self?.overlay?.show(view: view) }
            panel.showMenu = { [weak self] in self?.showStatusMenu() }
            panel.openRecordingSettings = { [weak self] in self?.openPrivacySettings() }
            panel.service = { [weak self] in self?.menuBarService ?? .starting }
            panel.shortcutTaken = { [weak self] in
                guard let self, self.hotkeyTaken else { return nil }
                return self.hotkeySpec.description
            }
            panel.fixProblem = { [weak self] fix in self?.fixMenuBarProblem(fix) }
            panel.readyReply = { [weak self] in self?.menuBarIcon?.readyPreview }
            panel.mood = { [weak self] in self?.menuBarIcon.map { CapyMood.current($0.model) } ?? .idle }
            panel.openReply = { [weak self] in
                self?.menuBarIcon?.takeReadyAnswer()
                self?.overlay?.show(view: "home")
            }
            panel.onStatus = { [weak self] status in self?.statusSeen(status) }
            panel.changeHistory = { [weak self] pause, completion in
                guard let self else { completion("The Capy Space service is unavailable."); return }
                self.setHistoryPaused(pause, completion: completion)
            }
            panel.pasteNextLabel = { ToolboxHub.shared.bindings.first { $0.handlerID == "clipboard.next" }?.spec.description }
            statusPopover = panel
            menuBarIcon?.onChange = { [weak panel] in panel?.iconChanged() }
        }
        availabilityChanged(false)
    }

    /// A click on the icon always opens the hub (a waiting reply is its top row, so the click is predictable); a
    /// right-click or control-click opens the menu, as with any menu-bar item.
    @objc private func statusItemPressed() {
        guard let button = statusItem?.button else { return }
        let event = NSApp.currentEvent
        let secondary = event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true
        if secondary || statusPopover == nil {
            statusPopover?.close()
            showStatusMenu()
            return
        }
        statusPopover?.toggle(from: button, fromClick: true)
    }

    private func showStatusMenu() {
        guard let menu = statusMenu, let button = statusItem?.button else { return }
        menu.popUp(positioning: nil, at: NSPoint(x: button.bounds.minX, y: button.bounds.minY), in: button)
    }

    /// Zoom belongs to the window, not the menu-bar menu: a View menu in the app's (hidden) main menu, so ⌘+, ⌘− and
    /// ⌘0 work while Ask Capy, the window or the side panel is in front.
    private func installViewMenu() {
        guard NSApp.mainMenu == nil else { return }
        let main = NSMenu()
        let appItem = NSMenuItem()
        appItem.submenu = NSMenu(title: "Capy Space")
        main.addItem(appItem)
        let view = addSubmenu(main, "View")
        add(view, "Zoom in", #selector(zoomIn), key: "+")
        add(view, "Zoom out", #selector(zoomOut), key: "-")
        add(view, "Actual size", #selector(resetZoom), key: "0")
        NSApp.mainMenu = main
    }

    /// The local service's state for the menu bar: the supervisor's status, and "ready" only once the page loaded.
    private var menuBarService: MenuBarService {
        let pageReady = overlay?.isReady == true
        switch supervisor?.status {
        case .running?: return pageReady ? .ready : .starting
        case .external?: return pageReady ? .external : .starting
        case .starting?, nil: return pageReady ? .ready : .starting
        case .waitingForKeychain?: return .waitingForKeychain
        case .migratingIndexes?: return .migratingIndexes
        case .portInUse?: return .portInUse
        case .crashed?: return .crashed
        case .notInstalled?: return .notInstalled
        case .stopped?: return .stopped
        }
    }

    /// The menu's first line and Restart item, and the icon's dimming, from the service's state.
    private func refreshServiceState() {
        let service = menuBarService
        statusLineItem?.title = service.statusLine(shortcut: hotkeyTaken ? nil : hotkeySpec.description)
        restartItem?.isHidden = !service.canRestart
        menuBarIcon?.serviceChanged(service.iconState)
        statusPopover?.iconChanged()
    }

    /// The popover banner's button.
    private func fixMenuBarProblem(_ fix: MenuBarBanner.Fix) {
        switch fix {
        case .restartService: restartService()
        case .openRecordingSettings: openPrivacySettings()
        case .openShortcutSettings: overlay?.show(view: "prefs")
        case .openReleases:
            if let releases = URL(string: "https://github.com/bschmidy10/capy-space/releases") { NSWorkspace.shared.open(releases) }
        case .resumeHistory: setHistoryPaused(false) { _ in }
        case .none: break
        }
    }

    /// A status reply (the popover's, the menu's or the service coming up): the icon and the Pause item follow it.
    private func statusSeen(_ status: CapyStatus) {
        historyNeedsPermission = status.needsRecordingPermission
        updatePauseState(status.paused)
        if status.recording != (menuBarIcon?.model.notes ?? false) {
            if status.recording { menuBarIcon?.notesStarted() } else { menuBarIcon?.notesEnded() }
        }
    }

    @objc private func windowModePicked(_ sender: NSMenuItem) {
        guard let overlay, let mode = WindowMode.allCases.first(where: { $0.title == sender.representedObject as? String })
        else { return }
        switch mode {
        case .window:
            if !overlay.workspace { overlay.toggleWorkspace() } else { overlay.show(view: "home") }
        case .sidePanel:
            if !overlay.isSidePanel { overlay.toggleSidePanel() } else { overlay.show(view: "home") }
        case .overlay:
            if overlay.isSidePanel { overlay.toggleSidePanel() }
            if overlay.workspace { overlay.toggleWorkspace() }
            if !overlay.isShown { overlay.show(view: "home") }
        }
    }

    @discardableResult
    private func add(_ menu: NSMenu, _ title: String, _ action: Selector, key: String = "") -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.target = self
        menu.addItem(item)
        return item
    }

    private func addSubmenu(_ menu: NSMenu, _ title: String) -> NSMenu {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        let submenu = NSMenu(title: title)
        submenu.autoenablesItems = false
        item.submenu = submenu
        menu.addItem(item)
        return submenu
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
        companion?.refresh()
        pauseItem?.isEnabled = up
        if !hotkeyTaken && !(models?.isRunning ?? false), up || supervisor?.status == .starting {
            stateItem?.title = up ? "Ready (\(hotkeySpec))" : "Waiting for the Capy Space service…"
        }
        refreshServiceState()
        // Once per start of the service: badge the icon if history is paused or notes are already being taken.
        defer { serviceWasUp = up }
        if up && !serviceWasUp { widgetFeed?.refresh() }
        // The service may have just written shortcut settings (it keeps an upgraded install's old defaults on):
        // register what config.json says now.
        if up && !serviceWasUp { registerShortcuts() }
        if up && !serviceWasUp, let until = openAskCapyUntil {
            openAskCapyUntil = nil
            // Through the main queue, so it waits for an open alert (the model download offer) to be answered.
            if Date() < until { DispatchQueue.main.async { [weak self] in self?.showFirstAskCapy() } }
        }
        if up && !serviceWasUp {
            client?.call("/api/native/status") { [weak self] reply in
                guard let self, let status = CapyStatus(reply) else { return }
                self.statusSeen(status)
            }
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
        guard !hotkeyTaken else { refreshServiceState(); return }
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
        case .migratingIndexes:
            stateItem?.title = "Encrypting saved search indexes…"
        case .running, .external, .stopped:
            break
        }
        serviceItem?.title = status == .external ? "Service started outside the app (./myrecall.sh)" : "Restart the Capy Space service"
        serviceItem?.isEnabled = status != .external
        refreshServiceState()
    }

    private func refreshModelsItem() {
        modelsItem?.isHidden = models.map { !$0.canInstall || !$0.modelsMissing || $0.isRunning } ?? true
        imageModelsItem?.isHidden = !(models?.canInstall ?? false)
    }

    func menuWillOpen(_ menu: NSMenu) {
        guard menu === statusMenu else { return }
        rebuildAllToolsMenu()
        hubTools?.refresh()  // a change rebuilds the Tools list again (tools.onChange)
        if allToolsTiles.contains(where: { $0.id == "keep-awake" }) { keepAwakeMenu?.refresh() }
        refreshCommandTapShortcut()
        refreshModelsItem()
        refreshServiceState()
        let mode = WindowMode.current(workspace: overlay?.workspace == true, sidePanel: overlay?.isSidePanel == true)
        for item in windowModeMenu?.items ?? [] {
            item.state = item.representedObject as? String == mode.title ? .on : .off
        }
        loginItem?.state = SMAppService.mainApp.status == .enabled ? .on : .off
        betaItem?.state = UpdateChannel.current() == .beta ? .on : .off
        #if canImport(Sparkle)
        updatesItem?.isEnabled = updater?.updater.canCheckForUpdates ?? true
        betaItem?.isEnabled = updater != nil && UpdateFeedDelegate.betaFeed != nil
        #else
        betaItem?.isEnabled = false
        #endif
        pauseItem?.isEnabled = false
        client?.call("/api/native/status") { [weak self] reply in
            guard let self, let status = CapyStatus(reply) else { return }
            self.statusSeen(status)
            self.pauseItem?.isEnabled = status.captureAvailable || status.needsRecordingPermission || !status.paused
        }
    }

    @objc private func openHome() { showCapy() }

    /// The menu's Tools submenu: the hub's tiles, in the same order and with the same names. Keep awake and Window
    /// layouts open their own submenus; a tool switched off in Settings › Toolbox isn't listed.
    private func rebuildAllToolsMenu() {
        guard let menu = allToolsMenu, let tools = hubTools else { return }
        menu.removeAllItems()
        allToolsTiles = tools.menuTiles
        for (index, tile) in allToolsTiles.enumerated() {
            let image = NSImage(systemSymbolName: tile.symbol, accessibilityDescription: nil)
            if tile.id == "keep-awake", let keepAwake = keepAwakeMenu?.item {
                keepAwake.title = tile.name
                keepAwake.image = image
                keepAwake.toolTip = tile.summary
                menu.addItem(keepAwake)
                continue
            }
            let item = NSMenuItem(title: tile.name, action: #selector(allToolsPicked(_:)), keyEquivalent: "")
            item.target = self
            item.tag = index
            item.toolTip = tile.shortcut.isEmpty ? tile.summary : tile.summary + " (" + tile.shortcut + ")"
            item.image = image
            if tile.id == "snap", let snapper = windowSnapper, snapper.settings.enabled {
                item.action = nil
                item.submenu = snapper.makeMenu()
            }
            menu.addItem(item)
            if tile.id == "screenshot", let screenshots {
                let history = NSMenuItem(title: "Recent Screenshots", action: nil, keyEquivalent: "")
                history.submenu = screenshots.historyMenu()
                menu.addItem(history)
            }
        }
        menu.addItem(.separator())
        add(menu, "Customize tools…", #selector(openToolSettings))
    }

    @objc private func allToolsPicked(_ sender: NSMenuItem) {
        guard allToolsTiles.indices.contains(sender.tag) else { return }
        runHubTile(allToolsTiles[sender.tag])
    }

    @objc private func openToolSettings() { overlay?.show(view: "tools") }

    /// Runs a tile from the menu-bar hub or the Tools menu: Capy's own features directly, a Toolbox tool the way its
    /// shortcut would (natively when the app handles it, else its hub page, else through the server).
    private func runHubTile(_ tile: HubTile) {
        switch tile.action {
        case .clickToDo: openClickToDo()
        case .captions: captions?.toggle()
        case .meetings: overlay?.show(view: "meetings")
        case .history: overlay?.show(view: "timeline")
        case .tool(let id):
            if !ToolboxHub.shared.hasHandler(id), !tile.page.isEmpty {
                overlay?.show(view: tile.page)
            } else {
                ToolboxHub.shared.open(id)
            }
        }
    }

    /// A tile on the overlay's Ask Capy page, run the way the menu-bar hub runs it (runHubTile). Tools that act on
    /// the screen (Screenshot, Scrolling screenshot, Drop shelf…) wait for the overlay to get out of the way first;
    /// Click to Do hides it itself. Tiles with a hub page never come here: the page opens them in place.
    private func runToolFromOverlay(_ id: String) {
        let action: HubTile.Action = id == "clicktodo" ? .clickToDo : id == "captions" ? .captions : .tool(id)
        let tile = HubTile(id: id, title: id, symbol: "", action: action, order: 0)
        guard case .tool = action else { runHubTile(tile); return }
        overlay?.hide(restoreFocus: true)
        // Let the previous app take focus before a capture starts.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { [weak self] in self?.runHubTile(tile) }
    }

    @objc private func toggleMinibar() {
        statusPopover?.close()
        minibar?.toggle()
    }

    // MARK: Global shortcuts

    /// Registers every global shortcut from config.json, replacing any registered before, and returns the config
    /// keys whose shortcut another app already holds. Runs at launch and when Settings saves new shortcuts.
    @discardableResult
    private func registerShortcuts() -> [String] {
        let config = try? Data(contentsOf: paths.config)
        var failed: [String] = []
        // Dropping a GlobalHotKey unregisters it, so a shortcut can move to keys another of Capy's used to hold.
        hotKey = nil
        clipboardHotKey = nil
        minibarHotKey = nil
        captionsHotKey = nil
        clickToDoHotKey = nil
        screenshotHotKey = nil
        scrollshotHotKey = nil

        hotkeySpec = HotkeySpec.fromConfig(data: config)
        hotKey = GlobalHotKey(hotkeySpec) { [weak self] in
            MainActor.assumeIsolated {
                if self?.testing("Main shortcut") == true { return }
                // With Active Overlay on, the Capy shortcut opens its panel about the window under the pointer, unless
                // the hub is up and focused: then it closes the hub, as it does without Active Overlay.
                let hubFocused = self?.overlay?.isInFront ?? false
                if let companion = self?.companion,
                   OverlayToggle.shortcutOpensCompanion(companionEnabled: companion.isEnabled, hubOnScreenAndFocused: hubFocused) {
                    companion.togglePanel()
                } else {
                    self?.overlay?.toggle()
                }
            }
        }
        hotkeyTaken = hotKey == nil
        if let open = openItem {
            if !hotkeyTaken, hotkeySpec.modifiers != 0, !(hotkeySpec.key.hasPrefix("f") && hotkeySpec.key.count > 1) {
                open.keyEquivalent = hotkeySpec.key == "space" ? " " : hotkeySpec.key
                open.keyEquivalentModifierMask = modifierMask(hotkeySpec)
            } else {
                open.keyEquivalent = ""
            }
        }
        if hotkeyTaken {
            failed.append("mac_hotkey")
            overlay?.log("hotkey \(hotkeySpec) unavailable (another app may use it)")
            stateItem?.title = "Shortcut \(hotkeySpec) is taken: change it in Settings"
        }

        if let spec = HotkeySpec.clipboardFromConfig(data: config) {
            clipboardHotKey = GlobalHotKey(spec) { [weak self] in
                MainActor.assumeIsolated { self?.toggleClipboard() }
            }
            if clipboardHotKey == nil { failed.append("mac_clipboard_hotkey"); overlay?.log("clipboard hotkey \(spec) unavailable") }
        }

        minibarSpec = nil
        if let spec = HotkeySpec.minibarFromConfig(data: config) {
            minibarHotKey = GlobalHotKey(spec) { [weak self] in
                MainActor.assumeIsolated { self?.toggleMinibar() }
            }
            if minibarHotKey == nil { failed.append("mac_minibar_hotkey"); overlay?.log("mini bar hotkey \(spec) unavailable") } else { minibarSpec = spec }
        }
        refreshMinibarItem()

        captionsSpec = HotkeySpec.captionsFromConfig(data: config)
        clickToDoSpec = HotkeySpec.clickToDoFromConfig(data: config)
        if let spec = HotkeySpec.captionsFromConfig(data: config) {
            captionsHotKey = GlobalHotKey(spec) { [weak self] in
                MainActor.assumeIsolated { self?.captions?.toggle() }
            }
            if captionsHotKey == nil { failed.append("mac_captions_hotkey"); overlay?.log("captions hotkey \(spec) unavailable") }
        }

        if let spec = HotkeySpec.clickToDoFromConfig(data: config) {
            clickToDoHotKey = GlobalHotKey(spec) { [weak self] in
                MainActor.assumeIsolated { self?.openClickToDo() }
            }
            if clickToDoHotKey == nil { failed.append("mac_clicktodo_hotkey"); overlay?.log("Click to Do hotkey \(spec) unavailable") }
            clickToDoItem?.isHidden = false
            if let item = clickToDoItem {
                item.keyEquivalent = spec.key.count == 1 ? spec.key : ""
                item.keyEquivalentModifierMask = modifierMask(spec)
            }
        } else {
            clickToDoItem?.isHidden = true
        }

        // Settings › Toolbox: every switched-on tool's shortcuts (ToolboxHub.swift).
        let toolbox = ToolboxHub.shared
        toolbox.client = client
        toolbox.log = { [weak self] line in self?.overlay?.log(line) }
        toolbox.openPage = { [weak self] page in self?.overlay?.toggle(view: page) }
        toolbox.handle("clipboard.next") { [weak self] in self?.pasteNextFromStackKey() }
        // The hub's and launcher's Screenshot tiles capture straight away, with no trip through the server.
        toolbox.handle("screenshot") { [weak self] in self?.takeScreenshot() }
        toolbox.handle("scrollshot") { [weak self] in self?.takeScrollingScreenshot() }
        // Shottr's other keys: the whole screen, copy text from an area, and the last shot.
        toolbox.handle("screenshot.full") { [weak self] in self?.statusPopover?.close(); self?.screenshots?.captureFullScreen() }
        toolbox.handle("screenshot.text") { [weak self] in self?.statusPopover?.close(); self?.screenshots?.capture(readText: true) }
        toolbox.handle("screenshot.last") { [weak self] in self?.screenshots?.showLast() }
        failed += toolbox.register(root: paths.root)
        dropShelf?.enabled = !ToolboxBindings.isSwitchedOff("dropshelf", config: try? Data(contentsOf: paths.config))
        for (key, spec, item) in [("mac_screenshot_hotkey", HotkeySpec.screenshotFromConfig(data: config), screenshotItem),
                                  ("mac_scrollshot_hotkey", HotkeySpec.scrollshotFromConfig(data: config), scrollshotItem)] {
            let scrolling = key == "mac_scrollshot_hotkey"
            item?.isHidden = !HotkeySpec.screenshotsOn(config)
            item?.keyEquivalent = ""
            guard let spec else { continue }
            let hotKey = GlobalHotKey(spec) { [weak self] in
                MainActor.assumeIsolated { scrolling ? self?.takeScrollingScreenshot() : self?.takeScreenshot() }
            }
            if scrolling { scrollshotHotKey = hotKey } else { screenshotHotKey = hotKey }
            if hotKey == nil { failed.append(key); overlay?.log("screenshot hotkey \(spec) unavailable") }
            if let item, spec.key.count == 1 {
                item.keyEquivalent = spec.key
                item.keyEquivalentModifierMask = modifierMask(spec)
            }
        }
        // Window snapping: its shortcuts are the Toolbox's ("snap.<id>"); this applies its other settings.
        windowSnapper?.apply(config: config)
        windowSwitcher?.apply(config: config)
        windowLayoutsItem?.isHidden = windowSnapper?.settings.enabled != true
        return failed
    }

    /// The clipboard shortcut: the native clipboard list under the menu-bar icon (type to filter, ⌘1–⌘9 paste),
    /// which opens without loading the web page. Without a menu-bar icon, the Clipboard page instead.
    private func toggleClipboard() {
        if let button = statusItem?.button, let popover = statusPopover {
            popover.toggle(from: button, mode: .clipboard)
        } else {
            overlay?.toggle(view: "clipboard")
        }
    }

    /// Paste next (Settings › Toolbox › Clipboard): copy the next clip queued in the paste stack and paste it into the
    /// app in front. Capy stays in the background, so focus never moves. The Paste Next action shares this
    /// (ToolboxIntents.swift).
    private func pasteNextFromStackKey() {
        guard let client else { return }
        Task {
            do { _ = try await pasteNextFromStack(client: client) } catch { NSSound.beep() }
        }
    }

    // MARK: Window snapping

    private func setUpWindowSnapper(overlay: OverlayController, client: HubClient) {
        let snapper = WindowSnapper(dataFolder: paths.root.appendingPathComponent("data"))
        snapper.log = { [weak overlay] message in overlay?.log(message) }
        snapper.onNeedsPermission = { [weak self] in self?.windowSnappingNeedsPermission() }
        snapper.notify = { [weak self] message in self?.postActivity(message, view: "prefs") }
        snapper.setAutoRestore = { [weak client] on in
            client?.call("/api/windows/layouts", body: ["action": "options", "window_layouts_autorestore": on]) { _ in }
        }
        snapper.attach(to: ToolboxHub.shared)
        snapper.apply(config: try? Data(contentsOf: paths.config))
        overlay.onWindowLayouts = { [weak snapper] command, reply in
            guard let snapper else { return }
            snapper.handle(command, reply: reply)
        }
        snapper.onLayoutsChanged = { [weak overlay, weak snapper] in
            guard let overlay, let snapper else { return }
            overlay.deliver(snapper.report())
        }
        windowSnapper = snapper

        // The window switcher (⌥Tab) snaps the window it has chosen through the same snapper.
        let switcher = WindowSwitcher()
        switcher.snapper = snapper
        switcher.log = { [weak overlay] message in overlay?.log(message) }
        switcher.onNeedsPermission = { [weak self] in self?.windowSnappingNeedsPermission(feature: "The window switcher") }
        switcher.attach(to: ToolboxHub.shared)
        switcher.apply(config: try? Data(contentsOf: paths.config))
        windowSwitcher = switcher
    }

    private func windowSnappingNeedsPermission(feature: String = "Window snapping") {
        let alert = NSAlert()
        alert.messageText = "\(feature) needs Accessibility"
        alert.informativeText = "To move and bring forward other apps’ windows, allow Capy Space under System Settings → Privacy & Security → Accessibility. You can turn \(feature.lowercased()) off in Capy’s Settings › Toolbox instead."
        alert.addButton(withTitle: "Open Settings")
        alert.addButton(withTitle: "Not Now")
        NSApp.activate(ignoringOtherApps: true)
        if alert.runModal() == .alertFirstButtonReturn,
           let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
            NSWorkspace.shared.open(url)
        }
    }

    /// Shows the mini bar's shortcut beside its menu item once the shortcut is registered.
    private func refreshMinibarItem() {
        guard let item = minibarItem else { return }
        guard let spec = minibarSpec, spec.modifiers != 0, !(spec.key.hasPrefix("f") && spec.key.count > 1) else {
            item.keyEquivalent = ""
            return
        }
        item.keyEquivalent = spec.key == "space" ? " " : spec.key
        item.keyEquivalentModifierMask = modifierMask(spec)
    }

    @objc private func checkForUpdates(_ sender: Any?) {
        overlay?.hide(restoreFocus: false)
        NSApp.activate(ignoringOtherApps: true)
        #if canImport(Sparkle)
        if let updater {
            updater.checkForUpdates(sender)
            return
        }
        #endif
        let alert = NSAlert()
        alert.messageText = "Built-in updates require a signed release"
        alert.informativeText = "Install Capy Space from an official release in Applications to receive future updates."
        alert.addButton(withTitle: "View Releases")
        alert.addButton(withTitle: "Close")
        if alert.runModal() == .alertFirstButtonReturn,
           let releases = URL(string: "https://github.com/bschmidy10/capy-space/releases") {
            NSWorkspace.shared.open(releases)
        }
    }
    @objc private func openPrefs() { overlay?.show(view: "prefs") }

    // Double-tap ⌘ and hold ⌘ are opt-in: both need Input Monitoring, so a new install doesn't ask for it at once.
    // Turn them on in the menu (Keyboard shortcuts).
    private var commandTapEnabled: Bool {
        UserDefaults.standard.object(forKey: Self.commandTapPreference) as? Bool ?? false
    }

    private var voiceModeEnabled: Bool {
        UserDefaults.standard.object(forKey: Self.voiceModePreference) as? Bool ?? false
    }

    /// Double-tap ⌘ and hold ⌘ used to be on unless turned off. Someone upgrading keeps them as they were, once: an
    /// install that has run before (it has a config.json, or has seen the permissions checkup) and never chose gets
    /// them switched on explicitly. A new install starts with both off.
    private func keepCommandGesturesOnUpgrade() {
        let defaults = UserDefaults.standard
        let marker = "CommandGesturesOptIn"
        guard !defaults.bool(forKey: marker) else { return }
        defaults.set(true, forKey: marker)
        let existingInstall = defaults.object(forKey: Self.checkupShownPreference) != nil
            || FileManager.default.fileExists(atPath: paths.config.path)
        guard existingInstall else { return }
        for key in [Self.commandTapPreference, Self.voiceModePreference] where defaults.object(forKey: key) == nil {
            defaults.set(true, forKey: key)
        }
    }

    /// One listen-only event tap serves double-tap ⌘ and hold ⌘; it exists only while either is on and permitted.
    @discardableResult
    private func refreshCommandTapShortcut() -> CommandTapState {
        let doubleTap = commandTapEnabled
        let voice = voiceModeEnabled
        let enabled = doubleTap || voice
        let permitted = enabled && GlobalCommandTap.isPermitted
        if !permitted {
            commandTapShortcut = nil
        } else if commandTapShortcut?.isActive != true {
            commandTapShortcut = GlobalCommandTap()
        }
        if let tap = commandTapShortcut {
            if doubleTap {
                tap.onDoubleTap = { [weak self] in
                    if self?.testing("Double ⌘") != true { self?.overlay?.toggle() }
                }
            } else {
                tap.onDoubleTap = nil
            }
            if voice {
                tap.onHold = { [weak self] event in self?.voiceHold(event) }
            } else {
                tap.onHold = nil
            }
        }
        if !voice || commandTapShortcut == nil { voiceMode?.cancel() }
        commandTapItem?.state = doubleTap ? .on : .off
        voiceModeItem?.state = voice ? .on : .off
        commandTapPermissionItem?.isHidden = !enabled || permitted
        if !enabled { return .off }
        if !permitted { return .needsPermission }
        return commandTapShortcut?.isActive == true ? .ready : .unavailable
    }

    @objc private func toggleCommandTapShortcut() {
        UserDefaults.standard.set(!commandTapEnabled, forKey: Self.commandTapPreference)
        refreshCommandTapShortcut()
    }

    private func voiceHold(_ event: CommandHoldGesture.Output) {
        if shortcutTest != nil {
            if event == .began { _ = testing("Hold ⌘") }
            return
        }
        switch event {
        case .began: voiceMode?.begin()
        case .ended: voiceMode?.finish()
        case .cancelled: voiceMode?.cancel()
        case .none, .armed: break
        }
    }

    @objc private func toggleVoiceMode() {
        UserDefaults.standard.set(!voiceModeEnabled, forKey: Self.voiceModePreference)
        refreshCommandTapShortcut()
    }

    /// Running apps that take Capy's main shortcut by default (ChatGPT, Raycast and Alfred use ⌥Space).
    private func shortcutConflicts() -> [String] {
        hotkeySpec.conflictingApps(running: NSWorkspace.shared.runningApplications.compactMap(\.bundleIdentifier))
    }

    /// Capy's global shortcuts that are on, with what each does, for the clash check.
    private func activeShortcuts() -> [(spec: HotkeySpec, name: String)] {
        let config = try? Data(contentsOf: paths.config)
        var list: [(spec: HotkeySpec, name: String)] = [(hotkeySpec, "Open Capy Space")]
        if let spec = minibarSpec { list.append((spec, "Quick Ask")) }
        if let spec = HotkeySpec.clipboardFromConfig(data: config) { list.append((spec, "Clipboard")) }
        if let spec = HotkeySpec.captionsFromConfig(data: config) { list.append((spec, "Live captions")) }
        if let spec = HotkeySpec.clickToDoFromConfig(data: config) { list.append((spec, "Click to Do")) }
        if let spec = HotkeySpec.screenshotFromConfig(data: config) { list.append((spec, "Screenshot")) }
        if let spec = HotkeySpec.scrollshotFromConfig(data: config) { list.append((spec, "Scrolling screenshot")) }
        return list
    }

    /// macOS's own shortcuts (input sources, Spotlight) and VoiceOver's ⌃⌥ that Capy's shortcuts collide with.
    private func systemShortcutClashes() -> [String] {
        let symbolic = UserDefaults(suiteName: "com.apple.symbolichotkeys")?.dictionary(forKey: "AppleSymbolicHotKeys")
        return SystemShortcuts.clashes(activeShortcuts(), symbolicHotKeys: symbolic,
                                       voiceOver: NSWorkspace.shared.isVoiceOverEnabled)
    }

    @objc private func checkShortcuts() {
        overlay?.hide(restoreFocus: false)
        NSApp.activate()
        let command = refreshCommandTapShortcut()
        let primary = hotKey == nil ? "Unavailable" : "Ready"
        let alert = NSAlert()
        alert.messageText = "Capy Space keyboard shortcuts"
        let clickSpec = HotkeySpec.clickToDoFromConfig(data: try? Data(contentsOf: paths.config))
        let click = clickSpec.map { "\n\($0) Click to Do — " + (clickToDoHotKey == nil ? "Unavailable" : "Ready") } ?? ""
        let ask = minibarSpec.map { "\n\($0) — Quick Ask" } ?? ""
        let clashes = shortcutConflicts()
        let clash = clashes.isEmpty ? "" : "\n\n\(clashes.joined(separator: " and ")) also use\(clashes.count == 1 ? "s" : "") "
            + "\(hotkeySpec) by default. If \(hotkeySpec) opens \(clashes.count == 1 ? "it" : "them") instead of Capy, "
            + "change the shortcut there, or choose another for Capy in Settings › Appearance & shortcuts."
        let system = systemShortcutClashes()
        let systemNote = system.isEmpty ? "" : "\n\n" + system.joined(separator: "\n")
            + "\nChange the Capy shortcut in Settings › Appearance & shortcuts, or the macOS one in System Settings › Keyboard › "
            + "Keyboard Shortcuts."
        let doubleTap = commandTapEnabled ? command.rawValue : CommandTapState.off.rawValue
        let hold = voiceModeEnabled ? command.rawValue : CommandTapState.off.rawValue
        alert.informativeText = "\(hotkeySpec) — \(primary)\(ask)\nDouble-tap ⌘ — \(doubleTap)\nHold ⌘ to talk — \(hold)"
            + click + clash + systemNote
        alert.addButton(withTitle: "Done")
        if command == .needsPermission {
            alert.addButton(withTitle: "Open Input Monitoring")
        }
        let feedback = NSTextField(wrappingLabelWithString:
            "Try any ready shortcut now. Capy will show it here without opening the overlay or using the microphone.")
        feedback.frame = NSRect(x: 0, y: 0, width: 320, height: 55)
        feedback.setAccessibilityLabel("Detected shortcuts")
        alert.accessoryView = feedback
        testedShortcuts.removeAll()
        shortcutTest = feedback
        let choice = alert.runModal()
        shortcutTest = nil
        testedShortcuts.removeAll()
        if choice == .alertSecondButtonReturn { requestCommandTapPermission() }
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

    // MARK: Live menu-bar icon

    private func setUpMenuBarIcon(overlay: OverlayController, client: HubClient, clickToDo: ClickToDo) {
        let icon = MenuBarIcon()
        icon.askOnScreen = { [weak overlay] in overlay?.isOnScreen ?? false }
        icon.checkRecording = { [weak client] done in
            guard let client else { return done(false) }
            client.call("/api/meetings/status") { status in
                // No answer (the service is restarting): assume still recording, the next check decides.
                done(status.map { $0["recording"] as? Bool == true } ?? true)
            }
        }
        overlay.onAnswer = { [weak icon] event in
            switch event {
            case .started: icon?.answerStarted()
            case .finished(let text): icon?.answerFinished(text: text)
            case .ended: icon?.answerEnded()
            }
        }
        overlay.onVisibilityChange = { [weak icon] in icon?.askVisibilityChanged() }
        // In window mode Ask Capy can fall behind other apps without closing.
        for name in [NSApplication.didResignActiveNotification, NSApplication.didBecomeActiveNotification] {
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak icon] _ in
                MainActor.assumeIsolated { icon?.askVisibilityChanged() }
            }
        }
        clickToDo.onReading = { [weak icon] reading in icon?.clickToDoReading(reading) }
        menuBarIcon = icon
    }

    @objc private func togglePause() {
        if paused && historyNeedsPermission {
            openPrivacySettings()
            return
        }
        setHistoryPaused(!paused) { error in
            guard let error else { return }
            let alert = NSAlert()
            alert.messageText = "Couldn’t change screen history"
            alert.informativeText = error
            alert.runModal()
        }
    }

    private func setHistoryPaused(_ pause: Bool, completion: @escaping (String?) -> Void) {
        guard let client else { completion("The Capy Space service is unavailable."); return }
        client.call(pause ? "/api/pause" : "/api/resume", body: [:], includeErrors: true) { [weak self] reply in
            let updated = reply?["paused"] as? Bool
            if let updated { self?.updatePauseState(updated) }
            completion(updated == pause ? nil : (reply?["error"] as? String ?? "The service didn’t confirm the change."))
        }
    }

    private func updatePauseState(_ paused: Bool) {
        self.paused = paused
        menuBarIcon?.history(paused: paused, needsPermission: historyNeedsPermission)
        if paused && historyNeedsPermission {
            pauseItem?.title = "Screen Recording access needed…"
        } else {
            pauseItem?.title = paused ? "Resume screen history" : "Pause screen history"
        }
        pauseItem?.image = NSImage(systemSymbolName: paused ? "play.circle" : "pause.circle", accessibilityDescription: nil)
    }

    @objc private func quit() { NSApp.terminate(nil) }

    @objc private func restartService() { supervisor?.restart() }

    @objc private func downloadModels() { models?.offer() }
    @objc private func downloadImageModels() { models?.offerMedia() }
    @objc private func toggleWorkspace() { overlay?.toggleWorkspace() }
    @objc private func toggleSidePanel() { overlay?.toggleSidePanel() }

    /// Click to Do over the screen with the pointer; the Capy Space panel steps aside first so it isn't in the way.
    @objc private func openClickToDo() {
        guard let clickToDo else { return }
        if clickToDo.isShown { clickToDo.close(); return }
        // Only the full-screen overlay is in the way. The window and the docked side panel stay (Click to Do's
        // capture leaves Capy's own windows out).
        if overlay?.isShown == true, overlay?.presentation == .overlay {
            overlay?.hide(restoreFocus: true)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in self?.clickToDo?.open() }
        } else {
            clickToDo.open()
        }
    }

    /// Capy Screenshot over the screen with the pointer. Capy Space's own windows are never in the shot.
    @objc private func takeScreenshot() {
        statusPopover?.close()
        screenshots?.capture()
    }

    @objc private func takeScrollingScreenshot() {
        statusPopover?.close()
        screenshots?.capture(scrolling: true)
    }

    private func clickToDoNeedsPermission(feature: String = "Click to Do") {
        let alert = NSAlert()
        alert.messageText = "\(feature) needs Screen Recording"
        alert.informativeText = "Allow Capy Space under System Settings → Privacy & Security → Screen & System Audio Recording, then try again."
        alert.addButton(withTitle: "Open Settings")
        alert.addButton(withTitle: "Cancel")
        NSApp.activate(ignoringOtherApps: true)
        if alert.runModal() == .alertFirstButtonReturn { openPrivacySettings() }
    }
    @objc private func zoomIn() { overlay?.changeZoom(by: 1) }
    @objc private func zoomOut() { overlay?.changeZoom(by: -1) }
    @objc private func resetZoom() { overlay?.resetZoom() }

    @objc private func openPrivacySettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture") {
            NSWorkspace.shared.open(url)
        }
    }

    // MARK: Permissions, problem reports, removal and beta updates

    @objc private func openPermissionsCheckup() { showPermissionsCheckup(firstRun: false) }

    private func showPermissionsCheckup(firstRun: Bool) {
        overlay?.hide(restoreFocus: false)
        statusPopover?.close()
        if permissions == nil {
            let checkup = PermissionsCheckup()
            checkup.restartService = { [weak self] in self?.supervisor?.restart() }
            checkup.onFirstRunClosed = { [weak self] restart in self?.openFirstAskCapy(restart: restart) }
            permissions = checkup
        }
        UserDefaults.standard.set(true, forKey: Self.checkupShownPreference)
        permissions?.show(firstRun: firstRun)
    }

    /// The end of first launch: Ask Capy opens by itself, once, so a new user doesn't have to find the menu-bar icon.
    /// `restart`: a permission was just allowed that the service only sees after a restart.
    private func openFirstAskCapy(restart: Bool) {
        guard !terminating else { return }
        if restart, let supervisor, supervisor.status != .external {
            openAskCapyUntil = Date().addingTimeInterval(60)
            supervisor.restart()
        } else if overlay?.isReady == true && supervisor?.token != nil {  // no token: the service is restarting
            showFirstAskCapy()
        } else {
            openAskCapyUntil = Date().addingTimeInterval(60)
        }
    }

    private func showFirstAskCapy() {
        guard !terminating, let overlay else { return }
        UserDefaults.standard.set(false, forKey: Self.firstAskPendingPreference)
        overlay.show(view: "home")
    }

    /// First launch: show the checkup once, after the model download offer has had its turn. After that it opens
    /// only from the menu or Settings.
    private func offerPermissionsCheckupOnce() {
        guard !UserDefaults.standard.bool(forKey: Self.checkupShownPreference) else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in
            guard let self, !self.terminating, !UserDefaults.standard.bool(forKey: Self.checkupShownPreference) else { return }
            UserDefaults.standard.set(true, forKey: Self.firstAskPendingPreference)
            self.showPermissionsCheckup(firstRun: true)
        }
    }

    @objc private func reportProblem() {
        overlay?.hide(restoreFocus: false)
        statusPopover?.close()
        if problemReport == nil {
            let report = ProblemReport(paths: paths)
            report.log = { [weak self] text in self?.overlay?.log(text) }
            report.details = { [weak self] in
                guard let self else { return [] }
                var lines = ["Service: \(self.supervisor.map { String(describing: $0.status) } ?? "not started")",
                             "Update channel: \(UpdateChannel.current().rawValue)",
                             "Open at login: \(SMAppService.mainApp.status == .enabled ? "on" : "off")",
                             "Screen history: \(self.paused ? "paused" : "on")",
                             "Main shortcut: \(self.hotkeySpec)\(self.hotkeyTaken ? " (taken by another app)" : "")"]
                let permissions = MacPermission.allCases.filter { $0 != .automation && $0 != .notifications }
                lines += permissions.map { "Permission \($0.title): \(Self.quickPermissionState($0))" }
                return lines
            }
            problemReport = report
        }
        problemReport?.run()
    }

    /// Synchronous permission states for the report (Automation and Notifications need async checks and are left out).
    private static func quickPermissionState(_ permission: MacPermission) -> String {
        switch permission {
        case .screenRecording: return CGPreflightScreenCaptureAccess() ? "allowed" : "off"
        case .accessibility: return AXIsProcessTrusted() ? "allowed" : "off"
        case .inputMonitoring: return CGPreflightListenEventAccess() ? "allowed" : "off"
        case .microphone: return AVCaptureDevice.authorizationStatus(for: .audio) == .authorized ? "allowed" : "off"
        case .speechRecognition: return SFSpeechRecognizer.authorizationStatus() == .authorized ? "allowed" : "off"
        case .automation, .notifications: return "not checked"
        }
    }

    @objc private func removeCapy() {
        overlay?.hide(restoreFocus: false)
        statusPopover?.close()
        if removal == nil {
            let removal = RemoveCapy(paths: paths)
            removal.log = { [weak self] text in self?.overlay?.log(text) }
            removal.closeWindows = { [weak self] in
                guard let self else { return }
                self.terminating = true  // nothing restarts the service or reopens a panel from here on
                self.commandTapShortcut = nil
                self.snippets?.stop()
                self.voiceMode?.cancel()
                self.captions?.hide()
                self.callPrompt?.close()
                self.clickToDo?.close()
                self.minibar?.hide()
                self.companion?.dismiss()
                self.models?.cancel()
                self.control?.stop()
            }
            removal.stopService = { [weak self] done in
                guard let supervisor = self?.supervisor else { done(); return }
                supervisor.stop { done() }
            }
            self.removal = removal
        }
        removal?.run()
    }

    @objc private func toggleBetaUpdates() {
        let joining = UpdateChannel.current() != .beta
        let alert = NSAlert()
        if joining {
            alert.messageText = "Get beta updates?"
            alert.informativeText = "Capy Space will offer test builds before they’re released to everyone. Betas can have "
                + "bugs: use Help › Troubleshooting › Report a problem if something breaks. You’ll still get every regular release."
            alert.addButton(withTitle: "Get Beta Updates")
        } else {
            alert.messageText = "Stop getting beta updates?"
            alert.informativeText = "You’ll keep this build until the next regular release is newer, then get regular "
                + "releases only."
            alert.addButton(withTitle: "Stop Beta Updates")
        }
        alert.addButton(withTitle: "Cancel")
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        UpdateChannel.set(joining ? .beta : .stable)
        betaItem?.state = joining ? .on : .off
        #if canImport(Sparkle)
        updater?.updater.resetUpdateCycleAfterShortDelay()
        if joining { checkForUpdates(nil) }
        #endif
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
