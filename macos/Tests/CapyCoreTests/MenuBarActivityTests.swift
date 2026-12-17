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
        model.notes = true
        XCTAssertEqual(model.current, .notes)
        model.answer = .streaming
        XCTAssertEqual(model.current, .answering)
        // While Ask Capy is on screen the answer is already visible there.
        model.askVisible = true
        XCTAssertEqual(model.current, .notes)
        model.askVisible = false
        model.answer = .ready("Done")
        XCTAssertEqual(model.current, .answerReady(preview: "Done"))
        model.clickToDoReading = true
        XCTAssertEqual(model.current, .clickToDo)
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
