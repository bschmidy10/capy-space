import AppKit

struct CapyStatus {
    let paused: Bool
    let captureAvailable: Bool
    let recording: Bool
    let meetingJobs: Int
    let imageJobs: Int

    init?(_ reply: [String: Any]?) {
        guard let reply, let paused = reply["paused"] as? Bool else { return nil }
        self.paused = paused
        captureAvailable = reply["capture_available"] as? Bool ?? false
        recording = reply["recording"] as? Bool ?? false
        meetingJobs = reply["meeting_jobs"] as? Int ?? 0
        imageJobs = reply["image_jobs"] as? Int ?? 0
    }
}

@MainActor
final class StatusPopover: NSObject, NSPopoverDelegate {
    private let client: HubClient
    private let popover = NSPopover()
    private let controller = NSViewController()
    private let history = NSTextField(labelWithString: "Checking screen history…")
    private let meetings = NSTextField(labelWithString: "")
    private let images = NSTextField(labelWithString: "")
    private let notice = NSTextField(wrappingLabelWithString: "")
    private var pause: NSButton!
    private var timer: Timer?
    private var refreshing = false
    private var status: CapyStatus?
    private var changingCapture = false
    private var generation = 0
    private var usesSolidBackground = false

    var open: ((String) -> Void)?
    var showMenu: (() -> Void)?
    var changeHistory: ((Bool, @escaping (Bool) -> Void) -> Void)?

    var isShown: Bool { popover.isShown }

    init(client: HubClient) {
        self.client = client
        super.init()
        pause = makeButton("Pause history", #selector(toggleHistory))
        popover.behavior = .transient
        popover.delegate = self
        popover.contentViewController = controller
        for label in [history, meetings, images] { label.font = .systemFont(ofSize: 13) }
        notice.font = .systemFont(ofSize: 12)
        notice.textColor = .secondaryLabelColor
        render()
    }

    func toggle(from button: NSStatusBarButton) {
        if isShown { close(); return }
        rebuildContent()
        notice.stringValue = ""
        popover.animates = !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        popover.contentViewController?.view.window?.sharingType = .none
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
        render()
    }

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

    private func rebuildContent() {
        usesSolidBackground = NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency
        style(pause)
        let title = NSTextField(labelWithString: "Capy Space")
        title.font = .systemFont(ofSize: 16, weight: .semibold)
        let more = makeButton("More…", #selector(openMenu))
        more.setAccessibilityLabel("More Capy Space commands")
        let header = NSStackView(views: [title, NSView(), more])
        header.distribution = .fill
        let shortcuts = NSStackView(views: [makeButton("Ask Capy", #selector(openCapy)),
                                            makeButton("Meeting notes", #selector(openMeetings)),
                                            makeButton("Image Creator", #selector(openImages))])
        shortcuts.distribution = .fillProportionally
        let historyRow = NSStackView(views: [history, NSView(), pause])
        historyRow.distribution = .fill
        let content = NSStackView(views: [header, historyRow, meetings, images, notice, shortcuts])
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 8
        content.edgeInsets = NSEdgeInsets(top: 14, left: 14, bottom: 14, right: 14)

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
        NSLayoutConstraint.activate([
            surface.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 4),
            surface.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -4),
            surface.topAnchor.constraint(equalTo: container.topAnchor, constant: 4),
            surface.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -4),
            header.widthAnchor.constraint(equalTo: content.widthAnchor, constant: -28),
            historyRow.widthAnchor.constraint(equalTo: header.widthAnchor),
            notice.widthAnchor.constraint(equalTo: header.widthAnchor)
        ])
        controller.view = container
        popover.contentSize = NSSize(width: 350, height: 186)
    }

    private func refresh() {
        guard isShown, !refreshing, !changingCapture else { return }
        if usesSolidBackground != NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency { rebuildContent() }
        refreshing = true
        let request = generation
        client.call("/api/native/status") { [weak self] reply in
            guard let self, self.isShown, request == self.generation else { return }
            self.refreshing = false
            self.status = CapyStatus(reply)
            self.render()
        }
    }

    private func render() {
        let value = status
        history.stringValue = value.map {
            if $0.paused { return "Screen history paused" }
            return $0.captureAvailable ? "Screen history on" : "Screen recording unavailable"
        } ?? (isShown ? "Waiting for the local service…" : "Checking screen history…")
        pause.title = value?.paused == true ? "Resume history" : "Pause history"
        pause.isEnabled = !changingCapture && (value?.captureAvailable == true || value?.paused == true)
        meetings.stringValue = value.map {
            if $0.recording { return "Taking meeting notes" }
            return $0.meetingJobs > 0 ? "Writing \($0.meetingJobs) meeting notes" : "No meeting recording"
        } ?? ""
        images.stringValue = value.map { $0.imageJobs == 0 ? "No image jobs" : "\($0.imageJobs) active image \($0.imageJobs == 1 ? "job" : "jobs")" } ?? ""
    }

    @objc private func toggleHistory() {
        guard let status, let changeHistory, !changingCapture else { return }
        generation += 1
        refreshing = false
        changingCapture = true
        render()
        notice.stringValue = ""
        changeHistory(!status.paused) { [weak self] success in
            guard let self else { return }
            self.changingCapture = false
            if !success { self.notice.stringValue = "Couldn’t change screen history." }
            self.render()
            self.refresh()
        }
    }

    @objc private func openCapy() { close(); open?("home") }
    @objc private func openMeetings() { close(); open?("meetings") }
    @objc private func openImages() { close(); open?("create") }
    @objc private func openMenu() { close(); showMenu?() }
}
