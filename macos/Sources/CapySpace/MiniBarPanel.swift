import AppKit
import ScreenCaptureKit
import CapyCore

/// The mini bar's window: borderless, can take typing without making Capy the active app, and Esc closes it.
final class MiniBarWindow: NSPanel {
    var onCancel: (() -> Void)?
    /// ⌘1 to ⌘9: run that launcher row.
    var onNumber: ((Int) -> Bool)?
    override var canBecomeKey: Bool { true }
    override func cancelOperation(_ sender: Any?) { onCancel?() }
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command,
           let characters = event.charactersIgnoringModifiers, let digit = Int(characters), (1...9).contains(digit),
           onNumber?(digit - 1) == true {
            return true
        }
        return super.performKeyEquivalent(with: event) || editText(event)
    }
}

/// One launcher row: icon, title, a quieter subtitle and its ⌘ number. Clicking runs it.
final class LauncherRowView: NSView {
    var onClick: (() -> Void)?
    private let icon = NSImageView()
    private let title = NSTextField(labelWithString: "")
    private let subtitle = NSTextField(labelWithString: "")
    private let key = NSTextField(labelWithString: "")

    init(item: Launcher.Item, number: Int) {
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 7
        icon.image = Self.image(for: item)
        icon.imageScaling = .scaleProportionallyUpOrDown
        title.stringValue = item.title
        title.font = .systemFont(ofSize: 14)
        title.lineBreakMode = .byTruncatingTail
        subtitle.stringValue = item.subtitle
        subtitle.font = .systemFont(ofSize: 11)
        subtitle.lineBreakMode = .byTruncatingTail
        key.stringValue = "⌘\(number)"
        key.font = .systemFont(ofSize: 11)
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        subtitle.setContentCompressionResistancePriority(NSLayoutConstraint.Priority(rawValue: 249), for: .horizontal)
        key.setContentCompressionResistancePriority(.required, for: .horizontal)
        let row = NSStackView(views: [icon, title, subtitle, NSView(), key])
        row.orientation = .horizontal
        row.spacing = 8
        row.alignment = .centerY
        row.edgeInsets = NSEdgeInsets(top: 4, left: 8, bottom: 4, right: 10)
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: leadingAnchor), row.trailingAnchor.constraint(equalTo: trailingAnchor),
            row.topAnchor.constraint(equalTo: topAnchor), row.bottomAnchor.constraint(equalTo: bottomAnchor),
            icon.widthAnchor.constraint(equalToConstant: 22), icon.heightAnchor.constraint(equalToConstant: 22),
        ])
        setAccessibilityElement(true)
        setAccessibilityRole(.button)
        setAccessibilityLabel(item.subtitle.isEmpty ? item.title : "\(item.title), \(item.subtitle)")
        select(false)
    }

    required init?(coder: NSCoder) { nil }

    func select(_ on: Bool) {
        layer?.backgroundColor = on ? NSColor.selectedContentBackgroundColor.cgColor : NSColor.clear.cgColor
        title.textColor = on ? .alternateSelectedControlTextColor : .labelColor
        subtitle.textColor = on ? .alternateSelectedControlTextColor.withAlphaComponent(0.8) : .secondaryLabelColor
        key.textColor = on ? .alternateSelectedControlTextColor.withAlphaComponent(0.8) : .tertiaryLabelColor
        icon.contentTintColor = on ? .alternateSelectedControlTextColor : .secondaryLabelColor
        setAccessibilitySelected(on)
    }

    override func mouseDown(with event: NSEvent) { onClick?() }
    override func accessibilityPerformPress() -> Bool { onClick?(); return onClick != nil }

    static func image(for item: Launcher.Item) -> NSImage? {
        if case .open(let path) = item.action, item.kind != "shot" { return NSWorkspace.shared.icon(forFile: path) }
        let symbol: String
        switch item.kind {
        case "calc": symbol = "equal.circle"
        case "clip": symbol = "doc.on.clipboard"
        case "snippet": symbol = "text.cursor"
        case "shot": symbol = "camera.viewfinder"
        case "settings": symbol = "gearshape"
        case "ask": symbol = "bubble.left"
        default: symbol = "command"
        }
        return NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
    }
}

/// Quick Ask, the mini bar on the Mac: a launcher and ask box that floats over any app (⌃⌥A by default, `mac_minibar_hotkey`),
/// the counterpart of app/minibar.py's Tk bar on Windows. As you type it lists apps, files, math and unit or currency
/// answers, clipboard history, snippets, screenshots and every Toolbox command (GET /api/launcher, app/launcher.py); ↑↓ pick, Enter runs,
/// ⌘1 to ⌘9 run a row straight away, and the last row is always Ask Capy. Answers stream from the server's /api/quick, follow-ups keep the
/// previous turn, and "Ask about my screen" attaches a picture of the display you were on. The app you were using
/// stays active the whole time, so Esc or a click elsewhere puts you straight back. "Open in Capy Space" continues
/// the question in the full hub.
@MainActor
final class MiniBarPanel: NSObject, NSWindowDelegate, NSTextFieldDelegate {
    private static let askHint = "Find apps, files, clips, snippets and screenshots, or ask Capy · Esc to close"
    private static let launchHint = "↑↓ to choose · Enter to open · ⌘1–9 · Esc to close"
    /// Finder's "Summarize with Capy": the same request as the Windows Explorer menu (app/minibar.py PROMPTS).
    static let summarizePrompt = "Summarize this file in a few bullet points: what it is, the key points, important dates, "
        + "amounts or numbers, and anything I need to do."
    private static let maxOutputHeight: CGFloat = 320
    private static let inset: CGFloat = 14

    private let client: HubClient
    private let panel: MiniBarWindow
    private let glass = NSVisualEffectView()
    private let stack = NSStackView()
    private let icon = NSImageView()
    private let entry = NSTextField()
    private let chip = NSButton(title: "Ask about my screen", target: nil, action: nil)
    private let separator = NSBox()
    private let scroll = NSScrollView()
    private let output = NSTextView()
    private let buttons = NSStackView()
    private let results = NSStackView()
    private let hint = NSTextField(labelWithString: askHint)
    private var stackWidth: NSLayoutConstraint!
    private var outputHeight: NSLayoutConstraint!
    private var top: CGFloat = 0

    /// Puts the question in the hub's inbox and shows the hub (set by the app delegate).
    var openInCapy: ((String) -> Void)?
    /// Opens a hub page (the launcher's Capy rows).
    var openView: ((String) -> Void)?
    /// Runs a Toolbox tool or one of its shortcuts: (tool id, shortcut id or "").
    var runTool: ((String, String) -> Void)?

    /// Puts a snippet in the app you were in (SnippetExpander.insert).
    var insertSnippet: ((String) -> Void)?

    // The launcher's list.
    private var items: [Launcher.Item] = []
    private var rows: [LauncherRowView] = []
    private var selected = 0
    private var searchTask: Task<Void, Never>?
    private var searches = 0
    /// The text the list was made for, and whether Enter is waiting for the list of the final text.
    private var itemsFor: String?
    private var enterPending = false

    private(set) var isShown = false
    /// Counts openings and closings; `generation` also counts questions.
    private var presentation = 0
    private var generation = 0
    private var busy = false
    private var task: Task<Void, Never>?
    private var shot: String?
    /// The screenshot being taken after the chip was turned on.
    private var shotTask: Task<String?, Never>?
    private var useShot = false
    /// The file a Finder Quick Action attached: every question in this opening is about it.
    private var file: String?
    private var previousTurn: Any?
    private var lastQuestion = ""
    private var kind = "chat"
    private var extra: [String: Any] = [:]
    private var raw = ""
    private var actions: [QuickAnswer.Action] = []

    init(client: HubClient) {
        self.client = client
        panel = MiniBarWindow(contentRect: NSRect(x: 0, y: 0, width: 760, height: 64),
                              styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        super.init()

        panel.title = "Quick Ask"
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.animationBehavior = .utilityWindow
        // Answers can quote screen history and files: keep them out of screenshots, sharing and Capy's own history.
        panel.sharingType = .none
        panel.delegate = self
        panel.onCancel = { [weak self] in self?.hide() }
        panel.onNumber = { [weak self] index in
            guard let self, self.launching, index < self.items.count else { return false }
            self.run(index)
            return true
        }

        glass.material = .hudWindow
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.wantsLayer = true
        glass.layer?.cornerRadius = 14
        glass.layer?.masksToBounds = true

        icon.image = NSApp.applicationIconImage
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.wantsLayer = true

        entry.isBordered = false
        entry.drawsBackground = false
        entry.focusRingType = .none
        entry.font = .systemFont(ofSize: 17)
        entry.placeholderString = "Ask Capy"
        entry.cell?.isScrollable = true
        entry.target = self
        entry.action = #selector(entered)
        entry.delegate = self
        entry.setAccessibilityLabel("Ask Capy")

        chip.bezelStyle = .push
        chip.controlSize = .small
        chip.font = .systemFont(ofSize: 11)
        chip.target = self
        chip.action = #selector(toggleShot)
        chip.toolTip = "Attach a picture of this screen to your question"
        chip.setContentHuggingPriority(.required, for: .horizontal)
        chip.setContentCompressionResistancePriority(.required, for: .horizontal)

        let row = NSStackView(views: [icon, entry, chip])
        row.orientation = .horizontal
        row.spacing = 10
        row.alignment = .centerY

        separator.boxType = .separator

        output.isEditable = false
        output.isSelectable = true
        output.drawsBackground = false
        output.textContainerInset = NSSize(width: 2, height: 6)
        output.isVerticallyResizable = true
        output.isHorizontallyResizable = false
        output.autoresizingMask = [.width]
        output.textContainer?.widthTracksTextView = true
        output.minSize = .zero
        output.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)
        output.setAccessibilityLabel("Capy's answer")
        scroll.documentView = output
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true

        buttons.orientation = .horizontal
        buttons.spacing = 6

        hint.font = .systemFont(ofSize: 11)
        hint.textColor = .secondaryLabelColor
        hint.lineBreakMode = .byTruncatingTail

        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 12, left: Self.inset, bottom: 10, right: Self.inset)
        stack.detachesHiddenViews = true
        results.orientation = .vertical
        results.spacing = 1
        results.alignment = .leading
        for view in [row, results, separator, scroll, buttons, hint] { stack.addArrangedSubview(view) }
        stack.translatesAutoresizingMaskIntoConstraints = false
        glass.addSubview(stack)

        let inner = -2 * Self.inset
        stackWidth = stack.widthAnchor.constraint(equalToConstant: 760)
        outputHeight = scroll.heightAnchor.constraint(equalToConstant: 22)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: glass.leadingAnchor),
            stack.topAnchor.constraint(equalTo: glass.topAnchor),
            stackWidth,
            icon.widthAnchor.constraint(equalToConstant: 30),
            icon.heightAnchor.constraint(equalToConstant: 30),
            row.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: inner),
            separator.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: inner),
            results.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: inner),
            scroll.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: inner),
            hint.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: inner),
            outputHeight,
        ])
        panel.contentView = glass
    }

    // MARK: Showing and hiding

    func toggle() {
        if isShown { hide() } else { show() }
    }

    func show() { show(file: nil, ask: nil) }

    /// Opens with `text` already typed (the menu-bar hub's field), showing what the launcher has for it, so Enter
    /// runs the top row or asks.
    func show(typed text: String) {
        show()
        entry.stringValue = text
        entry.currentEditor()?.selectedRange = NSRange(location: (text as NSString).length, length: 0)
        search()
    }

    /// Opens with a file attached (Finder's Quick Actions); `ask` sends that question straight away, and the box
    /// stays free for follow-ups about the same file.
    func show(file: String?, ask: String?) {
        presentation += 1
        generation += 1
        task?.cancel()
        task = nil
        busy = false
        previousTurn = nil
        lastQuestion = ""
        shot = nil
        shotTask?.cancel()
        shotTask = nil
        useShot = false
        self.file = file
        isShown = true
        reset()
        place()
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(entry)
        if let ask { send(preset: ask) } else if file == nil { search() }  // what you open most, before you type
    }

    func hide() {
        guard isShown else { return }
        isShown = false
        presentation += 1
        generation += 1
        task?.cancel()  // closing the connection stops the answer on the server too
        task = nil
        searchTask?.cancel()
        searchTask = nil
        busy = false
        stopBob()
        shot = nil
        shotTask?.cancel()
        shotTask = nil
        panel.orderOut(nil)
    }

    /// A click in another app closes it, unless an answer is still coming (then it waits for you).
    func windowDidResignKey(_ notification: Notification) {
        let shown = presentation
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.isShown, self.presentation == shown, !self.busy, !self.panel.isKeyWindow else { return }
                self.hide()
            }
        }
    }

    /// Top third of the screen with the pointer, centred, like the Windows bar (16% down from the top).
    private func place() {
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main
        let area = screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1280, height: 800)
        let width = min(760, (area.width * 0.62).rounded())
        stackWidth.constant = width
        top = area.maxY - (area.height * 0.16).rounded()
        panel.setFrame(NSRect(x: (area.midX - width / 2).rounded(), y: top - 64, width: width, height: 64), display: false)
        fit()
    }

    /// Grow or shrink downwards from a fixed top edge to fit the answer.
    private func fit() {
        if !scroll.isHidden {
            let width = stackWidth.constant - 2 * Self.inset
            output.setFrameSize(NSSize(width: width, height: output.frame.height))
            if let layout = output.layoutManager, let container = output.textContainer {
                layout.ensureLayout(for: container)
                let used = layout.usedRect(for: container).height + output.textContainerInset.height * 2
                outputHeight.constant = min(Self.maxOutputHeight, max(22, ceil(used)))
            }
        }
        glass.layoutSubtreeIfNeeded()
        let height = ceil(stack.fittingSize.height)
        let frame = NSRect(x: panel.frame.minX, y: top - height, width: stackWidth.constant, height: height)
        if frame != panel.frame { panel.setFrame(frame, display: true) }
    }

    private func reset() {
        entry.stringValue = ""
        itemsFor = nil
        enterPending = false
        setItems([])
        let name = file.map { URL(fileURLWithPath: $0).lastPathComponent }
        entry.placeholderString = name.map { "Ask about \($0)" } ?? "Open an app, do math, or ask Capy"
        entry.setAccessibilityLabel(name.map { "Ask Capy about \($0)" } ?? "Ask Capy")
        hint.stringValue = Self.askHint
        hint.isHidden = false
        separator.isHidden = true
        scroll.isHidden = true
        setOutput("", muted: false)
        clearButtons()
        updateChip()
    }

    // MARK: "Ask about my screen"

    /// A picture of the display with the pointer (the bar itself is never in it), taken only once you turn on "Ask
    /// about my screen": nothing is captured just by opening the bar. Needs Screen Recording already: this never asks.
    private func captureScreen(for shown: Int) -> Task<String?, Never>? {
        guard CGPreflightScreenCaptureAccess() else { return nil }
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main
        guard let number = screen?.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber else { return nil }
        let displayID = CGDirectDisplayID(number.uint32Value)
        return Task { [weak self] in
            guard let content = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true),
                  let display = content.displays.first(where: { $0.displayID == displayID }) else { return nil }
            let me = ProcessInfo.processInfo.processIdentifier
            let filter = SCContentFilter(display: display,
                                         excludingApplications: content.applications.filter { $0.processID == me },
                                         exceptingWindows: [])
            let configuration = SCStreamConfiguration()
            let scale = 1600 / CGFloat(max(display.width, display.height, 1))
            configuration.width = max(1, Int(CGFloat(display.width) * scale))
            configuration.height = max(1, Int(CGFloat(display.height) * scale))
            configuration.showsCursor = false
            guard let image = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration),
                  let jpeg = NSBitmapImageRep(cgImage: image).representation(using: .jpeg, properties: [.compressionFactor: 0.85])
            else { return nil }
            let picture = "data:image/jpeg;base64," + jpeg.base64EncodedString()
            guard let self, self.isShown, self.presentation == shown, !Task.isCancelled else { return nil }
            self.shot = picture
            return picture
        }
    }

    private func updateChip() {
        chip.isHidden = file != nil || (shot == nil && !CGPreflightScreenCaptureAccess())
        chip.title = (useShot ? "✓ " : "") + "Ask about my screen"
        chip.bezelColor = useShot ? .controlAccentColor : nil
        chip.setAccessibilityValue(useShot ? "on" : "off")
    }

    @objc private func toggleShot() {
        guard shot != nil || CGPreflightScreenCaptureAccess() else { return }
        useShot.toggle()
        if useShot, shot == nil, shotTask == nil { shotTask = captureScreen(for: presentation) }
        updateChip()
        panel.makeFirstResponder(entry)
    }

    // MARK: Asking

    @objc private func entered() { enter() }

    // MARK: The launcher

    /// The list shows while no file is attached and no answer is on screen (then typing is a follow-up).
    private var launching: Bool { isShown && file == nil && !busy && scroll.isHidden }

    func controlTextDidChange(_ notification: Notification) {
        guard launching else { return }
        search()
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
        switch selector {
        case #selector(NSResponder.moveDown(_:)): return move(1)
        case #selector(NSResponder.moveUp(_:)): return move(-1)
        case #selector(NSResponder.insertNewline(_:)):
            enter()
            return true
        case #selector(NSResponder.cancelOperation(_:)):
            hide()
            return true
        default: return false
        }
    }

    private func search() {
        searches += 1
        let current = searches
        let query = entry.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        searchTask?.cancel()
        searchTask = Task { [weak self] in
            if !query.isEmpty { try? await Task.sleep(for: .milliseconds(25)) }  // let a burst of keys settle
            guard let self, !Task.isCancelled, current == self.searches else { return }
            let json = await self.client.fetchJSON(Launcher.path(for: query))
            guard !Task.isCancelled, current == self.searches, self.launching else { return }
            let reply = Launcher.parse(json)
                ?? Launcher.Reply(items: query.isEmpty ? [] : [Launcher.Item(id: "ask", kind: "ask", title: "Ask Capy",
                                                                            subtitle: "", action: .ask(query))],
                                  pending: false)
            self.itemsFor = query
            self.setItems(reply.items)
            if self.enterPending {  // Enter came before the list for the final text: run its top row now
                self.enterPending = false
                if !reply.items.isEmpty { self.run(0) }
                return
            }
            if reply.pending {  // exchange rates are on their way
                try? await Task.sleep(for: .milliseconds(700))
                if current == self.searches, self.launching { self.search() }
            }
        }
    }

    private func setItems(_ new: [Launcher.Item]) {
        items = new
        selected = 0
        for view in rows {
            results.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
        rows = new.enumerated().map { index, item in
            let row = LauncherRowView(item: item, number: index + 1)
            row.onClick = { [weak self] in self?.run(index) }
            results.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: results.widthAnchor).isActive = true
            return row
        }
        results.isHidden = rows.isEmpty
        rows.first?.select(true)
        if scroll.isHidden { hint.stringValue = rows.isEmpty ? Self.askHint : Self.launchHint }
        if isShown { fit() }
    }

    private func move(_ step: Int) -> Bool {
        guard launching, !items.isEmpty else { return false }
        rows[selected].select(false)
        selected = Launcher.move(selected, by: step, count: items.count)
        rows[selected].select(true)
        return true
    }

    private func enter() {
        let typed = entry.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard launching else { return send(preset: nil) }
        if typed.isEmpty && items.isEmpty { return }
        if typed != itemsFor {
            enterPending = true  // typing faster than the list: wait for it
            search()
        } else if !items.isEmpty {
            run(selected)
        } else {
            send(preset: nil)
        }
    }

    private func run(_ index: Int) {
        guard launching, items.indices.contains(index) else { return }
        let item = items[index]
        if item.action != .info { client.call("/api/launcher/used", body: ["id": item.id]) }
        switch item.action {
        case .ask(let question):
            let typed = entry.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            send(preset: question == typed ? nil : question)
        case .open(let path):
            hide()
            NSWorkspace.shared.open(URL(fileURLWithPath: path))
        case .openURL(let address):
            hide()
            if let url = URL(string: address) { NSWorkspace.shared.open(url) }
        case .copy(let text):
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            hide()
        case .clip(let id):
            pasteClip(id)
        case .snippet(let trigger):
            hide()
            insertSnippet?(trigger)
        case .hub(let view, let question):
            hide()
            if let question { openInCapy?(question) } else if let view { openView?(view) }
        case .tool(let tool, let command):
            hide()
            runTool?(tool, Launcher.toolShortcut(command))
        case .info:
            break
        }
    }

    /// Puts a clipboard history item back and pastes it into the app you were in. The bar never activates Capy, so
    /// that app is still in front once the bar closes. Pasting types ⌘V, which needs Accessibility access; without
    /// it the item is on the clipboard, ready for you to paste.
    private func pasteClip(_ id: Int) {
        hide()
        client.call("/api/clips/\(id)/copy", body: [:]) { reply in
            guard reply?["ok"] as? Bool == true, AXIsProcessTrusted() else { return }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { Self.pressCommandV() }
        }
    }

    nonisolated private static func pressCommandV() {
        let source = CGEventSource(stateID: .combinedSessionState)
        for down in [true, false] {
            let event = CGEvent(keyboardEventSource: source, virtualKey: 9, keyDown: down)  // kVK_ANSI_V
            event?.flags = .maskCommand
            event?.post(tap: .cghidEventTap)
        }
    }

    private func send(preset: String?) {
        let typed = entry.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let question = String((preset ?? (typed.isEmpty && file != nil ? "Summarize this file." : typed)).prefix(QuickAnswer.maxQuestion))
        guard !question.isEmpty, !busy else { return }
        generation += 1
        let current = generation
        lastQuestion = question
        busy = true
        kind = "chat"
        extra = [:]
        if preset == nil { entry.stringValue = "" }
        searchTask?.cancel()
        searches += 1
        setItems([])
        startBob()
        hint.isHidden = true
        separator.isHidden = false
        scroll.isHidden = false
        clearButtons()
        setOutput("Thinking…", muted: true)
        fit()

        var body: [String: Any] = ["q": question, "events": true]
        if let previousTurn { body["previous_turn"] = previousTurn }
        previousTurn = nil
        if let file {
            body["file"] = file
        } else if useShot, let shot {
            body["image"] = shot
        }
        let pendingShot = file == nil && useShot && shot == nil ? shotTask : nil  // turned on a moment ago: wait for the picture
        let request = body
        task = Task { [weak self] in
            var payload = request
            if let pendingShot, let picture = await pendingShot.value { payload["image"] = picture }
            await self?.stream(payload, generation: current)
        }
    }

    private func stream(_ body: [String: Any], generation current: Int) async {
        var first = true
        do {
            let (response, bytes) = try await client.stream("/api/quick", body: body)
            guard current == generation else { return }
            if response.statusCode == 423 {
                kind = "locked"
                setOutput("Your screen history, files and meeting notes are locked. Unlock with Touch ID to ask about them.",
                          muted: false)
                finish(current)
                return
            }
            guard (200..<300).contains(response.statusCode) else {
                setOutput("Sorry, that failed (\(response.statusCode)).", muted: false)
                finish(current)
                return
            }
            kind = response.value(forHTTPHeaderField: "X-Kind") ?? "chat"
            if let header = response.value(forHTTPHeaderField: "X-Extra"),
               let object = (try? JSONSerialization.jsonObject(with: Data(header.utf8))) as? [String: Any] {
                extra = object
            }
            for try await line in bytes.lines {
                guard current == generation else { return }
                switch QuickAnswer.parse(line: line) {
                case .text(let text)?:
                    append(text, replacing: first)
                    first = false
                case .metadata(let event)?:
                    if let grounding = event["grounding"] as? [String: Any] {
                        previousTurn = grounding["turn"].flatMap { $0 is NSNull ? nil : $0 }
                        extra["grounding"] = grounding
                    }
                    if let work = event["model_work"] { extra["model_work"] = work }
                case nil:
                    break
                }
            }
        } catch {
            guard current == generation else { return }
            setOutput("Couldn’t reach Capy Space: \(error.localizedDescription)", muted: false)
        }
        guard current == generation else { return }
        if first && kind != "locked" && raw == "Thinking…" { setOutput("Capy returned no answer.", muted: false) }
        finish(current)
    }

    private func finish(_ current: Int) {
        guard current == generation else { return }
        busy = false
        stopBob()
        showButtons()
    }

    // MARK: The answer

    private func setOutput(_ text: String, muted: Bool) {
        raw = text
        render(muted: muted)
    }

    private func append(_ text: String, replacing: Bool) {
        raw = replacing ? text : raw + text
        render(muted: false)
        output.scrollToEndOfDocument(nil)
    }

    private func render(muted: Bool) {
        let attributes: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 13),
            .foregroundColor: muted ? NSColor.secondaryLabelColor : NSColor.labelColor,
        ]
        output.textStorage?.setAttributedString(NSAttributedString(string: QuickAnswer.clean(raw), attributes: attributes))
        if isShown && !scroll.isHidden { fit() }
    }

    private func clearButtons() {
        for view in buttons.arrangedSubviews {
            buttons.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
        buttons.isHidden = true
        actions = []
    }

    private func showButtons() {
        clearButtons()
        actions = QuickAnswer.actions(kind: kind, settingsURI: extra["uri"] as? String)
        for (index, action) in actions.enumerated() {
            let title: String
            switch action {
            case .unlock: title = "Unlock with Touch ID"
            case .openSettings: title = "Open Settings"
            case .openInCapy: title = "Open in Capy Space"
            case .copy: title = "Copy answer"
            }
            let button = NSButton(title: title, target: self, action: #selector(actionPressed(_:)))
            button.bezelStyle = .push
            button.controlSize = .regular
            button.tag = index
            if QuickAnswer.isPrimary(action, kind: kind) { button.bezelColor = .controlAccentColor }
            buttons.addArrangedSubview(button)
        }
        buttons.isHidden = actions.isEmpty
        let label = QuickAnswer.modelLabel(extra)
        hint.stringValue = (label.isEmpty ? "" : label + " · ") + "Ask a follow-up, or Esc to close"
        hint.isHidden = false
        fit()
        panel.makeFirstResponder(entry)
    }

    @objc private func actionPressed(_ sender: NSButton) {
        guard actions.indices.contains(sender.tag) else { return }
        switch actions[sender.tag] {
        case .unlock: unlock()
        case .openSettings:
            if let uri = extra["uri"] as? String, QuickAnswer.isMacSettingsURI(uri), let url = URL(string: uri) {
                NSWorkspace.shared.open(url)
                hide()
            }
        case .openInCapy:
            let question = lastQuestion
            hide()
            openInCapy?(question)
        case .copy:
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(QuickAnswer.clean(raw), forType: .string)
        }
    }

    private func unlock() {
        let shown = presentation
        let question = lastQuestion
        client.call("/api/unlock", body: [:], patient: true) { [weak self] reply in
            guard let self, self.isShown, self.presentation == shown, !self.busy,
                  reply?["unlocked"] as? Bool == true else { return }
            self.send(preset: question)
        }
    }

    // MARK: Capy bobs while it thinks

    private func startBob() {
        guard !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion, let layer = icon.layer else { return }
        let bob = CABasicAnimation(keyPath: "transform.translation.y")
        bob.fromValue = 0
        bob.toValue = 3
        bob.duration = 0.36
        bob.autoreverses = true
        bob.repeatCount = .infinity
        bob.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
        layer.add(bob, forKey: "bob")
    }

    private func stopBob() {
        icon.layer?.removeAnimation(forKey: "bob")
    }
}
