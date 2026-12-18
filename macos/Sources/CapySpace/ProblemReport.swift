import AppKit
import CapyCore
import ServiceManagement

/// Report a Problem: one zip on the Desktop with Capy's recent logs and basic facts about this Mac, after LogScrubber
/// has removed keys, tokens, passwords, email addresses and the account name. Nothing is sent anywhere; the person
/// reviews the zip and attaches it to an issue themselves. It works while the service is down, which is when it's
/// needed most.
@MainActor
final class ProblemReport {
    private let paths: CapyPaths
    private var running = false
    /// Extra lines for system.txt from the app (service state, update channel), gathered on the main thread.
    var details: (() -> [String])?
    var log: ((String) -> Void)?

    /// The newest part of each log is enough to see what went wrong.
    nonisolated static let maxBytesPerLog = 2 * 1024 * 1024
    nonisolated static let logNames = ["myrecall.log", "myrecall.log.1", "console.log", "overlay-mac.log", "setup.log",
                                       "deepthink.log", "fileindex.log", "clicktodo.log", "captions.log"]
    /// Settings that help diagnose a problem and say nothing about the person (no sites, teams, cities or keys).
    nonisolated static let safeSettings: Set<String> = [
        "web_port", "hub_style", "theme", "interval_seconds", "idle_pause_seconds", "retention_days", "low_power",
        "power_save", "power_pause_history_on_saver", "llm_context_tokens", "llm_threads", "llm_smart",
        "llm_unload_idle_minutes", "llm_unload_on_battery_minutes", "meetings_detect", "fileindex", "clipboard_history",
        "clipboard_images", "wake_word", "screen_aware", "web_auto", "model_updates", "lock_with_hello", "lock_minutes",
        "mac_hotkey", "mac_minibar_hotkey", "mac_clipboard_hotkey", "mac_captions_hotkey", "mac_clicktodo_hotkey",
        "mac_screenshot_hotkey", "mac_scrollshot_hotkey",
        "exclude_private", "redact_secrets", "sim_auto", "sim_mode", "capy_memory", "capy_learn",
    ]

    init(paths: CapyPaths) {
        self.paths = paths
    }

    func run() {
        guard !running else { return }
        running = true
        let extra = details?() ?? []
        let root = paths.root
        let token = paths.readToken()
        Task.detached(priority: .userInitiated) {
            let result = Result { try Self.build(root: root, secrets: [token].compactMap { $0 }, extra: extra) }
            await MainActor.run { [weak self] in
                self?.running = false
                self?.finished(result)
            }
        }
    }

    private func finished(_ result: Result<URL, Error>) {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        switch result {
        case .success(let zip):
            log?("problem report saved")
            alert.messageText = "Problem report saved to your Desktop"
            alert.informativeText = "\(zip.lastPathComponent) has Capy’s recent logs and basic details about this Mac. "
                + "Keys, tokens, passwords, email addresses and your account name were removed, but please look through "
                + "it before you share it: logs can mention app names or window titles.\n\nNothing was sent. To report "
                + "the problem, open an issue on GitHub and attach the zip."
            alert.addButton(withTitle: "Show in Finder")
            alert.addButton(withTitle: "Open an Issue…")
            alert.addButton(withTitle: "Done")
            switch alert.runModal() {
            case .alertFirstButtonReturn: NSWorkspace.shared.activateFileViewerSelecting([zip])
            case .alertSecondButtonReturn:
                NSWorkspace.shared.activateFileViewerSelecting([zip])
                if let url = Self.issueURL() { NSWorkspace.shared.open(url) }
            default: break
            }
        case .failure(let error):
            log?("problem report failed: \(error.localizedDescription)")
            alert.messageText = "Couldn’t save the problem report"
            alert.informativeText = error.localizedDescription
            alert.addButton(withTitle: "OK")
            alert.runModal()
        }
    }

    nonisolated static func issueURL() -> URL? {
        var components = URLComponents(string: "https://github.com/bschmidy10/capy-space/issues/new")
        let build = AppBuild.installed
        components?.queryItems = [
            URLQueryItem(name: "title", value: "Mac: "),
            URLQueryItem(name: "body", value: """
                **What happened?**


                **What did you expect?**


                Capy Space \(build.label), macOS \(ProcessInfo.processInfo.operatingSystemVersionString)

                _Drag the problem report zip from your Desktop here._
                """),
        ]
        return components?.url
    }

    /// Writes the zip and returns its location. Runs off the main thread.
    nonisolated static func build(root: URL, secrets: [String], extra: [String]) throws -> URL {
        let fm = FileManager.default
        let stamp = Self.stamp()
        let name = "Capy Space Problem Report \(stamp)"
        let staging = fm.temporaryDirectory.appendingPathComponent("capy-report-\(UUID().uuidString)", isDirectory: true)
        let folder = staging.appendingPathComponent(name, isDirectory: true)
        try fm.createDirectory(at: folder.appendingPathComponent("logs"), withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: staging) }

        var allSecrets = secrets
        let config = Self.readConfig(root.appendingPathComponent("config.json"))
        for key in ["web_brave_key"] {
            if let value = config?[key] as? String { allSecrets.append(value) }
        }
        let scrubber = LogScrubber(secrets: allSecrets, home: NSHomeDirectory())

        var included: [String] = []
        let data = root.appendingPathComponent("data", isDirectory: true)
        for logName in logNames {
            let source = data.appendingPathComponent(logName)
            guard let text = tail(of: source, bytes: maxBytesPerLog) else { continue }
            try scrubber.scrub(text).write(to: folder.appendingPathComponent("logs/" + logName), atomically: true, encoding: .utf8)
            included.append(logName)
        }

        var lines = systemLines()
        lines += extra
        lines.append("")
        lines.append("Logs included (last \(maxBytesPerLog / 1024 / 1024) MB of each): "
                     + (included.isEmpty ? "none found" : included.joined(separator: ", ")))
        if let config {
            lines.append("")
            lines.append("Settings (only ones that say nothing about you):")
            for key in config.keys.sorted() where safeSettings.contains(key) {
                lines.append("  \(key): \(String(describing: config[key]!))")
            }
        }
        lines.append("")
        lines.append("Removed from this report: keys and tokens, passwords, sign-in codes, email addresses, ID numbers "
                     + "and your account name. Screen history, notes, chats and files are never included.")
        try scrubber.scrub(lines.joined(separator: "\n") + "\n")
            .write(to: folder.appendingPathComponent("system.txt"), atomically: true, encoding: .utf8)

        let desktop = fm.urls(for: .desktopDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Desktop")
        var zip = desktop.appendingPathComponent(name + ".zip")
        var attempt = 2
        while fm.fileExists(atPath: zip.path) {
            zip = desktop.appendingPathComponent("\(name) \(attempt).zip")
            attempt += 1
        }
        let ditto = Process()
        ditto.executableURL = URL(fileURLWithPath: "/usr/bin/ditto")
        ditto.arguments = ["-c", "-k", "--sequesterRsrc", "--keepParent", folder.path, zip.path]
        try ditto.run()
        ditto.waitUntilExit()
        guard ditto.terminationStatus == 0, fm.fileExists(atPath: zip.path) else {
            throw CocoaError(.fileWriteUnknown, userInfo: [NSLocalizedDescriptionKey: "The zip couldn’t be written to your Desktop."])
        }
        return zip
    }

    nonisolated private static func stamp() -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd 'at' HH.mm.ss"
        return formatter.string(from: Date())
    }

    nonisolated private static func readConfig(_ url: URL) -> [String: Any]? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    /// The last `bytes` of a text file, starting at a line boundary. Nil when it doesn't exist or is empty.
    nonisolated static func tail(of url: URL, bytes: Int) -> String? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        guard let size = try? handle.seekToEnd(), size > 0 else { return nil }
        let start = size > UInt64(bytes) ? size - UInt64(bytes) : 0
        try? handle.seek(toOffset: start)
        guard var data = try? handle.readToEnd() else { return nil }
        if start > 0, let newline = data.firstIndex(of: 0x0A) { data = data.suffix(from: data.index(after: newline)) }
        return String(decoding: data, as: UTF8.self)
    }

    nonisolated private static func sysctl(_ name: String) -> String? {
        var size = 0
        guard sysctlbyname(name, nil, &size, nil, 0) == 0, size > 0 else { return nil }
        var buffer = [CChar](repeating: 0, count: size)
        guard sysctlbyname(name, &buffer, &size, nil, 0) == 0 else { return nil }
        return String(cString: buffer)
    }

    nonisolated private static func systemLines() -> [String] {
        let info = ProcessInfo.processInfo
        let build = AppBuild.installed
        var lines = [
            "Capy Space problem report",
            "Created: \(ISO8601DateFormatter().string(from: Date()))",
            "App: \(build.label.isEmpty ? "development build" : build.label)",
            "Install: \(ServiceSupervisor.bundledRuntime != nil ? "disk image (bundled runtime)" : "source checkout (install-mac.sh)")",
            "App location: \(Bundle.main.bundlePath)",
            "macOS: \(info.operatingSystemVersionString)",
            "Mac: \(sysctl("hw.model") ?? "unknown")",
            "Chip: \(sysctl("machdep.cpu.brand_string") ?? "unknown")",
            "Memory: \(info.physicalMemory / 1_073_741_824) GB",
            "Processors: \(info.activeProcessorCount)",
            "Low Power Mode: \(info.isLowPowerModeEnabled ? "on" : "off")",
            "Thermal state: \(info.thermalState.rawValue)",
            "Uptime: \(Int(info.systemUptime / 3600)) h",
        ]
        if let values = try? URL(fileURLWithPath: NSHomeDirectory())
            .resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey, .volumeTotalCapacityKey]),
           let free = values.volumeAvailableCapacityForImportantUsage, let total = values.volumeTotalCapacity {
            lines.append("Disk: \(free / 1_000_000_000) GB free of \(total / 1_000_000_000) GB")
        }
        return lines
    }
}
