import AppKit

/// Live Captions on the Mac: a floating caption bar near the bottom of the screen, the counterpart of the Tk bar in
/// app/livecaptions.py. The server does the listening, recognition and translation (app/captions_mac.py); this panel
/// starts it when it opens, shows /api/captions/state four times a second while open, and stops it when it closes.
/// It never takes focus, follows you across Spaces and full-screen apps, and can be dragged anywhere.
@MainActor
final class CaptionPanel: NSObject {
    private let client: HubClient
    private let panel: NSPanel
    private let header = NSTextField(labelWithString: "")
    private let dot = NSTextField(labelWithString: "●")
    private let body = NSTextField(wrappingLabelWithString: "")
    private var timer: Timer?
    private var lastVersion = -1
    private var placed = false
    private var captureRequested = false
    private var changingCapture = false
    private var pollInFlight = false
    private var presentation = 0

    private(set) var isShown = false

    init(client: HubClient) {
        self.client = client
        panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 760, height: 150),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        super.init()

        panel.title = "Capy Space Live Captions"
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isMovableByWindowBackground = true
        panel.becomesKeyOnlyIfNeeded = true
        // Captions are a transcript: keep them out of Capy's own screen history and out of screenshots.
        panel.sharingType = .none

        let glass = NSVisualEffectView()
        glass.material = .hudWindow
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.wantsLayer = true
        glass.layer?.cornerRadius = 14
        glass.layer?.masksToBounds = true

        dot.font = .systemFont(ofSize: 10)
        dot.textColor = .secondaryLabelColor
        header.font = .systemFont(ofSize: 11)
        header.textColor = .secondaryLabelColor
        header.lineBreakMode = .byTruncatingTail
        body.maximumNumberOfLines = 6
        body.isSelectable = false
        body.lineBreakMode = .byWordWrapping

        let close = NSButton(title: "✕", target: self, action: #selector(closeClicked))
        close.isBordered = false
        close.font = .systemFont(ofSize: 11)
        close.contentTintColor = .secondaryLabelColor
        close.toolTip = "Stop captions"

        let top = NSStackView(views: [dot, header, NSView(), close])
        top.orientation = .horizontal
        top.spacing = 6
        let stack = NSStackView(views: [top, body])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6
        stack.edgeInsets = NSEdgeInsets(top: 10, left: 16, bottom: 14, right: 12)
        stack.translatesAutoresizingMaskIntoConstraints = false
        glass.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: glass.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: glass.trailingAnchor),
            stack.topAnchor.constraint(equalTo: glass.topAnchor),
            stack.bottomAnchor.constraint(lessThanOrEqualTo: glass.bottomAnchor),
            top.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -28),
            body.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -28),
        ])
        panel.contentView = glass
    }

    func toggle() {
        if isShown { hide() } else { show() }
    }

    func show() {
        guard !isShown else { return }
        isShown = true
        presentation += 1
        lastVersion = -1
        dot.textColor = .secondaryLabelColor
        place()
        render(["label": "Starting…", "lines": [], "partial": "", "hint": ""])
        panel.orderFrontRegardless()
        syncCapture()
    }

    func hide() {
        guard isShown else { return }
        isShown = false
        timer?.invalidate()
        timer = nil
        panel.orderOut(nil)
        syncCapture()
    }

    @objc private func closeClicked() { hide() }

    /// Serialize start and stop so a delayed start can never reach the service after its stop.
    private func syncCapture() {
        guard !changingCapture, captureRequested != isShown else { return }
        let start = isShown
        captureRequested = start
        changingCapture = true
        client.call(start ? "/api/captions/start" : "/api/captions/stop", body: [:]) { [weak self] reply in
            guard let self else { return }
            self.changingCapture = false
            if start && self.isShown {
                if let reply {
                    self.apply(reply)
                    let timer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
                        MainActor.assumeIsolated { self?.poll() }
                    }
                    timer.tolerance = 0.05
                    self.timer = timer
                } else {
                    self.render(["label": "Captions unavailable",
                                 "hint": "Capy Space's service isn't running, or Live Captions are off in Preferences.",
                                 "lines": [], "partial": ""])
                }
            }
            self.syncCapture()
        }
    }

    private func poll() {
        guard isShown, !pollInFlight else { return }
        let currentPresentation = presentation
        pollInFlight = true
        client.call("/api/captions/state") { [weak self] reply in
            guard let self else { return }
            self.pollInFlight = false
            guard self.isShown, self.presentation == currentPresentation, let reply else { return }
            self.apply(reply)
        }
    }

    private func apply(_ state: [String: Any]) {
        let version = state["version"] as? Int ?? 0
        if version == lastVersion && lastVersion >= 0 { return }
        lastVersion = version
        dot.textColor = (state["live"] as? Bool ?? false) ? .systemGreen : .secondaryLabelColor
        render(state)
    }

    /// Bottom centre of the screen with the pointer, the first time; after that, wherever you dragged it.
    private func place() {
        guard !placed else { return }
        placed = true
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main
        guard let area = screen?.visibleFrame else { return }
        let width = min(860, area.width * 0.62)
        panel.setFrame(NSRect(x: area.midX - width / 2, y: area.minY + 80, width: width, height: 150), display: false)
    }

    private func render(_ state: [String: Any]) {
        header.stringValue = state["label"] as? String ?? ""
        let text = NSMutableAttributedString()
        let main: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 22, weight: .medium),
                                                   .foregroundColor: NSColor.labelColor]
        let sub: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 14),
                                                  .foregroundColor: NSColor.secondaryLabelColor]
        let partial: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 22),
                                                      .foregroundColor: NSColor.secondaryLabelColor]
        func line(_ string: String, _ attributes: [NSAttributedString.Key: Any]) {
            if text.length > 0 { text.append(NSAttributedString(string: "\n")) }
            text.append(NSAttributedString(string: string, attributes: attributes))
        }
        for entry in state["lines"] as? [[String: Any]] ?? [] {
            if let value = entry["text"] as? String, !value.isEmpty { line(value, main) }
            if let value = entry["sub"] as? String, !value.isEmpty { line(value, sub) }
        }
        if let value = state["partial"] as? String, !value.isEmpty { line(value, partial) }
        if text.length == 0, let hint = state["hint"] as? String, !hint.isEmpty { line(hint, sub) }
        body.attributedStringValue = text
        let fitted = body.sizeThatFits(NSSize(width: panel.frame.width - 28, height: .greatestFiniteMagnitude))
        let height = max(70, min(260, fitted.height + 46))
        var frame = panel.frame
        if abs(frame.height - height) > 1 {
            frame.size.height = height  // grow upwards from the bottom edge, like the Windows bar
            panel.setFrame(frame, display: true)
        }
    }
}
