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
}
