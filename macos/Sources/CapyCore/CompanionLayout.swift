import CoreGraphics
import Foundation

/// Where the Active Overlay's Capy and panel go, the Mac twin of `anchored` and `Follow` in app/activeoverlay.py.
/// Coordinates are AppKit's: points, origin at the bottom left of the main screen, y up.
public enum CompanionLayout {
    /// A box of `size` beside the point, below and to the right, flipped to stay inside `area`.
    public static func anchored(point: CGPoint, area: CGRect, size: CGSize, gap: CGFloat) -> CGPoint {
        let x = point.x + gap + size.width <= area.maxX ? point.x + gap : point.x - gap - size.width
        let y = point.y - gap - size.height >= area.minY ? point.y - gap - size.height : point.y + gap
        return CGPoint(x: max(area.minX, min(x, area.maxX - size.width)),
                       y: max(area.minY, min(y, area.maxY - size.height)))
    }

    /// Quartz and the Accessibility API measure from the top left of the main screen, y down.
    public static func quartzPoint(_ point: CGPoint, mainScreenHeight: CGFloat) -> CGPoint {
        CGPoint(x: point.x, y: mainScreenHeight - point.y)
    }
}

/// Trails the pointer, but holds still for a moment when the pointer heads for the Capy, so it can be clicked.
public struct CompanionFollow: Sendable {
    public static let holdSeconds: TimeInterval = 0.65

    private var bounds: CGRect?
    private var position: CGPoint?
    private var last: CGPoint?
    private var holdUntil: TimeInterval = 0

    public init() {}

    public static func gap(for size: CGFloat) -> CGFloat { max(8, (size * 0.44).rounded()) }

    /// When the current hold ends, if one is still running at `now`: the Capy is placed again then, so it doesn't
    /// wait for the next pointer move (the Mac follows events, not a timer).
    public func holdEnds(after now: TimeInterval) -> TimeInterval? { holdUntil > now ? holdUntil : nil }

    /// The Capy's origin for this pointer sample, and whether it is holding still for the pointer to reach it.
    public mutating func place(point: CGPoint, area: CGRect, size: CGFloat, now: TimeInterval) -> (CGPoint, Bool) {
        if area == bounds, let position {
            func distance(_ p: CGPoint) -> CGFloat {
                max(position.x - p.x, p.x - position.x - size, position.y - p.y, p.y - position.y - size, 0)
            }
            let d = distance(point)
            if d < size * 0.22 || (d < size * 1.25 && d < distance(last ?? point)) {
                holdUntil = now + Self.holdSeconds
            }
            last = point
            if now < holdUntil { return (position, true) }
        }
        bounds = area
        last = point
        let origin = CompanionLayout.anchored(point: point, area: area, size: CGSize(width: size, height: size),
                                              gap: Self.gap(for: size))
        position = origin
        return (origin, false)
    }
}

/// Settings › Theme for Capy's native panels: "light", "dark", or "auto" (follow the system) for anything else,
/// including a missing or unreadable config.json. The same choice `preferred_theme` reads in app/activeoverlay.py.
public enum CompanionTheme {
    public static func preference(config data: Data?) -> String {
        guard let data, let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let theme = object["theme"] as? String, theme == "light" || theme == "dark" else { return "auto" }
        return theme
    }
}
