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

    func testAPinnedShotOpensInsideTheScreen() {
        let area = CGRect(x: 0, y: 50, width: 1000, height: 700)
        func pin(_ width: CGFloat, _ height: CGFloat, _ x: CGFloat, _ y: CGFloat) -> CGRect {
            ShotGeometry.pinFrame(size: CGSize(width: width, height: height), pointer: CGPoint(x: x, y: y), area: area)
        }
        XCTAssertEqual(pin(200, 100, 500, 400), CGRect(x: 480, y: 320, width: 200, height: 100))
        XCTAssertEqual(pin(200, 100, 990, 60), CGRect(x: 800, y: 50, width: 200, height: 100))  // the preview's corner
        XCTAssertEqual(pin(2000, 700, 500, 400), CGRect(x: 0, y: 70, width: 1000, height: 350))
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

    func testEditableMarksAndExport() {
        let size = CGSize(width: 120, height: 80)
        var a = ShotMark(kind: .curve, start: CGPoint(x: 10, y: 20), end: CGPoint(x: 90, y: 60))
        a.path = [.zero, a.end]
        let rotated = a.rotated(in: size, clockwise: true)
        XCTAssertEqual(rotated.start, CGPoint(x: 60, y: 10))
        XCTAssertEqual(rotated.rotated(in: CGSize(width: 80, height: 120), clockwise: false), a)
        XCTAssertTrue(a.contains(a.end, scale: 1))
        XCTAssertFalse(a.contains(CGPoint(x: 99, y: 10), scale: 1))
        XCTAssertEqual(ShotGeometry.snapped(CGPoint(x: 53, y: 31), to: [a], tolerance: 5), CGPoint(x: 50, y: 31))
        XCTAssertEqual(ShotGeometry.contrast("#000000", "#FFFFFF"), 21, accuracy: 0.001)
        XCTAssertEqual(ShotGeometry.contrast("#ABCDEF", "#ABCDEF"), 1, accuracy: 0.001)
        XCTAssertEqual(ShotGeometry.exportName(template: "Test/{width}x{height}.PNG", width: 12, height: 4), "Test-12x4.png")
    }

    func testSelectedMarksMoveAndResize() {
        let box = ShotMark(kind: .rect, start: CGPoint(x: 100, y: 80), end: CGPoint(x: 20, y: 20))
        XCTAssertEqual(box.handles.first, CGPoint(x: 20, y: 20))
        XCTAssertEqual(box.anchor(for: 2), CGPoint(x: 20, y: 20))
        XCTAssertEqual(box.resized(handle: 2, to: CGPoint(x: 200, y: 160)).box, CGRect(x: 20, y: 20, width: 180, height: 140))
        // Dragged past the opposite corner, the box turns over instead of breaking.
        XCTAssertEqual(box.resized(handle: 2, to: CGPoint(x: 0, y: 0)).box, CGRect(x: 0, y: 0, width: 20, height: 20))
        XCTAssertTrue(box.grabs(CGPoint(x: 20, y: 50), scale: 1))
        XCTAssertFalse(box.grabs(CGPoint(x: 60, y: 50), scale: 1), "the inside of a box stays free to draw in")
        let arrow = ShotMark(kind: .arrow, start: .zero, end: CGPoint(x: 50, y: 0))
        XCTAssertEqual(arrow.resized(handle: 0, to: CGPoint(x: 10, y: 10)).end, arrow.end)
        XCTAssertEqual(arrow.anchor(for: 0), arrow.end)
        XCTAssertTrue(ShotMark(kind: .step, start: .zero, number: 1).handles.isEmpty)
        XCTAssertTrue(ShotMark(kind: .step, start: .zero, number: 1, size: 1.75).contains(CGPoint(x: 24, y: 0), scale: 1))
        XCTAssertFalse(ShotMark(kind: .step, start: .zero, number: 1).contains(CGPoint(x: 24, y: 0), scale: 1))
    }

    func testShiftConstrains() {
        XCTAssertEqual(ShotGeometry.constrained(from: .zero, to: CGPoint(x: -30, y: 10), line: false), CGPoint(x: -30, y: 30))
        let flat = ShotGeometry.constrained(from: .zero, to: CGPoint(x: 100, y: 8), line: true)
        XCTAssertEqual(flat.y, 0, accuracy: 0.001)
        XCTAssertGreaterThan(flat.x, 100)
    }

    func testZoomKeepsTheImageInView() {
        let image = CGSize(width: 1000, height: 500), view = CGSize(width: 500, height: 500)
        XCTAssertEqual(ShotGeometry.imageRect(image: image, view: view, zoom: 1, pan: .zero), CGRect(x: 0, y: 125, width: 500, height: 250))
        let far = ShotGeometry.imageRect(image: image, view: view, zoom: 4, pan: CGPoint(x: 9000, y: -9000))
        XCTAssertEqual(far, CGRect(x: 0, y: -500, width: 2000, height: 1000))
        XCTAssertEqual(ShotGeometry.openingZoom(image: image, view: view, scale: 2), 1)
        // A long page opens at its real size: 1000 pixels are 500 points on a Retina display.
        let page = CGSize(width: 1000, height: 10000)
        let zoom = ShotGeometry.openingZoom(image: page, view: view, scale: 2)
        XCTAssertEqual(ShotGeometry.imageRect(image: page, view: view, zoom: zoom, pan: .zero).width, 500, accuracy: 0.001)
    }

    func testEveryToolHasOnePlace() {
        XCTAssertEqual(Set(ShotTool.primary + ShotTool.more), Set(ShotTool.allCases))
        XCTAssertEqual((ShotTool.primary + ShotTool.more).count, ShotTool.allCases.count)
    }

    func testShortcutsAndCommands() {
        XCTAssertEqual(HotkeySpec.screenshotFromConfig(data: nil)?.description, "⇧⌘S")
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
