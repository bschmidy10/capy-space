import Foundation

/// The event Click to Do read from a selection (/api/clicktodo/action, "Calendar" with "direct": true), before you
/// confirm it: parsed from the server's local "YYYY-MM-DDTHH:MM" times, described for the confirmation, and as an
/// .ics for "Open in Calendar".
public struct CalendarEventDraft: Equatable, Sendable {
    public let title: String
    public let start: Date
    public let end: Date
    public let location: String
    public let notes: String

    public init?(json: [String: Any], timeZone: TimeZone = .current) {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = timeZone
        formatter.dateFormat = "yyyy-MM-dd'T'HH:mm"
        guard let title = (json["title"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty,
              let start = (json["start"] as? String).flatMap(formatter.date(from:)) else { return nil }
        let end = (json["end"] as? String).flatMap(formatter.date(from:)) ?? start.addingTimeInterval(3600)
        self.title = String(title.prefix(200))
        self.start = start
        self.end = end > start ? end : start.addingTimeInterval(3600)
        location = String(((json["location"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines).prefix(300))
        notes = String(((json["notes"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines).prefix(2000))
    }

    /// "Dentist", "Fri, Dec 19, 2026, 9:30 – 10:30 AM", then the place and notes when there are any.
    public func details(locale: Locale = .current, timeZone: TimeZone = .current) -> String {
        let when = DateIntervalFormatter()
        when.locale = locale
        when.timeZone = timeZone
        when.dateTemplate = "EEEyMMMdjmm"
        return ([title, when.string(from: start, to: end)] + [location, notes].filter { !$0.isEmpty })
            .joined(separator: "\n")
    }

    /// A one-event calendar file, in UTC, for the calendar app to show before you save it.
    public func ics(now: Date = Date(), uid: String = UUID().uuidString) -> String {
        let stamp = DateFormatter()
        stamp.locale = Locale(identifier: "en_US_POSIX")
        stamp.timeZone = TimeZone(identifier: "UTC")
        stamp.dateFormat = "yyyyMMdd'T'HHmmss'Z'"
        func escape(_ text: String) -> String {
            text.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: ",", with: "\\,")
                .replacingOccurrences(of: ";", with: "\\;").replacingOccurrences(of: "\r\n", with: "\\n")
                .replacingOccurrences(of: "\n", with: "\\n").replacingOccurrences(of: "\r", with: "\\n")
        }
        return [
            "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Capy Space//Click to Do//EN", "BEGIN:VEVENT",
            "UID:\(uid)@capyspace", "DTSTAMP:\(stamp.string(from: now))", "DTSTART:\(stamp.string(from: start))",
            "DTEND:\(stamp.string(from: end))", "SUMMARY:\(escape(title))", "LOCATION:\(escape(location))",
            "DESCRIPTION:\(escape(notes))", "END:VEVENT", "END:VCALENDAR", "",
        ].joined(separator: "\r\n")
    }
}
