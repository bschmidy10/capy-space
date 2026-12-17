import AppKit

/// "Take meeting notes?" when a call app starts using the microphone: the Mac counterpart of the prompt Click to Do
/// shows on Windows (app/clicktodo.py, call_prompt). The server notices the call (app/meetings.py, CallWatcher, with
/// app/calls_mac.py) and sends "callprompt <App>" on the control socket; the answer goes back to /api/meetings/call.
/// The panel never takes focus from the call, goes away by itself after 75 seconds, and closes early when the call
/// ends or notes were started some other way.
@MainActor
final class CallPromptPanel: NSObject {
    private let client: HubClient
    private let panel: NSPanel
    private let title = NSTextField(labelWithString: "")
    private let body = NSTextField(wrappingLabelWithString:
        "Take meeting notes? Transcribed and summarized on this Mac. Nothing leaves it.\nNotes stop by themselves when the call ends.")
    private let take = NSButton(title: "Take notes", target: nil, action: nil)
    private let later = NSButton(title: "Not now", target: nil, action: nil)
    private let never = NSButton(title: "", target: nil, action: nil)
    private var app: String?
    private var shownAt = Date.distantPast
    private var timer: Timer?
    private var checking = false
    /// Called after "Take notes", with the app's name, so the menu bar can say notes are on.
    var onTake: ((String) -> Void)?
    /// When the notch island is on, the offer shows there instead of in this corner panel.
    weak var island: NotchIsland?

    init(client: HubClient) {
        self.client = client
        panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 400, height: 140),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        super.init()
        panel.title = "Capy Space Meeting notes"
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.becomesKeyOnlyIfNeeded = true
        panel.sharingType = .none  // keep it out of screen sharing and out of Capy's own screen history

        let glass = NSVisualEffectView()
        glass.material = .hudWindow
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.wantsLayer = true
        glass.layer?.cornerRadius = 14
        glass.layer?.masksToBounds = true

        title.font = .systemFont(ofSize: 13, weight: .semibold)
        title.lineBreakMode = .byTruncatingTail
        body.font = .systemFont(ofSize: 12)
        body.textColor = .secondaryLabelColor
        body.isSelectable = false
        for (button, action) in [(take, #selector(takeClicked)), (later, #selector(laterClicked)), (never, #selector(neverClicked))] {
            button.target = self
            button.action = action
            button.bezelStyle = .rounded
            button.controlSize = .regular
        }
        take.keyEquivalent = "\r"
        take.bezelColor = .controlAccentColor

        let buttons = NSStackView(views: [take, later, never])
        buttons.orientation = .horizontal
        buttons.spacing = 8
        let stack = NSStackView(views: [title, body, buttons])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6
        stack.setCustomSpacing(12, after: body)
        stack.edgeInsets = NSEdgeInsets(top: 14, left: 16, bottom: 14, right: 16)
        stack.translatesAutoresizingMaskIntoConstraints = false
        glass.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: glass.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: glass.trailingAnchor),
            stack.topAnchor.constraint(equalTo: glass.topAnchor),
            stack.bottomAnchor.constraint(equalTo: glass.bottomAnchor),
            body.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -32),
        ])
        panel.contentView = glass
    }

    var isShown: Bool { app != nil }
    var currentApp: String? { app }

    func show(app name: String) {
        app = name
        shownAt = Date()
        title.stringValue = "\(name) is using your microphone"
        never.title = "Never for \(name)"
        if let island, island.enabled {
            island.offerCall(app: name)
            startChecking()
            return
        }
        let size = panel.contentView?.fittingSize ?? NSSize(width: 400, height: 140)
        // Top right, under the menu bar, where macOS shows notifications.
        let screen = NSScreen.main ?? NSScreen.screens.first
        if let area = screen?.visibleFrame {
            let width = max(400, size.width)
            panel.setFrame(NSRect(x: area.maxX - width - 16, y: area.maxY - size.height - 12, width: width, height: size.height),
                           display: false)
        }
        panel.orderFrontRegardless()
        startChecking()
    }

    private func startChecking() {
        timer?.invalidate()
        let timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.check() }
        }
        timer.tolerance = 0.5
        self.timer = timer
    }

    func close() {
        timer?.invalidate()
        timer = nil
        app = nil
        panel.orderOut(nil)
        island?.endCallOffer()
    }

    /// "take", "later" or "never", from the island's buttons.
    func choose(_ choice: String) { answer(choice) }

    @objc private func takeClicked() { answer("take") }
    @objc private func laterClicked() { answer("later") }
    @objc private func neverClicked() { answer("never") }

    private func answer(_ choice: String) {
        guard let app else { return }
        close()
        client.call("/api/meetings/call", body: ["app": app, "choice": choice], includeErrors: true) { [weak self] reply in
            guard choice == "take" else { return }
            if reply?["recording"] as? Bool == true {
                self?.onTake?(app)
            } else {
                let alert = NSAlert()
                alert.messageText = "Couldn’t start meeting notes"
                alert.informativeText = reply?["error"] as? String
                    ?? "Check that Capy Space may use the microphone and Screen Recording in System Settings → Privacy & Security."
                alert.addButton(withTitle: "OK")
                NSApp.activate(ignoringOtherApps: true)
                alert.runModal()
            }
        }
    }

    /// Unanswered for 75 s, or the offer is gone from the server (the call ended, notes started from the hub or the
    /// menu): close it. Capy Space won't ask again during the same call.
    private func check() {
        guard let app, !checking else { return }
        if Date().timeIntervalSince(shownAt) > 75 { close(); return }
        checking = true
        client.call("/api/meetings/status") { [weak self] status in
            guard let self else { return }
            self.checking = false
            guard self.app == app, let status else { return }
            let prompt = (status["call"] as? [String: Any])?["prompt"] as? [String: Any]
            if status["recording"] as? Bool == true || prompt?["app"] as? String != app { self.close() }
        }
    }
}
