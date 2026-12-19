import AppKit
import ApplicationServices
import CapyCore

struct CapyStatus {
    let paused: Bool
    let captureAvailable: Bool
    let captureState: String
    let lastSaved: Date?
    let recording: Bool
    let meetingJobs: Int
    let imageJobs: Int
    let imageJob: String?
    let imageFailed: Bool

    init?(_ reply: [String: Any]?) {
        guard let reply, let paused = reply["paused"] as? Bool else { return nil }
        let available = reply["capture_available"] as? Bool ?? false
        self.paused = paused
        captureAvailable = available
        captureState = reply["capture_state"] as? String ?? (available ? (paused ? "paused" : "on") : "permission")
        if let timestamp = reply["last_saved"] as? Double, timestamp.isFinite, timestamp > 0 {
            lastSaved = Date(timeIntervalSince1970: timestamp)
        } else {
            lastSaved = nil
        }
        recording = reply["recording"] as? Bool ?? false
        meetingJobs = reply["meeting_jobs"] as? Int ?? 0
        imageJobs = reply["image_jobs"] as? Int ?? 0
        imageJob = reply["image_job"] as? String
        imageFailed = reply["image_failed"] as? Bool ?? false
    }

    var needsRecordingPermission: Bool { captureState == "permission" }

    var historyTitle: String {
        switch captureState {
        case "permission": return "Screen Recording access needed"
        case "viewer", "unavailable", "settings": return "Screen history unavailable"
        case "paused": return "Screen history paused"
        case "low_power": return "Paused for low-power mode"
        case "idle": return "Screen history idle"
        case "retrying": return "Screen history waiting"
        default: return "Screen history on"
        }
    }

    var historyDetail: String {
        switch captureState {
        case "permission":
            return "If Capy Space is already enabled, remove and re-add it from Applications, then reopen it."
        case "settings": return "Restore your Capy Space settings before resuming recording."
        case "idle": return "Recording will resume when you use your Mac."
        case "unchanged": return "No screen changes to save."
        case "waiting": return "Waiting for a capturable window."
        case "retrying": return "A capture failed. Capy Space will retry."
        case "skipped": return "Current window skipped by your privacy settings."
        default: return ""
        }
    }
}

/// The menu-bar hub: what a click on Capy's menu-bar icon opens. From the top: Ask Capy (the launcher), a grid of
/// every switched-on tool (Settings › Toolbox plus Click to Do, Live Captions, meeting notes and screen history),
/// the clipboard history, then screen history's state with Pause, any running meeting or image job, and the app.
///
/// It is built to stay out of the way: it opens with the keyboard in the clipboard search (type to filter, ⌘1–⌘9
/// paste), every tile acts on the first click, and Escape or a click elsewhere hands focus back to the app you were
/// in. The clipboard shortcut opens the same popover on the clipboard alone (`Mode.clipboard`).
@MainActor
final class StatusPopover: NSObject, NSPopoverDelegate {
    enum Mode { case hub, clipboard }

    /// Secondary text that stays readable on glass over a dark or busy desktop (secondaryLabelColor is too faint there).
    static var quietText: NSColor { hubText(0.68) }

    private let client: HubClient
    private let tools: HubToolList
    private let popover = NSPopover()
    private let controller = NSViewController()
    /// Screen history as a switch row: "Screen history" over a status line ("On · saved 3:42 PM"), switch on the right.
    private let history = NSTextField(labelWithString: "Screen history")
    private let historySubtitle = NSTextField(labelWithString: "Checking…")
    private let historySwitch = NSSwitch()
    private let historyDetail = NSTextField(wrappingLabelWithString: "")
    private var contentStack: NSStackView?
    private var meetings: HubRowButton!
    private var images: HubRowButton!
    private let notice = NSTextField(wrappingLabelWithString: "")
    private var recordingSettings: NSButton!
    private var askRow: HubRowButton!
    private let toolsGrid = NSStackView()
    private var hubOnly: [NSView] = []
    private var tileButtons: [HubTileButton] = []
    private var keepAwakeState: [String: Any]?
    private lazy var keepAwakeMenu: NSMenu = makeKeepAwakeMenu()
    private var timer: Timer?
    private var refreshing = false
    private var status: CapyStatus?
    private var changingCapture = false
    private var generation = 0
    private var usesSolidBackground = false
    private let clipboard: ClipboardMenuView
    private(set) var mode = Mode.hub
    /// The app that was in front when the popover opened: focus goes back to it, and ⌥Return pastes into it.
    private var previousApp: NSRunningApplication?
    /// An action moved focus somewhere on purpose (pasting, opening Capy Space), so closing leaves it there.
    private var handedOff = false
    private var keyMonitor: Any?

    var open: ((String) -> Void)?
    var openImageJob: ((String) -> Void)?
    var showMenu: (() -> Void)?
    var checkForUpdates: (() -> Void)?
    var openRecordingSettings: (() -> Void)?
    var changeHistory: ((Bool, @escaping (String?) -> Void) -> Void)?
    /// Runs a tile's tool (AppDelegate), after the popover has closed.
    var runTile: ((HubTile) -> Void)?
    /// Opens Ask Capy, the launcher and ask bar.
    var askCapy: (() -> Void)?
    /// How Ask Capy's shortcut reads ("⌃⌥Space"), or nil when it has none.
    var askShortcut: (() -> String?)?
    /// Window snapping's layouts menu, shown from its tile (nil when snapping is off).
    var windowMenu: (() -> NSMenu?)?
    /// Whether a core tile's feature is on screen right now (Live Captions), so its tile shows as on.
    var isShowing: ((HubTile) -> Bool)?

    var isShown: Bool { popover.isShown }

    /// How the Toolbox's Paste next shortcut reads, for the clipboard list's hint (nil when it is off).
    var pasteNextLabel: (() -> String?)? {
        get { clipboard.pasteNextLabel }
        set { clipboard.pasteNextLabel = newValue }
    }

    init(client: HubClient, tools: HubToolList) {
        self.client = client
        self.tools = tools
        clipboard = ClipboardMenuView(client: client)
        super.init()
        clipboard.onResize = { [weak self] in self?.resize() }
        clipboard.open = { [weak self] view in
            guard let self else { return }
            self.handedOff = true
            self.close()
            self.open?(view)
        }
        clipboard.onPicked = { [weak self] choice in self?.picked(choice) }
        clipboard.onCancel = { [weak self] in self?.close() }
        historySwitch.controlSize = .small
        historySwitch.target = self
        historySwitch.action = #selector(toggleHistory)
        historySwitch.setAccessibilityLabel("Screen history")
        recordingSettings = makeButton("Open System Settings…", #selector(showRecordingSettings))
        recordingSettings.controlSize = .small
        recordingSettings.setAccessibilityLabel("Open Screen Recording Settings")
        meetings = HubRowButton(title: "Meeting notes", symbol: "waveform", style: .plain, target: self,
                                action: #selector(openMeetings))
        images = HubRowButton(title: "Image Creator", symbol: "photo.on.rectangle", style: .plain, target: self,
                              action: #selector(openImages))
        askRow = HubRowButton(title: "Ask Capy or open anything…", symbol: "sparkles", target: self,
                              action: #selector(openAsk))
        askRow.setAccessibilityLabel("Ask Capy")
        askRow.setAccessibilityHelp("Ask a question, open an app or file, do math, or run any Capy tool.")
        toolsGrid.orientation = .vertical
        toolsGrid.alignment = .leading
        toolsGrid.spacing = 6
        toolsGrid.setAccessibilityLabel("Tools")
        tools.onChange = { [weak self] in
            guard let self, self.isShown else { return }
            self.renderTiles()
            self.render()
        }
        popover.behavior = .transient
        popover.delegate = self
        popover.contentViewController = controller
        history.font = .systemFont(ofSize: 13, weight: .medium)
        historySubtitle.font = .monospacedDigitSystemFont(ofSize: 11, weight: .regular)
        historySubtitle.textColor = Self.quietText
        historySubtitle.lineBreakMode = .byTruncatingTail
        historySubtitle.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        for label in [historyDetail, notice] {
            label.font = .systemFont(ofSize: 12)
            label.textColor = Self.quietText
        }
        historyDetail.preferredMaxLayoutWidth = 314
        notice.preferredMaxLayoutWidth = 314
        render()
    }

    /// Opens (or closes) the popover under the icon: the whole hub, or the clipboard alone for its shortcut.
    func toggle(from button: NSStatusBarButton, mode: Mode = .hub) {
        if isShown { close(); return }
        self.mode = mode
        let front = NSWorkspace.shared.frontmostApplication
        previousApp = front?.processIdentifier == ProcessInfo.processInfo.processIdentifier ? nil : front
        handedOff = false
        rebuildContent()
        notice.stringValue = ""
        render()
        clipboard.maxListHeight = mode == .hub ? 196 : 344
        clipboard.reset()
        popover.animates = !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        // Typing goes straight into the clipboard search, so Capy Space takes the keyboard while the popover is open.
        NSApp.activate()
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        let window = popover.contentViewController?.view.window
        window?.sharingType = .none
        window?.makeKey()
        window?.makeFirstResponder(clipboard.searchField)
        if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            let handled = MainActor.assumeIsolated { () -> Bool in
                guard let self, self.isShown, event.window === self.popover.contentViewController?.view.window else { return false }
                return self.handleKey(event)
            }
            return handled ? nil : event
        }
        if mode == .hub { tools.refresh() }
        refresh()
        let timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        timer.tolerance = 0.4
        self.timer = timer
    }

    func close() { popover.close() }

    func popoverDidClose(_ notification: Notification) {
        timer?.invalidate()
        timer = nil
        generation += 1
        refreshing = false
        status = nil
        keepAwakeState = nil
        if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
        keyMonitor = nil
        clipboard.clear()
        render()
        // Closed with Escape or a click on the icon: give the keyboard back to the app that had it. A click into
        // another app already moved focus there, so only do this while Capy Space is still in front.
        let previous = previousApp
        previousApp = nil
        if !handedOff, let previous, !previous.isTerminated {
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    if NSApp.isActive, NSApp.keyWindow == nil { previous.activate(options: []) }
                }
            }
        }
    }

    /// ⌘, opens Settings; everything else goes to the clipboard list (⌘1–⌘9, ⌥P, ⌥S).
    private func handleKey(_ event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags == .command, event.charactersIgnoringModifiers == "," {
            openSettings()
            return true
        }
        return clipboard.handleKeyEquivalent(event)
    }

    // MARK: Clipboard

    private func picked(_ choice: ClipboardMenu.Pick) {
        guard choice.paste else {
            handedOff = false
            close()
            return
        }
        guard AXIsProcessTrusted() else {
            // Pasting types ⌘V into the other app, which macOS allows only with Accessibility access.
            let prompt = ["AXTrustedCheckOptionPrompt": true] as CFDictionary
            _ = AXIsProcessTrustedWithOptions(prompt)
            clipboard.show(note: "Copied. To paste automatically too, allow Capy Space under Privacy & Security › Accessibility in System Settings.")
            return
        }
        let target = previousApp
        handedOff = true
        close()
        guard let target, !target.isTerminated else { return }
        target.activate(options: [])
        Task { @MainActor in
            for _ in 0..<20 where NSWorkspace.shared.frontmostApplication?.processIdentifier != target.processIdentifier {
                try? await Task.sleep(for: .milliseconds(25))
            }
            try? await Task.sleep(for: .milliseconds(50))
            Self.pressCommandV()
        }
    }

    /// ⌘V into whatever app is in front, the way a person would paste (also Paste next from the paste stack).
    static func pressCommandV() {
        let source = CGEventSource(stateID: .combinedSessionState)
        let v: CGKeyCode = 9  // kVK_ANSI_V
        for down in [true, false] {
            let event = CGEvent(keyboardEventSource: source, virtualKey: v, keyDown: down)
            event?.flags = .maskCommand
            event?.post(tap: .cghidEventTap)
        }
    }

    // MARK: Tools

    private func renderTiles() {
        toolsGrid.arrangedSubviews.forEach { $0.removeFromSuperview() }
        tileButtons = []
        for row in MenuBarHub.grid(tools.tiles) {
            let buttons = row.map { tile -> HubTileButton in
                let button = HubTileButton(tile: tile, target: self, action: #selector(tilePressed(_:)))
                if tile.id == "keep-awake" { button.menu = keepAwakeMenu; button.isToggle = true }
                if tile.action == .captions { button.isToggle = true }
                if tile.action == .meetings { button.activeColor = .systemRed }
                return button
            }
            tileButtons += buttons
            let line = NSStackView(views: buttons)
            line.orientation = .horizontal
            line.spacing = 6
            line.alignment = .top
            toolsGrid.addArrangedSubview(line)
        }
        renderTileStates()
    }

    private func renderTileStates() {
        for button in tileButtons {
            let tile = button.tile
            switch tile.action {
            case .meetings:
                let live = status?.recording == true
                button.isActive = live
                button.setCaption(live ? "Notes · live" : nil)
            case .captions:
                button.isActive = isShowing?(tile) ?? false
            case .images:
                button.isActive = (status?.imageJobs ?? 0) > 0
            case .tool("keep-awake"):
                let caption = MenuBarHub.keepAwakeStatus(keepAwakeState)
                button.isActive = caption != nil
                button.toolTip = caption.map { "Keep awake: \($0.lowercased())\nClick to turn off. Right-click for a time limit." }
                    ?? tile.tooltip + "\nClick to keep this Mac awake. Right-click for a time limit."
            default:
                break
            }
        }
    }

    @objc private func tilePressed(_ sender: HubTileButton) {
        let tile = sender.tile
        switch tile.action {
        case .tool("keep-awake"):
            toggleKeepAwake()
            return
        case .images:
            openImages()
            return
        case .tool("snap"):
            if let menu = windowMenu?() {
                menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.isFlipped ? sender.bounds.maxY + 4 : -4), in: sender)
                return
            }
        default:
            break
        }
        handedOff = true
        close()
        // Let the popover leave the screen first, so a screenshot or Click to Do never catches it.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { [weak self] in self?.runTile?(tile) }
    }

    @objc private func openAsk() { handedOff = true; close(); askCapy?() }
    @objc private func openClipboardPage() { handedOff = true; close(); open?("clipboard") }
    @objc private func openToolSettings() { handedOff = true; close(); open?("tools") }
    @objc private func openSettings() { handedOff = true; close(); open?("prefs") }

    // MARK: Keep awake (the tile toggles; right-click picks a time, like the menu's Keep Awake submenu)

    private func makeKeepAwakeMenu() -> NSMenu {
        let menu = NSMenu(title: "Keep Awake")
        menu.autoenablesItems = false
        for time in KeepAwakeMenu.times {
            let item = NSMenuItem(title: time.title, action: #selector(keepAwakeFor(_:)), keyEquivalent: "")
            item.target = self
            item.tag = time.minutes
            menu.addItem(item)
        }
        let off = NSMenuItem(title: "Turn Off", action: #selector(keepAwakeOff), keyEquivalent: "")
        off.target = self
        menu.addItem(off)
        menu.addItem(.separator())
        let rules = NSMenuItem(title: "Rules…", action: #selector(keepAwakeRules), keyEquivalent: "")
        rules.target = self
        menu.addItem(rules)
        return menu
    }

    private var keepsScreenOn: Bool { UserDefaults.standard.object(forKey: "KeepAwakeScreenOn") as? Bool ?? true }

    private func toggleKeepAwake() {
        if keepAwakeState?["manual"] is [String: Any] { keepAwakeOff() } else { startKeepAwake(minutes: 0) }
    }

    private func startKeepAwake(minutes: Int) {
        let duration: Any = minutes == 0 ? NSNull() as Any : minutes as Any
        let body: [String: Any] = ["minutes": duration, "display": keepsScreenOn]
        client.call("/api/keepawake/start", body: body, includeErrors: true) { [weak self] reply in self?.keepAwakeChanged(reply) }
    }

    @objc private func keepAwakeFor(_ sender: NSMenuItem) { startKeepAwake(minutes: sender.tag) }

    @objc private func keepAwakeOff() {
        client.call("/api/keepawake/stop", body: [:], includeErrors: true) { [weak self] reply in self?.keepAwakeChanged(reply) }
    }

    @objc private func keepAwakeRules() { handedOff = true; close(); open?("keepawake") }

    private func keepAwakeChanged(_ reply: [String: Any]?) {
        if let error = reply?["error"] as? String, !error.isEmpty {
            notice.stringValue = error
        } else if reply == nil {
            notice.stringValue = "Keep awake needs the Capy Space service."
        }
        if reply?["active"] != nil { keepAwakeState = reply }
        render()
    }

    // MARK: Layout

    private func makeButton(_ title: String, _ action: Selector) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        style(button)
        button.controlSize = .regular
        return button
    }

    private func style(_ button: NSButton) {
        button.bezelStyle = .rounded
        #if compiler(>=6.2)
        if #available(macOS 26.0, *), !usesSolidBackground { button.bezelStyle = .glass }
        #endif
    }

    /// "Tools ……… Customize…": a section heading with a quiet link on the right.
    private func sectionHeader(_ title: String, link: String, action: Selector) -> NSStackView {
        let button = hubLinkButton(link, target: self, action: action)
        let row = NSStackView(views: [hubSectionLabel(title), NSView(), button])
        row.distribution = .fill
        row.alignment = .firstBaseline
        return row
    }

    private func divider() -> NSBox {
        let box = NSBox()
        box.boxType = .separator
        return box
    }

    private func rebuildContent() {
        usesSolidBackground = NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency
        style(recordingSettings)
        let appIcon: NSImage? = NSApp.applicationIconImage
        let icon = NSImageView(image: appIcon ?? NSImage())
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.setAccessibilityElement(false)
        icon.translatesAutoresizingMaskIntoConstraints = false
        let settings = hubIconButton("gearshape", label: "Settings (⌘,)", target: self, action: #selector(openSettings))
        let more = hubIconButton("ellipsis.circle", label: "More Capy Space commands", target: self, action: #selector(openMenu))
        let header = NSStackView(views: [icon, hubBrandLabel(), NSView(), settings, more])
        header.distribution = .fill
        header.spacing = 6
        header.setCustomSpacing(2, after: settings)

        askRow.shortcut = askShortcut?() ?? ""
        askRow.setAccessibilityLabel("Ask Capy")
        let toolsHeader = sectionHeader("Tools", link: "Customize…", action: #selector(openToolSettings))
        renderTiles()
        hubOnly = [askRow, toolsHeader, toolsGrid]
        let clipboardHeader = sectionHeader("Clipboard", link: "Open Clipboard", action: #selector(openClipboardPage))

        let historyText = NSStackView(views: [history, historySubtitle])
        historyText.orientation = .vertical
        historyText.alignment = .leading
        historyText.spacing = 1
        let historyRow = NSStackView(views: [historyText, NSView(), recordingSettings, historySwitch])
        historyRow.spacing = 8
        historyRow.distribution = .fill
        historyRow.alignment = .centerY
        let statusDivider = divider()
        let build = NSTextField(labelWithString: AppBuild.installed.label)
        build.font = .monospacedDigitSystemFont(ofSize: 11, weight: .regular)
        build.textColor = Self.quietText
        build.isHidden = build.stringValue.isEmpty
        let openButton = makeButton("Open Capy Space", #selector(openCapy))
        openButton.controlSize = .small
        let footer = NSStackView(views: [build, NSView(), hubLinkButton("Check for Updates…", target: self, action: #selector(openUpdater)),
                                         openButton])
        footer.distribution = .fill
        footer.spacing = 10
        footer.alignment = .firstBaseline

        let content = NSStackView(views: [header, askRow, toolsHeader, toolsGrid, clipboardHeader, clipboard, statusDivider,
                                          historyRow, historyDetail, notice, meetings, images, footer])
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 8
        content.setCustomSpacing(12, after: header)
        content.setCustomSpacing(14, after: askRow)
        content.setCustomSpacing(6, after: toolsHeader)
        content.setCustomSpacing(12, after: toolsGrid)
        content.setCustomSpacing(6, after: clipboardHeader)
        content.setCustomSpacing(10, after: clipboard)
        content.setCustomSpacing(10, after: statusDivider)
        content.setCustomSpacing(4, after: historyRow)
        content.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)
        for view in hubOnly { view.isHidden = mode != .hub }

        let container = NSView()
        let surface: NSView
        #if compiler(>=6.2)
        if #available(macOS 26.0, *), !usesSolidBackground {
            let glass = NSGlassEffectView()
            glass.cornerRadius = 18
            glass.contentView = content
            surface = glass
        } else {
            surface = content
        }
        #else
        surface = content
        #endif
        if usesSolidBackground {
            container.wantsLayer = true
            container.layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
        }
        container.addSubview(surface)
        surface.translatesAutoresizingMaskIntoConstraints = false
        var constraints = [
            surface.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 4),
            surface.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -4),
            surface.topAnchor.constraint(equalTo: container.topAnchor, constant: 4),
            surface.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -4),
            content.widthAnchor.constraint(equalToConstant: 342),
            header.widthAnchor.constraint(equalTo: content.widthAnchor, constant: -28),
            icon.widthAnchor.constraint(equalToConstant: 20),
            icon.heightAnchor.constraint(equalToConstant: 20),
        ]
        let fullWidth: [NSView] = [askRow, toolsHeader, clipboardHeader, historyRow, historyDetail, clipboard,
                                   statusDivider, notice, meetings, images, footer]
        for view in fullWidth {
            constraints.append(view.widthAnchor.constraint(equalTo: header.widthAnchor))
        }
        NSLayoutConstraint.activate(constraints)
        controller.view = container
        contentStack = content
        resize()
    }

    private func resize() {
        guard let contentStack else { return }
        let size = NSSize(width: 350, height: ceil(contentStack.fittingSize.height) + 8)
        if size != popover.contentSize { popover.contentSize = size }
    }

    private func refresh() {
        guard isShown, !refreshing, !changingCapture else { return }
        if usesSolidBackground != NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency { rebuildContent() }
        clipboard.reload(quiet: true)
        refreshing = true
        let request = generation
        client.call("/api/native/status") { [weak self] reply in
            guard let self, self.isShown, request == self.generation else { return }
            self.refreshing = false
            self.status = CapyStatus(reply)
            self.render()
        }
        if mode == .hub, tileButtons.contains(where: { $0.tile.id == "keep-awake" }) {
            client.call("/api/keepawake") { [weak self] reply in
                guard let self, self.isShown, request == self.generation, reply?["active"] != nil else { return }
                self.keepAwakeState = reply
                self.renderTileStates()
            }
        }
    }

    private func render() {
        let value = status
        let needsPermission = value?.needsRecordingPermission == true
        if value == nil {
            history.stringValue = "Screen history"
            historySubtitle.stringValue = isShown ? "Waiting for the local service…" : "Checking…"
            historySubtitle.textColor = Self.quietText
        } else if needsPermission {
            history.stringValue = "Screen history"
            historySubtitle.stringValue = "Needs Screen Recording access"
            historySubtitle.textColor = .systemOrange
        } else {
            history.stringValue = "Screen history"
            var line = value?.historyTitle.replacingOccurrences(of: "Screen history ", with: "").capitalizedFirst ?? ""
            if let timestamp = value?.lastSaved, value?.paused != true {
                let format: Date.FormatStyle = Calendar.current.isDateInToday(timestamp)
                    ? .dateTime.hour().minute() : .dateTime.month(.abbreviated).day().hour().minute()
                line += " · saved " + timestamp.formatted(format)
            }
            historySubtitle.stringValue = line
            historySubtitle.textColor = Self.quietText
        }
        historySwitch.state = value?.paused == false ? .on : .off
        historySwitch.isHidden = value == nil || (needsPermission && value?.paused == true)
        historySwitch.isEnabled = !changingCapture && value != nil && (value?.paused == false || value?.captureAvailable == true)
        historySwitch.setAccessibilityValueDescription(historySubtitle.stringValue)
        historyDetail.stringValue = value?.historyDetail ?? ""
        historyDetail.isHidden = historyDetail.stringValue.isEmpty
        recordingSettings.isHidden = !needsPermission
        notice.isHidden = notice.stringValue.isEmpty
        meetings.isHidden = value?.recording != true && (value?.meetingJobs ?? 0) == 0
        images.isHidden = value?.imageFailed != true && (value?.imageJobs ?? 0) == 0
        meetings.iconTint = value?.recording == true ? .systemRed : nil
        if value?.recording == true {
            meetings.text = "Taking meeting notes"
            meetings.trailingNote = "Open"
        } else if let count = value?.meetingJobs, count > 0 {
            meetings.text = count == 1 ? "Writing meeting notes" : "Writing \(count) sets of meeting notes"
            meetings.trailingNote = "Open"
        }
        images.iconTint = value?.imageFailed == true ? .systemOrange : nil
        if value?.imageFailed == true {
            images.text = "An image job failed"
            images.trailingNote = "Review"
        } else if let count = value?.imageJobs, count > 0 {
            images.text = count == 1 ? "Creating an image" : "Creating \(count) images"
            images.trailingNote = "Open"
        }
        renderTileStates()
        resize()
    }

    @objc private func toggleHistory() {
        guard let status, let changeHistory, !changingCapture else { render(); return }
        generation += 1
        refreshing = false
        changingCapture = true
        notice.stringValue = ""
        render()
        changeHistory(!status.paused) { [weak self] error in
            guard let self else { return }
            self.changingCapture = false
            self.notice.stringValue = error ?? ""
            self.render()
            self.refresh()
        }
    }

    @objc private func openCapy() { handedOff = true; close(); open?("home") }
    @objc private func openMeetings() { handedOff = true; close(); open?("meetings") }
    @objc private func openImages() {
        let job = status?.imageJob
        handedOff = true
        close()
        if let job { openImageJob?(job) } else { open?("create") }
    }
    @objc private func openMenu() { handedOff = true; close(); showMenu?() }
    @objc private func openUpdater() { handedOff = true; close(); checkForUpdates?() }
    @objc private func showRecordingSettings() { handedOff = true; close(); openRecordingSettings?() }
}

private extension String {
    /// "paused" → "Paused".
    var capitalizedFirst: String { prefix(1).uppercased() + dropFirst() }
}
