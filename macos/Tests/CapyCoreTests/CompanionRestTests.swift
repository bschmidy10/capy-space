import XCTest
@testable import CapyCore

final class CompanionRestTests: XCTestCase {
    func testOneTimerPerBurstAndLookupAfterRest() {
        var rest = CompanionRest()
        XCTAssertEqual(rest.fire(at: 0), .idle)
        XCTAssertTrue(rest.moved(at: 1.00))   // start the timer
        XCTAssertFalse(rest.moved(at: 1.05))  // already waiting
        XCTAssertFalse(rest.moved(at: 1.10))
        // The timer set at 1.00 fires at 1.12, but the pointer moved at 1.10: wait the rest of the pause.
        guard case .wait(let left) = rest.fire(at: 1.12) else { return XCTFail("expected to wait") }
        XCTAssertEqual(left, 0.10, accuracy: 0.0001)
        XCTAssertEqual(rest.fire(at: 1.22), .lookUp)
        XCTAssertEqual(rest.fire(at: 1.30), .idle)  // nothing more until it moves
        XCTAssertTrue(rest.moved(at: 2))
    }

    func testResetDropsThePendingLookup() {
        var rest = CompanionRest()
        XCTAssertTrue(rest.moved(at: 0))
        rest.reset()
        XCTAssertEqual(rest.fire(at: 1), .idle)
        XCTAssertTrue(rest.moved(at: 2))
    }

    func testPollingIsSlowWhileFollowing() {
        XCTAssertEqual(CompanionPolling.interval(panelOpen: true).every, 1.5)
        XCTAssertGreaterThanOrEqual(CompanionPolling.interval(panelOpen: false).every, 30)
    }

    func testFollowSaysWhenItsHoldEnds() {
        var follow = CompanionFollow()
        let area = CGRect(x: 0, y: 0, width: 1000, height: 800)
        _ = follow.place(point: CGPoint(x: 500, y: 400), area: area, size: 44, now: 0)
        XCTAssertNil(follow.holdEnds(after: 0))
        let (_, holding) = follow.place(point: CGPoint(x: 515, y: 380), area: area, size: 44, now: 0.1)
        XCTAssertTrue(holding)
        XCTAssertEqual(follow.holdEnds(after: 0.1) ?? 0, 0.1 + CompanionFollow.holdSeconds, accuracy: 0.0001)
        XCTAssertNil(follow.holdEnds(after: 5))
    }
}
