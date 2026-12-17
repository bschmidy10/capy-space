import AVFoundation
import Speech

/// Live speech-to-text for voice mode, with the Mac's on-device recognizer only: audio never leaves the Mac. The
/// microphone and the recognizer run only between `start` and `finish`/`cancel`; each session gets a fresh audio
/// engine that is released afterwards, so nothing stays open between holds.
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
    private var engine: AVAudioEngine?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var latest = ""
    private var completion: ((String) -> Void)?
    private var deadline: Task<Void, Never>?
    private var session = 0

    var isRunning: Bool { engine != nil }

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
        let recognizer = try availableRecognizer()

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true
        request.shouldReportPartialResults = true
        request.taskHint = .dictation
        request.addsPunctuation = true

        let engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { throw Problem.noMicrophone }
        input.installTap(onBus: 0, bufferSize: 2048, format: format,
                         block: Self.tap(feeding: request, level: { value in
            Task { @MainActor in onLevel(value) }
        }))
        engine.prepare()
        do {
            try engine.start()
        } catch {
            input.removeTap(onBus: 0)
            throw Problem.failed(error.localizedDescription)
        }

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

    /// Stops listening and hands over the final words: once the recognizer finishes, or after at most `timeout`.
    func finish(timeout: TimeInterval = 1.2, completion: @escaping (String) -> Void) {
        guard engine != nil, task != nil else { completion(latest); return }
        self.completion = completion
        stopAudio()
        request?.endAudio()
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
    private nonisolated static func tap(feeding request: SFSpeechAudioBufferRecognitionRequest,
                                        level: @escaping @Sendable (Float) -> Void) -> AVAudioNodeTapBlock {
        { buffer, _ in
            request.append(buffer)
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
