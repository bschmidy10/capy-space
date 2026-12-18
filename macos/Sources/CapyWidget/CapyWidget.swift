import CapyCore
import SwiftUI
import WidgetKit

// The desktop widget: today's briefing, upcoming meetings and recent moments. It only reads the snapshot the
// Capy Space app writes into the app group's container (WidgetFeed.swift); it never talks to the hub.

struct TodayEntry: TimelineEntry {
    let date: Date
    let snapshot: WidgetSnapshot?
}

struct TodayProvider: TimelineProvider {
    private var snapshotURL: URL? {
        guard let group = Bundle.main.object(forInfoDictionaryKey: "CapyAppGroup") as? String, !group.isEmpty else { return nil }
        return FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)?
            .appendingPathComponent(WidgetSnapshot.fileName)
    }

    private func load() -> WidgetSnapshot? { snapshotURL.flatMap(WidgetSnapshot.read(from:)) }

    func placeholder(in context: Context) -> TodayEntry { TodayEntry(date: .now, snapshot: .sample) }

    func getSnapshot(in context: Context, completion: @escaping (TodayEntry) -> Void) {
        completion(TodayEntry(date: .now, snapshot: context.isPreview ? (load() ?? .sample) : load()))
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<TodayEntry>) -> Void) {
        let now = Date()
        let snapshot = load()
        // A new entry as each meeting starts and ends, so "Now" and "Next" stay right between app refreshes.
        var dates = [now]
        for meeting in snapshot?.meetings ?? [] {
            for date in [meeting.start, meeting.end] where date > now && date < now.addingTimeInterval(6 * 3600) {
                dates.append(date)
            }
        }
        if let snapshot {
            let stale = snapshot.updated.addingTimeInterval(WidgetSnapshot.staleAfter + 1)
            if stale > now { dates.append(stale) }
        }
        let entries = Set(dates).sorted().map { TodayEntry(date: $0, snapshot: snapshot) }
        completion(Timeline(entries: entries, policy: .after(now.addingTimeInterval(30 * 60))))
    }
}

@main
struct CapyWidgets: WidgetBundle {
    var body: some Widget { CapyTodayWidget() }
}

struct CapyTodayWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "CapySpaceToday", provider: TodayProvider()) { entry in
            TodayView(entry: entry)
                .containerBackground(.fill.tertiary, for: .widget)
        }
        .configurationDisplayName("Capy Space Today")
        .description("Your briefing, upcoming meetings and recent moments from screen history.")
        .supportedFamilies([.systemSmall, .systemMedium, .systemLarge])
    }
}

// MARK: Views

struct TodayView: View {
    @Environment(\.widgetFamily) private var family
    let entry: TodayEntry

    var body: some View {
        if let snapshot = entry.snapshot {
            switch family {
            case .systemSmall: SmallView(snapshot: snapshot, now: entry.date)
            case .systemMedium: MediumView(snapshot: snapshot, now: entry.date)
            default: LargeView(snapshot: snapshot, now: entry.date)
            }
        } else {
            Notice(symbol: "sparkles", title: "Capy Space",
                   text: "Open Capy Space to fill in your day. It updates this widget while it runs.")
                .widgetURL(WidgetLink.url(view: "home"))
        }
    }
}

private struct Header: View {
    let snapshot: WidgetSnapshot
    var compact = false

    var body: some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(snapshot.greeting)
                .font(compact ? .subheadline.weight(.semibold) : .headline)
                .lineLimit(1)
            HStack(spacing: 4) {
                Text(snapshot.date)
                if let weather = snapshot.weather, !compact {
                    Text("·")
                    Image(systemName: "cloud.sun").imageScale(.small)
                    Text(weather)
                }
            }
            .font(.caption)
            .foregroundStyle(.secondary)
            .lineLimit(1)
        }
    }
}

private struct Footer: View {
    let snapshot: WidgetSnapshot
    let now: Date

    var body: some View {
        if snapshot.isStale(at: now) {
            Label {
                Text("Updated \(snapshot.updated, style: .relative) ago. Open Capy Space to refresh.")
            } icon: {
                Image(systemName: "clock.arrow.circlepath")
            }
            .font(.caption2)
            .foregroundStyle(.secondary)
            .lineLimit(1)
        } else if snapshot.locked {
            Label("Unlock Capy Space to see your day", systemImage: "lock.fill")
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(2)
        }
    }
}

private struct MeetingRow: View {
    let meeting: WidgetSnapshot.Meeting
    let now: Date

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            RoundedRectangle(cornerRadius: 1.5)
                .fill(meeting.start <= now ? Color.green : Color.accentColor)
                .frame(width: 3, height: 12)
            Group {
                if meeting.start <= now {
                    Text("Now").foregroundStyle(.green)
                } else {
                    Text(meeting.start, format: Calendar.current.isDate(meeting.start, inSameDayAs: now)
                         ? .dateTime.hour().minute() : .dateTime.weekday(.abbreviated).hour().minute())
                }
            }
            .font(.caption.monospacedDigit())
            .foregroundStyle(.secondary)
            .frame(minWidth: 52, alignment: .leading)
            Text(meeting.title).font(.caption).lineLimit(1)
        }
    }
}

private struct MomentRow: View {
    let moment: WidgetSnapshot.Moment

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(moment.time, format: .dateTime.hour().minute())
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
                .frame(minWidth: 52, alignment: .leading)
            Text(moment.title).font(.caption).lineLimit(1)
            if moment.title != moment.app {
                Text(moment.app).font(.caption2).foregroundStyle(.secondary).lineLimit(1).layoutPriority(-1)
            }
        }
    }
}

private struct SectionTitle: View {
    let title: String
    let symbol: String

    var body: some View {
        Label(title, systemImage: symbol)
            .font(.caption.weight(.semibold))
            .foregroundStyle(.secondary)
            .textCase(.uppercase)
    }
}

private struct MeetingsSection: View {
    let snapshot: WidgetSnapshot
    let now: Date
    let limit: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            SectionTitle(title: "Meetings", symbol: "calendar")
            let meetings = snapshot.meetings.filter { $0.end > now }.prefix(limit)
            if !meetings.isEmpty {
                ForEach(Array(meetings.enumerated()), id: \.offset) { _, meeting in MeetingRow(meeting: meeting, now: now) }
            } else {
                Text(emptyText).font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
        }
    }

    private var emptyText: String {
        if snapshot.locked { return "Hidden while locked" }
        switch snapshot.calendar {
        case .granted: return "Nothing else today or tomorrow"
        case .notAsked: return "Open Capy Space to show your calendar"
        case .denied: return "Allow Calendars for Capy Space in Privacy & Security"
        }
    }
}

private struct SmallView: View {
    let snapshot: WidgetSnapshot
    let now: Date

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Header(snapshot: snapshot, compact: true)
            Spacer(minLength: 0)
            if let next = snapshot.nextMeeting(at: now) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(next.start <= now ? "Now" : "Next")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(next.start <= now ? .green : .secondary)
                    Text(next.title).font(.subheadline.weight(.medium)).lineLimit(2)
                    if next.start > now {
                        Text(next.start, style: .relative).font(.caption).foregroundStyle(.secondary)
                    }
                }
                .widgetURL(WidgetLink.url(view: "meetings"))
            } else if !snapshot.summary.isEmpty {
                Text(snapshot.summary).font(.caption).lineLimit(4)
            } else if let weather = snapshot.weather {
                Label(weather, systemImage: "cloud.sun").font(.caption).lineLimit(2)
            }
            Spacer(minLength: 0)
            Footer(snapshot: snapshot, now: now)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .widgetURL(WidgetLink.url(view: "home"))
    }
}

private struct MediumView: View {
    let snapshot: WidgetSnapshot
    let now: Date

    var body: some View {
        HStack(alignment: .top, spacing: 14) {
            VStack(alignment: .leading, spacing: 6) {
                Header(snapshot: snapshot)
                if !snapshot.summary.isEmpty {
                    Text(snapshot.summary).font(.caption).lineLimit(4)
                } else if let reminder = snapshot.reminders.first {
                    Label(reminder, systemImage: "checklist").font(.caption).lineLimit(2)
                }
                Spacer(minLength: 0)
                Footer(snapshot: snapshot, now: now)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Link(destination: WidgetLink.url(view: "meetings")) {
                MeetingsSection(snapshot: snapshot, now: now, limit: 3)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .widgetURL(WidgetLink.url(view: "home"))
    }
}

private struct LargeView: View {
    let snapshot: WidgetSnapshot
    let now: Date

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Header(snapshot: snapshot)
            if !snapshot.summary.isEmpty {
                Text(snapshot.summary).font(.callout).lineLimit(3)
            }
            if !snapshot.reminders.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(snapshot.reminders, id: \.self) { reminder in
                        Label(reminder, systemImage: "checklist").font(.caption).lineLimit(1)
                    }
                }
            }
            Divider()
            Link(destination: WidgetLink.url(view: "meetings")) {
                MeetingsSection(snapshot: snapshot, now: now, limit: 3)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            Link(destination: WidgetLink.url(view: "timeline")) {
                VStack(alignment: .leading, spacing: 4) {
                    SectionTitle(title: "Recent moments", symbol: "clock.arrow.circlepath")
                    if snapshot.moments.isEmpty {
                        Text(snapshot.locked ? "Hidden while locked" : "Nothing saved yet today")
                            .font(.caption).foregroundStyle(.secondary)
                    } else {
                        ForEach(snapshot.moments, id: \.id) { MomentRow(moment: $0) }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            Spacer(minLength: 0)
            Footer(snapshot: snapshot, now: now)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .widgetURL(WidgetLink.url(view: "home"))
    }
}

private struct Notice: View {
    let symbol: String
    let title: String
    let text: String

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(title, systemImage: symbol).font(.headline)
            Text(text).font(.caption).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }
}

extension WidgetSnapshot {
    /// The gallery preview: made-up content, never the person's own.
    static var sample: WidgetSnapshot {
        let now = Date()
        return WidgetSnapshot(
            updated: now, locked: false, greeting: "Good morning", date: now.formatted(.dateTime.weekday(.wide).month(.wide).day()),
            summary: "Your design review starts at 11. Rain is likely after 3.", weather: "52° cloudy, high 58°",
            reminders: ["Send the quarterly invoice"],
            meetings: [Meeting(title: "Design review", start: now.addingTimeInterval(5400), end: now.addingTimeInterval(9000)),
                       Meeting(title: "1:1 with Sam", start: now.addingTimeInterval(14400), end: now.addingTimeInterval(16200))],
            moments: [Moment(id: 2, time: now.addingTimeInterval(-600), app: "Safari", title: "Quarterly report draft"),
                      Moment(id: 1, time: now.addingTimeInterval(-2400), app: "Notes", title: "Launch checklist")],
            calendar: .granted)
    }
}
