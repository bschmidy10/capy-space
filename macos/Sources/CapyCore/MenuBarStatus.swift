import Foundation

/// The local service's state as the menu bar tells it (ServiceSupervisor.Status in the app, plus the overlay's
/// "the page loaded"). Kept free of AppKit so the wording is unit-tested.
public enum MenuBarService: Equatable, Sendable {
    case ready, starting, waitingForKeychain, migratingIndexes, stopped, crashed, portInUse, notInstalled
    /// Started from a terminal (./myrecall.sh), so the app can't restart it.
    case external

    /// What the icon shows: dimmed unless the service answers.
    public var iconState: MenuBarServiceState {
        switch self {
        case .ready, .external: return .up
        case .starting, .waitingForKeychain, .migratingIndexes: return .starting
        case .stopped, .crashed, .portInUse, .notInstalled: return .down
        }
    }

    /// The first line of the right-click menu, in plain language (diagnostics stay under Help › Troubleshooting).
    public func statusLine(shortcut: String?) -> String {
        switch self {
        case .ready, .external:
            return shortcut.map { "Capy Space is ready (\($0))" } ?? "Capy Space is ready"
        case .starting: return "Starting Capy Space…"
        case .waitingForKeychain: return "Waiting for Keychain access…"
        case .migratingIndexes: return "Updating search indexes…"
        case .stopped: return "Capy Space isn’t running"
        case .crashed: return "Capy Space stopped unexpectedly"
        case .portInUse: return "Another app is using Capy Space’s port"
        case .notInstalled: return "Capy Space isn’t fully installed"
        }
    }

    /// Whether "Restart Capy Space" can help.
    public var canRestart: Bool {
        switch self {
        case .stopped, .crashed, .portInUse: return true
        default: return false
        }
    }
}

/// The one banner at the top of the menu-bar popover, shown only when something is wrong, with the button that
/// fixes it. Red is never used here: it is kept for recording (meeting notes).
public struct MenuBarBanner: Equatable, Sendable {
    public enum Fix: Equatable, Sendable {
        case none, restartService, openRecordingSettings, resumeHistory, openShortcutSettings, openReleases

        /// The button's title, or nil for no button.
        public var title: String? {
            switch self {
            case .none: return nil
            case .restartService: return "Restart"
            case .openRecordingSettings: return "Open Settings…"
            case .resumeHistory: return "Resume"
            case .openShortcutSettings: return "Change…"
            case .openReleases: return "Download…"
            }
        }
    }

    /// How loud: a problem to fix (orange) or a state to know about (grey).
    public enum Tone: Equatable, Sendable { case warning, info }

    public let title: String
    public let detail: String
    public let fix: Fix
    public let tone: Tone

    public init(title: String, detail: String = "", fix: Fix = .none, tone: Tone = .warning) {
        self.title = title
        self.detail = detail
        self.fix = fix
        self.tone = tone
    }

    /// The most important thing that is wrong, or nil when all is well. The service comes first (nothing else works
    /// without it), then Screen Recording, then paused history, then a taken shortcut.
    public static func current(service: MenuBarService, historyPaused: Bool?, needsPermission: Bool,
                               shortcutTaken: String? = nil) -> MenuBarBanner? {
        switch service {
        case .ready, .external:
            break
        case .starting, .waitingForKeychain, .migratingIndexes:
            return MenuBarBanner(title: service.statusLine(shortcut: nil),
                                 detail: "Tools and the clipboard come back in a moment.", tone: .info)
        case .stopped, .crashed:
            return MenuBarBanner(title: service.statusLine(shortcut: nil),
                                 detail: "Screen history, the clipboard and tools need it.", fix: .restartService)
        case .portInUse:
            return MenuBarBanner(title: service.statusLine(shortcut: nil),
                                 detail: "Quit the other app, or change the port, then restart.", fix: .restartService)
        case .notInstalled:
            return MenuBarBanner(title: service.statusLine(shortcut: nil),
                                 detail: "Download Capy Space again from its release page.", fix: .openReleases)
        }
        if needsPermission {
            return MenuBarBanner(title: "Screen history needs Screen Recording access",
                                 detail: "Allow Capy Space in Privacy & Security, then reopen it.",
                                 fix: .openRecordingSettings)
        }
        if historyPaused == true {
            return MenuBarBanner(title: "Screen history is paused", fix: .resumeHistory, tone: .info)
        }
        if let shortcutTaken {
            return MenuBarBanner(title: "\(shortcutTaken) is taken by another app",
                                 detail: "Pick another shortcut for Capy Space.", fix: .openShortcutSettings)
        }
        return nil
    }
}

/// How Capy Space opens: one setting with three choices, shown as one submenu with a checkmark (the menu used to
/// have two items whose titles flipped).
public enum WindowMode: CaseIterable, Equatable, Sendable {
    case overlay, window, sidePanel

    public var title: String {
        switch self {
        case .overlay: return "Full-screen overlay"
        case .window: return "Window"
        case .sidePanel: return "Side panel"
        }
    }

    public static func current(workspace: Bool, sidePanel: Bool) -> WindowMode {
        sidePanel ? .sidePanel : workspace ? .window : .overlay
    }
}
