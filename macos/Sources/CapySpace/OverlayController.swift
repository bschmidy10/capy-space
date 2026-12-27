import AppKit
import ApplicationServices
import Carbon.HIToolbox
import WebKit
import CapyCore

/// A borderless panel that can take the keyboard (plain borderless windows can't become key).
final class OverlayPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
    var onCancel: (() -> Void)?
    override func cancelOperation(_ sender: Any?) { onCancel?() }

    // Local delivery only. Never inspect characters, key codes or the contents of the field.
    var receivedKey = false
    override func sendEvent(_ event: NSEvent) {
        if event.type == .keyDown { receivedKey = true }
        super.sendEvent(event)
    }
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

/// The inner edge of the compact side panel: drag it to change the panel's width, double-click it for the default.
final class SidePanelResizeHandle: NSView {
    static let width: CGFloat = 6
    var onDrag: ((CGFloat) -> Void)?
    var onEnd: (() -> Void)?
    var onReset: (() -> Void)?
    private var lastX: CGFloat = 0

    override func resetCursorRects() { addCursorRect(bounds, cursor: .resizeLeftRight) }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 { onReset?(); return }
        lastX = NSEvent.mouseLocation.x
    }

    override func mouseDragged(with event: NSEvent) {
        let x = NSEvent.mouseLocation.x
        onDrag?(lastX - x)  // the handle is on the left edge of a right-docked panel: moving left widens it
        lastX = x
    }

    override func mouseUp(with event: NSEvent) { onEnd?() }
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
    /// The panel's content: the glass (or, docked on macOS 26, Liquid Glass) and the side panel's resize handle.
    private let root = NSView()
    private let sideHandle = SidePanelResizeHandle()
    /// NSGlassEffectView while docked as the side panel on macOS 26 with transparency on; nil otherwise.
    private var liquidGlass: NSView?
    private var ruleList: WKContentRuleList?
    private let quickLook = QuickLookSheet()
    private var quickLookRequest = 0
    private var selection: [String: String]?

    private(set) var isShown = false
    private(set) var isReady = false
    private var awaitingReveal = false
    /// Counts shows and hides, so a show's late "delivered" callback can't reveal the panel for a newer show (which
    /// would flash the previous page for a frame).
    private var showGeneration = 0
    /// The page Capy last opened: the shortcut for the same page hides the hub, another page switches to it.
    private var currentView: String?
    /// When the web content process last ended, so a page that keeps crashing doesn't keep popping back up.
    private var crashTimes: [Date] = []
    /// A view asked for before the page was ready, and when: it opens once loaded, unless that's over 30 s later (or
    /// a few seconds, once Capy has said it isn't ready: `explained`).
    private var pending: (view: String, at: Date, explained: Bool)?
    private var warmShowStarted: DispatchTime?
    private var measuringComposer = false
    private var mainResponseOK = false
    private var previousApp: NSRunningApplication?
    private var retryDelay: TimeInterval = 1
    private var loadGeneration = 0
    private var retryTimer: Timer?
    private var revealTimer: Timer?
    private var keyTask: Task<Void, Never>?
    private var healthTask: Task<Void, Never>?
    private var probeNumber = 0
    private var recoveryDraft: String?
    private var restoringDraft = false
    private var lastLoadError: String?
    /// How the hub is presented: over the whole screen (the default), as a normal window, or as the compact side
    /// panel docked to the right edge (hubwin.toggle_dock on Windows).
    private var layout = OverlayPresentation()
    var presentation: WindowMode { layout.mode }
    private var escapeShortcut: GlobalHotKey?
    var workspace: Bool { presentation == .window }
    var isSidePanel: Bool { presentation == .sidePanel }
    private var workspaceFrame: NSRect?
    private var compactBox = false
    private var panelDisplayKey: String?
    private func displayKey(_ screen: NSScreen) -> String {
        let id = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value
        guard let id, let uuid = CGDisplayCreateUUIDFromDisplayID(id)?.takeRetainedValue() else { return screen.localizedName }
        return CFUUIDCreateString(nil, uuid) as String
    }
    private var arrangementKey: String {
        "PanelDisplay." + NSScreen.screens.map { displayKey($0) }.sorted().joined(separator: ".")
    }
    private static let sidePanelWidthPreference = "SidePanelWidth"
    private static let sidePanelRadius: CGFloat = 18
    private var sidePanelWidth: CGFloat? = {
        let saved = UserDefaults.standard.double(forKey: "SidePanelWidth")
        return saved > 0 ? CGFloat(saved) : nil
    }()
    private static let zoomLevels = [75, 90, 100, 110, 125, 150, 175, 200]
    private static let zoomPreference = "WorkspaceZoomPercent"
    var zoomPercent: Int {
        let saved = UserDefaults.standard.integer(forKey: Self.zoomPreference)
        return Self.zoomLevels.contains(saved) ? saved : 100
    }
    var canZoomIn: Bool { zoomPercent < (Self.zoomLevels.last ?? 100) }
    var canZoomOut: Bool { zoomPercent > (Self.zoomLevels.first ?? 100) }
    var onMediaSetup: (() -> Void)?
    var onDownloadModels: (() -> Void)?
    var onPrivacySetup: (() -> Void)?
    var onCheckForUpdates: (() -> Void)?
    var onCheckShortcuts: (() -> Void)?
    var onPermissionsCheckup: (() -> Void)?
    var onReportProblem: (() -> Void)?
    var onRemoveCapy: (() -> Void)?
    /// Settings saved new shortcuts to config.json: register them again and say which ones another app holds.
    var onReloadShortcuts: (() -> [String])?
    var onToggleCaptions: (() -> Void)?
    /// A Tools tile on the overlay's Ask Capy page asked to run a native tool ("run-tool:<id>"), such as Screenshot.
    var onRunTool: ((String) -> Void)?
    /// Whether Live Captions is showing, for the page's Captions tile ("tool-states" asks; the reply is a message).
    var captionsShown: (() -> Bool)?
    /// Settings asked about saved window layouts ("window-layouts[:save|:restore:<id>|:delete:<id>]").
    var onWindowLayouts: ((String, @escaping ([String: Any]) -> Void) -> Void)?
    /// Ask Capy started a reply, finished one (with its text, for the menu-bar icon's tooltip), or stopped one.
    enum AnswerEvent { case started, finished(String), ended }
    var onAnswer: ((AnswerEvent) -> Void)?
    /// The overlay opened or closed.
    var onVisibilityChange: (() -> Void)?
    /// On screen and in front: the overlay, the side panel (it floats over other apps), or the window while Capy is
    /// the active app.
    var isOnScreen: Bool { isShown && !awaitingReveal && panel.isVisible && (!workspace || NSApp.isActive) }
    /// On screen and taking the keyboard: the only time the Capy shortcut hides it.
    var isFocused: Bool { isOnScreen && NSApp.isActive && panel.isKeyWindow }
    /// The same shortcut can cancel a pending open, including during the keyboard handoff.
    var isInFront: Bool { isFocused || (presentation == .overlay && isShown) }
    /// The full-screen overlay sits just below the Dock and the menu bar, so when either is set to hide itself, it
    /// still slides in over Capy (the system's visible frame leaves them out when they stay put).
    private static let overlayLevel = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.dockWindow)) - 1)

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
        panel.onCancel = { [weak self] in
            guard let self, self.presentation == .overlay else { return }
            self.hide(restoreFocus: true)
        }
        sideHandle.onDrag = { [weak self] delta in self?.resizeSidePanel(by: delta) }
        sideHandle.onEnd = { [weak self] in self?.saveSidePanelWidth() }
        sideHandle.onReset = { [weak self] in self?.resetSidePanelWidth() }

        panel.title = "Capy Space"
        panel.becomesKeyOnlyIfNeeded = false
        panel.initialFirstResponder = webView
        panel.isFloatingPanel = true
        panel.level = Self.overlayLevel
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
        titlebarDrag.isHidden = true
        titlebarDrag.autoresizingMask = [.minYMargin]
        root.frame = glass.frame
        glass.frame = root.bounds
        root.addSubview(glass)
        // Keep one live WKWebView attached to the same window through every mode change.
        // Moving it through NSGlassEffectView.contentView can suspend the page and lose focus.
        root.addSubview(webView)
        root.addSubview(titlebarDrag)
        sideHandle.isHidden = true
        sideHandle.autoresizingMask = [.height, .maxXMargin]
        sideHandle.frame = NSRect(x: 0, y: 0, width: SidePanelResizeHandle.width, height: root.bounds.height)
        sideHandle.setAccessibilityElement(true)
        sideHandle.setAccessibilityRole(.splitter)
        sideHandle.setAccessibilityLabel("Side panel width")
        root.addSubview(sideHandle)
        panel.contentView = root

        NotificationCenter.default.addObserver(self, selector: #selector(appDidResignActive),
                                               name: NSApplication.didResignActiveNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(appDidBecomeActive),
                                               name: NSApplication.didBecomeActiveNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(displayParametersChanged),
                                               name: NSApplication.didChangeScreenParametersNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(systemColorsChanged),
                                               name: NSColor.systemColorsDidChangeNotification, object: nil)
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(accessibilityDisplayChanged),
            name: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil)
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(otherAppActivated(_:)),
            name: NSWorkspace.didActivateApplicationNotification, object: nil)
    }

    /// Reduce Transparency (or Increase Contrast, which turns it on) changed: the docked panel swaps between Liquid
    /// Glass and the solid material, and the page switches its own translucent tints for solid ones.
    @objc private func accessibilityDisplayChanged() {
        if isSidePanel { installSurface() }
        sendAppearance()
    }

    /// Don't reactivate Capy over an app the user deliberately switched to mid-handoff.
    @objc private func otherAppActivated(_ note: Notification) {
        let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
        guard presentation == .overlay, isShown, !NSApp.isActive, let app,
              app.processIdentifier != ProcessInfo.processInfo.processIdentifier else { return }
        if awaitingReveal, app.processIdentifier == previousApp?.processIdentifier { return }
        hide(restoreFocus: false)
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

    /// Both the main shortcut and double-tap ⌘ use nil. Open Ask Capy when hidden, or
    /// focus or dismiss the current page without requesting the window chooser.
    func toggle(view: String? = nil) {
        if awaitingReveal, view == nil || view == currentView { hide(restoreFocus: true); return }
        let decision = OverlayToggle.decide(requested: view, shown: isShown, onScreen: isOnScreen,
                                            focused: isInFront, currentView: currentView)
        if view == nil {
            log("toggle: \(decision) shown=\(isShown) onScreen=\(isOnScreen) focused=\(isFocused) "
                + "active=\(NSApp.isActive) key=\(panel.isKeyWindow) view=\(currentView ?? "-")")
        }
        apply(decision)
    }

    private func apply(_ decision: OverlayToggle) {
        switch decision {
        case .show(let page): show(view: page)
        case .focus:
            if presentation == .overlay { fitPanel() }  // to the display with the pointer
            focus()
        case .hide: hide(restoreFocus: true)
        }
    }

    func toggleWorkspace() {
        setPresentation(workspace ? .overlay : .window)
    }

    /// Dock the hub as the compact side panel, or put it back the way it was (the overlay or the window).
    func toggleSidePanel() {
        setPresentation(layout.dockToggle)
    }

    private func setPresentation(_ next: WindowMode, bringForward: Bool = true) {
        if next != presentation {
            if workspace { workspaceFrame = panel.frame }
            compactBox = false
            if next == .sidePanel, let screen = panel.screen ?? currentScreen() {
                UserDefaults.standard.set(displayKey(screen), forKey: arrangementKey)
            }
            layout.select(next)
            applyPresentation()
            fitPanel()
        }
        guard bringForward else { return }
        if isShown { focus() } else { show() }
    }

    private func closeHub() {
        hide(restoreFocus: true)
        setPresentation(layout.afterClose, bringForward: false)
    }

    private func applyPresentation() {
        let window = presentation == .window, docked = presentation == .sidePanel
        let style: NSWindow.StyleMask = window ? [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView] : [.borderless]
        if panel.styleMask != style { panel.styleMask = style }
        // As a window: a transparent title bar over a full-height sidebar material, like Finder or Notes. As the
        // overlay: the HUD glass. Docked: one rounded sheet of glass that goes flat while another app is in front,
        // so a panel left open beside your work doesn't keep re-blurring what scrolls behind it. The page draws its
        // reading surfaces solid either way.
        panel.titlebarAppearsTransparent = window
        panel.titleVisibility = window ? .hidden : .visible
        glass.material = window || docked ? .sidebar : .hudWindow
        glass.state = window || docked ? .followsWindowActiveState : .active
        titlebarDrag.isHidden = !window
        panel.level = window ? .normal : docked ? .floating : Self.overlayLevel
        panel.isFloatingPanel = !window
        panel.hasShadow = !(presentation == .overlay)
        panel.collectionBehavior = window ? [.managed, .fullScreenPrimary]
            : docked ? [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
            : [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
        panel.sharingType = .none
        installSurface()
        sendAppearance()
    }

    /// The side panel's surface: Liquid Glass on macOS 26 (unless Reduce Transparency is on, where the system draws
    /// the classic material solid), the rounded sidebar material before that. Otherwise the shared glass.
    private func installSurface() {
        let docked = isSidePanel
        var liquid: NSView?
        #if compiler(>=6.2)
        if #available(macOS 26.0, *), docked, !NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency {
            let view = (liquidGlass as? NSGlassEffectView) ?? NSGlassEffectView()
            view.cornerRadius = Self.sidePanelRadius
            liquid = view
        }
        #endif
        if let liquid {
            liquid.frame = root.bounds
            liquid.autoresizingMask = [.width, .height]
            if liquid.superview !== root { root.addSubview(liquid, positioned: .below, relativeTo: webView) }
            glass.isHidden = true
        } else {
            liquidGlass?.removeFromSuperview()
            glass.isHidden = false
        }
        liquidGlass = liquid
        glass.maskImage = docked && liquid == nil ? Self.roundedMask(Self.sidePanelRadius) : nil
        // The web view has its own layer; round it too so the page's corners follow the glass.
        webView.wantsLayer = true
        webView.layer?.cornerRadius = docked ? Self.sidePanelRadius : 0
        webView.layer?.masksToBounds = docked
        sideHandle.isHidden = !docked
        panel.invalidateShadow()
    }

    private static func roundedMask(_ radius: CGFloat) -> NSImage {
        let edge = 2 * radius + 1
        let image = NSImage(size: NSSize(width: edge, height: edge), flipped: false) { rect in
            NSColor.black.setFill()
            NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius).fill()
            return true
        }
        image.capInsets = NSEdgeInsets(top: radius, left: radius, bottom: radius, right: radius)
        image.resizingMode = .stretch
        return image
    }

    private func resizeSidePanel(by delta: CGFloat) {
        guard isSidePanel, let screen = panel.screen ?? currentScreen() else { return }
        sidePanelWidth = panel.frame.width + delta
        fitSidePanel(to: screen)
    }

    private func saveSidePanelWidth() {
        guard isSidePanel else { return }
        sidePanelWidth = panel.frame.width
        if let key = panelDisplayKey {
            UserDefaults.standard.set(Double(panel.frame.width), forKey: Self.sidePanelWidthPreference + "." + key)
            UserDefaults.standard.set(key, forKey: arrangementKey)
        }
    }

    private func resetSidePanelWidth() {
        sidePanelWidth = nil
        if let key = panelDisplayKey {
            UserDefaults.standard.removeObject(forKey: Self.sidePanelWidthPreference + "." + key)
        }
        if let screen = panel.screen ?? currentScreen() { fitSidePanel(to: screen) }
    }

    private func fitSidePanel(to screen: NSScreen) {
        let key = displayKey(screen)
        if panelDisplayKey != key {
            let saved = UserDefaults.standard.double(forKey: Self.sidePanelWidthPreference + "." + key)
            let legacy = UserDefaults.standard.double(forKey: Self.sidePanelWidthPreference)
            sidePanelWidth = saved > 0 ? CGFloat(saved) : (legacy > 0 ? CGFloat(legacy) : nil)
            panelDisplayKey = key
        }
        let frame = SidePanelLayout.frame(visible: screen.visibleFrame, preferredWidth: sidePanelWidth)
        guard !frame.isEmpty, frame != panel.frame else { return }
        panel.setFrame(frame, display: panel.isVisible)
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
            // A window stays on the display where it was left; only a first window follows the pointer.
            let frame = OverlayLayout.windowFrame(saved: workspaceFrame, visibleFrames: NSScreen.screens.map(\.visibleFrame),
                                                  pointerVisibleFrame: screen.visibleFrame)
            panel.setFrame(frame, display: false)
        } else if isSidePanel {
            fitSidePanel(to: screen)
        } else {
            fitOverlay(to: screen)
        }
    }

    private func fitOverlay(to screen: NSScreen) {
        // The panel sits above regular windows, so leave the system's menu bar and Dock outside its hit area.
        var frame = OverlayLayout.usableFrame(screenFrame: screen.frame, visibleFrame: screen.visibleFrame,
                                             safeArea: screen.safeAreaInsets)
        if compactBox {
            let scale = CGFloat(zoomPercent) / 100
            let width = min(frame.width, 720 * scale), height = min(frame.height, 234 * scale)
            frame = NSRect(x: frame.midX - width / 2, y: frame.minY + (frame.height - height) * 0.63,
                           width: width, height: height).integral
        }
        guard !frame.isEmpty, frame != panel.frame else { return }
        panel.setFrame(frame, display: panel.isVisible)
    }

    @objc private func displayParametersChanged() {
        guard isShown, !workspace, let screen = isSidePanel ? currentScreen() : (panel.screen ?? currentScreen()) else { return }
        if isSidePanel { fitSidePanel(to: screen) } else { fitOverlay(to: screen) }
    }

    func show(view: String = "home") {
        closeQuickLook()
        if view != "home" { selection = nil }
        guard isReady, hub.isHubPage(webView.url?.absoluteString) else {
            let explain = !webView.isLoading && lastLoadError != nil
            pending = (view, Date(), explain)
            if webView.isLoading { return }  // opens when the load in progress finishes
            if explain { explainUnavailable() }
            load()  // try now instead of waiting for the next retry
            return
        }
        currentView = view
        var message = ["type": "show", "view": view, "presentation": presentationName]
        if isShown {  // already up: just switch page
            measuringComposer = false
            if presentation == .overlay { fitPanel() }  // follow the pointer to another display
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
        showGeneration += 1
        let generation = showGeneration
        // Request activation inside the original shortcut, before the asynchronous trip through WebKit.
        // Keep the old page invisible until both the show message and the keyboard handoff have completed.
        if presentation == .overlay {
            if view == "home" { message["keyboardTicket"] = String(generation) }
            panel.receivedKey = false
            panel.alphaValue = 0
            focus()
        }
        // The page tints the native blur and switches to a solid background with Reduce Transparency.
        message["bg"] = "native"
        post(message) { [weak self] in
            guard let self, self.showGeneration == generation else { return }  // hidden, or shown again, since
            self.reveal("delivered")
        }
        revealTimer?.invalidate()
        revealTimer = Timer.scheduledTimer(withTimeInterval: 0.16, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.showGeneration == generation else { return }
                self.reveal("timeout")
            }
        }
        onVisibilityChange?()
    }

    func hide(restoreFocus: Bool) {
        warmShowStarted = nil
        measuringComposer = false
        selection = nil
        closeQuickLook()
        guard isShown else { return }
        if presentation == .overlay && !awaitingReveal {
            log("overlay keyboard delivered to panel=\(panel.receivedKey)")
        }
        isShown = false
        compactBox = false
        keyTask?.cancel()
        keyTask = nil
        healthTask?.cancel()
        healthTask = nil
        probeNumber += 1
        if !restoringDraft { recoveryDraft = nil }
        escapeShortcut = nil
        awaitingReveal = false
        showGeneration += 1
        currentView = nil
        revealTimer?.invalidate()
        if workspace { workspaceFrame = panel.frame }
        panel.orderOut(nil)
        panel.alphaValue = 1
        post(["type": "hide"])
        onVisibilityChange?()
        if restoreFocus, NSApp.isActive {  // never leave the keyboard with an invisible window
            if let previousApp, !previousApp.isTerminated {
                NSApp.yieldActivation(to: previousApp)
                previousApp.activate()
            } else {
                NSApp.hide(nil)
            }
        }
        previousApp = nil
    }

    private func reveal(_ why: String) {
        revealTimer?.invalidate()
        guard awaitingReveal, isShown, isReady, keyTask == nil else { return }
        if presentation == .overlay {
            let generation = showGeneration
            keyTask = Task { @MainActor [weak self] in
                // Activation and the key-window change can land on different run-loop passes.
                let delays: [UInt64] = [0, 16, 40, 80, 160, 240]
                for (index, delay) in delays.enumerated() {
                    if delay > 0 {
                        do { try await Task.sleep(nanoseconds: delay * 1_000_000) } catch { return }
                    }
                    guard let self, !Task.isCancelled, self.showGeneration == generation,
                          self.isShown, self.awaitingReveal else { return }
                    guard self.isReady else { self.hide(restoreFocus: true); return }
                    if self.presentation != .overlay {
                        self.focus()
                        self.finishReveal(why)
                        return
                    }
                    let front = NSWorkspace.shared.frontmostApplication?.processIdentifier
                    let ours = front == ProcessInfo.processInfo.processIdentifier
                    let blocked = self.panel.attachedSheet != nil || NSApp.modalWindow != nil
                    let conflict = ours && NSApp.isActive && !blocked ? self.otherKeyboardOwner() : nil
                    let owner = conflict ?? front
                    let changed = owner != nil && owner != getpid() && owner != self.previousApp?.processIdentifier
                    let decision = OverlayKeyboard.decide(active: NSApp.isActive, frontmost: ours && conflict == nil,
                        key: self.ownsKeyWindow, responder: self.webHasKeyboard,
                        switchedApps: changed, timedOut: index == delays.count - 1)
                    switch decision {
                    case .reveal:
                        self.finishReveal(why)
                        return
                    case .cancel:
                        self.log("overlay keyboard handoff cancelled switched=\(changed) active=\(NSApp.isActive) key=\(self.ownsKeyWindow)")
                        self.hide(restoreFocus: !changed && !blocked)
                        return
                    case .wait:
                        // A global shortcut can arrive while AppKit keeps the previous editor active.
                        // Give Launch Services one opportunity to activate the existing app. The
                        // next pass still has to verify ownership, even if the open request succeeds.
                        if OverlayKeyboard.needsWorkspaceActivation(attempt: index, active: NSApp.isActive && conflict == nil,
                                blocked: blocked, front: owner, previous: self.previousApp?.processIdentifier) {
                            self.requestWorkspaceActivation()
                        } else if !blocked && (index == 1 || index == 3 || (self.ownsKeyWindow && !self.webHasKeyboard)) {
                            self.focus()
                        }
                    }
                }
            }
        } else {
            focus()
            finishReveal(why)
        }
    }

    private func finishReveal(_ why: String) {
        keyTask = nil
        awaitingReveal = false
        panel.alphaValue = 1
        syncEscapeShortcut()
        if presentation == .overlay {
            log("overlay keyboard active=\(NSApp.isActive) key=\(ownsKeyWindow) web=\(webHasKeyboard)")
            if currentView == "home" { post(["type": "keyboard-ready", "ticket": String(showGeneration)]) }
        }
        onVisibilityChange?()
        monitorContent()
        deliverSelection()
        if let start = warmShowStarted {
            let elapsed = (DispatchTime.now().uptimeNanoseconds - start.uptimeNanoseconds) / 1_000_000
            log("show (\(why)) visible_ms=\(elapsed)")
        }
    }

    /// Probe only a visible hub. Two consecutive missed checks tolerate a slow paint
    /// or a trip through sleep. Reuse the process-crash retry limit on recovery.
    private func monitorContent() {
        healthTask?.cancel()
        let generation = showGeneration
        healthTask = Task { @MainActor [weak self] in
            var misses = 0
            while !Task.isCancelled {
                do { try await Task.sleep(nanoseconds: 3_000_000_000) } catch { return }
                guard let self, self.isShown, self.showGeneration == generation else { return }
                guard self.isReady, self.panel.isVisible, self.panel.attachedSheet == nil,
                      NSApp.modalWindow == nil, !self.webView.isLoading else { misses = 0; continue }
                self.probeNumber += 1
                let probe = self.probeNumber
                let script = """
                    (() => {
                      const main = document.querySelector('#main');
                      return !!main?.childElementCount && !!main.getClientRects().length &&
                        !document.body.classList.contains('overlay-hidden');
                    })()
                    """
                self.checkContent(script, probe: probe)
                do { try await Task.sleep(nanoseconds: 3_000_000_000) } catch { return }
                guard self.isShown, self.showGeneration == generation else { return }
                if self.panel.attachedSheet != nil || NSApp.modalWindow != nil { misses = 0; continue }
                misses = self.probeNumber == probe ? misses + 1 : 0
                if misses >= 2 {
                    self.log("visible hub stopped responding; reloading")
                    self.recoverContent()
                    return
                }
            }
        }
    }

    // Keep the evaluation independent of its deadline. An unresponsive process may never answer.
    private func checkContent(_ script: String, probe: Int) {
        webView.evaluateJavaScript(script) { [weak self] result, _ in
            guard let self, self.probeNumber == probe, result as? Bool == true else { return }
            self.probeNumber += 1
        }
    }

    private var ownsKeyWindow: Bool { panel.isKeyWindow && NSApp.keyWindow === panel }

    private var webHasKeyboard: Bool {
        guard let view = panel.firstResponder as? NSView else { return false }
        return view === webView || view.isDescendant(of: webView)
    }

    /// AppKit can report a key window while another app's floating editor still owns input.
    /// With existing Accessibility access, compare process identity only. WebKit can host an
    /// editor out of process, so a content process by itself isn't evidence of a conflict.
    private func otherKeyboardOwner() -> pid_t? {
        guard AXIsProcessTrusted() else { return nil }
        let system = AXUIElementCreateSystemWide()
        func owner(_ attribute: String) -> pid_t? {
            var item: CFTypeRef?
            guard AXUIElementCopyAttributeValue(system, attribute as CFString, &item) == .success,
                  let item, CFGetTypeID(item) == AXUIElementGetTypeID() else { return nil }
            var pid: pid_t = 0
            guard AXUIElementGetPid(item as! AXUIElement, &pid) == .success, pid > 0 else { return nil }
            return pid
        }
        if let app = owner(kAXFocusedApplicationAttribute), app != getpid() { return app }
        if let previous = previousApp?.processIdentifier,
           owner(kAXFocusedUIElementAttribute) == previous { return previous }
        return nil
    }

    @objc private func appDidBecomeActive() {
        syncEscapeShortcut()
        guard awaitingReveal, presentation == .overlay, panel.attachedSheet == nil,
              NSApp.modalWindow == nil else { return }
        // AppKit can deliver activation after the first makeKeyAndOrderFront.
        panel.makeKey()
        panel.makeFirstResponder(webView)
    }

    private func requestWorkspaceActivation() {
        let url = Bundle.main.bundleURL
        guard url.pathExtension == "app" else { return }
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        config.createsNewApplicationInstance = false
        config.allowsRunningApplicationSubstitution = false
        config.addsToRecentItems = false
        config.promptsUserIfNeeded = false
        log("overlay keyboard requesting workspace activation")
        NSWorkspace.shared.openApplication(at: url, configuration: config, completionHandler: nil)
    }

    private func focus() {
        // Escape can hide the entire accessory app when there was no prior app to restore.
        if NSApp.isHidden { NSApp.unhideWithoutActivation() }
        if panel.isMiniaturized { panel.deminiaturize(nil) }
        NSApp.activate()
        panel.makeKeyAndOrderFront(nil)
        if !webHasKeyboard { panel.makeFirstResponder(webView) }
        syncEscapeShortcut()
    }

    /// Only while macOS refused activation. Once active, the WebView handles Escape,
    /// including input-method composition, and sheets keep their own cancel behavior.
    @objc private func syncEscapeShortcut() {
        guard layout.needsEscapeShortcut(visible: isShown && panel.isVisible, active: NSApp.isActive) else {
            escapeShortcut = nil
            return
        }
        guard escapeShortcut == nil else { return }
        escapeShortcut = GlobalHotKey(keyCode: UInt32(kVK_Escape), modifiers: 0) { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.escapeShortcut != nil else { return }
                self.hide(restoreFocus: false)
            }
        }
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

    /// The page to reopen after the page reloads under the user: the one they were on, except the window-context
    /// chooser, which would attach whichever window is in front by then.
    private var resumeView: String {
        guard let currentView, currentView != "context" else { return "home" }
        return currentView
    }

    /// How the page is presented, so it knows what Esc should do (only the full-screen overlay closes on Esc).
    private var presentationName: String {
        switch presentation {
        case .overlay: return "overlay"
        case .window: return "window"
        case .sidePanel: return "side-panel"
        }
    }

    private func sendAppearance() {
        // Reduce Transparency: WebKit doesn't report it to the page (prefers-reduced-transparency), so say it here.
        var message: [String: Any] = ["type": "appearance", "window": workspace, "panel": isSidePanel,
                                      "presentation": presentationName,
                                      "reduceTransparency": NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency]
        if let light = accentHex(.aqua), let dark = accentHex(.darkAqua) {
            message["accent"] = ["light": light, "dark": dark]
        }
        post(message)
    }

    @objc private func systemColorsChanged() { sendAppearance() }

    /// The page reports the sidebar's right edge in CSS pixels, or "full" when the layout has no sidebar.
    private func setTitlebarDrag(_ value: String) {
        let bounds = root.bounds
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
        if isSidePanel, let saved = UserDefaults.standard.string(forKey: arrangementKey),
           let preferred = screens.first(where: { displayKey($0) == saved }) { return preferred }
        return screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main ?? screens.first
    }

    /// Sends the page a message it didn't ask for (a layout saved from the menu bar while Settings is open).
    func deliver(_ message: [String: Any]) { post(message) }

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
            + "\n\nTry again in a moment, once the service on port \(hub.port) is running."
        alert.addButton(withTitle: "OK")
        NSApp.activate()
        alert.runModal()
    }

    // Clicking into another app hides the overlay, like Spotlight. Its own sheets and panels (file pickers, alerts)
    // keep the app active, so they don't count. The window and the docked side panel stay where they are.
    @objc private func appDidResignActive() {
        if presentation == .overlay && isShown { hide(restoreFocus: false) }
    }

    fileprivate func received(_ message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, isReady,
              hub.isHubPage(message.frameInfo.request.url?.absoluteString),
              hub.isHubPage(webView.url?.absoluteString),
              let text = message.body as? String else { return }
        if text.hasPrefix("draft:") {
            guard isShown else { return }
            let draft = String(text.dropFirst(6))
            recoveryDraft = draft.isEmpty || draft.utf8.count > 16000 ? nil : draft
            return
        }
        switch text {
        case "compact-start", "compact-end":
            compactBox = isShown && presentation == .overlay && text == "compact-start"
            if isShown && presentation == .overlay, let screen = panel.screen ?? currentScreen() { fitOverlay(to: screen) }
        case "hide": closeHub()
        case "media-setup": onMediaSetup?()
        case "download-models": hide(restoreFocus: false); onDownloadModels?()
        case "open-privacy": onPrivacySetup?()
        case "check-for-updates": onCheckForUpdates?()
        case "check-shortcuts": onCheckShortcuts?()
        case "permissions-checkup": hide(restoreFocus: false); onPermissionsCheckup?()
        case "report-problem": hide(restoreFocus: false); onReportProblem?()
        case "remove-capy": hide(restoreFocus: false); onRemoveCapy?()
        case "reload-shortcuts": post(["type": "shortcuts-applied", "failed": onReloadShortcuts?() ?? []])
        case "toggle-captions":
            onToggleCaptions?()
            // The panel can take a moment (permission, audio start): report the state once it has settled.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in self?.postToolStates() }
        case "tool-states": postToolStates()
        case "toggle-workspace": toggleWorkspace()
        case "toggle-side-panel": toggleSidePanel()
        case "quick-look-close": closeQuickLook()
        case "ready", "prepped": reveal(text)
        case "answer-start": onAnswer?(.started)
        case "answer-end": onAnswer?(.ended)
        case "composer-focused":
            if isOnScreen, NSApp.isActive, ownsKeyWindow, webHasKeyboard, measuringComposer, let start = warmShowStarted {
                let elapsed = (DispatchTime.now().uptimeNanoseconds - start.uptimeNanoseconds) / 1_000_000
                log("composer_focus_ms=\(elapsed)")
            }
        case "composer-ready":
            if isOnScreen, NSApp.isActive, ownsKeyWindow, webHasKeyboard, measuringComposer, let start = warmShowStarted {
                if presentation == .overlay, panel.attachedSheet == nil, NSApp.modalWindow == nil,
                   otherKeyboardOwner() != nil {
                    log("overlay keyboard ownership changed during paint")
                    hide(restoreFocus: false)
                    return
                }
                measuringComposer = false
                warmShowStarted = nil
                let elapsed = (DispatchTime.now().uptimeNanoseconds - start.uptimeNanoseconds) / 1_000_000
                log("composer_ready_ms=\(elapsed)")
            }
        default:
            if text.hasPrefix("run-tool:") {
                let id = String(text.dropFirst("run-tool:".count))
                if ToolboxBindings.isID(id) { onRunTool?(id) }
            }
            if text.hasPrefix("quick-look:") { previewFile(String(text.dropFirst("quick-look:".count))) }
            if text.hasPrefix("answer-done:") { onAnswer?(.finished(String(text.dropFirst("answer-done:".count).prefix(400)))) }
            if text.hasPrefix("titlebar-drag:") { setTitlebarDrag(String(text.dropFirst("titlebar-drag:".count))) }
            if text == "window-layouts" || text.hasPrefix("window-layouts:") {
                onWindowLayouts?(text) { [weak self] reply in self?.post(reply) }
            }
        }
    }

    private func postToolStates() {
        post(["type": "tool-states", "captions": captionsShown?() ?? false])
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
            pending = (resumeView, Date(), false)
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
        let draft = restoringDraft ? recoveryDraft : nil
        restoringDraft = false
        recoveryDraft = nil
        if let request = pending {
            pending = nil
            if OverlayToggle.pendingShowIsFresh(age: Date().timeIntervalSince(request.at), explained: request.explained) {
                show(view: request.view)
                if let draft, request.view == "home" { post(["type": "recover-draft", "text": draft]) }
            }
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

    /// The page's process ended (a crash, or macOS reclaiming memory): load it again, and if it was open, open it
    /// again on the same page. A page that keeps crashing stays closed and reloads with the usual back-off.
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        recoverContent()
    }

    private func recoverContent() {
        let now = Date()
        crashTimes = crashTimes.filter { now.timeIntervalSince($0) < 60 } + [now]
        let repeated = crashTimes.count > 2
        log(repeated ? "web content process ended again; reloading without reopening" : "web content process ended; reloading")
        let view = resumeView
        let wasShown = isShown
        isReady = false  // nothing to post to: the page is gone
        onAnswer?(.ended)  // the page that was answering is gone, so its answer-end never comes
        restoringDraft = wasShown && !repeated && view == "home" && recoveryDraft != nil
        if wasShown { hide(restoreFocus: true) }
        if !restoringDraft { recoveryDraft = nil }
        if wasShown && !repeated { pending = (view, now, false) }
        if repeated { scheduleRetry() } else { load() }
    }
}

extension OverlayController: NSWindowDelegate, WKDownloadDelegate {
    func windowDidResignKey(_ notification: Notification) {
        guard presentation == .overlay, isOnScreen else { return }
        let generation = showGeneration
        // Give a sheet, file picker or other Capy window a chance to become key first.
        DispatchQueue.main.async { [weak self] in
            guard let self, self.showGeneration == generation, self.isOnScreen,
                  self.presentation == .overlay, self.panel.attachedSheet == nil,
                  NSApp.modalWindow == nil, NSApp.keyWindow == nil else { return }
            self.hide(restoreFocus: false)
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        closeHub()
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
