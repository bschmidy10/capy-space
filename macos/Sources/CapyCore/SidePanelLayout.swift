import CoreGraphics

/// Where the compact side panel sits: a full-height column docked to one edge of a display's visible frame (inside
/// the menu bar and the Dock), inset by a small gap so it floats as one glass sheet. The Windows counterpart is
/// hubwin.toggle_dock, which docks the hub window 460 px wide on the right edge of the work area.
public enum SidePanelLayout {
    public enum Edge: String, Sendable { case left, right }

    public static let defaultWidth: CGFloat = 420
    public static let minWidth: CGFloat = 340
    public static let maxWidth: CGFloat = 640
    /// Space between the panel and the screen edges, so its rounded corners and shadow read as a floating sheet.
    public static let gap: CGFloat = 8

    /// The widest the panel may be on a display: never more than half of it, so the app beside it stays usable.
    public static func widthRange(visibleWidth: CGFloat) -> ClosedRange<CGFloat> {
        let usable = max(0, visibleWidth - 2 * gap)
        let upper = min(maxWidth, max(minWidth, (visibleWidth / 2).rounded(.down)), usable)
        return min(minWidth, upper)...upper
    }

    /// A saved width, or the default for nil, zero or nonsense values, clamped to what the display allows.
    public static func width(preferred: CGFloat?, visibleWidth: CGFloat) -> CGFloat {
        let range = widthRange(visibleWidth: visibleWidth)
        let wanted = preferred.flatMap { $0.isFinite && $0 > 0 ? $0 : nil } ?? defaultWidth
        return min(range.upperBound, max(range.lowerBound, wanted.rounded()))
    }

    /// The docked frame on a display whose visible frame (screen coordinates, origin at the bottom) is `visible`.
    public static func frame(visible: CGRect, preferredWidth: CGFloat?, edge: Edge = .right) -> CGRect {
        guard visible.width > 2 * gap, visible.height > 2 * gap else { return .zero }
        let w = width(preferred: preferredWidth, visibleWidth: visible.width)
        let x = edge == .right ? visible.maxX - gap - w : visible.minX + gap
        return CGRect(x: x, y: visible.minY + gap, width: w, height: visible.height - 2 * gap)
    }
}
