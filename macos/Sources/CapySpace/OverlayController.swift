import AppKit
import WebKit
import CapyCore

/// A borderless panel that can take the keyboard (plain borderless windows can't become key).
final class OverlayPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

/// The strip under a window's transparent title bar, above the web view: the page can't act as a title bar, so this
/// view moves the window (double-click zooms it, as the title bar would). The page reports how wide it should be.
final class TitlebarDragView: NSView {
    static let height: CGFloat = 28

    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 {
            window?.performZoom(nil)
        } else {
            window?.performDrag(with: event)
        }
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

/// The Mac counterpart of overlay/MyRecallOverlay/Program.cs: one long-lived WKWebView keeps the hub loaded so it
/// appears instantly. Between uses the panel is ordered out (the page stays loaded); "show" puts it over the screen
/// with the pointer, takes focus, and "hide" gives focus back to the app you were in.
@MainActor
final class OverlayController: NSObject {
    private let paths: CapyPaths
    private let client: HubClient
    let hub: HubOrigin
    private let panel: OverlayPanel
    private let webView: WKWebView
    private let glass: NSVisualEffectView
    private let titlebarDrag = TitlebarDragView()
    private var ruleList: WKContentRuleList?
    private let quickLook = QuickLookSheet()
    private var quickLookRequest = 0
    private var selection: [String: String]?

    private(set) var isShown = false
    private(set) var isReady = false
    private var awaitingReveal = false
    /// A view asked for before the page was ready, and when: it opens once loaded, unless that's over 30 s later.
    private var pending: (view: String, at: Date, imageJob: String?)?
    private var warmShowStarted: DispatchTime?
    private var measuringComposer = false
    private var mainResponseOK = false
    private var previousApp: NSRunningApplication?
    private var retryDelay: TimeInterval = 1
    private var loadGeneration = 0
    private var retryTimer: Timer?
    private var revealTimer: Timer?
    private var lastLoadError: String?
    private(set) var workspace = false
    private var workspaceFrame: NSRect?
    private static let zoomLevels = [75, 90, 100, 110, 125, 150, 175, 200]
    private static let zoomPreference = "WorkspaceZoomPercent"
    var zoomPercent: Int {
        let saved = UserDefaults.standard.integer(forKey: Self.zoomPreference)
        return Self.zoomLevels.contains(saved) ? saved : 100
    }
    var canZoomIn: Bool { zoomPercent < (Self.zoomLevels.last ?? 100) }
    var canZoomOut: Bool { zoomPercent > (Self.zoomLevels.first ?? 100) }
    var onMediaSetup: (() -> Void)?
    var onPrivacySetup: (() -> Void)?
    var onCheckForUpdates: (() -> Void)?
    var onCheckShortcuts: (() -> Void)?
    /// Settings saved new shortcuts to config.json: register them again and say which ones another app holds.
    var onReloadShortcuts: (() -> [String])?
    var onToggleCaptions: (() -> Void)?
    /// Ask Capy started a reply, finished one (with its text, for the notch island's peek), or stopped one.
    enum AnswerEvent { case started, finished(String), ended }
    var onAnswer: ((AnswerEvent) -> Void)?
    /// The overlay opened or closed.
    var onVisibilityChange: (() -> Void)?
    /// On screen and in front: the overlay, or the window while Capy is the active app.
    var isOnScreen: Bool { isShown && panel.isVisible && (!workspace || NSApp.isActive) }

    /// Reload the hub now (the server restarted), instead of waiting for the next retry.
    func reload() {
        retryDelay = 1
        load()
    }

    /// Called whenever the server becomes reachable or unreachable, for the menu bar.
    var onAvailabilityChange: ((Bool) -> Void)?

    init(paths: CapyPaths, hub: HubOrigin, client: HubClient) {
        self.paths = paths
        self.hub = hub
        self.client = client

        let configuration = WKWebViewConfiguration()
        let content = WKUserContentController()
        content.addUserScript(WKUserScript(source: WebBridge.userScript, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        configuration.userContentController = content
        configuration.websiteDataStore = .default()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        configuration.mediaTypesRequiringUserActionForPlayback = []
        webView = WKWebView(frame: .zero, configuration: configuration)
        webView.setValue(false, forKey: "drawsBackground")  // no white flash before the page paints

        panel = OverlayPanel(contentRect: NSRect(x: 0, y: 0, width: 800, height: 600),
                             styleMask: [.borderless], backing: .buffered, defer: false)
        glass = NSVisualEffectView(frame: panel.contentRect(forFrameRect: panel.frame))
        super.init()

        content.add(WeakScriptHandler(self), name: WebBridge.handlerName)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.pageZoom = Double(zoomPercent) / 100
        panel.delegate = self

        panel.title = "Capy Space"
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.animationBehavior = .none
        // Keep Capy out of screenshots, screen sharing and its own screen history (WDA_EXCLUDEFROMCAPTURE on Windows).
        panel.sharingType = .none
        // The glass: a live blur of whatever is behind the panel (the Windows host blurs a screenshot instead, which
        // on a Mac would need Screen Recording permission). With Reduce Transparency on, macOS draws it solid and the
        // page uses its own opaque background.
        glass.material = .hudWindow
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.autoresizingMask = [.width, .height]
        webView.frame = glass.bounds
        webView.autoresizingMask = [.width, .height]
        if #available(macOS 12.0, *) { webView.underPageBackgroundColor = .clear }
        glass.addSubview(webView)
        titlebarDrag.isHidden = true
        titlebarDrag.autoresizingMask = [.minYMargin]
        glass.addSubview(titlebarDrag)
        panel.contentView = glass

        NotificationCenter.default.addObserver(self, selector: #selector(appDidResignActive),
                                               name: NSApplication.didResignActiveNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(displayParametersChanged),
                                               name: NSApplication.didChangeScreenParametersNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(systemColorsChanged),
                                               name: NSColor.systemColorsDidChangeNotification, object: nil)
    }

    // MARK: Startup

    /// Compiles the "hub only" content rules, then loads the hub. Nothing loads if the rules can't be installed.
    func boot() {
        WKContentRuleListStore.default().compileContentRuleList(
            forIdentifier: "capy-hub-only-\(hub.port)", encodedContentRuleList: hub.contentRuleListJSON
        ) { [weak self] list, error in
            Task { @MainActor in
                guard let self else { return }
                guard let list else {
                    self.log("content rules failed: \(error?.localizedDescription ?? "unknown")")
                    self.lastLoadError = "Capy Space couldn't set up its network protection."
                    return
                }
                self.ruleList = list
                self.webView.configuration.userContentController.add(list)
                self.load()
            }
        }
    }

    private func load() {
        retryTimer?.invalidate()
        retryTimer = nil
        guard ruleList != nil else { return }
        loadGeneration += 1
        let generation = loadGeneration
        client.call("/api/hub/launch-code") { [weak self] reply in
            guard let self, self.loadGeneration == generation else { return }
            guard let code = reply?["code"] as? String, let url = self.hub.startupURL(code: code) else {
                self.lastLoadError = "Waiting for Capy Space’s own local service."
                self.scheduleRetry()
                return
            }
            self.webView.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData))
        }
    }

    func serviceUnavailable(message: String? = nil) {
        loadGeneration += 1
        webView.stopLoading()
        webView.evaluateJavaScript("window.location.replace('about:blank')", completionHandler: nil)
        isReady = false
        lastLoadError = message
        if isShown { hide(restoreFocus: false) }
        onAvailabilityChange?(false)
    }

    /// The server may start after this app (or restart): keep trying, backing off to 15 s.
    private func scheduleRetry() {
        if isReady { isReady = false; onAvailabilityChange?(false) }
        retryTimer?.invalidate()
        retryTimer = Timer.scheduledTimer(withTimeInterval: retryDelay, repeats: false) { [weak self] _ in
            Task { @MainActor in self?.load() }
        }
        retryDelay = min(retryDelay * 2, 15)
    }

    // MARK: Commands (the same verbs as the Windows host: show [view], hide, toggle)

    func toggle(view: String = "home") {
        isShown ? hide(restoreFocus: true) : show(view: view)
    }

    func toggleWorkspace() {
        if workspace { workspaceFrame = panel.frame }
        workspace.toggle()
        panel.styleMask = workspace ? [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView] : [.borderless]
        // As a window: a transparent title bar over a full-height sidebar material, like Finder or Notes. As the
        // overlay: the HUD glass. The page draws its reading area solid either way.
        panel.titlebarAppearsTransparent = workspace
        panel.titleVisibility = workspace ? .hidden : .visible
        glass.material = workspace ? .sidebar : .hudWindow
        glass.state = workspace ? .followsWindowActiveState : .active
        titlebarDrag.isHidden = !workspace
        sendAppearance()
        panel.level = workspace ? .normal : .statusBar
        panel.isFloatingPanel = !workspace
        panel.hasShadow = workspace
        panel.collectionBehavior = workspace ? [.managed, .fullScreenPrimary] : [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
        panel.sharingType = .none
        fitPanel()
        if isShown { focus() } else { show() }
    }

    func changeZoom(by steps: Int) {
        guard let current = Self.zoomLevels.firstIndex(of: zoomPercent),
              Self.zoomLevels.indices.contains(current + steps) else { return }
        setZoom(percent: Self.zoomLevels[current + steps])
    }

    func resetZoom() { setZoom(percent: 100) }

    private func setZoom(percent: Int) {
        webView.pageZoom = Double(percent) / 100
        UserDefaults.standard.set(percent, forKey: Self.zoomPreference)
    }

    private func fitPanel() {
        guard let screen = currentScreen() else { return }
        if workspace {
            let bounds = screen.visibleFrame
            var frame = workspaceFrame ?? bounds.insetBy(dx: bounds.width * 0.14, dy: bounds.height * 0.12)
            frame.size.width = min(frame.width, bounds.width)
            frame.size.height = min(frame.height, bounds.height)
            frame.origin.x = max(bounds.minX, min(frame.minX, bounds.maxX - frame.width))
            frame.origin.y = max(bounds.minY, min(frame.minY, bounds.maxY - frame.height))
            panel.setFrame(frame, display: false)
        } else {
            fitOverlay(to: screen)
        }
    }

    private func fitOverlay(to screen: NSScreen) {
        // The panel sits above regular windows, so leave the system's menu bar and Dock outside its hit area.
        let frame = OverlayLayout.usableFrame(screenFrame: screen.frame, visibleFrame: screen.visibleFrame,
                                             safeArea: screen.safeAreaInsets)
        guard !frame.isEmpty, frame != panel.frame else { return }
        panel.setFrame(frame, display: panel.isVisible)
    }

    @objc private func displayParametersChanged() {
        guard isShown, !workspace, let screen = panel.screen ?? currentScreen() else { return }
        fitOverlay(to: screen)
    }

    func show(view: String = "home", imageJob: String? = nil) {
        closeQuickLook()
        if view != "home" { selection = nil }
        guard isReady, hub.isHubPage(webView.url?.absoluteString) else {
            pending = (view, Date(), imageJob)
            if webView.isLoading { return }  // opens when the load in progress finishes
            if lastLoadError != nil { explainUnavailable() }
            load()  // try now instead of waiting for the next retry
            return
        }
        var message = ["type": "show", "view": view]
        if view == "create", let imageJob, imageJob.range(of: #"^[0-9a-f]{12}$"#, options: .regularExpression) != nil {
            message["job"] = imageJob
        }
        if isShown {  // already up: just switch page
            measuringComposer = false
            post(message) { [weak self] in self?.deliverSelection() }
            focus()
            return
        }
        warmShowStarted = .now()
        measuringComposer = view == "home"
        let front = NSWorkspace.shared.frontmostApplication
        if front?.processIdentifier != ProcessInfo.processInfo.processIdentifier { previousApp = front }
        fitPanel()
        isShown = true
        awaitingReveal = true
        // The page tints the native blur and switches to a solid background with Reduce Transparency.
        message["bg"] = "native"
        post(message) { [weak self] in
            self?.reveal("delivered")
        }
        revealTimer?.invalidate()
        revealTimer = Timer.scheduledTimer(withTimeInterval: 0.16, repeats: false) { [weak self] _ in
            Task { @MainActor in self?.reveal("timeout") }
        }
        onVisibilityChange?()
    }

    func hide(restoreFocus: Bool) {
        warmShowStarted = nil
        measuringComposer = false
        selection = nil
        closeQuickLook()
        guard isShown else { return }
        isShown = false
        awaitingReveal = false
        revealTimer?.invalidate()
        if workspace { workspaceFrame = panel.frame }
        panel.orderOut(nil)
        post(["type": "hide"])
        onVisibilityChange?()
        if restoreFocus, NSApp.isActive {  // never leave the keyboard with an invisible window
            if let previousApp, !previousApp.isTerminated {
                previousApp.activate(options: [])
            } else {
                NSApp.hide(nil)
            }
        }
        previousApp = nil
    }

    private func reveal(_ why: String) {
        revealTimer?.invalidate()
        guard awaitingReveal, isShown, isReady else { return }
        awaitingReveal = false
        panel.orderFrontRegardless()
        focus()
        deliverSelection()
        if let start = warmShowStarted {
            let elapsed = (DispatchTime.now().uptimeNanoseconds - start.uptimeNanoseconds) / 1_000_000
            log("show (\(why)) visible_ms=\(elapsed)")
        }
    }

    private func focus() {
        NSApp.activate(ignoringOtherApps: true)
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(webView)
    }

    func showSelection(_ receipt: [String: String]) {
        selection = receipt
        show()
    }

    private func deliverSelection() {
        guard isShown, let selection else { return }
        self.selection = nil
        post(["type": "service-selection", "selection": selection])
    }

    private func closeQuickLook() {
        quickLookRequest += 1
        quickLook.dismiss()
    }

    private func previewFile(_ id: String) {
        guard isShown, id.range(of: #"^[1-9][0-9]{0,18}\.[0-9a-f]{64}$"#, options: .regularExpression) != nil else { return }
        quickLookRequest += 1
        let request = quickLookRequest
        client.call("/api/native/quick-look?id=\(id)") { [weak self] reply in
            guard let self, self.isShown, request == self.quickLookRequest else { return }
            if let path = reply?["path"] as? String,
               self.quickLook.show(URL(fileURLWithPath: path), in: self.panel) { return }
            self.post(["type": "quick-look-error"])
        }
    }

    // MARK: Appearance: the system accent color and whether the page is in a window

    /// The accent as the user picked it in System Settings, resolved for light and dark appearance.
    private func accentHex(_ name: NSAppearance.Name) -> String? {
        guard let appearance = NSAppearance(named: name) else { return nil }
        var hex: String?
        appearance.performAsCurrentDrawingAppearance {
            guard let color = NSColor.controlAccentColor.usingColorSpace(.sRGB) else { return }
            let parts = [color.redComponent, color.greenComponent, color.blueComponent]
                .map { Int((max(0, min(1, $0)) * 255).rounded()) }
            hex = String(format: "#%02x%02x%02x", parts[0], parts[1], parts[2])
        }
        return hex
    }

    private func sendAppearance() {
        var message: [String: Any] = ["type": "appearance", "window": workspace]
        if let light = accentHex(.aqua), let dark = accentHex(.darkAqua) {
            message["accent"] = ["light": light, "dark": dark]
        }
        post(message)
    }

    @objc private func systemColorsChanged() { sendAppearance() }

    /// The page reports the sidebar's right edge in CSS pixels, or "full" when the layout has no sidebar.
    private func setTitlebarDrag(_ value: String) {
        let bounds = glass.bounds
        let width: CGFloat
        if value == "full" {
            width = bounds.width
        } else if let css = Double(value), css >= 0, css <= 4000 {
            width = min(bounds.width, CGFloat(css) * webView.pageZoom)
        } else {
            return
        }
        titlebarDrag.frame = NSRect(x: 0, y: bounds.height - TitlebarDragView.height,
                                    width: width, height: TitlebarDragView.height)
        // A full-width strip only exists in the narrow layout, where the page leaves the same band empty.
        titlebarDrag.autoresizingMask = value == "full" ? [.width, .minYMargin] : [.minYMargin]
    }

    private func currentScreen() -> NSScreen? {
        let mouse = NSEvent.mouseLocation
        let screens = NSScreen.screens
        return screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main ?? screens.first
    }

    private func post(_ message: [String: Any], then: (() -> Void)? = nil) {
        guard isReady, hub.isHubPage(webView.url?.absoluteString), let script = WebBridge.deliver(message) else {
            then?()
            return
        }
        webView.evaluateJavaScript(script) { _, _ in then?() }
    }

    private func explainUnavailable() {
        let alert = NSAlert()
        alert.messageText = "Capy Space isn't ready yet"
        alert.informativeText = (lastLoadError ?? "The local service isn't answering.")
            + "\n\nIt opens as soon as the service on port \(hub.port) is running."
        alert.addButton(withTitle: "OK")
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
    }

    // Clicking into another app hides Capy, like Spotlight. Its own sheets and panels (file pickers, alerts) keep
    // the app active, so they don't count.
    @objc private func appDidResignActive() {
        if !workspace && isShown && !awaitingReveal { hide(restoreFocus: false) }
    }

    fileprivate func received(_ message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, isReady,
              hub.isHubPage(message.frameInfo.request.url?.absoluteString),
              hub.isHubPage(webView.url?.absoluteString),
              let text = message.body as? String else { return }
        switch text {
        case "hide": hide(restoreFocus: true)
        case "media-setup": onMediaSetup?()
        case "open-privacy": onPrivacySetup?()
        case "check-for-updates": onCheckForUpdates?()
        case "check-shortcuts": onCheckShortcuts?()
        case "reload-shortcuts": post(["type": "shortcuts-applied", "failed": onReloadShortcuts?() ?? []])
        case "toggle-captions": onToggleCaptions?()
        case "toggle-workspace": toggleWorkspace()
        case "quick-look-close": closeQuickLook()
        case "ready", "prepped": reveal(text)
        case "answer-start": onAnswer?(.started)
        case "answer-end": onAnswer?(.ended)
        case "composer-ready":
            if isShown, panel.isKeyWindow, measuringComposer, let start = warmShowStarted {
                measuringComposer = false
                warmShowStarted = nil
                let elapsed = (DispatchTime.now().uptimeNanoseconds - start.uptimeNanoseconds) / 1_000_000
                log("composer_ready_ms=\(elapsed)")
            }
        default:
            if text.hasPrefix("quick-look:") { previewFile(String(text.dropFirst("quick-look:".count))) }
            if text.hasPrefix("answer-done:") { onAnswer?(.finished(String(text.dropFirst("answer-done:".count).prefix(400)))) }
            if text.hasPrefix("titlebar-drag:") { setTitlebarDrag(String(text.dropFirst("titlebar-drag:".count))) }
        }
    }

    func log(_ text: String) {
        let line = "\(ISO8601DateFormatter().string(from: Date())) \(text)\n"
        guard let data = line.data(using: .utf8) else { return }
        if let handle = try? FileHandle(forWritingTo: paths.log) {
            handle.seekToEndOfFile()
            handle.write(data)
            try? handle.close()
        } else {
            try? data.write(to: paths.log)
        }
    }
}

// MARK: Navigation: only the hub, and only its home page may talk to the host

extension OverlayController: WKNavigationDelegate {
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        let url = navigationAction.request.url?.absoluteString
        if url == "about:blank" && !isReady { decisionHandler(.allow); return }
        if navigationAction.shouldPerformDownload, navigationAction.sourceFrame.isMainFrame,
           hub.isHubPage(navigationAction.sourceFrame.request.url?.absoluteString),
           hub.contains(url) || (url?.hasPrefix("blob:http://127.0.0.1:\(hub.port)/") == true) {
            decisionHandler(.download)
        } else { decisionHandler(hub.contains(url) ? .allow : .cancel) }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if navigationResponse.isForMainFrame {
            let status = (navigationResponse.response as? HTTPURLResponse)?.statusCode ?? 0
            mainResponseOK = (200..<300).contains(status)
        }
        decisionHandler(hub.contains(navigationResponse.response.url?.absoluteString) ? .allow : .cancel)
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        isReady = false
        mainResponseOK = false
        if isShown {  // the page is reloading under the user: hide, and come back once it's loaded
            pending = ("home", Date(), nil)
            hide(restoreFocus: false)
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if webView.url?.absoluteString == "about:blank" { return }
        guard mainResponseOK, hub.isHubPage(webView.url?.absoluteString) else {
            lastLoadError = "The local service answered, but not with the Capy Space page."
            scheduleRetry()
            return
        }
        isReady = true
        lastLoadError = nil
        retryDelay = 1
        onAvailabilityChange?(true)
        sendAppearance()
        if let request = pending {
            pending = nil
            if Date().timeIntervalSince(request.at) < 30 { show(view: request.view, imageJob: request.imageJob) }
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        lastLoadError = "The local service isn't answering (\(error.localizedDescription))."
        scheduleRetry()
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        lastLoadError = "The Capy Space page didn't finish loading (\(error.localizedDescription))."
        scheduleRetry()
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        log("web content process ended; reloading")
        if isShown { hide(restoreFocus: true) }
        isReady = false
        load()
    }
}

extension OverlayController: NSWindowDelegate, WKDownloadDelegate {
    func windowShouldClose(_ sender: NSWindow) -> Bool {
        hide(restoreFocus: true)
        return false
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        guard isShown else { completionHandler(nil); return }
        let save = NSSavePanel()
        save.nameFieldStringValue = (suggestedFilename as NSString).lastPathComponent
        save.beginSheetModal(for: panel) { result in completionHandler(result == .OK ? save.url : nil) }
    }
}

// MARK: Pop-ups, file pickers and dialogs (WKWebView ignores them unless the host implements them)

extension OverlayController: WKUIDelegate {
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        // Capy's own images open in the page's lightbox instead of a hidden second window; nothing else opens.
        if let url = navigationAction.request.url?.absoluteString, hub.isLightboxImage(url),
           navigationAction.sourceFrame.isMainFrame, hub.isHubPage(webView.url?.absoluteString),
           let data = try? JSONSerialization.data(withJSONObject: [url]),
           let json = String(data: data, encoding: .utf8) {
            webView.evaluateJavaScript("window.mrLightbox && mrLightbox(\(json)[0])")
        }
        return nil
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let open = NSOpenPanel()
        open.allowsMultipleSelection = parameters.allowsMultipleSelection
        open.canChooseDirectories = parameters.allowsDirectories
        open.canChooseFiles = true
        open.level = .modalPanel
        open.beginSheetModal(for: panel) { response in
            completionHandler(response == .OK ? open.urls : nil)
        }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = dialog(message)
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: panel) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = dialog(message)
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: panel) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let alert = dialog(prompt)
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 280, height: 24))
        field.stringValue = defaultText ?? ""
        alert.accessoryView = field
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = field
        alert.beginSheetModal(for: panel) { completionHandler($0 == .alertFirstButtonReturn ? field.stringValue : nil) }
    }

    private func dialog(_ text: String) -> NSAlert {
        let alert = NSAlert()
        alert.messageText = "Capy Space"
        alert.informativeText = text
        return alert
    }
}

/// WKUserContentController keeps a strong reference to its handlers; this breaks the cycle.
private final class WeakScriptHandler: NSObject, WKScriptMessageHandler {
    weak var owner: OverlayController?
    init(_ owner: OverlayController) { self.owner = owner }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        MainActor.assumeIsolated { owner?.received(message) }
    }
}
