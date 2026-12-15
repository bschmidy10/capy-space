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

enum CapyIntentError: LocalizedError {
    case unavailable, action(String)

    @MainActor static func app() throws -> AppDelegate {
        guard let app = NSApp?.delegate as? AppDelegate else { throw Self.unavailable }
        return app
    }

    var errorDescription: String? {
        switch self {
        case .unavailable: return "Open Capy Space and wait for its local service to start."
        case .action(let message): return message
        }
    }
}
