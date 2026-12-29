import Foundation

/// One line from the local server on the app's control socket (app/hubmac.py), the same verbs the Windows host
/// takes over WM_COPYDATA: "show [view]", "toggle [view]", "hide", "prep". "quit" only hides the panel here, because
/// this app also runs the server: quitting is the user's call, from the menu bar. "captions" shows or hides the
/// Live Captions bar (on Windows that's the livecaptions helper's own "toggle"). "callprompt <App>" offers meeting
/// notes for a call that app just started; "callstarted <App>" and "callended <App>" say notes started or stopped by
/// themselves (app/meetings.py, CallWatcher). "clicktodo" opens Click to Do on the screen with the pointer.
/// "screenshot" and "scrollshot" start Capy Screenshot (Settings, the Tools page or the launcher asked). "dock"
/// switches the hub between the compact side panel and the overlay (hubwin.toggle_dock on Windows).
/// "history on|paused", "permission granted|missing", "notes on|off" and "service ready|stopping" keep the menu-bar
/// icon current whichever surface changed them (hubmac.watch_menubar); the word is in `state`.
public struct OverlayCommand: Equatable, Sendable {
    public enum Verb: String, Sendable {
        case show, toggle, hide, prep, quit, captions
        /// The Active Overlay's state changed: read /api/active-overlay/status.
        case companion
        /// Capy noticed something you promised ("I'll send the deck Friday", app/promises.py).
        case promiseFound = "promise-found"
        /// The optional end-of-day recap is ready (app/recap.py, app/briefing.py evening_recap).
        case recapReady = "recap-ready"
        /// Something you asked Capy to watch for happened (app/alerts.py). The app asks the server for the words.
        case alertReady = "alert-ready"
        case callPrompt = "callprompt"
        case callStarted = "callstarted"
        case callEnded = "callended"
        case clickToDo = "clicktodo"
        /// Show or hide the drop shelf (the launcher's "Show drop shelf", app/toolbox_tools/dropshelf.py).
        case dropShelf = "dropshelf"
        /// Capy Screenshot: capture an area or window, or start a scrolling capture.
        case screenshot
        case scrollshot = "scrollshot"
        case dock
        /// The menu-bar icon's state, pushed as it changes: one fixed word each (`stateWords`).
        case history, permission, notes, service

        var takesApp: Bool { self == .callPrompt || self == .callStarted || self == .callEnded }
    }

    public static let views: Set<String> = [
        "home", "context", "prefs", "meetings", "files", "clipboard", "tools", "agent",
        "capyplugins", "capyshield", "capysend", "capyfind", "timeline", "filefix",
        "projects", "people", "recap", "alerts",
    ]
    public static let maxLength = 64

    /// The words each state verb takes (app/hubmac.py MENUBAR_WORDS).
    public static let stateWords: [Verb: Set<String>] = [
        .history: ["on", "paused"], .permission: ["granted", "missing"], .notes: ["on", "off"],
        .service: ["ready", "stopping"],
    ]

    public let verb: Verb
    public let view: String
    /// The call app's name for the call verbs ("Zoom", "GoTo Meeting"), else nil.
    public let app: String?
    /// The word after a state verb ("paused" in "history paused"), else nil.
    public let state: String?

    public init(verb: Verb, view: String = "home", app: String? = nil, state: String? = nil) {
        self.verb = verb
        self.view = view
        self.app = app
        self.state = state
    }

    /// The names app/calls.py and app/calls_mac.py give call apps: letters, digits, spaces and . & ' + -, up to 40.
    public static func isCallApp(_ name: String) -> Bool {
        guard (1...40).contains(name.count), let first = name.unicodeScalars.first,
              CharacterSet.alphanumerics.contains(first) else { return false }
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .&'+-")
        return name.unicodeScalars.allSatisfy { allowed.contains($0) } && first.isASCII
    }

    /// Nil for anything else: unknown verbs, unknown views, extra words or over-long lines.
    public init?(_ line: String) {
        guard line.count <= Self.maxLength else { return nil }
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        let head = trimmed.split(separator: " ", maxSplits: 1).map(String.init)
        if let first = head.first, let verb = Verb(rawValue: first.lowercased()), verb.takesApp {
            guard head.count == 2, Self.isCallApp(head[1]) else { return nil }
            self.verb = verb
            self.view = "home"
            self.app = head[1]
            self.state = nil
            return
        }
        let words = trimmed.split(separator: " ").map(String.init)
        if let first = words.first, let verb = Verb(rawValue: first.lowercased()), let allowed = Self.stateWords[verb] {
            guard words.count == 2, allowed.contains(words[1].lowercased()) else { return nil }
            self.verb = verb
            self.view = "home"
            self.app = nil
            self.state = words[1].lowercased()
            return
        }
        guard (1...2).contains(words.count), let verb = Verb(rawValue: words[0].lowercased()) else { return nil }
        let view = words.count == 2 ? words[1].lowercased() : "home"
        guard Self.views.contains(view) else { return nil }
        if words.count == 2 && !(verb == .show || verb == .toggle) { return nil }
        self.verb = verb
        self.view = view
        self.app = nil
        self.state = nil
    }
}
