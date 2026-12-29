import AppKit
import CapyCore
import CoreImage
import ScreenCaptureKit
import Vision
import UniformTypeIdentifiers

/// Capy Screenshot on the Mac, the counterpart of app/shotwin.py on Windows (Shottr-style):
///
/// * ⇧⌘S (`mac_screenshot_hotkey`) freezes the screen under the pointer. Drag an area, press Space to pick a window
///   (captured on its own, without what covers it), or Return for the whole screen. A loupe shows the pixels, the
///   position and the color under the pointer; C copies that color, arrow keys move the pointer by one point.
/// * ⇧⌘1 (Toolbox "screenshot.full") captures the whole screen under the pointer straight away, ⌃⌥⌘O
///   ("screenshot.text") copies the text and QR codes in an area or window, and ⌃` ("screenshot.last") reopens the
///   last shot in the editor. These and ⇧⌘S are Shottr's keys.
/// * ⌃⌥R (`mac_scrollshot_hotkey`, off unless chosen) asks for an area, then captures it while you scroll (or press Auto-scroll), and
///   the hub joins the frames into one tall shot (/api/shots/stitch, app/shots.py).
/// * Every shot is copied, saved to the Screenshots folder and listed in clipboard history (/api/shots/save). A
///   small preview in the corner offers Edit, Pin and Copy text, and goes away by itself.
/// * The editor marks shots up with arrows, boxes, highlights, blur, text, numbered steps and measurements, picks
///   colors, and copies, saves or pins the result. A pinned shot floats above every app until closed.
///
/// Capy's own windows are left out of every capture, and none of them is shared on screen.
@MainActor
final class ScreenshotTool {
    private var recent = [ShotDocument]()
    private var historyGeneration = 0
    private var pendingCapture: Task<Void, Never>?
    private var sessionObserver: NSObjectProtocol?

    private func remember(_ item: ShotDocument) {
        recent.removeAll { $0.id == item.id }
        recent.insert(item, at: 0)
        while recent.count > 8 || recent.reduce(0, { $0 + $1.cost }) > 160_000_000 { recent.removeLast() }
    }

    func historyMenu() -> NSMenu {
        let menu = NSMenu()
        func add(_ title: String, _ selector: Selector) -> NSMenuItem {
            let item = NSMenuItem(title: title, action: selector, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
            return item
        }
        _ = add("Edit Image from Clipboard…", #selector(importPasteboard))
        _ = add(pendingCapture == nil ? "Capture in 5 Seconds" : "Cancel Delayed Capture", #selector(delayedCapture))
        menu.addItem(.separator())
        if recent.isEmpty { menu.addItem(withTitle: "No Recent Screenshots", action: nil, keyEquivalent: "") }
        for item in recent {
            let when = DateFormatter.localizedString(from: item.date, dateStyle: .none, timeStyle: .medium)
            let name = "\(when) · \(item.image.width) × \(item.image.height) · \(item.marks.count) marks"
            add(name, #selector(reopen(_:))).representedObject = item.id
        }
        if !recent.isEmpty {
            menu.addItem(.separator())
            _ = add("Clear Recent Screenshots", #selector(forgetRecent))
        }
        return menu
    }

    @objc private func delayedCapture() {
        if let pendingCapture { pendingCapture.cancel(); self.pendingCapture = nil; return }
        pendingCapture = Task { @MainActor [weak self] in
            do { try await Task.sleep(nanoseconds: 5_000_000_000) } catch { return }
            self?.pendingCapture = nil
            self?.capture()
        }
    }

    @objc private func importPasteboard() {
        let board = NSPasteboard.general
        guard let data = board.data(forType: .png) ?? board.data(forType: .tiff),
              data.count <= 64_000_000, let rep = NSBitmapImageRep(data: data),
              let image = rep.cgImage, ShotGeometry.safeSize(ShotStudio.size(image)) else {
            let alert = NSAlert()
            alert.messageText = "Copy a PNG or TIFF image first."
            alert.runModal()
            return
        }
        edit(image, scale: 1)
    }

    @objc private func forgetRecent() {
        historyGeneration += 1
        recent.removeAll()
        pendingCapture?.cancel()
        pendingCapture = nil
    }

    @objc private func reopen(_ sender: NSMenuItem) {
        guard let id = sender.representedObject as? UUID, let doc = recent.first(where: { $0.id == id }) else { return }
        openSaved(doc)
    }

    /// ⌃` (Shottr's "Show Shottr"): the last shot in the editor, or a beep when there is none.
    func showLast() {
        guard let doc = recent.first else { return NSSound.beep() }
        openSaved(doc)
    }

    private func openSaved(_ doc: ShotDocument) {
        let id = doc.id
        guard let clip = doc.clipID else { return }
        Task {
            let page = await client.request("/api/clips/manager?id=\(clip)", includeErrors: true)
            guard self.recent.contains(where: { $0.id == id }) else { return }
            guard let items = page?["items"] as? [[String: Any]], items.first?["id"] as? Int == clip else {
                if page?["items"] != nil { self.recent.removeAll { $0.id == id } }
                let alert = NSAlert()
                alert.messageText = page?["locked"] as? Bool == true ? "Unlock Clipboard in Capy Space first." : "Screenshot unavailable."
                alert.runModal()
                return
            }
            self.edit(doc.image, scale: doc.scale, saved: doc)
        }
    }

    private let client: HubClient
    private var overlay: NSWindow?
    private var keyMonitor: Any?
    private var previousApp: NSRunningApplication?
    private var opening = false
    private var preview: ShotPreviewPanel?
    private var scroller: ScrollCapture?
    private var editors: [ShotEditorWindow] = []
    private var pins: [PinnedShotPanel] = []
    var onNeedsPermission: (() -> Void)?
    var log: ((String) -> Void)?
    /// The Take Screenshot action (Shortcuts, Spotlight, Siri) waiting for this capture's result.
    private var shortcutWaiter: CheckedContinuation<ShortcutShot, Never>?

    /// What a capture started by the Take Screenshot action hands back.
    enum ShortcutShot {
        case image(Data)
        /// Capy Shield is on: the shot was saved, but not handed to another app (as it isn't copied either).
        case shielded
        case cancelled
    }

    init(client: HubClient) {
        self.client = client
        sessionObserver = NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.sessionDidResignActiveNotification,
            object: nil, queue: .main) { [weak self] _ in Task { @MainActor in self?.forgetRecent() } }
    }

    var isBusy: Bool { overlay != nil || opening || scroller != nil }

    // MARK: Capture

    /// The whole screen under the pointer straight away (⇧⌘1), saved, copied and previewed like any other shot.
    func captureFullScreen() {
        guard !isBusy else { return }
        captureWholeScreen()
    }

    /// `readText`: the area or window picked is read instead of saved, and its text (and QR codes) copied (⌃⌥⌘O).
    func capture(scrolling: Bool = false, readText: Bool = false) {
        guard !isBusy else { return }
        let mouse = NSEvent.mouseLocation
        guard let screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) }) ?? NSScreen.main else {
            return resolveShortcut(.cancelled)
        }
        opening = true
        previousApp = NSWorkspace.shared.frontmostApplication
        preview?.close()
        Task {
            defer { opening = false }
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
                let image = try await Self.captureDisplay(screen, content: content)
                let windows = Self.windows(on: screen, content: content)
                present(image: image, on: screen, windows: windows, scrolling: scrolling, readText: readText)
            } catch {
                log?("Screenshot: capture failed: \(error.localizedDescription)")
                if CGPreflightScreenCaptureAccess() { NSSound.beep() } else { onNeedsPermission?() }
                resolveShortcut(.cancelled)
            }
        }
    }

    /// The Take Screenshot action: an area, window or scrolling shot picked as usual, or the whole screen under the
    /// pointer straight away. Waits for the shot (saved, copied and previewed like any other) and hands back its PNG.
    func captureForShortcut(scrolling: Bool = false, wholeScreen: Bool = false) async -> ShortcutShot {
        guard !isBusy, shortcutWaiter == nil else { return .cancelled }
        return await withCheckedContinuation { waiter in
            shortcutWaiter = waiter
            if wholeScreen { captureWholeScreen() } else { capture(scrolling: scrolling) }
        }
    }

    private func resolveShortcut(_ shot: ShortcutShot) {
        shortcutWaiter?.resume(returning: shot)
        shortcutWaiter = nil
    }

    private func captureWholeScreen() {
        let mouse = NSEvent.mouseLocation
        guard let screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) }) ?? NSScreen.main else {
            return resolveShortcut(.cancelled)
        }
        opening = true
        preview?.close()
        Task {
            defer { opening = false }
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
                finish(try await Self.captureDisplay(screen, content: content), source: "screen", scale: screen.backingScaleFactor)
            } catch {
                log?("Screenshot: capture failed: \(error.localizedDescription)")
                if !CGPreflightScreenCaptureAccess() { onNeedsPermission?() }
                resolveShortcut(.cancelled)
            }
        }
    }

    private func present(image: CGImage, on screen: NSScreen, windows: [ShotWindow], scrolling: Bool, readText: Bool = false) {
        let window = ClickToDoWindow(contentRect: screen.frame, styleMask: [.borderless], backing: .buffered, defer: false)
        window.level = .statusBar
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        window.isReleasedWhenClosed = false
        window.sharingType = .none
        window.backgroundColor = .black
        window.hasShadow = false
        let view = CaptureView(frame: NSRect(origin: .zero, size: screen.frame.size), image: image, screen: screen,
                               windows: windows, scrolling: scrolling, readText: readText)
        view.onCancel = { [weak self] in
            self?.closeOverlay(restoreFocus: true)
            self?.resolveShortcut(.cancelled)
        }
        view.onRegion = { [weak self, weak view] rect, source in
            guard let self, let view else { return }
            self.closeOverlay(restoreFocus: true)
            if scrolling {
                self.startScrolling(rect: rect, on: screen)
            } else if readText, let crop = image.cropping(to: view.pixels(rect).integral) {
                self.readText(crop, scale: screen.backingScaleFactor)
            } else if let crop = image.cropping(to: view.pixels(rect).integral) {
                self.finish(crop, source: source, scale: screen.backingScaleFactor)
            } else {
                self.resolveShortcut(.cancelled)
            }
        }
        view.onWindow = { [weak self, weak view] shot in
            guard let self, let view else { return }
            self.closeOverlay(restoreFocus: true)
            if readText {
                if let crop = image.cropping(to: view.pixels(shot.rect).integral) { self.readText(crop, scale: screen.backingScaleFactor) }
                return
            }
            Task { await self.captureWindow(shot, scale: screen.backingScaleFactor, fallback: image, view: view) }
        }
        view.onCopyColor = { hex in
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(hex, forType: .string)
        }
        window.contentView = view
        window.setFrame(screen.frame, display: true)
        overlay = window
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard event.keyCode == 53 else { return event }  // Escape
            let closed = MainActor.assumeIsolated { () -> Bool in
                guard let self, self.overlay != nil else { return false }
                self.closeOverlay(restoreFocus: true)
                self.resolveShortcut(.cancelled)
                return true
            }
            return closed ? nil : event
        }
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(view)
        NSCursor.crosshair.set()
    }

    private func closeOverlay(restoreFocus: Bool) {
        if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
        keyMonitor = nil
        overlay?.orderOut(nil)
        overlay = nil
        NSCursor.arrow.set()
        if restoreFocus, let previousApp, !previousApp.isTerminated { previousApp.activate() }
        previousApp = nil
    }

    /// A window on its own, without what covers it and without its shadow. Falls back to the frozen screen's pixels.
    private func captureWindow(_ shot: ShotWindow, scale: CGFloat, fallback: CGImage, view: CaptureView) async {
        do {
            let filter = SCContentFilter(desktopIndependentWindow: shot.window)
            let configuration = SCStreamConfiguration()
            configuration.width = Int(shot.window.frame.width * scale)
            configuration.height = Int(shot.window.frame.height * scale)
            configuration.showsCursor = false
            configuration.ignoreShadowsSingleWindow = true
            let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
            finish(image, source: "window", scale: scale)
        } catch {
            if let crop = fallback.cropping(to: view.pixels(shot.rect).integral) {
                finish(crop, source: "window", scale: scale)
            } else {
                resolveShortcut(.cancelled)
            }
        }
    }

    /// The display under the pointer, without Capy Space's own windows, at full resolution.
    static func captureDisplay(_ screen: NSScreen, content: SCShareableContent, rect: CGRect? = nil) async throws -> CGImage {
        guard let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber,
              let display = content.displays.first(where: { $0.displayID == number.uint32Value }) else {
            throw ClickToDo.CaptureError.noDisplay
        }
        let scale = screen.backingScaleFactor
        let own = content.applications.filter { $0.processID == ProcessInfo.processInfo.processIdentifier }
        let filter = SCContentFilter(display: display, excludingApplications: own, exceptingWindows: [])
        let configuration = SCStreamConfiguration()
        if let rect {
            configuration.sourceRect = rect
            configuration.width = Int(rect.width * scale)
            configuration.height = Int(rect.height * scale)
        } else {
            configuration.width = Int(CGFloat(display.width) * scale)
            configuration.height = Int(CGFloat(display.height) * scale)
        }
        configuration.showsCursor = false
        return try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
    }

    /// Ordinary app windows on this screen, front to back, in the screen view's coordinates.
    static func windows(on screen: NSScreen, content: SCShareableContent) -> [ShotWindow] {
        let mainHeight = NSScreen.screens.first?.frame.height ?? screen.frame.height
        let own = ProcessInfo.processInfo.processIdentifier
        return content.windows.compactMap { window -> ShotWindow? in
            guard window.isOnScreen, window.windowLayer == 0, window.frame.width > 40, window.frame.height > 30,
                  window.owningApplication?.processID != own else { return nil }
            let rect = ShotGeometry.viewRect(window: window.frame, screen: screen.frame, mainHeight: mainHeight)
            guard rect.intersects(CGRect(origin: .zero, size: screen.frame.size)) else { return nil }
            return ShotWindow(window: window, rect: rect)
        }
    }

    // MARK: A finished shot

    /// Saves the shot through the hub (Screenshots folder and clipboard history), copies it unless Capy Shield is on,
    /// and shows the preview.
    func finish(_ image: CGImage, source: String, scale: CGFloat, showPreview: Bool = true) {
        guard let png = Self.png(image) else { return resolveShortcut(.cancelled) }
        let generation = historyGeneration
        Task {
            let reply = await client.upload("/api/shots/save?source=\(source)", data: png)
            let json = reply.flatMap { try? JSONSerialization.jsonObject(with: $0.0) as? [String: Any] }
            var note = "Copied and saved"
            if json == nil {
                note = Self.saveLocally(png, scrolling: source == "scroll") ? "Copied and saved" : "Copied, not saved"
            }
            if json?["shield"] as? Bool == true {
                note = "Capy Shield is on: saved, not copied"
                self.resolveShortcut(.shielded)
            } else {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setData(png, forType: .png)
                self.resolveShortcut(.image(png))
            }
            if showPreview {
                let doc = ShotDocument(image: image, scale: scale, clipID: json?["clip"] as? Int)
                let keep = generation == self.historyGeneration && doc.clipID != nil
                if keep { self.remember(doc) }
                self.showPreview(image, scale: scale, note: note, saved: keep ? doc : nil)
            }
        }
    }

    private func showPreview(_ image: CGImage, scale: CGFloat, note: String, saved: ShotDocument?) {
        preview?.close()
        let panel = ShotPreviewPanel(image: image, note: note)
        panel.onEdit = { [weak self] in self?.edit(image, scale: scale, saved: saved) }
        panel.onPin = { [weak self] in self?.pin(image, scale: scale) }
        panel.onCopyText = { [weak self, weak panel] in
            self?.copyText(image) { panel?.show(note: $0) }
        }
        panel.onClosed = { [weak self, weak panel] in if self?.preview === panel { self?.preview = nil } }
        preview = panel
        panel.present()
    }

    func edit(_ image: CGImage, scale: CGFloat, saved: ShotDocument? = nil) {
        if let saved, let existing = editors.first(where: { $0.documentID == saved.id }) {
            NSApp.activate()
            existing.makeKeyAndOrderFront(nil)
            return
        }
        let editor = ShotEditorWindow(image: image, scale: scale)
        let generation = historyGeneration
        if let saved {
            editor.documentID = saved.id
            editor.canvas.restore(saved.marks)
        }
        editor.onCopy = { [weak self] rendered in self?.finish(rendered, source: "edit", scale: scale, showPreview: false) }
        editor.onPin = { [weak self] rendered in self?.pin(rendered, scale: scale) }
        editor.sharingAllowed = { [weak self] in
            let state = await self?.client.request("/api/clicktodo/state", body: [:])
            return state?["shield"] as? Bool == false
        }
        editor.onCopyText = { [weak self, weak editor] in guard let shot = editor?.snapshot() else { return }; self?.copyText(shot) { editor?.show(status: $0) } }
        editor.onClosed = { [weak self, weak editor] in
            guard let self, let editor else { return }
            self.editors.removeAll { $0 === editor }
            guard generation == self.historyGeneration, let saved, self.recent.contains(where: { $0.id == saved.id }) else { return }
            var doc = editor.canvas.document(id: editor.documentID)
            doc.clipID = saved.clipID
            self.remember(doc)
        }
        editors.append(editor)
        NSApp.activate(ignoringOtherApps: true)
        editor.makeKeyAndOrderFront(nil)
    }

    func pin(_ image: CGImage, scale: CGFloat) {
        let pin = PinnedShotPanel(image: image, scale: scale)
        pin.onEdit = { [weak self] in self?.edit(image, scale: scale) }
        pin.onCopyText = { [weak self] in self?.copyText(image) { _ in } }
        pin.onClosed = { [weak self, weak pin] in self?.pins.removeAll { $0 === pin } }
        pins.append(pin)
        pin.orderFrontRegardless()
    }

    /// ⌃⌥⌘O: copies the area's text without saving the shot; the preview says what was copied and still offers
    /// Edit and Pin.
    private func readText(_ image: CGImage, scale: CGFloat) {
        preview?.close()
        let panel = ShotPreviewPanel(image: image, note: "Reading text…")
        panel.onEdit = { [weak self] in self?.edit(image, scale: scale) }
        panel.onPin = { [weak self] in self?.pin(image, scale: scale) }
        panel.onCopyText = { [weak self, weak panel] in self?.copyText(image) { panel?.show(note: $0) } }
        panel.onClosed = { [weak self, weak panel] in if self?.preview === panel { self?.preview = nil } }
        preview = panel
        panel.present()
        copyText(image) { [weak panel] in panel?.show(note: $0) }
    }

    /// Reads the shot's text on this Mac (Vision) and copies it.
    func copyText(_ image: CGImage, done: @escaping (String) -> Void) {
        Task {
            let lines = await Task.detached(priority: .userInitiated) { ClickToDo.recognize(image) }.value
            let codes = await Task.detached(priority: .userInitiated) {
                let request = VNDetectBarcodesRequest()
                request.symbologies = [.qr]
                try? VNImageRequestHandler(cgImage: image).perform([request])
                return (request.results ?? []).compactMap(\.payloadStringValue)
            }.value
            let text = (ScreenText.blocks(lines).map(\.text) + codes).joined(separator: "\n\n")
            guard !text.isEmpty else { return done("No text found in this shot") }
            let state = await client.request("/api/clicktodo/state", body: [:])
            if state?["shield"] as? Bool == true { return done("Capy Shield is on: text not copied") }
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            done("Copied \(text.split(whereSeparator: \.isWhitespace).count) words")
        }
    }

    // MARK: Scrolling capture

    private func startScrolling(rect: CGRect, on screen: NSScreen) {
        let capture = ScrollCapture(rect: rect, screen: screen)
        capture.onFinish = { [weak self] frames in
            self?.scroller = nil
            Task { await self?.stitch(frames, scale: screen.backingScaleFactor) }
        }
        capture.onCancel = { [weak self] in
            self?.scroller = nil
            self?.resolveShortcut(.cancelled)
        }
        scroller = capture
        capture.start()
    }

    private func stitch(_ frames: [CGImage], scale: CGFloat) async {
        guard let first = frames.first else { return resolveShortcut(.cancelled) }
        if frames.count == 1 { return finish(first, source: "scroll", scale: scale) }
        let packed = await Task.detached(priority: .userInitiated) { () -> Data in
            var body = Data()
            for frame in frames {
                guard let png = ScreenshotTool.png(frame) else { continue }
                var length = UInt32(png.count).bigEndian
                body.append(Data(bytes: &length, count: 4))
                body.append(png)
            }
            return body
        }.value
        guard let (data, _) = await client.upload("/api/shots/stitch", data: packed),
              let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
            log?("Screenshot: stitching failed; keeping the first frame")
            return finish(first, source: "scroll", scale: scale)
        }
        finish(image, source: "scroll", scale: scale)
    }

    // MARK: Files

    nonisolated static func png(_ image: CGImage) -> Data? {
        let data = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(data, UTType.png.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(destination, image, nil)
        return CGImageDestinationFinalize(destination) ? data as Data : nil
    }

    /// When Capy's server isn't running: save to ~/Pictures/Capy Screenshots ourselves.
    static func saveLocally(_ png: Data, scrolling: Bool) -> Bool {
        let folder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Pictures/Capy Screenshots")
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try png.write(to: folder.appendingPathComponent(ShotGeometry.fileName(scrolling: scrolling)), options: .withoutOverwriting)
            return true
        } catch {
            return false
        }
    }
}

struct ShotWindow {
    let window: SCWindow
    let rect: CGRect
}

// MARK: - Capture overlay

/// The frozen screen: drag an area, Space for windows, Return for the whole screen, C copies the color under the
/// pointer, arrow keys nudge it. The loupe shows the pixels, the position and the color.
@MainActor
final class CaptureView: NSView {
    private let image: CGImage
    private let picture: NSImage
    private let screen: NSScreen
    private let windows: [ShotWindow]
    private let scrolling: Bool
    private var windowMode = false
    private var hoverWindow: ShotWindow?
    private var dragStart: CGPoint?
    private var selection: CGRect?
    private var mouse: CGPoint = .zero
    private var hint: String
    var onCancel: (() -> Void)?
    var onRegion: ((CGRect, String) -> Void)?
    var onWindow: ((ShotWindow) -> Void)?
    var onCopyColor: ((String) -> Void)?

    init(frame: NSRect, image: CGImage, screen: NSScreen, windows: [ShotWindow], scrolling: Bool, readText: Bool = false) {
        self.image = image
        self.screen = screen
        self.windows = windows
        self.scrolling = scrolling
        picture = NSImage(cgImage: image, size: frame.size)
        hint = scrolling ? "Drag over the area to capture while you scroll. Esc cancels."
            : readText ? "Drag over the text to copy · Space: window · Esc cancels"
            : "Drag an area · Space: window · Return: whole screen · C: copy color · Esc cancels"
        super.init(frame: frame)
        addTrackingArea(NSTrackingArea(rect: .zero, options: [.mouseMoved, .activeAlways, .inVisibleRect, .cursorUpdate],
                                       owner: self))
        setAccessibilityLabel("Screenshot. Drag over an area, press Space to pick a window, or Return for the whole screen. Escape cancels.")
        let global = NSEvent.mouseLocation
        mouse = CGPoint(x: global.x - screen.frame.minX, y: screen.frame.maxY - global.y)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    override func cursorUpdate(with event: NSEvent) { (windowMode ? NSCursor.pointingHand : NSCursor.crosshair).set() }

    private var scale: CGFloat { CGFloat(image.width) / max(bounds.width, 1) }

    func pixels(_ rect: CGRect) -> CGRect {
        CGRect(x: rect.minX * scale, y: rect.minY * scale, width: rect.width * scale, height: rect.height * scale)
    }

    private var lit: CGRect? { windowMode && dragStart == nil ? hoverWindow?.rect : selection }

    override func draw(_ dirtyRect: NSRect) {
        picture.draw(in: bounds, from: .zero, operation: .copy, fraction: 1, respectFlipped: true, hints: nil)
        let dim = NSBezierPath(rect: bounds)
        if let lit { dim.append(NSBezierPath(rect: lit)); dim.windingRule = .evenOdd }
        NSColor.black.withAlphaComponent(0.38).setFill()
        dim.fill()

        NSColor.white.withAlphaComponent(0.55).setStroke()
        let guides = NSBezierPath()
        guides.move(to: CGPoint(x: 0, y: mouse.y + 0.5))
        guides.line(to: CGPoint(x: bounds.width, y: mouse.y + 0.5))
        guides.move(to: CGPoint(x: mouse.x + 0.5, y: 0))
        guides.line(to: CGPoint(x: mouse.x + 0.5, y: bounds.height))
        guides.setLineDash([4, 4], count: 2, phase: 0)
        guides.lineWidth = 1
        guides.stroke()

        if let lit {
            let path = NSBezierPath(rect: lit)
            path.lineWidth = 2
            NSColor.controlAccentColor.setStroke()
            path.stroke()
            label("\(Int(lit.width.rounded())) × \(Int(lit.height.rounded()))",
                  at: CGPoint(x: lit.minX, y: lit.maxY + 30 < bounds.height ? lit.maxY + 8 : lit.minY - 26))
        }
        drawLoupe()
        label(hint, at: nil)
    }

    private func label(_ text: String, at point: CGPoint?) {
        let attributes: [NSAttributedString.Key: Any] = [.font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium),
                                                         .foregroundColor: NSColor.white]
        let size = (text as NSString).size(withAttributes: attributes)
        let origin = point ?? CGPoint(x: bounds.midX - size.width / 2, y: 36)
        let capsule = NSRect(x: origin.x - 8, y: origin.y - 4, width: size.width + 16, height: size.height + 8)
        NSColor.black.withAlphaComponent(0.72).setFill()
        NSBezierPath(roundedRect: capsule, xRadius: capsule.height / 2, yRadius: capsule.height / 2).fill()
        (text as NSString).draw(at: origin, withAttributes: attributes)
    }

    private func pixelColor(at point: CGPoint) -> String {
        let x = Int(point.x * scale), y = Int(point.y * scale)
        guard x >= 0, y >= 0, x < image.width, y < image.height,
              let one = image.cropping(to: CGRect(x: x, y: y, width: 1, height: 1)) else { return "" }
        var pixel = [UInt8](repeating: 0, count: 4)
        guard let context = CGContext(data: &pixel, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                                      space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return "" }
        context.draw(one, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        return ShotGeometry.hex(red: Int(pixel[0]), green: Int(pixel[1]), blue: Int(pixel[2]))
    }

    private func drawLoupe() {
        let cells = 15, zoom: CGFloat = 8
        let side = CGFloat(cells) * zoom
        let px = Int(mouse.x * scale), py = Int(mouse.y * scale)
        guard let crop = image.cropping(to: CGRect(x: px - cells / 2, y: py - cells / 2, width: cells, height: cells)) else { return }
        var origin = CGPoint(x: mouse.x + 24, y: mouse.y + 24)
        if origin.x + side > bounds.width { origin.x = mouse.x - 24 - side }
        if origin.y + side + 30 > bounds.height { origin.y = mouse.y - 24 - side - 30 }
        let rect = CGRect(origin: origin, size: CGSize(width: side, height: side))
        NSGraphicsContext.current?.imageInterpolation = .none
        NSImage(cgImage: crop, size: rect.size).draw(in: rect, from: .zero, operation: .copy, fraction: 1,
                                                    respectFlipped: true, hints: [.interpolation: NSImageInterpolation.none.rawValue])
        NSColor.white.setStroke()
        NSBezierPath(rect: rect).stroke()
        let centre = CGRect(x: rect.minX + CGFloat(cells / 2) * zoom, y: rect.minY + CGFloat(cells / 2) * zoom, width: zoom, height: zoom)
        NSBezierPath(rect: centre).stroke()
        label("\(Int(mouse.x)), \(Int(mouse.y))  \(pixelColor(at: mouse))", at: CGPoint(x: rect.minX + 4, y: rect.maxY + 8))
    }

    // MARK: Input

    override func mouseMoved(with event: NSEvent) {
        mouse = convert(event.locationInWindow, from: nil)
        if windowMode { hoverWindow = windows.first { $0.rect.contains(mouse) } }
        needsDisplay = true
    }

    override func mouseDown(with event: NSEvent) {
        dragStart = convert(event.locationInWindow, from: nil)
        selection = nil
    }

    override func mouseDragged(with event: NSEvent) {
        guard let start = dragStart else { return }
        mouse = convert(event.locationInWindow, from: nil)
        selection = CGRect(x: min(start.x, mouse.x), y: min(start.y, mouse.y), width: abs(mouse.x - start.x), height: abs(mouse.y - start.y))
        needsDisplay = true
    }

    override func mouseUp(with event: NSEvent) {
        guard let start = dragStart else { return }
        dragStart = nil
        let point = convert(event.locationInWindow, from: nil)
        if hypot(point.x - start.x, point.y - start.y) < 4 {
            if windowMode, let hoverWindow, !scrolling { onWindow?(hoverWindow) }
            return
        }
        guard let rect = selection?.intersection(bounds), rect.width >= 4, rect.height >= 4 else { return }
        onRegion?(rect, "region")
    }

    override func rightMouseDown(with event: NSEvent) { onCancel?() }

    override func keyDown(with event: NSEvent) {
        switch event.keyCode {
        case 49 where !scrolling:  // Space
            windowMode.toggle()
            selection = nil
            hoverWindow = windowMode ? windows.first { $0.rect.contains(mouse) } : nil
            (windowMode ? NSCursor.pointingHand : NSCursor.crosshair).set()
            needsDisplay = true
        case 36, 76:  // Return, Enter
            if scrolling { if let selection { onRegion?(selection, "region") } } else { onRegion?(bounds, "screen") }
        case 8:  // C
            let hex = pixelColor(at: mouse)
            guard !hex.isEmpty else { return }
            onCopyColor?(hex)
            hint = "Copied \(hex)"
            needsDisplay = true
        case 123, 124, 125, 126:  // arrows: move the pointer one point
            let dx: CGFloat = event.keyCode == 123 ? -1 : event.keyCode == 124 ? 1 : 0
            let dy: CGFloat = event.keyCode == 126 ? -1 : event.keyCode == 125 ? 1 : 0
            mouse = CGPoint(x: mouse.x + dx, y: mouse.y + dy)
            let mainHeight = NSScreen.screens.first?.frame.height ?? bounds.height
            CGWarpMouseCursorPosition(ShotGeometry.globalPoint(mouse, screen: screen.frame, mainHeight: mainHeight))
            needsDisplay = true
        default:
            super.keyDown(with: event)
        }
    }
}

// MARK: - Preview

/// A thumbnail in the bottom-right corner after each shot: Edit, Pin, Copy text. Goes away by itself unless hovered.
@MainActor
final class ShotPreviewPanel: NSPanel {
    private let note = NSTextField(labelWithString: "")
    private var timer: Timer?
    var onEdit: (() -> Void)?
    var onPin: (() -> Void)?
    var onCopyText: (() -> Void)?
    var onClosed: (() -> Void)?

    init(image: CGImage, note text: String) {
        super.init(contentRect: NSRect(x: 0, y: 0, width: 260, height: 220), styleMask: [.nonactivatingPanel, .borderless],
                   backing: .buffered, defer: false)
        level = .floating
        isFloatingPanel = true
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        backgroundColor = .clear
        hasShadow = true
        sharingType = .none
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        let effect = NSVisualEffectView()
        effect.material = .popover
        effect.state = .active
        effect.wantsLayer = true
        effect.layer?.cornerRadius = 12
        effect.layer?.masksToBounds = true
        let thumb = NSImageView(image: NSImage(cgImage: image, size: .zero))
        thumb.imageScaling = .scaleProportionallyDown
        thumb.setAccessibilityLabel("Screenshot. Click to edit.")
        let click = NSClickGestureRecognizer(target: self, action: #selector(edit))
        thumb.addGestureRecognizer(click)
        note.stringValue = text
        note.textColor = .secondaryLabelColor
        note.font = .systemFont(ofSize: 11)
        let buttons = NSStackView(views: [
            Self.button("Edit", self, #selector(edit), primary: true), Self.button("Pin", self, #selector(pin)),
            Self.button("Copy text", self, #selector(copyText)), Self.button("✕", self, #selector(dismissPreview)),
        ])
        buttons.spacing = 6
        let stack = NSStackView(views: [thumb, note, buttons])
        stack.orientation = .vertical
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 10, left: 10, bottom: 10, right: 10)
        effect.addSubview(stack)
        stack.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: effect.leadingAnchor), stack.trailingAnchor.constraint(equalTo: effect.trailingAnchor),
            stack.topAnchor.constraint(equalTo: effect.topAnchor), stack.bottomAnchor.constraint(equalTo: effect.bottomAnchor),
            thumb.widthAnchor.constraint(equalToConstant: 240), thumb.heightAnchor.constraint(equalToConstant: 140),
        ])
        contentView = effect
        let tracking = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self)
        effect.addTrackingArea(tracking)
    }

    static func button(_ title: String, _ target: AnyObject, _ action: Selector, primary: Bool = false) -> NSButton {
        let button = NSButton(title: title, target: target, action: action)
        button.bezelStyle = .rounded
        button.controlSize = .small
        if primary { button.keyEquivalent = "\r" }
        return button
    }

    func present() {
        layoutIfNeeded()
        let size = contentView?.fittingSize ?? frame.size
        let visible = (NSScreen.main ?? NSScreen.screens[0]).visibleFrame
        setFrame(NSRect(x: visible.maxX - size.width - 16, y: visible.minY + 16, width: size.width, height: size.height), display: true)
        orderFrontRegardless()
        hold(false)
    }

    func show(note text: String) {
        note.stringValue = text
        hold(false)
    }

    private func hold(_ inside: Bool) {
        timer?.invalidate()
        timer = inside ? nil : Timer.scheduledTimer(withTimeInterval: 6, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.close() }
        }
    }

    override func mouseEntered(with event: NSEvent) { hold(true) }
    override func mouseExited(with event: NSEvent) { hold(false) }

    @objc private func edit() { close(); onEdit?() }
    @objc private func pin() { close(); onPin?() }
    @objc private func copyText() { note.stringValue = "Reading text…"; timer?.invalidate(); onCopyText?() }
    @objc private func dismissPreview() { close() }

    override func close() {
        timer?.invalidate()
        super.close()
        onClosed?()
        onClosed = nil
    }
}

// MARK: - Markup

/// Draws marks into a flipped context whose units are image pixels.
@MainActor
enum MarkRenderer {
    static func color(_ hex: String, alpha: CGFloat = 1) -> NSColor {
        let (r, g, b) = ShotGeometry.components(hex)
        return NSColor(srgbRed: r, green: g, blue: b, alpha: alpha)
    }

    /// `scale` is image pixels per point, so line widths and text look the same on any display.
    static func draw(_ marks: [ShotMark], image: CGImage, scale: CGFloat, blurred: (CGRect) -> CGImage?) {
        for mark in marks where mark.kind == .blur {
            let box = mark.box.integral
            if box.width > 2, box.height > 2, let pixels = blurred(box) {
                NSImage(cgImage: pixels, size: box.size).draw(in: box, from: .zero, operation: .copy, fraction: 1,
                                                              respectFlipped: true, hints: nil)
            }
        }
        for mark in marks where mark.kind != .blur {
            let ink = color(mark.color)
            let width = 4 * scale
            switch mark.kind {
            case .pen:
                let line = NSBezierPath()
                line.move(to: mark.start)
                for p in mark.path { line.line(to: p) }
                ink.setStroke()
                line.lineWidth = width
                line.lineJoinStyle = .round
                line.lineCapStyle = .round
                line.stroke()
            case .spot:
                let shade = NSBezierPath(rect: CGRect(x: 0, y: 0, width: image.width, height: image.height))
                shade.appendRoundedRect(mark.box, xRadius: 6 * scale, yRadius: 6 * scale)
                shade.windingRule = .evenOdd
                NSColor.black.withAlphaComponent(0.6).setFill()
                shade.fill()
            case .mask:
                NSColor.black.setFill()
                mark.box.integral.fill()
            case .highlight:
                color(mark.color == "#FF3B30" ? "#FFD60A" : mark.color, alpha: 0.43).setFill()
                NSBezierPath(rect: mark.box).fill()
            case .rect:
                let path = NSBezierPath(roundedRect: mark.box, xRadius: 4 * scale, yRadius: 4 * scale)
                path.lineWidth = width
                ink.setStroke()
                path.stroke()
            case .arrow, .curve:
                arrow(from: mark.start, to: mark.end, width: width, color: ink,
                      control: mark.kind == .curve ? mark.curveControl : nil)
            case .lens:
                let box = mark.box.intersection(CGRect(origin: .zero, size: ShotStudio.size(image)))
                guard box.width >= 4, box.height >= 4 else { continue }
                let source = box.insetBy(dx: box.width / 4, dy: box.height / 4)
                guard !marks.contains(where: { ($0.kind == .blur || $0.kind == .mask) && source.intersects($0.box) }),
                      let crop = image.cropping(to: source.integral) else { continue }
                let oval = NSBezierPath(ovalIn: box)
                NSGraphicsContext.saveGraphicsState()
                oval.addClip()
                ShotStudio.draw(crop, box)
                NSGraphicsContext.restoreGraphicsState()
                ink.setStroke()
                oval.lineWidth = width
                oval.stroke()
            case .text:
                let size = 20 * scale
                let attributes: [NSAttributedString.Key: Any] = [
                    .font: NSFont.systemFont(ofSize: size, weight: .bold), .foregroundColor: ink,
                    .strokeColor: ShotGeometry.components(mark.color).0 + ShotGeometry.components(mark.color).1 > 1.4
                        ? NSColor.black.withAlphaComponent(0.6) : NSColor.white.withAlphaComponent(0.8),
                    .strokeWidth: -3,
                ]
                (mark.text as NSString).draw(at: mark.start, withAttributes: attributes)
            case .step:
                let radius = 14 * scale
                let circle = NSBezierPath(ovalIn: CGRect(x: mark.start.x - radius, y: mark.start.y - radius, width: radius * 2, height: radius * 2))
                ink.setFill()
                circle.fill()
                NSColor.white.setStroke()
                circle.lineWidth = 2 * scale
                circle.stroke()
                let label = "\(mark.number)" as NSString
                let attributes: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: radius * 1.1, weight: .bold),
                                                                 .foregroundColor: NSColor.white]
                let size = label.size(withAttributes: attributes)
                label.draw(at: CGPoint(x: mark.start.x - size.width / 2, y: mark.start.y - size.height / 2), withAttributes: attributes)
            case .measure:
                ink.setStroke()
                let box = mark.box
                let path = box.width > 1 && box.height > 1 ? NSBezierPath(rect: box) : {
                    let line = NSBezierPath()
                    line.move(to: mark.start)
                    line.line(to: mark.end)
                    return line
                }()
                path.lineWidth = max(1, scale)
                path.stroke()
                let text = ShotGeometry.measureLabel(from: mark.start, to: mark.end, scale: scale) as NSString
                let attributes: [NSAttributedString.Key: Any] = [.font: NSFont.monospacedDigitSystemFont(ofSize: 12 * scale, weight: .semibold),
                                                                 .foregroundColor: NSColor.white]
                let size = text.size(withAttributes: attributes)
                let at = CGPoint(x: max(mark.start.x, mark.end.x) + 6 * scale, y: max(mark.start.y, mark.end.y) + 4 * scale)
                NSColor.black.withAlphaComponent(0.75).setFill()
                NSBezierPath(roundedRect: CGRect(x: at.x - 4 * scale, y: at.y - 2 * scale, width: size.width + 8 * scale,
                                                 height: size.height + 4 * scale), xRadius: 4 * scale, yRadius: 4 * scale).fill()
                text.draw(at: at, withAttributes: attributes)
            case .blur:
                break
            }
        }
    }

    static func arrow(from start: CGPoint, to end: CGPoint, width: CGFloat, color: NSColor, control: CGPoint? = nil) {
        let length = hypot(end.x - start.x, end.y - start.y)
        guard length > 2 else { return }
        let tangent = control ?? start
        let angle = atan2(end.y - tangent.y, end.x - tangent.x)
        let head = min(max(width * 4, 14), length * 0.6)
        let spread: CGFloat = .pi * 28 / 180
        let base = CGPoint(x: end.x - head * 0.8 * cos(angle), y: end.y - head * 0.8 * sin(angle))
        color.set()
        let shaft = NSBezierPath()
        shaft.move(to: start)
        if let control {
            shaft.curve(to: base, controlPoint1: CGPoint(x: (start.x + 2 * control.x) / 3, y: (start.y + 2 * control.y) / 3),
                        controlPoint2: CGPoint(x: (base.x + 2 * control.x) / 3, y: (base.y + 2 * control.y) / 3))
        } else { shaft.line(to: base) }
        shaft.lineWidth = width
        shaft.lineCapStyle = .round
        shaft.stroke()
        let tip = NSBezierPath()
        tip.move(to: end)
        tip.line(to: CGPoint(x: end.x - head * cos(angle - spread), y: end.y - head * sin(angle - spread)))
        tip.line(to: CGPoint(x: end.x - head * cos(angle + spread), y: end.y - head * sin(angle + spread)))
        tip.close()
        tip.fill()
    }

    /// The shot with its marks, at full resolution.
    static func render(_ image: CGImage, marks: [ShotMark], scale: CGFloat, blurred: (CGRect) -> CGImage?) -> CGImage? {
        guard let context = CGContext(data: nil, width: image.width, height: image.height, bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        context.translateBy(x: 0, y: CGFloat(image.height))
        context.scaleBy(x: 1, y: -1)
        let graphics = NSGraphicsContext(cgContext: context, flipped: true)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = graphics
        let size = CGSize(width: image.width, height: image.height)
        NSImage(cgImage: image, size: size).draw(in: CGRect(origin: .zero, size: size), from: .zero, operation: .copy,
                                                 fraction: 1, respectFlipped: true, hints: nil)
        draw(marks, image: image, scale: scale, blurred: blurred)
        NSGraphicsContext.restoreGraphicsState()
        return context.makeImage()
    }
}

/// Pixelates and softens one part of a shot (the Blur tool), cached per box. Used on the main thread only.
final class BlurCache {
    private let image: CGImage
    private let scale: CGFloat
    private let context = CIContext(options: [.useSoftwareRenderer: false])
    private var cache: [String: CGImage] = [:]

    init(image: CGImage, scale: CGFloat) {
        self.image = image
        self.scale = scale
    }

    func blurred(_ box: CGRect) -> CGImage? {
        let key = "\(box)"
        if let hit = cache[key] { return hit }
        guard let crop = image.cropping(to: box) else { return nil }
        let input = CIImage(cgImage: crop)
        let pixellate = input.clampedToExtent().applyingFilter("CIPixellate", parameters: [kCIInputScaleKey: max(6, 10 * scale)])
        let soft = pixellate.applyingGaussianBlur(sigma: Double(max(2, 3 * scale))).cropped(to: input.extent)
        let result = context.createCGImage(soft, from: input.extent)
        if let result {
            let cost = result.bytesPerRow * result.height
            let current = cache.values.reduce(0) { $0 + $1.bytesPerRow * $1.height }
            if cache.count >= 24 || current + cost > 32_000_000 { cache.removeAll() }
            if cost <= 32_000_000 { cache[key] = result }
        }
        return result
    }
}

// MARK: - Editor

@MainActor
final class ShotEditorWindow: NSWindow, NSWindowDelegate {
    var documentID = UUID()
    let canvas: ShotCanvas
    var sharingAllowed: (() async -> Bool)?
    func snapshot() -> CGImage? { canvas.commitText(); return canvas.rendered() }
    private let status = NSTextField(labelWithString: "")
    private var toolButtons: [ShotTool: NSButton] = [:]
    private var swatches: [String: NSButton] = [:]
    var onCopy: ((CGImage) -> Void)?
    var onPin: ((CGImage) -> Void)?
    var onCopyText: (() -> Void)?
    var onClosed: (() -> Void)?

    init(image: CGImage, scale: CGFloat) {
        canvas = ShotCanvas(image: image, scale: scale)
        let visible = (NSScreen.main ?? NSScreen.screens[0]).visibleFrame
        let pointSize = CGSize(width: CGFloat(image.width) / scale, height: CGFloat(image.height) / scale)
        let fit = min(1, visible.width * 0.85 / pointSize.width, (visible.height * 0.8 - 90) / pointSize.height)
        let canvasSize = CGSize(width: max(min(720, visible.width - 40), pointSize.width * fit), height: max(200, pointSize.height * fit))
        super.init(contentRect: NSRect(x: 0, y: 0, width: canvasSize.width + 24, height: canvasSize.height + 96),
                   styleMask: [.titled, .closable, .resizable, .miniaturizable], backing: .buffered, defer: false)
        title = "Screenshot"
        isReleasedWhenClosed = false
        sharingType = .none
        delegate = self
        level = .floating
        canvas.onStatus = { [weak self] in self?.status.stringValue = $0 }

        var tools: [NSView] = []
        for tool in ShotTool.allCases {
            let button = NSButton(image: NSImage(systemSymbolName: tool.symbol, accessibilityDescription: tool.title) ?? NSImage(),
                                  target: self, action: #selector(pickTool(_:)))
            button.bezelStyle = .texturedRounded
            button.setButtonType(.pushOnPushOff)
            button.toolTip = "\(tool.title) (\(tool.key.uppercased()))"
            button.identifier = NSUserInterfaceItemIdentifier(tool.rawValue)
            toolButtons[tool] = button
            tools.append(button)
        }
        var colors: [NSView] = []
        for hex in ShotGeometry.colors {
            let swatch = NSButton(title: "", target: self, action: #selector(pickColor(_:)))
            swatch.isBordered = false
            swatch.wantsLayer = true
            swatch.layer?.backgroundColor = MarkRenderer.color(hex).cgColor
            swatch.layer?.cornerRadius = 9
            swatch.layer?.borderColor = NSColor.separatorColor.cgColor
            swatch.layer?.borderWidth = 1
            swatch.identifier = NSUserInterfaceItemIdentifier(hex)
            swatch.setAccessibilityLabel("Color \(hex)")
            swatch.widthAnchor.constraint(equalToConstant: 18).isActive = true
            swatch.heightAnchor.constraint(equalToConstant: 18).isActive = true
            swatches[hex] = swatch
            colors.append(swatch)
        }
        let actions: [NSView] = [
            ShotPreviewPanel.button("Undo", self, #selector(undoMark)), ShotPreviewPanel.button("Copy text", self, #selector(copyText)),
            ShotPreviewPanel.button("Pin", self, #selector(pin)), ShotPreviewPanel.button("Save as…", self, #selector(saveAs)),
            ShotPreviewPanel.button("Copy", self, #selector(copyShot)),
        ]
        let bar = NSStackView(views: tools + [NSView()] + colors)
        let actionsBar = NSStackView(views: [editorMenu(), NSView()] + actions)
        actionsBar.spacing = 5
        actionsBar.setHuggingPriority(.defaultLow, for: .horizontal)
        bar.spacing = 4
        bar.setHuggingPriority(.defaultLow, for: .horizontal)
        status.textColor = .secondaryLabelColor
        status.font = .systemFont(ofSize: 11)
        let stack = NSStackView(views: [bar, actionsBar, canvas, status])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 12)
        canvas.translatesAutoresizingMaskIntoConstraints = false
        bar.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            actionsBar.widthAnchor.constraint(equalTo: bar.widthAnchor),
            canvas.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -24),
            canvas.heightAnchor.constraint(greaterThanOrEqualToConstant: 120),
            bar.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -24),
        ])
        contentView = stack
        center()
        select(.arrow)
        selectColor(ShotGeometry.colors[0])
    }

    func show(status text: String) { status.stringValue = text }

    private func select(_ tool: ShotTool) {
        canvas.tool = tool
        for (key, button) in toolButtons { button.state = key == tool ? .on : .off }
        status.stringValue = switch tool {
        case .measure: "Drag to measure. Click to measure the space around a point."
        case .crop: "Drag to crop, or click a flat area to fit its edges. ⌘Z restores the previous image."
        case .erase: "Drag around an object to fill it from nearby edges. Use Mask text for sensitive content."
        case .pick: "Click to copy a color. Shift-click another pixel for the contrast ratio."
        case .lens: "Drag an oval to magnify 2×. Keep it clear of redactions."
        case .curve: "Drag a curved arrow. Option-drag a mark to move it."
        case .step: "Click to place the next number."
        case .text: "Click where the text goes, type, then press Return."
        default: "Drag to draw. Option-drag moves a mark. ⌘Z undoes, ⌘C copies."
        }
        makeFirstResponder(canvas)
    }

    private func selectColor(_ hex: String) {
        canvas.color = hex
        for (key, swatch) in swatches {
            swatch.layer?.borderColor = (key == hex ? NSColor.controlAccentColor : NSColor.separatorColor).cgColor
            swatch.layer?.borderWidth = key == hex ? 3 : 1
        }
    }

    @objc private func pickTool(_ sender: NSButton) {
        if let id = sender.identifier?.rawValue, let tool = ShotTool(rawValue: id) { select(tool) }
    }

    @objc private func pickColor(_ sender: NSButton) {
        if let hex = sender.identifier?.rawValue { selectColor(hex) }
    }

    @objc private func undoMark() { canvas.undoLast() }
    @objc private func copyText() { status.stringValue = "Reading text…"; onCopyText?() }

    @objc private func pin() {
        canvas.commitText()
        if let image = canvas.rendered() { onPin?(image) }
    }

    @objc func copyShot() {
        canvas.commitText()
        guard let image = canvas.rendered() else { return }
        onCopy?(image)
        status.stringValue = "Copied and saved."
    }

    @objc private func saveAs() {
        canvas.commitText()
        guard let image = canvas.rendered(), let png = ScreenshotTool.png(image) else { return }
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.png]
        panel.nameFieldStringValue = ShotGeometry.exportName(template: UserDefaults.standard.string(forKey: "ShotExportName") ?? "",
            width: image.width, height: image.height)
        panel.beginSheetModal(for: self) { [weak self] response in
            guard response == .OK, let url = panel.url else { return }
            do {
                try png.write(to: url)
                self?.status.stringValue = "Saved \(url.lastPathComponent)"
            } catch {
                self?.status.stringValue = "Couldn’t save: \(error.localizedDescription)"
            }
        }
    }

    override func keyDown(with event: NSEvent) {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        let key = event.charactersIgnoringModifiers?.lowercased() ?? ""
        if flags == .command {
            switch key {
            case "z": return undoMark()
            case "c": return copyShot()
            case "s": return saveAs()
            default: break
            }
        }
        if flags.isEmpty, !canvas.isTyping {
            if let tool = ShotTool.allCases.first(where: { $0.key == key }) { return select(tool) }
            if key == "p" { return pin() }
        }
        super.keyDown(with: event)
    }

    func windowWillClose(_ notification: Notification) {
        onClosed?()
        onClosed = nil
    }
}

/// The shot and its marks, scaled to fit. Marks are kept in image pixels.
@MainActor
final class ShotCanvas: NSView, NSTextFieldDelegate {
    private var image: CGImage
    private let pixelScale: CGFloat
    private var blur: BlurCache
    private var history: [(CGImage, [ShotMark], Int)] = []
    private var moving: (Int, ShotMark)?
    private var sampleColor: String?
    var snapping = UserDefaults.standard.bool(forKey: "ShotSnapping") {
        didSet { UserDefaults.standard.set(snapping, forKey: "ShotSnapping") }
    }

    func document(id: UUID) -> ShotDocument {
        commitText()
        return ShotDocument(id: id, image: image, scale: pixelScale, marks: marks)
    }

    func restore(_ saved: [ShotMark]) { marks = saved; needsDisplay = true }

    func rotate(clockwise: Bool) {
        commitText()
        let size = ShotStudio.size(image)
        let rotated = ShotStudio.compose(CGSize(width: size.height, height: size.width)) { _ in
            let transform = NSAffineTransform()
            transform.translateX(by: clockwise ? size.height : 0, yBy: clockwise ? 0 : size.width)
            transform.rotate(byDegrees: clockwise ? 90 : -90)
            transform.concat()
            ShotStudio.draw(image, CGRect(origin: .zero, size: size))
        }
        replace(rotated, keeping: marks.map { $0.rotated(in: size, clockwise: clockwise) })
    }
    private var luminance: [UInt8]?
    private var revision = 0
    func replace(_ next: CGImage?, keeping layers: [ShotMark] = []) {
        guard let next else { onStatus?("Image is too large or could not be processed."); return }
        history.append((image, marks, layers.count))
        while history.count > 1 && (history.count > 8 || history.reduce(0, { $0 + $1.0.bytesPerRow * $1.0.height }) > 160_000_000) {
            history.removeFirst()
        }
        reset(next, layers)
    }

    private func reset(_ next: CGImage, _ previous: [ShotMark]) {
        image = next
        marks = previous
        luminance = nil
        blur = BlurCache(image: next, scale: pixelScale)
        revision += 1
        needsDisplay = true
        onStatus?("\(next.width) × \(next.height) px · ⌘Z to undo")
    }

    func maskText() {
        commitText()
        guard let shot = rendered() else { return }
        let version = revision
        let old = marks
        onStatus?("Finding words on this Mac…")
        Task {
            let boxes = await Task.detached { ClickToDo.recognize(shot).flatMap(\.words).map(\.box) }.value
            guard version == revision, old == marks else { return onStatus?("Image changed. Try masking again.") ?? () }
            guard !boxes.isEmpty else { onStatus?("No words detected. Review the screenshot."); return }
            let masks = boxes.map { box -> ShotMark in
                let r = box.insetBy(dx: -3, dy: -3).integral
                return ShotMark(kind: .mask, start: r.origin, end: CGPoint(x: r.maxX, y: r.maxY))
            }
            replace(MarkRenderer.render(shot, marks: masks, scale: pixelScale) { _ in nil })
            onStatus?("Check all masks before sharing. OCR may miss text. The original is unchanged.")
        }
    }
    private var marks: [ShotMark] = []
    private var draft: ShotMark?
    private var dragStart: CGPoint?
    private var textField: NSTextField?
    private var textAt: CGPoint = .zero
    private var gray: [UInt8] {
        if let luminance { return luminance }
        let values = Self.grayPixels(image)
        luminance = values
        return values
    }
    var tool: ShotTool = .arrow
    var color = ShotGeometry.colors[0]
    var onStatus: ((String) -> Void)?

    init(image: CGImage, scale: CGFloat) {
        self.image = image
        pixelScale = scale
        blur = BlurCache(image: image, scale: scale)
        super.init(frame: .zero)
        setAccessibilityLabel("Screenshot editor canvas")
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    var isTyping: Bool { textField != nil }

    /// The image's rectangle in the view, fitted and centred.
    private var imageRect: CGRect {
        let fit = min(bounds.width / CGFloat(image.width), bounds.height / CGFloat(image.height))
        let size = CGSize(width: CGFloat(image.width) * fit, height: CGFloat(image.height) * fit)
        return CGRect(x: (bounds.width - size.width) / 2, y: (bounds.height - size.height) / 2, width: size.width, height: size.height)
    }

    private func imagePoint(_ event: NSEvent) -> CGPoint {
        let point = convert(event.locationInWindow, from: nil), rect = imageRect
        let factor = CGFloat(image.width) / max(rect.width, 1)
        return CGPoint(x: (point.x - rect.minX) * factor, y: (point.y - rect.minY) * factor)
    }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.underPageBackgroundColor.setFill()
        bounds.fill()
        let rect = imageRect
        guard let context = NSGraphicsContext.current?.cgContext else { return }
        context.saveGState()
        context.translateBy(x: rect.minX, y: rect.minY)
        let factor = rect.width / CGFloat(image.width)
        context.scaleBy(x: factor, y: factor)
        let size = CGSize(width: image.width, height: image.height)
        NSImage(cgImage: image, size: size).draw(in: CGRect(origin: .zero, size: size), from: .zero, operation: .copy,
                                                 fraction: 1, respectFlipped: true, hints: nil)
        MarkRenderer.draw(marks + (draft.map { [$0] } ?? []), image: image, scale: pixelScale) { [blur] in blur.blurred($0) }
        context.restoreGState()
    }

    func rendered() -> CGImage? {
        MarkRenderer.render(image, marks: marks, scale: pixelScale) { [blur] in blur.blurred($0) }
    }

    func undoLast() {
        if isTyping { return cancelText() }
        guard marks.count > (history.last?.2 ?? 0) else {
            if let (last, previous, _) = history.popLast() { reset(last, previous) }
            return
        }
        marks.removeLast()
        needsDisplay = true
    }

    override func mouseDown(with event: NSEvent) {
        window?.makeFirstResponder(self)
        let point = endpoint(event)
        if event.modifierFlags.contains(.option), let index = marks.lastIndex(where: { $0.contains(point, scale: pixelScale) }) {
            moving = (index, marks[index])
            dragStart = point
            return
        }
        if tool == .text { return placeText(at: point, event: event) }
        commitText()
        dragStart = point
        if tool == .pen { draft = ShotMark(kind: .pen, start: point, color: color) }
    }

    private func endpoint(_ event: NSEvent) -> CGPoint {
        let point = imagePoint(event)
        guard snapping, !event.modifierFlags.contains(.option),
              [.arrow, .curve, .rect, .measure, .highlight, .lens].contains(tool) else { return point }
        return ShotGeometry.snapped(point, to: marks, tolerance: 5 * pixelScale)
    }

    override func mouseDragged(with event: NSEvent) {
        guard let start = dragStart else { return }
        let point = endpoint(event)
        if let (index, original) = moving, marks.indices.contains(index) {
            marks[index] = original.transformed { CGPoint(x: $0.x + point.x - start.x, y: $0.y + point.y - start.y) }
            needsDisplay = true
            return
        }
        switch tool {
        case .pen: draft?.path.append(point)
        case .crop, .erase: draft = ShotMark(kind: .rect, start: start, end: point, color: "#0A84FF")
        case .spot: draft = ShotMark(kind: .spot, start: start, end: point)
        case .lens: draft = ShotMark(kind: .lens, start: start, end: point, color: color)
        case .curve: draft = ShotMark(kind: .curve, start: start, end: point, color: color)
        case .arrow: draft = ShotMark(kind: .arrow, start: start, end: point, color: color)
        case .rect: draft = ShotMark(kind: .rect, start: start, end: point, color: color)
        case .highlight: draft = ShotMark(kind: .highlight, start: start, end: point, color: color)
        case .blur: draft = ShotMark(kind: .blur, start: start, end: point)
        case .measure: draft = ShotMark(kind: .measure, start: start, end: point, color: color)
        default: break
        }
        needsDisplay = true
    }

    override func mouseUp(with event: NSEvent) {
        guard let start = dragStart else { return }
        dragStart = nil
        let point = endpoint(event)
        if let (index, original) = moving {
            moving = nil
            guard marks.indices.contains(index), marks[index] != original else { return }
            let moved = marks
            marks[index] = original
            replace(image, keeping: moved)
            return
        }
        let click = hypot(point.x - start.x, point.y - start.y) < 4 * pixelScale
        let stroke = draft
        draft = nil
        needsDisplay = true
        switch tool {
        case .pen:
            if var stroke { stroke.path.append(point); marks.append(stroke) }
        case .crop, .erase:
            let bounds = CGRect(x: 0, y: 0, width: image.width, height: image.height)
            var box = ShotMark(kind: .rect, start: start, end: point).box.integral.intersection(bounds)
            if tool == .crop, click, bounds.contains(point) {
                let x = Int(point.x), y = Int(point.y), data = gray
                let a = ShotGeometry.span(Array(data[(y * image.width)..<((y + 1) * image.width)]), at: x)
                let b = ShotGeometry.span((0..<image.height).map { data[$0 * image.width + x] }, at: y)
                box = CGRect(x: a.lowerBound, y: b.lowerBound, width: a.count, height: b.count)
            }
            guard box.width > 1, box.height > 1, let source = rendered() else { return }
            replace(tool == .crop ? source.cropping(to: box) : ShotStudio.erase(source, in: box))
        case .pick:
            let hex = color(at: point)
            if !hex.isEmpty {
                if event.modifierFlags.contains(.shift), let first = sampleColor {
                    let ratio = ShotGeometry.contrast(first, hex)
                    onStatus?("\(first) and \(hex) · \(String(format: "%.2f", ratio)):1 · \(ratio >= 4.5 ? "Meets AA for normal text" : "Below AA for normal text")")
                    return
                }
                sampleColor = hex
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(hex, forType: .string)
                onStatus?("Copied \(hex)")
            }
        case .step:
            marks.append(ShotMark(kind: .step, start: point, color: color, number: ShotGeometry.nextStep(marks)))
        case .measure where click:
            let x = Int(point.x), y = Int(point.y)
            guard x >= 0, y >= 0, x < image.width, y < image.height else { break }
            let data = gray
            let row = Array(data[(y * image.width)..<((y + 1) * image.width)])
            let column = (0..<image.height).map { data[$0 * image.width + x] }
            let across = ShotGeometry.span(row, at: x), down = ShotGeometry.span(column, at: y)
            marks.append(ShotMark(kind: .measure, start: CGPoint(x: across.lowerBound, y: y), end: CGPoint(x: across.upperBound + 1, y: y), color: color))
            marks.append(ShotMark(kind: .measure, start: CGPoint(x: x, y: down.lowerBound), end: CGPoint(x: x, y: down.upperBound + 1), color: color))
        case .arrow, .rect, .highlight, .blur, .measure, .spot, .lens, .curve:
            guard !click else { break }
            let kind = ShotMark.Kind(rawValue: tool.rawValue) ?? .arrow
            marks.append(ShotMark(kind: kind, start: start, end: point, color: color))
        case .text:
            break
        }
        needsDisplay = true
    }

    private func color(at point: CGPoint) -> String {
        let x = Int(point.x), y = Int(point.y)
        guard x >= 0, y >= 0, x < image.width, y < image.height,
              let one = image.cropping(to: CGRect(x: x, y: y, width: 1, height: 1)) else { return "" }
        var pixel = [UInt8](repeating: 0, count: 4)
        guard let context = CGContext(data: &pixel, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                                      space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return "" }
        context.draw(one, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        return ShotGeometry.hex(red: Int(pixel[0]), green: Int(pixel[1]), blue: Int(pixel[2]))
    }

    static func grayPixels(_ image: CGImage) -> [UInt8] {
        var pixels = [UInt8](repeating: 0, count: image.width * image.height)
        pixels.withUnsafeMutableBytes { buffer in
            guard let context = CGContext(data: buffer.baseAddress, width: image.width, height: image.height, bitsPerComponent: 8,
                                          bytesPerRow: image.width, space: CGColorSpaceCreateDeviceGray(),
                                          bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return }
            context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        }
        return pixels
    }

    // MARK: Text

    private func placeText(at point: CGPoint, event: NSEvent) {
        commitText()
        textAt = point
        let field = NSTextField(string: "")
        field.font = .systemFont(ofSize: 20 * imageRect.width / CGFloat(image.width) * pixelScale, weight: .bold)
        field.textColor = MarkRenderer.color(color)
        field.placeholderString = "Type, then Return"
        field.delegate = self
        let location = convert(event.locationInWindow, from: nil)
        field.frame = CGRect(x: location.x, y: location.y, width: 260, height: field.intrinsicContentSize.height + 4)
        addSubview(field)
        window?.makeFirstResponder(field)
        textField = field
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
        if selector == #selector(NSResponder.insertNewline(_:)) { commitText(); return true }
        if selector == #selector(NSResponder.cancelOperation(_:)) { cancelText(); return true }
        return false
    }

    func commitText() {
        guard let field = textField else { return }
        let text = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        cancelText()
        if !text.isEmpty {
            marks.append(ShotMark(kind: .text, start: textAt, color: color, text: text))
            needsDisplay = true
        }
    }

    func cancelText() {
        textField?.removeFromSuperview()
        textField = nil
        window?.makeFirstResponder(self)
    }
}

// MARK: - Pinned shot

/// A shot that floats above every app. Drag to move, scroll or pinch to zoom, ⌘-scroll for opacity, double-click
/// or Esc to close, right-click for more.
@MainActor
final class PinnedShotPanel: NSPanel {
    private let image: CGImage
    private let pointSize: CGSize
    private var zoom: CGFloat = 1
    var onEdit: (() -> Void)?
    var onCopyText: (() -> Void)?
    var onClosed: (() -> Void)?

    init(image: CGImage, scale: CGFloat) {
        self.image = image
        pointSize = CGSize(width: CGFloat(image.width) / scale, height: CGFloat(image.height) / scale)
        let mouse = NSEvent.mouseLocation
        super.init(contentRect: NSRect(x: mouse.x - 20, y: mouse.y - pointSize.height + 20, width: pointSize.width, height: pointSize.height),
                   styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        level = .floating
        isFloatingPanel = true
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        isMovableByWindowBackground = true
        hasShadow = true
        sharingType = .none
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        let view = NSImageView(image: NSImage(cgImage: image, size: pointSize))
        view.imageScaling = .scaleAxesIndependently
        view.wantsLayer = true
        view.layer?.borderColor = NSColor.controlAccentColor.withAlphaComponent(0.6).cgColor
        view.layer?.borderWidth = 1
        view.setAccessibilityLabel("Pinned screenshot. Double-click or press Escape to close.")
        contentView = view
        let menu = NSMenu()
        menu.addItem(withTitle: "Copy", action: #selector(copyImage), keyEquivalent: "c").target = self
        menu.addItem(withTitle: "Edit", action: #selector(edit), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Copy text", action: #selector(copyText), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Actual size", action: #selector(actualSize), keyEquivalent: "0").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "Close", action: #selector(closePin), keyEquivalent: "w").target = self
        view.menu = menu
    }

    override var canBecomeKey: Bool { true }

    private func resize() {
        let size = CGSize(width: max(24, pointSize.width * zoom), height: max(24, pointSize.height * zoom))
        var frame = self.frame
        frame.origin.y += frame.height - size.height
        frame.size = size
        setFrame(frame, display: true)
    }

    override func scrollWheel(with event: NSEvent) {
        let delta = event.scrollingDeltaY
        guard delta != 0 else { return }
        if event.modifierFlags.contains(.command) {
            alphaValue = min(1, max(0.2, alphaValue + (delta > 0 ? 0.05 : -0.05)))
        } else {
            zoom = min(4, max(0.2, zoom * (delta > 0 ? 1.04 : 1 / 1.04)))
            resize()
        }
    }

    override func magnify(with event: NSEvent) {
        zoom = min(4, max(0.2, zoom * (1 + event.magnification)))
        resize()
    }

    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 { return closePin() }
        super.mouseDown(with: event)
    }

    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53 { return closePin() }
        if event.modifierFlags.contains(.command), event.charactersIgnoringModifiers == "c" { return copyImage() }
        super.keyDown(with: event)
    }

    @objc private func copyImage() {
        guard let png = ScreenshotTool.png(image) else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setData(png, forType: .png)
    }

    @objc private func edit() { onEdit?() }
    @objc private func copyText() { onCopyText?() }
    @objc private func actualSize() { zoom = 1; resize() }
    @objc private func closePin() { close() }

    override func close() {
        super.close()
        onClosed?()
        onClosed = nil
    }
}

// MARK: - Scrolling capture

/// Captures an area while you scroll it: a frame around the area and a small bar (Auto-scroll, Done, Cancel), both
/// left out of the capture. Frames are taken a few times a second and kept when they changed.
@MainActor
final class ScrollCapture: NSObject {
    private let rect: CGRect
    private let screen: NSScreen
    private var frames: [CGImage] = []
    private var lastData: Data?
    private var border: NSPanel?
    private var bar: NSPanel?
    private let label = NSTextField(labelWithString: "Scroll down slowly…")
    private var autoButton: NSButton!
    private var loop: Task<Void, Never>?
    private var autoScroll = false
    private var keyMonitor: Any?
    var onFinish: (([CGImage]) -> Void)?
    var onCancel: (() -> Void)?

    /// `rect` is in the screen view's coordinates (origin top left).
    init(rect: CGRect, screen: NSScreen) {
        self.rect = rect
        self.screen = screen
        super.init()
    }

    /// The area in AppKit's global coordinates (origin bottom left).
    private var appKitRect: CGRect {
        CGRect(x: screen.frame.minX + rect.minX, y: screen.frame.maxY - rect.maxY, width: rect.width, height: rect.height)
    }

    func start() {
        let frame = appKitRect.insetBy(dx: -3, dy: -3)
        let border = NSPanel(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        border.level = .statusBar
        border.backgroundColor = .clear
        border.ignoresMouseEvents = true
        border.sharingType = .none
        border.hasShadow = false
        let outline = NSView()
        outline.wantsLayer = true
        outline.layer?.borderColor = NSColor.systemRed.cgColor
        outline.layer?.borderWidth = 2
        border.contentView = outline
        border.orderFrontRegardless()
        self.border = border

        autoButton = ShotPreviewPanel.button("Auto-scroll", self, #selector(toggleAuto))
        let done = ShotPreviewPanel.button("Done", self, #selector(finish), primary: true)
        let cancel = ShotPreviewPanel.button("Cancel", self, #selector(cancelClicked))
        label.font = .systemFont(ofSize: 12, weight: .medium)
        let stack = NSStackView(views: [label, autoButton, done, cancel])
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 8, left: 12, bottom: 8, right: 10)
        let effect = NSVisualEffectView()
        effect.material = .hudWindow
        effect.state = .active
        effect.wantsLayer = true
        effect.layer?.cornerRadius = 10
        effect.addSubview(stack)
        stack.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: effect.leadingAnchor), stack.trailingAnchor.constraint(equalTo: effect.trailingAnchor),
            stack.topAnchor.constraint(equalTo: effect.topAnchor), stack.bottomAnchor.constraint(equalTo: effect.bottomAnchor),
        ])
        let size = stack.fittingSize
        var origin = CGPoint(x: appKitRect.midX - size.width / 2, y: appKitRect.minY - size.height - 12)
        if origin.y < screen.visibleFrame.minY { origin.y = appKitRect.maxY + 12 }
        let bar = NSPanel(contentRect: CGRect(origin: origin, size: size), styleMask: [.borderless, .nonactivatingPanel],
                          backing: .buffered, defer: false)
        bar.level = .statusBar
        bar.backgroundColor = .clear
        bar.sharingType = .none
        bar.contentView = effect
        bar.orderFrontRegardless()
        self.bar = bar
        keyMonitor = NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { [weak self] event in
            MainActor.assumeIsolated {
                if event.keyCode == 53 { self?.cancelClicked() } else if event.keyCode == 36 { self?.finish() }
            }
        }

        loop = Task { [weak self] in
            while !Task.isCancelled {
                await self?.tick()
                try? await Task.sleep(nanoseconds: 150_000_000)
            }
        }
    }

    private func tick() async {
        guard let content = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true),
              let image = try? await ScreenshotTool.captureDisplay(screen, content: content, rect: rect) else { return }
        guard !Task.isCancelled else { return }
        let data = image.dataProvider?.data as Data?
        if data == nil || data != lastData {
            lastData = data
            frames.append(image)
            label.stringValue = "Scroll down slowly…  \(frames.count) frame\(frames.count == 1 ? "" : "s")"
            if frames.count >= 400 { finish() }
        }
        if autoScroll, let event = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 1,
                                           wheel1: Int32(-max(40, rect.height / 3)), wheel2: 0, wheel3: 0) {
            let mainHeight = NSScreen.screens.first?.frame.height ?? screen.frame.height
            event.location = ShotGeometry.globalPoint(CGPoint(x: rect.midX, y: rect.midY), screen: screen.frame, mainHeight: mainHeight)
            event.post(tap: .cghidEventTap)
        }
    }

    @objc private func toggleAuto() {
        autoScroll.toggle()
        autoButton.title = autoScroll ? "Stop scrolling" : "Auto-scroll"
        if autoScroll {  // scroll events go to the window under the pointer
            let mainHeight = NSScreen.screens.first?.frame.height ?? screen.frame.height
            CGWarpMouseCursorPosition(ShotGeometry.globalPoint(CGPoint(x: rect.midX, y: rect.midY), screen: screen.frame, mainHeight: mainHeight))
        }
    }

    private func stop() {
        loop?.cancel()
        loop = nil
        if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
        keyMonitor = nil
        border?.close()
        bar?.close()
        border = nil
        bar = nil
    }

    @objc private func finish() {
        guard loop != nil else { return }
        stop()
        onFinish?(frames)
    }

    @objc private func cancelClicked() {
        guard loop != nil else { return }
        stop()
        onCancel?()
    }
}

struct ShotDocument {
    var id = UUID()
    var date = Date()
    var image: CGImage
    var scale: CGFloat
    var marks = [ShotMark]()
    var clipID: Int?
    var cost: Int { image.bytesPerRow * image.height + marks.reduce(0) { $0 + $1.text.utf8.count + $1.path.count * 16 + 128 } }
}
