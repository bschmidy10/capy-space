import XCTest
@testable import CapyCore

final class CommandTapGestureTests: XCTestCase {
    private var gesture = CommandTapGesture()

    private func tap(_ side: CommandTapGesture.Side = .left, at time: TimeInterval,
                     duration: TimeInterval = 0.06, modifiers: Bool = false) -> Bool {
        XCTAssertFalse(gesture.commandChanged(side: side, held: true, modifiersPresent: modifiers, at: time))
        return gesture.commandChanged(side: side, held: false, modifiersPresent: modifiers, at: time + duration)
    }

    func testEitherCommandKeyCanOpenCapyOnce() {
        for side in [CommandTapGesture.Side.left, .right] {
            gesture = CommandTapGesture()
            XCTAssertFalse(tap(side, at: 1))
            XCTAssertTrue(tap(side, at: 1.2))
            XCTAssertFalse(tap(side, at: 1.4))
        }
    }

    func testLongAndSeparatedTapsDoNotCount() {
        XCTAssertFalse(tap(at: 1))
        XCTAssertFalse(tap(at: 1.6))
        XCTAssertFalse(tap(at: 1.8, duration: 0.55))
        XCTAssertFalse(tap(at: 2.5))
        XCTAssertTrue(tap(at: 2.7))
    }

    func testAKeyOrMouseActionCancelsAnInProgressTap() {
        XCTAssertFalse(tap(at: 1))
        XCTAssertFalse(gesture.commandChanged(side: .left, held: true, modifiersPresent: false, at: 1.15))
        gesture.interrupt()
        XCTAssertFalse(gesture.commandChanged(side: .left, held: false, modifiersPresent: false, at: 1.2))
        XCTAssertFalse(tap(at: 1.35))
        XCTAssertTrue(tap(at: 1.55))
    }

    func testOtherInputBetweenTapsDiscardsTheFirstTap() {
        XCTAssertFalse(tap(at: 1))
        gesture.interrupt()
        XCTAssertFalse(tap(at: 1.3))
        XCTAssertTrue(tap(at: 1.5))
    }

    func testAChordWithOtherModifiersDoesNotCount() {
        XCTAssertFalse(tap(at: 1))
        XCTAssertFalse(tap(at: 1.2, modifiers: true))
        XCTAssertFalse(tap(at: 1.4))
        XCTAssertTrue(tap(at: 1.6))
    }

    func testLeftAndRightCommandAreNotTreatedAsTheSameTap() {
        XCTAssertFalse(tap(.left, at: 1))
        XCTAssertFalse(tap(.right, at: 1.2))
        XCTAssertTrue(tap(.right, at: 1.4))
        XCTAssertFalse(gesture.commandChanged(side: .left, held: true, modifiersPresent: false, at: 1.6))
        XCTAssertFalse(gesture.commandChanged(side: .right, held: true, modifiersPresent: false, at: 1.7))
        XCTAssertFalse(gesture.commandChanged(side: .left, held: true, modifiersPresent: false, at: 1.8))
        XCTAssertFalse(gesture.commandChanged(side: .right, held: false, modifiersPresent: false, at: 1.9))
        XCTAssertFalse(tap(.right, at: 2))
    }
}
