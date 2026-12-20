import CoreGraphics
import Foundation
import XCTest
@testable import CapyCore

final class ShotGeometryTests: XCTestCase {
    func testEditorLimitsAndExplicitDestinations() {
        XCTAssertTrue(ShotGeometry.safeSize(CGSize(width: 3840, height: 2160)))
        XCTAssertFalse(ShotGeometry.safeSize(CGSize(width: 32000, height: 32000)))
        XCTAssertFalse(ShotGeometry.safeSize(.zero))
        XCTAssertNotNil(ShotGeometry.uploadURL("https://example.s3.us-east-1.amazonaws.com/key?X-Amz-Signature=demo"))
        XCTAssertNil(ShotGeometry.uploadURL("https://example.s3.amazonaws.com.other.com/key?X-Amz-Signature=demo"))
        XCTAssertNil(ShotGeometry.uploadURL("http://example.s3.amazonaws.com/key?X-Amz-Signature=demo"))
        XCTAssertNil(ShotGeometry.uploadURL("https://example.s3.amazonaws.com/key"))
    }

    func testMeasureLabelsMatchWindows() {
        XCTAssertEqual(ShotGeometry.measureLabel(from: .zero, to: CGPoint(x: 240, y: 18)), "240 × 18 px")
        XCTAssertEqual(ShotGeometry.measureLabel(from: .zero, to: CGPoint(x: 480, y: 36), scale: 2), "240 × 18 px")
        XCTAssertEqual(ShotGeometry.measureLabel(from: CGPoint(x: 10, y: 5), to: CGPoint(x: 10, y: 105)), "100 px")
    }

    func testSpanStopsAtEdges() {
        let line: [UInt8] = Array(repeating: 255, count: 40) + Array(repeating: 100, count: 120) + Array(repeating: 255, count: 40)
        XCTAssertEqual(ShotGeometry.span(line, at: 100), 40...159)
        XCTAssertEqual(ShotGeometry.span(line, at: 10), 0...39)
        XCTAssertEqual(ShotGeometry.span(line, at: 500), 160...199)
    }

    func testWindowFramesMapToTheScreensView() {
        // A second display above-right of a 1080-point-high main display.
        let screen = CGRect(x: 1920, y: 1080, width: 1440, height: 900)
        let window = CGRect(x: 2000, y: -800, width: 600, height: 400)
        XCTAssertEqual(ShotGeometry.viewRect(window: window, screen: screen, mainHeight: 1080),
                       CGRect(x: 80, y: 100, width: 600, height: 400))
        XCTAssertEqual(ShotGeometry.globalPoint(CGPoint(x: 80, y: 100), screen: screen, mainHeight: 1080),
                       CGPoint(x: 2000, y: -800))
        let main = CGRect(x: 0, y: 0, width: 1920, height: 1080)
        XCTAssertEqual(ShotGeometry.viewRect(window: CGRect(x: 10, y: 20, width: 5, height: 5), screen: main, mainHeight: 1080).origin,
                       CGPoint(x: 10, y: 20))
    }

    func testColorsAndSteps() {
        XCTAssertEqual(ShotGeometry.hex(red: 255, green: 59, blue: 48), "#FF3B30")
        let (r, g, b) = ShotGeometry.components("#0A84FF")
        XCTAssertEqual(r, 10 / 255, accuracy: 0.001)
        XCTAssertEqual(g, 132 / 255, accuracy: 0.001)
        XCTAssertEqual(b, 1, accuracy: 0.001)
        XCTAssertEqual(ShotGeometry.components("nope").0, 1)
        let marks = [ShotMark(kind: .step, start: .zero, number: 1), ShotMark(kind: .arrow, start: .zero),
                     ShotMark(kind: .step, start: .zero, number: 2)]
        XCTAssertEqual(ShotGeometry.nextStep(marks), 3)
        XCTAssertEqual(ShotGeometry.nextStep([]), 1)
        XCTAssertEqual(ShotMark(kind: .rect, start: CGPoint(x: 50, y: 40), end: CGPoint(x: 10, y: 60)).box,
                       CGRect(x: 10, y: 40, width: 40, height: 20))
    }

    func testShortcutsAndCommands() {
        XCTAssertEqual(HotkeySpec.screenshotFromConfig(data: nil)?.description, "⌃⌥S")
        XCTAssertNil(HotkeySpec.scrollshotFromConfig(data: nil))  // opt-in
        XCTAssertEqual(HotkeySpec.scrollshotFromConfig(data: Data(#"{"mac_scrollshot_hotkey": "ctrl+option+r"}"#.utf8))?.description, "⌃⌥R")
        XCTAssertNil(HotkeySpec.screenshotFromConfig(data: Data(#"{"screenshots": false}"#.utf8)))
        XCTAssertNil(HotkeySpec.scrollshotFromConfig(data: Data(#"{"mac_scrollshot_hotkey": "off"}"#.utf8)))
        XCTAssertEqual(OverlayCommand("screenshot")?.verb, .screenshot)
        XCTAssertEqual(OverlayCommand("scrollshot")?.verb, .scrollshot)
        XCTAssertTrue(ShotGeometry.fileName(date: Date(timeIntervalSince1970: 0)).hasPrefix("Capy 19"))
        XCTAssertEqual(Set(ShotTool.allCases.map(\.key)).count, ShotTool.allCases.count)
    }
}
