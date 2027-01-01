#if canImport(Darwin)
import Darwin
#endif
import Foundation

/// The permission to read and control other apps. System Settings calls it Accessibility up to macOS 26, Device Control
/// and Data Access in 27.0 to 27.2, and System & App Protection Override from 27.3. From 27.3 an app's request shows
/// nothing, so the person adds the app with +. app/platform_macos.py has the same names.
public enum AppControlPermission {
    public static func name(major: Int, minor: Int) -> String {
        if (major, minor) >= (27, 3) { return "System & App Protection Override" }
        return major == 27 ? "Device Control and Data Access" : "Accessibility"
    }

    /// Whether the person adds Capy to the list by hand.
    public static func addedByHand(major: Int, minor: Int) -> Bool { (major, minor) >= (27, 3) }

    /// Ends a sentence that starts with what this turns on: "To paste for you, ".
    public static func steps(major: Int, minor: Int) -> String {
        "allow Capy Space in System Settings › Privacy & Security › " + name(major: major, minor: minor)
            + (addedByHand(major: major, minor: minor) ? ": click + and choose Capy Space." : ".")
    }

    public static var name: String { name(major: mac.major, minor: mac.minor) }
    public static var addedByHand: Bool { addedByHand(major: mac.major, minor: mac.minor) }
    public static var steps: String { steps(major: mac.major, minor: mac.minor) }

    /// From the kernel: ProcessInfo can give an older number to an app built with an older SDK.
    private static let mac: (major: Int, minor: Int) = {
        #if canImport(Darwin)
        var size = 32
        var bytes = [UInt8](repeating: 0, count: size)
        if sysctlbyname("kern.osproductversion", &bytes, &size, nil, 0) == 0 {
            let parts = String(decoding: bytes.prefix { $0 != 0 }, as: UTF8.self).split(separator: ".").compactMap { Int($0) }
            if let major = parts.first { return (major, parts.dropFirst().first ?? 0) }
        }
        #endif
        let version = ProcessInfo.processInfo.operatingSystemVersion
        return (version.majorVersion, version.minorVersion)
    }()
}

/// The Mac permissions Capy Space uses, what each one is for, and where System Settings shows it. The checkup screen
/// (PermissionsCheckup.swift) reads the live state; this is the part that doesn't need AppKit, so it is unit-tested.
public enum MacPermission: String, CaseIterable, Sendable {
    case screenRecording
    case accessibility
    case inputMonitoring
    case microphone
    case speechRecognition
    case automation
    case notifications

    public var title: String {
        switch self {
        case .screenRecording: "Screen Recording"
        case .accessibility: AppControlPermission.name
        case .inputMonitoring: "Input Monitoring"
        case .microphone: "Microphone"
        case .speechRecognition: "Speech Recognition"
        case .automation: "Automation (browsers)"
        case .notifications: "Notifications"
        }
    }

    /// What stops working without it, in one sentence.
    public var purpose: String {
        switch self {
        case .screenRecording:
            "Screen history, Click to Do, and Ask about my screen."
        case .accessibility:
            "Pasting for you, Fix text, snippets, and working in app windows when you ask."
                + (AppControlPermission.addedByHand ? " In System Settings, click + and choose Capy Space." : "")
        case .inputMonitoring:
            "Double-tap ⌘ to open or close Capy Space and hold ⌘ to talk."
        case .microphone:
            "Meeting notes, hold ⌘ to talk, and “Hey Capy”."
        case .speechRecognition:
            "Turning your speech into text on this Mac while you hold ⌘."
        case .automation:
            "Skipping private browser windows and sites you excluded from history."
        case .notifications:
            "Telling you when a meeting summary or an alert is ready."
        }
    }

    /// SF Symbol for the row.
    public var symbol: String {
        switch self {
        case .screenRecording: "rectangle.dashed.badge.record"
        case .accessibility: "accessibility"
        case .inputMonitoring: "keyboard"
        case .microphone: "mic"
        case .speechRecognition: "waveform"
        case .automation: "safari"
        case .notifications: "bell.badge"
        }
    }

    /// Needed for Capy's core feature, screen history; the others are for optional features.
    public var isEssential: Bool { self == .screenRecording }

    /// The pane in System Settings › Privacy & Security (or Notifications) that lists Capy Space.
    public func settingsURL(bundleIdentifier: String = "io.github.bschmidy10.capyspace") -> URL? {
        let privacy = "x-apple.systempreferences:com.apple.preference.security?"
        switch self {
        case .screenRecording: return URL(string: privacy + "Privacy_ScreenCapture")
        case .accessibility: return URL(string: privacy + "Privacy_Accessibility")
        case .inputMonitoring: return URL(string: privacy + "Privacy_ListenEvent")
        case .microphone: return URL(string: privacy + "Privacy_Microphone")
        case .speechRecognition: return URL(string: privacy + "Privacy_SpeechRecognition")
        case .automation: return URL(string: privacy + "Privacy_Automation")
        case .notifications:
            let id = bundleIdentifier.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(.init(charactersIn: ".-"))) ?? ""
            return URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=" + id)
        }
    }

    /// The `tccutil` service name, for resetting Capy's entry when it is removed from the Mac. Nil: not a TCC service.
    public var tccService: String? {
        switch self {
        case .screenRecording: "ScreenCapture"
        case .accessibility: "Accessibility"
        case .inputMonitoring: "ListenEvent"
        case .microphone: "Microphone"
        case .speechRecognition: "SpeechRecognition"
        case .automation: "AppleEvents"
        case .notifications: nil
        }
    }
}

public extension MacPermission {
    /// Capy's service reads these when it starts, so allowing one while it runs only counts after a restart.
    static func needsServiceRestart(before: Set<MacPermission>, after: Set<MacPermission>) -> Bool {
        let readAtStart: Set<MacPermission> = [.screenRecording, .accessibility]
        return !after.subtracting(before).isDisjoint(with: readAtStart)
    }
}

/// What the checkup shows for one permission.
public enum PermissionState: Equatable, Sendable {
    case allowed
    case denied
    case notAsked
    /// Partly allowed, e.g. Automation for some browsers only. The text names which.
    case partial(String)
    /// The Mac can't tell without asking (for example, no browser is running to check Automation against).
    case unknown

    public var label: String {
        switch self {
        case .allowed: "Allowed"
        case .denied: "Not allowed"
        case .notAsked: "Not asked yet"
        case .partial(let detail): detail
        case .unknown: "Can’t check right now"
        }
    }

    public var isAllowed: Bool { self == .allowed }

    /// Whether the main button asks macOS directly (a first-time prompt) instead of opening System Settings.
    public var canPrompt: Bool { self == .notAsked }
}

public extension Collection where Element == (MacPermission, PermissionState) {
    /// One line for the menu and the first-run notice: "All set" or what still needs a look.
    var checkupSummary: String {
        let missing = filter { !$0.1.isAllowed }.map(\.0)
        if missing.isEmpty { return "All permissions allowed" }
        if missing.contains(.screenRecording) { return "Screen Recording is off: screen history can’t record" }
        return missing.count == 1 ? "\(missing[0].title) is off" : "\(missing.count) permissions are off"
    }
}
