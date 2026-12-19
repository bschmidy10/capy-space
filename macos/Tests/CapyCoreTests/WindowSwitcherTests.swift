import CoreGraphics
import Foundation
import XCTest
@testable import CapyCore

final class WindowSwitcherTests: XCTestCase {
    let own: Int32 = 99
    let frame = CGRect(x: 0, y: 25, width: 800, height: 600)

    func window(_ id: UInt32, pid: Int32 = 1, app: String = "Safari", title: String = "", frame: CGRect? = nil,
                layer: Int = 0, alpha: Double = 1, minimized: Bool = false, hidden: Bool = false) -> SwitcherWindow {
        SwitcherWindow(id: id, pid: pid, appName: app, title: title, frame: frame ?? self.frame, layer: layer,
                       alpha: alpha, isMinimized: minimized, isHidden: hidden)
    }

    // MARK: Which windows, in which order

    func testListsAppWindowsFrontToBackThenPutAwayOnes() {
        let list = SwitcherList.build(
            onScreen: [window(1), window(2, pid: 2, app: "Mail"), window(3, pid: 3, app: "Notes")],
            offScreen: [window(4, pid: 4, app: "Music", minimized: true), window(5, pid: 5, app: "Xcode", hidden: true)],
            ownPID: own)
        XCTAssertEqual(list.map(\.id), [1, 2, 3, 4, 5])
    }

    func testLeavesOutCapyMenusInvisibleAndTinyWindows() {
        let list = SwitcherList.build(onScreen: [
            window(1, pid: own, app: "Capy Space"),
            window(2, layer: 25),  // a menu or the Dock
            window(3, alpha: 0),
            window(4, frame: CGRect(x: 0, y: 0, width: 30, height: 20)),
            window(5, app: ""),
            window(6),
        ], ownPID: own)
        XCTAssertEqual(list.map(\.id), [6])
    }

    func testAWindowInBothListsShowsOnce() {
        let list = SwitcherList.build(onScreen: [window(1), window(2)], offScreen: [window(2, minimized: true), window(3, minimized: true)],
                                      ownPID: own)
        XCTAssertEqual(list.map(\.id), [1, 2, 3])
        XCTAssertFalse(list[1].isMinimized)  // the on-screen reading wins
    }

    func testOffScreenWindowsCanBeLeftOut() {
        let list = SwitcherList.build(onScreen: [window(1)], offScreen: [window(2, minimized: true)], ownPID: own,
                                      includeOffScreen: false)
        XCTAssertEqual(list.map(\.id), [1])
    }

    func testAppScopeShowsOneAppsWindows() {
        let list = SwitcherList.build(onScreen: [window(1, pid: 1), window(2, pid: 2, app: "Mail"), window(3, pid: 1)],
                                      offScreen: [window(4, pid: 1, minimized: true)], ownPID: own, scope: .app(1))
        XCTAssertEqual(list.map(\.id), [1, 3, 4])
    }

    func testTitlesFromAccessibilityFillOnlyTheBlanks() {
        let list = SwitcherList.fillTitles([window(1, title: "Apple"), window(2), window(3)], from: [1: "Other", 2: "Inbox", 3: ""])
        XCTAssertEqual(list.map(\.title), ["Apple", "Inbox", ""])
    }

    func testLabels() {
        XCTAssertEqual(window(1, title: "Apple").label, "Safari, Apple")
        XCTAssertEqual(window(1, app: "Finder").label, "Finder")
        XCTAssertEqual(window(1, app: "Notes", title: "Notes").label, "Notes")
        XCTAssertEqual(window(1, title: "Draft", minimized: true).label, "Safari, Draft (minimized)")
        XCTAssertEqual(window(1, hidden: true).label, "Safari (hidden)")
    }

    // MARK: Selection

    func testFirstPressSelectsThePreviousWindow() {
        XCTAssertEqual(SwitcherSelection(count: 5).index, 1)
        XCTAssertEqual(SwitcherSelection(count: 5, backwards: true).index, 4)
        XCTAssertEqual(SwitcherSelection(count: 1).index, 0)
        XCTAssertEqual(SwitcherSelection(count: 0).index, 0)
    }

    func testTabWrapsBothWays() {
        var selection = SwitcherSelection(count: 3)
        selection.next()
        XCTAssertEqual(selection.index, 2)
        selection.next()
        XCTAssertEqual(selection.index, 0)
        selection.previous()
        XCTAssertEqual(selection.index, 2)
    }

    func testUpAndDownFollowColumnsAndSkipMissingCells() {
        // 9 windows in rows of 4: 0-3, 4-7, 8.
        var selection = SwitcherSelection(count: 9)
        selection.select(5)
        selection.down(columns: 4)
        XCTAssertEqual(selection.index, 1)  // nothing under 5, so round to the top row
        selection.select(4)
        selection.down(columns: 4)
        XCTAssertEqual(selection.index, 8)
        selection.up(columns: 4)
        XCTAssertEqual(selection.index, 4)
        selection.select(2)
        selection.up(columns: 4)
        XCTAssertEqual(selection.index, 6)  // from the top row up wraps to the last row that has that column
        var single = SwitcherSelection(count: 3)
        single.down(columns: 4)
        XCTAssertEqual(single.index, 1)  // one row: nowhere to go
    }

    func testSelectionSurvivesTheListChanging() {
        var selection = SwitcherSelection(count: 4)
        selection.select(3)
        selection.update(count: 3, keeping: nil)
        XCTAssertEqual(selection.index, 2)
        selection.update(count: 6, keeping: 1)
        XCTAssertEqual(selection.index, 1)
        selection.select(10)
        XCTAssertEqual(selection.index, 1)  // out of range is ignored
    }

    // MARK: Layout

    func testFewWindowsGetLargeTilesInOneRow() {
        let grid = SwitcherGrid.layout(count: 3, available: CGSize(width: 1300, height: 800))
        XCTAssertEqual(grid.columns, 3)
        XCTAssertEqual(grid.rows, 1)
        XCTAssertEqual(grid.tile, SwitcherGrid.largestTile)
        XCTAssertEqual(grid.size.width, 3 * 240 + 2 * SwitcherGrid.spacing + 2 * SwitcherGrid.padding)
    }

    func testManyWindowsShrinkToFitTheScreen() {
        let available = CGSize(width: 1300, height: 700)
        let grid = SwitcherGrid.layout(count: 40, available: available)
        XCTAssertLessThan(grid.tile.width, SwitcherGrid.largestTile.width)
        XCTAssertGreaterThanOrEqual(grid.tile.width, SwitcherGrid.smallestTile.width)
        XCTAssertGreaterThanOrEqual(grid.columns * grid.rows, 40)
        XCTAssertEqual(grid.capacity, 40)
        XCTAssertLessThanOrEqual(grid.size.width, available.width)
        XCTAssertLessThanOrEqual(grid.size.height, available.height)
    }

    func testMoreWindowsThanFitAreCappedAtCapacity() {
        let grid = SwitcherGrid.layout(count: 500, available: CGSize(width: 1000, height: 500))
        XCTAssertEqual(grid.tile, SwitcherGrid.smallestTile)
        XCTAssertLessThan(grid.capacity, 500)
        XCTAssertEqual(grid.capacity, grid.columns * grid.rows)
        XCTAssertLessThanOrEqual(grid.size.height, 500)
    }

    func testAShortLastRowIsCentered() {
        let grid = SwitcherGrid.layout(count: 5, available: CGSize(width: 1100, height: 900))
        XCTAssertEqual(grid.columns, 4)
        let first = grid.frame(of: 0, count: 5), last = grid.frame(of: 4, count: 5)
        XCTAssertEqual(last.midX, grid.size.width / 2, accuracy: 0.5)
        XCTAssertEqual(first.minX, SwitcherGrid.padding)
        XCTAssertEqual(last.minY, first.maxY + SwitcherGrid.spacing)
    }

    func testPreviewKeepsTheWindowsShape() {
        let tile = CGRect(x: 0, y: 0, width: 240, height: 176)
        let wide = SwitcherGrid.previewRect(window: CGSize(width: 1600, height: 400), in: tile)
        XCTAssertEqual(wide.width / wide.height, 4, accuracy: 0.05)
        XCTAssertLessThanOrEqual(wide.maxY, tile.maxY - SwitcherGrid.titleHeight)
        let tall = SwitcherGrid.previewRect(window: CGSize(width: 400, height: 1600), in: tile)
        XCTAssertEqual(tall.midX, tile.midX, accuracy: 0.5)
        XCTAssertEqual(SwitcherGrid.previewRect(window: .zero, in: tile).width, 228)
    }

    // MARK: Keys and settings

    func testKeysAreDistinctAndSnapKeysPairWithSnapping() {
        let keys = SwitcherKey.allCases.map { "\($0.key.shift ? "shift+" : "")\($0.key.name)" }
        XCTAssertEqual(Set(keys).count, keys.count)
        XCTAssertEqual(SwitcherKey.snapLeft.snap, .leftHalf)
        XCTAssertEqual(SwitcherKey.snapRight.snap, .rightHalf)
        XCTAssertEqual(SwitcherKey.fill.snap, .maximize)
        XCTAssertNil(SwitcherKey.next.snap)
        XCTAssertTrue(SwitcherKey.hint(modifier: "⌥").contains("⌥S side by side"))
    }

    func testKeyCodesAndModifierSymbols() {
        XCTAssertEqual(HotkeySpec.keyCode(for: "tab"), 48)
        XCTAssertEqual(HotkeySpec.keyCode(for: "Escape"), 53)
        XCTAssertNil(HotkeySpec.keyCode(for: "nope"))
        XCTAssertEqual(HotkeySpec.symbols(for: HotkeySpec.option), "⌥")
        XCTAssertEqual(HotkeySpec.symbols(for: HotkeySpec.control | HotkeySpec.command), "⌃⌘")
        XCTAssertEqual(HotkeySpec.symbols(for: 0), "")
        // Every key the switcher registers while it's open has a code.
        for key in SwitcherKey.allCases { XCTAssertNotNil(HotkeySpec.keyCode(for: key.key.name), key.rawValue) }
    }

    func testSettingsFromConfig() {
        XCTAssertEqual(WindowSwitcherSettings.fromConfig(data: nil), WindowSwitcherSettings())
        let data = Data(#"{"mac_switcher_previews": false, "mac_switcher_offscreen": false, "mac_switcher_delay_ms": 5000}"#.utf8)
        let settings = WindowSwitcherSettings.fromConfig(data: data)
        XCTAssertFalse(settings.previews)
        XCTAssertFalse(settings.includeOffScreen)
        XCTAssertEqual(settings.delay, 1)
    }
}
