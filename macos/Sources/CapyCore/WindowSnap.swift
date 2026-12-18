import CoreGraphics
import Foundation

/// Window snapping, the Rectangle-style part of Capy's toolbox: where each snap puts a window and which screen edge a
/// drag snaps to. Pure geometry, so it is unit-tested; the app moves windows through the
/// Accessibility API in WindowSnapper.swift.
///
/// Every rectangle here uses the Accessibility API's space: origin at the top-left of the main display, y grows
/// downward. AppKit's screen frames (origin bottom-left) go through `WindowGeometry.flipped` first.
public enum SnapAction: String, CaseIterable, Codable, Sendable {
    case leftHalf, rightHalf, topHalf, bottomHalf
    case topLeft, topRight, bottomLeft, bottomRight
    case firstThird, centerThird, lastThird, firstTwoThirds, lastTwoThirds
    case maximize, almostMaximize, center, restore
    case nextDisplay, previousDisplay

    public var title: String {
        switch self {
        case .leftHalf: return "Left half"
        case .rightHalf: return "Right half"
        case .topHalf: return "Top half"
        case .bottomHalf: return "Bottom half"
        case .topLeft: return "Top left quarter"
        case .topRight: return "Top right quarter"
        case .bottomLeft: return "Bottom left quarter"
        case .bottomRight: return "Bottom right quarter"
        case .firstThird: return "First third"
        case .centerThird: return "Center third"
        case .lastThird: return "Last third"
        case .firstTwoThirds: return "First two thirds"
        case .lastTwoThirds: return "Last two thirds"
        case .maximize: return "Fill the screen"
        case .almostMaximize: return "Almost fill the screen"
        case .center: return "Center"
        case .restore: return "Restore the size before snapping"
        case .nextDisplay: return "Move to the next display"
        case .previousDisplay: return "Move to the previous display"
        }
    }

    /// The id the Toolbox registers this action's shortcut under (app/toolbox_tools/snap.py): `left_half` for
    /// `leftHalf`, so ToolboxHub calls the handler named "snap.left_half".
    public var shortcutID: String {
        rawValue.reduce(into: "") { name, char in
            if char.isUppercase { name += "_" + char.lowercased() } else { name.append(char) }
        }
    }
}

/// Which snapping features are on, from config.json. Settings › Toolbox owns the switch (`mac_window_snapping`) and
/// the shortcuts (data/toolbox-mac.json); dragging to an edge and restoring layouts have their own switches.
public struct WindowSnapSettings: Equatable, Sendable {
    public var enabled = true
    public var dragToEdge = true
    public var autoRestoreLayouts = true
    /// The pixels left between snapped windows and the screen edge.
    public var gap: CGFloat = 0

    public init() {}

    public static func fromConfig(data: Data?) -> WindowSnapSettings {
        var settings = WindowSnapSettings()
        let object = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any] ?? [:]
        if let on = object["mac_window_snapping"] as? Bool { settings.enabled = on }
        if let on = object["mac_window_drag_snap"] as? Bool { settings.dragToEdge = on }
        if let on = object["window_layouts_autorestore"] as? Bool { settings.autoRestoreLayouts = on }
        if let gap = object["mac_window_gap"] as? Double { settings.gap = CGFloat(min(max(gap, 0), 40)) }
        return settings
    }
}

public enum WindowGeometry {
    /// Converts between AppKit's screen space (bottom-left origin) and the Accessibility API's (top-left origin of
    /// the main display). The conversion is its own inverse.
    public static func flipped(_ rect: CGRect, mainDisplayHeight: CGFloat) -> CGRect {
        CGRect(x: rect.minX, y: mainDisplayHeight - rect.maxY, width: rect.width, height: rect.height)
    }

    /// Where `action` puts a window on a display whose usable area (without menu bar and Dock) is `visible`.
    /// Nil for actions that need more than the one display (restore, next and previous display).
    public static func frame(for action: SnapAction, in visible: CGRect, current: CGRect, gap: CGFloat = 0) -> CGRect? {
        let area = visible.insetBy(dx: gap, dy: gap)
        let wide = area.width >= area.height  // thirds run across a landscape display and down a portrait one
        func part(_ start: CGFloat, _ length: CGFloat) -> CGRect {
            wide ? CGRect(x: area.minX + area.width * start, y: area.minY, width: area.width * length, height: area.height)
                 : CGRect(x: area.minX, y: area.minY + area.height * start, width: area.width, height: area.height * length)
        }
        let halfW = area.width / 2, halfH = area.height / 2
        let rect: CGRect
        switch action {
        case .leftHalf: rect = CGRect(x: area.minX, y: area.minY, width: halfW, height: area.height)
        case .rightHalf: rect = CGRect(x: area.minX + halfW, y: area.minY, width: halfW, height: area.height)
        case .topHalf: rect = CGRect(x: area.minX, y: area.minY, width: area.width, height: halfH)
        case .bottomHalf: rect = CGRect(x: area.minX, y: area.minY + halfH, width: area.width, height: halfH)
        case .topLeft: rect = CGRect(x: area.minX, y: area.minY, width: halfW, height: halfH)
        case .topRight: rect = CGRect(x: area.minX + halfW, y: area.minY, width: halfW, height: halfH)
        case .bottomLeft: rect = CGRect(x: area.minX, y: area.minY + halfH, width: halfW, height: halfH)
        case .bottomRight: rect = CGRect(x: area.minX + halfW, y: area.minY + halfH, width: halfW, height: halfH)
        case .firstThird: rect = part(0, 1.0 / 3)
        case .centerThird: rect = part(1.0 / 3, 1.0 / 3)
        case .lastThird: rect = part(2.0 / 3, 1.0 / 3)
        case .firstTwoThirds: rect = part(0, 2.0 / 3)
        case .lastTwoThirds: rect = part(1.0 / 3, 2.0 / 3)
        case .maximize: rect = area
        case .almostMaximize: rect = area.insetBy(dx: area.width * 0.05, dy: area.height * 0.05)
        case .center:
            let size = CGSize(width: min(current.width, area.width), height: min(current.height, area.height))
            rect = CGRect(x: area.midX - size.width / 2, y: area.midY - size.height / 2, width: size.width, height: size.height)
        case .restore, .nextDisplay, .previousDisplay: return nil
        }
        // Whole points, and a gap between two snapped neighbours rather than double the gap.
        let inner = gap / 2
        var result = rounded(rect)
        if gap > 0 {
            if result.minX > area.minX + 1 { result.origin.x += inner; result.size.width -= inner }
            if result.maxX < area.maxX - 1 { result.size.width -= inner }
            if result.minY > area.minY + 1 { result.origin.y += inner; result.size.height -= inner }
            if result.maxY < area.maxY - 1 { result.size.height -= inner }
        }
        return result
    }

    /// Pressing the same half again cycles its width, as Rectangle does: ½ → ⅔ → ⅓ → ½.
    public static func cycledFrame(for action: SnapAction, in visible: CGRect, current: CGRect, gap: CGFloat = 0) -> CGRect? {
        let cycle: [SnapAction]
        switch action {
        case .leftHalf: cycle = [.leftHalf, .firstTwoThirds, .firstThird]
        case .rightHalf: cycle = [.rightHalf, .lastTwoThirds, .lastThird]
        default: return frame(for: action, in: visible, current: current, gap: gap)
        }
        // Thirds of a portrait display run vertically, so cycling there would leave the half: don't.
        guard visible.width >= visible.height else { return frame(for: action, in: visible, current: current, gap: gap) }
        for (index, step) in cycle.enumerated() {
            if let candidate = frame(for: step, in: visible, current: current, gap: gap), nearlyEqual(candidate, current) {
                return frame(for: cycle[(index + 1) % cycle.count], in: visible, current: current, gap: gap)
            }
        }
        return frame(for: action, in: visible, current: current, gap: gap)
    }

    /// Moves a window to another display, keeping its place and size relative to the usable area.
    public static func move(_ window: CGRect, from source: CGRect, to target: CGRect) -> CGRect {
        guard source.width > 0, source.height > 0 else { return window }
        let fraction = relative(window, in: source)
        return absolute(fraction, in: target)
    }

    /// A window's frame as fractions of a display's usable area (what saved layouts store).
    public static func relative(_ window: CGRect, in visible: CGRect) -> CGRect {
        guard visible.width > 0, visible.height > 0 else { return .zero }
        return CGRect(x: (window.minX - visible.minX) / visible.width, y: (window.minY - visible.minY) / visible.height,
                      width: window.width / visible.width, height: window.height / visible.height)
    }

    /// The inverse of `relative`, kept on the display: a window never lands with its title bar off screen.
    public static func absolute(_ fraction: CGRect, in visible: CGRect) -> CGRect {
        var rect = rounded(CGRect(x: visible.minX + fraction.minX * visible.width, y: visible.minY + fraction.minY * visible.height,
                                  width: fraction.width * visible.width, height: fraction.height * visible.height))
        rect.size.width = min(max(rect.width, 80), visible.width)
        rect.size.height = min(max(rect.height, 60), visible.height)
        rect.origin.x = min(max(rect.minX, visible.minX), visible.maxX - rect.width)
        rect.origin.y = min(max(rect.minY, visible.minY), visible.maxY - rect.height)
        return rect
    }

    /// Each edge to the nearest whole point, so neighbours share an edge (a third of 3000 is 999.99…, not 999).
    static func rounded(_ rect: CGRect) -> CGRect {
        let minX = rect.minX.rounded(), minY = rect.minY.rounded()
        return CGRect(x: minX, y: minY, width: rect.maxX.rounded() - minX, height: rect.maxY.rounded() - minY)
    }

    /// Frames within a couple of points of each other: apps round sizes to their own steps (Terminal's cells).
    public static func nearlyEqual(_ a: CGRect, _ b: CGRect, tolerance: CGFloat = 3) -> Bool {
        abs(a.minX - b.minX) <= tolerance && abs(a.minY - b.minY) <= tolerance
            && abs(a.width - b.width) <= tolerance && abs(a.height - b.height) <= tolerance
    }
}

/// Dragging a window by its title bar to a screen edge snaps it there when the button is released: an edge snaps a
/// half, a corner a quarter, the top edge fills the screen, and the bottom edge's thirds snap a third.
public enum SnapZone {
    /// How close to an edge, in points, the pointer must be.
    public static let edge: CGFloat = 6
    /// How far along an edge from a corner still counts as the corner.
    public static let corner: CGFloat = 40

    /// `screen` is the whole display (not its usable area), so the pointer can reach the menu-bar edge.
    public static func action(at point: CGPoint, in screen: CGRect) -> SnapAction? {
        guard screen.insetBy(dx: -1, dy: -1).contains(point) else { return nil }
        let left = point.x <= screen.minX + edge, right = point.x >= screen.maxX - edge
        let top = point.y <= screen.minY + edge, bottom = point.y >= screen.maxY - edge
        let nearLeft = point.x <= screen.minX + corner, nearRight = point.x >= screen.maxX - corner
        let nearTop = point.y <= screen.minY + corner, nearBottom = point.y >= screen.maxY - corner
        if (top && nearLeft) || (left && nearTop) { return .topLeft }
        if (top && nearRight) || (right && nearTop) { return .topRight }
        if (bottom && nearLeft) || (left && nearBottom) { return .bottomLeft }
        if (bottom && nearRight) || (right && nearBottom) { return .bottomRight }
        if left { return .leftHalf }
        if right { return .rightHalf }
        if top { return .maximize }
        if bottom {
            let third = (point.x - screen.minX) / screen.width
            return third < 1.0 / 3 ? .firstThird : third < 2.0 / 3 ? .centerThird : .lastThird
        }
        return nil
    }
}
