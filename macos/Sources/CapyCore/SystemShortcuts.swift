import Foundation

/// macOS's own keyboard shortcuts that a Capy shortcut can collide with, for Check Shortcuts. macOS keeps them in the
/// `AppleSymbolicHotKeys` dictionary of the com.apple.symbolichotkeys preferences: by number, each with `enabled` and
/// `value.parameters` = [character, key code, modifier flags]. A number that isn't there uses its default.
public enum SystemShortcuts {
    public struct Known: Sendable {
        public let id: Int
        public let name: String
        public let defaultSpec: HotkeySpec
    }

    /// The ones that share keys with Capy's shortcuts, or the ones people pick for them.
    public static let known: [Known] = [
        Known(id: 60, name: "Select the previous input source", defaultSpec: HotkeySpec("ctrl+space")!),
        Known(id: 61, name: "Select next source in Input menu", defaultSpec: HotkeySpec("ctrl+option+space")!),
        Known(id: 64, name: "Show Spotlight search", defaultSpec: HotkeySpec("cmd+space")!),
        Known(id: 65, name: "Show Finder search window", defaultSpec: HotkeySpec("option+cmd+space")!),
    ]

    // NSEvent.ModifierFlags raw values, as macOS stores them in the symbolic hot keys.
    private static let eventShift = 0x20000, eventControl = 0x40000, eventOption = 0x80000, eventCommand = 0x100000

    /// macOS's shortcuts in `known` that are switched on, with their current keys.
    public static func active(symbolicHotKeys: [String: Any]?) -> [(spec: HotkeySpec, name: String)] {
        known.compactMap { item -> (spec: HotkeySpec, name: String)? in
            guard let entry = symbolicHotKeys?[String(item.id)] as? [String: Any] else {
                return (item.defaultSpec, item.name)  // never changed: on, with its default keys
            }
            if let enabled = entry["enabled"] as? Bool, !enabled { return nil }
            guard let value = entry["value"] as? [String: Any], let parameters = value["parameters"] as? [Int],
                  parameters.count >= 3, parameters[1] >= 0, parameters[1] < 0xFFFF else {
                return (item.defaultSpec, item.name)
            }
            let flags = parameters[2]
            var mods: UInt32 = 0
            if flags & eventShift != 0 { mods |= HotkeySpec.shift }
            if flags & eventControl != 0 { mods |= HotkeySpec.control }
            if flags & eventOption != 0 { mods |= HotkeySpec.option }
            if flags & eventCommand != 0 { mods |= HotkeySpec.command }
            guard let spec = HotkeySpec(keyCode: UInt32(parameters[1]), modifiers: mods) else { return nil }
            return (spec, item.name)
        }
    }

    /// One line per Capy shortcut that macOS uses too, and one for shortcuts on ⌃⌥ while VoiceOver is on (⌃⌥ is the
    /// VoiceOver modifier, so ⌃⌥Space, ⌃⌥L, ⌃⌥Q, ⌃⌥R and ⌃⌥S are VoiceOver commands).
    /// - Parameter shortcuts: Capy's shortcuts that are on, with what each one does.
    public static func clashes(_ shortcuts: [(spec: HotkeySpec, name: String)], symbolicHotKeys: [String: Any]?,
                               voiceOver: Bool) -> [String] {
        let system = active(symbolicHotKeys: symbolicHotKeys)
        var lines: [String] = []
        for shortcut in shortcuts {
            for item in system where item.spec.keyCode == shortcut.spec.keyCode
                && item.spec.modifiers == shortcut.spec.modifiers {
                lines.append("\(shortcut.spec) (\(shortcut.name)) is also macOS’s “\(item.name)” shortcut.")
            }
        }
        let voiceOverKeys = HotkeySpec.control | HotkeySpec.option
        let onVoiceOverKeys = shortcuts.filter { $0.spec.modifiers == voiceOverKeys }
        if voiceOver, !onVoiceOverKeys.isEmpty {
            let names = onVoiceOverKeys.map { "\($0.spec)" }.joined(separator: ", ")
            lines.append("VoiceOver is on, and it uses ⌃⌥ for its own commands: \(names) may go to VoiceOver instead.")
        }
        return lines
    }
}
