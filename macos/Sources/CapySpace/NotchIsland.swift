import AppKit
import CapyCore

/// The island's window: never key, never in the window cycle, so the app you are using keeps the keyboard.
private final class IslandWindow: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

/// The black (or glass) shape. Clicks on it go to the island; hovering over the idle notch opens the shelf.
private final class IslandShapeView: NSView {
    var onHover: ((Bool) -> Void)?
    var onClick: (() -> Void)?
    private var tracking: NSTrackingArea?

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) { onClick?() }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let tracking { removeTrackingArea(tracking) }
        let area = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                  owner: self, userInfo: nil)
        addTrackingArea(area)
        tracking = area
    }

    override func mouseEntered(with event: NSEvent) { onHover?(true) }
    override func mouseExited(with event: NSEvent) { onHover?(false) }
}

/// A button whose first click counts even though the island never becomes the key window.
private final class IslandButton: NSButton {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

/// Capy's notch island: the camera housing of a MacBook Pro grows into a small status surface while Capy works in the
/// background, and folds back into the notch when there is nothing to say. It reports and hands off; asking stays in
/// the overlay (⌥Space). On displays without a notch the same states show as a glass pill under the menu bar, only
/// while something is happening.
///
/// Cost: plain AppKit and Core Animation. Nothing polls and no timer runs while idle; the notes clock ticks once a
/// second only while it is on screen. The window is excluded from screenshots, screen sharing and Capy's history.
@MainActor
final class NotchIsland: NSObject {
    static let preference = "NotchIsland"

    // Motion and shape, from app/web/theme.css: the ease-out curve, 160 ms settle, 12 px surfaces, 22 px open.
    private static let ease = CAMediaTimingFunction(controlPoints: 0.22, 1, 0.36, 1)
    private static let morph: TimeInterval = 0.38
    private static let settle: TimeInterval = 0.16
    private static let compactRadius: CGFloat = 12
    private static let openRadius: CGFloat = 22
    private static let side: CGFloat = 14

    /// Opens Ask Capy (the overlay) on its home page, or another of its views.
    var openAsk: ((String) -> Void)?
    var openClickToDo: (() -> Void)?
    var toggleHistory: (() -> Void)?
    /// The answer to a call offer: "take", "later" or "never".
    var callChoice: ((String) -> Void)?
    /// Whether Ask Capy is on screen and in front (then it already shows the answer).
    var askOnScreen: (() -> Bool)?
    /// Asks the server whether meeting notes are still being taken.
    var checkRecording: ((@escaping (Bool) -> Void) -> Void)?
    /// For the shelf's Pause or Resume label.
    var historyPaused = false

    private(set) var model = IslandModel()
    private let window: IslandWindow
    private let shape = IslandShapeView()
    private let glass = NSVisualEffectView()
    private var geometry: IslandGeometry?
    /// What is on screen now: an activity, the shelf, or nothing (idle notch or hidden).
    private enum Shown: Equatable { case idle, shelf, activity(IslandActivity) }
    private var shown: Shown = .idle
    private var shownFrame: CGRect?
    private var content: NSView?
    private var clock: NSTextField?
    private var transition = 0
    private var shelfOpen = false
    private var hovering = false
    private var hoverTimer: Timer?
    private var noticeTimer: Timer?
    private var peekTimer: Timer?
    private var notesTimer: Timer?
    private var notesTicks = 0
    private var screenObserver: NSObjectProtocol?

    override init() {
        window = IslandWindow(contentRect: NSRect(x: 0, y: 0, width: 200, height: 32),
                              styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        super.init()
        UserDefaults.standard.register(defaults: [Self.preference: true])
        window.title = "Capy Space Island"
        window.isFloatingPanel = true
        window.level = NSWindow.Level(rawValue: NSWindow.Level.mainMenu.rawValue + 3)  // over the menu bar, under its menus
        window.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        window.hidesOnDeactivate = false
        window.isReleasedWhenClosed = false
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true  // follows the shape's alpha; refreshed after each change
        window.becomesKeyOnlyIfNeeded = true
        window.animationBehavior = .none
        window.sharingType = .none  // answers can quote private history: keep it out of captures and screen sharing
        window.appearance = NSAppearance(named: .darkAqua)

        let root = NSView()
        root.wantsLayer = true
        window.contentView = root
        shape.wantsLayer = true
        shape.layer?.masksToBounds = true
        shape.layer?.cornerCurve = .continuous
        shape.setAccessibilityElement(true)
        shape.setAccessibilityRole(.group)
        shape.setAccessibilityLabel("Capy Space activity")
        glass.material = .hudWindow
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.autoresizingMask = [.width, .height]
        shape.addSubview(glass)
        root.addSubview(shape)
        shape.onHover = { [weak self] inside in self?.hover(inside) }
        shape.onClick = { [weak self] in self?.clicked() }

        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.screensChanged() }
        }
        refresh()
    }

    var enabled: Bool {
        get { UserDefaults.standard.bool(forKey: Self.preference) }
        set {
            UserDefaults.standard.set(newValue, forKey: Self.preference)
            if !newValue { model.callOffer = nil }
            shown = .idle
            shownFrame = nil
            refresh()
        }
    }

    // MARK: Events

    func offerCall(app: String) { model.callOffer = app; refresh(); announce("\(app) is using your microphone. Take meeting notes?") }
    func endCallOffer() { guard model.callOffer != nil else { return }; model.callOffer = nil; refresh() }

    func notesStarted() {
        if model.notesSince == nil { model.notesSince = Date() }
        refresh()
    }

    func notesEnded() { model.notesSince = nil; refresh() }

    func answerStarted() {
        peekTimer?.invalidate()
        model.answer = .streaming
        model.askVisible = askOnScreen?() ?? true
        refresh()
    }

    func answerFinished(preview raw: String) {
        model.askVisible = askOnScreen?() ?? true
        let preview = IslandModel.preview(raw)
        model.answer = model.askVisible || preview.isEmpty ? .none : .ready(preview)
        refresh()
        if case .ready = model.answer {
            announce("Capy’s reply is ready. " + preview)
            schedulePeekEnd()
        }
    }

    func answerEnded() { model.answer = .none; refresh() }

    /// Ask Capy opened or closed: an answer still being written shows (or stops showing) beside the notch.
    func askVisibilityChanged() {
        model.askVisible = askOnScreen?() ?? true
        if model.askVisible, case .ready = model.answer { model.answer = .none }
        refresh()
    }

    func clickToDoReading(_ reading: Bool) { model.clickToDoReading = reading; refresh() }

    func notice(_ notice: IslandNotice) {
        model.notice = notice
        refresh()
        noticeTimer?.invalidate()
        noticeTimer = Timer.scheduledTimer(withTimeInterval: 2.2, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.model.notice = nil
                self?.refresh()
            }
        }
    }

    // MARK: Hover shelf and clicks

    private func hover(_ inside: Bool) {
        hovering = inside
        hoverTimer?.invalidate()
        if !inside, case .activity(.answerReady) = shown { schedulePeekEnd(after: 2.5) }
        if inside { peekTimer?.invalidate() }
        guard model.current == nil, geometry?.mode == .notch else { return }
        // A short pause before opening, so passing over the notch on the way to a menu doesn't open it.
        hoverTimer = Timer.scheduledTimer(withTimeInterval: inside ? 0.22 : 0.35, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.hovering == inside else { return }
                self.shelfOpen = inside
                self.refresh()
            }
        }
    }

    private func clicked() {
        switch shown {
        case .activity(.answerReady), .activity(.answering):
            model.answer = .none
            refresh()
            openAsk?("home")
        case .activity(.notes):
            openAsk?("meetings")
        case .idle where geometry?.mode == .notch:
            shelfOpen = true
            refresh()
        default:
            break
        }
    }

    private func closeShelf(then action: (() -> Void)?) {
        shelfOpen = false
        hovering = false
        refresh()
        if let action { DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { action() } }
    }

    @objc private func shelfAsk() { closeShelf { [weak self] in self?.openAsk?("home") } }
    @objc private func shelfClickToDo() { closeShelf { [weak self] in self?.openClickToDo?() } }
    @objc private func shelfNotes() { closeShelf { [weak self] in self?.openAsk?("meetings") } }
    @objc private func shelfHistory() { closeShelf { [weak self] in self?.toggleHistory?() } }
    @objc private func takeNotes() { callChoice?("take") }
    @objc private func notNow() { callChoice?("later") }
    @objc private func never() { callChoice?("never") }

    private func schedulePeekEnd(after delay: TimeInterval = 6) {
        peekTimer?.invalidate()
        peekTimer = Timer.scheduledTimer(withTimeInterval: delay, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.hovering, case .ready = self.model.answer else { return }
                self.model.answer = .none
                self.refresh()
            }
        }
    }

    private func announce(_ text: String) {
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: text, .priority: NSAccessibilityPriorityLevel.medium.rawValue])
    }

    // MARK: Screens

    private func screensChanged() {
        // Keep showing what is on screen; just re-anchor it to wherever the notch or menu bar is now.
        geometry = nil
        shownFrame = nil
        shown = .idle
        content?.removeFromSuperview()
        content = nil
        window.orderOut(nil)
        refresh()
    }

    private static func geometry(for screen: NSScreen) -> IslandGeometry {
        IslandGeometry.make(frame: screen.frame, visibleFrame: screen.visibleFrame, safeTop: screen.safeAreaInsets.top,
                            leftWidth: screen.auxiliaryTopLeftArea?.width, rightWidth: screen.auxiliaryTopRightArea?.width)
    }

    private static var notchScreen: NSScreen? { NSScreen.screens.first { $0.safeAreaInsets.top > 0 } }

    /// Activities show on the display with the pointer, so they appear where you are looking.
    private static var activeScreen: NSScreen? {
        let mouse = NSEvent.mouseLocation
        return NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main ?? NSScreen.screens.first
    }

    // MARK: Showing

    private func refresh() {
        guard enabled else {
            stopNotesClock()
            transition += 1
            shown = .idle
            shownFrame = nil
            content?.removeFromSuperview()
            content = nil
            window.orderOut(nil)
            return
        }
        let activity = model.current
        if activity != nil { shelfOpen = false }
        let target: Shown = activity.map { .activity($0) } ?? (shelfOpen ? .shelf : .idle)
        if target == shown, shownFrame != nil { return }
        if target == .idle, shown == .idle, Self.notchScreen == nil, !window.isVisible { return }  // nothing to show
        if case .activity(.notes) = target, case .activity(.notes) = shown, shownFrame != nil { return }

        // Pick the display when something starts; stay there until the island goes back to idle.
        if shown == .idle || geometry == nil {
            let screen = target == .idle || target == .shelf ? Self.notchScreen : Self.activeScreen
            let picked = screen.map(Self.geometry(for:))
            if picked != geometry {
                // Another display: start fresh there instead of morphing across screens.
                window.orderOut(nil)
                shownFrame = nil
                content?.removeFromSuperview()
                content = nil
            }
            geometry = picked
        }
        guard let geometry else { window.orderOut(nil); shown = .idle; return }

        let (view, frame, radius) = build(target, geometry)
        morph(to: frame, radius: radius, content: view, pill: geometry.mode == .pill)
        shown = target
        if case .activity(.notes) = target { startNotesClock() } else { stopNotesClock() }
    }

    /// The content for a state, its frame on screen (nil: nothing to show) and its corner radius.
    private func build(_ target: Shown, _ geometry: IslandGeometry) -> (NSView?, CGRect?, CGFloat) {
        let band = geometry.band
        switch target {
        case .idle:
            return (nil, geometry.idle, 8)
        case .shelf:
            let frame = geometry.expanded(content: 92)
            return (shelfView(width: frame.width, band: band), frame, Self.openRadius)
        case .activity(let activity):
            switch activity {
            case .callOffer(let app):
                let frame = geometry.expanded(content: geometry.mode == .notch ? 104 : 116)
                return (callView(app: app, size: frame.size, band: band), frame, Self.openRadius)
            case .answerReady(let preview):
                let frame = geometry.expanded(content: geometry.mode == .notch ? 60 : 64)
                return (answerView(preview: preview, size: frame.size, band: band), frame, Self.openRadius)
            case .answering:
                return compact(geometry, ear: 44, leading: capyGlyph(), trailing: dots(), label: "Capy is answering")
            case .notes(let since):
                let clock = text(IslandModel.elapsed(Date().timeIntervalSince(since)), size: 12, weight: .medium)
                clock.font = .monospacedDigitSystemFont(ofSize: 12, weight: .medium)
                self.clock = clock
                return compact(geometry, ear: 62, leading: dot(.systemRed), trailing: clock, label: "Taking meeting notes")
            case .clickToDo:
                return compact(geometry, ear: 76, leading: symbol("text.viewfinder", color: .controlAccentColor),
                               trailing: text("Reading", size: 12, color: .secondaryLabelColor), label: "Click to Do is reading the screen")
            case .notice(let notice):
                let name = notice == .historyPaused ? "pause.fill" : notice == .historyResumed ? "record.circle" : "exclamationmark.triangle.fill"
                let tint: NSColor = notice == .historyNeedsPermission ? .systemYellow : .labelColor
                return compact(geometry, ear: 104, leading: symbol(name, color: tint), trailing: text(notice.text, size: 12),
                               label: notice.text)
            }
        }
    }

    /// Glyph on the left of the notch and status on the right; a single centred row in a pill.
    private func compact(_ geometry: IslandGeometry, ear: CGFloat, leading: NSView, trailing: NSView,
                         label: String) -> (NSView?, CGRect?, CGFloat) {
        let lead = measure(leading), trail = measure(trailing)
        if geometry.mode == .pill {
            let width = Self.side * 2 + lead.width + 8 + trail.width
            let frame = geometry.compact(ear: width / 2)
            let view = NSView(frame: NSRect(origin: .zero, size: frame.size))
            leading.frame = NSRect(x: Self.side, y: (frame.height - lead.height) / 2, width: lead.width, height: lead.height)
            trailing.frame = NSRect(x: Self.side + lead.width + 8, y: (frame.height - trail.height) / 2,
                                    width: trail.width, height: trail.height)
            view.addSubview(leading)
            view.addSubview(trailing)
            view.setAccessibilityElement(true)
            view.setAccessibilityLabel(label)
            return (view, frame, frame.height / 2)
        }
        let frame = geometry.compact(ear: ear)
        let view = NSView(frame: NSRect(origin: .zero, size: frame.size))
        let mid = frame.height / 2
        leading.frame = NSRect(x: Self.side, y: mid - lead.height / 2, width: lead.width, height: lead.height)
        let trailWidth = min(trail.width, ear - Self.side)
        trailing.frame = NSRect(x: frame.width - Self.side - trailWidth, y: mid - trail.height / 2,
                                width: trailWidth, height: trail.height)
        view.addSubview(leading)
        view.addSubview(trailing)
        view.setAccessibilityElement(true)
        view.setAccessibilityLabel(label)
        return (view, frame, Self.compactRadius)
    }

    private func answerView(preview: String, size: NSSize, band: CGFloat) -> NSView {
        let view = NSView(frame: NSRect(origin: .zero, size: size))
        let caption = text("Capy’s reply is ready", size: 11, color: .secondaryLabelColor)
        let line = text(preview, size: 13)
        line.lineBreakMode = .byTruncatingTail
        let lines = NSStackView(views: [caption, line])
        lines.orientation = .vertical
        lines.alignment = .leading
        lines.spacing = 1
        let glyph = capyGlyph(size: 24)
        glyph.translatesAutoresizingMaskIntoConstraints = false
        glyph.widthAnchor.constraint(equalToConstant: 24).isActive = true
        glyph.heightAnchor.constraint(equalToConstant: 24).isActive = true
        let row = NSStackView(views: [glyph, lines])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 10
        let inner = size.width - Self.side * 2 - 4
        row.frame = NSRect(x: Self.side + 2, y: 10, width: inner, height: size.height - band - 18)
        line.widthAnchor.constraint(lessThanOrEqualToConstant: inner - 34).isActive = true
        view.addSubview(row)
        view.setAccessibilityElement(true)
        view.setAccessibilityRole(.button)
        view.setAccessibilityLabel("Capy’s reply is ready: \(preview). Open Ask Capy.")
        return view
    }

    private func callView(app: String, size: NSSize, band: CGFloat) -> NSView {
        let view = NSView(frame: NSRect(origin: .zero, size: size))
        let title = text("\(app) is using your microphone", size: 13, weight: .semibold)
        let body = text("Take meeting notes? Transcribed on this Mac, and they stop when the call ends.", size: 12,
                        color: .secondaryLabelColor)
        body.lineBreakMode = .byTruncatingTail
        let take = button("Take notes", #selector(takeNotes))
        take.bezelColor = .controlAccentColor
        take.keyEquivalent = ""
        let buttons = NSStackView(views: [take, button("Not now", #selector(notNow)), button("Never for \(app)", #selector(never))])
        buttons.orientation = .horizontal
        buttons.spacing = 6
        let stack = NSStackView(views: [title, body, buttons])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 2
        stack.setCustomSpacing(10, after: body)
        let inner = size.width - Self.side * 2 - 4
        stack.frame = NSRect(x: Self.side + 2, y: 12, width: inner, height: size.height - band - 20)
        body.widthAnchor.constraint(lessThanOrEqualToConstant: inner).isActive = true
        title.widthAnchor.constraint(lessThanOrEqualToConstant: inner).isActive = true
        view.addSubview(stack)
        return view
    }

    private func shelfView(width: CGFloat, band: CGFloat) -> NSView {
        let size = NSSize(width: width, height: band + 92)
        let view = NSView(frame: NSRect(origin: .zero, size: size))
        let items: [(String, String, Selector)] = [
            ("Ask Capy", "bubble.left", #selector(shelfAsk)),
            ("Click to Do", "text.viewfinder", #selector(shelfClickToDo)),
            ("Meeting notes", "waveform", #selector(shelfNotes)),
            (historyPaused ? "Resume history" : "Pause history", historyPaused ? "play.fill" : "pause.fill", #selector(shelfHistory)),
        ]
        let tileWidth: CGFloat = 84, gap: CGFloat = 8
        var x = (width - tileWidth * CGFloat(items.count) - gap * CGFloat(items.count - 1)) / 2
        for (title, name, action) in items {
            let tile = IslandButton(title: title, image: NSImage(systemSymbolName: name, accessibilityDescription: nil) ?? NSImage(),
                                    target: self, action: action)
            tile.isBordered = false
            tile.imagePosition = .imageAbove
            tile.imageScaling = .scaleProportionallyDown
            tile.symbolConfiguration = .init(pointSize: 16, weight: .regular)
            tile.contentTintColor = .labelColor
            tile.font = .systemFont(ofSize: 11, weight: .medium)
            tile.wantsLayer = true
            tile.layer?.backgroundColor = NSColor.white.withAlphaComponent(0.08).cgColor
            tile.layer?.cornerRadius = 12
            tile.layer?.cornerCurve = .continuous
            tile.frame = NSRect(x: x, y: 14, width: tileWidth, height: 64)
            view.addSubview(tile)
            x += tileWidth + gap
        }
        return view
    }

    // MARK: Small parts

    /// Controls report their natural size; plain views (the dot, the dots) keep the frame they were made with.
    private func measure(_ view: NSView) -> NSSize {
        if view is NSControl { let size = view.fittingSize; if size.width > 0 { return size } }
        return view.frame.size
    }

    private func text(_ string: String, size: CGFloat, weight: NSFont.Weight = .regular,
                      color: NSColor = .labelColor) -> NSTextField {
        let label = NSTextField(labelWithString: string)
        label.font = .systemFont(ofSize: size, weight: weight)
        label.textColor = color
        label.lineBreakMode = .byTruncatingTail
        label.maximumNumberOfLines = 1
        return label
    }

    private func button(_ title: String, _ action: Selector) -> NSButton {
        let button = IslandButton(title: title, target: self, action: action)
        button.bezelStyle = .rounded
        button.controlSize = .small
        button.font = .systemFont(ofSize: 12, weight: .medium)
        return button
    }

    private func symbol(_ name: String, color: NSColor) -> NSImageView {
        let view = NSImageView()
        view.image = NSImage(systemSymbolName: name, accessibilityDescription: nil)
        view.symbolConfiguration = .init(pointSize: 12, weight: .semibold)
        view.contentTintColor = color
        view.frame.size = NSSize(width: 16, height: 16)
        return view
    }

    private func capyGlyph(size: CGFloat = 18) -> NSImageView {
        let view = NSImageView()
        view.image = NSApp.applicationIconImage
        view.imageScaling = .scaleProportionallyUpOrDown
        view.frame.size = NSSize(width: size, height: size)
        return view
    }

    private func dot(_ color: NSColor) -> NSView {
        let view = NSView(frame: NSRect(x: 0, y: 0, width: 8, height: 8))
        view.wantsLayer = true
        view.layer?.backgroundColor = color.cgColor
        view.layer?.cornerRadius = 4
        return view
    }

    /// Three dots that breathe in turn (render-server animation, no timers); still with Reduce Motion.
    private func dots() -> NSView {
        let view = NSView(frame: NSRect(x: 0, y: 0, width: 26, height: 6))
        view.wantsLayer = true
        let still = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        for index in 0..<3 {
            let layer = CALayer()
            layer.frame = CGRect(x: CGFloat(index) * 10, y: 0, width: 6, height: 6)
            layer.cornerRadius = 3
            layer.backgroundColor = NSColor.white.cgColor
            layer.opacity = still ? [0.45, 0.7, 1][index] : 0.35
            if !still {
                let pulse = CABasicAnimation(keyPath: "opacity")
                pulse.fromValue = 0.3
                pulse.toValue = 1
                pulse.duration = 0.6
                pulse.autoreverses = true
                pulse.repeatCount = .infinity
                pulse.beginTime = CACurrentMediaTime() + Double(index) * 0.2
                pulse.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
                layer.add(pulse, forKey: "pulse")
            }
            view.layer?.addSublayer(layer)
        }
        return view
    }

    // MARK: Notes clock

    private func startNotesClock() {
        guard notesTimer == nil else { return }
        notesTicks = 0
        let timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.tickNotes() }
        }
        timer.tolerance = 0.2
        notesTimer = timer
    }

    private func stopNotesClock() {
        notesTimer?.invalidate()
        notesTimer = nil
        clock = nil
    }

    private func tickNotes() {
        guard let since = model.notesSince else { stopNotesClock(); return }
        clock?.stringValue = IslandModel.elapsed(Date().timeIntervalSince(since))
        notesTicks += 1
        // Notes can also stop from the hub or by themselves: check now and then, only while the clock shows.
        if notesTicks % 15 == 0 {
            checkRecording? { [weak self] recording in
                guard let self, !recording, self.model.notesSince == since else { return }
                self.notesEnded()
            }
        }
    }

    // MARK: Morphing

    /// Grows or shrinks the shape to `frame` with the app's ease-out curve. The window briefly covers both the old
    /// and new shapes, then fits the new one, so it never blocks clicks beside the island.
    private func morph(to target: CGRect?, radius: CGFloat, content view: NSView?, pill: Bool) {
        transition += 1
        let generation = transition
        let still = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        let old = content
        content = view

        guard let target else {
            // Nothing to show (pill mode at rest): fade out, then take the window away.
            NSAnimationContext.runAnimationGroup({ context in
                context.duration = Self.settle
                window.animator().alphaValue = 0
            }, completionHandler: { [weak self] in
                MainActor.assumeIsolated {
                    guard let self, self.transition == generation else { return }
                    self.window.orderOut(nil)
                    self.window.alphaValue = 1
                    old?.removeFromSuperview()
                    self.shownFrame = nil
                    // Back at rest after a pill: the notch (if this Mac has one) takes over again.
                    if self.shown == .idle, Self.notchScreen != nil { self.geometry = nil; self.refresh() }
                }
            })
            return
        }

        shape.layer?.backgroundColor = pill ? NSColor.clear.cgColor : NSColor.black.cgColor
        glass.isHidden = !pill
        glass.wantsLayer = true
        glass.layer?.cornerRadius = radius
        glass.layer?.cornerCurve = .continuous
        glass.layer?.masksToBounds = true
        shape.layer?.maskedCorners = pill
            ? [.layerMinXMinYCorner, .layerMaxXMinYCorner, .layerMinXMaxYCorner, .layerMaxXMaxYCorner]
            : [.layerMinXMinYCorner, .layerMaxXMinYCorner]  // bottom corners: the top is flush with the screen edge

        // Where the shape starts: what is showing now, or (appearing) the notch itself, or a narrow pill.
        let start: CGRect
        if let shownFrame, window.isVisible {
            start = shownFrame
        } else if pill {
            start = CGRect(x: target.midX - target.height / 2, y: target.minY, width: target.height, height: target.height)
        } else {
            start = geometry?.idle ?? target
        }
        let cover = start.union(target)
        window.setFrame(cover, display: false)
        shape.frame = start.offsetBy(dx: -cover.minX, dy: -cover.minY)
        let appearing = !window.isVisible
        if appearing {
            window.alphaValue = pill ? 0 : 1
            window.orderFrontRegardless()
        }

        if let view {
            // The content is laid out at its final size and revealed as the shape grows around it.
            view.frame.origin = NSPoint(x: (shape.frame.width - view.frame.width) / 2, y: shape.frame.height - view.frame.height)
            view.alphaValue = 0
            shape.addSubview(view)
        }

        let duration = still ? 0 : Self.morph
        if let layer = shape.layer {
            let corner = CABasicAnimation(keyPath: "cornerRadius")
            corner.fromValue = layer.cornerRadius
            corner.toValue = radius
            corner.duration = duration
            corner.timingFunction = Self.ease
            layer.cornerRadius = radius
            if duration > 0 { layer.add(corner, forKey: "cornerRadius") }
        }
        let final = target.offsetBy(dx: -cover.minX, dy: -cover.minY)
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = duration
            context.timingFunction = Self.ease
            context.allowsImplicitAnimation = true
            shape.animator().frame = final
            if let view { view.animator().frame.origin = .zero }
            old?.animator().alphaValue = 0
            if appearing && pill { window.animator().alphaValue = 1 }
        }, completionHandler: { [weak self] in
            MainActor.assumeIsolated {
                old?.removeFromSuperview()
                guard let self, self.transition == generation else { return }
                self.window.setFrame(target, display: true)
                self.shape.frame = NSRect(origin: .zero, size: target.size)
                view?.frame.origin = .zero
                self.window.invalidateShadow()
            }
        })
        // Content fades in as the shape settles, a beat behind it.
        if let view {
            let delay = still ? 0 : Self.morph * 0.45
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self, weak view] in
                guard let self, self.transition == generation, let view else { return }
                NSAnimationContext.runAnimationGroup { context in
                    context.duration = Self.settle
                    view.animator().alphaValue = 1
                }
            }
        }
        shownFrame = target
    }
}
