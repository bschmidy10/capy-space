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

    var tiles: [HubTile] { MenuBarHub.tiles(tools: rows, core: coreTiles()) }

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

/// A borderless button that shows a soft background on hover and a tinted one while its tool is on, like the
/// buttons in Control Center. It never takes keyboard focus, so typing in the popover stays in the clipboard search.
class HubHoverButton: NSButton {
    var isActive = false { didSet { if isActive != oldValue { refreshLook() } } }
    var activeColor: NSColor = .controlAccentColor { didSet { refreshLook() } }
    private var hovering = false
    private var tracking: NSTrackingArea?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        isBordered = false
        refusesFirstResponder = true
        wantsLayer = true
        layer?.cornerRadius = 9
        layer?.cornerCurve = .continuous
        translatesAutoresizingMaskIntoConstraints = false
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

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

    func refreshLook() {
        let fill: NSColor
        if isActive {
            fill = activeColor.withAlphaComponent(hovering ? 0.30 : 0.22)
        } else {
            fill = NSColor.labelColor.withAlphaComponent(hovering ? 0.10 : 0.045)
        }
        effectiveAppearance.performAsCurrentDrawingAppearance {
            self.layer?.backgroundColor = fill.cgColor
        }
        contentTintColor = isActive ? activeColor : .labelColor
    }
}

/// One tile in the hub's tool grid: an icon over a short name. The tooltip gives the full name, shortcut and summary.
final class HubTileButton: HubHoverButton {
    static let size = NSSize(width: 74, height: 56)
    let tile: HubTile

    init(tile: HubTile, target: AnyObject?, action: Selector) {
        self.tile = tile
        super.init(frame: NSRect(origin: .zero, size: Self.size))
        self.target = target
        self.action = action
        let config = NSImage.SymbolConfiguration(pointSize: 17, weight: .regular)
        image = (NSImage(systemSymbolName: tile.symbol, accessibilityDescription: nil)
                 ?? NSImage(systemSymbolName: MenuBarHub.fallbackSymbol, accessibilityDescription: nil))?
            .withSymbolConfiguration(config)
        imagePosition = .imageAbove
        imageScaling = .scaleNone
        title = tile.title
        font = .systemFont(ofSize: 10)
        (cell as? NSButtonCell)?.lineBreakMode = .byTruncatingTail
        toolTip = tile.tooltip
        setAccessibilityLabel(tile.name)
        setAccessibilityHelp(tile.shortcut.isEmpty ? tile.summary : "\(tile.summary) Shortcut: \(tile.shortcut).")
        NSLayoutConstraint.activate([
            widthAnchor.constraint(equalToConstant: Self.size.width),
            heightAnchor.constraint(equalToConstant: Self.size.height),
        ])
        refreshLook()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    /// The name under the icon, e.g. "Notes · live" while meeting notes are being taken; nil goes back to the name.
    func setCaption(_ caption: String?) {
        let text = caption ?? tile.title
        if title != text { title = text }
    }
}

/// A full-width row: an icon, a title and, on the right, a quieter shortcut (the hub's Ask Capy row).
final class HubRowButton: HubHoverButton {
    private let shortcutLabel = NSTextField(labelWithString: "")

    init(title: String, symbol: String, target: AnyObject?, action: Selector) {
        super.init(frame: .zero)
        self.target = target
        self.action = action
        self.title = title
        font = .systemFont(ofSize: 13)
        alignment = .left
        image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?
            .withSymbolConfiguration(NSImage.SymbolConfiguration(pointSize: 14, weight: .medium))
        imagePosition = .imageLeading
        imageHugsTitle = true
        shortcutLabel.font = .systemFont(ofSize: 12)
        shortcutLabel.textColor = .tertiaryLabelColor
        shortcutLabel.translatesAutoresizingMaskIntoConstraints = false
        addSubview(shortcutLabel)
        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: 34),
            shortcutLabel.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -12),
            shortcutLabel.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
        refreshLook()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    var shortcut: String {
        get { shortcutLabel.stringValue }
        set { shortcutLabel.stringValue = newValue }
    }

    override func draw(_ dirtyRect: NSRect) {
        // Inset the icon and title from the rounded edge, the way a search field's text is.
        guard let cell = cell as? NSButtonCell else { return super.draw(dirtyRect) }
        cell.drawInterior(withFrame: bounds.insetBy(dx: 10, dy: 0), in: self)
    }
}

/// A small borderless icon button for the popover's header (Settings, More).
@MainActor
func hubIconButton(_ symbol: String, label: String, target: AnyObject?, action: Selector) -> NSButton {
    let button = NSButton(image: NSImage(systemSymbolName: symbol, accessibilityDescription: label) ?? NSImage(),
                          target: target, action: action)
    button.isBordered = false
    button.refusesFirstResponder = true
    button.contentTintColor = .secondaryLabelColor
    button.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 14, weight: .regular)
    button.toolTip = label
    button.setAccessibilityLabel(label)
    button.translatesAutoresizingMaskIntoConstraints = false
    NSLayoutConstraint.activate([
        button.widthAnchor.constraint(equalToConstant: 24),
        button.heightAnchor.constraint(equalToConstant: 24),
    ])
    return button
}

/// A small text-only link button ("Customize").
@MainActor
func hubLinkButton(_ title: String, target: AnyObject?, action: Selector) -> NSButton {
    let button = NSButton(title: title, target: target, action: action)
    button.isBordered = false
    button.refusesFirstResponder = true
    button.font = .systemFont(ofSize: 11)
    button.contentTintColor = .linkColor
    return button
}

/// A small, quiet section heading ("Tools", "Clipboard").
@MainActor
func hubSectionLabel(_ text: String) -> NSTextField {
    let label = NSTextField(labelWithString: text)
    label.font = .systemFont(ofSize: 11, weight: .semibold)
    label.textColor = .secondaryLabelColor
    return label
}
