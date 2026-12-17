import AppKit
import CapyCore

/// The Capy that trails the pointer. It can be clicked (that opens the panel) but never takes focus.
private final class SpriteView: NSView {
    var onClick: (() -> Void)?
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) { onClick?() }
    override func hitTest(_ point: NSPoint) -> NSView? { frame.contains(point) ? self : nil }
}

/// The Active Overlay on the Mac, the counterpart of app/activeoverlay.py: when Preferences › Window mode is Active
/// Overlay, a small Capy follows the pointer, and the Capy shortcut (or a click on the Capy) opens a compact panel
/// beside it about the window under the pointer. Ask sends the point, that window's number and its app's process id
/// to /api/active-overlay/ask; the server checks the window is still in front at that point, reads only the control
/// there (Accessibility) and, for Ask, a picture of that window, then answers with the local model.
///
/// The panel never activates Capy, so the app you point at stays the active app throughout. The server tells this
/// companion that something changed through the control socket ("companion"), and it polls
/// /api/active-overlay/status while on, to follow locking and Settings.
@MainActor
final class ActiveCompanion: NSObject, NSWindowDelegate {
    private enum Mode { case hidden, follow, panel }

    private static let spriteSize: CGFloat = 44
    private static let panelWidth: CGFloat = 380

    private let client: HubClient
    private let sprite: NSPanel
    private let panel: MiniBarWindow
    private static let answerMaxHeight: CGFloat = 300

    /// What the panel's glass card holds; the card itself is rebuilt when Reduce Transparency changes.
    private let content = NSView()
    private let spriteView: SpriteView
    private let icon = NSImageView()
    private var spriteSurface: NSView?
    /// Reduce Transparency is on: plain materials and bordered buttons instead of Liquid Glass.
    private var solid = false
    private let header = NSTextField(labelWithString: "")
    /// The answer or step text: selectable, and scrolls inside the panel when it is long.
    private let message = NSTextView(usingTextLayoutManager: false)  // TextKit 1: measured with its layout manager
    private let messageScroll = NSScrollView()
    private var messageHeight: NSLayoutConstraint?
    private let entry = NSTextField()
    private let buttons = NSStackView()
    private let stack = NSStackView()

    /// Opens a view of the full hub (set by the app delegate).
    var openHub: ((String) -> Void)?

    private(set) var isEnabled = false
    private var mode = Mode.hidden
    private var locked = true
    private var aware = false
    private var lastCommand: Int?
    private var follow = CompanionFollow()
    /// Pointer monitors while following: the Capy moves on mouse events, so nothing runs while the pointer is still.
    private var monitors: [Any] = []
    /// Re-places the Capy when a hold-for-click ends, and looks up the window once the pointer rests.
    private var holdTimer: Timer?
    private var restTimer: Timer?
    private var rest = CompanionRest()
    /// The displays are asleep or another user's session is in front: no following and no polling.
    private var suspended = false
    private var statusTimer: Timer?
    private var statusEvery: TimeInterval = 0
    private var statusInFlight = false
    private var target: (x: Int, y: Int, window: Int, pid: Int, app: String)?
    private var candidate: (x: Int, y: Int, window: Int, pid: Int, app: String)?
    private var busy = false
    private var generation = 0
    /// The Do it task this panel started, while it runs.
    private var runID: String?
    private var pending: CompanionStep?
    private var pollTimer: Timer?

    init(client: HubClient) {
        self.client = client
        let size = Self.spriteSize
        sprite = NSPanel(contentRect: NSRect(x: 0, y: 0, width: size, height: size),
                         styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel = MiniBarWindow(contentRect: NSRect(x: 0, y: 0, width: Self.panelWidth, height: 120),
                              styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        spriteView = SpriteView(frame: NSRect(x: 0, y: 0, width: size, height: size))
        super.init()

        for window in [sprite, panel] as [NSPanel] {
            window.isFloatingPanel = true
            window.level = .statusBar
            window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
            window.hidesOnDeactivate = false
            window.isReleasedWhenClosed = false
            window.isOpaque = false
            window.backgroundColor = .clear
            window.hasShadow = true
            window.animationBehavior = .none
            window.sharingType = .none  // never in screenshots, screen sharing or Capy's own screen history
        }
        sprite.title = "Capy Space · Active Overlay"
        sprite.becomesKeyOnlyIfNeeded = true
        spriteView.onClick = { [weak self] in self?.openPanel() }
        icon.frame = spriteView.bounds.insetBy(dx: 7, dy: 7)
        icon.image = NSApp.applicationIconImage
        icon.imageScaling = .scaleProportionallyUpOrDown
        spriteView.addSubview(icon)
        spriteView.setAccessibilityRole(.button)
        spriteView.setAccessibilityLabel("Ask Capy about this window")
        sprite.contentView = spriteView

        panel.title = "Capy Space · Active Overlay"
        panel.delegate = self
        panel.onCancel = { [weak self] in self?.dismiss() }

        header.font = .systemFont(ofSize: 11, weight: .medium)
        header.textColor = .secondaryLabelColor
        header.lineBreakMode = .byTruncatingTail
        message.font = .systemFont(ofSize: 13)
        message.textColor = .labelColor
        message.isEditable = false
        message.isSelectable = true
        message.drawsBackground = false
        message.textContainerInset = .zero
        message.textContainer?.lineFragmentPadding = 0
        message.textContainer?.widthTracksTextView = true
        message.isVerticallyResizable = true
        message.isHorizontallyResizable = false
        message.autoresizingMask = [.width]
        message.frame = NSRect(x: 0, y: 0, width: Self.panelWidth - 28, height: 20)
        messageScroll.documentView = message
        messageScroll.drawsBackground = false
        messageScroll.borderType = .noBorder
        messageScroll.hasVerticalScroller = true
        messageScroll.autohidesScrollers = true
        messageScroll.scrollerStyle = .overlay
        entry.placeholderString = "Ask about this window"
        entry.font = .systemFont(ofSize: 14)
        entry.bezelStyle = .roundedBezel
        entry.target = self
        entry.action = #selector(entrySubmitted)
        entry.setAccessibilityLabel("Question about this window")
        buttons.orientation = .horizontal
        buttons.spacing = 6

        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)
        for view in [header, messageScroll, entry, buttons] { stack.addArrangedSubview(view) }
        stack.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(stack)
        let height = messageScroll.heightAnchor.constraint(equalToConstant: 20)
        messageHeight = height
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            stack.topAnchor.constraint(equalTo: content.topAnchor),
            stack.widthAnchor.constraint(equalToConstant: Self.panelWidth),
            header.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -28),
            messageScroll.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -28),
            height,
            entry.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -28),
        ])
        installSurfaces()
        NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.solid != NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency else { return }
                self.installSurfaces()
                self.fitPanel()
            }
        }

        let center = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.screensDidSleepNotification, NSWorkspace.sessionDidResignActiveNotification] {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.suspend(true) }
            }
        }
        for name in [NSWorkspace.screensDidWakeNotification, NSWorkspace.sessionDidBecomeActiveNotification] {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.suspend(false) }
            }
        }
    }

    // MARK: Look

    /// Liquid Glass on macOS 26 (the round disc behind the Capy, an 18 pt card for the panel), the HUD material on
    /// macOS 14 and 15, and the system's opaque version of that material with Reduce Transparency on.
    private func installSurfaces() {
        solid = NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency
        spriteSurface?.removeFromSuperview()
        let disc = Self.surface(cornerRadius: Self.spriteSize / 2, solid: solid, holding: nil)
        disc.frame = spriteView.bounds
        disc.autoresizingMask = [.width, .height]
        spriteView.addSubview(disc, positioned: .below, relativeTo: icon)
        spriteSurface = disc
        content.removeFromSuperview()
        panel.contentView = Self.surface(cornerRadius: 18, solid: solid, holding: content)
        for case let button as NSButton in buttons.arrangedSubviews { style(button) }
    }

    private static func surface(cornerRadius: CGFloat, solid: Bool, holding inner: NSView?) -> NSView {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *), !solid {
            let glass = NSGlassEffectView()
            glass.cornerRadius = cornerRadius
            if let inner {
                inner.autoresizingMask = [.width, .height]
                glass.contentView = inner
            }
            return glass
        }
        #endif
        let effect = NSVisualEffectView()
        effect.material = .hudWindow
        effect.blendingMode = .behindWindow
        effect.state = .active
        effect.wantsLayer = true
        effect.layer?.cornerRadius = cornerRadius
        effect.layer?.masksToBounds = true
        if let inner {
            inner.frame = effect.bounds
            inner.autoresizingMask = [.width, .height]
            effect.addSubview(inner)
        }
        return effect
    }

    private func style(_ button: NSButton) {
        button.bezelStyle = .push
        #if compiler(>=6.2)
        if #available(macOS 26.0, *), !solid { button.bezelStyle = .glass }
        #endif
    }

    /// Settings › Theme: light or dark for the Capy and the panel, else the system's appearance.
    private func applyTheme() {
        let theme = CompanionTheme.preference(config: try? Data(contentsOf: CapyPaths.current().config))
        let appearance = theme == "auto" ? nil : NSAppearance(named: theme == "dark" ? .darkAqua : .aqua)
        sprite.appearance = appearance
        panel.appearance = appearance
    }

    /// Asleep: hide the Capy and stop listening and polling. Awake: pick up where it was, and read the status.
    private func suspend(_ asleep: Bool) {
        guard asleep != suspended else { return }
        suspended = asleep
        if asleep {
            stopFollowing()
            sprite.orderOut(nil)
            statusTimer?.invalidate()
            statusTimer = nil
            statusEvery = 0
        } else if isEnabled {
            if mode == .follow { startFollowing() }
            schedulePolling()
            refresh()
        }
    }

    // MARK: State from the server

    /// Read the status now (on launch, when the server says something changed, and when it comes back).
    func refresh() {
        guard !statusInFlight else { return }
        statusInFlight = true
        client.call("/api/active-overlay/status") { [weak self] reply in
            guard let self else { return }
            self.statusInFlight = false
            self.apply(reply)
        }
    }

    private func apply(_ status: [String: Any]?) {
        let me = Int(ProcessInfo.processInfo.processIdentifier)
        guard let status, status["enabled"] as? Bool == true, status["helper_pid"] as? Int == me else {
            setEnabled(false)
            return
        }
        let nowLocked = status["locked"] as? Bool != false
        let nowAware = status["screen_aware"] as? Bool == true
        let first = !isEnabled
        setEnabled(true)
        if first || nowLocked != locked || nowAware != aware {
            locked = nowLocked
            aware = nowAware
            if mode == .panel && runID == nil && !busy { renderIdle() }
        }
        if let serial = status["command_id"] as? Int, serial != lastCommand {
            let command = status["command"] as? String
            let initial = lastCommand == nil
            lastCommand = serial
            if !initial && (command == "prompt" || command == "toggle") {
                if command == "toggle" && mode == .panel { dismiss() } else { openPanel() }
            }
        }
    }

    private func setEnabled(_ on: Bool) {
        guard on != isEnabled else { return }
        isEnabled = on
        if on {
            mode = .follow
            follow = CompanionFollow()
            applyTheme()
            startFollowing()
            schedulePolling()
        } else {
            statusTimer?.invalidate()
            statusTimer = nil
            statusEvery = 0
            stopFollowing()
            if let run = runID { stopRun(run) }
            runID = nil
            pending = nil
            pollTimer?.invalidate()
            pollTimer = nil
            busy = false
            generation += 1
            mode = .hidden
            target = nil
            sprite.orderOut(nil)
            panel.orderOut(nil)
        }
    }

    /// The safety-net status poll: often while the panel is open, rarely while following (see CompanionPolling).
    private func schedulePolling() {
        guard isEnabled, !suspended else { return }
        let (every, tolerance) = CompanionPolling.interval(panelOpen: mode == .panel)
        guard every != statusEvery || statusTimer == nil else { return }
        statusTimer?.invalidate()
        statusEvery = every
        let timer = Timer.scheduledTimer(withTimeInterval: every, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        timer.tolerance = tolerance
        statusTimer = timer
    }

    // MARK: Following the pointer

    private func startFollowing() {
        stopFollowing()
        guard !suspended else { return }
        let mask: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged]
        // Mouse events need no permission to watch (only key events would). The local monitor covers the pointer
        // over Capy's own windows, which the global one doesn't see.
        if let global = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] _ in
            MainActor.assumeIsolated { self?.pointerMoved() }
        }) { monitors.append(global) }
        if let local = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { [weak self] event in
            MainActor.assumeIsolated { self?.pointerMoved() }
            return event
        }) { monitors.append(local) }
        pointerMoved()
    }

    private func stopFollowing() {
        monitors.forEach(NSEvent.removeMonitor)
        monitors = []
        holdTimer?.invalidate()
        holdTimer = nil
        restTimer?.invalidate()
        restTimer = nil
        rest.reset()
    }

    private func pointerMoved() {
        track()
        guard mode == .follow, rest.moved(at: ProcessInfo.processInfo.systemUptime) else { return }
        scheduleRest(after: CompanionRest.restSeconds)
    }

    private func scheduleRest(after seconds: TimeInterval) {
        restTimer?.invalidate()
        let timer = Timer.scheduledTimer(withTimeInterval: seconds, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.restFired() }
        }
        timer.tolerance = 0.03
        restTimer = timer
    }

    /// The pointer has rested: note the window under it (unless it's on the Capy or heading for it).
    private func restFired() {
        restTimer = nil
        guard mode == .follow else { return }
        let now = ProcessInfo.processInfo.systemUptime
        switch rest.fire(at: now) {
        case .idle: break
        case .wait(let left): scheduleRest(after: left)
        case .lookUp:
            let mouse = NSEvent.mouseLocation
            if follow.holdEnds(after: now) == nil && !sprite.frame.contains(mouse) {
                candidate = windowAt(mouse)
            }
        }
    }

    private func track() {
        guard mode == .follow else { return }
        let mouse = NSEvent.mouseLocation
        guard let screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) }) else {
            sprite.orderOut(nil)
            return
        }
        let now = ProcessInfo.processInfo.systemUptime
        let (origin, _) = follow.place(point: mouse, area: screen.visibleFrame, size: Self.spriteSize, now: now)
        if sprite.frame.origin != origin || !sprite.isVisible {
            sprite.setFrameOrigin(origin)
            sprite.orderFrontRegardless()
        }
        // Holding still for a click: place it again when the hold ends, even if the pointer doesn't move.
        holdTimer?.invalidate()
        holdTimer = nil
        if let ends = follow.holdEnds(after: now) {
            let timer = Timer.scheduledTimer(withTimeInterval: ends - now + 0.01, repeats: false) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.holdTimer = nil
                    self?.track()
                }
            }
            timer.tolerance = 0.05
            holdTimer = timer
        }
    }

    /// The front-most normal window under the point that isn't Capy's own: window ids and process ids need no
    /// Screen Recording permission (titles would, and aren't read).
    private func windowAt(_ point: NSPoint) -> (x: Int, y: Int, window: Int, pid: Int, app: String)? {
        let mainHeight = NSScreen.screens.first?.frame.height ?? 0
        return windowAt(quartz: CompanionLayout.quartzPoint(point, mainScreenHeight: mainHeight))
    }

    private func windowAt(quartz q: CGPoint) -> (x: Int, y: Int, window: Int, pid: Int, app: String)? {
        let me = Int(ProcessInfo.processInfo.processIdentifier)
        let skip: Set<String> = ["Window Server", "Dock", "Control Center", "Notification Center", "SystemUIServer"]
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                as? [[String: Any]] else { return nil }
        for info in list {
            guard info[kCGWindowLayer as String] as? Int == 0,
                  let pid = info[kCGWindowOwnerPID as String] as? Int, pid != me,
                  !skip.contains(info[kCGWindowOwnerName as String] as? String ?? ""),
                  let number = info[kCGWindowNumber as String] as? Int,
                  let boundsInfo = info[kCGWindowBounds as String] as? NSDictionary,
                  let bounds = CGRect(dictionaryRepresentation: boundsInfo as CFDictionary),
                  bounds.contains(q) else { continue }
            let app = NSRunningApplication(processIdentifier: pid_t(pid))?.localizedName
                ?? info[kCGWindowOwnerName as String] as? String ?? "this app"
            return (Int(q.x.rounded(.down)), Int(q.y.rounded(.down)), number, pid, app)
        }
        return nil
    }

    /// The window under the target's point is still the target's window (the server checks again before it reads
    /// anything). Like `prepare` in app/activeoverlay.py, checked before a question, an approval or an answer is sent.
    private func targetStillThere() -> Bool {
        guard let target else { return false }
        let now = windowAt(quartz: CGPoint(x: target.x, y: target.y))
        return now?.window == target.window && now?.pid == target.pid
    }

    // MARK: The panel

    /// The Capy shortcut while Active Overlay is on.
    func togglePanel() {
        guard isEnabled else { return }
        if mode == .panel { dismiss() } else { openPanel() }
    }

    func openPanel() {
        guard isEnabled else { return }
        if mode == .panel {
            panel.makeKeyAndOrderFront(nil)
            return
        }
        if mode == .follow, !sprite.frame.contains(NSEvent.mouseLocation) {
            candidate = windowAt(NSEvent.mouseLocation)
        }
        stopFollowing()
        mode = .panel
        applyTheme()
        schedulePolling()
        refresh()  // locking and Settings, fresh for this panel
        generation += 1
        busy = false
        target = locked || !aware ? nil : candidate
        entry.stringValue = ""
        renderIdle()
        placePanel()
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(entry)
    }

    func dismiss() {
        guard mode == .panel else { return }
        if let run = runID { stopRun(run) }
        runID = nil
        pending = nil
        pollTimer?.invalidate()
        pollTimer = nil
        generation += 1
        busy = false
        target = nil
        panel.orderOut(nil)
        mode = isEnabled ? .follow : .hidden
        follow = CompanionFollow()
        if isEnabled {
            startFollowing()
            schedulePolling()
        }
    }

    func windowDidResignKey(_ notification: Notification) {
        let shown = generation
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.mode == .panel, self.generation == shown, !self.busy, self.runID == nil,
                      !self.panel.isKeyWindow else { return }
                self.dismiss()
            }
        }
    }

    private func renderIdle() {
        if locked {
            show(header: "Capy Space is locked", message: "Unlock to ask about the window under the pointer.",
                 input: false, actions: [("Unlock with Touch ID", #selector(unlockPressed), true)])
        } else if !aware {
            show(header: "Screen context is off", message: "Turn on screen context in Settings to ask about windows.",
                 input: false, actions: [("Open Settings", #selector(settingsPressed), true)])
        } else if let target {
            show(header: "About \(target.app)", message: "", input: true, actions: questionActions)
        } else {
            show(header: "No window here", message: "Press Esc, point at an app's window and open Capy again.",
                 input: false, actions: [("Open Capy Space", #selector(hubPressed), false)])
        }
    }

    private var questionActions: [(String, Selector, Bool)] {
        [("Ask", #selector(askPressed), true), ("Do it", #selector(doItPressed), false),
         ("Open Capy Space", #selector(hubPressed), false)]
    }

    private func show(header text: String, message body: String, input: Bool, placeholder: String = "Ask about this window",
                      actions: [(String, Selector, Bool)]) {
        header.stringValue = text
        entry.placeholderString = placeholder
        entry.setAccessibilityLabel(placeholder == "Your answer" ? "Your answer to Capy's question" : "Question about this window")
        setMessage(body)
        entry.isHidden = !input
        entry.isEnabled = input && !busy
        for view in buttons.arrangedSubviews {
            buttons.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
        for (title, action, primary) in actions {
            let button = NSButton(title: title, target: self, action: action)
            style(button)
            button.isEnabled = !busy
            if primary { button.bezelColor = .controlAccentColor }
            buttons.addArrangedSubview(button)
        }
        fitPanel()
    }

    /// The text grows the panel up to `answerMaxHeight`, then scrolls; a new text starts at the top.
    private func setMessage(_ text: String) {
        message.string = text
        messageScroll.isHidden = text.isEmpty
        guard !text.isEmpty, let container = message.textContainer, let layout = message.layoutManager else { return }
        message.frame.size.width = Self.panelWidth - 28
        layout.ensureLayout(for: container)
        let needed = ceil(layout.usedRect(for: container).height) + 2
        messageHeight?.constant = min(needed, Self.answerMaxHeight)
        message.scroll(.zero)
    }

    private func placePanel() {
        let anchor = mode == .panel && sprite.isVisible ? NSPoint(x: sprite.frame.midX, y: sprite.frame.midY)
                                                         : NSEvent.mouseLocation
        let screen = NSScreen.screens.first { NSMouseInRect(anchor, $0.frame, false) } ?? NSScreen.main
        let area = screen?.visibleFrame ?? .zero
        content.layoutSubtreeIfNeeded()
        let size = CGSize(width: Self.panelWidth, height: ceil(stack.fittingSize.height))
        let origin = CompanionLayout.anchored(point: anchor, area: area, size: size, gap: Self.spriteSize / 2 + 6)
        panel.setFrame(NSRect(origin: origin, size: size), display: true)
    }

    /// Keep the top edge where it is while the answer grows.
    private func fitPanel() {
        guard panel.isVisible else { return }
        content.layoutSubtreeIfNeeded()
        let height = ceil(stack.fittingSize.height)
        var frame = panel.frame
        let top = frame.maxY
        frame.size.height = height
        frame.origin.y = max((panel.screen?.visibleFrame.minY ?? 0), top - height)
        panel.setFrame(frame, display: true)
    }

    // MARK: Actions

    @objc private func askPressed() { send(.ask) }

    /// Return in the box: an answer when the agent asked a question, else a question about the window.
    @objc private func entrySubmitted() {
        if runID != nil {
            if pending?.kind == .question { answerPressed() }
            return
        }
        send(.ask)
    }
    @objc private func doItPressed() { send(.act) }

    private enum Kind: String { case ask, act }

    private func send(_ kind: Kind) {
        guard mode == .panel, !busy, runID == nil, !locked, aware, let target else { return }
        let question = entry.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !question.isEmpty else {
            show(header: "About \(target.app)", message: "Type a question first.", input: true, actions: questionActions)
            return
        }
        guard question.count <= 2000 else {
            show(header: "About \(target.app)", message: "Keep the question within 2,000 characters.", input: true,
                 actions: questionActions)
            return
        }
        guard targetStillThere() else {
            self.target = nil
            show(header: "The window changed",
                 message: "Another window is now where you pointed. Press Esc, point at the window you mean and open Capy again.", input: false,
                 actions: [("Open Capy Space", #selector(hubPressed), false)])
            return
        }
        busy = true
        generation += 1
        let current = generation
        show(header: "About \(target.app)",
             message: kind == .ask ? "Waiting for Capy to answer…" : "Starting the task…", input: true, actions: [])
        let body: [String: Any] = ["question": question, "x": target.x, "y": target.y,
                                   "hwnd": target.window, "pid": target.pid]
        client.call("/api/active-overlay/" + kind.rawValue, body: body, includeErrors: true, patient: true) { [weak self] reply in
            guard let self else { return }
            guard self.generation == current, self.mode == .panel else {
                // Closed while starting: don't leave a task running that nobody can see.
                if kind == .act, let run = reply?["run_id"] as? String { self.stopRun(run) }
                return
            }
            self.busy = false
            if reply?["locked"] as? Bool == true {
                self.locked = true
                self.target = nil
                self.renderIdle()
                return
            }
            if kind == .act, let run = reply?["run_id"] as? String, !run.isEmpty {
                self.runID = run
                self.entry.stringValue = ""
                self.applyAgent(reply ?? [:])
                return
            }
            let answer = reply?["answer"] as? String
            let text = answer.map(QuickAnswer.clean)
                ?? reply?["error"] as? String
                ?? "Capy Space could not be reached."
            self.entry.stringValue = ""
            self.show(header: "About \(target.app)", message: text, input: true,
                      actions: self.questionActions + [("Copy answer", #selector(self.copyPressed), false)])
            self.panel.makeFirstResponder(self.entry)
        }
    }

    // MARK: Do it

    /// The agent's state for our run: a step to approve, progress, or the end of the task.
    private func applyAgent(_ data: [String: Any]) {
        guard let run = runID, mode == .panel else { return }
        let app = target?.app ?? "this window"
        let state = data["state"] as? String ?? ""
        if data["run_id"] as? String != run {
            endRun("This overlay task is no longer active.")
        } else if data["outcome"] as? String != nil || !["thinking", "waiting", "acting"].contains(state) {
            endRun(data["summary"] as? String ?? "This task has ended.")
        } else if let step = CompanionStep(pending: data["pending"]) {
            if pending?.id == step.id {  // same card: leave the buttons (and a half-typed answer) alone
                schedulePoll()
                return
            }
            pending = step
            switch step.kind {
            case .question:
                entry.stringValue = ""
                show(header: "Capy asks", message: step.text, input: true, placeholder: "Your answer",
                     actions: [("Answer", #selector(answerPressed), true), ("Skip", #selector(skipPressed), false),
                               ("Stop", #selector(stopPressed), false)])
                panel.makeFirstResponder(entry)
            case .approval:
                var actions: [(String, Selector, Bool)] = []
                if step.canApprove { actions.append(("Approve", #selector(approvePressed), true)) }
                actions += [("Skip", #selector(skipPressed), false), ("Stop", #selector(stopPressed), false)]
                show(header: "Do it in \(app)", message: step.text, input: false, actions: actions)
            }
            schedulePoll()
        } else {
            pending = nil
            let text = ["thinking": "Planning the next step…", "waiting": "Waiting for the agent…",
                        "acting": "Performing the approved step…"][state] ?? "Waiting for the agent…"
            if message.string != text || buttons.arrangedSubviews.count != 1 {
                show(header: "Do it in \(app)", message: text, input: false, actions: [("Stop", #selector(stopPressed), false)])
            }
            schedulePoll()
        }
    }

    private func endRun(_ summary: String) {
        pollTimer?.invalidate()
        pollTimer = nil
        runID = nil
        pending = nil
        busy = false
        let app = target?.app ?? "this window"
        show(header: "Do it in \(app)", message: summary, input: target != nil,
             actions: target != nil ? questionActions : [("Open Capy Space", #selector(hubPressed), false)])
    }

    private func schedulePoll() {
        pollTimer?.invalidate()
        let current = generation
        pollTimer = Timer.scheduledTimer(withTimeInterval: 0.7, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.generation == current, self.runID != nil, !self.busy else { return }
                self.client.call("/api/agent/status") { [weak self] reply in
                    guard let self, self.generation == current, self.runID != nil, !self.busy else { return }
                    if let reply { self.applyAgent(reply) } else { self.schedulePoll() }
                }
            }
        }
    }

    @objc private func approvePressed() { decide(true) }
    @objc private func skipPressed() { decide(false) }
    @objc private func answerPressed() { decide(true, answer: entry.stringValue) }

    private func decide(_ approve: Bool, answer: String? = nil) {
        guard let run = runID, let step = pending, !busy else { return }
        guard let body = step.decision(run: run, approve: approve, answer: answer) else {
            if step.kind == .question { panel.makeFirstResponder(entry) }  // nothing typed yet
            return
        }
        // Approving or answering acts on the window under the point, so it must still be there. Skipping never does.
        // The card stays pending, so the next status poll doesn't bring the buttons back.
        if approve && !targetStillThere() {
            show(header: "The window changed", message:
                    "Nothing was sent: another window is now where you pointed. Stop the task and start again.",
                 input: false, actions: [("Stop", #selector(stopPressed), true)])
            return
        }
        busy = true
        pending = nil
        let current = generation
        let text = step.kind == .question ? (approve ? "Sending your answer…" : "Skipping the question…")
                                          : (approve ? "Performing the approved step…" : "Skipping…")
        show(header: header.stringValue, message: text, input: false, actions: [])
        client.call("/api/agent/decide", body: body, includeErrors: true, patient: true) { [weak self] reply in
            guard let self, self.generation == current else { return }
            self.busy = false
            if let reply, reply["run_id"] != nil { self.applyAgent(reply) } else { self.schedulePoll() }
        }
    }

    @objc private func stopPressed() {
        guard let run = runID else { return }
        stopRun(run)
        endRun("Task stopped.")
    }

    private func stopRun(_ run: String) {
        client.call("/api/agent/stop", body: ["run_id": run], includeErrors: true)
    }

    @objc private func copyPressed() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(message.string, forType: .string)
    }

    @objc private func unlockPressed() {
        let current = generation
        busy = true
        renderIdle()
        client.call("/api/unlock", body: [:], patient: true) { [weak self] reply in
            guard let self else { return }
            self.busy = false
            guard self.generation == current, self.mode == .panel else { return }
            if reply?["unlocked"] as? Bool == true {
                self.locked = false
                self.target = self.aware ? self.candidate : nil
            }
            self.renderIdle()
            self.refresh()
        }
    }

    @objc private func settingsPressed() {
        dismiss()
        openHub?("prefs")
    }

    @objc private func hubPressed() {
        dismiss()
        openHub?("home")
    }
}
