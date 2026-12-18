import XCTest
@testable import CapyCore

final class CalendarEventDraftTests: XCTestCase {
    private let utc = TimeZone(identifier: "UTC")!

    func testParsesTheServersLocalTimesAndDefaultsTheEnd() throws {
        let event = try XCTUnwrap(CalendarEventDraft(json: ["title": " Dentist ", "start": "2026-12-18T09:30",
                                                            "end": NSNull(), "location": "Main St"], timeZone: utc))
        XCTAssertEqual(event.title, "Dentist")
        XCTAssertEqual(event.start, Date(timeIntervalSince1970: 1_797_586_200))
        XCTAssertEqual(event.end.timeIntervalSince(event.start), 3600)
        XCTAssertEqual(event.location, "Main St")
        XCTAssertEqual(event.notes, "")
        let backwards = try XCTUnwrap(CalendarEventDraft(json: ["title": "x", "start": "2026-12-18T15:00",
                                                                "end": "2026-12-18T14:00"], timeZone: utc))
        XCTAssertEqual(backwards.end.timeIntervalSince(backwards.start), 3600)
    }

    func testRejectsAnEventWithoutATitleOrStart() {
        XCTAssertNil(CalendarEventDraft(json: ["start": "2026-12-18T09:30"]))
        XCTAssertNil(CalendarEventDraft(json: ["title": "Lunch", "start": "tomorrow"]))
        XCTAssertNil(CalendarEventDraft(json: ["error": "no event"]))
    }

    func testDetailsAndICS() throws {
        let event = try XCTUnwrap(CalendarEventDraft(json: ["title": "Lunch; Bob", "start": "2026-12-18T12:00",
                                                            "end": "2026-12-18T13:00", "notes": "Bring\nslides"],
                                                     timeZone: utc))
        let details = event.details(locale: Locale(identifier: "en_US"), timeZone: utc)
        XCTAssertTrue(details.hasPrefix("Lunch; Bob\n"))
        XCTAssertTrue(details.contains("Dec 18"))
        XCTAssertTrue(details.hasSuffix("Bring\nslides"))
        let ics = event.ics(now: Date(timeIntervalSince1970: 0), uid: "u")
        XCTAssertTrue(ics.contains("DTSTART:20261218T120000Z\r\nDTEND:20261218T130000Z\r\n"))
        XCTAssertTrue(ics.contains("SUMMARY:Lunch\\; Bob\r\n"))
        XCTAssertTrue(ics.contains("DESCRIPTION:Bring\\nslides\r\n"))
    }
}
