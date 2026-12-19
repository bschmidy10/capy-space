import AppKit
import CapyCore
import EventKit
import WidgetKit

/// Keeps the desktop widget's snapshot current. The widget is a sandboxed extension that can't reach the hub, so
/// the app reads the briefing, the calendar and recent History here and writes one small JSON file into the app
/// group's container. Nothing is written unless a Capy widget is on the desktop, and the file is removed when the
/// last one goes. While Capy Space is locked the snapshot keeps only the greeting, date and weather.
@MainActor
final class WidgetFeed {
    nonisolated static let kind = "CapySpaceToday"

    private let client: HubClient
    private let file: URL
    private let events = EKEventStore()
    private var refreshTimer: Timer?
    private var lockTimer: Timer?
    private var lastLocked: Bool?
    private var lastSummary: (hour: Int, briefing: [String: Any])?
    private var refreshing = false
    private var refreshAgain = false
    private var askedForCalendar = false
    var log: ((String) -> Void)?

    /// nil when this build has no widget (no app group in Info.plist, e.g. a build without the extension).
    init?(client: HubClient) {
        guard let group = Bundle.main.object(forInfoDictionaryKey: "CapyAppGroup") as? String, !group.isEmpty,
              let container = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group) else { return nil }
        self.client = client
        file = container.appendingPathComponent(WidgetSnapshot.fileName)
    }

    func start() {
        // A full refresh every 10 minutes; a cheap lock check every 30 s so a timed lock hides personal parts quickly.
        refreshTimer = Timer.scheduledTimer(withTimeInterval: 600, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        lockTimer = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.checkLock() }
        }
        let center = NSWorkspace.shared.notificationCenter
        center.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: events, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in self?.refresh() }
    }

    /// The hub just came up or went away, or something the widget shows changed.
    func refresh() {
        guard !refreshing else { refreshAgain = true; return }
        refreshing = true
        Task { @MainActor in
            defer {
                refreshing = false
                if refreshAgain { refreshAgain = false; refresh() }
            }
            guard await widgetOnDesktop() else {
                if FileManager.default.fileExists(atPath: file.path) {
                    try? FileManager.default.removeItem(at: file)
                    log?("widget: removed the snapshot (no widget on the desktop)")
                }
                return
            }
            await write()
        }
    }

    private func checkLock() {
        guard !refreshing, FileManager.default.fileExists(atPath: file.path) else { return }
        Task { @MainActor in
            let status = await client.fetchJSON("/api/lock/status") as? [String: Any]
            let locked = status?["locked"] as? Bool
            if let locked, let lastLocked, locked != lastLocked { refresh() }
        }
    }

    private func widgetOnDesktop() async -> Bool {
        await withCheckedContinuation { resume in
            WidgetCenter.shared.getCurrentConfigurations { result in
                let found = (try? result.get())?.contains { $0.kind == WidgetFeed.kind } ?? false
                resume.resume(returning: found)
            }
        }
    }

    private func write() async {
        let lock = await client.fetchJSON("/api/lock/status") as? [String: Any]
        let hubUp = lock != nil
        // The service is restarting or not up yet: keep the last snapshot. Its time tells the widget when it is old.
        if !hubUp && FileManager.default.fileExists(atPath: file.path) { return }
        // Unknown counts as locked: never show personal parts we couldn't confirm are allowed.
        let locked = lock?["locked"] as? Bool ?? true
        let briefing = hubUp ? await briefing() : nil
        let timeline = hubUp && !locked ? await client.fetchJSON("/api/timeline?limit=40") as? [[String: Any]] : nil
        let access = await calendarAccess()
        let meetings = !locked && access == .granted ? upcomingEvents() : []
        let snapshot = WidgetSnapshot.make(briefing: briefing, timeline: timeline, meetings: meetings,
                                           calendar: access, locked: locked)
        lastLocked = locked
        do {
            try WidgetSnapshot.encoder().encode(snapshot).write(to: file, options: .atomic)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
            WidgetCenter.shared.reloadTimelines(ofKind: WidgetFeed.kind)
        } catch {
            log?("widget: couldn't write the snapshot: \(error.localizedDescription)")
        }
    }

    /// The briefing without its model-written summary, plus the summary at most once an hour (it costs a model call).
    private func briefing() async -> [String: Any]? {
        let hour = Int(Date().timeIntervalSince1970 / 3600)
        let wantsSummary = lastSummary?.hour != hour
        guard var reply = await client.fetchJSON("/api/briefing?intro=\(wantsSummary ? 1 : 0)", patient: true)
                as? [String: Any] else { return nil }
        if wantsSummary {
            lastSummary = (hour, reply)
        } else if let summary = lastSummary?.briefing["intro"], reply["locked"] as? Bool != true {
            reply["intro"] = summary
        }
        return reply
    }

    private func calendarAccess() async -> WidgetSnapshot.CalendarAccess {
        switch EKEventStore.authorizationStatus(for: .event) {
        case .fullAccess: return .granted
        case .denied, .restricted, .writeOnly: return .denied
        case .notDetermined:
            // Asked once, the first time a widget is on the desktop: that is when the meetings list is wanted.
            guard !askedForCalendar else { return .notAsked }
            askedForCalendar = true
            let granted = (try? await events.requestFullAccessToEvents()) ?? false
            return granted ? .granted : .denied
        @unknown default: return .denied
        }
    }

    private func upcomingEvents() -> [WidgetSnapshot.Meeting] {
        let calendar = Calendar.current
        let now = Date()
        guard let end = calendar.date(byAdding: .day, value: 2, to: calendar.startOfDay(for: now)) else { return [] }
        let predicate = events.predicateForEvents(withStart: now.addingTimeInterval(-12 * 3600), end: end, calendars: nil)
        return events.events(matching: predicate)
            .filter { !$0.isAllDay && $0.status != .canceled && !declined($0) }
            .map { WidgetSnapshot.Meeting(title: $0.title ?? "", start: $0.startDate, end: $0.endDate, location: $0.location) }
    }

    private func declined(_ event: EKEvent) -> Bool {
        event.attendees?.contains { $0.isCurrentUser && $0.participantStatus == .declined } ?? false
    }
}
