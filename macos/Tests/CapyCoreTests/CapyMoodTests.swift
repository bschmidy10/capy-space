import XCTest
@testable import CapyCore

final class CapyMoodTests: XCTestCase {
    func testOneMoodAtATimeMostImportantFirst() {
        var model = MenuBarActivityModel()
        XCTAssertEqual(CapyMood.current(model), .idle)
        model.historyPaused = true
        XCTAssertEqual(CapyMood.current(model), .asleep)
        model.answer = .streaming
        XCTAssertEqual(CapyMood.current(model), .thinking)
        // Thinking shows whether or not Ask Capy is on screen: the hub is about Capy, not the badge.
        model.askVisible = true
        XCTAssertEqual(CapyMood.current(model), .thinking)
        model.notes = true
        XCTAssertEqual(CapyMood.current(model), .listening)
        model.serviceChanged(.down)
        XCTAssertEqual(CapyMood.current(model), .offline)
    }

    func testClickToDoReadsAsThinkingAndAFinishedReplyDoesNot() {
        var model = MenuBarActivityModel()
        model.clickToDoReading = true
        XCTAssertEqual(CapyMood.current(model), .thinking)
        model.clickToDoReading = false
        model.answer = .ready("Done")
        XCTAssertEqual(CapyMood.current(model), .idle)
    }

    func testStartingServiceIsNotOffline() {
        var model = MenuBarActivityModel()
        model.serviceChanged(.starting)
        XCTAssertEqual(CapyMood.current(model), .idle)
    }

    func testEveryMoodButIdleHasWordsAndABadge() {
        for mood in [CapyMood.thinking, .listening, .offline, .asleep] {
            XCTAssertNotNil(mood.caption)
            XCTAssertNotNil(mood.summary)
            XCTAssertNotNil(mood.symbol)
        }
        XCTAssertNil(CapyMood.idle.caption)
        XCTAssertNil(CapyMood.idle.symbol)
        XCTAssertEqual(CapyMood.idle.iconAlpha, 1)
        XCTAssertLessThan(CapyMood.offline.iconAlpha, CapyMood.asleep.iconAlpha)
        XCTAssertTrue(CapyMood.thinking.pulses)
        XCTAssertFalse(CapyMood.asleep.pulses)
    }
}
