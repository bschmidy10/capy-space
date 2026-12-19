import AppKit
import CapyCore

/// The tool list the menu-bar hub shows: Settings › Toolbox's switched-on tools (GET /api/toolbox) plus Capy's own
/// features, in `MenuBarHub` order. The last list the service gave is kept in UserDefaults, so the grid is complete
/// the moment the popover opens and is only corrected (rarely) when the service answers.
@MainActor
final class HubToolList {
    private static let cacheKey = "MenuBarHubTools"
    private let client: HubClient
    private var rows: [[String: Any]]
    private var loading = false

    /// Capy's own tiles, from the app's current shortcuts (AppDelegate).
    var coreTiles: () -> [HubTile] = { MenuBarHub.coreTiles(clickToDo: nil, captions: nil) }
    /// The list changed after a refresh.
    var onChange: (() -> Void)?

    init(client: HubClient) {
        self.client = client
        rows = MenuBarHub.decodeCache(UserDefaults.standard.data(forKey: Self.cacheKey)) ?? MenuBarHub.knownTools
    }

    /// The grid's tiles.
    var tiles: [HubTile] { MenuBarHub.tiles(tools: rows, core: coreTiles()) }
    /// Every tile, the rarely used ones too, for the menu's Tools list.
    var menuTiles: [HubTile] { MenuBarHub.tiles(tools: rows, core: coreTiles(), includeMenuOnly: true) }

    /// Ask the service for the current list (when the popover or the menu opens). A failed request keeps the old one.
    func refresh() {
        guard !loading else { return }
        loading = true
        client.call("/api/toolbox") { [weak self] reply in
            guard let self else { return }
            self.loading = false
            guard let fresh = MenuBarHub.toolRows(reply) else { return }
            let before = MenuBarHub.toolTiles(self.rows)
            self.rows = fresh
            if let data = MenuBarHub.encodeCache(fresh) { UserDefaults.standard.set(data, forKey: Self.cacheKey) }
            if MenuBarHub.toolTiles(fresh) != before { self.onChange?() }
        }
    }
}

/// What the hub's custom controls share: a press and hover state, a rounded focus ring for Full Keyboard Access, and
/// one look per Increase Contrast. Subviews are decoration, so a click anywhere on the control is the control's.
class HubControl: NSButton {
    private var hovering = false
    private var tracking: NSTrackingArea?
    /// The corner radius of the part that shows focus and press (the icon well on a tile, the whole row elsewhere).
    var focusRadius: CGFloat = 10

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        isBordered = false
        title = ""
        imagePosition = .noImage
        focusRingType = .exterior
        translatesAutoresizingMaskIntoConstraints = false
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    /// Draw nothing of NSButton's own; subclasses lay out their own subviews.
    override func draw(_ dirtyRect: NSRect) {}

    override func hitTest(_ point: NSPoint) -> NSView? {
        isHidden || !frame.contains(point) ? nil : self
    }

    override var isHighlighted: Bool { didSet { if isHighlighted != oldValue { refreshLook() } } }
    override var isEnabled: Bool { didSet { refreshLook() } }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let tracking { removeTrackingArea(tracking) }
        let area = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                  owner: self, userInfo: nil)
        addTrackingArea(area)
        tracking = area
    }

    override func mouseEntered(with event: NSEvent) { hovering = true; refreshLook() }
    override func mouseExited(with event: NSEvent) { hovering = false; refreshLook() }
    override func viewDidChangeEffectiveAppearance() { super.viewDidChangeEffectiveAppearance(); refreshLook() }
    override func viewDidMoveToWindow() { super.viewDidMoveToWindow(); hovering = false; refreshLook() }

    var focusRect: NSRect { bounds }
    override var focusRingMaskBounds: NSRect { focusRect }
    override func drawFocusRingMask() {
        NSBezierPath(roundedRect: focusRect, xRadius: focusRadius, yRadius: focusRadius).fill()
    }

    /// 0 at rest, 1 hovered, 2 pressed: how strongly to fill.
    var interaction: Int { isHighlighted ? 2 : hovering ? 1 : 0 }
    static var increasedContrast: Bool { NSWorkspace.shared.accessibilityDisplayShouldIncreaseContrast }

    /// Neutral fill for the given interaction, a little stronger with Increase Contrast.
    func neutralFill() -> NSColor {
        let base: [CGFloat] = Self.increasedContrast ? [0.16, 0.22, 0.30] : [0.10, 0.15, 0.22]
        return NSColor.labelColor.withAlphaComponent(base[interaction])
    }

    /// Resolve dynamic colors for this view's appearance, then apply them to layers.
    func withAppearance(_ body: () -> Void) { effectiveAppearance.performAsCurrentDrawingAppearance(body) }

    func refreshLook() {}
}

/// One tile in the hub's tool grid, like Control Center's: a round icon well over the tool's name (on up to two
/// lines, so every tool keeps its one canonical name). The well fills with the accent while the tool is on (red for
/// live meeting notes). The tooltip gives the name, shortcut and summary.
final class HubTileButton: HubControl {
    static let size = NSSize(width: 74, height: 74)
    private static let well: CGFloat = 38
    let tile: HubTile
    private let wellView = NSView()
    private let glyph = NSImageView()
    private let label = NSTextField(labelWithString: "")
    /// Whether the tool can be switched on and off from its tile (VoiceOver reads it as a toggle with a value).
    var isToggle = false { didSet { refreshAccessibility() } }
    var isActive = false { didSet { if isActive != oldValue { refreshLook(); refreshAccessibility() } } }
    var activeColor: NSColor = .controlAccentColor { didSet { refreshLook() } }

    init(tile: HubTile, target: AnyObject?, action: Selector) {
        self.tile = tile
        super.init(frame: NSRect(origin: .zero, size: Self.size))
        self.target = target
        self.action = action
        focusRadius = Self.well / 2
        wellView.wantsLayer = true
        wellView.layer?.cornerRadius = Self.well / 2
        glyph.image = (NSImage(systemSymbolName: tile.symbol, accessibilityDescription: nil)
                       ?? NSImage(systemSymbolName: MenuBarHub.fallbackSymbol, accessibilityDescription: nil))
        glyph.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 15, weight: .medium)
        label.stringValue = tile.title
        label.font = .systemFont(ofSize: CapyDesign.TextSize.caption)
        label.alignment = .center
        label.cell?.wraps = true
        label.cell?.truncatesLastVisibleLine = true
        label.lineBreakMode = .byWordWrapping
        label.maximumNumberOfLines = 2
        label.preferredMaxLayoutWidth = Self.size.width
        for view in [wellView, glyph, label] {
            view.translatesAutoresizingMaskIntoConstraints = false
            view.setAccessibilityElement(false)
            addSubview(view)
        }
        NSLayoutConstraint.activate([
            widthAnchor.constraint(equalToConstant: Self.size.width),
            heightAnchor.constraint(equalToConstant: Self.size.height),
            wellView.topAnchor.constraint(equalTo: topAnchor, constant: 2),
            wellView.centerXAnchor.constraint(equalTo: centerXAnchor),
            wellView.widthAnchor.constraint(equalToConstant: Self.well),
            wellView.heightAnchor.constraint(equalToConstant: Self.well),
            glyph.centerXAnchor.constraint(equalTo: wellView.centerXAnchor),
            glyph.centerYAnchor.constraint(equalTo: wellView.centerYAnchor),
            label.topAnchor.constraint(equalTo: wellView.bottomAnchor, constant: 4),
            label.leadingAnchor.constraint(equalTo: leadingAnchor),
            label.trailingAnchor.constraint(equalTo: trailingAnchor),
            label.bottomAnchor.constraint(lessThanOrEqualTo: bottomAnchor),
        ])
        toolTip = tile.tooltip
        refreshAccessibility()
        refreshLook()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override var focusRect: NSRect { wellView.frame }

    /// The name under the icon, e.g. "Notes · live" while meeting notes are being taken; nil goes back to the name.
    /// VoiceOver hears it after the name ("Keep awake, Until 3:42").
    func setCaption(_ caption: String?) {
        let text = caption ?? tile.title
        if label.stringValue != text { label.stringValue = text }
        self.caption = caption
        refreshAccessibility()
    }

    private var caption: String?

    private func refreshAccessibility() {
        setAccessibilityLabel(caption.map { "\(tile.name), \($0)" } ?? tile.name)
        // A tool that turns on and off reads as a switch, with its state as the value.
        setAccessibilityRole(isToggle ? .checkBox : .button)
        setAccessibilitySubrole(isToggle ? .toggle : nil)
        var help = tile.summary
        if !tile.shortcut.isEmpty { help += " Shortcut: \(tile.shortcut)." }
        setAccessibilityHelp(help)
        if isToggle {
            setAccessibilityValue(NSNumber(value: isActive ? 1 : 0))
        } else {
            setAccessibilityValue(isActive ? "On" : nil)
        }
    }

    override func refreshLook() {
        withAppearance {
            if isActive {
                let fill = isHighlighted ? activeColor.blended(withFraction: 0.2, of: .black) ?? activeColor : activeColor
                wellView.layer?.backgroundColor = fill.cgColor
                wellView.layer?.borderWidth = 0
            } else {
                wellView.layer?.backgroundColor = neutralFill().cgColor
                wellView.layer?.borderWidth = Self.increasedContrast ? 1 : 0
                wellView.layer?.borderColor = NSColor.separatorColor.cgColor
            }
        }
        // White on any accent: the system keeps its accents dark enough for a white glyph, as Control Center does.
        glyph.contentTintColor = isActive ? .white : .labelColor
        label.textColor = isEnabled ? .labelColor : .tertiaryLabelColor
    }
}

/// A shortcut drawn as a small keycap ("⌃⌥Space"), quiet enough to sit beside a label. The text is centered in
/// the cap both ways (a bare label would sit at the top of it).
final class HubKeycap: NSView {
    private let label = NSTextField(labelWithString: "")

    init() {
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = CapyDesign.Radius.badge
        layer?.cornerCurve = .continuous
        layer?.borderWidth = 1
        label.font = .systemFont(ofSize: CapyDesign.TextSize.caption, weight: .medium)
        label.textColor = hubQuietText
        label.translatesAutoresizingMaskIntoConstraints = false
        addSubview(label)
        translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: 20),
            label.centerYAnchor.constraint(equalTo: centerYAnchor),
            label.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 6),
            label.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -6),
        ])
        setAccessibilityElement(false)
        isHidden = true
        refreshLook()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    var stringValue: String {
        get { label.stringValue }
        set { label.stringValue = newValue; isHidden = newValue.isEmpty }
    }

    override func viewDidChangeEffectiveAppearance() { super.viewDidChangeEffectiveAppearance(); refreshLook() }

    private func refreshLook() {
        effectiveAppearance.performAsCurrentDrawingAppearance {
            layer?.backgroundColor = NSColor.labelColor.withAlphaComponent(0.06).cgColor
            layer?.borderColor = NSColor.separatorColor.cgColor
        }
    }
}

/// A full-width row: an icon, a title and, on the right, a keycap or a short note. The Ask Capy row is drawn like a
/// search field (it opens the launcher); activity rows (live meeting notes, an image job) are plain rows.
final class HubRowButton: HubControl {
    enum Style { case field, plain }
    private let style: Style
    private let icon = NSImageView()
    private let label = NSTextField(labelWithString: "")
    private let keycap = HubKeycap()
    private let note = NSTextField(labelWithString: "")

    init(title: String, symbol: String, style: Style = .field, target: AnyObject?, action: Selector) {
        self.style = style
        super.init(frame: .zero)
        self.target = target
        self.action = action
        wantsLayer = true
        layer?.cornerRadius = style == .field ? CapyDesign.Radius.field : CapyDesign.Radius.control
        layer?.cornerCurve = .continuous
        focusRadius = layer?.cornerRadius ?? CapyDesign.Radius.field
        icon.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
        icon.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 13, weight: .medium)
        label.stringValue = title
        label.font = .systemFont(ofSize: CapyDesign.TextSize.label)
        label.lineBreakMode = .byTruncatingTail
        label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        note.font = .systemFont(ofSize: CapyDesign.TextSize.caption)
        note.textColor = hubQuietText
        for view in [icon, label, keycap, note] {
            view.translatesAutoresizingMaskIntoConstraints = false
            view.setAccessibilityElement(false)
            addSubview(view)
        }
        keycap.isHidden = true
        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: style == .field ? 36 : 30),
            icon.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            icon.centerYAnchor.constraint(equalTo: centerYAnchor),
            icon.widthAnchor.constraint(equalToConstant: 18),
            label.leadingAnchor.constraint(equalTo: icon.trailingAnchor, constant: 8),
            label.centerYAnchor.constraint(equalTo: centerYAnchor),
            keycap.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -9),
            keycap.centerYAnchor.constraint(equalTo: centerYAnchor),
            note.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -10),
            note.centerYAnchor.constraint(equalTo: centerYAnchor),
            label.trailingAnchor.constraint(lessThanOrEqualTo: keycap.leadingAnchor, constant: -8),
            label.trailingAnchor.constraint(lessThanOrEqualTo: note.leadingAnchor, constant: -8),
        ])
        setAccessibilityLabel(title)
        refreshLook()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    var text: String {
        get { label.stringValue }
        set { label.stringValue = newValue; setAccessibilityLabel(newValue) }
    }

    /// The shortcut shown as a keycap on the right ("" hides it).
    var shortcut: String {
        get { keycap.stringValue }
        set { keycap.stringValue = newValue; note.isHidden = !newValue.isEmpty || note.stringValue.isEmpty }
    }

    /// A short note on the right instead of a keycap ("Open").
    var trailingNote: String {
        get { note.stringValue }
        set { note.stringValue = newValue; note.isHidden = newValue.isEmpty }
    }

    var iconTint: NSColor? { didSet { refreshLook() } }

    override func refreshLook() {
        withAppearance {
            switch style {
            case .field:
                let alpha: [CGFloat] = Self.increasedContrast ? [0.09, 0.13, 0.19] : [0.05, 0.08, 0.13]
                layer?.backgroundColor = NSColor.labelColor.withAlphaComponent(alpha[interaction]).cgColor
                layer?.borderWidth = 1
                layer?.borderColor = NSColor.separatorColor.cgColor
            case .plain:
                layer?.backgroundColor = interaction == 0 && !Self.increasedContrast ? NSColor.clear.cgColor : neutralFill().cgColor
                layer?.borderWidth = 0
            }
        }
        icon.contentTintColor = iconTint ?? (style == .field ? .controlAccentColor : .secondaryLabelColor)
        label.textColor = style == .field ? hubText(0.62) : .labelColor
    }
}

/// The hub's one field, at the top: type to search the clipboard history below it, ↓ to choose a clip, or Return to
/// hand the text to Quick Ask (the launcher: apps, files, math, any tool, or a question). Drawn like a search field,
/// with Quick Ask's shortcut as a keycap. The keyboard is here the moment the popover opens.
final class HubAskField: NSView {
    let textField = NSTextField()
    private let icon = NSImageView()
    private let keycap = HubKeycap()

    init() {
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = CapyDesign.Radius.field
        layer?.cornerCurve = .continuous
        layer?.borderWidth = 1
        translatesAutoresizingMaskIntoConstraints = false
        icon.image = NSImage(systemSymbolName: "sparkles", accessibilityDescription: nil)
        icon.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 13, weight: .medium)
        icon.contentTintColor = .controlAccentColor
        icon.setAccessibilityElement(false)
        textField.isBordered = false
        textField.drawsBackground = false
        textField.focusRingType = .none
        textField.font = .systemFont(ofSize: CapyDesign.TextSize.label)
        textField.placeholderString = "Quick Ask or search clipboard…"
        textField.cell?.isScrollable = true
        textField.cell?.wraps = false
        textField.usesSingleLineMode = true
        textField.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        textField.setAccessibilityLabel("Quick Ask or search clipboard")
        textField.setAccessibilityHelp("Type to search your clipboard history below. Press Return to ask Quick Ask, "
                                       + "or Down Arrow to choose a clip.")
        for view in [icon, textField, keycap] {
            view.translatesAutoresizingMaskIntoConstraints = false
            addSubview(view)
        }
        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: 36),
            icon.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            icon.centerYAnchor.constraint(equalTo: centerYAnchor),
            icon.widthAnchor.constraint(equalToConstant: 18),
            textField.leadingAnchor.constraint(equalTo: icon.trailingAnchor, constant: 8),
            textField.centerYAnchor.constraint(equalTo: centerYAnchor),
            textField.trailingAnchor.constraint(lessThanOrEqualTo: keycap.leadingAnchor, constant: -8),
            textField.trailingAnchor.constraint(lessThanOrEqualTo: trailingAnchor, constant: -10),
            keycap.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -9),
            keycap.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
        let fill = textField.trailingAnchor.constraint(equalTo: keycap.leadingAnchor, constant: -8)
        fill.priority = .defaultLow
        fill.isActive = true
        refreshLook()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    /// Quick Ask's shortcut, shown as a keycap on the right ("" hides it).
    var shortcut: String {
        get { keycap.stringValue }
        set { keycap.stringValue = newValue }
    }

    /// A click anywhere on the field puts the caret in it.
    override func mouseDown(with event: NSEvent) { window?.makeFirstResponder(textField) }

    override func viewDidChangeEffectiveAppearance() { super.viewDidChangeEffectiveAppearance(); refreshLook() }

    private func refreshLook() {
        effectiveAppearance.performAsCurrentDrawingAppearance {
            let strong = NSWorkspace.shared.accessibilityDisplayShouldIncreaseContrast
            layer?.backgroundColor = NSColor.labelColor.withAlphaComponent(strong ? 0.09 : 0.05).cgColor
            layer?.borderColor = (strong ? NSColor.labelColor.withAlphaComponent(0.5) : NSColor.separatorColor).cgColor
        }
    }
}

/// The one banner at the top of the hub, shown only when something is wrong (the service is down or starting,
/// Screen Recording access is missing, history is paused, the shortcut is taken), with the button that fixes it.
/// Orange for a problem, grey for a state; never red, which means recording.
final class HubBanner: NSView {
    private let icon = NSImageView()
    private let title = NSTextField(wrappingLabelWithString: "")
    private let detail = NSTextField(wrappingLabelWithString: "")
    private let button = NSButton(title: "", target: nil, action: nil)
    private(set) var banner: MenuBarBanner?
    /// The button was pressed.
    var onFix: ((MenuBarBanner.Fix) -> Void)?

    init() {
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = CapyDesign.Radius.field
        layer?.cornerCurve = .continuous
        translatesAutoresizingMaskIntoConstraints = false
        icon.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 13, weight: .semibold)
        icon.setAccessibilityElement(false)
        title.font = .systemFont(ofSize: CapyDesign.TextSize.footnote, weight: .semibold)
        detail.font = .systemFont(ofSize: CapyDesign.TextSize.caption)
        detail.textColor = hubQuietText
        for label in [title, detail] {
            label.preferredMaxLayoutWidth = 200
            label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        }
        button.target = self
        button.action = #selector(fix)
        button.bezelStyle = .rounded
        button.controlSize = .small
        button.setContentHuggingPriority(.required, for: .horizontal)
        button.setContentCompressionResistancePriority(.required, for: .horizontal)
        let text = NSStackView(views: [title, detail])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = CapyDesign.Space.xxs
        let row = NSStackView(views: [icon, text, NSView(), button])
        row.alignment = .centerY
        row.spacing = CapyDesign.Space.md
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            row.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -8),
            row.topAnchor.constraint(equalTo: topAnchor, constant: 8),
            row.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -8),
            icon.widthAnchor.constraint(equalToConstant: 18),
        ])
        setAccessibilityElement(true)
        setAccessibilityRole(.group)
        isHidden = true
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    /// Shows `banner`, or hides the view for nil. VoiceOver hears a new banner once.
    func show(_ banner: MenuBarBanner?, buttonStyle: (NSButton) -> Void = { _ in }) {
        let changed = banner != self.banner
        self.banner = banner
        isHidden = banner == nil
        guard let banner else { return }
        title.stringValue = banner.title
        detail.stringValue = banner.detail
        detail.isHidden = banner.detail.isEmpty
        button.title = banner.fix.title ?? ""
        button.isHidden = banner.fix.title == nil
        buttonStyle(button)
        let warning = banner.tone == .warning
        icon.image = NSImage(systemSymbolName: warning ? "exclamationmark.triangle.fill" : "info.circle",
                             accessibilityDescription: nil)
        icon.contentTintColor = warning ? .systemOrange : .secondaryLabelColor
        setAccessibilityLabel(banner.detail.isEmpty ? banner.title : banner.title + ". " + banner.detail)
        refreshLook()
        if changed {
            NSAccessibility.post(element: self, notification: .announcementRequested,
                                 userInfo: [.announcement: banner.title, .priority: NSAccessibilityPriorityLevel.medium.rawValue])
        }
    }

    override func viewDidChangeEffectiveAppearance() { super.viewDidChangeEffectiveAppearance(); refreshLook() }

    private func refreshLook() {
        effectiveAppearance.performAsCurrentDrawingAppearance {
            let tint: NSColor = banner?.tone == .warning ? .systemOrange : .labelColor
            layer?.backgroundColor = tint.withAlphaComponent(banner?.tone == .warning ? 0.14 : 0.06).cgColor
        }
    }

    @objc private func fix() { if let banner { onFix?(banner.fix) } }
}

/// A small borderless icon button for the popover's header (Settings, More).
@MainActor
func hubIconButton(_ symbol: String, label: String, target: AnyObject?, action: Selector) -> NSButton {
    let button = NSButton(image: NSImage(systemSymbolName: symbol, accessibilityDescription: label) ?? NSImage(),
                          target: target, action: action)
    button.isBordered = false
    button.contentTintColor = .secondaryLabelColor
    button.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 14, weight: .regular)
    button.toolTip = label
    button.setAccessibilityLabel(label)
    button.translatesAutoresizingMaskIntoConstraints = false
    NSLayoutConstraint.activate([
        button.widthAnchor.constraint(equalToConstant: 26),
        button.heightAnchor.constraint(equalToConstant: 26),
    ])
    return button
}

/// A small text-only link button ("Customize…").
@MainActor
func hubLinkButton(_ title: String, target: AnyObject?, action: Selector) -> NSButton {
    let button = NSButton(title: title, target: target, action: action)
    button.isBordered = false
    button.font = .systemFont(ofSize: CapyDesign.TextSize.caption, weight: .medium)
    button.contentTintColor = .controlAccentColor
    return button
}

/// A section heading ("Tools", "Clipboard"): small, semibold and secondary, the way System Settings groups rows.
@MainActor
func hubSectionLabel(_ text: String) -> NSTextField {
    let label = NSTextField(labelWithString: text)
    label.font = .systemFont(ofSize: CapyDesign.TextSize.caption, weight: .semibold)
    // Stronger than secondaryLabelColor, which is too faint on glass over a dark desktop.
    label.textColor = hubText(0.72)
    label.setAccessibilityRole(.staticText)
    return label
}

/// "Capy Space" in the rounded face Capy uses for its own name (DESIGN.md: Materials, color, and type).
@MainActor
func hubBrandLabel() -> NSTextField {
    let label = NSTextField(labelWithString: "Capy Space")
    let base = NSFont.systemFont(ofSize: CapyDesign.TextSize.body, weight: .semibold)
    label.font = base.fontDescriptor.withDesign(.rounded).flatMap { NSFont(descriptor: $0, size: CapyDesign.TextSize.body) } ?? base
    return label
}

/// The hub's secondary text (subtitles, notes, keycaps): quieter than the label color, but well above
/// secondaryLabelColor (50–55 % alpha), which is too faint on glass over a bright or busy desktop.
var hubQuietText: NSColor { hubText(0.78) }

/// Text a little quieter than the label color but stronger than secondaryLabelColor, which is too faint on glass.
/// A dynamic color: `labelColor.withAlphaComponent` resolves once, so it kept the old mode's color after a switch
/// between Light and Dark.
func hubText(_ alpha: CGFloat) -> NSColor {
    NSColor(name: nil) { appearance in
        let dark = appearance.bestMatch(from: [.aqua, .darkAqua, .accessibilityHighContrastAqua,
                                               .accessibilityHighContrastDarkAqua]).map {
            $0 == .darkAqua || $0 == .accessibilityHighContrastDarkAqua
        } ?? false
        let high = appearance.bestMatch(from: [.accessibilityHighContrastAqua, .accessibilityHighContrastDarkAqua]) != nil
        return NSColor(white: dark ? 1 : 0, alpha: high ? min(1, alpha + 0.2) : alpha)
    }
}
