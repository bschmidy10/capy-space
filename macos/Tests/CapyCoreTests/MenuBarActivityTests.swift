import XCTest
@testable import CapyCore

final class MenuBarActivityTests: XCTestCase {
    func testPriorityShowsOneBadgeAtATime() {
        var model = MenuBarActivityModel()
        XCTAssertNil(model.current)
        model.historyPaused = true
        XCTAssertEqual(model.current, .paused)
        model.needsPermission = true
        XCTAssertEqual(model.current, .needsPermission)
        model.answer = .streaming
        XCTAssertEqual(model.current, .answering)
        // While Ask Capy is on screen the answer is already visible there.
        model.askVisible = true
        XCTAssertEqual(model.current, .needsPermission)
        model.askVisible = false
        model.answer = .ready("Done")
        XCTAssertEqual(model.current, .answerReady(preview: "Done"))
        // Recording is the privacy cue: a finished reply never hides it.
        model.notes = true
        XCTAssertEqual(model.current, .notes)
        XCTAssertEqual(model.readyPreview, "Done")  // the popover still offers the reply
        model.clickToDoReading = true
        XCTAssertEqual(model.current, .clickToDo)
    }

    func testMissingPermissionShowsEvenWhenNotPaused() {
        var model = MenuBarActivityModel()
        model.needsPermission = true
        XCTAssertEqual(model.current, .needsPermission)
    }

    func testServiceRestartDropsAnAnswerThatCannotFinish() {
        var model = MenuBarActivityModel()
        model.answer = .streaming
        model.clickToDoReading = true
        model.serviceChanged(.down)
        XCTAssertEqual(model.answer, .none)
        XCTAssertFalse(model.clickToDoReading)
        XCTAssertEqual(model.service, .down)
        // A finished reply survives: its text is already saved.
        model.answer = .ready("Saved")
        model.serviceChanged(.starting)
        XCTAssertEqual(model.answer, .ready("Saved"))
        model.serviceChanged(.up)
        XCTAssertEqual(model.service, .up)
    }

    func testLabelsNameTheServiceState() {
        var model = MenuBarActivityModel()
        XCTAssertEqual(model.tooltip, "Capy Space")
        XCTAssertEqual(model.accessibilityLabel, "Capy Space")
        model.serviceChanged(.starting)
        XCTAssertEqual(model.tooltip, "Capy Space — Starting")
        model.notes = true
        XCTAssertEqual(model.tooltip, "Capy Space — Starting · Taking meeting notes")
        XCTAssertEqual(model.accessibilityLabel, "Capy Space, Starting, Taking meeting notes")
        model.serviceChanged(.down)
        XCTAssertEqual(model.accessibilityLabel, "Capy Space, The Capy Space service isn’t running, Taking meeting notes")
        // The tooltip shows on hover and in screen shares: never the reply's words.
        model = MenuBarActivityModel()
        model.answer = .ready("Your PIN is 1234")
        XCTAssertEqual(model.tooltip, "Capy Space — Capy’s reply is ready")
        XCTAssertEqual(model.accessibilityLabel, "Capy Space, Capy’s reply is ready: Your PIN is 1234")
    }

    func testRedIsOnlyForRecording() {
        let all: [MenuBarActivity] = [.clickToDo, .notes, .answerReady(preview: ""), .answering, .needsPermission, .paused]
        XCTAssertEqual(all.filter { $0.tone == .recording }, [.notes])
    }

    func testSummaries() {
        XCTAssertEqual(MenuBarActivity.answerReady(preview: "").summary, "Capy’s reply is ready")
        XCTAssertEqual(MenuBarActivity.answerReady(preview: "Gate B12").summary, "Capy’s reply is ready: Gate B12")
        XCTAssertEqual(MenuBarActivity.paused.summary, "Screen history is paused")
    }

    func testPreviewIsOneCleanLine() {
        XCTAssertEqual(MenuBarActivityModel.preview("## **Your flight** leaves at 7:40 [1]\nGate B12"), "Your flight leaves at 7:40")
        XCTAssertEqual(MenuBarActivityModel.preview("\n---\n- `ls -la` lists files"), "ls -la lists files")
        let cut = MenuBarActivityModel.preview(String(repeating: "word ", count: 40), limit: 30)
        XCTAssertTrue(cut.hasSuffix("…"))
        XCTAssertLessThanOrEqual(cut.count, 31)
        XCTAssertEqual(MenuBarActivityModel.preview(""), "")
    }
}
