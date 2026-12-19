import AppIntents
import AppKit
import ApplicationServices
import CapyCore
import UniformTypeIdentifiers

// The Toolbox's Shortcuts and Spotlight actions: Take Screenshot, Keep Awake, Shrink Files and the paste stack.
// Each one runs the same code as its menu, hub tile or shortcut, so a shot is saved and copied as usual, keep awake
// shows in the menu bar, and Shield and the lock apply the same way. On macOS 26, Spotlight lists every action here
// and can run it with its options; the most used ones also have Siri phrases (CapyShortcuts in CapyIntents.swift).

// MARK: Screenshot

enum ScreenshotMode: String, AppEnum {
    case area, screen, scrolling

    static let typeDisplayRepresentation = TypeDisplayRepresentation(name: "Screenshot")
    static let caseDisplayRepresentations: [Self: DisplayRepresentation] = [
        .area: DisplayRepresentation(title: "an area or window", subtitle: "Drag over an area, or click a window"),
        .screen: DisplayRepresentation(title: "the whole screen", subtitle: "The display under the pointer, straight away"),
        .scrolling: DisplayRepresentation(title: "a scrolling area", subtitle: "Pick an area, then scroll through it"),
    ]
}

struct TakeScreenshotIntent: AppIntent {
    static let title: LocalizedStringResource = "Take Screenshot"
    static let description = IntentDescription(
        "Take a Capy screenshot of an area, a window, the whole screen or a scrolling page. It is saved and copied as usual, and passed on to the next action as a PNG.",
        categoryName: "Toolbox")
    static let openAppWhenRun = false

    @Parameter(title: "Capture", default: .area) var mode: ScreenshotMode

    static var parameterSummary: some ParameterSummary { Summary("Take a screenshot of \(\.$mode)") }

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<IntentFile> {
        let app = try CapyIntentError.app()
        guard HotkeySpec.screenshotsOn(try? Data(contentsOf: CapyPaths.current().config)) else {
            throw CapyIntentError.action("Screenshots are turned off in Capy Space’s Settings › Toolbox.")
        }
        guard let tool = app.screenshots else { throw CapyIntentError.unavailable }
        guard !tool.isBusy else { throw CapyIntentError.action("Finish the screenshot you’ve started first.") }
        // Let Spotlight's or Siri's panel go away, so it isn't in the shot.
        try await Task.sleep(for: .milliseconds(350))
        switch await tool.captureForShortcut(scrolling: mode == .scrolling, wholeScreen: mode == .screen) {
        case .image(let png):
            return .result(value: IntentFile(data: png, filename: ShotGeometry.fileName(scrolling: mode == .scrolling), type: .png))
        case .shielded:
            throw CapyIntentError.action("Capy Shield is on, so the screenshot was saved to your Screenshots folder but not passed on.")
        case .cancelled:
            throw CapyIntentError.action("No screenshot was taken.")
        }
    }
}

// MARK: Keep awake

enum KeepAwakeDuration: String, AppEnum {
    case indefinitely, halfHour, hour, twoHours, fiveHours, eightHours

    /// The lengths the menu bar's Keep Awake submenu offers (KeepAwakeMenu.times); 0 runs until turned off.
    var minutes: Int {
        switch self {
        case .indefinitely: return 0
        case .halfHour: return 30
        case .hour: return 60
        case .twoHours: return 120
        case .fiveHours: return 300
        case .eightHours: return 480
        }
    }

    static let typeDisplayRepresentation = TypeDisplayRepresentation(name: "Keep awake for")
    static let caseDisplayRepresentations: [Self: DisplayRepresentation] = [
        .indefinitely: "until turned off", .halfHour: "30 minutes", .hour: "1 hour", .twoHours: "2 hours",
        .fiveHours: "5 hours", .eightHours: "8 hours",
    ]
}

struct KeepAwakeIntent: AppIntent {
    static let title: LocalizedStringResource = "Keep Mac Awake"
    static let description = IntentDescription(
        "Keep this Mac from sleeping until you turn it off or for a while, like the menu bar’s Keep Awake.",
        categoryName: "Toolbox")
    static let openAppWhenRun = false

    @Parameter(title: "For", default: .indefinitely) var duration: KeepAwakeDuration
    @Parameter(title: "Keep the screen on", default: true) var keepScreenOn: Bool

    static var parameterSummary: some ParameterSummary {
        Summary("Keep my Mac awake \(\.$duration)") { \.$keepScreenOn }
    }

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<Bool> & ProvidesDialog {
        let state = try await CapyIntentError.app().keepAwake(
            "/api/keepawake/start", body: ToolboxActions.keepAwakeBody(minutes: duration.minutes, keepScreenOn: keepScreenOn))
        return .result(value: state.active, dialog: IntentDialog(stringLiteral: Self.sentence(state)))
    }

    static func sentence(_ state: ToolboxActions.KeepAwakeState) -> String {
        ToolboxActions.keepAwakeSentence(state) { DateFormatter.localizedString(from: $0, dateStyle: .none, timeStyle: .short) }
    }
}

struct StopKeepAwakeIntent: AppIntent {
    static let title: LocalizedStringResource = "Turn Off Keep Awake"
    static let description = IntentDescription("Let this Mac sleep as usual again.", categoryName: "Toolbox")
    static let openAppWhenRun = false

    @MainActor func perform() async throws -> some IntentResult & ProvidesDialog {
        let state = try await CapyIntentError.app().keepAwake("/api/keepawake/stop", body: [:])
        return .result(dialog: IntentDialog(stringLiteral: KeepAwakeIntent.sentence(state)))
    }
}

// MARK: Shrink files

enum ShrinkLevel: String, AppEnum {
    case light, balanced, small

    static let typeDisplayRepresentation = TypeDisplayRepresentation(name: "How small")
    static let caseDisplayRepresentations: [Self: DisplayRepresentation] = [
        .light: DisplayRepresentation(title: "Light", subtitle: "Best quality, a little smaller"),
        .balanced: DisplayRepresentation(title: "Balanced", subtitle: "Much smaller, still looks good"),
        .small: DisplayRepresentation(title: "Smallest", subtitle: "For email and chat"),
    ]
}

struct ShrinkFilesIntent: AppIntent {
    static let title: LocalizedStringResource = "Shrink Files"
    static let description = IntentDescription(
        "Make pictures, PDFs and videos smaller on this Mac with Quick file fixes. The smaller copies are saved beside the originals and passed on to the next action; a file that can’t get smaller is passed on as it is.",
        categoryName: "Toolbox")
    static let openAppWhenRun = false

    // supportedTypeIdentifiers rather than supportedContentTypes, which needs macOS 15.
    @Parameter(title: "Files", supportedTypeIdentifiers: ["public.image", "public.movie", "com.adobe.pdf"],
               requestValueDialog: "Which files should Capy shrink?")
    var files: [IntentFile]
    @Parameter(title: "How small", default: .balanced) var level: ShrinkLevel

    static var parameterSummary: some ParameterSummary { Summary("Shrink \(\.$files)") { \.$level } }

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<[IntentFile]> & ProvidesDialog {
        guard !files.isEmpty else { throw CapyIntentError.action("Choose the files to shrink.") }
        guard files.count <= 200 else { throw CapyIntentError.action("Choose up to 200 files at a time.") }
        var scoped: [URL] = []
        defer { scoped.forEach { $0.stopAccessingSecurityScopedResource() } }
        var urls: [URL] = []
        var copies: URL?
        for file in files {
            if let url = file.fileURL {
                if url.startAccessingSecurityScopedResource() { scoped.append(url) }
                urls.append(url)
            } else {
                // A file made earlier in the shortcut has no place on disk yet: shrink a copy in a temporary folder.
                let folder = try copies ?? Self.temporaryFolder()
                copies = folder
                let url = folder.appendingPathComponent(Self.safeName(file.filename, index: urls.count))
                try file.data.write(to: url, options: .withoutOverwriting)
                urls.append(url)
            }
        }
        let outcome = try await CapyIntentError.app().shrink(urls, level: level.rawValue)
        let sentence = ToolboxActions.shrinkSentence(outcome) { ByteCountFormatter.string(fromByteCount: $0, countStyle: .file) }
        if outcome.files.isEmpty { throw CapyIntentError.action(sentence) }
        return .result(value: outcome.files.map { IntentFile(fileURL: URL(fileURLWithPath: $0)) },
                       dialog: IntentDialog(stringLiteral: sentence))
    }

    private static func temporaryFolder() throws -> URL {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("Capy Shrink/\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return folder
    }

    private static func safeName(_ name: String, index: Int) -> String {
        let clean = name.replacingOccurrences(of: "/", with: "-").replacingOccurrences(of: ":", with: "-")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return clean.isEmpty || clean.hasPrefix(".") ? "File \(index + 1)\(clean)" : "\(index + 1) \(clean)"
    }
}

// MARK: Paste stack

struct PasteNextIntent: AppIntent {
    static let title: LocalizedStringResource = "Paste Next from Paste Stack"
    static let description = IntentDescription(
        "Take the next clip off the paste stack and paste it into the app in front, like the Paste next shortcut. Turn off Paste to only copy it.",
        categoryName: "Toolbox")
    static let openAppWhenRun = false

    @Parameter(title: "Paste", description: "Paste into the app in front. Off: copy only.", default: true) var paste: Bool

    static var parameterSummary: some ParameterSummary {
        Summary("Paste the next clip from the paste stack") { \.$paste }
    }

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let app = try CapyIntentError.app()
        // Spotlight's panel or Siri closes first, so the paste lands in the app that was in front.
        let next = try await app.pasteNextFromStack(client: try await app.readyClient(), paste: paste,
                                                    settle: .milliseconds(paste ? 350 : 0))
        return .result(value: next.text, dialog: IntentDialog(stringLiteral: ToolboxActions.queued(next.remaining)))
    }
}

struct AddToPasteStackIntent: AppIntent {
    static let title: LocalizedStringResource = "Add Last Copy to Paste Stack"
    static let description = IntentDescription(
        "Queue the clip you copied last at the end of the paste stack, as ⌥S does in the clipboard list.",
        categoryName: "Toolbox")
    static let openAppWhenRun = false

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<Int> & ProvidesDialog {
        let (preview, count) = try await CapyIntentError.app().addNewestClipToStack()
        let queued = count == 1 ? "It’s the only clip queued." : "\(count) clips are queued."
        return .result(value: count, dialog: IntentDialog(stringLiteral: "Added “\(preview)” to the paste stack. \(queued)"))
    }
}

struct ClearPasteStackIntent: AppIntent {
    static let title: LocalizedStringResource = "Clear Paste Stack"
    static let description = IntentDescription("Empty the paste stack. Your clipboard history stays as it is.",
                                               categoryName: "Toolbox")
    static let openAppWhenRun = false

    @MainActor func perform() async throws -> some IntentResult & ProvidesDialog {
        try await CapyIntentError.app().setPasteStack([])
        return .result(dialog: "The paste stack is empty.")
    }
}

// MARK: What the actions run

extension AppDelegate {
    /// POST a keep-awake route and read back the state; the menu bar's Keep Awake item follows along.
    func keepAwake(_ path: String, body: [String: Any]) async throws -> ToolboxActions.KeepAwakeState {
        let client = try await readyClient()
        let reply = await client.request(path, body: body, includeErrors: true)
        guard let state = ToolboxActions.keepAwakeState(from: reply) else {
            throw CapyIntentError.action(reply?["error"] as? String ?? "Couldn’t change Keep Awake.")
        }
        keepAwakeMenu?.refresh()
        return state
    }

    /// Shrink files with Quick file fixes and wait for the job (an hour at most, for long videos). Stopping the
    /// shortcut stops the job too.
    func shrink(_ files: [URL], level: String) async throws -> ToolboxActions.ShrinkOutcome {
        let client = try await readyClient()
        let start = await client.request("/api/filefix/start", body: ["op": "shrink", "paths": files.map(\.path),
                                                                      "opts": ["level": level]], includeErrors: true)
        guard let id = start?["id"] as? String else {
            throw CapyIntentError.action(start?["error"] as? String ?? "Capy couldn’t shrink those files.")
        }
        var missed = 0
        for _ in 0..<7200 {
            let reply = await client.request("/api/filefix/job", body: ["id": id])
            if let outcome = ToolboxActions.shrinkOutcome(from: reply) { return outcome }
            missed = reply == nil ? missed + 1 : 0
            if missed >= 10 { throw CapyIntentError.unavailable }
            do {
                try await Task.sleep(for: .milliseconds(500))
            } catch {
                client.call("/api/filefix/cancel", body: ["id": id])
                throw error
            }
        }
        throw CapyIntentError.action("Shrinking is taking more than an hour. It carries on in Quick file fixes.")
    }

    /// Copy the next clip on the paste stack and, with `paste`, press ⌘V in the app in front. A clip deleted from
    /// history since it was queued is skipped. Returns the clip's text ("" for a picture) and how many are left.
    func pasteNextFromStack(client: HubClient, paste: Bool = true,
                            settle: Duration = .zero) async throws -> (text: String, remaining: Int) {
        for _ in 0...ClipboardMenu.stackLimit {
            let next = await client.request(ClipboardMenu.stackNextPath, body: [:], includeErrors: true)
            try Self.throwIfLocked(next)
            guard let next else { throw CapyIntentError.unavailable }
            guard let id = ClipboardMenu.nextID(from: next) else {
                throw CapyIntentError.action("The paste stack is empty. Add clips with ⌥S in the clipboard list, or with Add Last Copy to Paste Stack.")
            }
            let remaining = (next["remaining"] as? NSNumber)?.intValue ?? 0
            let copied = await client.request(ClipboardMenu.copyPath(id), body: ["plain": false], includeErrors: true)
            try Self.throwIfLocked(copied)
            guard copied?["ok"] as? Bool == true else { continue }
            let text = NSPasteboard.general.string(forType: .string) ?? ""
            guard paste else { return (text, remaining) }
            guard AXIsProcessTrusted() else {
                // Pasting types ⌘V into the other app, which macOS allows only with Accessibility access.
                _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary)
                throw CapyIntentError.action("The clip is copied. To paste it for you, allow Capy Space under System Settings › Privacy & Security › Accessibility.")
            }
            if settle > .zero { try? await Task.sleep(for: settle) }
            StatusPopover.pressCommandV()
            return (text, remaining)
        }
        throw CapyIntentError.action("The clips in the paste stack are no longer in your clipboard history.")
    }

    /// Queue the newest clip in history at the end of the paste stack. Returns its preview and the new length.
    func addNewestClipToStack() async throws -> (preview: String, count: Int) {
        let client = try await readyClient()
        let page = await client.request(ClipboardMenu.path(query: "", limit: ClipboardMenu.pageSize), includeErrors: true)
        try Self.throwIfLocked(page)
        guard let newest = ToolboxActions.newestClip(in: ClipboardMenu.page(from: page)?.entries ?? []) else {
            throw CapyIntentError.action("Your clipboard history is empty. Copy something first.")
        }
        let current = await client.request(ClipboardMenu.stackPath, includeErrors: true)
        try Self.throwIfLocked(current)
        guard let stack = ClipboardMenu.stackIDs(from: current) else { throw CapyIntentError.unavailable }
        guard let updated = ToolboxActions.adding(newest.id, to: stack) else {
            throw CapyIntentError.action(stack.contains(newest.id) ? "That clip is already in the paste stack."
                : "The paste stack is full. It holds \(ClipboardMenu.stackLimit) clips.")
        }
        let saved = try await setPasteStack(updated)
        return (ClipboardMenu.preview(newest.text, limit: 60), saved.count)
    }

    @discardableResult
    func setPasteStack(_ ids: [Int64]) async throws -> [Int64] {
        let client = try await readyClient()
        let reply = await client.request(ClipboardMenu.stackPath, body: ["ids": ids], includeErrors: true)
        try Self.throwIfLocked(reply)
        guard let saved = ClipboardMenu.stackIDs(from: reply) else {
            throw CapyIntentError.action(reply?["error"] as? String ?? "Couldn’t change the paste stack.")
        }
        return saved
    }

    private static func throwIfLocked(_ reply: [String: Any]?) throws {
        if reply?["locked"] as? Bool == true {
            throw CapyIntentError.action("Capy Space is locked. Open it and unlock with Touch ID to use the paste stack.")
        }
    }
}
