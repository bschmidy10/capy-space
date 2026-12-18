import XCTest
@testable import CapyCore

final class WidgetSnapshotTests: XCTestCase {
    private var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "America/New_York")!
        return calendar
    }
    // Thursday, December 17, 2026, 9:30 AM in New York.
    private let now = Date(timeIntervalSince1970: 1_797_517_800)

    private let briefing: [String: Any] = [
        "hello": "Good morning, Brendan", "locked": false,
        "intro": "Your design review is at 11, and it may rain later.",
        "cards": [["type": "news", "items": []],
                  ["type": "weather", "temp": 41, "deg": "°", "cond": "Cloudy", "days": [["hi": 47, "lo": 35]]]],
        "reminders": [["id": 1, "text": "Reminder: Send the invoice"], ["id": 2, "text": "  "]],
    ]

    private func meeting(_ title: String, _ startMinutes: Double, _ minutes: Double = 30) -> WidgetSnapshot.Meeting {
        WidgetSnapshot.Meeting(title: title, start: now.addingTimeInterval(startMinutes * 60),
                               end: now.addingTimeInterval((startMinutes + minutes) * 60))
    }

    func testBuildsTheBriefingMeetingsAndMoments() {
        let timeline: [[String: Any]] = [
            ["id": 9, "ts": 1_797_517_500.5, "app": "Safari", "title": "Invoice · GitHub"],
            ["id": 8, "ts": 1_797_517_400.0, "app": "Safari", "title": "Invoice · GitHub"],
            ["id": 7, "ts": 1_797_517_300.0, "app": "Notes.exe", "title": ""],
            ["id": "bad", "ts": 1],
        ]
        let meetings = [meeting("Done", -90), meeting("Design review", 90), meeting("Standup", -10),
                        meeting("Day after tomorrow", 60 * 48)]
        let snapshot = WidgetSnapshot.make(briefing: briefing, timeline: timeline, meetings: meetings,
                                           calendar: .granted, locked: false, now: now, calendarForDates: calendar)
        XCTAssertEqual(snapshot.greeting, "Good morning, Brendan")
        XCTAssertTrue(snapshot.date.contains("December") && snapshot.date.contains("17"), snapshot.date)
        XCTAssertEqual(snapshot.summary, "Your design review is at 11, and it may rain later.")
        XCTAssertEqual(snapshot.weather, "41° cloudy, high 47°")
        XCTAssertEqual(snapshot.reminders, ["Send the invoice"])
        XCTAssertEqual(snapshot.meetings.map(\.title), ["Standup", "Design review"])
        XCTAssertEqual(snapshot.nextMeeting(at: now)?.title, "Standup")
        XCTAssertEqual(snapshot.moments.map(\.id), [9, 7])
        XCTAssertEqual(snapshot.moments.last?.title, "Notes")
        XCTAssertFalse(snapshot.isStale(at: now.addingTimeInterval(3600)))
        XCTAssertTrue(snapshot.isStale(at: now.addingTimeInterval(3 * 3600)))
    }

    func testLockedKeepsOnlyThePublicParts() {
        for (hubLocked, briefingLocked) in [(true, false), (false, true)] {
            var reply = briefing
            reply["locked"] = briefingLocked
            let snapshot = WidgetSnapshot.make(briefing: reply, timeline: [["id": 1, "ts": 1.0, "app": "A", "title": "T"]],
                                               meetings: [meeting("Private", 30)], calendar: .granted,
                                               locked: hubLocked, now: now, calendarForDates: calendar)
            XCTAssertTrue(snapshot.locked)
            XCTAssertEqual(snapshot.weather, "41° cloudy, high 47°")
            XCTAssertEqual(snapshot.summary, "")
            XCTAssertTrue(snapshot.reminders.isEmpty && snapshot.meetings.isEmpty && snapshot.moments.isEmpty)
        }
    }

    func testWithoutTheHubTheWidgetStillGreets() {
        let snapshot = WidgetSnapshot.make(briefing: nil, timeline: nil, meetings: [], calendar: .notAsked,
                                           locked: false, now: now.addingTimeInterval(9 * 3600), calendarForDates: calendar)
        XCTAssertEqual(snapshot.greeting, "Good evening")
        XCTAssertNil(snapshot.weather)
        XCTAssertEqual(snapshot.calendar, .notAsked)
    }

    func testRoundTripsThroughTheSharedFile() throws {
        let snapshot = WidgetSnapshot.make(briefing: briefing, timeline: [], meetings: [meeting("A", 5)],
                                           calendar: .granted, locked: false, now: now, calendarForDates: calendar)
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".json")
        defer { try? FileManager.default.removeItem(at: url) }
        try WidgetSnapshot.encoder().encode(snapshot).write(to: url)
        XCTAssertEqual(WidgetSnapshot.read(from: url), snapshot)
        try Data("{".utf8).write(to: url)
        XCTAssertNil(WidgetSnapshot.read(from: url))
    }

    func testLongTextIsClipped() {
        let long = String(repeating: "word ", count: 100)
        let meetings = WidgetSnapshot.upcoming([WidgetSnapshot.Meeting(title: long, start: now, end: now.addingTimeInterval(60),
                                                                       location: "")], now: now)
        XCTAssertLessThanOrEqual(meetings[0].title.count, 80)
        XCTAssertTrue(meetings[0].title.hasSuffix("…"))
        XCTAssertNil(meetings[0].location)
    }

    func testWidgetLinksOpenOnlyCapyPages() {
        XCTAssertEqual(WidgetLink.url(view: "timeline").absoluteString, "capy://open/timeline")
        XCTAssertEqual(WidgetLink.url(view: "settings").absoluteString, "capy://open/home")
        XCTAssertEqual(WidgetLink.view(from: "capy://open/meetings"), "meetings")
        XCTAssertEqual(WidgetLink.view(from: "CAPY://open/Timeline"), "timeline")
        XCTAssertNil(WidgetLink.view(from: "capy://open/prefs"))
        XCTAssertNil(WidgetLink.view(from: "capy://open/home?x=1"))
        XCTAssertNil(WidgetLink.view(from: "capy:what did I do today"))
        XCTAssertNil(WidgetLink.view(from: "myrecall://open/home"))
    }
}
