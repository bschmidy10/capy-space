import Foundation

/// One line from the local server on the app's control socket (app/hubmac.py), the same verbs the Windows host
/// takes over WM_COPYDATA: "show [view]", "toggle [view]", "hide", "prep". "quit" only hides the panel here, because
/// this app also runs the server: quitting is the user's call, from the menu bar. "captions" shows or hides the
/// Live Captions bar (on Windows that's the livecaptions helper's own "toggle").
public struct OverlayCommand: Equatable, Sendable {
    public enum Verb: String, Sendable {
        case show, toggle, hide, prep, quit, captions
        /// The Active Overlay's state changed: read /api/active-overlay/status.
        case companion
        case imageReady = "image-ready"
        case scoreFinal = "score-final"
    }

    public static let views: Set<String> = [
        "home", "context", "prefs", "meetings", "files", "clipboard", "tools", "agent",
        "capyplugins", "capyshield", "capysend", "capyfind", "timeline", "create", "scoreboard",
    ]
    public static let maxLength = 64

    public let verb: Verb
    public let view: String

    public init(verb: Verb, view: String = "home") {
        self.verb = verb
        self.view = view
    }

    /// Nil for anything else: unknown verbs, unknown views, extra words or over-long lines.
    public init?(_ line: String) {
        guard line.count <= Self.maxLength else { return nil }
        let words = line.trimmingCharacters(in: .whitespacesAndNewlines).split(separator: " ").map(String.init)
        guard (1...2).contains(words.count), let verb = Verb(rawValue: words[0].lowercased()) else { return nil }
        let view = words.count == 2 ? words[1].lowercased() : "home"
        guard Self.views.contains(view) else { return nil }
        if words.count == 2 && !(verb == .show || verb == .toggle) { return nil }
        self.verb = verb
        self.view = view
    }
}
