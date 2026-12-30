import AppKit
import CapyCore
import UniformTypeIdentifiers

/// The screenshot editor. A mark stays selected after it is drawn, so it can be moved, reshaped, recolored or deleted
/// right away; Return copies the result, closes the editor and goes back to the app underneath.
@MainActor
final class ShotEditorWindow: NSWindow, NSWindowDelegate {
    var documentID = UUID()
    let canvas: ShotCanvas
    var sharingAllowed: (() async -> Bool)?
    func snapshot() -> CGImage? { canvas.commitText(); return canvas.rendered() }
    private let status = NSTextField(wrappingLabelWithString: "")
    private var toolButtons: [ShotTool: NSButton] = [:]
    private var swatches: [String: SwatchButton] = [:]
    private let moreTools = NSPopUpButton(frame: .zero, pullsDown: true)
    private let sizes = NSSegmentedControl()
    private var undoButton: NSButton!
    private var redoButton: NSButton!
    private var closeArmed = false
    /// Copies and saves the shot, then says how it went and whether it is on the clipboard.
    var onCopy: ((CGImage, @escaping (String, Bool) -> Void) -> Void)?
    var onPin: ((CGImage) -> Void)?
    var onCopyText: (() -> Void)?
    var onClosed: (() -> Void)?
    /// Whether the marks can be reopened after closing.
    var keepsMarks: (() -> Bool)?

    init(image: CGImage, scale: CGFloat) {
        canvas = ShotCanvas(image: image, scale: scale)
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main ?? NSScreen.screens[0]
        let visible = screen.visibleFrame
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
        canvas.onChange = { [weak self] in self?.refresh() }

        let bar = NSStackView(views: toolViews() + [NSView()] + colorViews() + [sizeControl()])
        bar.spacing = 4
        bar.setHuggingPriority(.defaultLow, for: .horizontal)

        undoButton = iconButton("arrow.uturn.backward", "Undo (⌘Z)", #selector(undoMark))
        redoButton = iconButton("arrow.uturn.forward", "Redo (⇧⌘Z)", #selector(redoMark))
        let done = ShotPreviewPanel.button("Copy & Close", self, #selector(copyAndClose))
        done.bezelColor = .controlAccentColor
        done.toolTip = "Return copies the shot and closes. ⌘C copies and stays open."
        status.textColor = .secondaryLabelColor
        status.font = .systemFont(ofSize: 11)
        status.isSelectable = false
        status.maximumNumberOfLines = 2  // the longest hints need two lines in a small window
        status.cell?.truncatesLastVisibleLine = true
        status.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        status.setContentHuggingPriority(NSLayoutConstraint.Priority(1), for: .horizontal)
        let imageMenu = editorMenu()
        imageMenu.controlSize = .small
        imageMenu.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        let actions = NSStackView(views: [
            undoButton, redoButton, status, imageMenu, ShotPreviewPanel.button("Copy text", self, #selector(copyText)),
            ShotPreviewPanel.button("Pin", self, #selector(pin)), ShotPreviewPanel.button("Save as…", self, #selector(saveAs)), done,
        ])
        actions.spacing = 6
        actions.distribution = .fill  // the status takes the spare room, so the buttons stay put when it changes

        let stack = NSStackView(views: [bar, canvas, actions])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 12)
        canvas.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            bar.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -24),
            canvas.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -24),
            canvas.heightAnchor.constraint(greaterThanOrEqualToConstant: 120),
            actions.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -24),
            actions.heightAnchor.constraint(equalToConstant: 28),
        ])
        contentView = stack
        contentMinSize = CGSize(width: min(744, visible.width - 16), height: 240)
        setFrameOrigin(CGPoint(x: visible.midX - frame.width / 2, y: visible.midY - frame.height / 2))
        select(canvas.tool)
        refresh()
    }

    // MARK: Controls

    private func iconButton(_ symbol: String, _ tip: String, _ action: Selector) -> NSButton {
        let button = NSButton(image: NSImage(systemSymbolName: symbol, accessibilityDescription: tip) ?? NSImage(), target: self, action: action)
        button.bezelStyle = .texturedRounded
        button.toolTip = tip
        button.setContentHuggingPriority(.defaultHigh, for: .horizontal)
        tint(button, .labelColor)
        return button
    }

    /// Colors the symbol itself: a bordered button ignores contentTintColor and draws every symbol in the accent color.
    private func tint(_ button: NSButton, _ color: NSColor) {
        button.image = button.image?.withSymbolConfiguration(NSImage.SymbolConfiguration(paletteColors: [color]))
    }

    private func toolViews() -> [NSView] {
        var views: [NSView] = []
        for tool in ShotTool.primary {
            let button = iconButton(tool.symbol, "\(tool.title) (\(tool.key.uppercased()))", #selector(pickTool(_:)))
            button.setButtonType(.pushOnPushOff)
            button.identifier = NSUserInterfaceItemIdentifier(tool.rawValue)
            toolButtons[tool] = button
            views.append(button)
        }
        moreTools.addItem(withTitle: "More")
        for tool in ShotTool.more {
            // The letter is part of the name: as a key equivalent it would also fire while typing text on the shot.
            moreTools.addItem(withTitle: "\(tool.title) (\(tool.key.uppercased()))")
            guard let item = moreTools.lastItem else { continue }
            item.image = NSImage(systemSymbolName: tool.symbol, accessibilityDescription: nil)
            item.representedObject = tool.rawValue
        }
        moreTools.bezelStyle = .texturedRounded
        moreTools.toolTip = "More tools"
        moreTools.target = self
        moreTools.action = #selector(pickMoreTool(_:))
        return views + [moreTools]
    }

    private func colorViews() -> [NSView] {
        ShotGeometry.colors.enumerated().map { index, hex in
            let swatch = SwatchButton(title: "", target: self, action: #selector(pickColor(_:)))
            swatch.isBordered = false
            swatch.color = MarkRenderer.color(hex)
            swatch.identifier = NSUserInterfaceItemIdentifier(hex)
            swatch.toolTip = "Color (\(index + 1))"
            swatch.setAccessibilityLabel("Color \(hex)")
            swatch.widthAnchor.constraint(equalToConstant: 20).isActive = true
            swatch.heightAnchor.constraint(equalToConstant: 20).isActive = true
            swatches[hex] = swatch
            return swatch
        }
    }

    private func sizeControl() -> NSView {
        sizes.segmentCount = ShotGeometry.sizes.count
        sizes.trackingMode = .selectOne
        sizes.segmentStyle = .texturedRounded
        for (index, dot) in [CGFloat(5), 8, 12].enumerated() {
            let image = NSImage(size: CGSize(width: 14, height: 14), flipped: false) { rect in
                NSColor.black.setFill()
                NSBezierPath(ovalIn: CGRect(x: rect.midX - dot / 2, y: rect.midY - dot / 2, width: dot, height: dot)).fill()
                return true
            }
            image.isTemplate = true
            image.accessibilityDescription = ["Small", "Medium", "Large"][index]
            sizes.setImage(image, forSegment: index)
            sizes.setToolTip("\(["Small", "Medium", "Large"][index]) marks ([ and ])", forSegment: index)
        }
        sizes.target = self
        sizes.action = #selector(pickSize(_:))
        return sizes
    }

    func show(status text: String) { status.stringValue = text }

    /// The buttons follow the selected mark, or what the next mark will use.
    private func refresh() {
        for (key, button) in toolButtons {
            button.state = key == canvas.tool ? .on : .off
            tint(button, key == canvas.tool ? .controlAccentColor : .labelColor)
        }
        let more = ShotTool.more.contains(canvas.tool)
        moreTools.item(at: 0)?.title = more ? canvas.tool.title : "More"
        for (hex, swatch) in swatches { swatch.isOn = hex == canvas.activeColor }
        sizes.selectedSegment = ShotGeometry.sizes.firstIndex(of: canvas.activeSize) ?? 1
        undoButton?.isEnabled = canvas.canUndo
        redoButton?.isEnabled = canvas.canRedo
        closeArmed = false
    }

    private func select(_ tool: ShotTool) {
        canvas.tool = tool
        status.stringValue = switch tool {
        case .select: "Click a mark to move, reshape or recolor it. Delete removes it."
        case .measure: "Drag to measure. Click to measure the space around a point."
        case .crop: "Drag to crop, or click a flat area to fit its edges."
        case .erase: "Drag around an object to fill it from nearby edges. Use Mask text for sensitive content."
        case .pick: "Click to copy a color. Shift-click another pixel for the contrast ratio."
        case .lens: "Drag an oval to magnify 2×. Keep it clear of redactions."
        case .step: "Click to place the next number."
        case .text: "Click where the text goes, type, then press Return. Click text to change it."
        case .pen: "Draw freehand."
        default: "Drag to draw. Shift keeps it straight or square. Return copies and closes."
        }
        makeFirstResponder(canvas)
    }

    // MARK: Actions

    @objc private func pickTool(_ sender: NSButton) {
        if let id = sender.identifier?.rawValue, let tool = ShotTool(rawValue: id) { select(tool) }
    }

    @objc private func pickMoreTool(_ sender: NSPopUpButton) {
        if let id = sender.selectedItem?.representedObject as? String, let tool = ShotTool(rawValue: id) { select(tool) }
    }

    @objc private func pickColor(_ sender: NSButton) {
        if let hex = sender.identifier?.rawValue { canvas.use(color: hex) }
    }

    @objc private func pickSize(_ sender: NSSegmentedControl) {
        if ShotGeometry.sizes.indices.contains(sender.selectedSegment) { canvas.use(size: ShotGeometry.sizes[sender.selectedSegment]) }
    }

    private func stepSize(_ by: Int) {
        let now = ShotGeometry.sizes.firstIndex(of: canvas.activeSize) ?? 1
        canvas.use(size: ShotGeometry.sizes[min(max(now + by, 0), ShotGeometry.sizes.count - 1)])
    }

    @objc private func undoMark() { canvas.undoLast() }
    @objc private func redoMark() { canvas.redo() }
    @objc private func copyText() { status.stringValue = "Reading text…"; onCopyText?() }

    @objc private func pin() {
        canvas.commitText()
        if let image = canvas.rendered() { onPin?(image) }
    }

    @objc func copyShot() { copy(closing: false) }
    @objc private func copyAndClose() { copy(closing: true) }

    private func copy(closing: Bool) {
        canvas.commitText()
        guard let image = canvas.rendered() else { return }
        status.stringValue = "Copying…"
        onCopy?(image) { [weak self] note, copied in
            guard let self else { return }
            self.status.stringValue = "\(note)."
            if closing, copied { self.close() }  // otherwise stay, so the reason can be read
        }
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

    // MARK: Keys

    /// Before the app's menu, whose View commands would otherwise zoom the page instead of the shot. The app has no
    /// Edit menu, so the text being typed gets its commands from here too.
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection([.command, .shift, .option, .control])
        guard flags == .command || flags == [.command, .shift], attachedSheet == nil else { return super.performKeyEquivalent(with: event) }
        let key = event.charactersIgnoringModifiers?.lowercased() ?? ""
        if canvas.isTyping {
            let edits: [String: Selector] = ["v": #selector(NSText.paste(_:)), "c": #selector(NSText.copy(_:)),
                                             "x": #selector(NSText.cut(_:)), "a": #selector(NSText.selectAll(_:))]
            if flags == .command, let action = edits[key] { return NSApp.sendAction(action, to: nil, from: self) }
        }
        switch (key, flags == .command) {
        case ("z", true): undoMark()
        case ("z", false): redoMark()
        case ("c", true): copyShot()
        case ("s", true): saveAs()
        case ("w", true): performClose(nil)
        case ("=", _), ("+", _): canvas.zoom(by: 1.25)
        case ("-", true): canvas.zoom(by: 0.8)
        case ("0", true): canvas.zoomToFit()
        default: return super.performKeyEquivalent(with: event)
        }
        return true
    }

    override func keyDown(with event: NSEvent) {
        let flags = event.modifierFlags.intersection([.command, .shift, .option, .control])
        guard !canvas.isTyping, flags.isEmpty || flags == .shift else { return super.keyDown(with: event) }
        let step: CGFloat = flags == .shift ? 10 : 1
        switch event.keyCode {
        case 36, 76: return copyAndClose()
        case 51, 117: return canvas.deleteSelected()
        case 53: return escape()
        case 123: return canvas.nudge(CGPoint(x: -step, y: 0))
        case 124: return canvas.nudge(CGPoint(x: step, y: 0))
        case 125: return canvas.nudge(CGPoint(x: 0, y: step))
        case 126: return canvas.nudge(CGPoint(x: 0, y: -step))
        default: break
        }
        let key = event.charactersIgnoringModifiers?.lowercased() ?? ""
        if flags.isEmpty {
            if let tool = ShotTool.allCases.first(where: { $0.key == key }) { return select(tool) }
            if let number = Int(key), ShotGeometry.colors.indices.contains(number - 1) {
                return canvas.use(color: ShotGeometry.colors[number - 1])
            }
            if key == "[" || key == "]" { return stepSize(key == "[" ? -1 : 1) }
            if key == "p" { return pin() }
        }
        super.keyDown(with: event)
    }

    /// Esc lets go of the selected mark first, then closes. Marks that can't be reopened need a second press.
    private func escape() {
        if canvas.deselect() { return }
        if canvas.hasChanges, keepsMarks?() != true, !closeArmed {
            closeArmed = true
            status.stringValue = "Press Esc again to close without your marks, or Return to copy them."
            return
        }
        close()
    }

    func windowWillClose(_ notification: Notification) {
        onClosed?()
        onClosed = nil
    }
}

/// A color to mark up with. The chosen one has a ring set apart from it, so it shows around any color.
@MainActor
final class SwatchButton: NSButton {
    var color = NSColor.clear
    var isOn = false {
        didSet {
            needsDisplay = true
            setAccessibilityValue(isOn ? "Selected" : "")
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        let dot = NSBezierPath(ovalIn: bounds.insetBy(dx: isOn ? 4 : 2.5, dy: isOn ? 4 : 2.5))
        color.setFill()
        dot.fill()
        NSColor.tertiaryLabelColor.setStroke()
        dot.stroke()
        guard isOn else { return }
        let ring = NSBezierPath(ovalIn: bounds.insetBy(dx: 1, dy: 1))
        ring.lineWidth = 2
        NSColor.controlAccentColor.setStroke()
        ring.stroke()
    }
}

/// The shot and its marks, scaled to fit. Marks are kept in image pixels.
@MainActor
final class ShotCanvas: NSView, NSTextFieldDelegate {
    private struct Version {
        var image: CGImage
        var marks: [ShotMark]
    }

    private enum Drag {
        case draw
        case move(Int, ShotMark)
        case resize(Int, ShotMark, handle: Int)
    }

    private var image: CGImage
    private let pixelScale: CGFloat
    private var blur: BlurCache
    private var marks: [ShotMark] = []
    private var undoStack: [Version] = []
    private var redoStack: [Version] = []
    private var selected: Int?
    private var draft: ShotMark?
    private var drag: Drag?
    private var dragStart: CGPoint?
    private var sampleColor: String?
    private var luminance: [UInt8]?
    private var revision = 0
    private var zoom: CGFloat = 1
    private var pan: CGPoint = .zero
    private var opened = false
    private var textField: NSTextField?
    private var textAt: CGPoint = .zero
    /// The text mark being retyped. It isn't drawn meanwhile.
    private var retyping: Int?
    private var color: String
    private var size: CGFloat
    var onStatus: ((String) -> Void)?
    /// The tool, selection, colors or undo history changed.
    var onChange: (() -> Void)?

    var tool: ShotTool {
        didSet {
            commitText()
            selected = nil
            if tool.draws { UserDefaults.standard.set(tool.rawValue, forKey: "ShotTool") }
            window?.invalidateCursorRects(for: self)
            changed()
        }
    }
    var snapping = UserDefaults.standard.bool(forKey: "ShotSnapping") {
        didSet { UserDefaults.standard.set(snapping, forKey: "ShotSnapping") }
    }

    init(image: CGImage, scale: CGFloat) {
        self.image = image
        pixelScale = scale
        blur = BlurCache(image: image, scale: scale)
        let defaults = UserDefaults.standard
        tool = defaults.string(forKey: "ShotTool").flatMap(ShotTool.init(rawValue:)) ?? .arrow
        color = defaults.string(forKey: "ShotColor").flatMap { ShotGeometry.colors.contains($0) ? $0 : nil } ?? ShotGeometry.colors[0]
        let saved = CGFloat(defaults.double(forKey: "ShotSize"))
        size = ShotGeometry.sizes.contains(saved) ? saved : 1
        super.init(frame: .zero)
        clipsToBounds = true
        setAccessibilityLabel("Screenshot editor canvas")
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    var isTyping: Bool { textField != nil }
    var canUndo: Bool { !undoStack.isEmpty }
    var canRedo: Bool { !redoStack.isEmpty }
    var hasChanges: Bool { !undoStack.isEmpty }
    var activeColor: String { selectedMark?.color ?? color }
    var activeSize: CGFloat { selectedMark?.size ?? size }
    private var selectedMark: ShotMark? { selected.flatMap { marks.indices.contains($0) ? marks[$0] : nil } }

    private func changed() {
        needsDisplay = true
        onChange?()
    }

    func document(id: UUID) -> ShotDocument {
        commitText()
        return ShotDocument(id: id, image: image, scale: pixelScale, marks: marks)
    }

    func restore(_ saved: [ShotMark]) {
        marks = saved
        changed()
    }

    // MARK: Undo

    /// Call before every change.
    private func record() {
        undoStack.append(Version(image: image, marks: marks))
        redoStack.removeAll()
        // Versions share their image until it is replaced, so only the different ones count.
        func cost() -> Int {
            var total = 0
            for (index, version) in undoStack.enumerated() where index == 0 || undoStack[index - 1].image !== version.image {
                total += version.image.bytesPerRow * version.image.height
            }
            return total
        }
        while undoStack.count > 1, undoStack.count > 200 || cost() > 160_000_000 { undoStack.removeFirst() }
    }

    private func show(_ version: Version) {
        selected = nil
        marks = version.marks
        if version.image !== image {
            image = version.image
            luminance = nil
            blur = BlurCache(image: image, scale: pixelScale)
            revision += 1
            zoom = 1
            pan = .zero
            onStatus?("\(image.width) × \(image.height) px")
        }
        changed()
    }

    func undoLast() {
        if isTyping { return cancelText() }
        guard let last = undoStack.popLast() else { return }
        redoStack.append(Version(image: image, marks: marks))
        show(last)
    }

    func redo() {
        guard !isTyping, let next = redoStack.popLast() else { return }
        undoStack.append(Version(image: image, marks: marks))
        show(next)
    }

    // MARK: The whole image

    func replace(_ next: CGImage?, keeping layers: [ShotMark] = []) {
        guard let next else { onStatus?("Image is too large or could not be processed."); return }
        record()
        show(Version(image: next, marks: layers))
        onStatus?("\(next.width) × \(next.height) px · ⌘Z to undo")
    }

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

    // MARK: The selected mark

    /// Recolors the selected mark, and uses the color for the next ones.
    func use(color hex: String) {
        color = hex
        UserDefaults.standard.set(hex, forKey: "ShotColor")
        textField?.textColor = MarkRenderer.color(hex)
        changeSelected { $0.color = hex }
    }

    func use(size next: CGFloat) {
        size = next
        UserDefaults.standard.set(Double(next), forKey: "ShotSize")
        changeSelected { $0.size = next }
    }

    private func changeSelected(_ change: (inout ShotMark) -> Void) {
        if let selected, var mark = selectedMark {
            change(&mark)
            if mark != marks[selected] {
                record()
                marks[selected] = mark
            }
        }
        changed()
    }

    func nudge(_ by: CGPoint) {
        changeSelected { [pixelScale] in
            $0 = $0.transformed { CGPoint(x: $0.x + by.x * pixelScale, y: $0.y + by.y * pixelScale) }
        }
    }

    func deleteSelected() {
        guard let selected, selectedMark != nil else { return }
        record()
        marks.remove(at: selected)
        self.selected = nil
        changed()
    }

    /// Lets go of the selected mark. False when there was none.
    func deselect() -> Bool {
        guard selected != nil else { return false }
        selected = nil
        changed()
        return true
    }

    private func add(_ mark: ShotMark, selecting: Bool = true) {
        record()
        marks.append(mark)
        selected = selecting ? marks.count - 1 : nil
        changed()
    }

    // MARK: Zoom

    /// The image's rectangle in the view.
    private var imageRect: CGRect {
        ShotGeometry.imageRect(image: ShotStudio.size(image), view: bounds.size, zoom: zoom, pan: pan)
    }

    /// Pinch, ⌘-scroll, ⌘+ and ⌘−: up to eight times the fitted size, keeping the point under the pointer still.
    func zoom(by factor: CGFloat, at anchor: CGPoint? = nil) {
        commitText()
        let point = anchor ?? CGPoint(x: bounds.midX, y: bounds.midY)
        let old = imageRect
        let limit = max(8, ShotGeometry.openingZoom(image: ShotStudio.size(image), view: bounds.size, scale: pixelScale) * 4)
        zoom = min(limit, max(1, zoom * factor))
        let fitted = ShotGeometry.imageRect(image: ShotStudio.size(image), view: bounds.size, zoom: zoom, pan: .zero)
        let ratio = fitted.width / max(old.width, 1)
        moveImage(to: CGPoint(x: point.x - (point.x - old.minX) * ratio, y: point.y - (point.y - old.minY) * ratio))
    }

    func zoomToFit() {
        commitText()
        zoom = 1
        pan = .zero
        needsDisplay = true
    }

    /// Pans so the image's corner lands here, or as near as its edges allow.
    private func moveImage(to origin: CGPoint) {
        let size = imageRect.size
        pan = CGPoint(x: origin.x - (bounds.width - size.width) / 2, y: origin.y - (bounds.height - size.height) / 2)
        let kept = imageRect  // forget what went past the edges, so panning back responds at once
        pan = CGPoint(x: kept.minX - (bounds.width - size.width) / 2, y: kept.minY - (bounds.height - size.height) / 2)
        needsDisplay = true
    }

    override func magnify(with event: NSEvent) {
        zoom(by: 1 + event.magnification, at: convert(event.locationInWindow, from: nil))
    }

    override func scrollWheel(with event: NSEvent) {
        if event.modifierFlags.contains(.command) {
            guard event.scrollingDeltaY != 0 else { return }
            return zoom(by: event.scrollingDeltaY > 0 ? 1.06 : 1 / 1.06, at: convert(event.locationInWindow, from: nil))
        }
        guard zoom > 1 else { return }
        commitText()
        let unit: CGFloat = event.hasPreciseScrollingDeltas ? 1 : 12
        let rect = imageRect
        moveImage(to: CGPoint(x: rect.minX + event.scrollingDeltaX * unit, y: rect.minY + event.scrollingDeltaY * unit))
    }

    override func layout() {
        super.layout()
        guard !opened, bounds.width > 0, bounds.height > 0 else { return }
        opened = true
        zoom = ShotGeometry.openingZoom(image: ShotStudio.size(image), view: bounds.size, scale: pixelScale)
        if zoom > 1 { moveImage(to: .zero) }
    }

    // MARK: Drawing

    override func resetCursorRects() {
        addCursorRect(bounds, cursor: tool == .select ? .arrow : tool == .text ? .iBeam : .crosshair)
    }

    private func imagePoint(_ event: NSEvent) -> CGPoint {
        let point = convert(event.locationInWindow, from: nil), rect = imageRect
        let factor = CGFloat(image.width) / max(rect.width, 1)
        return CGPoint(x: (point.x - rect.minX) * factor, y: (point.y - rect.minY) * factor)
    }

    /// Image pixels per point on screen, so handles stay the same size at any zoom.
    private var viewScale: CGFloat { CGFloat(image.width) / max(imageRect.width, 1) }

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
        var shown = marks
        if let retyping, shown.indices.contains(retyping) { shown.remove(at: retyping) }
        MarkRenderer.draw(shown + (draft.map { [$0] } ?? []), image: image, scale: pixelScale) { [blur] in blur.blurred($0) }
        if draft == nil, retyping == nil, let selectedMark { drawSelection(selectedMark) }
        context.restoreGState()
    }

    private func drawSelection(_ mark: ShotMark) {
        let unit = viewScale
        if mark.handles.count != 2 {
            let frame = NSBezierPath(rect: mark.outline(scale: pixelScale).insetBy(dx: -3 * unit, dy: -3 * unit))
            frame.lineWidth = unit
            frame.setLineDash([4 * unit, 3 * unit], count: 2, phase: 0)
            NSColor.controlAccentColor.setStroke()
            frame.stroke()
        }
        for point in mark.handles {
            let radius = 5 * unit
            let dot = NSBezierPath(ovalIn: CGRect(x: point.x - radius, y: point.y - radius, width: radius * 2, height: radius * 2))
            NSColor.white.setFill()
            dot.fill()
            dot.lineWidth = 2 * unit
            NSColor.controlAccentColor.setStroke()
            dot.stroke()
        }
    }

    func rendered() -> CGImage? {
        MarkRenderer.render(image, marks: marks, scale: pixelScale) { [blur] in blur.blurred($0) }
    }

    // MARK: Pointer

    override func mouseDown(with event: NSEvent) {
        window?.makeFirstResponder(self)
        let wasTyping = isTyping
        commitText()
        let raw = imagePoint(event)
        let reach = viewScale  // hit areas are sized on screen, not on the image
        if let selected, let mark = selectedMark {
            if let handle = mark.handles.firstIndex(where: { hypot($0.x - raw.x, $0.y - raw.y) <= 9 * reach }) {
                return begin(.resize(selected, mark, handle: handle), at: raw)
            }
            if tool != .select, mark.grabs(raw, scale: pixelScale) {
                if mark.kind == .text, tool == .text || event.clickCount == 2 { return retype(selected) }
                return begin(.move(selected, mark), at: raw)
            }
        }
        let hit = marks.lastIndex { $0.contains(raw, scale: pixelScale) }
        if tool == .select || event.modifierFlags.contains(.option) {
            selected = hit
            changed()
            guard let hit else { return }
            if event.clickCount == 2, marks[hit].kind == .text { return retype(hit) }
            return begin(.move(hit, marks[hit]), at: raw)
        }
        selected = nil
        changed()
        if tool == .text {
            if let hit, marks[hit].kind == .text { return retype(hit) }
            if !wasTyping { placeText(at: raw) }  // a click outside only finishes the text being typed
            return
        }
        let point = endpoint(event)
        begin(.draw, at: point)
        if tool == .pen { draft = ShotMark(kind: .pen, start: point, color: color, size: size) }
    }

    private func begin(_ next: Drag, at point: CGPoint) {
        drag = next
        dragStart = point
    }

    /// Where the drag has reached, snapped to other marks and kept straight or square with Shift.
    private func endpoint(_ event: NSEvent) -> CGPoint {
        var point = imagePoint(event)
        if snapping, !event.modifierFlags.contains(.option), [.arrow, .curve, .rect, .measure, .highlight, .lens].contains(tool) {
            point = ShotGeometry.snapped(point, to: marks, tolerance: 5 * pixelScale)
        }
        if event.modifierFlags.contains(.shift), let start = dragStart, case .draw? = drag, tool != .pen, tool != .pick {
            point = ShotGeometry.constrained(from: start, to: point, line: [.arrow, .curve, .measure].contains(tool))
        }
        return point
    }

    override func mouseDragged(with event: NSEvent) {
        guard let start = dragStart, let drag else { return }
        let raw = imagePoint(event)
        switch drag {
        case .move(let index, let original):
            guard marks.indices.contains(index) else { return }
            marks[index] = original.transformed { CGPoint(x: $0.x + raw.x - start.x, y: $0.y + raw.y - start.y) }
        case .resize(let index, let original, let handle):
            guard marks.indices.contains(index) else { return }
            var point = raw
            if event.modifierFlags.contains(.shift) {
                point = ShotGeometry.constrained(from: original.anchor(for: handle), to: raw, line: original.handles.count == 2)
            }
            marks[index] = original.resized(handle: handle, to: point)
        case .draw:
            let point = endpoint(event)
            switch tool {
            case .pen: draft?.path.append(point)
            case .crop, .erase: draft = ShotMark(kind: .rect, start: start, end: point, color: "#0A84FF")
            case .select, .text, .step, .pick: break
            default: draft = mark(from: start, to: point)
            }
        }
        needsDisplay = true
    }

    private func mark(from start: CGPoint, to end: CGPoint) -> ShotMark? {
        ShotMark.Kind(rawValue: tool.rawValue).map { ShotMark(kind: $0, start: start, end: end, color: color, size: size) }
    }

    override func mouseUp(with event: NSEvent) {
        guard let start = dragStart, let drag else { return }
        let point = endpoint(event)
        let stroke = draft
        dragStart = nil
        self.drag = nil
        draft = nil
        needsDisplay = true
        switch drag {
        case .move(let index, let original), .resize(let index, let original, _):
            guard marks.indices.contains(index), marks[index] != original else { return }
            let moved = marks[index]
            marks[index] = original
            record()
            marks[index] = moved
            changed()
        case .draw:
            finishDrawing(from: start, to: point, stroke: stroke, shift: event.modifierFlags.contains(.shift))
        }
    }

    private func finishDrawing(from start: CGPoint, to point: CGPoint, stroke: ShotMark?, shift: Bool) {
        let click = hypot(point.x - start.x, point.y - start.y) < 4 * viewScale
        switch tool {
        case .pen:
            if var stroke { stroke.path.append(point); add(stroke, selecting: false) }
        case .crop, .erase:
            let bounds = CGRect(x: 0, y: 0, width: image.width, height: image.height)
            var box = ShotGeometry.area(from: start, to: point).integral.intersection(bounds)
            if tool == .crop, click, bounds.contains(point) {
                let (across, down) = spans(at: point)
                box = CGRect(x: across.lowerBound, y: down.lowerBound, width: across.count, height: down.count)
            }
            guard box.width > 1, box.height > 1, let source = rendered() else { return }
            replace(tool == .crop ? source.cropping(to: box) : ShotStudio.erase(source, in: box))
        case .pick:
            pickColor(at: point, comparing: shift)
        case .step:
            add(ShotMark(kind: .step, start: point, color: color, number: ShotGeometry.nextStep(marks), size: size))
        case .measure where click:
            guard CGRect(x: 0, y: 0, width: image.width, height: image.height).contains(point) else { return }
            let (across, down) = spans(at: point)
            let x = point.x.rounded(.down), y = point.y.rounded(.down)
            record()
            marks.append(ShotMark(kind: .measure, start: CGPoint(x: CGFloat(across.lowerBound), y: y),
                                  end: CGPoint(x: CGFloat(across.upperBound + 1), y: y), color: color, size: size))
            marks.append(ShotMark(kind: .measure, start: CGPoint(x: x, y: CGFloat(down.lowerBound)),
                                  end: CGPoint(x: x, y: CGFloat(down.upperBound + 1)), color: color, size: size))
            changed()
        case .select, .text:
            break
        default:
            if !click, let mark = mark(from: start, to: point) { add(mark) }
        }
    }

    /// How far the flat color at a point runs across and down before an edge.
    private func spans(at point: CGPoint) -> (ClosedRange<Int>, ClosedRange<Int>) {
        let x = Int(point.x), y = Int(point.y), data = gray
        return (ShotGeometry.span(Array(data[(y * image.width)..<((y + 1) * image.width)]), at: x),
                ShotGeometry.span((0..<image.height).map { data[$0 * image.width + x] }, at: y))
    }

    private func pickColor(at point: CGPoint, comparing: Bool) {
        let hex = color(at: point)
        guard !hex.isEmpty else { return }
        if comparing, let first = sampleColor {
            let ratio = ShotGeometry.contrast(first, hex)
            onStatus?("\(first) and \(hex) · \(String(format: "%.2f", ratio)):1 · \(ratio >= 4.5 ? "Meets AA for normal text" : "Below AA for normal text")")
            return
        }
        sampleColor = hex
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(hex, forType: .string)
        onStatus?("Copied \(hex)")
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

    private var gray: [UInt8] {
        if let luminance { return luminance }
        let values = Self.grayPixels(image)
        luminance = values
        return values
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

    /// Types over the shot itself, in the size and color the text will have.
    private func placeText(at point: CGPoint, text: String = "", size: CGFloat? = nil, color: String? = nil) {
        textAt = point
        let rect = imageRect, factor = rect.width / CGFloat(image.width)
        let field = NSTextField(string: text)
        field.font = .systemFont(ofSize: 20 * (size ?? self.size) * pixelScale * factor, weight: .bold)
        field.textColor = MarkRenderer.color(color ?? self.color)
        field.placeholderString = "Type, then Return"
        field.isBordered = false
        field.drawsBackground = false
        field.focusRingType = .none
        field.cell?.isScrollable = true
        field.delegate = self
        let x = rect.minX + point.x * factor, y = rect.minY + point.y * factor
        field.frame = CGRect(x: x - 2, y: y, width: max(260, bounds.maxX - x), height: field.intrinsicContentSize.height + 4)
        addSubview(field)
        window?.makeFirstResponder(field)
        textField = field
    }

    private func retype(_ index: Int) {
        let mark = marks[index]
        retyping = index
        selected = nil
        placeText(at: mark.start, text: mark.text, size: mark.size, color: mark.color)
        changed()
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
        if selector == #selector(NSResponder.insertNewline(_:)) { commitText(); return true }
        if selector == #selector(NSResponder.cancelOperation(_:)) { cancelText(); return true }
        return false
    }

    func commitText() {
        guard let field = textField else { return }
        let text = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let index = retyping
        cancelText()
        if let index, marks.indices.contains(index) {
            guard text != marks[index].text else { return }
            record()
            if text.isEmpty { marks.remove(at: index) } else { marks[index].text = text }
            selected = text.isEmpty ? nil : index
            changed()
        } else if !text.isEmpty {
            add(ShotMark(kind: .text, start: textAt, color: color, text: text, size: size))
        }
    }

    func cancelText() {
        textField?.removeFromSuperview()
        textField = nil
        retyping = nil
        needsDisplay = true
        window?.makeFirstResponder(self)
    }
}
