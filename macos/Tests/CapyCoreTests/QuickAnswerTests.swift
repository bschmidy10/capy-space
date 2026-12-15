import XCTest
@testable import CapyCore

final class QuickAnswerTests: XCTestCase {
    func testParsesStreamLines() {
        guard case .text(let text)? = QuickAnswer.parse(line: #"{"t": "Hello\nthere"}"#) else { return XCTFail() }
        XCTAssertEqual(text, "Hello\nthere")
        guard case .metadata(let event)? = QuickAnswer.parse(line: #"{"grounding": {"turn": {"id": 3}}}"#) else {
            return XCTFail()
        }
        XCTAssertNotNil(event["grounding"])
        XCTAssertNil(QuickAnswer.parse(line: ""))
        XCTAssertNil(QuickAnswer.parse(line: "not json"))
        XCTAssertNil(QuickAnswer.parse(line: "[1, 2]"))
    }

    func testCleanDropsBoldAndThinkingMarker() {
        XCTAssertEqual(QuickAnswer.clean("\u{2063}The **answer** is 4"), "The answer is 4")
    }

    func testModelLabel() {
        XCTAssertEqual(QuickAnswer.modelLabel(["model_work": ["model": "gemma", "device": "GPU"]]), "gemma · GPU")
        let work: [[String: Any]] = [["model": "old"], ["model": "e4b", "device": NSNull()]]
        XCTAssertEqual(QuickAnswer.modelLabel(["grounding": ["work": work]]), "e4b")
        XCTAssertEqual(QuickAnswer.modelLabel([:]), "")
    }

    func testActionsFollowTheAnswerKind() {
        XCTAssertEqual(QuickAnswer.actions(kind: "locked", settingsURI: nil), [.unlock, .copy])
        XCTAssertEqual(QuickAnswer.actions(kind: "chat", settingsURI: nil), [.openInCapy, .copy])
        XCTAssertEqual(QuickAnswer.actions(kind: "file", settingsURI: nil), [.copy])
        // Windows Settings pages can't open on a Mac; System Settings ones can.
        XCTAssertEqual(QuickAnswer.actions(kind: "settings", settingsURI: "ms-settings:display"), [.openInCapy, .copy])
        XCTAssertEqual(QuickAnswer.actions(kind: "settings", settingsURI: "x-apple.systempreferences:com.apple.Displays-Settings.extension"),
                       [.openSettings, .openInCapy, .copy])
        XCTAssertTrue(QuickAnswer.isPrimary(.openInCapy, kind: "create"))
        XCTAssertFalse(QuickAnswer.isPrimary(.openInCapy, kind: "chat"))
        XCTAssertTrue(QuickAnswer.isPrimary(.unlock, kind: "locked"))
    }
}
