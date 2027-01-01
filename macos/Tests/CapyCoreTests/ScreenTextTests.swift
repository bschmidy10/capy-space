import XCTest
@testable import CapyCore

final class ScreenTextTests: XCTestCase {
    private func line(_ text: String, x: CGFloat, y: CGFloat, height: CGFloat = 20) -> ScreenLine {
        var cursor = x
        let words = text.split(separator: " ").map { word -> ScreenWord in
            let width = CGFloat(word.count) * 10
            defer { cursor += width + 6 }
            return ScreenWord(text: String(word), box: CGRect(x: cursor, y: y, width: width, height: height))
        }
        return ScreenLine(text: text, words: words)
    }

    func testTableFromCellsAndFromWholeRows() {
        let lines = [
            line("Price list for this week", x: 0, y: 0),
            line("Item", x: 0, y: 40), line("Price", x: 200, y: 42),
            line("Green tea", x: 0, y: 80), line("$3", x: 230, y: 80),
            ScreenLine(text: "Cake $4", words: [  // read as one line, with a wide gap
                ScreenWord(text: "Cake", box: CGRect(x: 0, y: 120, width: 40, height: 20)),
                ScreenWord(text: "$4", box: CGRect(x: 230, y: 120, width: 20, height: 20)),
            ]),
            line("(sliced)", x: 0, y: 150),
            line("Total", x: 0, y: 190), line("$7", x: 230, y: 190),
        ]
        XCTAssertEqual(ScreenText.table(lines), [["Item", "Price"], ["Green tea", "$3"], ["Cake", "$4"], ["(sliced)", ""], ["Total", "$7"]])
    }

    func testReadingKeepsATablesRowsTogether() {
        let table = [
            line("Price", x: 400, y: 39), line("Item", x: 0, y: 41),
            line("$20", x: 400, y: 80), line("Garden rakes", x: 0, y: 80),
            line("$35", x: 400, y: 120), line("Shovels", x: 0, y: 120),
        ]
        XCTAssertEqual(ScreenText.reading([line("Spring order", x: 0, y: 0)] + table + [line("Thank you", x: 0, y: 200)]),
                       "Spring order\n\nItem\tPrice\nGarden rakes\t$20\nShovels\t$35\n\nThank you")
        // Two columns of writing stay two columns.
        let prose = [
            line("The garden opens in early", x: 0, y: 0), line("Tickets are sold at the", x: 400, y: 0),
            line("spring and closes when it", x: 0, y: 25), line("gate and in the shop", x: 400, y: 25),
        ]
        XCTAssertEqual(ScreenText.reading(prose), "The garden opens in early\nspring and closes when it\n\nTickets are sold at the\ngate and in the shop")
        XCTAssertEqual(ScreenText.reading([]), "")
    }

    func testAMissedNumberIsLookedForAndPutBack() throws {
        let lines = [
            line("Item", x: 0, y: 0), line("Count", x: 200, y: 0), line("Price", x: 400, y: 0),
            line("Rakes", x: 0, y: 40), line("$20", x: 400, y: 40),
            line("Shovels", x: 0, y: 80), line("12", x: 200, y: 80), line("$35", x: 400, y: 80),
        ]
        let gap = try XCTUnwrap(ScreenText.gaps(lines).first)
        XCTAssertEqual(ScreenText.gaps(lines).count, 1)
        XCTAssertTrue(gap.contains(CGRect(x: 200, y: 40, width: 50, height: 20)))
        XCTAssertTrue(gap.minX > 70 && gap.maxX < 400)
        let three = ScreenWord(text: "3", box: CGRect(x: 200, y: 41, width: 10, height: 18))
        let filled = ScreenText.adding(three, to: lines)
        XCTAssertEqual(filled.map(\.text), ["Item", "Count", "Price", "Rakes", "3", "$20", "Shovels", "12", "$35"])
        XCTAssertEqual(ScreenText.table(filled)?[1], ["Rakes", "3", "$20"])
        // The same when the row was read as one line.
        let row = ScreenLine(text: "Rakes $20", words: lines[3].words + lines[4].words)
        XCTAssertEqual(ScreenText.adding(three, to: [row]).map(\.text), ["Rakes 3 $20"])
    }

    func testAnEmptyCellAmongWordsIsLeftAlone() {
        let lines = [
            line("Item", x: 0, y: 0), line("Note", x: 200, y: 0), line("Price", x: 400, y: 0),
            line("Rakes", x: 0, y: 40), line("$20", x: 400, y: 40),
            line("Shovels", x: 0, y: 80), line("steel", x: 200, y: 80), line("$35", x: 400, y: 80),
        ]
        XCTAssertEqual(ScreenText.gaps(lines), [])
        XCTAssertTrue(["3", "$4.50", "-12", "80%", "1,200"].allSatisfy(ScreenText.isNumber))
        XCTAssertFalse(["", "O", "|", "3a", "$"].contains(where: ScreenText.isNumber))
    }

    func testOrdinaryTextIsNotATable() {
        XCTAssertNil(ScreenText.table([]))
        XCTAssertNil(ScreenText.table([line("Dear all", x: 0, y: 0), line("thanks for coming", x: 0, y: 30)]))
        XCTAssertNil(ScreenText.table([line("Left", x: 0, y: 0), line("Right", x: 300, y: 0), line("one line under", x: 0, y: 30)]))
    }

    func testParagraphLinesMergeAndColumnsStayApart() {
        let lines = [
            line("second line here", x: 100, y: 125),
            line("First line of a paragraph", x: 100, y: 100),
            line("Sidebar", x: 900, y: 100),
            line("Far below", x: 100, y: 400),
        ]
        let blocks = ScreenText.blocks(lines)
        XCTAssertEqual(blocks.map(\.text), ["First line of a paragraph\nsecond line here", "Sidebar", "Far below"])
        XCTAssertEqual(blocks[0].box.minY, 100)
        XCTAssertEqual(blocks[0].box.maxY, 145)
    }

    func testTextInRectUsesWordCentres() {
        let lines = [line("alpha beta gamma", x: 0, y: 0), line("delta epsilon", x: 0, y: 30)]
        // alpha: 0-50, beta: 56-96, gamma: 102-152; delta: 0-50, epsilon: 56-126
        XCTAssertEqual(ScreenText.text(in: CGRect(x: 40, y: -5, width: 70, height: 60), lines: lines), "beta\nepsilon")
        XCTAssertEqual(ScreenText.text(in: CGRect(x: 500, y: 500, width: 10, height: 10), lines: lines), "")
    }

    func testBlockAtPrefersTheSmallest() {
        let big = TextBlock(lines: [], box: CGRect(x: 0, y: 0, width: 500, height: 500))
        let small = TextBlock(lines: [], box: CGRect(x: 10, y: 10, width: 40, height: 20))
        XCTAssertEqual(ScreenText.block(at: CGPoint(x: 20, y: 20), in: [big, small]), 1)
        XCTAssertEqual(ScreenText.block(at: CGPoint(x: 300, y: 300), in: [big, small]), 0)
        XCTAssertNil(ScreenText.block(at: CGPoint(x: 900, y: 900), in: [big, small]))
    }

    func testEntities() {
        let text = "See https://example.com/a, www.apple.com and mail ana.b+x@example.org. Again https://example.com/a"
        XCTAssertEqual(ScreenText.entities(in: text).map(\.label),
                       ["Open example.com", "Open www.apple.com", "Email ana.b+x@example.org"])
        XCTAssertEqual(ScreenText.entities(in: text).first?.url?.absoluteString, "https://example.com/a")
        XCTAssertEqual(ScreenText.entities(in: "javascript:alert(1) nothing here"), [])
    }

    func testClickToDoHotkey() {
        XCTAssertNil(HotkeySpec.clickToDoFromConfig(data: nil))  // opt-in
        XCTAssertEqual(HotkeySpec.clickToDoFromConfig(data: Data(#"{"mac_clicktodo_hotkey": "ctrl+option+q"}"#.utf8))?.description, "⌃⌥Q")
        XCTAssertNil(HotkeySpec.clickToDoFromConfig(data: Data(#"{"clicktodo": false}"#.utf8)))
        XCTAssertNil(HotkeySpec.clickToDoFromConfig(data: Data(#"{"mac_clicktodo_hotkey": "off"}"#.utf8)))
        XCTAssertEqual(HotkeySpec.clickToDoFromConfig(data: Data(#"{"mac_clicktodo_hotkey": "cmd+shift+2"}"#.utf8))?.description, "⇧⌘2")
        XCTAssertEqual(OverlayCommand("clicktodo")?.verb, .clickToDo)
        XCTAssertNil(OverlayCommand("clicktodo home"))
    }
}
