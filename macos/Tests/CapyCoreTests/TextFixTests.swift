import XCTest
@testable import CapyCore

final class TextFixTests: XCTestCase {
    func testNothingTypedListsEverythingWithFixFirst() {
        XCTAssertEqual(TextFixAction.matching("  "), TextFixAction.all)
        XCTAssertEqual(TextFixAction.all.first?.id, "fix")
        XCTAssertEqual(TextFixAction.all.filter { $0.id == "translate" }.map(\.language), TextFixAction.languages)
    }

    func testTypingNarrowsAndAlwaysOffersTheWordsAsAnInstruction() {
        XCTAssertEqual(TextFixAction.matching("span").map(\.title), ["Translate to Spanish", "“span”"])
        XCTAssertEqual(TextFixAction.matching("Proof").first?.id, "fix")
        let own = TextFixAction.matching("turn into bullet points")
        XCTAssertEqual(own.map(\.id), ["custom"])
        XCTAssertEqual(own[0].instruction, "turn into bullet points")
    }

    func testRequestAndWhatReturnDoes() {
        let spanish = TextFixAction.matching("spanish")[0]
        let body = spanish.body(text: "Hi")
        XCTAssertEqual(body["action"] as? String, "translate")
        XCTAssertEqual(body["language"] as? String, "Spanish")
        XCTAssertEqual(body["text"] as? String, "Hi")
        XCTAssertTrue(spanish.replaces)
        XCTAssertEqual(TextFixAction.matching("draft a reply").dropLast().map(\.id), ["reply_yes", "reply_no", "reply_later"])
        XCTAssertFalse(TextFixAction.matching("reply")[0].replaces)
        XCTAssertFalse(TextFixAction.matching("tldr")[0].replaces)
        XCTAssertEqual(TextFixAction.matching("spreadsheet")[0].id, "table")
    }

    func testExcerptIsOneShortLine() {
        XCTAssertEqual(TextFixAction.excerpt(" a\n\n b "), "a b")
        XCTAssertEqual(TextFixAction.excerpt("abcdef", limit: 3), "abc…")
    }
}
