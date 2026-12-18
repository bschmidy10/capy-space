import AppKit
import CapyCore

/// First launch of the disk-image build: Capy's AI models aren't in the app (they're several GB), so offer to download
/// them. The download is install-mac.sh --models-only, which checks every file against its pinned SHA-256 and refuses
/// a mismatch. Progress goes to data/setup.log; the service restarts when the models are in place.
@MainActor
final class ModelSetup {
    enum Target: Sendable {
        case core, image, light, photo, edit, smart, voice, deep

        var option: String {
            switch self { case .core: "--models-only"; case .image: "--image-models-only"
            case .light: "--light-image-models-only"; case .photo: "--photo-models-only"; case .edit: "--edit-models-only"
            case .smart: "--smart-model-only"; case .voice: "--voice-only"; case .deep: "--deep-model-only" }
        }
        var menuTitle: String { self == .core ? "Download AI models…" : "Media setup…" }
    }

    private let paths: CapyPaths
    private let installer: URL
    private var process: Process?
    private var stoppedByUser = false
    var onChange: ((String?) -> Void)?
    var onFinished: ((Target, Bool) -> Void)?

    init(paths: CapyPaths, installer: URL) {
        self.paths = paths
        self.installer = installer
    }

    var isRunning: Bool { process != nil }
    var log: URL { paths.root.appendingPathComponent("data/setup.log") }

    /// The search model and both parts of the bundled chat model.
    var modelsMissing: Bool {
        let fm = FileManager.default
        let embed = paths.root.appendingPathComponent("models/embeddinggemma-300M-Q8_0.gguf")
        let chat = URL(fileURLWithPath: NSHomeDirectory())
            .appendingPathComponent(".cache/geniex/models/local/capy-chat-vl", isDirectory: true)
        return !fm.fileExists(atPath: embed.path)
            || !fm.fileExists(atPath: chat.appendingPathComponent("capy-chat-Q4_0.gguf").path)
            || !fm.fileExists(atPath: chat.appendingPathComponent("capy-chat-mmproj-Q8_0.gguf").path)
    }

    var canInstall: Bool { FileManager.default.fileExists(atPath: installer.path) }
    /// The smarter chat model this Mac gets (llmbackend.SMART_TIERS and install-mac.sh use the same tiers): Qwen4-35B-A3B
    /// with 48 GB or more, Gemma 4 26B A4B with 32 GB or more.
    private var smartIsQwen: Bool { ProcessInfo.processInfo.physicalMemory >= 48 << 30 }
    var smartModelName: String { smartIsQwen ? "Qwen4-35B-A3B" : "Gemma 4 26B A4B" }
    /// Offered on Apple silicon with 32 GB or more (llmbackend.smart_supported uses the same rule).
    var canInstallSmartModel: Bool {
        #if arch(arm64)
        let arm64 = true
        #else
        let arm64 = false
        #endif
        return canInstall && arm64 && ProcessInfo.processInfo.physicalMemory >= 32 << 30
    }
    /// Deep think (Inkling 2 Mini on Metal): Apple silicon with 36 GB or more (llmbackend.deep_supported uses the same rule).
    var canInstallDeepModel: Bool {
        #if arch(arm64)
        let arm64 = true
        #else
        let arm64 = false
        #endif
        return canInstall && arm64 && ProcessInfo.processInfo.physicalMemory >= 36 << 30
    }
    var canInstallImageModels: Bool {
        canInstall && FileManager.default.isExecutableFile(atPath: installer.deletingLastPathComponent()
            .appendingPathComponent("bin/diffusion/sd-cli").path)
    }

    private func mediaFiles(_ target: Target) -> [(String, Int64)] {
        let decoder: (String, Int64) = ("z-image/ae.safetensors", 335_000_000)
        switch target {
        case .core: return []
        case .image: return [("z-image/z_image_turbo-Q4_0.gguf", 3_650_000_000),
                             ("z-image/Qwen3-4B-Instruct-2507-Q4_K_M.gguf", 2_500_000_000), decoder]
        case .light: return [("z-image/z_image_turbo-Q2_K.gguf", 2_590_000_000),
                             ("z-image/Qwen3-4B-Instruct-2507-Q2_K.gguf", 1_670_000_000), decoder]
        case .photo: return [("embeddinggemma-2-Q8_0.gguf", 338_000_000),
                             ("mmproj-embeddinggemma-2-Q8_0.gguf", 487_000_000)]
        case .smart:
            if smartIsQwen {
                return [("chat-35b/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf", 24_719_106_144),
                        ("chat-35b/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf", 11_520_258_240),
                        ("chat-35b/mmproj-Qwen4-35B-A3B-F16.gguf", 899_283_200)]
            }
            return [("chat-26b/gemma-4-26B-A4B-it-qat-Q4_0.gguf", 14_439_363_584),
                    ("chat-26b/mmproj-gemma-4-26B-A4B-it.gguf", 1_194_828_160)]
        case .voice: return [("kokoro/kokoro-v1.0.onnx", 325_532_387), ("kokoro/voices-v1.0.bin", 28_214_398)]
        case .deep: return [("inkling2-mini/Inkling-2-Mini-UD-Q4_K_XL.gguf", 17_629_760_736),
                            ("inkling2-mini/mmproj-F16.gguf", 639_348_160),
                            ("inkling2-mini/dspark-Inkling-2-Mini-Q8_0.gguf", 503_889_952)]
        case .edit: return []
        }
    }

    private let editingModels = [
        (folder: "edit/U2Net-Segmentation", name: "u2net_segmentation", bytes: Int64(68_157_973)),
        (folder: "real_esrgan_general_x4v3", name: "real_esrgan_general_x4v3", bytes: Int64(1_691_453))
    ]

    private func editInstalled(at index: Int) -> Bool {
        let model = editingModels[index]
        let stem = "\(model.folder)/\(model.name)-onnx-w8a8/\(model.name)_onnx/\(model.name)"
        return modelBytes(stem + ".onnx") > 0 && modelBytes(stem + ".data") > 0
    }

    private func modelBytes(_ name: String) -> Int64 {
        let file = paths.root.appendingPathComponent("models/" + name)
        return Int64((try? file.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0)
    }

    private func missing(_ target: Target) -> Bool {
        switch target {
        case .core: return modelsMissing
        case .edit: return editingModels.indices.contains { !editInstalled(at: $0) }
        case .smart:
            let folder = smartIsQwen ? "chat-35b" : "chat-26b"
            let downloading = paths.root.appendingPathComponent("models/\(folder)/downloading")
            return FileManager.default.fileExists(atPath: downloading.path)
                || mediaFiles(target).contains { modelBytes($0.0) == 0 }
        default: return mediaFiles(target).contains { modelBytes($0.0) == 0 }
        }
    }

    private func remaining(_ target: Target) -> String {
        let files = target == .edit ? editingModels.indices.compactMap { index -> (String, Int64)? in
            guard !editInstalled(at: index) else { return nil }
            let model = editingModels[index]
            return (".downloads/\(model.name)-onnx-w8a8.zip", model.bytes)
        } : mediaFiles(target)
        let bytes = files.reduce(Int64(0)) { result, file in
            modelBytes(file.0) > 0 ? result : result + max(0, file.1 - modelBytes(file.0 + ".part"))
        }
        return ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
    }

    func offerMedia() {
        guard canInstall else { return }
        let directory = paths.root.appendingPathComponent("models", isDirectory: true)
        let available = (try? paths.root.resourceValues(forKeys: [.volumeAvailableCapacityKey]).volumeAvailableCapacity) ?? 0
        let size = ByteCountFormatter.string(fromByteCount: Int64(available), countStyle: .file)
        let installed: (Target) -> String = { self.missing($0) ? "About \(self.remaining($0)) left" : "Installed" }
        let alert = NSAlert()
        alert.messageText = "Media setup"
        alert.informativeText = """
        Available disk space: \(size)

        Image creation: \(canInstallImageModels ? installed(.image) : "Renderer unavailable")
        Image creation (Light): \(canInstallImageModels ? installed(.light) : "Renderer unavailable")
        Photo search: \(installed(.photo))
        Smarter chat (\(smartModelName)): \(canInstallSmartModel ? installed(.smart) : "Needs 32 GB of memory")
        Deep think (Inkling 2 Mini): \(canInstallDeepModel ? installed(.deep) : "Needs 36 GB of memory")
        Natural voice (Kokoro): \(installed(.voice))
        Background removal: \(editInstalled(at: 0) ? "Installed" : "Setup required")
        Fast AI upscaling: \(editInstalled(at: 1) ? "Installed" : "Setup required")
        """
        var choices: [() -> Void] = []
        if isRunning {
            alert.addButton(withTitle: "Pause download")
            choices.append { self.cancel() }
        } else {
            for (target, label) in [(Target.photo, "Download photo search"), (.edit, "Download photo editing"),
                                    (.voice, "Download natural voice"), (.smart, "Download smarter chat"),
                                    (.deep, "Download deep think"),
                                    (.light, "Download Light"), (.image, "Download full image models")] {
                if missing(target), allowed(target) {
                    alert.addButton(withTitle: label)
                    choices.append { self.offer(target) }
                }
            }
        }
        alert.addButton(withTitle: "Show models folder")
        choices.append { NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: directory.path) }
        alert.addButton(withTitle: "Close")
        NSApp.activate(ignoringOtherApps: true)
        let choice = alert.runModal().rawValue - NSApplication.ModalResponse.alertFirstButtonReturn.rawValue
        if choices.indices.contains(choice) { choices[choice]() }
    }

    private func allowed(_ target: Target) -> Bool {
        switch target {
        case .photo, .edit, .voice: return true
        case .smart: return canInstallSmartModel
        case .deep: return canInstallDeepModel
        default: return canInstallImageModels
        }
    }

    /// Ask, then download. Nothing is downloaded without "Accept and Download".
    func offer(_ target: Target = .core) {
        guard !isRunning else { return }
        let small = ProcessInfo.processInfo.physicalMemory <= 8 << 30
        let alert = NSAlert()
        if target != .core {
            guard canInstall, missing(target), allowed(target) else { return }
            switch target {
            case .photo: alert.messageText = "Download models for photo search?"
            case .smart: alert.messageText = "Download the smarter chat model, \(smartModelName)?"
            case .deep: alert.messageText = "Download deep think, Inkling 2 Mini?"
            case .voice: alert.messageText = "Download the natural voice for spoken replies?"
            case .edit: alert.messageText = "Download models for background removal and upscaling?"
            default: alert.messageText = "Download models for Image Creator?"
            }
            let source = target == .edit ? "Qualcomm AI Hub" : target == .voice ? "GitHub" : "Hugging Face"
            alert.informativeText = "Capy Space will download about \(remaining(target)) from \(source). Downloads resume where they stop. Capy verifies each complete file before use. Processing stays on this Mac."
            if target == .smart {
                alert.informativeText += smartIsQwen
                    ? "\n\nQwen4-35B-A3B (Apache-2.0) is the strongest model Capy can run on this Mac. It uses about 25 GB of memory while loaded."
                    : "\n\nGemma 4 26B A4B (Apache-2.0) answers much better than the standard model and writes about as fast. It uses about 17 GB of memory while loaded."
                alert.informativeText += " Capy switches to it once it's installed (and removes Gemma 4 12B if an earlier version downloaded it); you can switch back under Settings › Advanced › Local model tuning."
            }
            if target == .deep {
                alert.informativeText += "\n\nInkling 2 Mini (Apache-2.0) reasons before it answers, for hard questions: say \"think hard\" or turn on Deep Think. It loads only when asked, uses about 20 GB of memory while loaded, and unloads after 15 idle minutes."
            }
            if target == .voice {
                alert.informativeText += "\n\nKokoro-82M (Apache-2.0) reads Capy's replies aloud in a natural voice instead of the system voice."
            }
        } else {
            guard canInstall, modelsMissing else { return }
            alert.messageText = "Download Capy Space's AI models?"
            alert.informativeText = """
            Capy Space runs its AI on this Mac. It needs two models from Hugging Face:
            • Chat: Gemma 4 \(small ? "E2B (about 3.9 GB)" : "E4B (about 5.7 GB)"), Apache-2.0
            • Search: EmbeddingGemma 300M (about 330 MB), under Google's Gemma Terms of Use (ai.google.dev/gemma/terms)

            Each file is checked against a pinned SHA-256 before it's used. After that, nothing you ask leaves your Mac.
            """
        }
        alert.addButton(withTitle: "Accept and Download")
        alert.addButton(withTitle: "Not Now")
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        start(target)
    }

    private func start(_ target: Target) {
        let fm = FileManager.default
        try? fm.createDirectory(at: log.deletingLastPathComponent(), withIntermediateDirectories: true)
        if !fm.fileExists(atPath: log.path) {
            fm.createFile(atPath: log.path, contents: nil, attributes: [.posixPermissions: 0o600])
        }
        let output = try? FileHandle(forWritingTo: log)
        output?.seekToEndOfFile()

        let child = Process()
        child.executableURL = URL(fileURLWithPath: "/bin/bash")
        child.arguments = [installer.path, target.option, "--yes"]
        var environment = ServiceSupervisor.sanitized(ProcessInfo.processInfo.environment)
        environment["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        environment["MYRECALL_ROOT"] = paths.root.path
        child.environment = environment
        child.currentDirectoryURL = paths.root
        child.standardInput = FileHandle.nullDevice
        child.standardOutput = output ?? FileHandle.nullDevice
        child.standardError = output ?? FileHandle.nullDevice
        child.terminationHandler = { [weak self] ended in
            let ok = ended.terminationStatus == 0
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.finished(target, ok: ok) } }
        }
        do {
            try? fm.removeItem(at: progressFile)
            try child.run()
            process = child
            stoppedByUser = false
            onChange?("Downloading models…")
            startProgress()
        } catch {
            onChange?(nil)
            fail(target)
        }
    }

    // MARK: Progress: install-mac.sh writes "label<TAB>bytes<TAB>file.part" for the file it's downloading.

    private var progressTimer: Timer?
    var progressFile: URL { paths.root.appendingPathComponent("data/setup-progress.tsv") }

    private func startProgress() {
        progressTimer?.invalidate()
        let timer = Timer(timeInterval: 1, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.reportProgress() }
        }
        RunLoop.main.add(timer, forMode: .common)  // keeps counting while the menu is open
        progressTimer = timer
    }

    private func reportProgress() {
        guard isRunning else { return }
        guard let line = try? String(contentsOf: progressFile, encoding: .utf8) else { return }
        let fields = line.trimmingCharacters(in: .whitespacesAndNewlines).components(separatedBy: "\t")
        guard fields.count == 3, let total = Double(fields[1]) else { return }
        let done = (try? FileManager.default.attributesOfItem(atPath: fields[2])[.size] as? NSNumber)?.doubleValue ?? 0
        let label = fields[0].prefix(1).uppercased() + fields[0].dropFirst()
        if total > 0 {
            let percent = Int(min(99, done / total * 100))
            onChange?("Downloading \(label)… \(percent)%")
        } else {
            onChange?("Downloading \(label)… \(Int(done / 1_048_576)) MB")
        }
    }

    private func finished(_ target: Target, ok: Bool) {
        progressTimer?.invalidate()
        progressTimer = nil
        process = nil
        onChange?(nil)
        let complete = ok && !missing(target)
        onFinished?(target, complete)
        if !complete && !stoppedByUser { fail(target) }
    }

    private func fail(_ target: Target) {
        let alert = NSAlert()
        alert.messageText = "The models didn't finish downloading"
        alert.informativeText = "Check your connection, then choose “\(target.menuTitle)” in the Capy Space menu to try again. Details are in \(log.path)."
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
    }

    /// SIGTERM: install-mac.sh stops its curl too, and the next download resumes from the .part file.
    func cancel() {
        stoppedByUser = true
        process?.terminate()
    }
}
