import XCTest
@testable import CapyCore

final class SnippetChoiceTests: XCTestCase {
    private let reply: [String: Any] = [
        "snippets": [
            ["id": "a", "trigger": ";sig", "name": "Email signature", "body": "Best,\nAlex", "enabled": true],
            ["id": "b", "trigger": ";home", "name": ";home", "body": "1 Main Street", "enabled": true],
            ["id": "c", "trigger": ";mtg", "name": "Follow-up", "enabled": true,
             "body": "Hi {field:Name=you}, {choice:When=today|later} {date:YYYY} {{ok}}"],
            ["id": "d", "trigger": ";off", "name": "Off", "body": "x", "enabled": false],
            ["id": "e", "trigger": "ref", "name": "Mail only", "body": "x", "enabled": true,
             "group": ["prefix": "/", "mode": "only", "apps": ["Mail"], "enabled": true] as [String: Any]],
        ] as [[String: Any]],
        "usage": ["b": [9, 100]],
    ]

    func testListsWhatCanRunHereMostUsedFirst() {
        let notes = SnippetChoice.list(from: reply, apps: ["Notes"])
        XCTAssertEqual(notes.map(\.trigger), [";home", ";sig", ";mtg"])
        XCTAssertEqual(notes[0].title, "1 Main Street")  // no name of its own: its text stands in
        XCTAssertEqual(notes[1].preview, "Best, Alex")
        XCTAssertEqual(notes[2].preview, "Hi [Name], [When] [date] {ok}")
        let mail = SnippetChoice.list(from: reply, apps: ["mail"])
        XCTAssertEqual(mail.last?.shortcut, "/ref")
        XCTAssertEqual(mail.last?.trigger, "ref")
        XCTAssertFalse(SnippetChoice.list(from: reply, apps: []).contains { $0.trigger == "ref" })
    }

    func testMatchingPutsTheObviousRowFirst() {
        let all = SnippetChoice.list(from: reply, apps: ["Notes"])
        XCTAssertEqual(SnippetChoice.matching("", in: all), all)
        XCTAssertEqual(SnippetChoice.matching("SIG", in: all).map(\.trigger), [";sig"])
        XCTAssertEqual(SnippetChoice.matching("alex email", in: all).map(\.trigger), [";sig"])
        XCTAssertEqual(SnippetChoice.matching("m", in: all).first?.trigger, ";mtg")  // before "1 Main Street"
        XCTAssertEqual(SnippetChoice.matching("zebra", in: all), [])
    }
}
