import CoreGraphics
import XCTest
@testable import CapyCore

final class SidePanelLayoutTests: XCTestCase {
    func testDocksToTheRightEdgeInsideMenuBarAndDock() {
        let visible = CGRect(x: 0, y: 64, width: 1512, height: 880)
        let frame = SidePanelLayout.frame(visible: visible, preferredWidth: nil)

        XCTAssertEqual(frame, CGRect(x: 1512 - 8 - 420, y: 72, width: 420, height: 864))
    }

    func testLeftEdgeAndExternalDisplayOrigin() {
        let visible = CGRect(x: -2560, y: 150, width: 2560, height: 1415)
        let frame = SidePanelLayout.frame(visible: visible, preferredWidth: 500, edge: .left)

        XCTAssertEqual(frame, CGRect(x: -2552, y: 158, width: 500, height: 1399))
    }

    func testSavedWidthIsClampedToHalfTheDisplayAndTheLimits() {
        XCTAssertEqual(SidePanelLayout.width(preferred: 900, visibleWidth: 1440), 640)
        XCTAssertEqual(SidePanelLayout.width(preferred: 600, visibleWidth: 1000), 500)
        XCTAssertEqual(SidePanelLayout.width(preferred: 120, visibleWidth: 1440), 340)
        XCTAssertEqual(SidePanelLayout.width(preferred: .nan, visibleWidth: 1440), 420)
        XCTAssertEqual(SidePanelLayout.width(preferred: 0, visibleWidth: 1440), 420)
        XCTAssertEqual(SidePanelLayout.width(preferred: 455.4, visibleWidth: 1440), 455)
    }

    func testNarrowDisplayStillFitsInsideItsGaps() {
        let visible = CGRect(x: 0, y: 0, width: 300, height: 600)
        let frame = SidePanelLayout.frame(visible: visible, preferredWidth: nil)

        XCTAssertEqual(frame, CGRect(x: 8, y: 8, width: 284, height: 584))
        XCTAssertEqual(SidePanelLayout.frame(visible: CGRect(x: 0, y: 0, width: 10, height: 600), preferredWidth: nil), .zero)
    }
}
