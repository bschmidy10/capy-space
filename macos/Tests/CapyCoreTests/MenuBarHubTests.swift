import XCTest
@testable import CapyCore

final class MenuBarHubTests: XCTestCase {
    private let reply: [String: Any] = ["platform": "mac", "tools": [
        ["id": "launcher", "name": "Launcher", "on": true, "label": "⌃⌥Space", "page": "", "order": 5],
        ["id": "clipboard", "name": "Clipboard", "on": true, "label": "⌃⌥V", "page": "clipboard", "order": 10],
        ["id": "snippets", "name": "Text snippets", "summary": "Type ;sig.", "on": true, "label": "Off", "page": "snippets", "order": 30],
        ["id": "screenshot", "name": "Screenshot", "summary": "Capture.", "on": true, "label": "⌃⌥S", "page": "", "order": 40],
        ["id": "dropshelf", "name": "Drop shelf", "on": false, "label": "Off", "page": "", "order": 80],
        ["id": "new-tool", "name": "Brand new tool", "summary": "Does a thing.", "on": true, "label": "⌃⌥N", "order": 99],
        ["id": "Bad Id", "name": "Broken", "on": true],
        "junk",
    ] as [Any]]

    func testToolTilesFollowTheRegistry() throws {
        let rows = try XCTUnwrap(MenuBarHub.toolRows(reply))
        let tiles = MenuBarHub.toolTiles(rows)
        // The clipboard and launcher have their own places in the hub; switched-off and malformed tools are left out.
        XCTAssertEqual(tiles.map(\.id), ["snippets", "screenshot", "new-tool"])
        XCTAssertEqual(tiles[0].title, "Snippets")
        XCTAssertEqual(tiles[0].shortcut, "")
        XCTAssertEqual(tiles[0].page, "snippets")
        XCTAssertEqual(tiles[1].shortcut, "⌃⌥S")
        XCTAssertEqual(tiles[1].tooltip, "Screenshot  ⌃⌥S\nCapture.")
        // A tool added to the registry later shows up with its own name and a generic icon.
        XCTAssertEqual(tiles[2].title, "Brand new tool")
        XCTAssertEqual(tiles[2].symbol, MenuBarHub.fallbackSymbol)
        XCTAssertEqual(tiles[2].action, .tool("new-tool"))
        XCTAssertNil(MenuBarHub.toolRows(nil))
        XCTAssertNil(MenuBarHub.toolRows(["error": "locked"]))
    }

    func testCoreTilesSitBetweenToolsByOrder() throws {
        let rows = try XCTUnwrap(MenuBarHub.toolRows(reply))
        let core = MenuBarHub.coreTiles(clickToDo: HotkeySpec("ctrl+option+q"), captions: nil)
        let tiles = MenuBarHub.tiles(tools: rows, core: core)
        // Screen history has its own switch row in the popover, so its tile is in the menu's Tools list only.
        XCTAssertEqual(tiles.map(\.id), ["clicktodo", "snippets", "screenshot", "captions", "meetings", "create", "new-tool"])
        XCTAssertEqual(tiles[0].shortcut, "⌃⌥Q")
        XCTAssertEqual(tiles[3].shortcut, "")
        XCTAssertEqual(tiles[3].title, "Live captions")
        XCTAssertEqual(tiles[3].name, "Live captions")
        let menu = MenuBarHub.tiles(tools: rows, core: core, includeMenuOnly: true)
        XCTAssertTrue(menu.contains { $0.id == "history" && $0.name == "Screen history" })
        // Click to Do switched off has no tile.
        XCTAssertFalse(MenuBarHub.coreTiles(clickToDo: nil, captions: nil).contains { $0.id == "clicktodo" })
    }

    func testKnownToolsFillTheGridBeforeTheServiceAnswers() {
        let tiles = MenuBarHub.tiles(tools: MenuBarHub.knownTools,
                                     core: MenuBarHub.coreTiles(clickToDo: HotkeySpec("ctrl+option+q"), captions: HotkeySpec("ctrl+option+l")))
        XCTAssertEqual(tiles.count, 11)
        XCTAssertFalse(tiles.contains { $0.id == "app-uninstaller" })  // rarely used: in the menu only
        XCTAssertFalse(tiles.contains { $0.id == "history" })
        let menu = MenuBarHub.tiles(tools: MenuBarHub.knownTools, core: [], includeMenuOnly: true)
        XCTAssertEqual(menu.last?.id, "app-uninstaller")
        XCTAssertEqual(menu.last?.name, "Uninstall apps")
        let grid = MenuBarHub.grid(tiles)
        XCTAssertEqual(grid.map(\.count), [4, 4, 3])
        XCTAssertEqual(MenuBarHub.grid(Array(tiles.prefix(5))).map(\.count), [4, 1])
        XCTAssertTrue(MenuBarHub.grid([]).isEmpty)
        for tile in tiles {
            XCTAssertNotEqual(tile.symbol, MenuBarHub.fallbackSymbol, tile.id)
            // Two lines under a 74 pt tile at 11 pt, without truncating.
            XCTAssertLessThanOrEqual(tile.title.count, 22, tile.id)
            XCTAssertEqual(tile.title, tile.name, tile.id)
        }
    }

    func testCanonicalNames() {
        let names = Dictionary(uniqueKeysWithValues: MenuBarHub.tiles(
            tools: MenuBarHub.knownTools, core: MenuBarHub.coreTiles(clickToDo: HotkeySpec("ctrl+option+q"), captions: nil),
            includeMenuOnly: true).map { ($0.id, $0.name) })
        XCTAssertEqual(names["meetings"], "Meeting notes")
        XCTAssertEqual(names["create"], "Image Creator")
        XCTAssertEqual(names["history"], "Screen history")
        XCTAssertEqual(names["filefix"], "Quick file fixes")
        XCTAssertEqual(names["scrollshot"], "Scrolling screenshot")
        XCTAssertEqual(names["snap"], "Window layouts")
        XCTAssertEqual(names["snippets"], "Snippets")  // the Toolbox calls it "Text snippets"
        XCTAssertEqual(names["app-uninstaller"], "Uninstall apps")
        XCTAssertEqual(names["captions"], "Live captions")
        // Sentence case: only the first word is capitalized (Image Creator and Click to Do are product names).
        for (id, name) in names where id != "create" && id != "clicktodo" {
            XCTAssertEqual(name.dropFirst(), name.dropFirst().lowercased()[...], id)
        }
    }

    func testCacheRoundTripKeepsOnlyWhatTheGridReads() throws {
        let rows: [[String: Any]] = [["id": "snippets", "name": "Text snippets", "on": true, "label": "Off", "order": 30,
                                      "commands": [["id": "x"]], "shortcuts": []]]
        let data = try XCTUnwrap(MenuBarHub.encodeCache(rows))
        let back = try XCTUnwrap(MenuBarHub.decodeCache(data))
        XCTAssertEqual(back.count, 1)
        XCTAssertNil(back[0]["commands"])
        XCTAssertEqual(MenuBarHub.toolTiles(back), MenuBarHub.toolTiles(rows))
        XCTAssertNil(MenuBarHub.decodeCache(nil))
        XCTAssertNil(MenuBarHub.decodeCache(Data("[]".utf8)))
        XCTAssertNil(MenuBarHub.decodeCache(Data("nope".utf8)))
    }

    func testKeepAwakeStatus() {
        let now = Date(timeIntervalSince1970: 1_000)
        let format: (Date) -> String = { "t\(Int($0.timeIntervalSince1970))" }
        XCTAssertNil(MenuBarHub.keepAwakeStatus(nil, now: now, format: format))
        XCTAssertNil(MenuBarHub.keepAwakeStatus(["active": false], now: now, format: format))
        XCTAssertEqual(MenuBarHub.keepAwakeStatus(["active": true, "manual": ["until": 0]], now: now, format: format), "On")
        XCTAssertEqual(MenuBarHub.keepAwakeStatus(["active": true, "manual": ["until": 4_600]], now: now, format: format), "Until t4600")
        XCTAssertEqual(MenuBarHub.keepAwakeStatus(["active": true, "manual": NSNull()], now: now, format: format), "By a rule")
    }

    func testMenuBarLinks() {
        XCTAssertEqual(MenuBarHub.linkMode(from: "capy://menubar"), "hub")
        XCTAssertEqual(MenuBarHub.linkMode(from: "capy://menubar/"), "hub")
        XCTAssertEqual(MenuBarHub.linkMode(from: "CAPY://MenuBar/Clipboard"), "clipboard")
        XCTAssertNil(MenuBarHub.linkMode(from: "capy://menubar/other"))
        XCTAssertNil(MenuBarHub.linkMode(from: "capy://menubar?x=1"))
        XCTAssertNil(MenuBarHub.linkMode(from: "capy://open/home"))
        XCTAssertNil(MenuBarHub.linkMode(from: "https://menubar"))
    }
}
