import AppKit
import CapyCore
import EventKit
import ScreenCaptureKit
import UniformTypeIdentifiers
import Vision

/// Click to Do on the Mac, the counterpart of app/clicktodo.py on Windows: press ⌃⌥Q (`mac_clicktodo_hotkey`) and the
/// screen under the pointer freezes and dims, with a box around each block of text Apple's on-device text recognition
/// finds. Click a box, or drag around anything, and an action panel offers Copy, Summarize, Explain, Rewrite,
/// Translate, Ask, Describe, Add to calendar, Search Capy Space or the web, and links or emails found in the text.
/// AI actions run on the local model through /api/clicktodo/action (app/clickactions.py has the prompts).
/// The overlay is excluded from screen sharing and screen history.
@MainActor
final class ClickToDo {
    private let client: HubClient
    private var window: ClickToDoWindow?
    private var keyMonitor: Any?
    private var previousApp: NSRunningApplication?
    private var opening = false
    private var resignObserver: NSObjectProtocol?
    /// "Search Capy Space": hands the text to the hub.
    var onSearchCapy: ((String) -> Void)?
    /// Screen Recording isn't allowed yet.
    var onNeedsPermission: (() -> Void)?
    var log: ((String) -> Void)?
    /// True while the frozen screen's text is being recognized (the menu-bar icon says so), then false.
    var onReading: ((Bool) -> Void)?

    init(client: HubClient) {
        self.client = client
        resignObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didResignActiveNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.appDidResignActive() }
        }
    }

    /// Switching to another app (⌘Tab, a click on a notification) puts the frozen screen away, so it never sits over
    /// the app you went to while your keys go there. The system's own permission prompts (Calendar access) don't
    /// count: Click to Do is waiting on them.
    private func appDidResignActive() {
        guard window != nil else { return }
        let front = NSWorkspace.shared.frontmostApplication?.bundleIdentifier
        if let front, Self.systemPrompts.contains(front) { return }
        close(restoreFocus: false)
    }

    private static let systemPrompts: Set<String> = [
        "com.apple.UserNotificationCenter", "com.apple.SecurityAgent", "com.apple.coreservices.uiagent",
    ]

    var isShown: Bool { window != nil }

    func toggle() {
        if isShown { close() } else { open() }
    }

    func open() {
        guard !opening, window == nil else { return }
        let mouse = NSEvent.mouseLocation
        guard let screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) }) ?? NSScreen.main else { return }
        opening = true
        previousApp = NSWorkspace.shared.frontmostApplication
        Task {
            defer { opening = false }
            let image: CGImage
            do {
                image = try await Self.capture(screen)
            } catch {
                log?("Click to Do: capture failed: \(error.localizedDescription)")
                // Only send people to System Settings when the permission is really missing.
                if CGPreflightScreenCaptureAccess() { NSSound.beep() } else { onNeedsPermission?() }
                return
            }
            let state = await client.request("/api/clicktodo/state", body: [:]) ?? [:]
            // Freeze the screen right away; the boxes appear when text recognition finishes (a second or more
            // on a large display), so the shortcut never seems to do nothing.
            guard let view = present(image: image, on: screen, state: state) else { return }
            onReading?(true)
            let lines = await Task.detached(priority: .userInitiated) { Self.recognize(image) }.value
            onReading?(false)
            guard window?.contentView === view else { return }  // closed, or opened again, in the meantime
            view.show(lines: lines)
        }
    }

    /// Puts the frozen screen away and, unless you already went to another app, gives the keyboard back to the app
    /// you were in.
    func close(restoreFocus: Bool = true) {
        shotWindow?.onEscape?()
        if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
        keyMonitor = nil
        guard let window else { return }
        (window.contentView as? ClickToDoView)?.stop()
        window.orderOut(nil)
        self.window = nil
        if restoreFocus, let previousApp, !previousApp.isTerminated {
            NSApp.yieldActivation(to: previousApp)
            previousApp.activate()
        }
        previousApp = nil
    }

    // MARK: A screenshot

    private var shotWindow: ShotAskWindow?

    /// The same actions for a shot just taken, in a window of their own. `calendar` starts Add to calendar at once.
    func open(shot image: CGImage, calendar: Bool) {
        shotWindow?.onEscape?()
        let back = NSWorkspace.shared.frontmostApplication
        Task {
            let state = await client.request("/api/clicktodo/state", body: [:]) ?? [:]
            let lines = await Task.detached(priority: .userInitiated) { Self.recognize(image) }.value
            let panel = ClickToDoPanel(text: ScreenText.blocks(lines).map(\.text).joined(separator: "\n\n"), crop: image, client: client,
                                       shield: state["shield"] as? Bool ?? false,
                                       languages: state["langs"] as? [String] ?? ClickToDoView.defaultLanguages, title: "This screenshot",
                                       table: ScreenText.table(lines))
            panel.blendingMode = .behindWindow
            panel.layoutSubtreeIfNeeded()
            let size = panel.fittingSize
            let mouse = NSEvent.mouseLocation
            let area = (NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main)?.visibleFrame ?? .zero
            let window = ShotAskWindow(contentRect: NSRect(x: area.maxX - size.width - 16, y: area.minY + 16, width: size.width, height: size.height),
                                       styleMask: [.borderless], backing: .buffered, defer: false)
            window.level = .floating
            window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
            window.isReleasedWhenClosed = false
            window.sharingType = .none
            window.backgroundColor = .clear
            window.isOpaque = false
            window.hasShadow = true
            window.isMovableByWindowBackground = true
            window.contentView = panel
            let close: () -> Void = { [weak self, weak window, weak panel] in
                guard let self, let window, self.shotWindow === window else { return }
                panel?.stop()
                self.shotWindow = nil
                window.orderOut(nil)
                // Back to where you were, unless you already went to another app.
                if NSApp.isActive, let back, !back.isTerminated {
                    NSApp.yieldActivation(to: back)
                    back.activate()
                }
            }
            window.onEscape = close
            panel.onClose = close
            panel.onSearchCapy = { [weak self] text in
                close()
                self?.onSearchCapy?(text)
            }
            shotWindow?.onEscape?()  // another shot's, opened while this one was being read
            shotWindow = window
            NSApp.activate()
            window.makeKeyAndOrderFront(nil)
            window.makeFirstResponder(panel.askField)
            if calendar { panel.calendar() }
        }
    }

    @discardableResult
    private func present(image: CGImage, on screen: NSScreen, state: [String: Any]) -> ClickToDoView? {
        let window = ClickToDoWindow(contentRect: screen.frame, styleMask: [.borderless], backing: .buffered, defer: false)
        window.level = .statusBar  // above apps and the Dock, below the menus the action panel opens
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        window.isReleasedWhenClosed = false
        window.sharingType = .none
        window.backgroundColor = .black
        window.hasShadow = false
        let view = ClickToDoView(frame: NSRect(origin: .zero, size: screen.frame.size), image: image, lines: nil,
                                 client: client, shield: state["shield"] as? Bool ?? false,
                                 languages: state["langs"] as? [String] ?? ClickToDoView.defaultLanguages)
        view.onClose = { [weak self] in self?.close() }
        view.onSearchCapy = { [weak self] text in
            self?.close()
            self?.onSearchCapy?(text)
        }
        window.contentView = view
        window.setFrame(screen.frame, display: true)
        self.window = window
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard event.keyCode == 53 else { return event }  // Escape, even while typing in the panel
            let closed = MainActor.assumeIsolated { () -> Bool in
                guard let self, self.window != nil else { return false }
                self.close()
                return true
            }
            return closed ? nil : event
        }
        NSApp.activate()
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(view)
        return view
    }

    // MARK: Capture and text recognition

    enum CaptureError: Error { case noDisplay }

    /// The display under the pointer, without Capy Space's own windows, at full resolution.
    private static func capture(_ screen: NSScreen) async throws -> CGImage {
        guard let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber else {
            throw CaptureError.noDisplay
        }
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        guard let display = content.displays.first(where: { $0.displayID == number.uint32Value }) else {
            throw CaptureError.noDisplay
        }
        let own = content.applications.filter { $0.processID == ProcessInfo.processInfo.processIdentifier }
        let filter = SCContentFilter(display: display, excludingApplications: own, exceptingWindows: [])
        let configuration = SCStreamConfiguration()
        configuration.width = Int(CGFloat(display.width) * screen.backingScaleFactor)
        configuration.height = Int(CGFloat(display.height) * screen.backingScaleFactor)
        configuration.showsCursor = false
        return try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
    }

    /// Lines and words with boxes in image pixels, origin top left (Vision's are normalized, origin bottom left).
    nonisolated static func recognize(_ image: CGImage) -> [ScreenLine] {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = true
        request.automaticallyDetectsLanguage = true
        do {
            try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
        } catch {
            return []
        }
        let width = CGFloat(image.width), height = CGFloat(image.height)
        func pixels(_ box: CGRect) -> CGRect {
            CGRect(x: box.minX * width, y: (1 - box.maxY) * height, width: box.width * width, height: box.height * height)
        }
        let wordPattern = try? NSRegularExpression(pattern: #"\S+"#)
        return (request.results ?? []).compactMap { observation -> ScreenLine? in
            guard let candidate = observation.topCandidates(1).first else { return nil }
            let text = candidate.string
            let matches = wordPattern?.matches(in: text, range: NSRange(text.startIndex..., in: text)) ?? []
            var words: [ScreenWord] = matches.compactMap { match in
                guard let range = Range(match.range, in: text),
                      let box = try? candidate.boundingBox(for: range)?.boundingBox else { return nil }
                return ScreenWord(text: String(text[range]), box: pixels(box))
            }
            if words.isEmpty { words = [ScreenWord(text: text, box: pixels(observation.boundingBox))] }
            return ScreenLine(text: text, words: words)
        }
    }
}

/// Borderless windows can't take the keyboard unless they say so; the action panel needs it for typing.
final class ClickToDoWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        super.performKeyEquivalent(with: event) || editText(event)
    }
}

extension NSWindow {
    /// ⌘A, ⌘C, ⌘V and ⌘X in the text being typed. Capy has no Edit menu, which is where they usually come from.
    func editText(_ event: NSEvent) -> Bool {
        guard event.type == .keyDown, firstResponder is NSTextView,
              event.modifierFlags.intersection([.command, .shift, .option, .control]) == .command else { return false }
        let edits: [String: Selector] = ["a": #selector(NSText.selectAll(_:)), "c": #selector(NSText.copy(_:)),
                                         "v": #selector(NSText.paste(_:)), "x": #selector(NSText.cut(_:))]
        guard let action = edits[event.charactersIgnoringModifiers?.lowercased() ?? ""] else { return false }
        return firstResponder?.tryToPerform(action, with: self) ?? false
    }
}

/// The window around the actions for a screenshot. Esc closes it, even while typing.
final class ShotAskWindow: NSWindow {
    var onEscape: (() -> Void)?
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }

    override func sendEvent(_ event: NSEvent) {
        if event.type == .keyDown, event.keyCode == 53, (firstResponder as? NSTextView)?.hasMarkedText() != true {
            onEscape?()
            return
        }
        super.sendEvent(event)
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        super.performKeyEquivalent(with: event) || editText(event)
    }
}

/// The frozen screen: dimmed, a box around each block of text, the selection lit, and the action panel beside it.
@MainActor
final class ClickToDoView: NSView {
    static let defaultLanguages = ["English", "Spanish", "French", "German", "Italian", "Portuguese", "Japanese", "Chinese", "Korean"]

    private let image: CGImage
    private let picture: NSImage
    private var lines: [ScreenLine]
    private var blocks: [TextBlock]
    /// Text recognition is still running: no boxes yet, but dragging a selection already works.
    private var recognizing: Bool
    private let client: HubClient
    private let shield: Bool
    private let languages: [String]
    private var hover: Int?
    private var selection: CGRect?
    private var dragStart: CGPoint?
    private var panel: ClickToDoPanel?
    var onClose: (() -> Void)?
    var onSearchCapy: ((String) -> Void)?

    /// `lines` nil: recognition is still running; call `show(lines:)` when it finishes.
    init(frame: NSRect, image: CGImage, lines: [ScreenLine]?, client: HubClient, shield: Bool, languages: [String]) {
        self.image = image
        self.lines = lines ?? []
        recognizing = lines == nil
        self.client = client
        self.shield = shield
        self.languages = languages
        picture = NSImage(cgImage: image, size: frame.size)
        blocks = ScreenText.blocks(lines ?? [])
        super.init(frame: frame)
        addTrackingArea(NSTrackingArea(rect: .zero, options: [.mouseMoved, .activeAlways, .inVisibleRect], owner: self))
        setAccessibilityLabel("Click to Do. Click a box or drag around anything. Escape closes.")
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }

    /// Image pixels per view point.
    private var scale: CGFloat { CGFloat(image.width) / max(bounds.width, 1) }
    private func points(_ box: CGRect) -> CGRect {
        CGRect(x: box.minX / scale, y: box.minY / scale, width: box.width / scale, height: box.height / scale)
    }
    private func pixels(_ rect: CGRect) -> CGRect {
        CGRect(x: rect.minX * scale, y: rect.minY * scale, width: rect.width * scale, height: rect.height * scale)
    }

    func stop() { panel?.stop() }

    /// Text recognition finished: draw the boxes.
    func show(lines: [ScreenLine]) {
        self.lines = lines
        blocks = ScreenText.blocks(lines)
        recognizing = false
        hover = nil
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        picture.draw(in: bounds, from: .zero, operation: .copy, fraction: 1, respectFlipped: true, hints: nil)
        let dim = NSBezierPath(rect: bounds)
        if let selection { dim.append(NSBezierPath(rect: selection)); dim.windingRule = .evenOdd }
        NSColor.black.withAlphaComponent(0.45).setFill()
        dim.fill()

        let accent = NSColor.controlAccentColor
        for (index, block) in blocks.enumerated() {
            let rect = points(block.box).insetBy(dx: -4, dy: -3)
            if let selection, selection.contains(rect) { continue }
            let path = NSBezierPath(roundedRect: rect, xRadius: 5, yRadius: 5)
            if index == hover && selection == nil {
                accent.withAlphaComponent(0.22).setFill()
                path.fill()
                accent.setStroke()
                path.lineWidth = 2
            } else {
                NSColor.white.withAlphaComponent(0.45).setStroke()
                path.lineWidth = 1
            }
            path.stroke()
        }
        if let selection {
            let path = NSBezierPath(roundedRect: selection, xRadius: 6, yRadius: 6)
            path.lineWidth = 2
            accent.setStroke()
            path.stroke()
        } else {
            drawHint(recognizing ? "Finding text… Esc closes."
                     : blocks.isEmpty ? "No text found. Drag around anything to select it. Esc closes."
                                    : "Click a box or drag around anything. Esc closes.")
        }
    }

    private func drawHint(_ text: String) {
        let attributes: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 13, weight: .medium),
                                                         .foregroundColor: NSColor.white]
        let size = (text as NSString).size(withAttributes: attributes)
        let capsule = NSRect(x: bounds.midX - size.width / 2 - 14, y: 36, width: size.width + 28, height: size.height + 12)
        NSColor.black.withAlphaComponent(0.7).setFill()
        NSBezierPath(roundedRect: capsule, xRadius: capsule.height / 2, yRadius: capsule.height / 2).fill()
        (text as NSString).draw(at: NSPoint(x: capsule.minX + 14, y: capsule.minY + 6), withAttributes: attributes)
    }

    private func blockIndex(at point: CGPoint) -> Int? {
        ScreenText.block(at: CGPoint(x: point.x * scale, y: point.y * scale), in: blocks, slop: 4 * scale)
    }

    override func mouseMoved(with event: NSEvent) {
        guard selection == nil else { return }
        let index = blockIndex(at: convert(event.locationInWindow, from: nil))
        if index != hover {
            hover = index
            needsDisplay = true
            if index != nil { NSCursor.pointingHand.set() } else { NSCursor.crosshair.set() }
        }
    }

    override func mouseDown(with event: NSEvent) {
        guard !recognizing else { return }  // the selection's text isn't known yet
        panel?.stop()
        panel?.removeFromSuperview()
        panel = nil
        selection = nil
        dragStart = convert(event.locationInWindow, from: nil)
        needsDisplay = true
    }

    override func mouseDragged(with event: NSEvent) {
        guard let start = dragStart else { return }
        let point = convert(event.locationInWindow, from: nil)
        selection = CGRect(x: min(start.x, point.x), y: min(start.y, point.y),
                           width: abs(point.x - start.x), height: abs(point.y - start.y))
        needsDisplay = true
    }

    override func mouseUp(with event: NSEvent) {
        guard let start = dragStart else { return }
        dragStart = nil
        let point = convert(event.locationInWindow, from: nil)
        let text: String
        if hypot(point.x - start.x, point.y - start.y) < 5 {
            guard let index = blockIndex(at: point) else {
                selection = nil
                needsDisplay = true
                return
            }
            selection = points(blocks[index].box).insetBy(dx: -6, dy: -5).intersection(bounds)
            text = blocks[index].text
        } else {
            guard let rect = selection, rect.width >= 4, rect.height >= 4 else {
                selection = nil
                needsDisplay = true
                return
            }
            text = ScreenText.text(in: pixels(rect), lines: lines)
        }
        hover = nil
        needsDisplay = true
        openPanel(text: text)
    }

    private func openPanel(text: String) {
        guard let selection else { return }
        let crop = image.cropping(to: pixels(selection).integral) ?? image
        let panel = ClickToDoPanel(text: text, crop: crop, client: client, shield: shield, languages: languages)
        panel.onClose = { [weak self] in self?.onClose?() }
        panel.onSearchCapy = { [weak self] text in self?.onSearchCapy?(text) }
        addSubview(panel)
        panel.layoutSubtreeIfNeeded()
        let size = panel.fittingSize
        let height = min(size.height, bounds.height - 16)
        let x = selection.maxX + 16 + size.width < bounds.width ? selection.maxX + 16 : max(8, selection.minX - 16 - size.width)
        let y = max(8, min(selection.minY, bounds.height - height - 8))
        panel.frame = NSRect(x: x, y: y, width: size.width, height: height)
        self.panel = panel
        window?.makeFirstResponder(panel.askField)
    }
}

/// The action panel beside a selection: the text read from it (editable), the actions, a question box and the answer.
@MainActor
final class ClickToDoPanel: NSVisualEffectView {
    private let crop: CGImage
    /// The table in the picture, row by row. The text box has it column by column, which loses whose number is whose.
    private let table: String?
    private let client: HubClient
    private let shield: Bool
    private let languages: [String]
    private let source = NSTextView()
    private let output = NSTextView()
    private let status = NSTextField(labelWithString: "Pick an action. AI actions run on this Mac.")
    let askField = NSTextField()
    /// "Add this event to Calendar?": these buttons take the place of Copy result (the panel keeps its size) while
    /// the event Click to Do read waits for your answer.
    private var confirmButtons: [NSButton] = []
    private var copyResultButton: NSButton!
    private var pendingEvent: CalendarEventDraft?
    private var work: Task<Void, Never>?
    var onClose: (() -> Void)?
    var onSearchCapy: ((String) -> Void)?

    init(text: String, crop: CGImage, client: HubClient, shield: Bool, languages: [String], title: String = "Click to Do",
         table: [[String]]? = nil) {
        self.crop = crop
        self.table = table?.map { $0.joined(separator: " | ") }.joined(separator: "\n")
        self.client = client
        self.shield = shield
        self.languages = languages
        super.init(frame: NSRect(x: 0, y: 0, width: 540, height: 480))
        material = .hudWindow
        blendingMode = .withinWindow
        state = .active
        wantsLayer = true
        layer?.cornerRadius = 14
        layer?.masksToBounds = true
        appearance = NSAppearance(named: .darkAqua)
        build(text: text, title: title)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override func mouseDown(with event: NSEvent) {}  // clicks on the panel don't start a new selection

    func stop() {
        work?.cancel()
        work = nil
    }

    private var text: String { source.string.trimmingCharacters(in: .whitespacesAndNewlines) }

    // MARK: Layout

    private func build(text: String, title name: String) {
        let title = NSTextField(labelWithString: name)
        title.font = .systemFont(ofSize: 13, weight: .semibold)
        let subtitle = NSTextField(labelWithString: "· on this Mac")
        subtitle.textColor = .secondaryLabelColor
        let close = NSButton(title: "✕", target: self, action: #selector(closeClicked))
        close.isBordered = false
        close.toolTip = "Close (Esc)"
        let header = row([title, subtitle, NSView(), close])

        source.string = text
        let sourceScroll = scroll(source, height: 88, editable: true)
        output.string = ""
        let outputScroll = scroll(output, height: 150, editable: false)

        let actions = row([
            button("Copy text", #selector(copyText)), button("Summarize", #selector(summarize)),
            button("Explain", #selector(explain)), menuButton("Rewrite", #selector(rewriteMenu)),
            menuButton("Translate", #selector(translateMenu)),
        ])
        let more = row([
            button("Add to calendar", #selector(calendar)), button("Search Capy Space", #selector(searchCapy)),
            button("Search web", #selector(searchWeb)),
        ])
        let picture = row([
            button("Describe image", #selector(describe)), button("Copy image", #selector(copyImage)),
            button("Save image…", #selector(saveImage)),
        ])
        var rows: [NSView] = [header, sourceScroll, actions, more, picture]
        let entities = ScreenText.entities(in: text)
        if !entities.isEmpty {
            rows.append(row(entities.enumerated().map { index, entity in
                let item = button(entity.label, #selector(openEntity(_:)))
                item.tag = index
                return item
            }))
            self.entities = entities
        }
        askField.placeholderString = "Ask about this selection…"
        askField.target = self
        askField.action = #selector(ask)
        let askButton = button("Ask", #selector(ask))
        askButton.keyEquivalent = "\r"
        askButton.bezelColor = .controlAccentColor
        rows.append(row([askField, askButton]))
        rows.append(outputScroll)
        status.textColor = .secondaryLabelColor
        status.lineBreakMode = .byTruncatingTail
        status.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        copyResultButton = button("Copy result", #selector(copyResult))
        let add = button("Add to Calendar", #selector(addEvent))
        add.bezelColor = .controlAccentColor
        confirmButtons = [add, button("Open in Calendar…", #selector(openEvent)), button("Cancel", #selector(cancelEvent))]
        confirmButtons.forEach { $0.isHidden = true }
        rows.append(row([status, NSView(), copyResultButton] + confirmButtons))

        let stack = NSStackView(views: rows)
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor),
            stack.topAnchor.constraint(equalTo: topAnchor),
            stack.bottomAnchor.constraint(equalTo: bottomAnchor),
            stack.widthAnchor.constraint(equalToConstant: 540),
        ])
        for view in rows where view is NSScrollView || view is NSStackView {
            view.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -28).isActive = true
        }
    }

    private var entities: [ScreenText.Entity] = []

    private func row(_ views: [NSView]) -> NSStackView {
        let row = NSStackView(views: views)
        row.orientation = .horizontal
        row.spacing = 6
        return row
    }

    private func button(_ title: String, _ action: Selector) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.bezelStyle = .rounded
        button.controlSize = .regular
        return button
    }

    private func menuButton(_ title: String, _ action: Selector) -> NSButton {
        button(title + " ▾", action)
    }

    private func scroll(_ textView: NSTextView, height: CGFloat, editable: Bool) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.borderType = .noBorder
        scroll.drawsBackground = true
        scroll.backgroundColor = NSColor.black.withAlphaComponent(0.25)
        scroll.wantsLayer = true
        scroll.layer?.cornerRadius = 8
        textView.isEditable = editable
        textView.isSelectable = true
        textView.isRichText = false
        textView.drawsBackground = false
        textView.font = .systemFont(ofSize: 13)
        textView.textContainerInset = NSSize(width: 6, height: 6)
        textView.isVerticallyResizable = true
        textView.autoresizingMask = [.width]
        textView.textContainer?.widthTracksTextView = true
        scroll.documentView = textView
        scroll.heightAnchor.constraint(equalToConstant: height).isActive = true
        return scroll
    }

    // MARK: Actions

    @objc private func closeClicked() { onClose?() }

    /// With Capy Shield on, only Copy text and the calendar work: you press those to put this very text somewhere. The
    /// web, files, links and other copies stay blocked.
    private func handoffAllowed() -> Bool {
        if shield { status.stringValue = "Capy Shield blocks this: see Settings." }
        return !shield
    }

    @objc private func copyText() { copy(text, "Text copied.") }
    @objc private func copyResult() {
        guard handoffAllowed() else { return }
        copy(output.string.trimmingCharacters(in: .whitespacesAndNewlines), "Result copied.")
    }

    private func copy(_ string: String, _ message: String) {
        guard !string.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(string, forType: .string)
        status.stringValue = message
    }

    @objc private func copyImage() {
        guard handoffAllowed() else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.writeObjects([NSImage(cgImage: crop, size: .zero)])
        status.stringValue = "Image copied."
    }

    @objc private func saveImage() {
        guard handoffAllowed(), let window else { return }
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyyMMdd-HHmmss"
        let save = NSSavePanel()
        save.allowedContentTypes = [.png]
        save.nameFieldStringValue = "clip-\(formatter.string(from: Date())).png"
        let crop = self.crop
        save.beginSheetModal(for: window) { [weak self] response in
            guard response == .OK, let url = save.url else { return }
            let data = NSBitmapImageRep(cgImage: crop).representation(using: .png, properties: [:])
            do {
                try data?.write(to: url)
                self?.status.stringValue = "Saved \(url.lastPathComponent)"
            } catch {
                self?.status.stringValue = "Couldn’t save: \(error.localizedDescription)"
            }
        }
    }

    @objc private func searchWeb() {
        guard handoffAllowed(), !text.isEmpty else { return }
        var components = URLComponents(string: "https://www.bing.com/search")!
        components.queryItems = [URLQueryItem(name: "q", value: String(text.prefix(300)))]
        if let url = components.url { NSWorkspace.shared.open(url) }
        onClose?()
    }

    @objc private func searchCapy() {
        guard handoffAllowed() else { return }
        let query = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard !query.isEmpty else { return }
        onSearchCapy?(String(query.prefix(200)))
    }

    @objc private func openEntity(_ sender: NSButton) {
        guard handoffAllowed(), entities.indices.contains(sender.tag), let url = entities[sender.tag].url else { return }
        NSWorkspace.shared.open(url)
        onClose?()
    }

    @objc private func summarize() { run("Summarize", "Summarizing…") }
    @objc private func explain() { run("Explain", "Explaining…") }

    @objc private func rewriteMenu(_ sender: NSButton) {
        popUp(["more formal", "more casual", "shorter", "fix grammar"], from: sender, action: #selector(rewrite(_:)))
    }

    @objc private func translateMenu(_ sender: NSButton) {
        popUp(languages, from: sender, action: #selector(translate(_:)))
    }

    private func popUp(_ titles: [String], from sender: NSButton, action: Selector) {
        let menu = NSMenu()
        for title in titles {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
        }
        _ = menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.height + 4), in: sender)
    }

    @objc private func rewrite(_ sender: NSMenuItem) { run("Rewrite: \(sender.title)", "Rewriting…") }
    @objc private func translate(_ sender: NSMenuItem) {
        run("Translate", "Translating to \(sender.title)…", extra: ["language": sender.title])
    }

    @objc private func ask() {
        let question = askField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !question.isEmpty else { return }
        var extra = ["question": question]
        if let table { extra["table"] = table }
        run("Ask", "Looking at your selection…", extra: extra, image: true)
    }

    @objc private func describe() { run("Describe", "Looking at the image…", image: true) }

    /// Reads one event from the text and asks before adding it: "Add to Calendar" saves it straight to your default
    /// calendar with EventKit (it needs only write access); "Open in Calendar…" opens it
    /// in Calendar to review first, as on Windows.
    @objc func calendar() {
        guard work == nil else { return }
        guard !text.isEmpty else { status.stringValue = "No text selected. Edit the box above or select again."; return }
        dismissEvent()
        status.stringValue = "Reading the event details…"
        let body: [String: Any] = ["action": "Calendar", "text": text, "direct": true]
        work = Task { [weak self] in
            guard let self else { return }
            var reply = ""
            let error = await self.client.stream("/api/clicktodo/action", body: body) { reply += $0 }
            guard !Task.isCancelled else { return }
            self.work = nil
            if let error { self.status.stringValue = error; return }
            let json = (try? JSONSerialization.jsonObject(with: Data(reply.utf8))) as? [String: Any]
            guard let json, let event = CalendarEventDraft(json: json) else {
                self.status.stringValue = json?["error"] as? String ?? "Couldn’t read an event from that text."
                return
            }
            self.pendingEvent = event
            self.output.string = event.details()
            self.status.stringValue = "Add this event?"
            self.confirmButtons.forEach { $0.isHidden = false }
            self.copyResultButton.isHidden = true
        }
    }

    @objc private func addEvent() {
        guard let event = pendingEvent, work == nil else { return }
        status.stringValue = "Adding to Calendar…"
        work = Task { [weak self] in
            let store = EKEventStore()
            let granted = (try? await store.requestWriteOnlyAccessToEvents()) ?? false
            guard let self, !Task.isCancelled else { return }
            self.work = nil
            guard granted else {
                self.status.stringValue = "Capy Space isn’t allowed to add events. Turn it on in System Settings › "
                    + "Privacy & Security › Calendars, or use Open in Calendar."
                return
            }
            let item = EKEvent(eventStore: store)
            item.title = event.title
            item.startDate = event.start
            item.endDate = event.end
            item.location = event.location.isEmpty ? nil : event.location
            item.notes = event.notes.isEmpty ? nil : event.notes
            item.calendar = store.defaultCalendarForNewEvents
            do {
                try store.save(item, span: .thisEvent, commit: true)
            } catch {
                self.status.stringValue = "Couldn’t add the event: \(error.localizedDescription)"
                return
            }
            self.dismissEvent()
            self.status.stringValue = "Added “\(event.title)” to Calendar."
            try? await Task.sleep(for: .seconds(1.2))
            self.onClose?()
        }
    }

    @objc private func openEvent() {
        guard let event = pendingEvent, work == nil else { return }
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("capy-event-\(Int(Date().timeIntervalSince1970)).ics")
        do {
            try event.ics().write(to: url, atomically: true, encoding: .utf8)
        } catch {
            status.stringValue = "Couldn’t open the event: \(error.localizedDescription)"
            return
        }
        NSWorkspace.shared.open(url)
        dismissEvent()
        onClose?()
    }

    @objc private func cancelEvent() {
        dismissEvent()
        status.stringValue = "Not added."
    }

    private func dismissEvent() {
        pendingEvent = nil
        confirmButtons.forEach { $0.isHidden = true }
        copyResultButton.isHidden = false
    }

    private func run(_ action: String, _ message: String, extra: [String: String] = [:], image: Bool = false) {
        guard work == nil else { return }
        if !image && text.isEmpty {
            status.stringValue = "No text selected. Edit the box above or select again."
            return
        }
        var body: [String: Any] = ["action": action, "text": text]
        for (key, value) in extra { body[key] = value }
        if image, let url = Self.dataURL(crop) { body["image"] = url }
        output.string = ""
        status.stringValue = message + " The first answer loads the model."
        let started = Date()
        work = Task { [weak self] in
            guard let self else { return }
            let error = await self.client.stream("/api/clicktodo/action", body: body) { [weak self] piece in
                guard let self else { return }
                self.output.textStorage?.append(NSAttributedString(string: piece, attributes: [
                    .font: NSFont.systemFont(ofSize: 13), .foregroundColor: NSColor.labelColor,
                ]))
                self.output.scrollToEndOfDocument(nil)
            }
            guard !Task.isCancelled else { return }
            self.work = nil
            self.status.stringValue = error ?? String(format: "Done in %.1f s on this Mac.", Date().timeIntervalSince(started))
        }
    }

    /// The selection as a JPEG data URL, at most 1024 px on its longest side, for the vision model.
    private static func dataURL(_ image: CGImage, maxSide: CGFloat = 1024) -> String? {
        let ratio = min(1, maxSide / CGFloat(max(image.width, image.height)))
        let width = max(1, Int(CGFloat(image.width) * ratio)), height = max(1, Int(CGFloat(image.height) * ratio))
        guard let context = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        context.interpolationQuality = .high
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        guard let scaled = context.makeImage(),
              let jpeg = NSBitmapImageRep(cgImage: scaled).representation(using: .jpeg, properties: [.compressionFactor: 0.88])
        else { return nil }
        return "data:image/jpeg;base64," + jpeg.base64EncodedString()
    }
}
