import AppKit

/// Hold ⌘ to talk: while Command is held, every screen dims and blurs slightly and a liquid-glass card shows your
/// words as you say them. Releasing Command hands the words to Ask Capy; any other key or click cancels. Windows,
/// the microphone and the recognizer exist only during a hold and are released right after it.
@MainActor
final class VoiceMode {
    /// The words to ask Capy, after Command was released.
    var onAsk: ((String) -> Void)?

    private let speech = SpeechCapture()
    private var veils: [NSPanel] = []
    private var card: VoiceCard?
    private var session = 0
    private var safety: Task<Void, Never>?
    private(set) var isListening = false

    private static let longestHold: TimeInterval = 120
    private static var still: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }

    func begin() {
        session += 1
        let current = session
        speech.cancel()
        show()
        do {
            try speech.start(onText: { [weak self] text in
                guard let self, self.session == current else { return }
                self.card?.showWords(text)
            }, onLevel: { [weak self] level in
                guard let self, self.session == current else { return }
                self.card?.level = level
            })
            isListening = true
            safety?.cancel()
            safety = Task { @MainActor [weak self] in
                try? await Task.sleep(for: .seconds(Self.longestHold))
                guard !Task.isCancelled, let self, self.session == current else { return }
                self.cancel()
            }
        } catch {
            isListening = false
            let message = (error as? SpeechCapture.Problem)?.message ?? error.localizedDescription
            card?.showNotice(message)
            dismiss(after: 3.2, session: current)
        }
    }

    /// Command came up: stop listening and ask Capy with what was heard.
    func finish() {
        guard isListening else { return }
        isListening = false
        safety?.cancel()
        let current = session
        card?.showSending()
        speech.finish { [weak self] text in
            guard let self, self.session == current else { return }
            let words = text.trimmingCharacters(in: .whitespacesAndNewlines)
            if words.isEmpty {
                self.card?.showNotice("Didn't catch that. Hold ⌘ and speak, then let go.")
                self.dismiss(after: 1.4, session: current)
                return
            }
            self.dismiss(after: 0, session: current)
            self.onAsk?(String(words.prefix(1000)))
        }
    }

    /// Another key or a click: drop what was heard.
    func cancel() {
        guard isListening || card != nil else { return }
        isListening = false
        safety?.cancel()
        speech.cancel()
        dismiss(after: 0, session: session)
    }

    // MARK: Windows

    private func show() {
        if card != nil { tearDown() }
        let mouse = NSEvent.mouseLocation
        let screens = NSScreen.screens
        let active = screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main ?? screens.first
        veils = screens.map { Self.veil(for: $0) }
        let card = VoiceCard()
        if let active { card.place(on: active) }
        self.card = card
        for veil in veils { veil.orderFrontRegardless() }
        card.panel.orderFrontRegardless()
        fade(in: true, duration: 0.18)
    }

    private func dismiss(after delay: TimeInterval, session current: Int) {
        Task { @MainActor [weak self] in
            if delay > 0 { try? await Task.sleep(for: .seconds(delay)) }
            guard let self, self.session == current, !self.isListening, self.card != nil else { return }
            self.session += 1
            let ending = self.session
            self.fade(in: false, duration: 0.2)
            try? await Task.sleep(for: .milliseconds(220))
            guard self.session == ending else { return }
            self.tearDown()
        }
    }

    private func fade(in visible: Bool, duration: TimeInterval) {
        let windows = veils + (card.map { [$0.panel] } ?? [])
        if visible { windows.forEach { $0.alphaValue = 0 } }
        NSAnimationContext.runAnimationGroup { context in
            context.duration = Self.still ? 0 : duration
            context.timingFunction = CAMediaTimingFunction(name: visible ? .easeOut : .easeIn)
            windows.forEach { $0.animator().alphaValue = visible ? 1 : 0 }
        }
    }

    private func tearDown() {
        veils.forEach { $0.orderOut(nil) }
        veils = []
        card?.panel.orderOut(nil)
        card = nil
    }

    /// The dimmed, softly blurred layer over one screen. It never takes clicks or focus and stays out of captures.
    private static func veil(for screen: NSScreen) -> NSPanel {
        let panel = NSPanel(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false, screen: screen)
        panel.setFrame(screen.frame, display: false)
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.ignoresMouseEvents = true
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.isReleasedWhenClosed = false
        panel.animationBehavior = .none
        panel.sharingType = .none

        let root = NSView(frame: NSRect(origin: .zero, size: screen.frame.size))
        root.wantsLayer = true
        if !NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency {
            let blur = NSVisualEffectView(frame: root.bounds)
            blur.material = .fullScreenUI
            blur.blendingMode = .behindWindow
            blur.state = .active
            blur.autoresizingMask = [.width, .height]
            blur.alphaValue = 0.5  // a slight blur: the screen stays readable behind it
            root.addSubview(blur)
        }
        let dim = NSView(frame: root.bounds)
        dim.wantsLayer = true
        dim.layer?.backgroundColor = NSColor.black.withAlphaComponent(0.22).cgColor
        dim.autoresizingMask = [.width, .height]
        root.addSubview(dim)
        panel.contentView = root
        return panel
    }
}

/// The floating card that shows what you're saying: Liquid Glass on macOS 26, a HUD blur before it, and a solid
/// background with Reduce Transparency.
@MainActor
private final class VoiceCard {
    let panel: NSPanel
    private let content = NSStackView()
    private let meter = LevelMeter()
    private let status = NSTextField(labelWithString: "Listening")
    private let words = NSTextField(wrappingLabelWithString: "")
    private let hint = NSTextField(labelWithString: "Release ⌘ to ask Capy · any other key cancels")
    private var width: CGFloat = 640

    var level: Float {
        get { meter.level }
        set { meter.level = newValue }
    }

    init() {
        panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 640, height: 160),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 1)
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.ignoresMouseEvents = true
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isReleasedWhenClosed = false
        panel.animationBehavior = .none
        panel.sharingType = .none  // a transcript: keep it out of screenshots and Capy's own history

        status.font = .systemFont(ofSize: 13, weight: .semibold)
        status.textColor = .secondaryLabelColor
        let top = NSStackView(views: [meter, status])
        top.orientation = .horizontal
        top.spacing = 8
        top.alignment = .centerY

        words.font = .systemFont(ofSize: 26, weight: .medium)
        words.textColor = .labelColor
        words.maximumNumberOfLines = 4
        words.lineBreakMode = .byWordWrapping
        words.isSelectable = false
        words.stringValue = "Say something…"
        words.textColor = .tertiaryLabelColor
        words.setAccessibilityLabel("What Capy heard")

        hint.font = .systemFont(ofSize: 12)
        hint.textColor = .secondaryLabelColor

        content.setViews([top, words, hint], in: .top)
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 10
        content.edgeInsets = NSEdgeInsets(top: 18, left: 24, bottom: 18, right: 24)

        let solid = NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency
        let surface: NSView
        #if compiler(>=6.2)
        if #available(macOS 26.0, *), !solid {
            let glass = NSGlassEffectView()
            glass.cornerRadius = 28
            glass.contentView = content
            surface = glass
        } else {
            surface = Self.fallbackSurface(content, solid: solid)
        }
        #else
        surface = Self.fallbackSurface(content, solid: solid)
        #endif
        panel.contentView = surface
        surface.setAccessibilityElement(true)
        surface.setAccessibilityRole(.group)
        surface.setAccessibilityLabel("Capy voice mode")
    }

    private static func fallbackSurface(_ content: NSView, solid: Bool) -> NSView {
        let view: NSView
        if solid {
            view = NSView()
            view.wantsLayer = true
            view.layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
        } else {
            let blur = NSVisualEffectView()
            blur.material = .hudWindow
            blur.blendingMode = .behindWindow
            blur.state = .active
            view = blur
        }
        view.wantsLayer = true
        view.layer?.cornerRadius = 24
        view.layer?.cornerCurve = .continuous
        view.layer?.masksToBounds = true
        content.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(content)
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            content.topAnchor.constraint(equalTo: view.topAnchor),
            content.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])
        return view
    }

    /// Centred, a little below the middle of the screen with the pointer.
    func place(on screen: NSScreen) {
        let area = screen.visibleFrame
        width = min(680, area.width * 0.7)
        let height = fittedHeight()
        panel.setFrame(NSRect(x: area.midX - width / 2, y: area.minY + area.height * 0.3, width: width, height: height),
                       display: false)
    }

    func showWords(_ text: String) {
        // Keep the newest words in view: long dictation shows its tail.
        let tail = text.count > 220 ? "…" + String(text.suffix(218)) : text
        words.textColor = .labelColor
        words.stringValue = tail
        resize()
    }

    func showSending() {
        status.stringValue = "Asking Capy…"
        meter.level = 0
        hint.stringValue = ""
        hint.isHidden = true
        resize()
    }

    func showNotice(_ message: String) {
        status.stringValue = "Voice mode"
        meter.isHidden = true
        words.font = .systemFont(ofSize: 17, weight: .regular)
        words.textColor = .labelColor
        words.stringValue = message
        hint.isHidden = true
        resize()
    }

    private func fittedHeight() -> CGFloat {
        let inner = width - 48
        words.preferredMaxLayoutWidth = inner
        let wordsHeight = words.sizeThatFits(NSSize(width: inner, height: .greatestFiniteMagnitude)).height
        let hintHeight: CGFloat = hint.isHidden ? 0 : 16 + 10
        return ceil(18 + 18 + 10 + wordsHeight + hintHeight + 18)
    }

    private func resize() {
        let height = fittedHeight()
        var frame = panel.frame
        guard abs(frame.height - height) > 1 else { return }
        frame.origin.y -= (height - frame.height) / 2  // grow from the middle
        frame.size.height = height
        panel.setFrame(frame, display: true)
    }
}

/// Five bars that follow the microphone level. Updated only while listening; no timers of its own.
@MainActor
private final class LevelMeter: NSView {
    private let bars: [CALayer]
    private static let weights: [CGFloat] = [0.55, 0.85, 1, 0.8, 0.6]

    var level: Float = 0 {
        didSet { update() }
    }

    init() {
        bars = Self.weights.map { _ in CALayer() }
        super.init(frame: NSRect(x: 0, y: 0, width: 26, height: 16))
        wantsLayer = true
        for (index, bar) in bars.enumerated() {
            bar.backgroundColor = NSColor.controlAccentColor.cgColor
            bar.cornerRadius = 1.5
            bar.frame = CGRect(x: CGFloat(index) * 5.5, y: 6.5, width: 3, height: 3)
            layer?.addSublayer(bar)
        }
        translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            widthAnchor.constraint(equalToConstant: 26),
            heightAnchor.constraint(equalToConstant: 16),
        ])
        setAccessibilityElement(false)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { nil }

    private func update() {
        CATransaction.begin()
        CATransaction.setAnimationDuration(0.08)
        for (index, bar) in bars.enumerated() {
            let height = max(3, min(16, 3 + CGFloat(level) * 13 * Self.weights[index]))
            bar.frame = CGRect(x: CGFloat(index) * 5.5, y: (16 - height) / 2, width: 3, height: height)
        }
        CATransaction.commit()
    }
}
