import AppKit
import ApplicationServices
import CapyCore
import ScreenCaptureKit

/// The window switcher, like AltTab: hold ⌥ and press Tab to see every window with a preview, press Tab again (or
/// the arrow keys) to move, and let go of ⌥ to bring that window forward. ⌥⇧Tab goes backwards and ⌥` shows only
/// the front app's windows. It pairs with window snapping: while the switcher is up, ⌥⇧← and ⌥⇧→ put the chosen
/// window on the left or right half, ⌥⇧↑ fills the screen with it, and ⌥S puts the window you started from on the
/// left and the chosen one beside it. ⌥W closes the chosen window, ⌥M minimizes it, ⌥H hides its app, ⌥Q quits it.
///
/// The shortcuts are the Toolbox's (app/toolbox_tools/switcher.py). They are Carbon hot keys, so no keyboard
/// monitoring permission is needed: the keys above are registered only while the switcher is up, and letting go of
/// ⌥ is noticed by reading the modifier state 60 times a second, also only while it is up. Bringing a particular
/// window forward needs Accessibility, as snapping does; previews need Screen Recording, and without it the tiles
/// show app icons. Which windows, in what order and where they sit is decided in CapyCore (WindowSwitcher.swift).
@MainActor
final class WindowSwitcher: NSObject {
    private(set) var settings = WindowSwitcherSettings()
    /// Snaps the chosen window (⌥⇧← ⌥⇧→ ⌥⇧↑ and ⌥S).
    weak var snapper: WindowSnapper?
    /// Accessibility is off: say why, once per launch.
    var onNeedsPermission: (() -> Void)?
    var log: ((String) -> Void)?

    private var windows: [SwitcherWindow] = []
    private var selection = SwitcherSelection(count: 0)
    private var grid: SwitcherGrid?
    private var panel: SwitcherPanel?
    private var isOpen = false
    /// The modifiers being held (Carbon mask, Shift left out). Zero when opened from a menu or the launcher: then
    /// the switcher stays up until a click, Return or Esc.
    private var held: UInt32 = 0
    private var sticky: Bool { held == 0 }
    private var scope: SwitcherScope = .all
    /// The front window when the switcher opened: the left half of ⌥S.
    private var startWindow: SwitcherWindow?
    private var keys: [GlobalHotKey] = []
    private var releaseTimer: Timer?
    private var showWork: DispatchWorkItem?
    private var clickMonitor: Any?
    /// Bumped on every open and close, so a slow Accessibility pass or capture from an earlier opening is dropped.
    private var generation = 0
    private var previews: [UInt32: CGImage] = [:]
    private var previewOrder: [UInt32] = []
    private var icons: [pid_t: NSImage] = [:]
    private var askedForPermission = false
    /// The delay before showing has passed (the panel waits for windows if there were none yet).
    private var showDue = false
    /// Where the pointer was when the panel appeared: a tile that happens to be under it isn't "hovered" until the
    /// pointer moves, or the first press would select whatever is under the pointer.
    private var pointerAtShow = CGPoint.zero
    /// The screen under the pointer when the switcher opened: the panel stays there.
    private var openScreen: NSScreen?

    // MARK: Setup

    func apply(config: Data?) {
        settings = WindowSwitcherSettings.fromConfig(data: config)
    }

    /// "switcher" (⌥Tab), "switcher.previous" (⌥⇧Tab) and "switcher.app_windows" (⌥`). While the switcher is up,
    /// pressing any of them again moves the selection instead.
    func attach(to toolbox: ToolboxHub) {
        toolbox.handle("switcher") { [weak self] in self?.press(shortcut: "", scope: .all, backwards: false) }
        toolbox.handle("switcher.previous") { [weak self] in self?.press(shortcut: "previous", scope: .all, backwards: true) }
        toolbox.handle("switcher.app_windows") { [weak self] in
            let pid = NSWorkspace.shared.frontmostApplication?.processIdentifier ?? 0
            self?.press(shortcut: "app_windows", scope: .app(pid), backwards: false)
        }
    }

    private func press(shortcut: String, scope: SwitcherScope, backwards: Bool) {
        if isOpen {
            perform(backwards ? .previous : .next)
            return
        }
        let spec = ToolboxHub.shared.bindings.first { $0.tool == "switcher" && $0.shortcut == shortcut }?.spec
        open(scope: scope, backwards: backwards, modifiers: spec?.modifiers ?? 0)
    }

    // MARK: Opening and closing

    func open(scope: SwitcherScope = .all, backwards: Bool = false, modifiers: UInt32 = 0) {
        guard AXIsProcessTrusted() else {
            if !askedForPermission { askedForPermission = true; onNeedsPermission?() }
            return
        }
        let mask = modifiers & ~HotkeySpec.shift
        // Opened from a shortcut whose keys are already up (or from a menu): stay up until a click or Return.
        held = Self.isHeld(mask) ? mask : 0
        self.scope = scope
        generation += 1
        let own = getpid()
        let onScreen = Self.onScreenWindows()
        startWindow = SwitcherList.build(onScreen: onScreen, ownPID: own).first
        windows = SwitcherList.build(onScreen: onScreen, ownPID: own, scope: scope, includeOffScreen: false)
        openScreen = Self.screenUnderPointer()
        let available = Self.available(on: openScreen)
        let layout = SwitcherGrid.layout(count: max(windows.count, 1), available: available)
        windows = Array(windows.prefix(layout.capacity))
        selection = SwitcherSelection(count: windows.count, backwards: backwards)
        isOpen = true
        showDue = false
        registerKeys()
        watchRelease()
        gatherOffScreen(generation: generation, available: available)
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                self?.showDue = true
                self?.show()
            }
        }
        showWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + (sticky ? 0 : settings.delay), execute: work)
    }

    private func close() {
        guard isOpen else { return }
        isOpen = false
        showDue = false
        generation += 1
        keys = []  // dropping a GlobalHotKey unregisters it
        releaseTimer?.invalidate()
        releaseTimer = nil
        showWork?.cancel()
        showWork = nil
        if let clickMonitor { NSEvent.removeMonitor(clickMonitor) }
        clickMonitor = nil
        panel?.orderOut(nil)
        startWindow = nil
    }

    /// Lets go of ⌥, Return, or a click: bring the selected window forward.
    private func commit() {
        let chosen = selected
        close()
        if let chosen { AXWindows.focus(id: chosen.id, pid: chosen.pid) }
    }

    private var selected: SwitcherWindow? {
        windows.indices.contains(selection.index) ? windows[selection.index] : nil
    }

    // MARK: Keys

    private func registerKeys() {
        keys = []
        for key in SwitcherKey.allCases {
            guard let code = HotkeySpec.keyCode(for: key.key.name) else { continue }
            var masks = [held | (key.key.shift ? HotkeySpec.shift : 0)]
            // Esc works with or without ⌥, and a stray Shift on an arrow still moves.
            if key == .cancel && held != 0 { masks.append(0) }
            for mask in masks {
                // The switcher's own shortcut (⌥Tab) is already the Toolbox's: registering it twice fails, harmlessly.
                if let hotKey = GlobalHotKey(keyCode: code, modifiers: mask, action: { [weak self] in
                    MainActor.assumeIsolated { self?.perform(key) }
                }) { keys.append(hotKey) }
            }
        }
    }

    private func perform(_ key: SwitcherKey) {
        guard isOpen else { return }
        let columns = grid?.columns ?? max(windows.count, 1)
        switch key {
        case .next, .right: selection.next()
        case .previous, .left: selection.previous()
        case .down: selection.down(columns: columns)
        case .up: selection.up(columns: columns)
        case .choose: commit(); return
        case .cancel: close(); return
        case .snapLeft, .snapRight, .fill: snapChosen(key.snap ?? .maximize); return
        case .sideBySide: sideBySide(); return
        case .close: act(on: selected, button: kAXCloseButtonAttribute); return
        case .minimize: act(on: selected, button: kAXMinimizeButtonAttribute); return
        case .hide: hideApp(); return
        case .quit: quitApp(); return
        }
        selectionChanged()
    }

    private func selectionChanged() {
        panel?.select(selection.index)
        if let window = selected, let panel, panel.isVisible {
            NSAccessibility.post(element: panel, notification: .announcementRequested,
                                 userInfo: [.announcement: window.label, .priority: NSAccessibilityPriorityLevel.high.rawValue])
        }
    }

    // MARK: Snapping from the switcher

    private func snapChosen(_ action: SnapAction) {
        guard let chosen = selected else { return }
        close()
        AXWindows.focus(id: chosen.id, pid: chosen.pid)
        // A minimized window animates back first; snapping during that animation is ignored by some apps.
        let delay = chosen.isMinimized || chosen.isHidden ? 0.35 : 0
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            MainActor.assumeIsolated {
                guard let window = AXWindows.window(id: chosen.id, pid: chosen.pid) else { NSSound.beep(); return }
                self?.snapper?.snap(window, to: action)
            }
        }
    }

    /// The window you started from on the left half, the chosen one on the right, and the chosen one in front.
    private func sideBySide() {
        guard let chosen = selected, let start = startWindow, start.id != chosen.id else {
            NSSound.beep()
            return
        }
        close()
        AXWindows.focus(id: chosen.id, pid: chosen.pid)
        let delay = chosen.isMinimized || chosen.isHidden ? 0.35 : 0
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            MainActor.assumeIsolated {
                guard let snapper = self?.snapper else { return }
                if let left = AXWindows.window(id: start.id, pid: start.pid) { snapper.snap(left, to: .leftHalf) }
                if let right = AXWindows.window(id: chosen.id, pid: chosen.pid) { snapper.snap(right, to: .rightHalf) }
                self?.log?("window switcher: \(start.appName) and \(chosen.appName) side by side")
            }
        }
    }

    // MARK: Closing, minimizing, hiding and quitting from the switcher

    private func act(on window: SwitcherWindow?, button: String) {
        guard let window else { return }
        guard AXWindows.press(button, ofWindow: window.id, pid: window.pid) else { NSSound.beep(); return }
        if button == kAXMinimizeButtonAttribute {
            update { list in
                for index in list.indices where list[index].id == window.id { list[index].isMinimized = true }
            }
        } else {
            // The app may ask to save first; the window leaves the list either way and comes back next time.
            update { $0.removeAll { $0.id == window.id } }
        }
    }

    private func hideApp() {
        guard let window = selected, let app = NSRunningApplication(processIdentifier: window.pid) else { return }
        app.hide()
        update { list in
            for index in list.indices where list[index].pid == window.pid { list[index].isHidden = true }
        }
    }

    private func quitApp() {
        guard let window = selected, let app = NSRunningApplication(processIdentifier: window.pid) else { return }
        app.terminate()
        update { $0.removeAll { $0.pid == window.pid } }
    }

    /// Changes the list in place and keeps the selection on the same window, or the one now in its place.
    private func update(_ change: (inout [SwitcherWindow]) -> Void) {
        let id = selected?.id
        change(&windows)
        guard !windows.isEmpty else { close(); return }
        selection.update(count: windows.count, keeping: windows.firstIndex { $0.id == id })
        relayout()
    }

    // MARK: Letting go of ⌥

    private func watchRelease() {
        releaseTimer?.invalidate()
        guard !sticky else {
            // Nothing is held: a click outside closes the switcher.
            clickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
                MainActor.assumeIsolated { self?.close() }
            }
            return
        }
        let timer = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.isOpen else { return }
                if !Self.isHeld(self.held) { self.commit() }
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        releaseTimer = timer
    }

    /// True while every modifier in a Carbon mask is down, read from the window server without an event tap.
    private static func isHeld(_ mask: UInt32) -> Bool {
        guard mask != 0 else { return false }
        let flags = CGEventSource.flagsState(.combinedSessionState)
        let pairs: [(UInt32, CGEventFlags)] = [(HotkeySpec.control, .maskControl), (HotkeySpec.option, .maskAlternate),
                                                (HotkeySpec.command, .maskCommand), (HotkeySpec.shift, .maskShift)]
        return pairs.allSatisfy { mask & $0.0 == 0 || flags.contains($0.1) }
    }

    // MARK: The windows

    /// Ordinary windows on this Space, front to back, from the window server: fast enough to read on the key press.
    private static func onScreenWindows() -> [SwitcherWindow] {
        guard let rows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                as? [[String: Any]] else { return [] }
        var apps: [pid_t: NSRunningApplication?] = [:]
        return rows.compactMap { row in
            guard let id = (row[kCGWindowNumber as String] as? NSNumber)?.uint32Value,
                  let pid = (row[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value,
                  let bounds = row[kCGWindowBounds as String] as? NSDictionary,
                  let frame = CGRect(dictionaryRepresentation: bounds) else { return nil }
            let app = apps[pid] ?? NSRunningApplication(processIdentifier: pid)
            apps[pid] = app
            // Only apps with a Dock icon: menu bar helpers' overlays aren't windows you switch to.
            let name = app?.activationPolicy == .regular ? app?.localizedName ?? "" : ""
            return SwitcherWindow(id: id, pid: pid, appName: name, title: row[kCGWindowName as String] as? String ?? "",
                                  frame: frame, layer: (row[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0,
                                  alpha: (row[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1)
        }
    }

    /// Minimized and hidden windows, and titles the window server kept back, read through Accessibility off the
    /// main thread. They join the list when they arrive (well inside the delay before the panel shows, usually).
    private func gatherOffScreen(generation: Int, available: CGSize) {
        let running = NSWorkspace.shared.runningApplications.filter {
            $0.activationPolicy == .regular && $0.processIdentifier != getpid()
        }
        let apps = running.map { AXWindows.App(pid: $0.processIdentifier, id: $0.bundleIdentifier ?? "", name: $0.localizedName ?? "App") }
        let hidden = Set(running.filter(\.isHidden).map(\.processIdentifier))
        let includeOffScreen = settings.includeOffScreen
        DispatchQueue.global(qos: .userInteractive).async { [weak self] in
            let found = AXWindows.switcherWindows(in: apps, hidden: includeOffScreen ? hidden : [])
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, self.isOpen, self.generation == generation else { return }
                    let id = self.selected?.id
                    let merged = SwitcherList.build(onScreen: self.windows, offScreen: found.offScreen, ownPID: getpid(),
                                                    scope: self.scope, includeOffScreen: includeOffScreen)
                    var list = SwitcherList.fillTitles(merged, from: found.titles)
                    let layout = SwitcherGrid.layout(count: max(list.count, 1), available: available)
                    list = Array(list.prefix(layout.capacity))
                    let hadNone = self.windows.isEmpty
                    self.windows = list
                    if list.isEmpty { self.close(); NSSound.beep(); return }
                    self.selection.update(count: list.count, keeping: hadNone ? 0 : list.firstIndex { $0.id == id })
                    self.relayout()
                    if self.showDue, self.panel?.isVisible != true { self.show() }
                }
            }
        }
    }

    // MARK: The panel

    private static func screenUnderPointer() -> NSScreen? {
        let point = NSEvent.mouseLocation
        return NSScreen.screens.first { $0.frame.contains(point) } ?? NSScreen.main
    }

    /// The share of the screen the panel may take.
    private static func available(on screen: NSScreen?) -> CGSize {
        let visible = screen?.visibleFrame.size ?? CGSize(width: 1440, height: 900)
        return CGSize(width: visible.width * 0.9, height: visible.height * 0.8)
    }

    private func show() {
        guard isOpen else { return }
        if windows.isEmpty { return }  // the Accessibility pass may still bring some
        let panel = self.panel ?? SwitcherPanel()
        self.panel = panel
        pointerAtShow = NSEvent.mouseLocation
        panel.onHover = { [weak self] index in
            guard let self, self.isOpen, NSEvent.mouseLocation != self.pointerAtShow else { return }
            self.selection.select(index)
            self.panel?.select(index)
        }
        panel.onClick = { [weak self] index in
            guard let self, self.isOpen else { return }
            self.selection.select(index)
            self.commit()
        }
        panel.targetScreen = openScreen
        relayout()
        panel.orderFrontRegardless()
        selectionChanged()
        capturePreviews(generation: generation)
    }

    private func relayout() {
        guard isOpen, let panel else { return }
        let layout = SwitcherGrid.layout(count: windows.count, available: Self.available(on: panel.targetScreen))
        grid = layout
        let modifier = HotkeySpec.symbols(for: held)
        panel.show(windows: windows, grid: layout, selected: selection.index, previews: previews,
                   icons: windows.map { icon(for: $0.pid) }, hint: SwitcherKey.hint(modifier: modifier))
    }

    private func icon(for pid: pid_t) -> NSImage {
        if let icon = icons[pid] { return icon }
        let icon = NSRunningApplication(processIdentifier: pid)?.icon ?? NSImage(named: NSImage.applicationIconName) ?? NSImage()
        icons[pid] = icon
        return icon
    }

    // MARK: Previews

    /// Pictures of the windows on screen, small enough for their tiles, captured after the panel is up. The last
    /// picture of each window is kept, so minimized windows and the next opening show something at once.
    private func capturePreviews(generation: Int) {
        guard settings.previews, CGPreflightScreenCaptureAccess(), let grid else { return }
        let wanted = windows.filter { !$0.isMinimized && !$0.isHidden }
        guard !wanted.isEmpty else { return }
        let scale = panel?.targetScreen?.backingScaleFactor ?? 2
        let tile = CGRect(origin: .zero, size: grid.tile)
        let sizes = Dictionary(uniqueKeysWithValues: wanted.map {
            ($0.id, SwitcherGrid.previewRect(window: $0.frame.size, in: tile).size)
        })
        Task { @MainActor [weak self] in
            guard let content = try? await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true) else { return }
            // In list order, so the windows nearest the selection fill in first. Each small capture takes a few ms.
            let order = Dictionary(uniqueKeysWithValues: wanted.enumerated().map { ($1.id, $0) })
            let targets = content.windows.filter { sizes[$0.windowID] != nil }
                .sorted { (order[$0.windowID] ?? 0) < (order[$1.windowID] ?? 0) }
            for target in targets {
                guard let self, self.isOpen, self.generation == generation else { return }
                let size = sizes[target.windowID] ?? .zero
                let configuration = SCStreamConfiguration()
                configuration.width = max(1, Int(size.width * scale))
                configuration.height = max(1, Int(size.height * scale))
                configuration.showsCursor = false
                configuration.ignoreShadowsSingleWindow = true
                let filter = SCContentFilter(desktopIndependentWindow: target)
                guard let image = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
                else { continue }
                self.remember(image, for: target.windowID)
                if self.isOpen, self.generation == generation { self.panel?.setPreview(image, for: target.windowID) }
            }
        }
    }

    private func remember(_ image: CGImage, for id: UInt32) {
        previews[id] = image
        previewOrder.removeAll { $0 == id }
        previewOrder.append(id)
        if previewOrder.count > 80 {
            for old in previewOrder.prefix(previewOrder.count - 80) { previews[old] = nil }
            previewOrder.removeFirst(previewOrder.count - 80)
        }
    }
}

// MARK: - The panel

/// The floating panel: a translucent HUD with one tile per window and a hint line. It never becomes key or
/// active, so the app you were in keeps its focus until you choose a window.
@MainActor
final class SwitcherPanel: NSPanel {
    var onHover: ((Int) -> Void)?
    var onClick: ((Int) -> Void)?
    /// The screen the panel opens on (the one under the pointer).
    var targetScreen: NSScreen?

    private let content = SwitcherContentView()
    private let hint = NSTextField(labelWithString: "")
    private var tiles: [SwitcherTile] = []

    init() {
        super.init(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        level = .popUpMenu
        collectionBehavior = [.canJoinAllSpaces, .transient, .ignoresCycle, .fullScreenAuxiliary]
        animationBehavior = .none
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        let background = NSVisualEffectView()
        background.material = .hudWindow
        background.blendingMode = .behindWindow
        background.state = .active
        background.wantsLayer = true
        background.layer?.cornerRadius = 18
        background.layer?.masksToBounds = true
        background.autoresizingMask = [.width, .height]
        contentView = background
        content.autoresizingMask = [.width, .height]
        background.addSubview(content)
        hint.font = .systemFont(ofSize: 11)
        hint.textColor = .secondaryLabelColor
        hint.alignment = .center
        hint.lineBreakMode = .byTruncatingTail
        content.addSubview(hint)
        setAccessibilityLabel("Window switcher")
        setAccessibilityRole(.list)
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    func show(windows: [SwitcherWindow], grid: SwitcherGrid, selected: Int, previews: [UInt32: CGImage],
              icons: [NSImage], hint text: String) {
        let visible = targetScreen?.visibleFrame ?? NSScreen.main?.visibleFrame ?? .zero
        let frame = CGRect(x: (visible.midX - grid.size.width / 2).rounded(), y: (visible.midY - grid.size.height / 2).rounded(),
                           width: grid.size.width, height: grid.size.height)
        setFrame(frame, display: false)
        content.frame = CGRect(origin: .zero, size: grid.size)
        while tiles.count < windows.count {
            let tile = SwitcherTile()
            tile.onHover = { [weak self, weak tile] in if let tile, let index = self?.tiles.firstIndex(of: tile) { self?.onHover?(index) } }
            tile.onClick = { [weak self, weak tile] in if let tile, let index = self?.tiles.firstIndex(of: tile) { self?.onClick?(index) } }
            tiles.append(tile)
            content.addSubview(tile)
        }
        while tiles.count > windows.count { tiles.removeLast().removeFromSuperview() }
        for (index, window) in windows.enumerated() {
            let tile = tiles[index]
            tile.frame = grid.frame(of: index, count: windows.count)
            tile.configure(window: window, icon: icons[index], preview: previews[window.id])
            tile.isSelected = index == selected
        }
        hint.stringValue = text
        hint.frame = CGRect(x: SwitcherGrid.padding, y: grid.size.height - SwitcherGrid.padding - SwitcherGrid.footerHeight + 6,
                            width: grid.size.width - SwitcherGrid.padding * 2, height: 16)
        content.needsDisplay = true
        displayIfNeeded()
    }

    func select(_ index: Int) {
        for (position, tile) in tiles.enumerated() { tile.isSelected = position == index }
    }

    func setPreview(_ image: CGImage, for id: UInt32) {
        tiles.first { $0.windowID == id }?.setPreview(image)
    }
}

/// One window: its picture (or app icon), and the app icon and title under it.
@MainActor
final class SwitcherTile: NSView {
    var onHover: (() -> Void)?
    var onClick: (() -> Void)?
    private(set) var windowID: UInt32 = 0

    private let preview = NSImageView()
    private let badge = NSImageView()
    private let title = NSTextField(labelWithString: "")
    private var item: SwitcherWindow?
    private var hasPreview = false

    var isSelected = false {
        didSet {
            guard isSelected != oldValue else { return }
            updateHighlight()
            setAccessibilitySelected(isSelected)
        }
    }

    override var isFlipped: Bool { true }

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.cornerRadius = 12
        layer?.borderWidth = 2
        preview.imageScaling = .scaleProportionallyUpOrDown
        preview.wantsLayer = true
        preview.layer?.cornerRadius = 6
        preview.layer?.masksToBounds = true
        badge.imageScaling = .scaleProportionallyUpOrDown
        title.font = .systemFont(ofSize: 12, weight: .medium)
        title.textColor = .labelColor
        title.lineBreakMode = .byTruncatingTail
        title.maximumNumberOfLines = 1
        for view in [preview, badge, title] as [NSView] {
            view.setAccessibilityElement(false)
            addSubview(view)
        }
        setAccessibilityElement(true)
        setAccessibilityRole(.button)
        updateHighlight()
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    func configure(window: SwitcherWindow, icon: NSImage, preview image: CGImage?) {
        item = window
        windowID = window.id
        let shown = window.title.trimmingCharacters(in: .whitespaces)
        title.stringValue = shown.isEmpty ? window.appName : shown
        toolTip = window.label
        setAccessibilityLabel(window.label)
        badge.image = icon
        hasPreview = image != nil
        if let image {
            preview.image = NSImage(cgImage: image, size: .zero)
        } else {
            preview.image = icon
        }
        // Minimized and hidden windows look put away.
        preview.alphaValue = window.isMinimized || window.isHidden ? 0.55 : 1
        needsLayout = true
    }

    func setPreview(_ image: CGImage) {
        hasPreview = true
        preview.image = NSImage(cgImage: image, size: .zero)
        needsLayout = true
    }

    override func layout() {
        super.layout()
        guard let item else { return }
        let tile = CGRect(origin: .zero, size: bounds.size)
        if hasPreview {
            preview.frame = SwitcherGrid.previewRect(window: item.frame.size, in: tile)
        } else {
            // No picture: the app icon, large, in the middle of the preview area.
            let area = SwitcherGrid.previewRect(window: .zero, in: tile)
            let side = min(area.width, area.height, 72)
            preview.frame = CGRect(x: area.midX - side / 2, y: area.midY - side / 2, width: side, height: side)
        }
        let rowY = bounds.height - SwitcherGrid.titleHeight + 3
        badge.frame = CGRect(x: 8, y: rowY + 2, width: 16, height: 16)
        title.frame = CGRect(x: 28, y: rowY + 1, width: bounds.width - 36, height: 18)
    }

    private func updateHighlight() {
        layer?.backgroundColor = isSelected ? NSColor.controlAccentColor.withAlphaComponent(0.28).cgColor : NSColor.clear.cgColor
        layer?.borderColor = isSelected ? NSColor.controlAccentColor.withAlphaComponent(0.85).cgColor : NSColor.clear.cgColor
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        updateHighlight()  // CGColors don't follow Light and Dark by themselves
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        for area in trackingAreas { removeTrackingArea(area) }
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                       owner: self, userInfo: nil))
    }

    override func mouseEntered(with event: NSEvent) { onHover?() }
    override func mouseDown(with event: NSEvent) { onClick?() }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func accessibilityPerformPress() -> Bool {
        onClick?()
        return true
    }
}

/// Top-left origin, so tile frames from SwitcherGrid go in as they are.
private final class SwitcherContentView: NSView {
    override var isFlipped: Bool { true }
}
