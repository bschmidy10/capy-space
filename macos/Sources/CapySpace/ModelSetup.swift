import AppKit
import CapyCore

/// First launch of the disk-image build: Capy's AI models aren't in the app (they're several GB), so offer to download
/// them. The download is install-mac.sh --models-only, which checks every file against its pinned SHA-256 and refuses
/// a mismatch. Progress goes to data/setup.log; the service restarts when the models are in place.
@MainActor
final class ModelSetup {
    enum Target: Sendable {
        case core, image

        var option: String { self == .image ? "--image-models-only" : "--models-only" }
        var menuTitle: String { self == .image ? "Download image models…" : "Download AI models…" }
    }

    private let paths: CapyPaths
    private let installer: URL
    private var process: Process?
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
    var canInstallImageModels: Bool {
        canInstall && FileManager.default.isExecutableFile(atPath: installer.deletingLastPathComponent()
            .appendingPathComponent("bin/diffusion/sd-cli").path)
    }

    var imageModelsMissing: Bool {
        let directory = paths.root.appendingPathComponent("models/z-image", isDirectory: true)
        return ["z_image_turbo-Q4_0.gguf", "Qwen3-4B-Instruct-2507-Q4_K_M.gguf", "ae.safetensors"].contains { name in
            let file = directory.appendingPathComponent(name)
            return ((try? file.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0) == 0
        }
    }

    /// Ask, then download. Nothing is downloaded without "Accept and Download".
    func offer(_ target: Target = .core) {
        guard !isRunning else { return }
        let small = ProcessInfo.processInfo.physicalMemory <= 8 << 30
        let alert = NSAlert()
        if target == .image {
            guard canInstallImageModels, imageModelsMissing else { return }
            alert.messageText = "Download models for Image Creator?"
            alert.informativeText = "Capy Space will download about 6.5 GB of model files from Hugging Face. It verifies each file before using it. Images are generated on this Mac."
        } else {
            guard canInstall, modelsMissing else { return }
            alert.messageText = "Download Capy Space's AI models?"
            alert.informativeText = """
            Capy Space runs its AI on this Mac. It needs two models from Hugging Face:
            • Chat: Gemma 4 \(small ? "E2B (about 3.4 GB)" : "E4B (about 5.2 GB)"), Apache-2.0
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
            onChange?(target == .image ? "Downloading image models…" : "Downloading AI models…")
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
        let complete = ok && !(target == .image ? imageModelsMissing : modelsMissing)
        onFinished?(target, complete)
        if !complete { fail(target) }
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
        process?.terminate()
    }
}
