import AppIntents
import AppKit

struct OpenCapyIntent: AppIntent {
    static let title: LocalizedStringResource = "Open Capy Space"
    static let description = IntentDescription("Open the Capy Space overlay on your current display.")
    static let openAppWhenRun = true

    @MainActor func perform() async throws -> some IntentResult {
        let app = try CapyIntentError.app()
        app.showCapy()
        return .result()
    }
}

enum MeetingAudioSource: String, AppEnum {
    case both, mic, system

    static let typeDisplayRepresentation = TypeDisplayRepresentation(name: "Audio source")
    static let caseDisplayRepresentations: [Self: DisplayRepresentation] = [
        .both: "Microphone and system audio", .mic: "Microphone", .system: "System audio"
    ]
}

struct StartMeetingNotesIntent: AppIntent {
    static let title: LocalizedStringResource = "Start Meeting Notes"
    static let description = IntentDescription("Start taking meeting notes using the audio source you choose.")
    static let openAppWhenRun = true

    @Parameter(title: "Audio source", default: .both) var source: MeetingAudioSource

    static var parameterSummary: some ParameterSummary {
        Summary("Start meeting notes using \(\.$source)")
    }

    @MainActor func perform() async throws -> some IntentResult & ProvidesDialog {
        let app = try CapyIntentError.app()
        try await app.startMeetingNotes(sources: source.rawValue)
        return .result(dialog: "Capy Space is taking meeting notes.")
    }
}

struct PauseScreenHistoryIntent: AppIntent {
    static let title: LocalizedStringResource = "Pause Screen History"
    static let description = IntentDescription("Pause new screen history captures in Capy Space.")
    static let openAppWhenRun = true

    @MainActor func perform() async throws -> some IntentResult & ProvidesDialog {
        let app = try CapyIntentError.app()
        try await app.pauseScreenHistory()
        return .result(dialog: "Capy Space screen history is paused.")
    }
}

struct AskCapyIntent: AppIntent {
    static let title: LocalizedStringResource = "Ask Capy"
    static let description = IntentDescription(
        "Ask Capy Space a question and get the answer back. Capy picks chat, your files, screen history, meetings or live info, all on this Mac.")
    static let openAppWhenRun = false

    @Parameter(title: "Question", inputOptions: String.IntentInputOptions(multiline: true),
               requestValueDialog: "What would you like to ask Capy?")
    var question: String

    static var parameterSummary: some ParameterSummary { Summary("Ask Capy \(\.$question)") }

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let answer = try await CapyIntentError.app().answer(try CapyIntentError.text(question))
        return .result(value: answer, dialog: IntentDialog(stringLiteral: answer))
    }
}

struct SearchHistoryIntent: AppIntent {
    static let title: LocalizedStringResource = "Search My History"
    static let description = IntentDescription("Search what you saw on screen, in Capy Space's screen history.")
    static let openAppWhenRun = true

    @Parameter(title: "Search for", requestValueDialog: "What are you looking for in your history?")
    var query: String

    static var parameterSummary: some ParameterSummary { Summary("Search my history for \(\.$query)") }

    @MainActor func perform() async throws -> some IntentResult {
        let query = try CapyIntentError.text(query)
        try await CapyIntentError.app().search("What did I see about \(query)?")
        return .result()
    }
}

struct SearchFilesIntent: AppIntent {
    static let title: LocalizedStringResource = "Search My Files"
    static let description = IntentDescription("Find documents and photos by meaning in Capy Space's file index.")
    static let openAppWhenRun = true

    @Parameter(title: "Search for", requestValueDialog: "Which file are you looking for?")
    var query: String

    static var parameterSummary: some ParameterSummary { Summary("Search my files for \(\.$query)") }

    @MainActor func perform() async throws -> some IntentResult {
        let query = try CapyIntentError.text(query)
        try await CapyIntentError.app().search("Find files: \(query)")
        return .result()
    }
}

struct SummarizeClipboardIntent: AppIntent {
    static let title: LocalizedStringResource = "Summarize Clipboard"
    static let description = IntentDescription("Summarize the text on the clipboard in a few bullet points, on this Mac.")
    static let openAppWhenRun = false

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let summary = try await CapyIntentError.app().summarizeClipboard()
        return .result(value: summary, dialog: IntentDialog(stringLiteral: summary))
    }
}

/// Siri phrases and Spotlight suggestions for the most used actions; every action (the Toolbox ones are in
/// ToolboxIntents.swift) is also in the Shortcuts app and, on macOS 26, in Spotlight. macOS shows at most 10 of these,
/// so Shrink Files, Turn Off Keep Awake and the other paste stack actions are left to Shortcuts and Spotlight.
struct CapyShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AskCapyIntent(), phrases: ["Ask \(.applicationName)", "Ask \(.applicationName) a question"],
                    shortTitle: "Ask Capy", systemImageName: "bubble.left.and.text.bubble.right")
        AppShortcut(intent: SearchHistoryIntent(), phrases: ["Search my history in \(.applicationName)",
                                                             "Search \(.applicationName) history"],
                    shortTitle: "Search My History", systemImageName: "clock.arrow.circlepath")
        AppShortcut(intent: SearchFilesIntent(), phrases: ["Search my files in \(.applicationName)",
                                                           "Find a file with \(.applicationName)"],
                    shortTitle: "Search My Files", systemImageName: "doc.text.magnifyingglass")
        AppShortcut(intent: SummarizeClipboardIntent(), phrases: ["Summarize my clipboard with \(.applicationName)",
                                                                  "\(.applicationName) summarize clipboard"],
                    shortTitle: "Summarize Clipboard", systemImageName: "list.clipboard")
        AppShortcut(intent: StartMeetingNotesIntent(), phrases: ["Start meeting notes in \(.applicationName)",
                                                                 "Take meeting notes with \(.applicationName)"],
                    shortTitle: "Start Meeting Notes", systemImageName: "waveform")
        AppShortcut(intent: PauseScreenHistoryIntent(), phrases: ["Pause \(.applicationName) screen history"],
                    shortTitle: "Pause Screen History", systemImageName: "pause.circle")
        AppShortcut(intent: OpenCapyIntent(), phrases: ["Open \(.applicationName)"],
                    shortTitle: "Open Capy Space", systemImageName: "pawprint")
        AppShortcut(intent: TakeScreenshotIntent(), phrases: ["Take a screenshot with \(.applicationName)",
                                                              "\(.applicationName) screenshot"],
                    shortTitle: "Take Screenshot", systemImageName: "camera.viewfinder")
        AppShortcut(intent: KeepAwakeIntent(), phrases: ["Keep my Mac awake with \(.applicationName)",
                                                         "\(.applicationName) keep awake"],
                    shortTitle: "Keep Mac Awake", systemImageName: "cup.and.saucer")
        AppShortcut(intent: PasteNextIntent(), phrases: ["Paste next with \(.applicationName)",
                                                         "\(.applicationName) paste next"],
                    shortTitle: "Paste Next", systemImageName: "square.stack.3d.up")
    }
}

enum CapyIntentError: LocalizedError {
    case unavailable, action(String)

    @MainActor static func app() throws -> AppDelegate {
        guard let app = NSApp?.delegate as? AppDelegate else { throw Self.unavailable }
        return app
    }

    /// The trimmed text of a String parameter, or an error when it is blank.
    static func text(_ value: String) throws -> String {
        let text = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { throw Self.action("Type something for Capy to look up.") }
        return text
    }

    var errorDescription: String? {
        switch self {
        case .unavailable: return "Open Capy Space and wait for its local service to start."
        case .action(let message): return message
        }
    }
}
