import CoreGraphics
import XCTest
@testable import CapyCore

final class OverlayLayoutTests: XCTestCase {
    func testCameraHousingIsExcludedWhenMenuBarIsHidden() {
        let screen = CGRect(x: 0, y: 0, width: 1512, height: 982)
        let frame = OverlayLayout.usableFrame(screenFrame: screen, visibleFrame: screen,
                                              safeArea: NSEdgeInsets(top: 38, left: 0, bottom: 0, right: 0))

        XCTAssertEqual(frame, CGRect(x: 0, y: 0, width: 1512, height: 944))
    }

    func testMenuBarAndDockAreExcludedWithoutDoubleCountingTheNotch() {
        let screen = CGRect(x: 0, y: 0, width: 1512, height: 982)
        let visible = CGRect(x: 0, y: 64, width: 1512, height: 880)
        let frame = OverlayLayout.usableFrame(screenFrame: screen, visibleFrame: visible,
                                              safeArea: NSEdgeInsets(top: 38, left: 0, bottom: 0, right: 0))

        XCTAssertEqual(frame, visible)
    }

    func testExternalDisplayKeepsItsOriginAndRespectsSideDock() {
        let screen = CGRect(x: -2560, y: 150, width: 2560, height: 1440)
        let visible = CGRect(x: -2496, y: 150, width: 2496, height: 1416)
        let frame = OverlayLayout.usableFrame(screenFrame: screen, visibleFrame: visible, safeArea: NSEdgeInsets())

        XCTAssertEqual(frame, visible)
    }
}
