import XCTest
@testable import CapyCore

final class CompanionLayoutTests: XCTestCase {
    private let area = CGRect(x: 0, y: 0, width: 1000, height: 800)

    func testAnchorsBelowRightAndFlipsAtEdges() {
        let size = CGSize(width: 44, height: 44)
        XCTAssertEqual(CompanionLayout.anchored(point: CGPoint(x: 500, y: 400), area: area, size: size, gap: 19),
                       CGPoint(x: 519, y: 337))
        // Near the right and bottom edges it goes to the left and above instead.
        XCTAssertEqual(CompanionLayout.anchored(point: CGPoint(x: 990, y: 30), area: area, size: size, gap: 19),
                       CGPoint(x: 927, y: 49))
        // Never outside the area.
        let corner = CompanionLayout.anchored(point: CGPoint(x: 5, y: 795), area: area, size: CGSize(width: 400, height: 900), gap: 19)
        XCTAssertEqual(corner.x, 24)
        XCTAssertEqual(corner.y, 0)
    }

    func testQuartzPointFlipsY() {
        XCTAssertEqual(CompanionLayout.quartzPoint(CGPoint(x: 10, y: 700), mainScreenHeight: 900), CGPoint(x: 10, y: 200))
    }

    func testFollowHoldsStillWhenThePointerHeadsForTheCapy() {
        var follow = CompanionFollow()
        let (first, holding) = follow.place(point: CGPoint(x: 500, y: 400), area: area, size: 44, now: 0)
        XCTAssertFalse(holding)
        XCTAssertEqual(first, CGPoint(x: 519, y: 337))
        // Moving towards the Capy: it waits.
        let (held, waiting) = follow.place(point: CGPoint(x: 515, y: 380), area: area, size: 44, now: 0.1)
        XCTAssertTrue(waiting)
        XCTAssertEqual(held, first)
        // Moving away after the hold: it follows again.
        let (moved, still) = follow.place(point: CGPoint(x: 200, y: 600), area: area, size: 44, now: 2)
        XCTAssertFalse(still)
        XCTAssertEqual(moved, CGPoint(x: 219, y: 537))
    }
}

final class CompanionThemeTests: XCTestCase {
    func testReadsLightAndDarkElseFollowsTheSystem() {
        XCTAssertEqual(CompanionTheme.preference(config: Data(#"{"theme": "dark"}"#.utf8)), "dark")
        XCTAssertEqual(CompanionTheme.preference(config: Data(#"{"theme": "light", "web_port": 18200}"#.utf8)), "light")
        XCTAssertEqual(CompanionTheme.preference(config: Data(#"{"theme": "auto"}"#.utf8)), "auto")
        XCTAssertEqual(CompanionTheme.preference(config: Data(#"{"theme": "neon"}"#.utf8)), "auto")
        XCTAssertEqual(CompanionTheme.preference(config: Data("not json".utf8)), "auto")
        XCTAssertEqual(CompanionTheme.preference(config: nil), "auto")
    }
}
