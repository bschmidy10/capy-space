import AppKit
import CapyCore

/// The drop shelf (Toolbox item "dropshelf"): shake the pointer while dragging files and a small shelf appears under
/// it. Drop the files there, go wherever they need to be, then drag them out again (all at once from the pile, or one
/// by one from the list). Quick fix hands them to Quick file fixes; Share offers AirDrop, Mail and the rest.
///
/// Watching for the shake costs nothing while the mouse is up: a mouse-down (seen by a global monitor, which needs no
/// permission) starts sampling the pointer at 60 Hz, only for as long as the button is held, and only a drag that
/// carries files counts. The shake rule itself is CapyCore's ShakeGesture, shared with Windows (app/shake.py).
@MainActor
final class DropShelf: NSObject {
    private let panel: NSPanel
    private let shelf: ShelfView
    private var monitors: [Any] = []
    private var sampler: Timer?
    private var shake = ShakeGesture()
    private var dragChange = 0
    private var dragHasFiles = false
    private var ticks = 0
    private var openedByShake = false

    /// Settings › Toolbox switch; AppDelegate refreshes it whenever the Toolbox shortcuts are reloaded.
    var enabled = true {
        didSet { enabled ? start() : stop() }
    }
    /// "Quick fix": AppDelegate stages the files for Quick file fixes and opens it.
    var onFix: (([URL]) -> Void)?

    override init() {
        panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 248, height: 150),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        shelf = ShelfView(frame: NSRect(x: 0, y: 0, width: 248, height: 150))
        super.init()
        panel.title = "Capy Space Drop shelf"
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.becomesKeyOnlyIfNeeded = true
        panel.isMovableByWindowBackground = true

        let glass = NSVisualEffectView(frame: shelf.bounds)
        glass.material = .hudWindow
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.wantsLayer = true
        glass.layer?.cornerRadius = 14
        glass.layer?.masksToBounds = true
        glass.autoresizingMask = [.width, .height]
        shelf.autoresizingMask = [.width, .height]
        glass.addSubview(shelf)
        panel.contentView = glass
        shelf.onChange = { [weak self] in self?.itemsChanged() }
        shelf.onEmptied = { [weak self] in self?.clearAndHide() }
        shelf.onClose = { [weak self] in self?.clearAndHide() }
        shelf.onFix = { [weak self] urls in self?.onFix?(urls) }
        start()
    }

    var isShown: Bool { panel.isVisible }

    func toggle() {
        if panel.isVisible { clearAndHide() } else { show(at: NSEvent.mouseLocation, byShake: false) }
    }

    /// Put files on the shelf from elsewhere in Capy (and show it).
    func add(_ urls: [URL]) {
        shelf.add(urls)
        if !panel.isVisible { show(at: NSEvent.mouseLocation, byShake: false) }
    }

    // MARK: Watching for the shake

    private func start() {
        guard enabled, monitors.isEmpty else { return }
        if let global = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown], handler: { [weak self] _ in
            MainActor.assumeIsolated { self?.mouseDown() }
        }) { monitors.append(global) }
        if let local = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown], handler: { [weak self] event in
            MainActor.assumeIsolated { self?.mouseDown() }
            return event
        }) { monitors.append(local) }
    }

    private func stop() {
        monitors.forEach(NSEvent.removeMonitor)
        monitors = []
        sampler?.invalidate()
        sampler = nil
    }

    private func mouseDown() {
        guard enabled else { return }
        shake.reset()
        dragChange = NSPasteboard(name: .drag).changeCount
        dragHasFiles = false
        ticks = 0
        sampler?.invalidate()
        let timer = Timer.scheduledTimer(withTimeInterval: 1.0 / 60, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.sample() }
        }
        timer.tolerance = 0.002
        sampler = timer
    }

    private func sample() {
        guard NSEvent.pressedMouseButtons & 1 != 0 else { return mouseUp() }
        ticks += 1
        if !dragHasFiles {
            // A file drag replaces the drag pasteboard. Look a few times a second, not on every sample.
            guard ticks % 6 == 0 else { return }
            let board = NSPasteboard(name: .drag)
            guard board.changeCount != dragChange,
                  board.canReadObject(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) else { return }
            dragHasFiles = true
        }
        guard !panel.isVisible else { return }
        let point = NSEvent.mouseLocation
        if shake.feed(time: ProcessInfo.processInfo.systemUptime, x: point.x, y: point.y) {
            show(at: point, byShake: true)
        }
    }

    private func mouseUp() {
        sampler?.invalidate()
        sampler = nil
        // Shaken open but nothing dropped: tidy away once the drop (if any) has landed.
        guard openedByShake, panel.isVisible else { return }
        Timer.scheduledTimer(withTimeInterval: 0.6, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.openedByShake, self.shelf.urls.isEmpty, !self.shelf.isTargeted else { return }
                self.clearAndHide()
            }
        }
    }

    // MARK: Showing

    private func show(at point: NSPoint, byShake: Bool) {
        openedByShake = byShake
        let size = panel.frame.size
        let screen = NSScreen.screens.first { NSMouseInRect(point, $0.frame, false) } ?? NSScreen.main
        var origin = NSPoint(x: point.x - size.width / 2, y: point.y - size.height - 24)
        if let area = screen?.visibleFrame {
            if origin.y < area.minY { origin.y = point.y + 24 }  // no room below the pointer: go above it
            origin.x = min(max(origin.x, area.minX + 8), area.maxX - size.width - 8)
            origin.y = min(max(origin.y, area.minY + 8), area.maxY - size.height - 8)
        }
        panel.setFrameOrigin(origin)
        panel.orderFrontRegardless()
    }

    private func itemsChanged() {
        if !shelf.urls.isEmpty { openedByShake = false }  // something's parked: it stays until you clear it
        let height = shelf.preferredHeight
        var frame = panel.frame
        frame.origin.y += frame.height - height
        frame.size.height = height
        panel.setFrame(frame, display: true, animate: false)
    }

    private func clearAndHide() {
        openedByShake = false
        panel.orderOut(nil)
        shelf.clear()
    }
}

/// The shelf's contents: a pile you drag out all at once, a list you drag out one by one, and three buttons.
@MainActor
final class ShelfView: NSView, NSDraggingSource {
    private(set) var urls: [URL] = []
    private(set) var isTargeted = false
    var onChange: (() -> Void)?
    /// The last file was dragged out.
    var onEmptied: (() -> Void)?
    var onClose: (() -> Void)?
    var onFix: (([URL]) -> Void)?

    private lazy var pile = PileView(shelf: self)
    private let title = NSTextField(labelWithString: "")
    private let hint = NSTextField(wrappingLabelWithString: "Drop files here")
    private let list = NSStackView()
    private let scroll = NSScrollView()
    private lazy var fix = button("wand.and.stars", "Quick fix", #selector(fixClicked))
    private lazy var share = button("square.and.arrow.up", "Share", #selector(shareClicked))
    private lazy var close = button("xmark", "Clear and close", #selector(closeClicked))
    private var dragging: [URL] = []

    static let rowHeight: CGFloat = 24

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        registerForDraggedTypes([.fileURL])
        setAccessibilityLabel("Drop shelf")

        pile.imageScaling = .scaleProportionallyUpOrDown
        pile.toolTip = "Drag out to move every file"
        pile.setAccessibilityLabel("Every file on the shelf")
        title.font = .systemFont(ofSize: 13, weight: .semibold)
        title.lineBreakMode = .byTruncatingTail
        hint.font = .systemFont(ofSize: 12)
        hint.textColor = .secondaryLabelColor
        hint.alignment = .center

        list.orientation = .vertical
        list.alignment = .leading
        list.spacing = 0
        let clip = FlippedView()
        clip.addSubview(list)
        list.translatesAutoresizingMaskIntoConstraints = false
        scroll.documentView = clip
        scroll.drawsBackground = false
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        clip.translatesAutoresizingMaskIntoConstraints = false

        let buttons = NSStackView(views: [fix, share, close])
        buttons.spacing = 2
        let header = NSStackView(views: [pile, title, NSView(), buttons])
        header.spacing = 8
        header.alignment = .centerY
        let stack = NSStackView(views: [header, hint, scroll])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6
        stack.edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 10)
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor),
            stack.topAnchor.constraint(equalTo: topAnchor),
            stack.bottomAnchor.constraint(equalTo: bottomAnchor),
            pile.widthAnchor.constraint(equalToConstant: 40),
            pile.heightAnchor.constraint(equalToConstant: 40),
            header.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -22),
            hint.widthAnchor.constraint(equalTo: header.widthAnchor),
            scroll.widthAnchor.constraint(equalTo: header.widthAnchor),
            clip.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor),
            list.leadingAnchor.constraint(equalTo: clip.leadingAnchor),
            list.trailingAnchor.constraint(equalTo: clip.trailingAnchor),
            list.topAnchor.constraint(equalTo: clip.topAnchor),
            list.bottomAnchor.constraint(equalTo: clip.bottomAnchor),
        ])
        refresh()
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is unused") }

    /// Header and padding plus one row per file, up to eight rows before the list scrolls.
    var preferredHeight: CGFloat {
        urls.isEmpty ? 110 : 76 + CGFloat(min(urls.count, 8)) * Self.rowHeight
    }

    func add(_ new: [URL]) {
        let have = Set(urls.map(\.standardizedFileURL))
        urls += new.filter { $0.isFileURL && !have.contains($0.standardizedFileURL) }
        refresh()
    }

    func clear() {
        urls = []
        refresh()
    }

    private func remove(_ gone: [URL]) {
        let set = Set(gone.map(\.standardizedFileURL))
        urls.removeAll { set.contains($0.standardizedFileURL) }
        refresh()
        if urls.isEmpty { onEmptied?() }
    }

    private func refresh() {
        title.stringValue = urls.isEmpty ? "Drop shelf" : urls.count == 1 ? urls[0].lastPathComponent : "\(urls.count) files"
        hint.isHidden = !urls.isEmpty
        scroll.isHidden = urls.isEmpty
        fix.isEnabled = !urls.isEmpty
        share.isEnabled = !urls.isEmpty
        pile.image = urls.first.map { NSWorkspace.shared.icon(forFile: $0.path) }
            ?? NSImage(systemSymbolName: "tray.and.arrow.down", accessibilityDescription: nil)
        list.arrangedSubviews.forEach { $0.removeFromSuperview() }
        for url in urls { list.addArrangedSubview(ShelfRow(url: url, shelf: self)) }
        onChange?()
    }

    private func button(_ symbol: String, _ label: String, _ action: Selector) -> NSButton {
        let image = NSImage(systemSymbolName: symbol, accessibilityDescription: label) ?? NSImage()
        let b = NSButton(image: image, target: self, action: action)
        b.isBordered = false
        b.toolTip = label
        b.setAccessibilityLabel(label)
        b.widthAnchor.constraint(equalToConstant: 22).isActive = true
        return b
    }

    @objc private func fixClicked() { onFix?(urls) }
    @objc private func closeClicked() { onClose?() }
    @objc private func shareClicked() {
        NSSharingServicePicker(items: urls).show(relativeTo: share.bounds, of: share, preferredEdge: .minY)
    }

    // MARK: Dropping files on the shelf

    private func fileURLs(_ info: NSDraggingInfo) -> [URL] {
        info.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        guard (sender.draggingSource as? ShelfView) !== self, !fileURLs(sender).isEmpty else { return [] }
        isTargeted = true
        layer?.backgroundColor = NSColor.controlAccentColor.withAlphaComponent(0.18).cgColor
        return .copy
    }

    override func draggingExited(_ sender: NSDraggingInfo?) { endTargeting() }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        endTargeting()
        let new = fileURLs(sender)
        guard !new.isEmpty else { return false }
        add(new)
        return true
    }

    override func concludeDragOperation(_ sender: NSDraggingInfo?) { endTargeting() }

    private func endTargeting() {
        isTargeted = false
        layer?.backgroundColor = nil
    }

    // MARK: Dragging files out

    func beginDrag(_ files: [URL], event: NSEvent, from view: NSView) {
        dragging = files
        let items = files.enumerated().map { index, url -> NSDraggingItem in
            let item = NSDraggingItem(pasteboardWriter: url as NSURL)
            let frame = convert(view.bounds, from: view).offsetBy(dx: CGFloat(index) * 3, dy: CGFloat(-index) * 3)
            item.setDraggingFrame(frame, contents: NSWorkspace.shared.icon(forFile: url.path))
            return item
        }
        beginDraggingSession(with: items, event: event, source: self)
    }

    func draggingSession(_ session: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation {
        context == .outsideApplication ? [.copy, .move, .generic] : []
    }

    func draggingSession(_ session: NSDraggingSession, endedAt screenPoint: NSPoint, operation: NSDragOperation) {
        // Delivered somewhere: it leaves the shelf. Dropped nowhere: it stays.
        if !operation.isEmpty { remove(dragging) }
        dragging = []
    }
}

/// The pile at the top of the shelf: drag it to take every file at once.
@MainActor
private final class PileView: NSImageView {
    private weak var shelf: ShelfView?
    private var start: NSPoint?

    init(shelf: ShelfView) {
        self.shelf = shelf
        super.init(frame: NSRect(x: 0, y: 0, width: 40, height: 40))
        imageScaling = .scaleProportionallyUpOrDown
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is unused") }

    // The panel moves by its background; these views drag files instead.
    override var mouseDownCanMoveWindow: Bool { false }

    override func mouseDown(with event: NSEvent) { start = event.locationInWindow }

    override func mouseDragged(with event: NSEvent) {
        guard let start, let shelf, !shelf.urls.isEmpty,
              hypot(event.locationInWindow.x - start.x, event.locationInWindow.y - start.y) > 3 else { return }
        self.start = nil
        shelf.beginDrag(shelf.urls, event: event, from: self)
    }
}

/// One file on the shelf: drag it out on its own, or double-click to open it.
@MainActor
private final class ShelfRow: NSView {
    let url: URL
    private weak var shelf: ShelfView?
    private var start: NSPoint?

    init(url: URL, shelf: ShelfView) {
        self.url = url
        self.shelf = shelf
        super.init(frame: NSRect(x: 0, y: 0, width: 200, height: ShelfView.rowHeight))
        let icon = NSImageView(image: NSWorkspace.shared.icon(forFile: url.path))
        let name = NSTextField(labelWithString: url.lastPathComponent)
        name.lineBreakMode = .byTruncatingMiddle
        name.font = .systemFont(ofSize: 12)
        let row = NSStackView(views: [icon, name])
        row.spacing = 6
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)
        toolTip = url.path
        setAccessibilityLabel(url.lastPathComponent)
        NSLayoutConstraint.activate([
            icon.widthAnchor.constraint(equalToConstant: 18), icon.heightAnchor.constraint(equalToConstant: 18),
            row.leadingAnchor.constraint(equalTo: leadingAnchor), row.trailingAnchor.constraint(lessThanOrEqualTo: trailingAnchor),
            row.centerYAnchor.constraint(equalTo: centerYAnchor),
            heightAnchor.constraint(equalToConstant: ShelfView.rowHeight),
        ])
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is unused") }

    override var mouseDownCanMoveWindow: Bool { false }

    /// The whole row takes the click, not the icon or the label inside it.
    override func hitTest(_ point: NSPoint) -> NSView? {
        frame.contains(point) ? self : nil
    }

    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 { NSWorkspace.shared.open(url); return }
        start = event.locationInWindow
    }

    override func mouseDragged(with event: NSEvent) {
        guard let start, hypot(event.locationInWindow.x - start.x, event.locationInWindow.y - start.y) > 3 else { return }
        self.start = nil
        shelf?.beginDrag([url], event: event, from: self)
    }
}

private final class FlippedView: NSView {
    override var isFlipped: Bool { true }
}
