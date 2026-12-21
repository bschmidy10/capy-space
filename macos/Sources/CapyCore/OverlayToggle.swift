import Foundation

/// Docking is temporary. An explicit close returns to the previous mode for the next launch
/// of the hub. Merely hiding and showing the hub with its shortcut leaves the dock in place.
public struct OverlayPresentation {
    public private(set) var mode = WindowMode.overlay
    private var undocked = WindowMode.overlay

    public init() {}

    public var dockToggle: WindowMode { mode == .sidePanel ? undocked : .sidePanel }
    public var afterClose: WindowMode { mode == .sidePanel ? undocked : mode }

    public mutating func select(_ next: WindowMode) {
        if next == .sidePanel && mode != .sidePanel { undocked = mode }
        mode = next
    }

    /// A visible overlay may cover the desktop without macOS giving it keyboard focus.
    /// Release the temporary shortcut as soon as the app can handle its own keys.
    public func needsEscapeShortcut(visible: Bool, active: Bool) -> Bool {
        mode == .overlay && visible && !active
    }
}

/// What the Capy shortcut, and every other "toggle" entry point (double-tap ⌘, Toolbox shortcuts, hub tiles, the
/// control socket's `toggle <view>`), does with the hub. One rule, "bring Capy to me": it hides Capy only when Capy
/// is on screen and has the keyboard. A window or side panel left behind another app comes forward instead of
/// disappearing, and asking for a page other than the one showing switches to that page.
public enum OverlayToggle: Equatable, Sendable {
    /// Open the hub on this page, or switch the open hub to it, and take the keyboard.
    case show(String)
    /// Already showing what was asked for: just bring it forward and take the keyboard.
    case focus
    case hide

    /// - Parameters:
    ///   - requested: the page asked for, or nil for "Capy" itself (the main shortcut), which leaves the page alone.
    ///   - shown: the hub is open (in any presentation), even if another app is in front of it.
    ///   - onScreen: it can be seen: the overlay or side panel, or the window while Capy is the active app.
    ///   - focused: its panel is the key window, so typing goes to it.
    ///   - currentView: the page Capy last opened, if known.
    public static func decide(requested: String?, shown: Bool, onScreen: Bool, focused: Bool,
                              currentView: String?) -> OverlayToggle {
        guard shown else { return .show(requested ?? "home") }
        if let requested, requested != currentView { return .show(requested) }
        return onScreen && focused ? .hide : .focus
    }

    /// With Active Overlay on, the Capy shortcut opens the companion panel about the window under the pointer.
    /// While the hub itself is up and has the keyboard, the same shortcut closes the hub instead, as it does
    /// without Active Overlay: the window "under the pointer" is then the one hidden behind Capy.
    public static func shortcutOpensCompanion(companionEnabled: Bool, hubOnScreenAndFocused: Bool) -> Bool {
        companionEnabled && !hubOnScreenAndFocused
    }

    /// A show queued while the page loads opens once it's ready, unless it's stale by then. After Capy said it
    /// "isn't ready yet", only a few seconds count, so the hub never pops up long after, in the middle of other work.
    public static func pendingShowIsFresh(age: TimeInterval, explained: Bool) -> Bool {
        age >= 0 && age < (explained ? 5 : 30)
    }
}

/// Ordering a window above other apps doesn't route their keyboard input to it.
/// Only the full overlay covers the previous editor. Docked panels can stay visible while another app is active.
public enum OverlayKeyboard: Equatable, Sendable {
    case reveal, wait, cancel

    /// Only retry activation when the same editor still has the keyboard. A new
    /// foreground app or a system sheet must be left alone.
    public static func needsWorkspaceActivation(attempt: Int, active: Bool, blocked: Bool,
                                                front: Int32?, previous: Int32?) -> Bool {
        attempt == 2 && !active && !blocked && front != nil && front == previous
    }

    public static func decide(active: Bool, frontmost: Bool, key: Bool, responder: Bool,
                              switchedApps: Bool, timedOut: Bool) -> Self {
        if switchedApps { return .cancel }
        if active && frontmost && key && responder { return .reveal }
        return timedOut ? .cancel : .wait
    }
}
