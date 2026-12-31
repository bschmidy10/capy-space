import XCTest
@testable import CapyCore

final class ClipboardMenuTests: XCTestCase {
    func testSnippetSuggestion() {
        let offer = ClipboardMenu.Suggestion(json: ["id": 4, "text": "1 Main Street\nSpringfield", "copies": 3])
        XCTAssertEqual(offer?.question, "You’ve copied “1 Main Street” 3 times. Keep it as a snippet?")
        XCTAssertNil(ClipboardMenu.Suggestion(json: nil))
        XCTAssertNil(ClipboardMenu.Suggestion(json: ["id": 0, "text": "x", "copies": 3]))
    }

    func testWordsToWorkWithAndTheSnippetNote() {
        let now = Date()
        XCTAssertEqual(ClipboardEntry(id: 1, date: now, text: "Hi").words, "Hi")
        XCTAssertEqual(ClipboardEntry(id: 1, date: now, text: "Image · 8 × 8", kind: .image, imageText: "Total").words, "Total")
        XCTAssertNil(ClipboardEntry(id: 1, date: now, text: "Image · 8 × 8", kind: .image).words)
        XCTAssertNil(ClipboardEntry(id: 1, date: now, text: "/tmp/a", kind: .files).words)
        XCTAssertEqual(ClipboardMenu.snippetNote(from: ["typed": ";home", "new": true, "on": true]),
                       "Saved as a snippet. Type ;home in any app to insert it.")
        XCTAssertTrue(ClipboardMenu.snippetNote(from: ["typed": ";home", "new": false, "on": false]).contains("Turn on Snippets"))
        XCTAssertEqual(ClipboardMenu.snippetNote(from: ["error": "No."]), "No.")
    }

    func testParsesManagerReplyAndSkipsBadRows() throws {
        let reply: [String: Any] = [
            "items": [
                ["id": 7, "ts": 1_700_000_000.5, "app": "Safari", "text": "hello", "pinned": true, "kind": "text", "pin_key": "a"] as [String: Any],
                ["id": 8, "ts": 1_700_000_100, "app": NSNull(), "text": "Image · 800 × 600", "pinned": false, "kind": "image"] as [String: Any],
                ["id": 7, "ts": 1, "text": "duplicate", "kind": "text"] as [String: Any],
                ["id": 0, "text": "bad id", "kind": "text"] as [String: Any],
                ["id": 9, "text": "unknown kind", "kind": "video"] as [String: Any],
                "not a row",
            ] as [Any],
            "more": false,
            "capture": ["history": true, "images": false, "reason": ""] as [String: Any],
        ]
        let page = try XCTUnwrap(ClipboardMenu.page(from: reply))
        XCTAssertEqual(page.entries.map(\.id), [7, 8])
        XCTAssertEqual(page.entries[0].app, "Safari")
        XCTAssertTrue(page.entries[0].pinned)
        XCTAssertEqual(page.entries[1].kind, .image)
        XCTAssertEqual(page.entries[1].app, "")
        XCTAssertEqual(page.entries[1].title, "Image · 800 × 600")
        XCTAssertFalse(page.imagesOn)
        XCTAssertTrue(page.historyOn)
        XCTAssertNil(ClipboardMenu.page(from: ["locked": true]))
        XCTAssertNil(ClipboardMenu.page(from: nil))
    }

    func testPinKeyFollowsClipAndRequiresAPin() {
        let clip: [String: Any] = ["id": 3, "kind": "text", "pinned": true, "pin_key": "x"]
        XCTAssertEqual(ClipboardEntry(json: clip)?.pinKey, "x")
        let photo = clip.merging(["kind": "image", "image_text": "Demo note", "pin_key": "/"]) { _, value in value }
        XCTAssertEqual(ClipboardEntry(json: photo)?.pinKey, "/")
        XCTAssertEqual(ClipboardEntry(json: photo)?.imageText, "Demo note")
        XCTAssertNil(ClipboardEntry(json: clip.merging(["pinned": false]) { _, v in v })?.pinKey)
        XCTAssertNil(ClipboardEntry(json: clip.merging(["pin_key": "ab"]) { _, v in v })?.pinKey)
    }

    func testSearchPathEncodesTheQuery() {
        XCTAssertEqual(ClipboardMenu.path(query: ""), "/api/clips/manager?limit=40")
        XCTAssertEqual(ClipboardMenu.path(query: "  "), "/api/clips/manager?limit=40")
        XCTAssertEqual(ClipboardMenu.path(query: "a+b & c", limit: 5), "/api/clips/manager?q=a%2Bb%20%26%20c&limit=5")
        XCTAssertEqual(ClipboardMenu.path(query: "x", limit: 999), "/api/clips/manager?q=x&limit=200")
        let long = ClipboardMenu.path(query: String(repeating: "z", count: 400))
        XCTAssertEqual(long.filter { $0 == "z" }.count, ClipboardMenu.maxQuery)
        XCTAssertEqual(ClipboardMenu.copyPath(12), "/api/clips/12/copy")
        XCTAssertEqual(ClipboardMenu.imagePath(12), "/api/clips/12/image")
    }

    func testTitles() {
        let date = Date(timeIntervalSince1970: 0)
        XCTAssertEqual(ClipboardEntry(id: 1, date: date, text: "\n\n  first   line \nsecond").title, "first line")
        XCTAssertEqual(ClipboardMenu.preview(String(repeating: "a", count: 200), limit: 10), "aaaaaaaaa…")
        XCTAssertEqual(ClipboardEntry(id: 1, date: date, text: "/Users/me/Desktop/report.pdf", kind: .files).title, "report.pdf")
        XCTAssertEqual(ClipboardEntry(id: 1, date: date, text: "/a/one.txt\n/a/two.txt\n/a/three.txt", kind: .files).title,
                       "one.txt + 2 more")
        XCTAssertEqual(ClipboardEntry(id: 1, date: date, text: "", kind: .image).title, "Image")
    }

    func testAges() {
        let now = Date(timeIntervalSince1970: 10_000_000)
        XCTAssertEqual(ClipboardMenu.age(of: now.addingTimeInterval(-5), now: now), "now")
        XCTAssertEqual(ClipboardMenu.age(of: now.addingTimeInterval(5), now: now), "now")
        XCTAssertEqual(ClipboardMenu.age(of: now.addingTimeInterval(-125), now: now), "2m")
        XCTAssertEqual(ClipboardMenu.age(of: now.addingTimeInterval(-3 * 3600), now: now), "3h")
        XCTAssertEqual(ClipboardMenu.age(of: now.addingTimeInterval(-2 * 86400), now: now), "2d")
        XCTAssertEqual(ClipboardMenu.age(of: now.addingTimeInterval(-14 * 86400), now: now), "2w")
        XCTAssertEqual(ClipboardMenu.age(of: now.addingTimeInterval(-60), now: now, spoken: true), "1 minute ago")
        XCTAssertEqual(ClipboardMenu.age(of: now.addingTimeInterval(-7200), now: now, spoken: true), "2 hours ago")
        XCTAssertFalse(ClipboardMenu.age(of: now.addingTimeInterval(-90 * 86400), now: now).isEmpty)
    }

    func testAccessibilityLabel() {
        let now = Date(timeIntervalSince1970: 1000)
        let entry = ClipboardEntry(id: 1, date: now, app: "Notes", text: "milk", pinned: true)
        XCTAssertEqual(entry.accessibilityLabel(now: now), "Pinned, milk, from Notes, just now")
        let files = ClipboardEntry(id: 2, date: now, text: "/x/a.png", kind: .files)
        XCTAssertEqual(files.accessibilityLabel(now: now), "Files, a.png, just now")
    }

    func testShortcutsAndSelection() {
        XCTAssertEqual(ClipboardMenu.shortcutRow(for: "1", count: 5), 0)
        XCTAssertEqual(ClipboardMenu.shortcutRow(for: "5", count: 5), 4)
        XCTAssertNil(ClipboardMenu.shortcutRow(for: "6", count: 5))
        XCTAssertNil(ClipboardMenu.shortcutRow(for: "0", count: 20))
        XCTAssertNil(ClipboardMenu.shortcutRow(for: "a", count: 20))
        XCTAssertNil(ClipboardMenu.shortcutRow(for: "12", count: 20))
        XCTAssertEqual(ClipboardMenu.shortcutLabel(row: 0), "⌘1")
        XCTAssertNil(ClipboardMenu.shortcutLabel(row: 9))

        XCTAssertEqual(ClipboardMenu.move(nil, by: 1, count: 3), 0)
        XCTAssertEqual(ClipboardMenu.move(nil, by: -1, count: 3), 2)
        XCTAssertEqual(ClipboardMenu.move(0, by: -1, count: 3), 0)
        XCTAssertEqual(ClipboardMenu.move(2, by: 1, count: 3), 2)
        XCTAssertEqual(ClipboardMenu.move(1, by: 1, count: 3), 2)
        XCTAssertNil(ClipboardMenu.move(0, by: 1, count: 0))

        let date = Date()
        let entries = [ClipboardEntry(id: 4, date: date, text: "a"), ClipboardEntry(id: 9, date: date, text: "b")]
        XCTAssertEqual(ClipboardMenu.reselect(9, previous: 0, in: entries), 1)
        XCTAssertEqual(ClipboardMenu.reselect(5, previous: 7, in: entries), 1)
        XCTAssertEqual(ClipboardMenu.reselect(nil, previous: nil, in: entries), 0)
        XCTAssertNil(ClipboardMenu.reselect(4, previous: 0, in: []))
    }

    func testPickModifiers() {
        XCTAssertEqual(ClipboardMenu.pick(option: false, shift: false), .init(paste: false, plain: false))
        XCTAssertEqual(ClipboardMenu.pick(option: true, shift: false), .init(paste: true, plain: false))
        XCTAssertEqual(ClipboardMenu.pick(option: true, shift: true), .init(paste: true, plain: true))
    }

    func testNumberShortcutsPaste() {
        XCTAssertEqual(ClipboardMenu.numberPick(shift: false), .init(paste: true, plain: false))
        XCTAssertEqual(ClipboardMenu.numberPick(shift: true), .init(paste: true, plain: true))
    }

    func testPasteStack() {
        XCTAssertEqual(ClipboardMenu.toggled([], 4), [4])
        XCTAssertEqual(ClipboardMenu.toggled([4, 7], 9), [4, 7, 9])
        XCTAssertEqual(ClipboardMenu.toggled([4, 7, 9], 7), [4, 9])
        let full = (1...Int64(ClipboardMenu.stackLimit)).map { $0 }
        XCTAssertEqual(ClipboardMenu.toggled(full, 999), full)
        XCTAssertEqual(ClipboardMenu.stackIDs(from: ["ids": [3, 1]]), [3, 1])
        XCTAssertNil(ClipboardMenu.stackIDs(from: ["ids": [3, "x"]]))
        XCTAssertNil(ClipboardMenu.stackIDs(from: ["locked": true]))
        XCTAssertEqual(ClipboardMenu.nextID(from: ["id": 12, "remaining": 0]), 12)
        XCTAssertNil(ClipboardMenu.nextID(from: ["id": NSNull(), "remaining": 0]))
        XCTAssertNil(ClipboardMenu.nextID(from: nil))
    }

    func testReturnAsksOrCopies() {
        // A clip chosen with the arrow keys always wins.
        XCTAssertEqual(ClipboardMenu.returnAction(query: "flight", arrowed: 2, count: 3, asks: true), .pick(2))
        // Typed text with no clip chosen goes to Quick Ask in the hub...
        XCTAssertEqual(ClipboardMenu.returnAction(query: " flight times ", arrowed: nil, count: 3, asks: true),
                       .ask("flight times"))
        XCTAssertEqual(ClipboardMenu.returnAction(query: "flight", arrowed: nil, count: 0, asks: true), .ask("flight"))
        // ...and copies the best match in the clipboard-only popover.
        XCTAssertEqual(ClipboardMenu.returnAction(query: "flight", arrowed: nil, count: 3, asks: false), .pick(0))
        // An empty field copies the newest clip, as before.
        XCTAssertEqual(ClipboardMenu.returnAction(query: "", arrowed: nil, count: 3, asks: true), .pick(0))
        XCTAssertEqual(ClipboardMenu.returnAction(query: "  ", arrowed: nil, count: 0, asks: true), .nothing)
        // A stale row (the list shrank) is ignored.
        XCTAssertEqual(ClipboardMenu.returnAction(query: "", arrowed: 5, count: 2, asks: false), .pick(0))
    }

    func testDeletedClipStaysHiddenWhileUndoIsOffered() {
        let now = Date()
        let entries = [ClipboardEntry(id: 1, date: now, text: "a"), ClipboardEntry(id: 2, date: now, text: "b")]
        XCTAssertEqual(ClipboardMenu.hiding(2, from: entries).map(\.id), [1])
        XCTAssertEqual(ClipboardMenu.hiding(nil, from: entries), entries)
        XCTAssertEqual(ClipboardMenu.hiding(9, from: entries), entries)
    }
}
