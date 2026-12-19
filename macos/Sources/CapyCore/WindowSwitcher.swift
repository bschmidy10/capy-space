import CoreGraphics
import Foundation

/// The window switcher (AltTab-style): hold ⌥ and press Tab to see every window as a preview, keep pressing Tab to
/// move along, and let go of ⌥ to bring the chosen window forward. This file is the part that doesn't touch the
/// screen, so it is unit-tested: which windows are listed and in what order, where the selection goes, how the
/// previews are laid out, and which keys do what. The app side is macos/Sources/CapySpace/WindowSwitcher.swift.

/// One window as the switcher lists it.
public struct SwitcherWindow: Equatable, Sendable {
    /// The window server's id (CGWindowID), which stays the same while the window is open.
    public var id: UInt32
    public var pid: Int32
    public var appName: String
    public var title: String
    /// Accessibility coordinates (top-left origin of the main display).
    public var frame: CGRect
    /// Window server layer: 0 for ordinary app windows; menus, panels and the Dock sit higher.
    public var layer: Int
    public var alpha: Double
    public var isMinimized: Bool
    /// The app is hidden (⌘H), so the window isn't on screen.
    public var isHidden: Bool

    public init(id: UInt32, pid: Int32, appName: String, title: String = "", frame: CGRect, layer: Int = 0,
                alpha: Double = 1, isMinimized: Bool = false, isHidden: Bool = false) {
        self.id = id
        self.pid = pid
        self.appName = appName
        self.title = title
        self.frame = frame
        self.layer = layer
        self.alpha = alpha
        self.isMinimized = isMinimized
        self.isHidden = isHidden
    }

    /// What the tile and VoiceOver say: "Safari, Apple" or just "Finder" for an untitled window.
    public var label: String {
        let title = self.title.trimmingCharacters(in: .whitespacesAndNewlines)
        var text = title.isEmpty || title == appName ? appName : "\(appName), \(title)"
        if isMinimized { text += " (minimized)" } else if isHidden { text += " (hidden)" }
        return text
    }
}

/// Which windows a press shows.
public enum SwitcherScope: Equatable, Sendable {
    /// Every app's windows (⌥Tab).
    case all
    /// Only this app's windows (⌥`, like ⌘` but with previews).
    case app(Int32)
}

public enum SwitcherList {
    /// Smaller than this is a palette, a tooltip or a helper window, not something to switch to.
    public static let minimumSize = CGSize(width: 60, height: 40)

    /// The windows to show, most recently used first.
    ///
    /// `onScreen` comes from the window server front to back, which is the order they were last used on this
    /// Space. `offScreen` (minimized windows and hidden apps' windows, read through Accessibility) follow, because
    /// they were put away. Capy's own windows, other layers, invisible and tiny windows are left out, and a window
    /// that appears in both lists is shown once.
    public static func build(onScreen: [SwitcherWindow], offScreen: [SwitcherWindow] = [], ownPID: Int32,
                             scope: SwitcherScope = .all, includeOffScreen: Bool = true) -> [SwitcherWindow] {
        var seen = Set<UInt32>()
        var result: [SwitcherWindow] = []
        for window in onScreen + (includeOffScreen ? offScreen : []) {
            guard window.pid != ownPID, window.layer == 0, window.alpha > 0,
                  window.frame.width >= minimumSize.width, window.frame.height >= minimumSize.height,
                  !window.appName.isEmpty else { continue }
            if case .app(let pid) = scope, window.pid != pid { continue }
            guard seen.insert(window.id).inserted else { continue }
            result.append(window)
        }
        return result
    }

    /// Adds titles Accessibility found to windows the window server listed without one (it only shares titles
    /// with apps that may record the screen).
    public static func fillTitles(_ windows: [SwitcherWindow], from titles: [UInt32: String]) -> [SwitcherWindow] {
        windows.map { window in
            guard window.title.isEmpty, let title = titles[window.id], !title.isEmpty else { return window }
            var copy = window
            copy.title = title
            return copy
        }
    }
}

/// Where the highlight is. Wraps at both ends; moving up and down follows the grid's columns.
public struct SwitcherSelection: Equatable, Sendable {
    public private(set) var index: Int
    public private(set) var count: Int

    /// The first press selects the window you used before this one, as ⌘Tab does with apps; ⌥⇧Tab starts at the
    /// last window instead.
    public init(count: Int, backwards: Bool = false) {
        self.count = max(count, 0)
        if count <= 1 { index = 0 } else { index = backwards ? count - 1 : 1 }
    }

    public mutating func next() { step(1) }
    public mutating func previous() { step(-1) }

    /// Up and down move a whole row, and stay on the same column when the row below is shorter (wrapping to the
    /// first or last row).
    public mutating func down(columns: Int) { vertical(1, columns: columns) }
    public mutating func up(columns: Int) { vertical(-1, columns: columns) }

    public mutating func select(_ newIndex: Int) {
        guard newIndex >= 0, newIndex < count else { return }
        index = newIndex
    }

    /// The list changed (a window closed, or minimized windows arrived): keep the same window selected if it's
    /// still there, otherwise the one now in its place.
    public mutating func update(count newCount: Int, keeping position: Int?) {
        count = max(newCount, 0)
        if let position, position >= 0, position < count { index = position } else { index = min(index, max(count - 1, 0)) }
    }

    private mutating func step(_ delta: Int) {
        guard count > 0 else { return }
        index = ((index + delta) % count + count) % count
    }

    private mutating func vertical(_ delta: Int, columns: Int) {
        guard count > 0, columns > 0 else { return }
        let rows = (count + columns - 1) / columns
        guard rows > 1 else { return }
        let column = index % columns
        var row = index / columns
        repeat {
            row = ((row + delta) % rows + rows) % rows
        } while row * columns + column >= count && row != index / columns
        index = min(row * columns + column, count - 1)
    }
}

/// How the previews sit in the panel: equal tiles in rows, as large as fits.
public struct SwitcherGrid: Equatable, Sendable {
    public var columns: Int
    public var rows: Int
    /// One tile: the preview plus its title row.
    public var tile: CGSize
    /// The whole panel, padding included.
    public var size: CGSize
    /// How many tiles fit on screen. Past that (dozens of windows at the smallest size) the most recently used ones
    /// are shown.
    public var capacity: Int

    public static let padding: CGFloat = 18
    public static let spacing: CGFloat = 10
    public static let titleHeight: CGFloat = 26
    /// The hint line under the tiles ("⇧← ⇧→ snap · S side by side …").
    public static let footerHeight: CGFloat = 24
    public static let largestTile = CGSize(width: 240, height: 150 + titleHeight)
    public static let smallestTile = CGSize(width: 112, height: 70 + titleHeight)

    /// The layout for `count` windows inside `available` (the screen's usable area, already shrunk to the share
    /// the panel may take). Tiles shrink until every window fits; past the smallest size the rows run on and the
    /// panel shows as many as `capacity` says.
    public static func layout(count: Int, available: CGSize) -> SwitcherGrid {
        let count = max(count, 1)
        let usableWidth = max(available.width - padding * 2, smallestTile.width)
        let usableHeight = max(available.height - padding * 2 - footerHeight, smallestTile.height)
        var tile = largestTile
        var columns = 1, rows = 1
        // Shrink in small steps: the largest tile at which every window fits wins.
        while true {
            columns = max(1, min(count, Int((usableWidth + spacing) / (tile.width + spacing))))
            rows = (count + columns - 1) / columns
            let height = CGFloat(rows) * tile.height + CGFloat(rows - 1) * spacing
            if height <= usableHeight || tile.width <= smallestTile.width { break }
            let scale = max(0.9, smallestTile.width / tile.width)
            tile = CGSize(width: max(smallestTile.width, (tile.width * scale).rounded(.down)),
                          height: max(smallestTile.height, ((tile.height - titleHeight) * scale).rounded(.down) + titleHeight))
        }
        let width = CGFloat(columns) * tile.width + CGFloat(columns - 1) * spacing + padding * 2
        let fitting = max(1, min(rows, Int((usableHeight + spacing) / (tile.height + spacing))))
        let height = CGFloat(fitting) * tile.height + CGFloat(fitting - 1) * spacing + padding * 2 + footerHeight
        return SwitcherGrid(columns: columns, rows: fitting, tile: tile, size: CGSize(width: width, height: height),
                            capacity: min(count, columns * fitting))
    }

    /// The tile for window `index`, in the panel's own coordinates with the origin at the top left. A last row
    /// that isn't full is centered, as AltTab and ⌘Tab do.
    public func frame(of index: Int, count: Int) -> CGRect {
        let row = index / columns, column = index % columns
        let inRow = row == (count - 1) / columns ? count - row * columns : columns
        let rowWidth = CGFloat(inRow) * tile.width + CGFloat(inRow - 1) * Self.spacing
        let full = CGFloat(columns) * tile.width + CGFloat(columns - 1) * Self.spacing
        let x = Self.padding + (full - rowWidth) / 2 + CGFloat(column) * (tile.width + Self.spacing)
        let y = Self.padding + CGFloat(row) * (tile.height + Self.spacing)
        return CGRect(x: x, y: y, width: tile.width, height: tile.height)
    }

    /// The preview's place inside its tile: as large as fits above the title, keeping the window's shape.
    public static func previewRect(window: CGSize, in tile: CGRect) -> CGRect {
        let box = CGRect(x: tile.minX + 6, y: tile.minY + 6, width: tile.width - 12, height: tile.height - titleHeight - 8)
        guard window.width > 0, window.height > 0, box.width > 0, box.height > 0 else { return box }
        let scale = min(box.width / window.width, box.height / window.height)
        let size = CGSize(width: (window.width * scale).rounded(), height: (window.height * scale).rounded())
        return CGRect(x: box.midX - size.width / 2, y: box.midY - size.height / 2, width: size.width, height: size.height)
    }
}

/// What a key does while the switcher is open. The keys are pressed with the switcher's own modifier still held
/// (⌥ by default), so they are registered with it while the switcher is up and released when it closes.
public enum SwitcherKey: String, CaseIterable, Sendable {
    case next, previous
    case left, right, up, down
    case choose, cancel
    /// Pairs with window snapping: put the chosen window on the left or right half, or fill the screen with it.
    case snapLeft, snapRight, fill
    /// The window you started from on the left half and the chosen one on the right.
    case sideBySide
    case close, minimize, hide, quit

    /// The key ("tab", "left", "s") and whether Shift is part of it. The switcher's modifier is added by the app.
    public var key: (name: String, shift: Bool) {
        switch self {
        case .next: return ("tab", false)
        case .previous: return ("tab", true)
        case .left: return ("left", false)
        case .right: return ("right", false)
        case .up: return ("up", false)
        case .down: return ("down", false)
        case .choose: return ("return", false)
        case .cancel: return ("escape", false)
        case .snapLeft: return ("left", true)
        case .snapRight: return ("right", true)
        case .fill: return ("up", true)
        case .sideBySide: return ("s", false)
        case .close: return ("w", false)
        case .minimize: return ("m", false)
        case .hide: return ("h", false)
        case .quit: return ("q", false)
        }
    }

    /// The hint line under the previews.
    public static func hint(modifier: String) -> String {
        "\(modifier)⇧← ⇧→ snap  ·  \(modifier)S side by side  ·  \(modifier)W close  ·  \(modifier)M minimize  ·  \(modifier)Q quit  ·  Esc cancel"
    }

    /// The snap that a key applies to the chosen window, if any.
    public var snap: SnapAction? {
        switch self {
        case .snapLeft: return .leftHalf
        case .snapRight: return .rightHalf
        case .fill: return .maximize
        default: return nil
        }
    }
}

/// The switcher's settings, from config.json. Settings › Toolbox owns its on/off switch and shortcuts
/// (`"toolbox": {"switcher": …}`); Settings › Window snapping has the two options below.
public struct WindowSwitcherSettings: Equatable, Sendable {
    /// Show each window's picture (needs Screen Recording). Off, or without that permission, tiles show the app icon.
    public var previews = true
    /// List minimized windows and hidden apps' windows after the ones on screen.
    public var includeOffScreen = true
    /// How long ⌥ has to stay down after the first Tab before the panel appears. A quick ⌥Tab just swaps to the
    /// previous window without a flash, like ⌘Tab.
    public var delay: TimeInterval = 0.12

    public init() {}

    public static func fromConfig(data: Data?) -> WindowSwitcherSettings {
        var settings = WindowSwitcherSettings()
        let object = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any] ?? [:]
        if let on = object["mac_switcher_previews"] as? Bool { settings.previews = on }
        if let on = object["mac_switcher_offscreen"] as? Bool { settings.includeOffScreen = on }
        if let delay = object["mac_switcher_delay_ms"] as? Double { settings.delay = min(max(delay, 0), 1000) / 1000 }
        return settings
    }
}
