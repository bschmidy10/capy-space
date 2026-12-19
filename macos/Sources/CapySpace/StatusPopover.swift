import AppKit
import ApplicationServices
import CapyCore
import Symbols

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

/// The menu-bar hub: what a click on Capy's menu-bar icon opens. From the top: a banner only when something is
/// wrong (with the button that fixes it), "Reply ready" when an answer is waiting, the one field (Quick Ask or search
/// the clipboard), a grid of every switched-on tool (Settings › Toolbox plus Click to Do, Live captions, Meeting notes
/// and Image Creator), the clipboard history, screen history's switch, and Open Capy Space. The build number and
/// updates live in the right-click menu (Help).
///
/// It is built to stay out of the way: it opens with the keyboard in the field (type to filter the clipboard, ↓ to
/// choose a clip, Return to ask, ⌘1–⌘9 paste), every tile acts on the first click, and Escape or a click elsewhere
/// hands focus back to the app you were in. The clipboard shortcut opens the same popover on the clipboard alone
/// (`Mode.clipboard`): its own search field, the list and its hint, and Open Clipboard, with no status polling.
@MainActor
final class StatusPopover: NSObject, NSPopoverDelegate {
    enum Mode { case hub, clipboard }

    /// Secondary text that stays readable on glass over a dark or busy desktop (secondaryLabelColor is too faint there).
    static var quietText: NSColor { hubQuietText }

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
    private let banner = HubBanner()
    private var replyRow: HubRowButton!
    private let askField = HubAskField()
    private let notice = NSTextField(wrappingLabelWithString: "")
    private let toolsGrid = NSStackView()
    /// Capy in the header, its mood badge and the mood's word beside the brand name (see CapyMood).
    private let moodIcon = NSImageView()
    private let moodBadge = NSImageView()
    private let moodCaption = NSTextField(labelWithString: "")
    private var shownMood: CapyMood?
    private var toolsHeader: NSStackView?
    /// Shown in the full hub only (hidden for the clipboard shortcut).
    private var hubOnly: [NSView] = []
    private var tileButtons: [HubTileButton] = []
    private let keepAwake: KeepAwakeMenu
    private var keepAwakeState: [String: Any]?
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
    /// The status-bar button the popover hangs from: highlighted while the popover is open, as system extras are.
    private weak var anchor: NSStatusBarButton?
    /// When the popover last closed: a click on the icon closes a transient popover on mouse-down, and its mouse-up
    /// must not open it again.
    private var closedAt = Date.distantPast
    /// macOS's Accessibility prompt is shown once per launch; after that the note explains it.
    private static var askedForAccessibility = false

    var open: ((String) -> Void)?
    var openImageJob: ((String) -> Void)?
    var showMenu: (() -> Void)?
    var openRecordingSettings: (() -> Void)?
    var changeHistory: ((Bool, @escaping (String?) -> Void) -> Void)?
    /// Runs a tile's tool (AppDelegate), after the popover has closed.
    var runTile: ((HubTile) -> Void)?
    /// Opens Quick Ask (the mini bar) with the field's text typed in.
    var quickAsk: ((String) -> Void)?
    /// How Quick Ask's shortcut reads ("⌃⌥Space"), or nil when it has none.
    var askShortcut: (() -> String?)?
    /// Window snapping's layouts menu, shown from its tile (nil when snapping is off).
    var windowMenu: (() -> NSMenu?)?
    /// Whether a core tile's feature is on screen right now (Live captions), so its tile shows as on.
    var isShowing: ((HubTile) -> Bool)?
    /// The local service's state, for the banner.
    var service: (() -> MenuBarService)?
    /// Capy's own shortcut when another app holds it, for the banner.
    var shortcutTaken: (() -> String?)?
    /// The banner's button: restart the service, open a Settings page, or the release page.
    var fixProblem: ((MenuBarBanner.Fix) -> Void)?
    /// A reply that finished while Ask Capy was closed (the icon's accent dot), or nil.
    var readyReply: (() -> String?)?
    /// "Reply ready — Open" was clicked: clear the dot and open Ask Capy.
    var openReply: (() -> Void)?
    /// Capy's mood (thinking, listening, offline, asleep), from the menu-bar icon's model.
    var mood: (() -> CapyMood)?
    /// Every status reply, so the menu-bar icon follows changes the popover sees.
    var onStatus: ((CapyStatus) -> Void)?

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
        keepAwake = KeepAwakeMenu(client: client) {}
        super.init()
        keepAwake.item.submenu = nil  // here its choices are the tile's right-click menu, not a submenu
        keepAwake.openRules = { [weak self] in self?.keepAwakeRules() }
        keepAwake.onChange = { [weak self] reply in
            guard let self else { return }
            if let error = reply?["error"] as? String, !error.isEmpty { self.notice.stringValue = error }
            if reply?["active"] != nil { self.keepAwakeState = reply }
            self.renderTileStates()
            self.renderNotice()
        }
        clipboard.onResize = { [weak self] in self?.resize() }
        clipboard.open = { [weak self] view in
            guard let self else { return }
            self.handedOff = true
            self.close()
            self.open?(view)
        }
        clipboard.onPicked = { [weak self] choice in self?.picked(choice) }
        clipboard.onCancel = { [weak self] in self?.close() }
        clipboard.onQueryChange = { [weak self] in self?.queryChanged() }
        historySwitch.controlSize = .small
        historySwitch.target = self
        historySwitch.action = #selector(toggleHistory)
        historySwitch.setAccessibilityLabel("Screen history")
        replyRow = HubRowButton(title: "Capy’s reply is ready", symbol: "text.bubble", style: .plain, target: self,
                                action: #selector(openReadyReply))
        replyRow.iconTint = .controlAccentColor
        replyRow.trailingNote = "Open"
        banner.onFix = { [weak self] fix in self?.fix(fix) }
        toolsGrid.orientation = .vertical
        toolsGrid.alignment = .leading
        toolsGrid.spacing = CapyDesign.Space.sm
        toolsGrid.setAccessibilityLabel("Tools")
        tools.onChange = { [weak self] in
            guard let self, self.isShown else { return }
            self.renderTiles()
            self.render()
        }
        popover.behavior = .transient
        popover.delegate = self
        popover.contentViewController = controller
        history.font = .systemFont(ofSize: CapyDesign.TextSize.label, weight: .medium)
        historySubtitle.font = .monospacedDigitSystemFont(ofSize: 11, weight: .regular)
        historySubtitle.textColor = Self.quietText
        historySubtitle.lineBreakMode = .byTruncatingTail
        historySubtitle.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        for label in [historyDetail, notice] {
            label.font = .systemFont(ofSize: CapyDesign.TextSize.footnote)
            label.textColor = Self.quietText
        }
        historyDetail.preferredMaxLayoutWidth = 314
        notice.preferredMaxLayoutWidth = 314
        render()
    }

    /// Opens (or closes) the popover under the icon: the whole hub, or the clipboard alone for its shortcut.
    /// `fromClick`: the icon was clicked, so a popover that the same click just closed stays closed.
    func toggle(from button: NSStatusBarButton, mode: Mode = .hub, fromClick: Bool = false) {
        if isShown { close(); return }
        if fromClick, Date().timeIntervalSince(closedAt) < 0.3 { return }
        self.mode = mode
        let front = NSWorkspace.shared.frontmostApplication
        previousApp = front?.processIdentifier == ProcessInfo.processInfo.processIdentifier ? nil : front
        handedOff = false
        anchor = button
        clipboard.use(field: mode == .hub ? askField.textField : nil)
        // Return asks Quick Ask only from the hub's field; the clipboard alone copies the best match.
        if mode == .hub {
            clipboard.onAsk = { [weak self] text in self?.ask(text) }
        } else {
            clipboard.onAsk = nil
        }
        rebuildContent()
        notice.stringValue = ""
        render()
        clipboard.maxListHeight = mode == .hub ? 196 : 344
        clipboard.reset()
        popover.animates = !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        // Typing goes straight into the field, so Capy Space takes the keyboard while the popover is open.
        NSApp.activate()
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        DispatchQueue.main.async { [weak self, weak button] in
            MainActor.assumeIsolated { if self?.isShown == true { button?.highlight(true) } }
        }
        let window = popover.contentViewController?.view.window
        window?.sharingType = .none
        window?.makeKey()
        window?.makeFirstResponder(clipboard.field)
        if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            let handled = MainActor.assumeIsolated { () -> Bool in
                guard let self, self.isShown, event.window === self.popover.contentViewController?.view.window else { return false }
                return self.handleKey(event)
            }
            return handled ? nil : event
        }
        if mode == .hub {
            tools.refresh()
            if tileButtons.contains(where: { $0.tile.id == "keep-awake" }) { keepAwake.refresh() }
        }
        refresh()
        let timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        timer.tolerance = 0.4
        self.timer = timer
    }

    func close() { popover.close() }

    func popoverDidClose(_ notification: Notification) {
        closedAt = Date()
        anchor?.highlight(false)
        timer?.invalidate()
        timer = nil
        generation += 1
        refreshing = false
        status = nil
        keepAwakeState = nil
        if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
        keyMonitor = nil
        clipboard.clear()
        askField.textField.stringValue = ""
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

    /// The icon's state changed while the popover is open (a reply became ready, or was read).
    func iconChanged() {
        guard isShown else { return }
        render()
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

    // MARK: The field and the clipboard

    /// Return with typed text and no clip chosen: Quick Ask takes it from here (apps, files, math, tools or a question).
    private func ask(_ text: String) {
        handedOff = true
        close()
        quickAsk?(text)
    }

    /// While you type, the tools step aside so the clipboard matches sit right under the field.
    private func queryChanged() {
        guard mode == .hub else { return }
        let typing = !clipboard.query.isEmpty
        toolsHeader?.isHidden = typing
        toolsGrid.isHidden = typing
        resize()
    }

    private func picked(_ choice: ClipboardMenu.Pick) {
        guard choice.paste else {
            handedOff = false
            close()
            return
        }
        guard let target = previousApp, !target.isTerminated else {
            // Opened while Capy Space itself was in front: there is no app to paste into, so say so.
            clipboard.show(note: "Copied. There’s no other app to paste into: click where you want it, then press ⌘V.")
            return
        }
        guard AXIsProcessTrusted() else {
            // Pasting types ⌘V into the other app, which macOS allows only with Accessibility access. Ask macOS once
            // per launch (its prompt takes focus and closes this popover); after that, the note says what to do.
            if !Self.askedForAccessibility {
                Self.askedForAccessibility = true
                let prompt = ["AXTrustedCheckOptionPrompt": true] as CFDictionary
                _ = AXIsProcessTrustedWithOptions(prompt)
            }
            clipboard.show(note: "Copied. To paste automatically too, allow Capy Space under Privacy & Security › Accessibility in System Settings.")
            return
        }
        handedOff = true
        close()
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
                if tile.id == "keep-awake" {
                    button.menu = keepAwake.submenu
                    button.isToggle = true
                    button.setAccessibilityHelp(tile.summary + " Open its menu for a time limit.")
                }
                if tile.action == .captions { button.isToggle = true }
                if tile.action == .meetings { button.activeColor = .systemRed }
                return button
            }
            tileButtons += buttons
            let line = NSStackView(views: buttons)
            line.orientation = .horizontal
            line.spacing = CapyDesign.Space.sm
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
                let writing = status?.meetingJobs ?? 0
                button.isActive = live
                button.setCaption(live ? "Notes · live" : writing > 0 ? "Writing notes…" : nil)
            case .captions:
                button.isActive = isShowing?(tile) ?? false
            case .images:
                button.isActive = (status?.imageJobs ?? 0) > 0
                button.setCaption(status?.imageFailed == true ? "Job failed" : (status?.imageJobs ?? 0) > 0 ? "Creating…" : nil)
            case .tool("keep-awake"):
                let caption = MenuBarHub.keepAwakeStatus(keepAwakeState)
                button.isActive = caption != nil
                button.setCaption(caption.map { $0 == "On" ? "Awake" : $0 })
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
            keepAwake.toggle()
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

    @objc private func openClipboardPage() { handedOff = true; close(); open?("clipboard") }
    @objc private func openToolSettings() { handedOff = true; close(); open?("tools") }
    @objc private func openSettings() { handedOff = true; close(); open?("prefs") }
    @objc private func openReadyReply() { handedOff = true; close(); openReply?() }

    private func keepAwakeRules() { handedOff = true; close(); open?("keepawake") }

    /// The banner's button. Resuming history stays in the popover; everything else leaves it.
    private func fix(_ fix: MenuBarBanner.Fix) {
        switch fix {
        case .none:
            return
        case .resumeHistory:
            if status?.paused == true { toggleHistory() }
            return
        case .openRecordingSettings:
            handedOff = true
            close()
            openRecordingSettings?()
        default:
            handedOff = true
            close()
            fixProblem?(fix)
        }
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
        // Rebuilding re-parents the field: keep the caret where it was if you were typing.
        let window = popover.contentViewController?.view.window
        let wasTyping = isShown && window?.firstResponder === clipboard.field.currentEditor()
        usesSolidBackground = NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency
        let icon = moodIcon
        icon.image = NSApp.applicationIconImage ?? NSImage()
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.setAccessibilityElement(false)
        icon.translatesAutoresizingMaskIntoConstraints = false
        moodBadge.imageScaling = .scaleProportionallyUpOrDown
        moodBadge.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 9, weight: .bold)
        moodBadge.setAccessibilityElement(false)
        moodBadge.translatesAutoresizingMaskIntoConstraints = false
        if moodBadge.superview !== icon { icon.addSubview(moodBadge) }
        moodCaption.font = .systemFont(ofSize: CapyDesign.TextSize.footnote, weight: .medium)
        moodCaption.textColor = Self.quietText
        shownMood = nil
        let settings = hubIconButton("gearshape", label: "Settings (⌘,)", target: self, action: #selector(openSettings))
        let more = hubIconButton("ellipsis.circle", label: "More Capy Space commands", target: self, action: #selector(openMenu))
        let header = NSStackView(views: [icon, hubBrandLabel(), moodCaption, NSView(), settings, more])
        header.distribution = .fill
        header.spacing = CapyDesign.Space.sm
        header.setCustomSpacing(2, after: settings)

        askField.shortcut = askShortcut?() ?? ""
        let toolsHeader = sectionHeader("Tools", link: "Customize…", action: #selector(openToolSettings))
        self.toolsHeader = toolsHeader
        renderTiles()
        let clipboardHeader = sectionHeader("Clipboard", link: "Open Clipboard", action: #selector(openClipboardPage))

        let historyText = NSStackView(views: [history, historySubtitle])
        historyText.orientation = .vertical
        historyText.alignment = .leading
        historyText.spacing = 1
        let historyRow = NSStackView(views: [historyText, NSView(), historySwitch])
        historyRow.spacing = CapyDesign.Space.md
        historyRow.distribution = .fill
        historyRow.alignment = .centerY
        let statusDivider = divider()
        let openButton = makeButton("Open Capy Space", #selector(openCapy))
        openButton.controlSize = .small
        let footer = NSStackView(views: [NSView(), openButton])
        footer.distribution = .fill
        footer.alignment = .centerY
        hubOnly = [header, banner, replyRow, askField, toolsHeader, toolsGrid, statusDivider, historyRow, historyDetail,
                   notice, footer]

        let content = NSStackView(views: [header, banner, replyRow, askField, toolsHeader, toolsGrid, clipboardHeader,
                                          clipboard, statusDivider, historyRow, historyDetail, notice, footer])
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = CapyDesign.Space.md
        content.setCustomSpacing(12, after: header)
        content.setCustomSpacing(10, after: banner)
        content.setCustomSpacing(10, after: replyRow)
        content.setCustomSpacing(14, after: askField)
        content.setCustomSpacing(6, after: toolsHeader)
        content.setCustomSpacing(12, after: toolsGrid)
        content.setCustomSpacing(6, after: clipboardHeader)
        content.setCustomSpacing(10, after: clipboard)
        content.setCustomSpacing(10, after: statusDivider)
        content.setCustomSpacing(4, after: historyRow)
        content.edgeInsets = NSEdgeInsets(top: CapyDesign.Space.lg, left: CapyDesign.Space.inset, bottom: CapyDesign.Space.lg, right: CapyDesign.Space.inset)
        for view in hubOnly { view.isHidden = mode != .hub }

        let container = NSView()
        let surface: NSView
        #if compiler(>=6.2)
        if #available(macOS 26.0, *), !usesSolidBackground {
            let glass = NSGlassEffectView()
            glass.cornerRadius = CapyDesign.Radius.large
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
            icon.widthAnchor.constraint(equalToConstant: 20),
            icon.heightAnchor.constraint(equalToConstant: 20),
            moodBadge.widthAnchor.constraint(equalToConstant: 11),
            moodBadge.heightAnchor.constraint(equalToConstant: 11),
            moodBadge.trailingAnchor.constraint(equalTo: icon.trailingAnchor, constant: 3),
            moodBadge.bottomAnchor.constraint(equalTo: icon.bottomAnchor, constant: 3),
        ]
        let fullWidth: [NSView] = [header, banner, replyRow, askField, toolsHeader, clipboardHeader, historyRow,
                                   historyDetail, clipboard, statusDivider, notice, footer]
        for view in fullWidth {
            constraints.append(view.widthAnchor.constraint(equalTo: content.widthAnchor, constant: -28))
        }
        NSLayoutConstraint.activate(constraints)
        controller.view = container
        contentStack = content
        queryChanged()
        resize()
        if wasTyping {
            let field = clipboard.field
            field.window?.makeFirstResponder(field)
            field.currentEditor()?.selectedRange = NSRange(location: (field.stringValue as NSString).length, length: 0)
        }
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
        // The clipboard alone needs nothing else.
        guard mode == .hub else { return }
        refreshing = true
        let request = generation
        client.call("/api/native/status") { [weak self] reply in
            guard let self, self.isShown, request == self.generation else { return }
            self.refreshing = false
            if let fresh = CapyStatus(reply) {
                self.status = fresh
                self.onStatus?(fresh)
            } else if self.service?() != .ready && self.service?() != .external {
                // Keep the last answer while the service is up but busy (the history database can be slow to
                // answer); forget it once the service is really gone.
                self.status = nil
            }
            self.render()
        }
        if tileButtons.contains(where: { $0.tile.id == "keep-awake" }) { keepAwake.refresh() }
    }

    private func renderNotice() {
        notice.isHidden = notice.stringValue.isEmpty || mode != .hub
        resize()
    }

    private func render() {
        let value = status
        let needsPermission = value?.needsRecordingPermission == true
        let serviceState = service?() ?? .ready
        if value == nil {
            history.stringValue = "Screen history"
            historySubtitle.stringValue = serviceState.iconState == .up ? "Checking…" : "Waiting for Capy Space…"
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
        // The banner explains missing access; the detail line covers the other states.
        historyDetail.stringValue = needsPermission ? "" : value?.historyDetail ?? ""
        historyDetail.isHidden = historyDetail.stringValue.isEmpty || mode != .hub

        let problem = MenuBarBanner.current(service: serviceState, historyPaused: value?.paused,
                                            needsPermission: needsPermission, shortcutTaken: shortcutTaken?())
        banner.show(mode == .hub ? problem : nil) { [weak self] button in self?.style(button) }
        if let preview = readyReply?(), mode == .hub {
            // The reply's words only here (the popover is kept out of screen shares), never in a tooltip.
            replyRow.isHidden = false
            replyRow.text = preview.isEmpty ? "Capy’s reply is ready" : "Reply ready: " + preview
            replyRow.setAccessibilityLabel(preview.isEmpty ? "Capy’s reply is ready. Open it."
                                           : "Capy’s reply is ready: \(preview). Open it.")
        } else {
            replyRow.isHidden = true
        }
        renderMood()
        renderTileStates()
        renderNotice()
    }

    /// Capy's pose in the header: dimmed while offline or asleep, a badge for the mood and its word beside the name.
    /// The badge pulses for thinking and listening unless Reduce Motion is on; nothing else moves.
    private func renderMood() {
        let current = mode == .hub ? (mood?() ?? .idle) : .idle
        guard current != shownMood else { return }
        shownMood = current
        moodIcon.alphaValue = current.iconAlpha
        moodBadge.removeAllSymbolEffects()
        moodBadge.image = current.symbol.flatMap { NSImage(systemSymbolName: $0, accessibilityDescription: nil) }
        moodBadge.contentTintColor = current == .offline ? .secondaryLabelColor
            : current == .asleep ? .systemIndigo : .controlAccentColor
        moodBadge.isHidden = moodBadge.image == nil
        moodCaption.stringValue = current.caption ?? ""
        moodCaption.isHidden = current.caption == nil
        moodIcon.toolTip = current.summary
        if current.pulses && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            moodBadge.addSymbolEffect(.pulse, options: .repeating)
        }
        moodCaption.setAccessibilityLabel(current.summary)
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
    private func openImages() {
        let job = status?.imageJob
        handedOff = true
        close()
        if let job { openImageJob?(job) } else { open?("create") }
    }
    @objc private func openMenu() { handedOff = true; close(); showMenu?() }
}

private extension String {
    /// "paused" → "Paused".
    var capitalizedFirst: String { prefix(1).uppercased() + dropFirst() }
}
