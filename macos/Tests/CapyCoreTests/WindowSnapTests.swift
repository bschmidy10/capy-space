import CoreGraphics
import Foundation
import XCTest
@testable import CapyCore

final class WindowSnapTests: XCTestCase {
    // A 1512×982 laptop display with a 25-point menu bar and no Dock, in Accessibility coordinates.
    let laptop = CGRect(x: 0, y: 25, width: 1512, height: 957)
    let window = CGRect(x: 100, y: 100, width: 800, height: 600)

    func testHalvesQuartersAndFill() {
        XCTAssertEqual(WindowGeometry.frame(for: .leftHalf, in: laptop, current: window), CGRect(x: 0, y: 25, width: 756, height: 957))
        XCTAssertEqual(WindowGeometry.frame(for: .rightHalf, in: laptop, current: window), CGRect(x: 756, y: 25, width: 756, height: 957))
        XCTAssertEqual(WindowGeometry.frame(for: .bottomHalf, in: laptop, current: window)?.minY, 504)  // 503.5, rounded
        XCTAssertEqual(WindowGeometry.frame(for: .topHalf, in: laptop, current: window)?.maxY, 504)
        XCTAssertEqual(WindowGeometry.frame(for: .topRight, in: laptop, current: window)?.origin, CGPoint(x: 756, y: 25))
        XCTAssertEqual(WindowGeometry.frame(for: .maximize, in: laptop, current: window), laptop)
        XCTAssertNil(WindowGeometry.frame(for: .restore, in: laptop, current: window))
        XCTAssertNil(WindowGeometry.frame(for: .nextDisplay, in: laptop, current: window))
    }

    func testThirdsRunAcrossLandscapeAndDownPortrait() {
        let landscape = CGRect(x: 0, y: 0, width: 3000, height: 1000)
        XCTAssertEqual(WindowGeometry.frame(for: .centerThird, in: landscape, current: window), CGRect(x: 1000, y: 0, width: 1000, height: 1000))
        XCTAssertEqual(WindowGeometry.frame(for: .lastTwoThirds, in: landscape, current: window), CGRect(x: 1000, y: 0, width: 2000, height: 1000))
        let portrait = CGRect(x: 0, y: 0, width: 1000, height: 3000)
        XCTAssertEqual(WindowGeometry.frame(for: .firstThird, in: portrait, current: window), CGRect(x: 0, y: 0, width: 1000, height: 1000))
    }

    func testCenterKeepsTheSizeAndAlmostMaximizeLeavesAMargin() {
        let centered = WindowGeometry.frame(for: .center, in: laptop, current: window)
        XCTAssertEqual(centered?.size, window.size)
        XCTAssertEqual(centered?.midX, laptop.midX)
        let huge = CGRect(x: 0, y: 0, width: 4000, height: 4000)
        XCTAssertEqual(WindowGeometry.frame(for: .center, in: laptop, current: huge)?.size, laptop.size)
        let almost = WindowGeometry.frame(for: .almostMaximize, in: laptop, current: window)!
        XCTAssertTrue(laptop.contains(almost))
        XCTAssertLessThan(almost.width, laptop.width)
    }

    func testGapsLeaveSpaceAtEdgesAndBetweenNeighbours() {
        let left = WindowGeometry.frame(for: .leftHalf, in: laptop, current: window, gap: 10)!
        let right = WindowGeometry.frame(for: .rightHalf, in: laptop, current: window, gap: 10)!
        XCTAssertEqual(left.minX, 10)
        XCTAssertEqual(right.maxX, laptop.maxX - 10)
        XCTAssertEqual(right.minX - left.maxX, 10, accuracy: 1)
    }

    func testRepeatingAHalfCyclesItsWidth() {
        let half = WindowGeometry.frame(for: .leftHalf, in: laptop, current: window)!
        let twoThirds = WindowGeometry.cycledFrame(for: .leftHalf, in: laptop, current: half)!
        XCTAssertEqual(twoThirds.width, 1008)
        let third = WindowGeometry.cycledFrame(for: .leftHalf, in: laptop, current: twoThirds)!
        XCTAssertEqual(third.width, 504)
        XCTAssertEqual(WindowGeometry.cycledFrame(for: .leftHalf, in: laptop, current: third), half)
        // A window that isn't snapped starts at the half; Terminal's rounding (a point or two off) still cycles.
        XCTAssertEqual(WindowGeometry.cycledFrame(for: .leftHalf, in: laptop, current: window), half)
        XCTAssertEqual(WindowGeometry.cycledFrame(for: .leftHalf, in: laptop, current: half.insetBy(dx: 1, dy: 1))?.width, 1008)
    }

    func testFlippingBetweenAppKitAndAccessibilityCoordinates() {
        let appKit = CGRect(x: 0, y: 0, width: 1512, height: 957)  // visibleFrame: from the bottom, below the menu bar
        XCTAssertEqual(WindowGeometry.flipped(appKit, mainDisplayHeight: 982), laptop)
        XCTAssertEqual(WindowGeometry.flipped(laptop, mainDisplayHeight: 982), appKit)
        // A display above the main one has negative Accessibility y.
        let above = CGRect(x: 0, y: 982, width: 2560, height: 1440)
        XCTAssertEqual(WindowGeometry.flipped(above, mainDisplayHeight: 982).minY, -1440)
    }

    func testMovingToAnotherDisplayKeepsTheRelativePlace() {
        let studio = CGRect(x: 1512, y: -400, width: 2560, height: 1415)
        let half = WindowGeometry.frame(for: .rightHalf, in: laptop, current: window)!
        let moved = WindowGeometry.move(half, from: laptop, to: studio)
        XCTAssertEqual(moved, CGRect(x: 1512 + 1280, y: -400, width: 1280, height: 1415))
    }

    func testAbsoluteKeepsWindowsOnScreen() {
        let rect = WindowGeometry.absolute(CGRect(x: 0.9, y: 0.9, width: 0.5, height: 0.5), in: laptop)
        XCTAssertTrue(laptop.contains(rect))
        XCTAssertEqual(WindowGeometry.absolute(CGRect(x: -1, y: -1, width: 3, height: 3), in: laptop), laptop)
    }

    func testDragZones() {
        let screen = CGRect(x: 0, y: 0, width: 1512, height: 982)
        XCTAssertEqual(SnapZone.action(at: CGPoint(x: 0, y: 500), in: screen), .leftHalf)
        XCTAssertEqual(SnapZone.action(at: CGPoint(x: 1511, y: 500), in: screen), .rightHalf)
        XCTAssertEqual(SnapZone.action(at: CGPoint(x: 700, y: 0), in: screen), .maximize)
        XCTAssertEqual(SnapZone.action(at: CGPoint(x: 10, y: 0), in: screen), .topLeft)
        XCTAssertEqual(SnapZone.action(at: CGPoint(x: 1511, y: 30), in: screen), .topRight)
        XCTAssertEqual(SnapZone.action(at: CGPoint(x: 0, y: 970), in: screen), .bottomLeft)
        XCTAssertEqual(SnapZone.action(at: CGPoint(x: 756, y: 981), in: screen), .centerThird)
        XCTAssertEqual(SnapZone.action(at: CGPoint(x: 1300, y: 981), in: screen), .lastThird)
        XCTAssertNil(SnapZone.action(at: CGPoint(x: 700, y: 500), in: screen))
        XCTAssertNil(SnapZone.action(at: CGPoint(x: 3000, y: 500), in: screen))
    }

    func testShortcutIDsMatchTheToolbox() {
        // app/toolbox_tools/snap.py registers these ids; ToolboxHub calls "snap.<id>".
        XCTAssertEqual(SnapAction.leftHalf.shortcutID, "left_half")
        XCTAssertEqual(SnapAction.firstTwoThirds.shortcutID, "first_two_thirds")
        XCTAssertEqual(SnapAction.maximize.shortcutID, "maximize")
        XCTAssertEqual(Set(SnapAction.allCases.map(\.shortcutID)).count, SnapAction.allCases.count)
    }

    func testSettingsFromConfig() {
        XCTAssertEqual(WindowSnapSettings.fromConfig(data: nil), WindowSnapSettings())
        let settings = WindowSnapSettings.fromConfig(data: Data(#"""
            {"mac_window_snapping": false, "mac_window_drag_snap": false, "window_layouts_autorestore": false, "mac_window_gap": 400}
            """#.utf8))
        XCTAssertFalse(settings.enabled)
        XCTAssertFalse(settings.dragToEdge)
        XCTAssertFalse(settings.autoRestoreLayouts)
        XCTAssertEqual(settings.gap, 40)
    }
}

final class WindowLayoutsTests: XCTestCase {
    let laptop = LayoutDisplay(id: "laptop", name: "Built-in Retina Display", visible: CGRect(x: 0, y: 25, width: 1512, height: 957))
    let studio = LayoutDisplay(id: "studio", name: "Studio Display", visible: CGRect(x: 1512, y: -400, width: 2560, height: 1415))

    func windows() -> [LiveWindow] {
        [LiveWindow(app: "com.apple.Safari", appName: "Safari", title: "Capy Space", frame: CGRect(x: 1512, y: -400, width: 1280, height: 1415)),
         LiveWindow(app: "com.apple.Safari", appName: "Safari", title: "Docs", frame: CGRect(x: 2792, y: -400, width: 1280, height: 1415)),
         LiveWindow(app: "com.tinyspeck.slackmacgap", appName: "Slack", title: "", frame: CGRect(x: 0, y: 25, width: 1512, height: 957))]
    }

    func testSavingRecordsDisplaysAndFractions() {
        var store = WindowLayoutStore()
        let layout = store.save(windows: windows(), displays: [laptop, studio])
        XCTAssertEqual(layout.displays, ["laptop", "studio"])
        XCTAssertEqual(layout.name, "Built-in Retina Display + Studio Display")
        XCTAssertEqual(layout.windows[0].display, "studio")
        XCTAssertEqual(layout.windows[1].frame, CGRect(x: 0.5, y: 0, width: 0.5, height: 1))
        XCTAssertEqual(layout.summary, "3 windows in 2 apps, 2 displays")
        XCTAssertEqual(store.layout(for: [studio, laptop])?.id, layout.id)  // order of displays doesn't matter
        XCTAssertNil(store.layout(for: [laptop]))
    }

    func testSavingAgainReplacesTheLayoutForThoseDisplays() {
        var store = WindowLayoutStore()
        let first = store.save(windows: windows(), displays: [laptop, studio], at: Date(timeIntervalSince1970: 1))
        store.save(windows: [], displays: [laptop], at: Date(timeIntervalSince1970: 2))
        let again = store.save(windows: [], displays: [laptop, studio], at: Date(timeIntervalSince1970: 3))
        XCTAssertEqual(again.id, first.id)
        XCTAssertEqual(store.layouts.count, 2)
        XCTAssertEqual(store.layouts.first?.id, first.id)  // newest first
        store.remove(id: first.id)
        XCTAssertEqual(store.layouts.map(\.displays), [["laptop"]])
    }

    func testPlanMatchesTitlesFirstAndLeavesOthersAlone() {
        var store = WindowLayoutStore()
        let layout = store.save(windows: windows(), displays: [laptop, studio])
        let live = [
            LiveWindow(app: "com.apple.Safari", appName: "Safari", title: "Docs", frame: CGRect(x: 0, y: 25, width: 600, height: 400)),
            LiveWindow(app: "com.apple.Safari", appName: "Safari", title: "Capy Space", frame: CGRect(x: 1512, y: -400, width: 1280, height: 1415)),
            LiveWindow(app: "com.tinyspeck.slackmacgap", appName: "Slack", title: "", frame: CGRect(x: 50, y: 50, width: 500, height: 500)),
            LiveWindow(app: "com.apple.Notes", appName: "Notes", title: "Groceries", frame: CGRect(x: 10, y: 30, width: 300, height: 300)),
        ]
        let plan = WindowLayoutStore.plan(layout, windows: live, displays: [laptop, studio])
        XCTAssertEqual(plan.map(\.0), [0, 2])  // Capy Space is already in place; Notes isn't in the layout
        XCTAssertEqual(plan[0].1, CGRect(x: 2792, y: -400, width: 1280, height: 1415))
        XCTAssertEqual(plan[1].1, laptop.visible)
    }

    func testAMissingDisplayMapsToTheMainOne() {
        var store = WindowLayoutStore()
        let layout = store.save(windows: windows(), displays: [laptop, studio])
        let live = [LiveWindow(app: "com.apple.Safari", appName: "Safari", title: "Docs", frame: CGRect(x: 0, y: 25, width: 300, height: 300))]
        let plan = WindowLayoutStore.plan(layout, windows: live, displays: [laptop])
        XCTAssertEqual(plan.first?.1, CGRect(x: 756, y: 25, width: 756, height: 957))
        XCTAssertTrue(WindowLayoutStore.plan(layout, windows: live, displays: []).isEmpty)
    }

    func testFileRoundTrip() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let file = folder.appendingPathComponent("window-layouts.json")
        var store = WindowLayoutStore()
        store.save(windows: windows(), displays: [laptop, studio], at: Date(timeIntervalSince1970: 1_800_000_000))
        try store.write(to: file)
        XCTAssertEqual(WindowLayoutStore.load(from: file), store)
        try Data("{broken".utf8).write(to: file)
        XCTAssertEqual(WindowLayoutStore.load(from: file), WindowLayoutStore())
    }

    /// Settings › Toolbox › Import writes layouts from a PC in this shape (app/toolboxsetup.py, `_native`).
    func testLoadsLayoutsImportedFromAPC() throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("imported-\(UUID().uuidString).json")
        defer { try? FileManager.default.removeItem(at: url) }
        try Data("""
        {"layouts": [{"displays": ["DISPLAY1"], "id": "abc", "name": "Dell", "saved": "2026-12-19T01:49:53Z",
          "windows": [{"app": "com.microsoft.edgemac", "appName": "msedge", "display": "DISPLAY1",
                       "frame": [[0.0, 0.0], [0.5, 1.0]], "title": "News"}]}]}
        """.utf8).write(to: url)
        let store = WindowLayoutStore.load(from: url)
        XCTAssertEqual(store.layouts.count, 1)
        XCTAssertEqual(store.layouts.first?.windows.first?.frame, CGRect(x: 0, y: 0, width: 0.5, height: 1))
        XCTAssertEqual(store.layouts.first?.saved, ISO8601DateFormatter().date(from: "2026-12-19T01:49:53Z"))
    }
}
