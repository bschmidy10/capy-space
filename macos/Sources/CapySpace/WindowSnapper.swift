import AppKit
import ApplicationServices
import CapyCore

/// Window snapping, like Rectangle: ⌃⌥ shortcuts (registered by the Toolbox, see app/toolbox_tools/snap.py) snap the
/// front window to halves, quarters and thirds, dragging a window to a screen edge snaps it there, and saved layouts put every window back when the same displays are
/// plugged in again. Moving other apps' windows needs Accessibility; without it the shortcuts ask for it once.
/// The geometry lives in CapyCore (WindowSnap.swift, WindowLayouts.swift), where it is tested.
@MainActor
final class WindowSnapper: NSObject, NSMenuDelegate {
    private let layoutsFile: URL
    private(set) var settings = WindowSnapSettings()
    private var monitors: [Any] = []
    private var preview: NSPanel?
    /// The frame each window had before Capy first snapped it, for "Restore" (newest last, a few dozen at most).
    private var beforeSnap: [(window: AXUIElement, frame: CGRect, snapped: CGRect)] = []
    private var drag: (window: AXUIElement, start: CGRect, moving: Bool, checked: TimeInterval)?
    private var dragTarget: CGRect?
    private var displaySignature: [String] = []
    private var displayChange: DispatchWorkItem?
    private var busy = false
    /// Accessibility is off: show why, at most once per launch.
    var onNeedsPermission: (() -> Void)?
    var log: ((String) -> Void)?
    /// A layout was saved, restored or removed: tell Settings, if it's open.
    var onLayoutsChanged: (() -> Void)?

    init(dataFolder: URL) {
        layoutsFile = dataFolder.appendingPathComponent("window-layouts.json")
        super.init()
        displaySignature = WindowLayoutStore.signature(Self.displays())
        NotificationCenter.default.addObserver(self, selector: #selector(screensChanged),
                                               name: NSApplication.didChangeScreenParametersNotification, object: nil)
    }

    // MARK: Settings

    /// Applies config.json: snapping on or off, and the drag-to-edge monitor. The shortcuts belong to the Toolbox,
    /// which calls `perform` through the handlers `attach` installs.
    func apply(config: Data?) {
        settings = WindowSnapSettings.fromConfig(data: config)
        stopDragMonitor()
        if settings.enabled && settings.dragToEdge { startDragMonitor() }
    }

    /// Hands each snap, and saving or restoring a layout, to the Toolbox as "snap.<shortcut id>".
    func attach(to toolbox: ToolboxHub) {
        for action in SnapAction.allCases {
            toolbox.handle("snap.\(action.shortcutID)") { [weak self] in self?.perform(action) }
        }
        toolbox.handle("snap.save_layout") { [weak self] in self?.saveLayout { self?.notify($0) } }
        toolbox.handle("snap.restore_layout") { [weak self] in self?.restoreLayout { self?.notify($0) } }
    }

    // MARK: Snapping the front window

    private var askedForPermission = false

    private func trusted() -> Bool {
        if AXIsProcessTrusted() { return true }
        if !askedForPermission {
            askedForPermission = true
            onNeedsPermission?()
        }
        return false
    }

    func perform(_ action: SnapAction) {
        guard trusted() else { return }
        guard let window = AXWindows.focusedWindow() else { NSSound.beep(); return }
        snap(window, to: action)
    }

    /// Snaps any window, not only the front one: the window switcher uses this for ⌥⇧← and ⌥⇧→ on the window it
    /// has selected. "Restore" afterwards puts it back, as for a shortcut snap.
    func snap(_ window: AXUIElement, to action: SnapAction) {
        guard let current = AXWindows.frame(of: window) else { NSSound.beep(); return }
        let screens = Self.screens()
        guard let screen = Self.screen(for: current, among: screens) else { return }
        let target: CGRect?
        switch action {
        case .restore:
            target = beforeSnap.last { CFEqual($0.window, window) }?.frame
        case .nextDisplay, .previousDisplay:
            let ordered = screens.sorted { ($0.frame.minX, $0.frame.minY) < ($1.frame.minX, $1.frame.minY) }
            guard ordered.count > 1, let index = ordered.firstIndex(where: { $0.id == screen.id }) else { NSSound.beep(); return }
            let step = action == .nextDisplay ? 1 : ordered.count - 1
            target = WindowGeometry.move(current, from: screen.visible, to: ordered[(index + step) % ordered.count].visible)
        default:
            target = WindowGeometry.cycledFrame(for: action, in: screen.visible, current: current, gap: settings.gap)
        }
        guard let target else { NSSound.beep(); return }
        move(window, from: current, to: target, restoring: action == .restore)
    }

    private func move(_ window: AXUIElement, from current: CGRect, to target: CGRect, restoring: Bool = false) {
        if restoring {
            beforeSnap.removeAll { CFEqual($0.window, window) }
        } else if let index = beforeSnap.lastIndex(where: { CFEqual($0.window, window) }) {
            // Snapped by Capy and not moved since: keep the original frame. Moved by hand since: that's the new one.
            if !WindowGeometry.nearlyEqual(beforeSnap[index].snapped, current) { beforeSnap[index].frame = current }
            beforeSnap[index].snapped = target
        } else {
            beforeSnap.append((window, current, target))
            if beforeSnap.count > 40 { beforeSnap.removeFirst(beforeSnap.count - 40) }
        }
        AXWindows.setFrame(target, of: window)
        if let index = beforeSnap.lastIndex(where: { CFEqual($0.window, window) }), let actual = AXWindows.frame(of: window) {
            beforeSnap[index].snapped = actual  // apps round to their own steps (Terminal's character cells)
        }
    }

    // MARK: Drag to a screen edge

    private func startDragMonitor() {
        guard monitors.isEmpty else { return }
        let mask: NSEvent.EventTypeMask = [.leftMouseDown, .leftMouseDragged, .leftMouseUp]
        if let monitor = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] event in
            MainActor.assumeIsolated { self?.mouse(event.type) }
        }) { monitors.append(monitor) }
    }

    private func stopDragMonitor() {
        for monitor in monitors { NSEvent.removeMonitor(monitor) }
        monitors = []
        endDrag()
    }

    private func mouse(_ type: NSEvent.EventType) {
        switch type {
        case .leftMouseDown: beginDrag()
        case .leftMouseDragged: dragged()
        case .leftMouseUp: dropped()
        default: break
        }
    }

    private func beginDrag() {
        endDrag()
        guard AXIsProcessTrusted() else { return }
        let point = Self.pointer()
        guard let window = AXWindows.window(at: point), let frame = AXWindows.frame(of: window) else { return }
        // Only a press in the window's top strip (title bar, toolbar, tabs) can move the whole window.
        guard point.y - frame.minY < 80 else { return }
        drag = (window, frame, false, 0)
    }

    private func dragged() {
        guard var current = drag else { return }
        let now = ProcessInfo.processInfo.systemUptime
        if !current.moving {
            guard now - current.checked > 0.05 else { return }  // reading the frame costs an IPC round trip
            current.checked = now
            if let frame = AXWindows.frame(of: current.window), frame.size == current.start.size,
               frame.origin != current.start.origin {
                current.moving = true
            }
            drag = current
            guard current.moving else { return }
        }
        let point = Self.pointer()
        let screens = Self.screens()
        guard let screen = screens.first(where: { $0.frame.insetBy(dx: -1, dy: -1).contains(point) }),
              let action = SnapZone.action(at: point, in: screen.frame),
              let target = WindowGeometry.frame(for: action, in: screen.visible, current: current.start, gap: settings.gap) else {
            dragTarget = nil
            preview?.orderOut(nil)
            return
        }
        if dragTarget != target {
            dragTarget = target
            showPreview(target)
        }
    }

    private func dropped() {
        defer { endDrag() }
        guard let drag, drag.moving, let target = dragTarget else { return }
        let window = drag.window, start = drag.start
        // Let the app finish its own drag before resizing, or it puts the window back where the pointer left it.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { [weak self] in
            MainActor.assumeIsolated { self?.move(window, from: start, to: target) }
        }
    }

    private func endDrag() {
        drag = nil
        dragTarget = nil
        preview?.orderOut(nil)
    }

    private func showPreview(_ target: CGRect) {
        let panel = preview ?? makePreview()
        preview = panel
        panel.setFrame(WindowGeometry.flipped(target, mainDisplayHeight: Self.mainHeight()), display: true)
        panel.orderFrontRegardless()
    }

    private func makePreview() -> NSPanel {
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .transient, .ignoresCycle, .fullScreenAuxiliary]
        panel.animationBehavior = .none
        let view = NSView()
        view.wantsLayer = true
        view.layer?.cornerRadius = 10
        view.layer?.borderWidth = 2
        view.layer?.backgroundColor = NSColor.controlAccentColor.withAlphaComponent(0.18).cgColor
        view.layer?.borderColor = NSColor.controlAccentColor.withAlphaComponent(0.7).cgColor
        view.autoresizingMask = [.width, .height]
        panel.contentView = view
        panel.setAccessibilityElement(false)
        return panel
    }

    // MARK: Saved layouts

    var store: WindowLayoutStore { WindowLayoutStore.load(from: layoutsFile) }

    /// The layout saved for the displays connected now, if any.
    var currentLayout: WindowLayout? { store.layout(for: Self.displays()) }

    /// Saves where every open window is, for the displays connected now. Replaces this setup's earlier layout.
    func saveLayout(completion: @escaping (String) -> Void) {
        guard trusted() else { completion("Allow Accessibility for Capy Space to save window layouts."); return }
        guard !busy else { completion("Still arranging windows. Try again in a moment."); return }
        busy = true
        let displays = Self.displays()
        let apps = AXWindows.regularApps()
        let file = layoutsFile
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let windows = AXWindows.all(in: apps).map { $0.1 }
            var store = WindowLayoutStore.load(from: file)
            let layout = store.save(windows: windows, displays: displays)
            let message: String
            do {
                try store.write(to: file)
                message = "Saved \(layout.summary)."
            } catch {
                message = "Couldn't save the layout: \(error.localizedDescription)"
            }
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.busy = false
                    self?.log?("window layouts: \(message)")
                    self?.onLayoutsChanged?()
                    completion(message)
                }
            }
        }
    }

    /// Puts open windows where `id` (or the layout for the connected displays) has them.
    func restoreLayout(id: String? = nil, completion: ((String) -> Void)? = nil) {
        guard trusted() else { completion?("Allow Accessibility for Capy Space to restore window layouts."); return }
        let displays = Self.displays()
        let store = self.store
        guard let layout = id.flatMap({ id in store.layouts.first { $0.id == id } }) ?? store.layout(for: displays) else {
            completion?("No layout is saved for these displays yet.")
            return
        }
        guard !busy else { completion?("Still arranging windows. Try again in a moment."); return }
        busy = true
        let apps = AXWindows.regularApps()
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let live = AXWindows.all(in: apps)
            let plan = WindowLayoutStore.plan(layout, windows: live.map { $0.1 }, displays: displays)
            for (index, frame) in plan { AXWindows.setFrame(frame, of: live[index].0) }
            let message = plan.isEmpty ? "Windows already match \(layout.name)." : "Moved \(plan.count) window\(plan.count == 1 ? "" : "s") to \(layout.name)."
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.busy = false
                    self?.log?("window layouts: \(message)")
                    completion?(message)
                }
            }
        }
    }

    func removeLayout(id: String) {
        var store = self.store
        store.remove(id: id)
        try? store.write(to: layoutsFile)
        onLayoutsChanged?()
    }

    /// Displays were plugged in or removed. Once they settle, a layout saved for the new set comes back.
    @objc private func screensChanged() {
        displayChange?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                let signature = WindowLayoutStore.signature(Self.displays())
                guard signature != self.displaySignature else { return }  // a resolution or Dock change only
                self.displaySignature = signature
                guard self.settings.enabled, self.settings.autoRestoreLayouts, AXIsProcessTrusted(),
                      self.currentLayout != nil else { return }
                self.restoreLayout()
            }
        }
        displayChange = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 2, execute: work)  // windows move themselves first
    }

    // MARK: Settings page bridge

    /// The Settings page's requests, as "window-layouts", "window-layouts:save", "window-layouts:restore:<id>" or
    /// "window-layouts:delete:<id>". Each answers with the list and an optional message.
    func handle(_ command: String, reply: @escaping ([String: Any]) -> Void) {
        let parts = command.split(separator: ":", maxSplits: 2).map(String.init)
        let respond = { [weak self] (message: String?) in
            guard let self else { return }
            reply(self.report(message: message))
        }
        switch (parts.count > 1 ? parts[1] : "", parts.count > 2 ? parts[2] : nil) {
        case ("save", _): saveLayout { respond($0) }
        case ("restore", let id): restoreLayout(id: id) { respond($0) }
        case ("delete", let id?): removeLayout(id: id); respond("Layout removed.")
        default: respond(nil)
        }
    }

    func report(message: String? = nil) -> [String: Any] {
        let current = WindowLayoutStore.signature(Self.displays())
        let formatter = ISO8601DateFormatter()
        var result: [String: Any] = [
            "type": "window-layouts",
            "accessibility": AXIsProcessTrusted(),
            "displays": Self.displays().map(\.name),
            "layouts": store.layouts.map { layout -> [String: Any] in
                ["id": layout.id, "name": layout.name, "summary": layout.summary,
                 "saved": formatter.string(from: layout.saved), "current": layout.displays == current]
            },
        ]
        if let message { result["message"] = message }
        return result
    }

    // MARK: Menu bar

    /// "Window Layouts" in the menu bar menu: save, restore, and the saved list.
    func makeMenu() -> NSMenu {
        let menu = NSMenu(title: "Window Layouts")
        menu.autoenablesItems = false
        menu.delegate = self
        return menu
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let save = NSMenuItem(title: "Save Layout for These Displays", action: #selector(menuSave), keyEquivalent: "")
        save.target = self
        menu.addItem(save)
        let current = currentLayout
        let restore = NSMenuItem(title: current.map { "Restore \($0.name)" } ?? "Restore Layout",
                                 action: #selector(menuRestore), keyEquivalent: "")
        restore.target = self
        restore.isEnabled = current != nil
        menu.addItem(restore)
        let others = store.layouts.filter { $0.id != current?.id }
        if !others.isEmpty {
            menu.addItem(.separator())
            for layout in others {
                let item = NSMenuItem(title: "Restore \(layout.name)", action: #selector(menuRestoreSaved(_:)), keyEquivalent: "")
                item.target = self
                item.representedObject = layout.id
                item.toolTip = layout.summary
                menu.addItem(item)
            }
        }
        menu.addItem(.separator())
        let auto = NSMenuItem(title: "Restore When Displays Change", action: #selector(menuToggleAuto), keyEquivalent: "")
        auto.target = self
        auto.state = settings.autoRestoreLayouts ? .on : .off
        auto.isEnabled = settings.enabled
        menu.addItem(auto)
        if !AXIsProcessTrusted() {
            let allow = NSMenuItem(title: "Allow Accessibility…", action: #selector(menuAllow), keyEquivalent: "")
            allow.target = self
            menu.addItem(allow)
        }
    }

    /// The toggle writes `window_layouts_autorestore` to config.json through this callback.
    var setAutoRestore: ((Bool) -> Void)?

    @objc private func menuSave() { saveLayout { [weak self] in self?.notify($0) } }
    @objc private func menuRestore() { restoreLayout { [weak self] in self?.notify($0) } }
    @objc private func menuRestoreSaved(_ sender: NSMenuItem) {
        restoreLayout(id: sender.representedObject as? String) { [weak self] in self?.notify($0) }
    }
    @objc private func menuToggleAuto() {
        settings.autoRestoreLayouts.toggle()
        setAutoRestore?(settings.autoRestoreLayouts)
    }
    @objc private func menuAllow() { askedForPermission = false; _ = trusted() }

    /// Shown after a menu action, as a notification-free little confirmation in the log and a beep on failure.
    var notify: (String) -> Void = { _ in }

    // MARK: Displays

    struct Screen {
        var id: String
        var name: String
        var frame: CGRect  // whole display, Accessibility coordinates
        var visible: CGRect  // without menu bar and Dock
    }

    static func mainHeight() -> CGFloat { NSScreen.screens.first?.frame.height ?? 0 }

    static func screens() -> [Screen] {
        let height = mainHeight()
        return NSScreen.screens.map { screen in
            Screen(id: displayID(screen), name: screen.localizedName,
                   frame: WindowGeometry.flipped(screen.frame, mainDisplayHeight: height),
                   visible: WindowGeometry.flipped(screen.visibleFrame, mainDisplayHeight: height))
        }
    }

    /// The main display first (the one with the menu bar), as WindowLayoutStore expects.
    static func displays() -> [LayoutDisplay] {
        screens().map { LayoutDisplay(id: $0.id, name: $0.name, visible: $0.visible) }
    }

    static func screen(for frame: CGRect, among screens: [Screen]) -> Screen? {
        func area(_ rect: CGRect) -> CGFloat { rect.isNull ? 0 : rect.width * rect.height }
        let best = screens.max { area($0.frame.intersection(frame)) < area($1.frame.intersection(frame)) }
        if let best, area(best.frame.intersection(frame)) > 0 { return best }
        return screens.first
    }

    /// A display's UUID survives reboots and port changes, unlike its CGDirectDisplayID.
    private static func displayID(_ screen: NSScreen) -> String {
        let key = NSDeviceDescriptionKey("NSScreenNumber")
        guard let number = screen.deviceDescription[key] as? NSNumber else { return screen.localizedName }
        let display = CGDirectDisplayID(number.uint32Value)
        guard let uuid = CGDisplayCreateUUIDFromDisplayID(display)?.takeRetainedValue(),
              let text = CFUUIDCreateString(nil, uuid) else { return "display-\(display)" }
        return text as String
    }

    static func pointer() -> CGPoint {
        let location = NSEvent.mouseLocation
        return CGPoint(x: location.x, y: mainHeight() - location.y)
    }
}

@_silgen_name("_AXUIElementGetWindow")
private func _AXUIElementGetWindow(_ element: AXUIElement, _ id: UnsafeMutablePointer<CGWindowID>) -> AXError

/// The Accessibility calls that read and move other apps' windows. Not tied to the main actor, so saving and
/// restoring a layout can walk every app's windows off the main thread (each call can wait on a busy app).
enum AXWindows {
    private static let timeout: Float = 0.5

    /// An app whose windows a layout can hold.
    struct App: Sendable {
        var pid: pid_t
        var id: String
        var name: String
    }

    /// Every app with a Dock icon that isn't hidden (and isn't Capy). Read on the main thread, then walked off it.
    @MainActor
    static func regularApps() -> [App] {
        NSWorkspace.shared.runningApplications.compactMap { app in
            guard app.activationPolicy == .regular, !app.isHidden, app.processIdentifier != getpid() else { return nil }
            let name = app.localizedName ?? "App"
            return App(pid: app.processIdentifier, id: app.bundleIdentifier ?? name, name: name)
        }
    }

    @MainActor
    static func focusedWindow() -> AXUIElement? {
        guard let app = NSWorkspace.shared.frontmostApplication, app.processIdentifier != getpid() else { return nil }
        let element = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(element, timeout)
        return self.element(element, kAXFocusedWindowAttribute) ?? self.element(element, kAXMainWindowAttribute)
    }

    /// The window under a point (Accessibility coordinates), unless it's one of Capy's own.
    static func window(at point: CGPoint) -> AXUIElement? {
        let system = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(system, 0.25)
        var hit: AXUIElement?
        guard AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &hit) == .success, let hit else { return nil }
        var pid: pid_t = 0
        guard AXUIElementGetPid(hit, &pid) == .success, pid != getpid() else { return nil }
        if string(hit, kAXRoleAttribute) == kAXWindowRole { return hit }
        return element(hit, kAXWindowAttribute)
    }

    /// Every standard, visible window of these apps, with what saved layouts need to know about it.
    static func all(in apps: [App]) -> [(AXUIElement, LiveWindow)] {
        var result: [(AXUIElement, LiveWindow)] = []
        for app in apps {
            let element = AXUIElementCreateApplication(app.pid)
            AXUIElementSetMessagingTimeout(element, timeout)
            var value: CFTypeRef?
            guard AXUIElementCopyAttributeValue(element, kAXWindowsAttribute as CFString, &value) == .success,
                  let windows = value as? [AXUIElement] else { continue }
            for window in windows {
                guard string(window, kAXSubroleAttribute) == kAXStandardWindowSubrole,
                      bool(window, kAXMinimizedAttribute) != true, bool(window, "AXFullScreen") != true,
                      let frame = frame(of: window) else { continue }
                result.append((window, LiveWindow(app: app.id, appName: app.name,
                                                  title: string(window, kAXTitleAttribute) ?? "", frame: frame)))
            }
        }
        return result
    }

    // MARK: The window switcher (WindowSwitcher.swift)

    /// The window server id of an Accessibility window. A private call, but the one every window manager uses
    /// (Rectangle, AltTab): nothing public links the two.
    static func windowID(of window: AXUIElement) -> CGWindowID? {
        var id: CGWindowID = 0
        return _AXUIElementGetWindow(window, &id) == .success && id != 0 ? id : nil
    }

    /// The Accessibility element for a window the window server listed, found among its app's windows.
    static func window(id: CGWindowID, pid: pid_t) -> AXUIElement? {
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, timeout)
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &value) == .success,
              let windows = value as? [AXUIElement] else { return nil }
        return windows.first { windowID(of: $0) == id }
    }

    /// Minimized windows and hidden apps' windows (the window server doesn't list them as on screen), plus the
    /// title of every window of these apps, for windows the window server listed without one. Slow apps time out
    /// after a quarter second, so this runs off the main thread.
    static func switcherWindows(in apps: [App], hidden: Set<pid_t>) -> (offScreen: [SwitcherWindow], titles: [UInt32: String]) {
        var offScreen: [SwitcherWindow] = []
        var titles: [UInt32: String] = [:]
        for app in apps {
            let element = AXUIElementCreateApplication(app.pid)
            AXUIElementSetMessagingTimeout(element, 0.25)
            var value: CFTypeRef?
            guard AXUIElementCopyAttributeValue(element, kAXWindowsAttribute as CFString, &value) == .success,
                  let windows = value as? [AXUIElement] else { continue }
            for window in windows {
                guard let id = windowID(of: window) else { continue }
                let title = string(window, kAXTitleAttribute) ?? ""
                if !title.isEmpty { titles[id] = title }
                let minimized = bool(window, kAXMinimizedAttribute) == true
                guard minimized || hidden.contains(app.pid), string(window, kAXSubroleAttribute) == kAXStandardWindowSubrole,
                      let frame = frame(of: window) else { continue }
                offScreen.append(SwitcherWindow(id: id, pid: app.pid, appName: app.name, title: title, frame: frame,
                                                isMinimized: minimized, isHidden: hidden.contains(app.pid)))
            }
        }
        return (offScreen, titles)
    }

    /// Brings one window forward: unhides its app, un-minimizes it, raises it above the app's other windows and
    /// makes the app frontmost. Setting AXFrontmost works where NSRunningApplication.activate is turned down
    /// because Capy itself isn't the active app.
    @MainActor
    static func focus(id: CGWindowID, pid: pid_t) {
        guard let app = NSRunningApplication(processIdentifier: pid) else { return }
        if app.isHidden { app.unhide() }
        if let window = window(id: id, pid: pid) {
            if bool(window, kAXMinimizedAttribute) == true {
                AXUIElementSetAttributeValue(window, kAXMinimizedAttribute as CFString, kCFBooleanFalse)
            }
            AXUIElementSetAttributeValue(window, kAXMainAttribute as CFString, kCFBooleanTrue)
            AXUIElementPerformAction(window, kAXRaiseAction as CFString)
        }
        let element = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(element, timeout)
        AXUIElementSetAttributeValue(element, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
        app.activate()
    }

    /// Presses a window's close or minimize button, as a click would (so the app can still ask to save).
    static func press(_ button: String, ofWindow id: CGWindowID, pid: pid_t) -> Bool {
        guard let window = window(id: id, pid: pid) else { return false }
        if button == kAXMinimizeButtonAttribute {
            return AXUIElementSetAttributeValue(window, kAXMinimizedAttribute as CFString, kCFBooleanTrue) == .success
        }
        guard let target = element(window, button) else { return false }
        return AXUIElementPerformAction(target, kAXPressAction as CFString) == .success
    }

    static func frame(of window: AXUIElement) -> CGRect? {
        var origin = CGPoint.zero, size = CGSize.zero
        guard let position = value(window, kAXPositionAttribute), AXValueGetValue(position, .cgPoint, &origin),
              let extent = value(window, kAXSizeAttribute), AXValueGetValue(extent, .cgSize, &size) else { return nil }
        return CGRect(origin: origin, size: size)
    }

    /// Size, then position, then size again: a window moving to a smaller display may be clamped by its old one.
    static func setFrame(_ frame: CGRect, of window: AXUIElement) {
        var pid: pid_t = 0
        var app: AXUIElement?
        var enhanced = false
        // Apps with VoiceOver-style "enhanced UI" on (Chrome, Electron) animate every change; pause it meanwhile.
        if AXUIElementGetPid(window, &pid) == .success {
            let element = AXUIElementCreateApplication(pid)
            if bool(element, "AXEnhancedUserInterface") == true {
                enhanced = true
                AXUIElementSetAttributeValue(element, "AXEnhancedUserInterface" as CFString, kCFBooleanFalse)
            }
            app = element
        }
        var size = frame.size, origin = frame.origin
        if let value = AXValueCreate(.cgSize, &size) { AXUIElementSetAttributeValue(window, kAXSizeAttribute as CFString, value) }
        if let value = AXValueCreate(.cgPoint, &origin) { AXUIElementSetAttributeValue(window, kAXPositionAttribute as CFString, value) }
        if let value = AXValueCreate(.cgSize, &size) { AXUIElementSetAttributeValue(window, kAXSizeAttribute as CFString, value) }
        if enhanced, let app { AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue) }
    }

    private static func copy(_ element: AXUIElement, _ attribute: String) -> CFTypeRef? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success else { return nil }
        return value
    }

    private static func element(_ element: AXUIElement, _ attribute: String) -> AXUIElement? {
        guard let value = copy(element, attribute), CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
        return unsafeBitCast(value, to: AXUIElement.self)
    }

    private static func value(_ element: AXUIElement, _ attribute: String) -> AXValue? {
        guard let value = copy(element, attribute), CFGetTypeID(value) == AXValueGetTypeID() else { return nil }
        return unsafeBitCast(value, to: AXValue.self)
    }

    private static func string(_ element: AXUIElement, _ attribute: String) -> String? { copy(element, attribute) as? String }
    private static func bool(_ element: AXUIElement, _ attribute: String) -> Bool? { copy(element, attribute) as? Bool }
}
