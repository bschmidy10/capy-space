import XCTest
@testable import CapyCore

final class SnippetMatcherTests: XCTestCase {
    private func type(_ text: String, into matcher: inout SnippetMatcher) -> [String] {
        text.compactMap { matcher.feed(String($0)) }
    }

    func testRichFormKindsAndSpaceDelimiter() {
        let reply: [String: Any] = ["fields": [
            ["name": "Details", "kind": "multiline"], ["name": "Due", "kind": "pickdate", "default": "2026-12-31"],
            ["name": "Extra", "kind": "optional", "default": "no"]
        ]]
        let controls = SnippetField.parse(reply)
        XCTAssertEqual(controls.map { $0.kind }, ["multiline", "pickdate", "optional"])
        XCTAssertEqual(controls[1].defaultValue, "2026-12-31")
        var matcher = SnippetMatcher(triggers: ["/hello "])
        XCTAssertEqual(type("/hello", into: &matcher), [])
        XCTAssertEqual(type(" ", into: &matcher), ["/hello "])
    }

    func testTriggerFiresOnItsLastCharacter() {
        var matcher = SnippetMatcher(triggers: [";sig", ";date"])
        XCTAssertEqual(type("Thanks;sig", into: &matcher), [";sig"])
        XCTAssertEqual(type(" ;dat", into: &matcher), [])
        XCTAssertEqual(matcher.feed("e"), ";date")
    }

    func testWordTriggersOnlyFireAtTheStartOfAWord() {
        var matcher = SnippetMatcher(triggers: ["btw"])
        XCTAssertEqual(type("abtw", into: &matcher), [])
        XCTAssertEqual(type(" btw", into: &matcher), ["btw"])
        XCTAssertEqual(type("btw", into: &matcher), ["btw"])
    }

    func testBackspaceAndControlKeysKeepTheBufferHonest() {
        var matcher = SnippetMatcher(triggers: [";sig"])
        XCTAssertEqual(type(";sx", into: &matcher), [])
        matcher.backspace()
        XCTAssertEqual(type("ig", into: &matcher), [";sig"])  // the typo was fixed, so ";sig" is what's on screen
        matcher.reset()
        XCTAssertEqual(type(";si", into: &matcher), [])
        XCTAssertNil(matcher.feed("\r"))
        XCTAssertEqual(type("g", into: &matcher), [])
    }

    func testBackspaceRemovesOneCharacter() {
        var matcher = SnippetMatcher(triggers: [";ok"])
        XCTAssertEqual(type(";ox", into: &matcher), [])
        matcher.backspace()
        XCTAssertEqual(matcher.feed("k"), ";ok")
    }

    func testNoTriggersMeansNoWork() {
        var matcher = SnippetMatcher()
        XCTAssertTrue(matcher.isEmpty)
        XCTAssertNil(matcher.feed(";"))
    }

    func testTypingChunksNeverSplitACharacter() {
        let family = "👨‍👩‍👧"
        let chunks = SnippetMatcher.typingChunks(String(repeating: "a", count: 18) + family + "b")
        XCTAssertEqual(chunks.joined(), String(repeating: "a", count: 18) + family + "b")
        XCTAssertTrue(chunks.allSatisfy { $0.utf16.count <= 20 })
        XCTAssertEqual(chunks.first, String(repeating: "a", count: 18))
    }

    func testLongOrMultilineTextIsPasted() {
        XCTAssertFalse(SnippetMatcher.shouldPaste("Best, Bo"))
        XCTAssertTrue(SnippetMatcher.shouldPaste("Best,\nBo"))
        XCTAssertTrue(SnippetMatcher.shouldPaste(String(repeating: "x", count: 201)))
    }

    func testFieldsComeFromTheExpandReply() {
        let reply: [String: Any] = ["status": "fields", "fields": [
            ["name": "Name", "default": "Bo"], ["name": "When", "options": ["today", "yesterday"]], ["name": ""],
        ]]
        XCTAssertEqual(SnippetField.parse(reply), [
            SnippetField(name: "Name", defaultValue: "Bo"),
            SnippetField(name: "When", options: ["today", "yesterday"]),
        ])
    }
}
