import AppKit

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

@MainActor
final class StatusPopover: NSObject, NSPopoverDelegate {
    private let client: HubClient
    private let popover = NSPopover()
    private let controller = NSViewController()
    private let history = NSTextField(labelWithString: "Checking screen history…")
    private let historyDetail = NSTextField(wrappingLabelWithString: "")
    private let lastSaved = NSTextField(labelWithString: "")
    private var contentStack: NSStackView?
    private var meetings: NSButton!
    private var images: NSButton!
    private let notice = NSTextField(wrappingLabelWithString: "")
    private var pause: NSButton!
    private var recordingSettings: NSButton!
    private var timer: Timer?
    private var refreshing = false
    private var status: CapyStatus?
    private var changingCapture = false
    private var generation = 0
    private var usesSolidBackground = false

    var open: ((String) -> Void)?
    var openImageJob: ((String) -> Void)?
    var showMenu: (() -> Void)?
    var checkForUpdates: (() -> Void)?
    var openRecordingSettings: (() -> Void)?
    var changeHistory: ((Bool, @escaping (String?) -> Void) -> Void)?

    var isShown: Bool { popover.isShown }

    init(client: HubClient) {
        self.client = client
        super.init()
        pause = makeButton("Pause history", #selector(toggleHistory))
        recordingSettings = makeButton("Open System Settings…", #selector(showRecordingSettings))
        recordingSettings.setAccessibilityLabel("Open Screen Recording Settings")
        meetings = makeButton("Meeting notes", #selector(openMeetings))
        images = makeButton("Image Creator", #selector(openImages))
        popover.behavior = .transient
        popover.delegate = self
        popover.contentViewController = controller
        history.font = .systemFont(ofSize: 13, weight: .medium)
        for label in [historyDetail, lastSaved, notice] {
            label.font = .systemFont(ofSize: 12)
            label.textColor = .secondaryLabelColor
        }
        historyDetail.preferredMaxLayoutWidth = 314
        notice.preferredMaxLayoutWidth = 314
        render()
    }

    func toggle(from button: NSStatusBarButton) {
        if isShown { close(); return }
        rebuildContent()
        notice.stringValue = ""
        render()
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
        style(recordingSettings)
        style(meetings)
        style(images)
        let title = NSTextField(labelWithString: "Capy Space")
        title.font = .systemFont(ofSize: 16, weight: .semibold)
        let more = makeButton("More…", #selector(openMenu))
        more.setAccessibilityLabel("More Capy Space commands")
        let header = NSStackView(views: [title, NSView(), more])
        header.distribution = .fill
        let historyActions = NSStackView(views: [pause, recordingSettings])
        let appActions = NSStackView(views: [makeButton("Open Capy Space", #selector(openCapy)),
                                           makeButton("Check for Updates…", #selector(openUpdater))])
        let build = NSTextField(labelWithString: AppBuild.installed.label)
        build.font = .systemFont(ofSize: 11)
        build.textColor = .secondaryLabelColor
        build.isHidden = build.stringValue.isEmpty
        let content = NSStackView(views: [header, history, historyDetail, lastSaved, historyActions, notice, meetings, images,
                                         appActions, build])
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
            content.widthAnchor.constraint(equalToConstant: 342),
            header.widthAnchor.constraint(equalTo: content.widthAnchor, constant: -28),
            historyDetail.widthAnchor.constraint(equalTo: header.widthAnchor),
            notice.widthAnchor.constraint(equalTo: header.widthAnchor)
        ])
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
        history.stringValue = value?.historyTitle ?? (isShown ? "Waiting for the local service…" : "Checking screen history…")
        historyDetail.stringValue = value?.historyDetail ?? ""
        historyDetail.isHidden = historyDetail.stringValue.isEmpty
        if let timestamp = value?.lastSaved {
            lastSaved.stringValue = "Last saved \(timestamp.formatted(date: .abbreviated, time: .shortened))"
        } else {
            lastSaved.stringValue = "No captures saved yet"
        }
        lastSaved.isHidden = value == nil
        let needsPermission = value?.needsRecordingPermission == true
        recordingSettings.isHidden = !needsPermission
        pause.title = value?.paused == true ? "Resume history" : "Pause history"
        pause.isHidden = needsPermission && value?.paused == true
        pause.isEnabled = !changingCapture && (value?.paused == false || value?.captureAvailable == true)
        notice.isHidden = notice.stringValue.isEmpty
        meetings.isHidden = value?.recording != true && (value?.meetingJobs ?? 0) == 0
        images.isHidden = value?.imageFailed != true && (value?.imageJobs ?? 0) == 0
        if value?.recording == true {
            meetings.title = "Open live meeting notes"
        } else if let count = value?.meetingJobs, count > 0 {
            meetings.title = "Open meeting notes (\(count) processing)"
        } else {
            meetings.title = "Meeting notes"
        }
        if value?.imageFailed == true {
            images.title = "Review failed image job"
        } else if let count = value?.imageJobs, count > 0 {
            images.title = count == 1 ? "Open active image job" : "Open image job (\(count) active)"
        } else {
            images.title = "Image Creator"
        }
        resize()
    }

    @objc private func toggleHistory() {
        guard let status, let changeHistory, !changingCapture else { return }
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

    @objc private func openCapy() { close(); open?("home") }
    @objc private func openMeetings() { close(); open?("meetings") }
    @objc private func openImages() {
        let job = status?.imageJob
        close()
        if let job { openImageJob?(job) } else { open?("create") }
    }
    @objc private func openMenu() { close(); showMenu?() }
    @objc private func openUpdater() { close(); checkForUpdates?() }
    @objc private func showRecordingSettings() { close(); openRecordingSettings?() }
}
