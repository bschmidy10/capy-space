import Foundation

/// The global shortcut that shows and hides Capy Space, e.g. "option+space" (the default) or "cmd+shift+k".
/// Set `mac_hotkey` in config.json to change it. Values are Carbon virtual key codes and modifier masks, so
/// RegisterEventHotKey can use them directly without Accessibility permission.
public struct HotkeySpec: Equatable, Sendable, CustomStringConvertible {
    public static let defaultSpec = "option+space"

    // Carbon modifier masks (Events.h): cmdKey, shiftKey, optionKey, controlKey.
    public static let command: UInt32 = 0x0100
    public static let shift: UInt32 = 0x0200
    public static let option: UInt32 = 0x0800
    public static let control: UInt32 = 0x1000

    public let keyCode: UInt32
    public let modifiers: UInt32
    public let key: String

    /// Parses "modifier+modifier+key". Needs at least one modifier unless the key is a function key, so a stray
    /// setting can't take over a plain letter or the space bar.
    public init?(_ text: String) {
        let parts = text.lowercased().split(separator: "+").map { $0.trimmingCharacters(in: .whitespaces) }
        guard let last = parts.last, !last.isEmpty, let code = Self.keyCodes[last] else { return nil }
        var mods: UInt32 = 0
        for part in parts.dropLast() {
            switch part {
            case "cmd", "command", "⌘": mods |= Self.command
            case "shift", "⇧": mods |= Self.shift
            case "option", "opt", "alt", "⌥": mods |= Self.option
            case "control", "ctrl", "⌃": mods |= Self.control
            default: return nil
            }
        }
        guard mods != 0 || last.hasPrefix("f") && last.count > 1 else { return nil }
        keyCode = code
        modifiers = mods
        key = last
    }

    /// A shortcut from a Carbon key code and modifier mask (macOS's own shortcuts are stored that way). Nil for keys
    /// Capy has no name for.
    public init?(keyCode code: UInt32, modifiers mods: UInt32) {
        guard let name = Self.keyCodes.first(where: { $0.value == code })?.key else { return nil }
        keyCode = code
        modifiers = mods
        key = name
    }

    /// The clipboard shortcut (the Mac counterpart of clipboard_hotkey): `mac_clipboard_hotkey` in config.json.
    public static let defaultClipboardSpec = "ctrl+option+v"

    /// The Live Captions shortcut (captions_hotkey on Windows): `mac_captions_hotkey` in config.json. Off unless
    /// chosen in Settings: a new install ships three global shortcuts (⌥Space, ⌃⌥V and ⌃⌥S). Installs from before
    /// keep the ones they had (app/myrecall.py pins them in config.json).
    public static let defaultCaptionsSpec = "off"

    /// Reads `mac_captions_hotkey`; "off" (or "") turns it off. Invalid values fall back to the default.
    public static func captionsFromConfig(data: Data?) -> HotkeySpec? {
        fromConfig(data: data, key: "mac_captions_hotkey", fallback: defaultCaptionsSpec)
    }

    /// The Click to Do shortcut (clicktodo_hotkey on Windows): `mac_clicktodo_hotkey` in config.json. Off unless
    /// chosen in Settings, like captions.
    public static let defaultClickToDoSpec = "off"

    /// Reads `mac_clicktodo_hotkey`; "off" (or "") turns it off, and so does Click to Do being off in Preferences
    /// (`clicktodo`: false). Invalid values fall back to the default.
    public static func clickToDoFromConfig(data: Data?) -> HotkeySpec? {
        let object = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
        if object?["clicktodo"] as? Bool == false { return nil }
        return fromConfig(data: data, key: "mac_clicktodo_hotkey", fallback: defaultClickToDoSpec)
    }

    /// Capy Screenshot (screenshot_hotkey on Windows): `mac_screenshot_hotkey` in config.json captures an area or a
    /// window, and `mac_scrollshot_hotkey` starts a scrolling capture (off unless chosen in Settings).
    public static let defaultScreenshotSpec = "ctrl+option+s"
    public static let defaultScrollshotSpec = "off"

    /// Reads `mac_screenshot_hotkey`; "off" (or "") turns it off, and so does Screenshots being off in Settings
    /// (`screenshots`: false). Invalid values fall back to the default.
    public static func screenshotFromConfig(data: Data?) -> HotkeySpec? {
        screenshotsOn(data) ? fromConfig(data: data, key: "mac_screenshot_hotkey", fallback: defaultScreenshotSpec) : nil
    }

    /// Reads `mac_scrollshot_hotkey`, like `screenshotFromConfig`.
    public static func scrollshotFromConfig(data: Data?) -> HotkeySpec? {
        screenshotsOn(data) ? fromConfig(data: data, key: "mac_scrollshot_hotkey", fallback: defaultScrollshotSpec) : nil
    }

    public static func screenshotsOn(_ data: Data?) -> Bool {
        let object = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
        return object?["screenshots"] as? Bool != false
    }

    /// The launcher (Quick Ask, the mini bar) shortcut: `mac_minibar_hotkey` in config.json. Off unless chosen in
    /// Settings: it used to be ⌃⌥Space, which is macOS's own "Select next source in Input menu". Quick Ask still
    /// opens from the menu bar.
    public static let defaultMinibarSpec = "off"

    /// Reads `mac_minibar_hotkey`; "off" or "" leaves the launcher without a shortcut, and a missing or invalid value
    /// falls back to the default.
    public static func minibarFromConfig(data: Data?) -> HotkeySpec? {
        if ToolboxBindings.isSwitchedOff("launcher", config: data) { return nil }  // Settings › Toolbox
        return fromConfig(data: data, key: "mac_minibar_hotkey", fallback: defaultMinibarSpec)
    }

    /// Reads `mac_hotkey` from config.json; a missing, unreadable or invalid value falls back to the default.
    public static func fromConfig(data: Data?) -> HotkeySpec {
        fromConfig(data: data, key: "mac_hotkey", fallback: defaultSpec) ?? HotkeySpec(defaultSpec)!  // can't be off
    }

    /// Reads `mac_clipboard_hotkey`; "off" (or "") turns it off and gives nil. Invalid values fall back to the default.
    public static func clipboardFromConfig(data: Data?) -> HotkeySpec? {
        if ToolboxBindings.isSwitchedOff("clipboard", config: data) { return nil }  // Settings › Toolbox
        return fromConfig(data: data, key: "mac_clipboard_hotkey", fallback: defaultClipboardSpec)
    }

    static func fromConfig(data: Data?, key: String, fallback: String) -> HotkeySpec? {
        let object = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
        if let value = object?[key] as? String {
            if value.isEmpty || value.lowercased() == "off" { return nil }
            if let spec = HotkeySpec(value) { return spec }
        }
        return HotkeySpec(fallback)
    }

    /// Apps that use ⌥Space for themselves out of the box. Carbon still registers Capy's shortcut when one of them
    /// is running, so the same keys may open both, or only the other app.
    public static let optionSpaceApps: [String: String] = [
        "com.openai.chat": "ChatGPT",
        "com.raycast.macos": "Raycast",
        "com.runningwithcrayons.Alfred": "Alfred",
    ]

    /// The names of running apps that probably want the same shortcut, given their bundle ids.
    public func conflictingApps(running bundleIDs: [String]) -> [String] {
        guard self == HotkeySpec("option+space") else { return [] }
        return Array(Set(bundleIDs.compactMap { Self.optionSpaceApps[$0] })).sorted()
    }

    /// Menu-style label, e.g. "⌥Space".
    public var description: String {
        var label = ""
        if modifiers & Self.control != 0 { label += "⌃" }
        if modifiers & Self.option != 0 { label += "⌥" }
        if modifiers & Self.shift != 0 { label += "⇧" }
        if modifiers & Self.command != 0 { label += "⌘" }
        if let symbol = Self.keyLabels[key] { return label + symbol }
        return label + (key.count == 1 ? key.uppercased() : key.prefix(1).uppercased() + key.dropFirst())
    }

    static let keyLabels: [String: String] = [
        "left": "←", "right": "→", "up": "↑", "down": "↓", "return": "↩", "delete": "⌫", "escape": "⎋", "tab": "⇥",
        "pageup": "⇞", "pagedown": "⇟", "home": "↖", "end": "↘",
    ]

    /// The Carbon key code for a key name ("tab", "left", "s"), for keys registered without a whole spec.
    public static func keyCode(for name: String) -> UInt32? { keyCodes[name.lowercased()] }

    /// The ⌃⌥⇧⌘ symbols of a modifier mask, in menu order ("⌥" for ⌥Tab).
    public static func symbols(for modifiers: UInt32) -> String {
        var label = ""
        if modifiers & control != 0 { label += "⌃" }
        if modifiers & option != 0 { label += "⌥" }
        if modifiers & shift != 0 { label += "⇧" }
        if modifiers & command != 0 { label += "⌘" }
        return label
    }

    // kVK_* codes from HIToolbox/Events.h (ANSI layout positions).
    static let keyCodes: [String: UInt32] = [
        "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
        "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
        "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36,
        "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47,
        "tab": 48, "space": 49, "`": 50, "delete": 51, "escape": 53,
        "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
        "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
        "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113, "f16": 106, "f17": 64, "f18": 79, "f19": 80,
    ]
}
