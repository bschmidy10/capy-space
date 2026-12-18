import AVFoundation
import Speech

/// Live speech-to-text for voice mode, with the Mac's on-device recognizer only: audio never leaves the Mac. The
/// microphone and the recognizer run only between `start` and `finish`/`cancel`; each session gets a fresh audio
/// engine that is released afterwards, so nothing stays open between holds.
///
/// On macOS 26 and later a hold uses Apple's SpeechAnalyzer (SpeechTranscriber), which makes about a quarter of the
/// mistakes SFSpeechRecognizer does. Its language model is a shared system asset: until macOS has it for the Mac's
/// language (fetched in the background after the first hold), and on macOS 14-15, holds use SFSpeechRecognizer.
@MainActor
final class SpeechCapture {
    enum Problem: Error {
        case askedForMicrophone, microphoneDenied, askedForSpeech, speechDenied, noLanguage(String), noMicrophone
        case failed(String)

        var message: String {
            switch self {
            case .askedForMicrophone, .askedForSpeech:
                return "Allow access when macOS asks, then hold ⌘ again."
            case .microphoneDenied:
                return "Turn on Capy Space under System Settings › Privacy & Security › Microphone."
            case .speechDenied:
                return "Turn on Capy Space under System Settings › Privacy & Security › Speech Recognition."
            case .noLanguage(let name):
                return "On-device speech for \(name) isn't installed. Turn on Dictation in System Settings › Keyboard to add it."
            case .noMicrophone:
                return "No microphone is available."
            case .failed(let detail):
                return "Couldn't start listening: \(detail)"
            }
        }
    }

    private var recognizer: SFSpeechRecognizer?
    private var modern: AnyObject?  // a ModernSession on macOS 26+, while a hold uses SpeechAnalyzer
    private var engine: AVAudioEngine?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var latest = ""
    private var completion: ((String) -> Void)?
    private var deadline: Task<Void, Never>?
    private var session = 0

    var isRunning: Bool { engine != nil }

    init() {
        // Someone who already allowed speech recognition uses voice: get SpeechAnalyzer's model ready before the
        // first hold. Everyone else gets it after their first hold.
        if SFSpeechRecognizer.authorizationStatus() == .authorized { Self.prepareModern() }
    }

    private static func prepareModern() {
        #if compiler(>=6.2)
        if #available(macOS 26, *) { ModernSpeech.prepare() }
        #endif
    }

    /// Checks access first: a hold that has to ask for it only asks, since the person is still holding ⌘ meanwhile.
    func start(onText: @escaping (String) -> Void, onLevel: @escaping (Float) -> Void) throws {
        stop()
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: break
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .audio) { _ in }
            throw Problem.askedForMicrophone
        default: throw Problem.microphoneDenied
        }
        switch SFSpeechRecognizer.authorizationStatus() {
        case .authorized: break
        case .notDetermined:
            SFSpeechRecognizer.requestAuthorization { _ in }
            throw Problem.askedForSpeech
        default: throw Problem.speechDenied
        }
        Self.prepareModern()
        #if compiler(>=6.2)
        if #available(macOS 26, *), let ready = ModernSpeech.ready {
            do {
                try startModern(ready, onText: onText, onLevel: onLevel)
                return
            } catch {
                // Fall through to SFSpeechRecognizer for this hold; the next hold tries SpeechAnalyzer again.
                NSLog("Capy: SpeechAnalyzer didn't start (\(error.localizedDescription)); using SFSpeechRecognizer")
                stop()
            }
        }
        #endif
        try startLegacy(onText: onText, onLevel: onLevel)
    }

    private func startLegacy(onText: @escaping (String) -> Void, onLevel: @escaping (Float) -> Void) throws {
        let recognizer = try availableRecognizer()

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true
        request.shouldReportPartialResults = true
        request.taskHint = .dictation
        request.addsPunctuation = true

        let engine = try startEngine(feed: { request.append($0) }, onLevel: onLevel)

        session += 1
        let current = session
        latest = ""
        self.engine = engine
        self.request = request
        task = recognizer.recognitionTask(with: request, resultHandler: Self.handler { [weak self] text, done in
            Task { @MainActor in
                guard let self, self.session == current else { return }
                if let text, !text.isEmpty {
                    self.latest = text
                    onText(text)
                }
                if done { self.deliver() }
            }
        })
    }

    /// A fresh audio engine whose microphone tap hands each buffer to `feed` (on the audio thread).
    private func startEngine(feed: @escaping (AVAudioPCMBuffer) -> Void,
                             onLevel: @escaping (Float) -> Void) throws -> AVAudioEngine {
        let engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { throw Problem.noMicrophone }
        input.installTap(onBus: 0, bufferSize: 2048, format: format,
                         block: Self.tap(feed: feed, level: { value in
            Task { @MainActor in onLevel(value) }
        }))
        engine.prepare()
        do {
            try engine.start()
        } catch {
            input.removeTap(onBus: 0)
            throw Problem.failed(error.localizedDescription)
        }
        return engine
    }

    #if compiler(>=6.2)
    @available(macOS 26, *)
    private func startModern(_ ready: ModernSpeech.Ready, onText: @escaping (String) -> Void,
                             onLevel: @escaping (Float) -> Void) throws {
        session += 1
        let current = session
        latest = ""
        let modern = try ModernSession(ready) { [weak self] text, done in
            guard let self, self.session == current else { return }
            if !text.isEmpty {
                self.latest = text
                onText(text)
            }
            if done { self.deliver() }
        }
        self.modern = modern
        engine = try startEngine(feed: modern.feed, onLevel: onLevel)
    }
    #endif

    /// Stops listening and hands over the final words: once the recognizer finishes, or after at most `timeout`.
    func finish(timeout: TimeInterval = 1.2, completion: @escaping (String) -> Void) {
        guard engine != nil, task != nil || modern != nil else { completion(latest); return }
        self.completion = completion
        stopAudio()
        request?.endAudio()
        #if compiler(>=6.2)
        if #available(macOS 26, *) { (modern as? ModernSession)?.finish() }
        #endif
        deadline = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(timeout))
            guard !Task.isCancelled else { return }
            self?.deliver()
        }
    }

    /// Discards what was heard.
    func cancel() {
        completion = nil
        stop()
    }

    private func deliver() {
        guard let completion else { return }
        self.completion = nil
        let text = latest
        stop()
        completion(text)
    }

    private func stop() {
        session += 1
        deadline?.cancel()
        deadline = nil
        stopAudio()
        task?.cancel()
        task = nil
        request = nil
        #if compiler(>=6.2)
        if #available(macOS 26, *) { (modern as? ModernSession)?.cancel() }
        #endif
        modern = nil
    }

    private func stopAudio() {
        guard let engine else { return }
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        self.engine = nil  // releases the audio unit: nothing keeps the input open between holds
    }

    private func availableRecognizer() throws -> SFSpeechRecognizer {
        if let recognizer, recognizer.supportsOnDeviceRecognition { return recognizer }
        for locale in [Locale.current, Locale(identifier: "en-US")] {
            if let candidate = SFSpeechRecognizer(locale: locale), candidate.supportsOnDeviceRecognition {
                recognizer = candidate
                return candidate
            }
        }
        let name = Locale.current.localizedString(forIdentifier: Locale.current.identifier) ?? Locale.current.identifier
        throw Problem.noLanguage(name)
    }

    /// Built outside the main actor: the audio thread calls it.
    private nonisolated static func tap(feed: @escaping (AVAudioPCMBuffer) -> Void,
                                        level: @escaping @Sendable (Float) -> Void) -> AVAudioNodeTapBlock {
        { buffer, _ in
            feed(buffer)
            guard let samples = buffer.floatChannelData?[0], buffer.frameLength > 0 else { return }
            let count = Int(buffer.frameLength)
            var sum: Float = 0
            for index in 0..<count { sum += samples[index] * samples[index] }
            let decibels = 10 * log10(max(sum / Float(count), 1e-10))
            level(min(1, max(0, (decibels + 55) / 45)))
        }
    }

    /// Built outside the main actor: the recognizer may call it on its own queue.
    private nonisolated static func handler(_ report: @escaping @Sendable (String?, Bool) -> Void)
        -> (SFSpeechRecognitionResult?, Error?) -> Void {
        { result, error in
            report(result?.bestTranscription.formattedString, result?.isFinal == true || error != nil)
        }
    }
}

#if compiler(>=6.2)
/// SpeechAnalyzer's setup for this Mac: which language model to use and the audio format it wants. Found once, in the
/// background, after the person first uses voice; `ready` stays nil (and holds use SFSpeechRecognizer) until the model
/// is installed, or for good when macOS has none for this language.
@available(macOS 26, *)
@MainActor
enum ModernSpeech {
    struct Ready {
        let locale: Locale
        let format: AVAudioFormat
    }

    private(set) static var ready: Ready?
    private static var preparing = false
    private static var gaveUp = false

    static func prepare() {
        guard ready == nil, !preparing, !gaveUp else { return }
        guard SpeechTranscriber.isAvailable else { gaveUp = true; return }
        preparing = true
        Task { @MainActor in
            defer { preparing = false }
            var found = await SpeechTranscriber.supportedLocale(equivalentTo: Locale.current)
            if found == nil { found = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: "en-US")) }
            guard let locale = found else { gaveUp = true; return }
            let transcriber = makeTranscriber(locale)
            do {
                let installed = await SpeechTranscriber.installedLocales
                if !installed.contains(where: { $0.identifier(.bcp47) == locale.identifier(.bcp47) }),
                   let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
                    NSLog("Capy: fetching the on-device speech model for \(locale.identifier) (SpeechAnalyzer)")
                    try await request.downloadAndInstall()
                }
            } catch {
                NSLog("Capy: couldn't install the SpeechAnalyzer model (\(error.localizedDescription)); will retry")
                return  // not gaveUp: a later hold tries again (e.g. once the Mac is back online)
            }
            guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber]) else {
                gaveUp = true
                return
            }
            ready = Ready(locale: locale, format: format)
        }
    }

    static func makeTranscriber(_ locale: Locale) -> SpeechTranscriber {
        SpeechTranscriber(locale: locale, transcriptionOptions: [], reportingOptions: [.volatileResults],
                          attributeOptions: [])
    }
}

/// One hold through SpeechAnalyzer. The microphone tap calls `feed` on the audio thread; results come back on the main
/// actor as the whole text so far (finished phrases plus the phrase still being heard).
@available(macOS 26, *)
@MainActor
final class ModernSession {
    let feed: @Sendable (AVAudioPCMBuffer) -> Void
    private let analyzer: SpeechAnalyzer
    private let input: AsyncStream<AnalyzerInput>.Continuation
    private var started: Task<Void, Never>?
    private var results: Task<Void, Never>?
    private var finished = false

    init(_ ready: ModernSpeech.Ready, report: @escaping (String, Bool) -> Void) throws {
        let transcriber = ModernSpeech.makeTranscriber(ready.locale)
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        let (stream, input) = AsyncStream<AnalyzerInput>.makeStream()
        let converter = Converter(to: ready.format)
        feed = { buffer in
            if let converted = converter.convert(buffer) { input.yield(AnalyzerInput(buffer: converted)) }
        }
        self.analyzer = analyzer
        self.input = input
        started = Task {
            do {
                try await analyzer.start(inputSequence: stream)
            } catch {
                NSLog("Capy: SpeechAnalyzer failed to start: \(error.localizedDescription)")
            }
        }
        results = Task { @MainActor in
            var done = ""
            var heard = ""
            do {
                for try await result in transcriber.results {
                    let text = String(result.text.characters)
                    if result.isFinal {
                        done = Self.join(done, text)
                        heard = done
                    } else {
                        heard = Self.join(done, text)
                    }
                    report(heard, false)
                }
            } catch {
                NSLog("Capy: SpeechAnalyzer stopped: \(error.localizedDescription)")
            }
            report(heard, true)
        }
    }

    /// No more audio: finish the phrase being heard, then report the final text (with done = true).
    func finish() {
        guard !finished else { return }
        finished = true
        input.finish()
        let analyzer = analyzer
        let started = started
        Task {
            await started?.value
            try? await analyzer.finalizeAndFinishThroughEndOfInput()
        }
    }

    /// Drop everything without waiting for results.
    func cancel() {
        finished = true
        input.finish()
        results?.cancel()
        let analyzer = analyzer
        let started = started
        Task {
            await started?.value
            await analyzer.cancelAndFinishNow()
        }
    }

    private static func join(_ a: String, _ b: String) -> String {
        let b = b.trimmingCharacters(in: .whitespaces)
        if a.isEmpty { return b }
        if b.isEmpty { return a }
        return a + " " + b
    }
}

/// Microphone buffers to the format SpeechAnalyzer asked for (usually 16 kHz mono). Used on the audio thread only.
@available(macOS 26, *)
private final class Converter: @unchecked Sendable {
    private let format: AVAudioFormat
    private var converter: AVAudioConverter?
    private var from: AVAudioFormat?

    init(to format: AVAudioFormat) { self.format = format }

    func convert(_ buffer: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
        if buffer.format == format { return buffer }
        if from != buffer.format {
            from = buffer.format
            converter = AVAudioConverter(from: buffer.format, to: format)
        }
        guard let converter else { return nil }
        let ratio = format.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount((Double(buffer.frameLength) * ratio).rounded(.up)) + 16
        guard let out = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else { return nil }
        let once = Once()
        var error: NSError?
        let status = converter.convert(to: out, error: &error) { _, status in
            if once.used {
                status.pointee = .noDataNow
                return nil
            }
            once.used = true
            status.pointee = .haveData
            return buffer
        }
        return status == .error || out.frameLength == 0 ? nil : out
    }

    private final class Once: @unchecked Sendable { var used = false }
}
#endif
