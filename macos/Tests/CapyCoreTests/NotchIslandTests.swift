import XCTest
@testable import CapyCore

final class NotchIslandTests: XCTestCase {
    // A 14-inch MacBook Pro at its default scaling: 1512 x 982 points, a 185-point notch 32 points tall.
    private let frame = CGRect(x: 0, y: 0, width: 1512, height: 982)
    private let visible = CGRect(x: 0, y: 0, width: 1512, height: 950)

    func testFindsTheNotchBetweenTheTwoMenuBarAreas() {
        let geometry = IslandGeometry.make(frame: frame, visibleFrame: visible, safeTop: 32, leftWidth: 663.5, rightWidth: 663.5)
        XCTAssertEqual(geometry.mode, .notch)
        XCTAssertEqual(geometry.notch, CGRect(x: 663.5, y: 950, width: 185, height: 32))
        XCTAssertEqual(geometry.idle, geometry.notch)
        XCTAssertEqual(geometry.band, 32)
    }

    func testDisplaysWithoutANotchGetAPill() {
        let external = CGRect(x: 1512, y: 0, width: 2560, height: 1440)
        let geometry = IslandGeometry.make(frame: external, visibleFrame: external.insetBy(dx: 0, dy: 12), safeTop: 0,
                                           leftWidth: nil, rightWidth: nil)
        XCTAssertEqual(geometry.mode, .pill)
        XCTAssertNil(geometry.idle)
        XCTAssertEqual(geometry.band, 0)
        let pill = geometry.compact(ear: 80)
        XCTAssertEqual(pill.midX, external.midX)
        XCTAssertEqual(pill.width, 160)
        XCTAssertEqual(pill.maxY, external.maxY - 12 - IslandGeometry.pillGap)
        // An inset without the two side areas, or an implausible width, is not treated as a notch.
        XCTAssertEqual(IslandGeometry.make(frame: frame, visibleFrame: visible, safeTop: 32, leftWidth: nil, rightWidth: nil).mode, .pill)
        XCTAssertEqual(IslandGeometry.make(frame: frame, visibleFrame: visible, safeTop: 32, leftWidth: 10, rightWidth: 10).mode, .pill)
    }

    func testCompactAndExpandedHangFromTheNotch() {
        let geometry = IslandGeometry.make(frame: frame, visibleFrame: visible, safeTop: 32, leftWidth: 663.5, rightWidth: 663.5)
        let compact = geometry.compact(ear: 60)
        XCTAssertEqual(compact, CGRect(x: 603.5, y: 950, width: 305, height: 32))
        let open = geometry.expanded(content: 90)
        XCTAssertEqual(open.maxY, frame.maxY)
        XCTAssertEqual(open.height, 122)
        XCTAssertEqual(open.width, IslandGeometry.expandedWidth)
        XCTAssertEqual(open.midX, geometry.notch.midX)
    }

    func testPriorityShowsOneThingAtATime() {
        var model = IslandModel()
        XCTAssertNil(model.current)
        model.notesSince = Date(timeIntervalSince1970: 0)
        XCTAssertEqual(model.current, .notes(since: Date(timeIntervalSince1970: 0)))
        model.notice = .historyPaused
        XCTAssertEqual(model.current, .notice(.historyPaused))
        model.answer = .streaming
        XCTAssertEqual(model.current, .answering)
        // While Ask Capy is on screen the answer is already visible there.
        model.askVisible = true
        XCTAssertEqual(model.current, .notice(.historyPaused))
        model.askVisible = false
        model.answer = .ready("Done")
        XCTAssertEqual(model.current, .answerReady(preview: "Done"))
        model.clickToDoReading = true
        XCTAssertEqual(model.current, .clickToDo)
        model.callOffer = "Zoom"
        XCTAssertEqual(model.current, .callOffer(app: "Zoom"))
        XCTAssertTrue(model.current!.isExpanded)
        XCTAssertFalse(IslandActivity.answering.isExpanded)
    }

    func testPreviewIsOneCleanLine() {
        XCTAssertEqual(IslandModel.preview("## **Your flight** leaves at 7:40 [1]\nGate B12"), "Your flight leaves at 7:40")
        XCTAssertEqual(IslandModel.preview("\n---\n- `ls -la` lists files"), "ls -la lists files")
        let long = String(repeating: "word ", count: 40)
        let cut = IslandModel.preview(long, limit: 30)
        XCTAssertTrue(cut.hasSuffix("…"))
        XCTAssertLessThanOrEqual(cut.count, 31)
        XCTAssertEqual(IslandModel.preview(""), "")
    }

    func testElapsedClock() {
        XCTAssertEqual(IslandModel.elapsed(0), "0:00")
        XCTAssertEqual(IslandModel.elapsed(247), "4:07")
        XCTAssertEqual(IslandModel.elapsed(3729), "1:02:09")
        XCTAssertEqual(IslandModel.elapsed(-5), "0:00")
    }
}
