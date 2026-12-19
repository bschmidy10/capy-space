import CoreGraphics
import Foundation

public enum OverlayLayout {
    /// Screen coordinates start at the bottom. The top inset shortens the frame without moving its origin.
    public static func usableFrame(screenFrame: CGRect, visibleFrame: CGRect, safeArea: NSEdgeInsets) -> CGRect {
        let unobscuredFrame = CGRect(
            x: screenFrame.minX + safeArea.left,
            y: screenFrame.minY + safeArea.bottom,
            width: screenFrame.width - safeArea.left - safeArea.right,
            height: screenFrame.height - safeArea.bottom - safeArea.top
        )
        return unobscuredFrame.intersection(visibleFrame)
    }

    /// Where the hub's normal window opens. A saved frame stays on the display that holds most of it, kept inside
    /// that display's visible area, instead of jumping to the display with the pointer. With no saved frame, or one
    /// whose display is gone, it opens centered on the pointer's display.
    /// - Parameters:
    ///   - saved: the window's last frame, if any.
    ///   - visibleFrames: every display's visible frame (without the menu bar and Dock).
    ///   - pointerVisibleFrame: the visible frame of the display with the pointer.
    public static func windowFrame(saved: CGRect?, visibleFrames: [CGRect], pointerVisibleFrame: CGRect) -> CGRect {
        var bounds = pointerVisibleFrame
        var frame = pointerVisibleFrame.insetBy(dx: pointerVisibleFrame.width * 0.14, dy: pointerVisibleFrame.height * 0.12)
        if let saved, !saved.isEmpty {
            let area = { (rect: CGRect) -> CGFloat in
                let overlap = rect.intersection(saved)
                return overlap.isNull ? 0 : overlap.width * overlap.height
            }
            if let home = visibleFrames.max(by: { area($0) < area($1) }), area(home) > 0 {
                bounds = home
                frame = saved
            } else {
                frame.size = saved.size  // its display is gone: same size, on the pointer's display
                frame.origin = CGPoint(x: bounds.midX - saved.width / 2, y: bounds.midY - saved.height / 2)
            }
        }
        frame.size.width = min(frame.width, bounds.width)
        frame.size.height = min(frame.height, bounds.height)
        frame.origin.x = max(bounds.minX, min(frame.minX, bounds.maxX - frame.width))
        frame.origin.y = max(bounds.minY, min(frame.minY, bounds.maxY - frame.height))
        return frame
    }
}
