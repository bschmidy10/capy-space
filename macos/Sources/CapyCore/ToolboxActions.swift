import Foundation

/// The rules behind the Toolbox's Shortcuts and Spotlight actions (CapyIntents.swift): screenshot, keep awake, shrink
/// files and the paste stack. Foundation only, so it is unit-tested; the actions themselves live in the app target.
public enum ToolboxActions {
    // MARK: Keep awake

    /// The body for POST /api/keepawake/start (app/keepawake.py reads null minutes as "until turned off").
    public static func keepAwakeBody(minutes: Int, keepScreenOn: Bool) -> [String: Any] {
        ["minutes": minutes > 0 ? minutes as Any : NSNull(), "display": keepScreenOn]
    }

    /// What /api/keepawake and its start and stop routes report.
    public struct KeepAwakeState: Equatable, Sendable {
        public var active: Bool
        /// Turned on by hand (the menu, the hub or a shortcut), as opposed to a rule such as a download.
        public var manual: Bool
        /// When a timed session ends; nil when it runs until turned off.
        public var until: Date?
        public var reasons: [String]
        public var blocked: String
        public var error: String

        public init(active: Bool, manual: Bool, until: Date? = nil, reasons: [String] = [], blocked: String = "",
                    error: String = "") {
            self.active = active
            self.manual = manual
            self.until = until
            self.reasons = reasons
            self.blocked = blocked
            self.error = error
        }
    }

    /// nil when the reply isn't a keep-awake state (the service is down, or a route error without a state).
    public static func keepAwakeState(from reply: [String: Any]?) -> KeepAwakeState? {
        guard let reply, let active = reply["active"] as? Bool else { return nil }
        let manual = reply["manual"] as? [String: Any]
        let until = double(manual?["until"]) ?? 0
        return KeepAwakeState(active: active, manual: manual != nil,
                              until: manual != nil && until > 0 ? Date(timeIntervalSince1970: until) : nil,
                              reasons: (reply["reasons"] as? [String] ?? []).filter { $0 != "Turned on by you" },
                              blocked: reply["blocked"] as? String ?? "", error: reply["error"] as? String ?? "")
    }

    /// The sentence an action says back after starting or stopping keep awake. `time` formats a clock time.
    public static func keepAwakeSentence(_ state: KeepAwakeState, time: (Date) -> String) -> String {
        if !state.error.isEmpty { return state.error }
        if state.manual {
            let screen = state.active ? "" : " (\(state.blocked.isEmpty ? "it is paused right now" : state.blocked))"
            if let until = state.until { return "Your Mac will stay awake until \(time(until))\(screen)." }
            return "Your Mac will stay awake until you turn Keep Awake off\(screen)."
        }
        if !state.blocked.isEmpty { return state.blocked }
        if state.active, !state.reasons.isEmpty {
            return "Keep Awake is off, but a rule still keeps your Mac awake: \(state.reasons.joined(separator: ", "))."
        }
        return "Keep Awake is off. Your Mac can sleep as usual."
    }

    // MARK: Shrink files

    /// Quick file fixes' shrink levels (app/filefix.py LEVELS), lightest first.
    public static let shrinkLevels = ["light", "balanced", "small"]

    public struct ShrinkOutcome: Equatable, Sendable {
        /// One entry per file, in order: the smaller copy, or the original when it couldn't be made smaller.
        public var files: [String]
        public var shrunk: Int
        public var unchanged: Int
        public var failed: [String]
        public var saved: Int64

        public init(files: [String], shrunk: Int, unchanged: Int, failed: [String], saved: Int64) {
            self.files = files
            self.shrunk = shrunk
            self.unchanged = unchanged
            self.failed = failed
            self.saved = saved
        }
    }

    /// True while a /api/filefix/job reply says the job is still going.
    public static func jobRunning(_ reply: [String: Any]?) -> Bool {
        let state = reply?["state"] as? String
        return state == "queued" || state == "running"
    }

    /// A finished /api/filefix/job reply, or nil while it runs or when the reply isn't a job.
    public static func shrinkOutcome(from reply: [String: Any]?) -> ShrinkOutcome? {
        guard let reply, reply["state"] is String, !jobRunning(reply) else { return nil }
        let results = reply["results"] as? [[String: Any]] ?? []
        var outcome = ShrinkOutcome(files: [], shrunk: 0, unchanged: 0, failed: [], saved: 0)
        for result in results {
            if let out = result["out"] as? String {
                outcome.files.append(out)
                outcome.shrunk += 1
            } else if let error = result["error"] as? String {
                outcome.failed.append(error)
            } else if let src = result["src"] as? String {
                outcome.files.append(src)
                outcome.unchanged += 1
            }
        }
        outcome.saved = Int64(max(0, (double(reply["before"]) ?? 0) - (double(reply["after"]) ?? 0)))
        return outcome
    }

    /// What a finished shrink says (the Finder service's notification and the Shrink Files action).
    public static func shrinkSentence(_ outcome: ShrinkOutcome, size: (Int64) -> String) -> String {
        var text: String
        if outcome.shrunk == 0 {
            text = outcome.failed.isEmpty ? "Those files are already as small as Capy can make them." : ""
        } else {
            text = "Saved \(size(outcome.saved)) on \(outcome.shrunk) file\(outcome.shrunk == 1 ? "" : "s"). "
                + "The smaller copies are beside the originals."
        }
        if !outcome.failed.isEmpty {
            let failed = outcome.failed.count == 1 ? "1 file couldn’t be shrunk" : "\(outcome.failed.count) files couldn’t be shrunk"
            text += (text.isEmpty ? "" : " ") + "\(failed): \(outcome.failed[0])"
        }
        return text
    }

    // MARK: Paste stack

    /// The clip copied last: the newest in a history page (which lists pins first, so the first row may be older).
    public static func newestClip(in entries: [ClipboardEntry]) -> ClipboardEntry? {
        entries.max { $0.date < $1.date }
    }

    /// The stack with `id` added at the end, or nil when it is already queued or the stack is full.
    public static func adding(_ id: Int64, to stack: [Int64]) -> [Int64]? {
        guard !stack.contains(id), stack.count < ClipboardMenu.stackLimit else { return nil }
        return stack + [id]
    }

    /// How many clips are left, in words.
    public static func queued(_ count: Int) -> String {
        switch count {
        case 0: return "The paste stack is now empty."
        case 1: return "1 clip is left in the paste stack."
        default: return "\(count) clips are left in the paste stack."
        }
    }

    static func double(_ value: Any?) -> Double? {
        switch value {
        case let value as Double: return value
        case let value as Int: return Double(value)
        case let value as NSNumber: return value.doubleValue
        default: return nil
        }
    }
}
