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
