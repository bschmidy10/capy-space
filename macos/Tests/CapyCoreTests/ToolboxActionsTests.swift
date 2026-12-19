import XCTest
@testable import CapyCore

final class ToolboxActionsTests: XCTestCase {
    private func clock(_ date: Date) -> String { "T\(Int(date.timeIntervalSince1970))" }

    func testKeepAwakeBodySendsNullForUntilTurnedOff() {
        XCTAssertTrue(ToolboxActions.keepAwakeBody(minutes: 0, keepScreenOn: true)["minutes"] is NSNull)
        XCTAssertEqual(ToolboxActions.keepAwakeBody(minutes: 60, keepScreenOn: false)["minutes"] as? Int, 60)
        XCTAssertEqual(ToolboxActions.keepAwakeBody(minutes: 60, keepScreenOn: false)["display"] as? Bool, false)
    }

    func testKeepAwakeStateParsesServerReply() throws {
        let timed: [String: Any] = ["active": true, "display": true, "reasons": ["Turned on by you", "Downloading"],
                                    "blocked": "", "error": "", "manual": ["until": 1_800_000_000, "display": true]]
        let state = try XCTUnwrap(ToolboxActions.keepAwakeState(from: timed))
        XCTAssertTrue(state.active)
        XCTAssertTrue(state.manual)
        XCTAssertEqual(state.until, Date(timeIntervalSince1970: 1_800_000_000))
        XCTAssertEqual(state.reasons, ["Downloading"])
        XCTAssertEqual(ToolboxActions.keepAwakeSentence(state, time: clock), "Your Mac will stay awake until T1800000000.")

        let forever = try XCTUnwrap(ToolboxActions.keepAwakeState(from: ["active": true, "manual": ["until": 0]]))
        XCTAssertNil(forever.until)
        XCTAssertEqual(ToolboxActions.keepAwakeSentence(forever, time: clock),
                       "Your Mac will stay awake until you turn Keep Awake off.")

        XCTAssertNil(ToolboxActions.keepAwakeState(from: ["error": "Unknown keep-awake action."]))
        XCTAssertNil(ToolboxActions.keepAwakeState(from: nil))
    }

    func testKeepAwakeSentenceWhenOffBlockedOrFailed() {
        let off = ToolboxActions.KeepAwakeState(active: false, manual: false)
        XCTAssertEqual(ToolboxActions.keepAwakeSentence(off, time: clock), "Keep Awake is off. Your Mac can sleep as usual.")
        let rule = ToolboxActions.KeepAwakeState(active: true, manual: false, reasons: ["Presenting"])
        XCTAssertEqual(ToolboxActions.keepAwakeSentence(rule, time: clock),
                       "Keep Awake is off, but a rule still keeps your Mac awake: Presenting.")
        let blocked = ToolboxActions.KeepAwakeState(active: false, manual: false,
                                                    blocked: "Keep awake is turned off in Settings › Toolbox.")
        XCTAssertEqual(ToolboxActions.keepAwakeSentence(blocked, time: clock), "Keep awake is turned off in Settings › Toolbox.")
        let paused = ToolboxActions.KeepAwakeState(active: false, manual: true, blocked: "Paused on low battery")
        XCTAssertEqual(ToolboxActions.keepAwakeSentence(paused, time: clock),
                       "Your Mac will stay awake until you turn Keep Awake off (Paused on low battery).")
        let failed = ToolboxActions.KeepAwakeState(active: false, manual: true, error: "This computer didn't accept it.")
        XCTAssertEqual(ToolboxActions.keepAwakeSentence(failed, time: clock), "This computer didn't accept it.")
    }

    func testShrinkOutcomeWaitsForTheJobAndKeepsFileOrder() throws {
        XCTAssertNil(ToolboxActions.shrinkOutcome(from: ["state": "running", "results": []]))
        XCTAssertTrue(ToolboxActions.jobRunning(["state": "queued"]))
        XCTAssertNil(ToolboxActions.shrinkOutcome(from: nil))
        let reply: [String: Any] = [
            "state": "done", "before": 3_000_000, "after": 1_000_000,
            "results": [
                ["src": "/a.png", "out": "/a (smaller).png", "before": 3_000_000, "after": 1_000_000],
                ["src": "/b.jpg", "before": 10, "note": "Already as small as Capy can make it."],
                ["src": "/c.txt", "before": 5, "error": "c.txt: Capy can shrink pictures, PDFs and videos."],
            ] as [[String: Any]],
        ]
        let outcome = try XCTUnwrap(ToolboxActions.shrinkOutcome(from: reply))
        XCTAssertEqual(outcome.files, ["/a (smaller).png", "/b.jpg"])
        XCTAssertEqual(outcome.shrunk, 1)
        XCTAssertEqual(outcome.unchanged, 1)
        XCTAssertEqual(outcome.saved, 2_000_000)
        XCTAssertEqual(ToolboxActions.shrinkSentence(outcome) { "\($0 / 1_000_000) MB" },
                       "Saved 2 MB on 1 file. The smaller copies are beside the originals. "
                       + "1 file couldn’t be shrunk: c.txt: Capy can shrink pictures, PDFs and videos.")
    }

    func testShrinkSentenceWhenNothingGotSmaller() {
        let same = ToolboxActions.ShrinkOutcome(files: ["/b.jpg"], shrunk: 0, unchanged: 1, failed: [], saved: 0)
        XCTAssertEqual(ToolboxActions.shrinkSentence(same) { "\($0)" }, "Those files are already as small as Capy can make them.")
        let failed = ToolboxActions.ShrinkOutcome(files: [], shrunk: 0, unchanged: 0, failed: ["x", "y"], saved: 0)
        XCTAssertEqual(ToolboxActions.shrinkSentence(failed) { "\($0)" }, "2 files couldn’t be shrunk: x")
    }

    func testNewestClipIgnoresPinsListedFirst() {
        let entries = [
            ClipboardEntry(id: 1, date: Date(timeIntervalSince1970: 100), text: "pinned, old", pinned: true),
            ClipboardEntry(id: 5, date: Date(timeIntervalSince1970: 500), text: "newest"),
            ClipboardEntry(id: 3, date: Date(timeIntervalSince1970: 300), text: "older"),
        ]
        XCTAssertEqual(ToolboxActions.newestClip(in: entries)?.id, 5)
        XCTAssertNil(ToolboxActions.newestClip(in: []))
    }

    func testAddingToThePasteStack() {
        XCTAssertEqual(ToolboxActions.adding(4, to: [1, 2]), [1, 2, 4])
        XCTAssertNil(ToolboxActions.adding(2, to: [1, 2]))
        XCTAssertNil(ToolboxActions.adding(99, to: Array(1...Int64(ClipboardMenu.stackLimit))))
        XCTAssertEqual(ToolboxActions.queued(0), "The paste stack is now empty.")
        XCTAssertEqual(ToolboxActions.queued(1), "1 clip is left in the paste stack.")
        XCTAssertEqual(ToolboxActions.queued(3), "3 clips are left in the paste stack.")
    }
}
