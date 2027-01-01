import AppKit
import CapyCore
import CoreImage
import ScreenCaptureKit
import Vision
import UniformTypeIdentifiers

/// Capy Screenshot on the Mac, the counterpart of app/shotwin.py on Windows (Shottr-style):
///
/// * ⇧⌘S (`mac_screenshot_hotkey`) freezes the screen under the pointer. Click a window (captured on its own, without
///   what covers it), drag an area, or press Return for the whole screen or R for the last area again. Holding ⌥ opens
///   the shot in the editor straight away. A loupe shows the pixels, the position and the color under the pointer; C
///   copies that color, arrow keys move the pointer by one point.
/// * ⇧⌘1 (Toolbox "screenshot.full") captures the whole screen under the pointer straight away, ⌃⌥⌘O
///   ("screenshot.text") copies the text and QR codes in an area or window, and ⌃` ("screenshot.last") reopens the
///   last shot in the editor. These and ⇧⌘S are Shottr's keys.
/// * ⌃⌥R (`mac_scrollshot_hotkey`, off unless chosen) asks for an area, then captures it while you scroll (or press Auto-scroll), and
///   the hub joins the frames into one tall shot (/api/shots/stitch, app/shots.py).
/// * Every shot is copied, saved to the Screenshots folder and listed in clipboard history (/api/shots/save). A
///   small preview in the corner can be dragged into any app, offers Edit, Pin and Copy text, and goes away by itself.
/// * The editor (ShotEditor.swift) marks shots up, and copies, saves or pins the result. A pinned shot floats above
///   every app until closed.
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
    /// The app to go back to when the last editor closes, so a marked-up shot can be pasted right away.
    private var editorReturn: NSRunningApplication?
    /// The last area captured on each display, which R captures again.
    private var lastAreas: [NSNumber: CGRect] = [:]
    private var opening = false
    private var preview: ShotPreviewPanel?
    private var scroller: ScrollCapture?
    private var editors: [ShotEditorWindow] = []
    private var pins: [PinnedShotPanel] = []
    var onNeedsPermission: (() -> Void)?
    /// Ask Capy about a shot, or with true add the event in it to Calendar (ClickToDo.open(shot:calendar:)).
    var onAsk: ((CGImage, Bool) -> Void)?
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
        noteFrontApp()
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
        let display = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber ?? 0
        let view = CaptureView(frame: NSRect(origin: .zero, size: screen.frame.size), image: image, screen: screen,
                               windows: windows, scrolling: scrolling, readText: readText, lastArea: lastAreas[display])
        view.onCancel = { [weak self] in
            self?.closeOverlay(restoreFocus: true)
            self?.resolveShortcut(.cancelled)
        }
        view.onRegion = { [weak self, weak view] rect, source, markUp in
            guard let self, let view else { return }
            if source == "region" { self.lastAreas[display] = rect }
            self.closeOverlay(restoreFocus: true)
            if scrolling {
                self.startScrolling(rect: rect, on: screen)
            } else if readText, let crop = image.cropping(to: view.pixels(rect).integral) {
                self.readText(crop, scale: screen.backingScaleFactor)
            } else if let crop = image.cropping(to: view.pixels(rect).integral) {
                self.finish(crop, source: source, scale: screen.backingScaleFactor, markUp: markUp)
            } else {
                self.resolveShortcut(.cancelled)
            }
        }
        view.onWindow = { [weak self, weak view] shot, markUp in
            guard let self, let view else { return }
            self.closeOverlay(restoreFocus: true)
            if readText {
                if let crop = image.cropping(to: view.pixels(shot.rect).integral) { self.readText(crop, scale: screen.backingScaleFactor) }
                return
            }
            Task { await self.captureWindow(shot, scale: screen.backingScaleFactor, fallback: image, view: view, markUp: markUp) }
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
    private func captureWindow(_ shot: ShotWindow, scale: CGFloat, fallback: CGImage, view: CaptureView,
                               markUp: Bool) async {
        do {
            let filter = SCContentFilter(desktopIndependentWindow: shot.window)
            let configuration = SCStreamConfiguration()
            configuration.width = Int(shot.window.frame.width * scale)
            configuration.height = Int(shot.window.frame.height * scale)
            configuration.showsCursor = false
            configuration.ignoreShadowsSingleWindow = true
            let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
            finish(image, source: "window", scale: scale, markUp: markUp)
        } catch {
            if let crop = fallback.cropping(to: view.pixels(shot.rect).integral) {
                finish(crop, source: "window", scale: scale, markUp: markUp)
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

    /// Saves the shot through the hub (Screenshots folder and clipboard history) and copies it unless Capy Shield is
    /// on. The preview, or the editor with `markUp`, opens at once and doesn't wait for the saving. `done` gets the
    /// outcome in words and whether the shot is on the clipboard.
    func finish(_ image: CGImage, source: String, scale: CGFloat, showPreview: Bool = true, markUp: Bool = false,
                done: ((String, Bool) -> Void)? = nil) {
        let generation = historyGeneration
        let doc = ShotDocument(image: image, scale: scale)
        let editor = markUp ? edit(image, scale: scale, saved: doc) : nil
        let panel = showPreview && !markUp ? self.showPreview(doc) : nil
        Task {
            guard let png = await Task.detached(priority: .userInitiated, operation: { Self.png(image) }).value else {
                panel?.show(note: "Couldn’t save this shot")
                editor?.show(status: "Couldn’t save this shot.")
                done?("Couldn’t copy this shot", false)
                return resolveShortcut(.cancelled)
            }
            let reply = await client.upload("/api/shots/save?source=\(source)", data: png)
            let json = reply.flatMap { try? JSONSerialization.jsonObject(with: $0.0) as? [String: Any] }
            var note = "Copied and saved"
            if json == nil {
                note = Self.saveLocally(png, scrolling: source == "scroll") ? "Copied and saved" : "Copied, not saved"
            }
            let shielded = json?["shield"] as? Bool == true
            if shielded {
                note = "Saved. Capy Shield blocked copying it: see Settings"
                self.resolveShortcut(.shielded)
            } else {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setData(png, forType: .png)
                self.resolveShortcut(.image(png))
            }
            if showPreview, let clip = json?["clip"] as? Int, generation == self.historyGeneration {
                var kept = doc
                kept.clipID = clip
                self.remember(kept)
            }
            if !shielded {
                let path = json?["path"] as? String
                // The server may have given the file a better name since (app/shotname.py).
                panel?.file = {
                    if let path, FileManager.default.fileExists(atPath: path) { return URL(fileURLWithPath: path) }
                    return Self.temporaryFile(png)
                }
            }
            if let panel, self.preview === panel { panel.show(note: note) }
            if markUp { editor?.show(status: "\(note). Mark it up, then press Return to copy it again and close.") }
            done?(note, !shielded)
        }
    }

    /// A PNG to drag out of the preview when shots aren't kept as files. macOS clears the temporary folder.
    private static func temporaryFile(_ png: Data) -> URL? {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(ShotGeometry.fileName())
        return (try? png.write(to: url)) == nil ? nil : url
    }

    private func showPreview(_ doc: ShotDocument) -> ShotPreviewPanel {
        preview?.close()
        let image = doc.image, scale = doc.scale
        let panel = ShotPreviewPanel(image: image, note: "Saving…")
        panel.onEdit = { [weak self] in _ = self?.edit(image, scale: scale, saved: doc) }
        panel.onPin = { [weak self] in self?.pin(image, scale: scale) }
        panel.onCopyText = { [weak self, weak panel] in
            self?.copyText(image) { panel?.show(note: $0) }
        }
        wireActions(panel, image)
        panel.onClosed = { [weak self, weak panel] in if self?.preview === panel { self?.preview = nil } }
        preview = panel
        panel.present()
        return panel
    }

    private func wireActions(_ panel: ShotPreviewPanel, _ image: CGImage) {
        panel.onAsk = { [weak self] calendar in self?.onAsk?(image, calendar) }
        panel.onCopyTable = { [weak self, weak panel] in self?.copyTable(image) { panel?.show(note: $0) } }
    }

    private func noteFrontApp() {
        if let front = NSWorkspace.shared.frontmostApplication, front.processIdentifier != ProcessInfo.processInfo.processIdentifier {
            editorReturn = front
        }
    }

    @discardableResult
    func edit(_ image: CGImage, scale: CGFloat, saved: ShotDocument? = nil) -> ShotEditorWindow {
        if let saved, let existing = editors.first(where: { $0.documentID == saved.id }) {
            NSApp.activate()
            existing.makeKeyAndOrderFront(nil)
            return existing
        }
        noteFrontApp()
        let editor = ShotEditorWindow(image: image, scale: scale)
        let generation = historyGeneration
        if let saved {
            editor.documentID = saved.id
            editor.canvas.restore(saved.marks)
        }
        editor.onCopy = { [weak self] rendered, done in
            self?.finish(rendered, source: "edit", scale: scale, showPreview: false, done: done)
        }
        editor.onPin = { [weak self] rendered in self?.pin(rendered, scale: scale) }
        editor.sharingAllowed = { [weak self] in
            let state = await self?.client.request("/api/clicktodo/state", body: [:])
            return state?["shield"] as? Bool == false
        }
        editor.onCopyText = { [weak self, weak editor] in guard let shot = editor?.snapshot() else { return }; self?.copyText(shot) { editor?.show(status: $0) } }
        // A shot in Recent Screenshots keeps its marks when the editor closes.
        editor.keepsMarks = { [weak self, weak editor] in self?.recent.contains { $0.id == editor?.documentID } ?? false }
        editor.onClosed = { [weak self, weak editor] in
            guard let self, let editor else { return }
            self.editors.removeAll { $0 === editor }
            if self.editors.isEmpty, NSApp.isActive, let app = self.editorReturn, !app.isTerminated { app.activate() }
            guard generation == self.historyGeneration, let kept = self.recent.first(where: { $0.id == editor.documentID }) else { return }
            var doc = editor.canvas.document(id: editor.documentID)
            doc.clipID = kept.clipID
            self.remember(doc)
        }
        editors.append(editor)
        NSApp.activate(ignoringOtherApps: true)
        editor.makeKeyAndOrderFront(nil)
        return editor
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
        wireActions(panel, image)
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
            if state?["shield"] as? Bool == true { return done("Capy Shield blocked copying this text. You can change that in Capy’s Settings") }
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            done("Copied \(text.split(whereSeparator: \.isWhitespace).count) words")
        }
    }

    /// Reads the table in the shot on this Mac and copies it as tab-separated lines, which spreadsheets paste into cells.
    func copyTable(_ image: CGImage, done: @escaping (String) -> Void) {
        Task {
            let lines = await Task.detached(priority: .userInitiated) { ClickToDo.recognize(image) }.value
            guard let rows = ScreenText.table(lines) else { return done("No table found in this shot") }
            let state = await client.request("/api/clicktodo/state", body: [:])
            if state?["shield"] as? Bool == true { return done("Capy Shield blocked copying this table. You can change that in Capy’s Settings") }
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(rows.map { $0.joined(separator: "\t") }.joined(separator: "\n"), forType: .string)
            done("Copied \(rows.count) rows, \(rows[0].count) columns")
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

/// The frozen screen, with no modes to switch: the window under the pointer is lit and a click takes it, a drag takes
/// an area, Return the whole screen and R the last area again. While dragging, Shift makes a square, Space moves the
/// area and the arrow keys adjust it. ⌥ held at the end opens the editor. C copies the color under the pointer and L
/// hides the loupe.
@MainActor
final class CaptureView: NSView {
    private let image: CGImage
    private let picture: NSImage
    private let screen: NSScreen
    private let windows: [ShotWindow]
    private let scrolling: Bool
    private let lastArea: CGRect?
    private var hoverWindow: ShotWindow?
    private var dragStart: CGPoint?
    private var movingArea = false
    private var showsLoupe = !UserDefaults.standard.bool(forKey: "ShotLoupeHidden")
    private var selection: CGRect?
    private var mouse: CGPoint = .zero
    private var hint: String
    var onCancel: (() -> Void)?
    /// The area, where it came from, and whether to open the editor straight away (⌥ held).
    var onRegion: ((CGRect, String, Bool) -> Void)?
    var onWindow: ((ShotWindow, Bool) -> Void)?
    var onCopyColor: ((String) -> Void)?

    init(frame: NSRect, image: CGImage, screen: NSScreen, windows: [ShotWindow], scrolling: Bool, readText: Bool = false,
         lastArea: CGRect? = nil) {
        self.image = image
        self.screen = screen
        self.windows = windows
        self.scrolling = scrolling
        let area = lastArea?.intersection(CGRect(origin: .zero, size: frame.size))
        self.lastArea = area.flatMap { $0.width >= 4 && $0.height >= 4 ? $0 : nil }
        picture = NSImage(cgImage: image, size: frame.size)
        let again = self.lastArea == nil ? "" : " · R: last area"
        hint = scrolling ? "Click a window or drag the area to capture while you scroll" + again
            : readText ? "Click a window or drag over the text to copy" + again
            : "Click a window or drag an area · Return: whole screen" + again + " · Hold ⌥ to mark up"
        super.init(frame: frame)
        addTrackingArea(NSTrackingArea(rect: .zero, options: [.mouseMoved, .activeAlways, .inVisibleRect, .cursorUpdate],
                                       owner: self))
        setAccessibilityLabel("Screenshot. Click a window, drag over an area, or press Return for the whole screen. Escape cancels.")
        let global = NSEvent.mouseLocation
        mouse = CGPoint(x: global.x - screen.frame.minX, y: screen.frame.maxY - global.y)
        hoverWindow = windows.first { $0.rect.contains(mouse) }
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    override func cursorUpdate(with event: NSEvent) { NSCursor.crosshair.set() }

    private var scale: CGFloat { CGFloat(image.width) / max(bounds.width, 1) }

    func pixels(_ rect: CGRect) -> CGRect {
        CGRect(x: rect.minX * scale, y: rect.minY * scale, width: rect.width * scale, height: rect.height * scale)
    }

    private var lit: CGRect? { dragStart == nil ? hoverWindow?.rect.intersection(bounds) : selection }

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
        if showsLoupe { drawLoupe() }
        if dragStart == nil { label(hint, at: nil) }  // out of the way while an area is drawn
    }

    private func label(_ text: String, at point: CGPoint?) {
        let attributes: [NSAttributedString.Key: Any] = [.font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium),
                                                         .foregroundColor: NSColor.white]
        let size = (text as NSString).size(withAttributes: attributes)
        var origin = point ?? CGPoint(x: bounds.midX - size.width / 2, y: 36)
        origin.x = max(12, min(origin.x, bounds.width - size.width - 12))  // a window at the edge keeps its label on screen
        origin.y = max(8, min(origin.y, bounds.height - size.height - 8))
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
        let wanted = CGRect(x: px - cells / 2, y: py - cells / 2, width: cells, height: cells)
        let found = wanted.intersection(CGRect(x: 0, y: 0, width: image.width, height: image.height))
        guard !found.isEmpty, let crop = image.cropping(to: found) else { return }
        var origin = CGPoint(x: mouse.x + 24, y: mouse.y + 24)
        if origin.x + side > bounds.width { origin.x = mouse.x - 24 - side }
        if origin.y + side + 30 > bounds.height { origin.y = mouse.y - 24 - side - 30 }
        let rect = CGRect(origin: origin, size: CGSize(width: side, height: side))
        NSGraphicsContext.current?.imageInterpolation = .none
        NSColor.black.setFill()  // past the screen's edge
        rect.fill()
        let shown = CGRect(x: rect.minX + (found.minX - wanted.minX) * zoom, y: rect.minY + (found.minY - wanted.minY) * zoom,
                           width: found.width * zoom, height: found.height * zoom)
        NSImage(cgImage: crop, size: shown.size).draw(in: shown, from: .zero, operation: .copy, fraction: 1,
                                                     respectFlipped: true, hints: [.interpolation: NSImageInterpolation.none.rawValue])
        // White inside black, to show on any color
        func frame(_ box: CGRect) {
            NSColor.black.withAlphaComponent(0.7).setStroke()
            NSBezierPath(rect: box.insetBy(dx: -1, dy: -1)).stroke()
            NSColor.white.setStroke()
            NSBezierPath(rect: box).stroke()
        }
        frame(rect)
        let centre = CGRect(x: rect.minX + CGFloat(cells / 2) * zoom, y: rect.minY + CGFloat(cells / 2) * zoom, width: zoom, height: zoom)
        frame(centre)
        label("\(Int(mouse.x)), \(Int(mouse.y))  \(pixelColor(at: mouse))", at: CGPoint(x: rect.minX + 4, y: rect.maxY + 8))
    }

    // MARK: Input

    override func mouseMoved(with event: NSEvent) {
        mouse = convert(event.locationInWindow, from: nil)
        hoverWindow = windows.first { $0.rect.contains(mouse) }
        needsDisplay = true
    }

    override func mouseDown(with event: NSEvent) {
        mouse = convert(event.locationInWindow, from: nil)
        hoverWindow = windows.first { $0.rect.contains(mouse) }
        dragStart = mouse
        selection = nil
        movingArea = false
        needsDisplay = true
    }

    override func mouseDragged(with event: NSEvent) {
        drag(to: convert(event.locationInWindow, from: nil), square: event.modifierFlags.contains(.shift))
    }

    private func drag(to point: CGPoint, square: Bool) {
        guard var start = dragStart else { return }
        if movingArea {  // Space held: the whole area follows the pointer
            start = CGPoint(x: start.x + point.x - mouse.x, y: start.y + point.y - mouse.y)
            dragStart = start
        }
        mouse = point
        selection = ShotGeometry.area(from: start, to: square ? ShotGeometry.constrained(from: start, to: point, line: false) : point)
        needsDisplay = true
    }

    override func mouseUp(with event: NSEvent) {
        guard dragStart != nil else { return }
        let area = selection?.intersection(bounds)
        dragStart = nil
        movingArea = false
        selection = nil
        needsDisplay = true
        let markUp = event.modifierFlags.contains(.option)
        if let area, area.width >= 4, area.height >= 4 { return onRegion?(area, "region", markUp) ?? () }
        guard let hoverWindow else { return }
        if scrolling { onRegion?(hoverWindow.rect.intersection(bounds), "region", false) } else { onWindow?(hoverWindow, markUp) }
    }

    override func rightMouseDown(with event: NSEvent) { onCancel?() }

    override func keyUp(with event: NSEvent) {
        if event.keyCode == 49 { movingArea = false } else { super.keyUp(with: event) }
    }

    override func keyDown(with event: NSEvent) {
        let markUp = event.modifierFlags.contains(.option)
        switch event.keyCode {
        case 49:  // Space
            movingArea = dragStart != nil
        case 36, 76:  // Return, Enter
            if !scrolling, dragStart == nil { onRegion?(bounds, "screen", markUp) }
        case 15:  // R
            if let lastArea, dragStart == nil { onRegion?(lastArea, "region", markUp) }
        case 37:  // L
            showsLoupe.toggle()
            UserDefaults.standard.set(!showsLoupe, forKey: "ShotLoupeHidden")
            needsDisplay = true
        case 8:  // C
            let hex = pixelColor(at: mouse)
            guard !hex.isEmpty else { return }
            onCopyColor?(hex)
            hint = "Copied \(hex)"
            needsDisplay = true
        case 123, 124, 125, 126:  // arrows: move the pointer (and the edge being dragged) one point, or ten with Shift
            let step: CGFloat = event.modifierFlags.contains(.shift) ? 10 : 1
            let dx: CGFloat = event.keyCode == 123 ? -step : event.keyCode == 124 ? step : 0
            let dy: CGFloat = event.keyCode == 126 ? -step : event.keyCode == 125 ? step : 0
            let point = CGPoint(x: min(max(mouse.x + dx, 0), bounds.width), y: min(max(mouse.y + dy, 0), bounds.height))
            let mainHeight = NSScreen.screens.first?.frame.height ?? bounds.height
            CGWarpMouseCursorPosition(ShotGeometry.globalPoint(point, screen: screen.frame, mainHeight: mainHeight))
            if dragStart == nil {
                mouse = point
                hoverWindow = windows.first { $0.rect.contains(point) }
                needsDisplay = true
            } else {
                drag(to: point, square: false)
            }
        default:
            super.keyDown(with: event)
        }
    }
}

// MARK: - Preview

/// A thumbnail in the bottom-right corner after each shot: Copy image puts it on the clipboard and closes, the picture
/// drags into any app and opens the editor on a click, and Edit, Copy text, Pin, Ask Capy, Calendar and Copy table are below. Goes away by itself unless hovered.
@MainActor
final class ShotPreviewPanel: NSPanel {
    private let image: CGImage
    private let note = NSTextField(wrappingLabelWithString: "")
    private var timer: Timer?
    private var copying = false
    private var dragging = false
    /// The PNG that dragging the thumbnail hands over. Nil until the shot is saved, and with Capy Shield on.
    var file: (() -> URL?)?
    var onEdit: (() -> Void)?
    var onPin: (() -> Void)?
    var onCopyText: (() -> Void)?
    var onCopyTable: (() -> Void)?
    /// Ask Capy about the shot, or with true read an event from it.
    var onAsk: ((Bool) -> Void)?
    var onClosed: (() -> Void)?

    init(image: CGImage, note text: String) {
        self.image = image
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
        let thumb = ShotThumbnail(image: NSImage(cgImage: image, size: .zero))
        thumb.imageScaling = .scaleProportionallyDown
        thumb.toolTip = "Click to edit, or drag it into any app"
        thumb.setAccessibilityLabel("Screenshot. Click to edit, or drag it into any app.")
        thumb.onClick = { [weak self] in self?.edit() }
        thumb.file = { [weak self] in self?.file?() }
        thumb.onDrag = { [weak self] dragging, dropped in
            self?.dragging = dragging
            if dropped { self?.close() } else { self?.hold(dragging) }
        }
        note.stringValue = text
        note.textColor = .secondaryLabelColor
        note.font = .systemFont(ofSize: 11)
        note.alignment = .center
        note.maximumNumberOfLines = 3
        note.preferredMaxLayoutWidth = 236
        let copy = AccentButton(title: "Copy image", target: self, action: #selector(copyImage))
        copy.toolTip = "Copy the picture, ready to paste"
        let buttons = NSStackView(views: [
            Self.button("Edit", self, #selector(edit)), Self.button("Copy text", self, #selector(copyText)),
            Self.button("Pin", self, #selector(pin)), Self.button("✕", self, #selector(dismissPreview)),
        ])
        buttons.arrangedSubviews.last?.setAccessibilityLabel("Close")
        buttons.spacing = 6
        let ask = Self.button("Ask Capy", self, #selector(askCapy))
        ask.toolTip = "Ask, translate or summarize what’s in this shot"
        let calendar = Self.button("Calendar", self, #selector(addToCalendar))
        calendar.toolTip = "Add the event in this shot to Calendar"
        calendar.setAccessibilityLabel("Add to calendar")
        let table = Self.button("Copy table", self, #selector(copyTable))
        table.toolTip = "Copy the table in this shot, ready to paste into a spreadsheet"
        let more = NSStackView(views: [ask, calendar, table])
        more.spacing = 6
        let stack = NSStackView(views: [thumb, note, copy, buttons, more])
        stack.orientation = .vertical
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 10, left: 10, bottom: 10, right: 10)
        effect.addSubview(stack)
        stack.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: effect.leadingAnchor), stack.trailingAnchor.constraint(equalTo: effect.trailingAnchor),
            stack.topAnchor.constraint(equalTo: effect.topAnchor), stack.bottomAnchor.constraint(equalTo: effect.bottomAnchor),
            effect.widthAnchor.constraint(equalToConstant: 260),
            copy.widthAnchor.constraint(equalToConstant: 236), copy.heightAnchor.constraint(equalToConstant: 30),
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
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main ?? NSScreen.screens[0]
        let visible = screen.visibleFrame
        setFrame(NSRect(x: visible.maxX - size.width - 16, y: visible.minY + 16, width: size.width, height: size.height), display: true)
        orderFrontRegardless()
        hold(false)
    }

    func show(note text: String) {
        guard !copying else { return }  // the shot's own "saved" note doesn't replace "Copied"
        note.stringValue = text
        if let height = contentView?.fittingSize.height, isVisible {  // a longer note grows the preview upwards
            setFrame(NSRect(x: frame.minX, y: frame.minY, width: frame.width, height: height), display: true)
        }
        hold(false)
    }

    private func hold(_ inside: Bool) {
        timer?.invalidate()
        guard !copying else { return }
        timer = inside ? nil : Timer.scheduledTimer(withTimeInterval: 6, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.close() }
        }
    }

    override func mouseEntered(with event: NSEvent) { hold(true) }
    override func mouseExited(with event: NSEvent) { if !dragging { hold(false) } }

    @objc private func edit() { close(); onEdit?() }
    @objc private func pin() { close(); onPin?() }

    /// Asked for by hand, so it copies with Capy Shield on too, like Copy on a pinned shot.
    @objc private func copyImage() {
        guard !copying else { return }
        timer?.invalidate()
        copying = true
        let image = image
        Task { [weak self] in
            let png = await Task.detached(priority: .userInitiated) { ScreenshotTool.png(image) }.value
            guard let png else {
                self?.copying = false
                self?.show(note: "Couldn’t copy this shot")
                return
            }
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setData(png, forType: .png)
            self?.note.stringValue = "Copied. Paste it anywhere."
            try? await Task.sleep(nanoseconds: 900_000_000)
            if self?.isVisible == true { self?.close() }
        }
    }

    @objc private func copyText() { guard !copying else { return }; note.stringValue = "Reading text…"; timer?.invalidate(); onCopyText?() }
    @objc private func copyTable() { guard !copying else { return }; note.stringValue = "Reading the table…"; timer?.invalidate(); onCopyTable?() }
    @objc private func askCapy() { guard !copying else { return }; close(); onAsk?(false) }
    @objc private func addToCalendar() { guard !copying else { return }; close(); onAsk?(true) }
    @objc private func dismissPreview() { close() }

    override func close() {
        timer?.invalidate()
        super.close()
        onClosed?()
        onClosed = nil
    }
}

/// A main button that keeps the accent color. macOS draws its own ones gray in a window that isn't active, and the
/// preview never is.
@MainActor
final class AccentButton: NSButton {
    override func draw(_ dirtyRect: NSRect) {
        let shape = NSBezierPath(roundedRect: bounds, xRadius: 8, yRadius: 8)
        NSColor.controlAccentColor.setFill()
        shape.fill()
        if isHighlighted {
            NSColor.black.withAlphaComponent(0.2).setFill()
            shape.fill()
        }
        let text = NSAttributedString(string: title, attributes: [.font: NSFont.systemFont(ofSize: 13, weight: .semibold),
                                                                  .foregroundColor: NSColor.alternateSelectedControlTextColor])
        let size = text.size()
        text.draw(at: CGPoint(x: bounds.midX - size.width / 2, y: bounds.midY - size.height / 2))
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

/// The preview's picture: a click edits the shot, a drag hands its PNG to another app.
@MainActor
final class ShotThumbnail: NSImageView, NSDraggingSource {
    var onClick: (() -> Void)?
    var file: (() -> URL?)?
    /// Whether a drag is under way, and whether it just ended in a drop.
    var onDrag: ((Bool, Bool) -> Void)?
    private var pressed: CGPoint?

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) { pressed = event.locationInWindow }

    override func mouseUp(with event: NSEvent) {
        if pressed != nil { onClick?() }
        pressed = nil
    }

    override func mouseDragged(with event: NSEvent) {
        guard let pressed, hypot(event.locationInWindow.x - pressed.x, event.locationInWindow.y - pressed.y) > 4 else { return }
        self.pressed = nil
        guard let url = file?(), let image, image.size.width > 0, image.size.height > 0 else { return NSSound.beep() }
        let fit = min(bounds.width / image.size.width, bounds.height / image.size.height, 1)
        let size = CGSize(width: image.size.width * fit, height: image.size.height * fit)
        let item = NSDraggingItem(pasteboardWriter: url as NSURL)
        item.setDraggingFrame(CGRect(x: bounds.midX - size.width / 2, y: bounds.midY - size.height / 2,
                                     width: size.width, height: size.height), contents: image)
        onDrag?(true, false)
        beginDraggingSession(with: [item], event: event, source: self)
    }

    func draggingSession(_ session: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation { .copy }

    func draggingSession(_ session: NSDraggingSession, endedAt screenPoint: NSPoint, operation: NSDragOperation) {
        onDrag?(false, !operation.isEmpty)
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
            let width = 4 * scale * mark.size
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
                let size = 20 * scale * mark.size
                let font = NSFont.systemFont(ofSize: size, weight: .bold)
                let edge: [NSAttributedString.Key: Any] = [
                    .font: font, .strokeColor: ShotGeometry.components(mark.color).0 + ShotGeometry.components(mark.color).1 > 1.4
                        ? NSColor.black.withAlphaComponent(0.6) : NSColor.white.withAlphaComponent(0.8),
                    .strokeWidth: 6,
                ]
                // The letters go over their edge: stroked in one go, the edge also shows where a letter's shapes overlap.
                (mark.text as NSString).draw(at: mark.start, withAttributes: edge)
                (mark.text as NSString).draw(at: mark.start, withAttributes: [.font: font, .foregroundColor: ink])
            case .step:
                let radius = 14 * scale * mark.size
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
                path.lineWidth = max(1, scale * mark.size)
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
        let screen = NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main
        let start = ShotGeometry.pinFrame(size: pointSize, pointer: mouse, area: screen?.visibleFrame ?? .zero)
        zoom = pointSize.width > 0 ? start.width / pointSize.width : 1
        super.init(contentRect: start,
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
