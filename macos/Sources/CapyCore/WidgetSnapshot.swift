import Foundation

/// What the desktop widget shows: today's briefing, upcoming meetings and recent moments of screen history.
/// The app writes it to the app group's container and the widget (a sandboxed extension) only reads it, so the
/// widget never talks to the hub or holds its token. Personal parts are left out while Capy Space is locked.
public struct WidgetSnapshot: Codable, Equatable, Sendable {
    public struct Meeting: Codable, Equatable, Sendable {
        public var title: String
        public var start: Date
        public var end: Date
        public var location: String?

        public init(title: String, start: Date, end: Date, location: String? = nil) {
            self.title = title
            self.start = start
            self.end = end
            self.location = location
        }
    }

    public struct Moment: Codable, Equatable, Sendable {
        public var id: Int
        public var time: Date
        public var app: String
        public var title: String

        public init(id: Int, time: Date, app: String, title: String) {
            self.id = id
            self.time = time
            self.app = app
            self.title = title
        }
    }

    /// Calendar access as the widget explains it: granted, not asked yet, or refused in System Settings.
    public enum CalendarAccess: String, Codable, Sendable { case granted, notAsked, denied }

    public var updated: Date
    public var locked: Bool
    public var greeting: String
    public var date: String
    /// One or two sentences: the briefing's summary, or its one-line headline when there is no summary.
    public var summary: String
    public var weather: String?
    public var reminders: [String]
    public var meetings: [Meeting]
    public var moments: [Moment]
    public var calendar: CalendarAccess

    public init(updated: Date, locked: Bool, greeting: String, date: String, summary: String, weather: String?,
                reminders: [String], meetings: [Meeting], moments: [Moment], calendar: CalendarAccess) {
        self.updated = updated
        self.locked = locked
        self.greeting = greeting
        self.date = date
        self.summary = summary
        self.weather = weather
        self.reminders = reminders
        self.meetings = meetings
        self.moments = moments
        self.calendar = calendar
    }

    public static let fileName = "widget-snapshot.json"
    /// After this long without a refresh (Capy Space quit or asleep) the widget says so instead of looking current.
    public static let staleAfter: TimeInterval = 2 * 3600

    public static let maxMeetings = 4
    public static let maxMoments = 4

    /// Builds the snapshot from the hub's `/api/briefing` reply, its `/api/timeline` rows (newest first) and the
    /// calendar's events. `locked` is the hub's lock state; while locked only the greeting, date and weather stay.
    public static func make(briefing: [String: Any]?, timeline: [[String: Any]]?, meetings: [Meeting],
                            calendar: CalendarAccess, locked: Bool, now: Date = Date(),
                            calendarForDates: Calendar = .current) -> WidgetSnapshot {
        let briefing = briefing ?? [:]
        let locked = locked || briefing["locked"] as? Bool == true
        let weather = (briefing["cards"] as? [[String: Any]] ?? []).first { $0["type"] as? String == "weather" }
            .flatMap(weatherLine)
        let reminders = (briefing["reminders"] as? [[String: Any]] ?? []).compactMap { reminder -> String? in
            guard let text = (reminder["text"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !text.isEmpty else { return nil }
            let plain = text.hasPrefix("Reminder: ") ? String(text.dropFirst("Reminder: ".count)) : text
            return clip(plain, 120)
        }
        var summary = (briefing["intro"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if summary == "No briefing items available yet." { summary = "" }
        let formatter = DateFormatter()
        formatter.calendar = calendarForDates
        formatter.timeZone = calendarForDates.timeZone
        formatter.setLocalizedDateFormatFromTemplate("EEEEMMMMd")
        return WidgetSnapshot(
            updated: now,
            locked: locked,
            greeting: greeting(briefing["hello"] as? String, now: now, calendar: calendarForDates),
            date: formatter.string(from: now),
            summary: locked ? "" : clip(summary, 280),
            weather: weather,
            reminders: locked ? [] : Array(reminders.prefix(3)),
            meetings: locked ? [] : upcoming(meetings, now: now, calendar: calendarForDates),
            moments: locked ? [] : recentMoments(timeline ?? []),
            calendar: calendar)
    }

    /// Meetings still to come or in progress, soonest first, through the end of tomorrow.
    public static func upcoming(_ meetings: [Meeting], now: Date, calendar: Calendar = .current) -> [Meeting] {
        let horizon = calendar.date(byAdding: .day, value: 2, to: calendar.startOfDay(for: now)) ?? now.addingTimeInterval(48 * 3600)
        return Array(meetings
            .filter { $0.end > now && $0.start < horizon && $0.end > $0.start }
            .sorted { ($0.start, $0.title) < ($1.start, $1.title) }
            .map { Meeting(title: clip($0.title.isEmpty ? "Untitled event" : $0.title, 80), start: $0.start, end: $0.end,
                           location: $0.location.flatMap { $0.isEmpty ? nil : clip($0, 60) }) }
            .prefix(maxMeetings))
    }

    /// The newest snapshots, one per window: History saves many in a row while you stay in one place.
    public static func recentMoments(_ rows: [[String: Any]]) -> [Moment] {
        var moments: [Moment] = []
        var seen = Set<String>()
        for row in rows {
            guard let id = (row["id"] as? NSNumber)?.intValue, let ts = (row["ts"] as? NSNumber)?.doubleValue,
                  ts.isFinite else { continue }
            let app = displayApp(row["app"] as? String ?? "")
            let title = (row["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard seen.insert("\(app)\u{0}\(title)").inserted else { continue }
            moments.append(Moment(id: id, time: Date(timeIntervalSince1970: ts), app: clip(app, 40),
                                  title: clip(title.isEmpty ? app : title, 90)))
            if moments.count == maxMoments { break }
        }
        return moments
    }

    /// The meeting happening now, else the next one.
    public func nextMeeting(at now: Date) -> Meeting? {
        meetings.first { $0.end > now }
    }

    public func isStale(at now: Date) -> Bool { now.timeIntervalSince(updated) > Self.staleAfter }

    // MARK: Helpers

    static func weatherLine(_ card: [String: Any]) -> String? {
        guard let temp = card["temp"].map({ "\($0)" }), !temp.isEmpty else { return nil }
        let degree = card["deg"] as? String ?? "°"
        let condition = (card["cond"] as? String ?? "").lowercased()
        var line = "\(temp)\(degree)" + (condition.isEmpty ? "" : " \(condition)")
        if let today = (card["days"] as? [[String: Any]])?.first, let high = today["hi"], !(high is NSNull) {
            line += ", high \(high)\(degree)"
        }
        return clip(line, 60)
    }

    static func greeting(_ hello: String?, now: Date, calendar: Calendar) -> String {
        if let hello = hello?.trimmingCharacters(in: .whitespacesAndNewlines), !hello.isEmpty { return clip(hello, 60) }
        let hour = calendar.component(.hour, from: now)
        return hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening"
    }

    static func displayApp(_ app: String) -> String {
        let trimmed = app.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.lowercased().hasSuffix(".exe") ? String(trimmed.dropLast(4)) : trimmed
    }

    static func clip(_ text: String, _ limit: Int) -> String {
        let single = text.split(whereSeparator: \.isNewline).joined(separator: " ")
        return single.count <= limit ? single : String(single.prefix(limit - 1)).trimmingCharacters(in: .whitespaces) + "…"
    }

    // MARK: Storage (shared by the app and the widget)

    public static func encoder() -> JSONEncoder {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .secondsSince1970
        return encoder
    }

    public static func decoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .secondsSince1970
        return decoder
    }

    public static func read(from url: URL) -> WidgetSnapshot? {
        guard let data = try? Data(contentsOf: url), data.count < 256 * 1024 else { return nil }
        return try? decoder().decode(WidgetSnapshot.self, from: data)
    }
}

/// Links the widget opens: `capy://open/<view>`. Only Capy Space's own pages, never a question to ask.
public enum WidgetLink {
    public static let views = ["home", "timeline", "meetings"]

    public static func url(view: String) -> URL {
        URL(string: "capy://open/\(views.contains(view) ? view : "home")")!
    }

    /// The page a `capy://open/<view>` link opens, or nil for any other link (a capy: question).
    public static func view(from link: String) -> String? {
        guard let url = URL(string: link), url.scheme?.lowercased() == "capy", url.host?.lowercased() == "open",
              url.query == nil, url.fragment == nil else { return nil }
        let parts = url.path.split(separator: "/")
        guard parts.count == 1 else { return nil }
        let view = parts[0].lowercased()
        return views.contains(view) ? view : nil
    }
}
