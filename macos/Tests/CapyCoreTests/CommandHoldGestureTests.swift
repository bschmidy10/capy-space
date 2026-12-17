import XCTest
@testable import CapyCore

final class CommandHoldGestureTests: XCTestCase {
    private var gesture = CommandHoldGesture()

    private func press(_ side: CommandHoldGesture.Side = .left, at time: TimeInterval,
                       modifiers: Bool = false) -> CommandHoldGesture.Output {
        gesture.commandChanged(side: side, held: true, modifiersPresent: modifiers, at: time)
    }

    private func release(_ side: CommandHoldGesture.Side = .left, at time: TimeInterval,
                         modifiers: Bool = false) -> CommandHoldGesture.Output {
        gesture.commandChanged(side: side, held: false, modifiersPresent: modifiers, at: time)
    }

    func testHoldingEitherCommandKeyBeginsAndEnds() {
        for side in [CommandHoldGesture.Side.left, .right] {
            gesture = CommandHoldGesture()
            XCTAssertEqual(press(side, at: 1), .armed)
            XCTAssertEqual(gesture.thresholdReached(at: 1.4), .began)
            XCTAssertTrue(gesture.isHolding)
            XCTAssertEqual(release(side, at: 3), .ended)
            XCTAssertFalse(gesture.isHolding)
        }
    }

    func testATapNeverBegins() {
        XCTAssertEqual(press(at: 1), .armed)
        XCTAssertEqual(release(at: 1.1), .none)
        XCTAssertEqual(gesture.thresholdReached(at: 1.4), .none)
    }

    func testTheTimerFiringEarlyDoesNotBegin() {
        XCTAssertEqual(press(at: 1), .armed)
        XCTAssertEqual(gesture.thresholdReached(at: 1.2), .none)
        XCTAssertEqual(gesture.thresholdReached(at: 1.4), .began)
    }

    func testAShortcutBeforeTheThresholdCancelsQuietly() {
        XCTAssertEqual(press(at: 1), .armed)
        XCTAssertEqual(gesture.interrupt(), .none)  // ⌘C
        XCTAssertEqual(gesture.thresholdReached(at: 1.4), .none)
        XCTAssertEqual(release(at: 2), .none)
        // The next clean hold still works.
        XCTAssertEqual(press(at: 3), .armed)
        XCTAssertEqual(gesture.thresholdReached(at: 3.4), .began)
    }

    func testAKeyDuringTheHoldCancelsIt() {
        XCTAssertEqual(press(at: 1), .armed)
        XCTAssertEqual(gesture.thresholdReached(at: 1.4), .began)
        XCTAssertEqual(gesture.interrupt(), .cancelled)
        XCTAssertEqual(release(at: 2), .none)
    }

    func testCommandStillDownAfterACancelDoesNotReArm() {
        XCTAssertEqual(press(at: 1), .armed)
        XCTAssertEqual(gesture.thresholdReached(at: 1.4), .began)
        XCTAssertEqual(gesture.interrupt(), .cancelled)
        XCTAssertEqual(gesture.thresholdReached(at: 5), .none)
        XCTAssertEqual(release(at: 6), .none)
    }

    func testOtherModifiersOrBothCommandKeysDoNotBegin() {
        XCTAssertEqual(press(at: 1, modifiers: true), .none)  // ⇧ already down
        XCTAssertEqual(gesture.thresholdReached(at: 2), .none)
        XCTAssertEqual(release(at: 2.1), .none)

        XCTAssertEqual(press(.left, at: 3), .armed)
        XCTAssertEqual(press(.right, at: 3.1), .none)  // second Command key
        XCTAssertEqual(gesture.thresholdReached(at: 3.5), .none)
    }

    func testTheOtherCommandKeyDuringTheHoldCancelsIt() {
        XCTAssertEqual(press(.left, at: 1), .armed)
        XCTAssertEqual(gesture.thresholdReached(at: 1.4), .began)
        XCTAssertEqual(press(.right, at: 2), .cancelled)
    }

    func testReleasingWithAnotherModifierHeldCancels() {
        XCTAssertEqual(press(at: 1), .armed)
        XCTAssertEqual(gesture.thresholdReached(at: 1.4), .began)
        XCTAssertEqual(release(at: 2, modifiers: true), .cancelled)
    }

    func testResetCancelsAHold() {
        XCTAssertEqual(press(at: 1), .armed)
        XCTAssertEqual(gesture.thresholdReached(at: 1.4), .began)
        XCTAssertEqual(gesture.reset(), .cancelled)
        XCTAssertEqual(press(at: 2), .armed)
    }
}
