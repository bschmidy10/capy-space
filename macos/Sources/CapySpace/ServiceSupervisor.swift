import Foundation
import Darwin
import CapyCore

/// Starts Capy Space's local server (app/myrecall.py: from the app bundle in the disk-image build, else the clone's
/// venv) and keeps it running, as the scheduled
/// task and tray do on Windows. A development clone can explicitly attach to a CLI service.
/// Because the server is this app's child, macOS asks for Screen Recording and Accessibility for "Capy Space".
@MainActor
final class ServiceSupervisor {
    enum Status: Equatable {
        case waitingForKeychain, starting, migratingIndexes, running, external, portInUse, crashed, notInstalled, stopped
    }

    private let paths: CapyPaths
    private let port: Int
    private var process: Process?
    private var readiness: Pipe?
    private var readinessBytes = Data()
    private var childInput: FileHandle?
    private let authentication = NativeAuthentication()
    private var childToken: String?
    private var crashes: [Date] = []
    private var stopping = false
    private var pendingStart: DispatchWorkItem?
    private var stopTimeout: DispatchWorkItem?
    private var afterStop: (@MainActor () -> Void)?
    private(set) var status: Status = .stopped { didSet { if status != oldValue { onChange?(status) } } }
    var onChange: ((Status) -> Void)?

    var token: String? {
        if status == .external { return paths.readToken() }
        return process?.isRunning == true && !stopping ? childToken : nil
    }

    init(paths: CapyPaths, port: Int) {
        self.paths = paths
        self.port = port
    }

    /// The disk-image build carries Python, Capy's code and llama.cpp in Contents/Resources (macos/bundle-runtime.sh).
    nonisolated static let bundledRuntime: URL? = {
        guard let resources = Bundle.main.resourceURL else { return nil }
        let python = resources.appendingPathComponent("python/bin/python3")
        let script = resources.appendingPathComponent("capy/app/myrecall.py")
        let fm = FileManager.default
        return fm.isExecutableFile(atPath: python.path) && fm.fileExists(atPath: script.path) ? resources : nil
    }()

    private var venvPython: URL { paths.root.appendingPathComponent("venv/bin/python") }

    /// A packaged app runs its sealed runtime, even when the data folder also contains a development checkout.
    var runsFromBundle: Bool { Self.bundledRuntime != nil }
    /// The folder with app/, bin/ and install-mac.sh.
    var codeRoot: URL {
        if runsFromBundle, let resources = Self.bundledRuntime { return resources.appendingPathComponent("capy") }
        return paths.root
    }
    var python: URL {
        if runsFromBundle, let resources = Self.bundledRuntime {
            return resources.appendingPathComponent("python/bin/python3")
        }
        return venvPython
    }
    var script: URL { codeRoot.appendingPathComponent("app/myrecall.py") }
    /// install-mac.sh, which also downloads the models (--models-only).
    var installer: URL { codeRoot.appendingPathComponent("install-mac.sh") }
    var consoleLog: URL { paths.root.appendingPathComponent("data/console.log") }
    var isInstalled: Bool {
        FileManager.default.isExecutableFile(atPath: python.path) && FileManager.default.fileExists(atPath: script.path)
    }

    /// The data key from the Keychain (DataKey.swift), fetched once per app run.
    private var dataKey: Data?
    private var preparing = false

    func start() {
        pendingStart?.cancel()
        pendingStart = nil
        stopping = false
        guard process == nil, !preparing else { return }  // preparing: it launches when done (stopping is false)
        if Self.portOpen(port) {
            let allowExternal = !runsFromBundle && ProcessInfo.processInfo.environment["CAPY_ATTACH_EXTERNAL"] == "1"
            status = allowExternal ? .external : .portInUse
            return
        }
        guard isInstalled else { status = .notInstalled; return }
        guard runsFromBundle else { launch(); return }
        // Keychain (it may ask once) and old copies: off the main thread to keep the menu bar responsive.
        preparing = true
        let root = paths.root
        let needsKey = dataKey == nil
        status = needsKey ? .waitingForKeychain : .starting
        DispatchQueue.global(qos: .userInitiated).async {
            Self.prepareBundle(dataRoot: root)
            let key = needsKey ? DataKey.load() : nil
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self.preparing = false
                    if let key { self.dataKey = key }
                    if !self.stopping { self.launch() }
                }
            }
        }
    }

    /// Environment variables a parent could use to load other code into the server (it isn't under the hardened
    /// runtime, which strips these from the app itself) or to redirect it.
    nonisolated static func sanitized(_ environment: [String: String]) -> [String: String] {
        environment.filter { name, _ in
            !(name.hasPrefix("DYLD_") || name.hasPrefix("PYTHON") || name.hasPrefix("LD_")
              || name.hasPrefix("CAPY_") || name == "MYRECALL_ROOT" || name == "SSL_CERT_FILE"
              || name == "SSL_CERT_DIR" || name == "LOCALAPPDATA" || name == "USERPROFILE")
        }
    }

    private func launch() {
        guard process == nil, !stopping else { return }
        let data = consoleLog.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: data, withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: consoleLog.path) {
            FileManager.default.createFile(atPath: consoleLog.path, contents: nil, attributes: [.posixPermissions: 0o600])
        }
        let output = try? FileHandle(forWritingTo: consoleLog)
        output?.seekToEndOfFile()

        let child = Process()
        child.executableURL = python
        child.arguments = [script.path]
        child.currentDirectoryURL = paths.root
        var environment = Self.sanitized(ProcessInfo.processInfo.environment)
        environment["PYTHONUNBUFFERED"] = "1"
        environment["CAPY_HOST"] = "mac-app"
        environment["CAPY_READY_ON_STDOUT"] = "1"
        environment["CAPY_NATIVE_AUTH"] = "1"
        environment["MYRECALL_ROOT"] = paths.root.path  // data folder: settings, history, models
        let input = Pipe()
        if runsFromBundle, let resources = Self.bundledRuntime {
            environment["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
            environment["PYTHONNOUSERSITE"] = "1"
            // Byte-code caches go to the data folder, never into the signed app. Python repeats the app's whole path
            // there, "Capy Space.app" included: ".noindex" keeps Spotlight from listing that folder as a second app.
            environment["PYTHONPYCACHEPREFIX"] = paths.root.appendingPathComponent("data/pycache.noindex").path
            environment["CAPY_BIN_DIR"] = codeRoot.appendingPathComponent("bin").path  // llama.cpp, in the bundle
            environment["CAPY_DATA_KEY_ON_STDIN"] = "1"
            let certs = resources.appendingPathComponent("python/lib/python3.13/site-packages/certifi/cacert.pem")
            if FileManager.default.fileExists(atPath: certs.path) { environment["SSL_CERT_FILE"] = certs.path }
        }
        child.environment = environment
        child.standardInput = input
        let pipe = Pipe()
        child.standardOutput = pipe
        child.standardError = output ?? FileHandle.nullDevice
        pipe.fileHandleForReading.readabilityHandler = { [weak self, weak child] reader in
            let bytes = reader.availableData
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                if let child { self?.receiveChildOutput(bytes, from: child) }
                }
            }
        }
        child.terminationHandler = { [weak self] ended in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.ended(ended) } }
        }
        do {
            try child.run()
            process = child
            childInput = input.fileHandleForWriting
            _ = fcntl(input.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)
            readiness = pipe
            readinessBytes.removeAll()
            status = .starting
        } catch {
            pipe.fileHandleForReading.readabilityHandler = nil
            status = .crashed
            return
        }
        if runsFromBundle {
            // The first line is still the data key. Further lines are authentication replies.
            let line = (dataKey.map { $0.map { String(format: "%02x", $0) }.joined() } ?? "") + "\n"
            try? childInput?.write(contentsOf: Data(line.utf8))
        }
    }

    private func receiveChildOutput(_ bytes: Data, from child: Process) {
        guard child === process else { return }
        if bytes.isEmpty {
            readiness?.fileHandleForReading.readabilityHandler = nil
            return
        }
        guard !stopping else { return }
        readinessBytes.append(bytes)
        while let end = readinessBytes.firstIndex(of: 10) {
            let line = String(decoding: readinessBytes[..<end], as: UTF8.self)
            readinessBytes.removeSubrange(...end)
            if childToken != nil {
                authenticate(line, for: child)
                continue
            }
            if line == "CAPY_MIGRATING_INDEXES" {
                status = .migratingIndexes
                continue
            }
            guard line.hasPrefix("CAPY_READY ") else { continue }
            let token = String(line.dropFirst("CAPY_READY ".count))
            guard CapyPaths.isValidToken(token), token.count == 32 else { continue }
            childToken = token
            status = .running
        }
        if readinessBytes.count > 4096 { readinessBytes.removeAll() }
    }

    private func authenticate(_ line: String, for child: Process) {
        let fields = line.split(separator: " ")
        guard fields.count == 3, fields[0] == "CAPY_AUTH",
              let purpose = NativeAuthentication.Purpose(rawValue: String(fields[2])) else { return }
        let nonce = String(fields[1])
        guard nonce.count == 32, CapyPaths.isValidToken(nonce) else { return }
        authentication.evaluate(purpose) { [weak self, weak child] result in
            guard let self, let child, self.process === child, child.isRunning, !self.stopping else { return }
            try? self.childInput?.write(contentsOf: Data("CAPY_AUTH_RESULT \(nonce) \(result)\n".utf8))
        }
    }

    /// Removes old runtime copies while preserving settings, history, models and clones.
    nonisolated static func prepareBundle(dataRoot: URL) {
        guard let resources = bundledRuntime else { return }
        let fm = FileManager.default
        let version = (try? String(contentsOf: resources.appendingPathComponent("capy/VERSION"), encoding: .utf8)) ?? ""
        let marker = dataRoot.appendingPathComponent("data/bundle-prepared.txt")
        if !version.isEmpty, (try? String(contentsOf: marker, encoding: .utf8)) == version { return }

        // Up to 0.1.44 the byte-code cache was here, and Spotlight showed it as another Capy Space (see launch()).
        try? fm.removeItem(at: dataRoot.appendingPathComponent("data/pycache"))
        let isClone = fm.fileExists(atPath: dataRoot.appendingPathComponent(".git").path)
        if !isClone && fm.fileExists(atPath: dataRoot.appendingPathComponent("VERSION").path) {
            for name in ["app", "bin", "requirements.txt", "requirements-macos.txt", "install-mac.sh", "myrecall.sh",
                         "LICENSE", "VERSION"] {
                try? fm.removeItem(at: dataRoot.appendingPathComponent(name))
            }
        }
        try? fm.createDirectory(at: marker.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? version.write(to: marker, atomically: true, encoding: .utf8)
    }

    /// The page loaded: the server is up.
    func markRunning() {
        if childToken != nil { status = .running }
    }

    private func ended(_ child: Process) {
        Self.stopProcessGroup(child.processIdentifier)
        guard child === process else { return }
        readiness?.fileHandleForReading.readabilityHandler = nil
        readiness = nil
        childToken = nil
        process = nil
        authentication.cancel()
        try? childInput?.close()
        childInput = nil
        if stopping {
            finishStop()
            return
        }
        if Self.portOpen(port) { status = .portInUse; return }
        let now = Date()
        crashes = crashes.filter { now.timeIntervalSince($0) < 180 } + [now]
        guard crashes.count <= 4 else { status = .crashed; return }  // give up until "Restart" from the menu
        status = .starting
        let work = DispatchWorkItem { [weak self] in MainActor.assumeIsolated { self?.start() } }
        pendingStart = work
        DispatchQueue.main.asyncAfter(deadline: .now() + pow(2, Double(crashes.count)), execute: work)
    }

    /// The server leads its own process group (myrecall.py calls setpgid), and the model servers it starts
    /// (llama-server: several GB each) are in that group. Sweep the group whenever the server ends, cleanly, by
    /// crash or by our SIGKILL, so no model server outlives it. A process group's id is never reused while any
    /// member is alive, so this only ever reaches the server's own children.
    nonisolated static func stopProcessGroup(_ pid: pid_t) {
        guard pid > 1, kill(-pid, SIGTERM) == 0 else { return }  // ESRCH: nothing was left
        DispatchQueue.global(qos: .utility).async {
            for _ in 0..<20 {
                usleep(250_000)
                if kill(-pid, 0) != 0 { return }
            }
            _ = kill(-pid, SIGKILL)
        }
    }

    func restart() {
        crashes = []
        stop { [weak self] in self?.start() }
    }

    /// SIGTERM, so the server saves meeting notes and stops its model servers; SIGKILL after 12 s.
    func stop(then completion: @escaping @MainActor () -> Void) {
        stopping = true
        authentication.cancel()
        pendingStart?.cancel()
        pendingStart = nil
        // A quit requested during a restart supersedes the pending restart.
        afterStop = completion
        guard let child = process else {
            finishStop()
            return
        }
        guard child.isRunning else {
            ended(child)
            return
        }
        guard stopTimeout == nil else { return }
        child.terminate()
        let timeout = DispatchWorkItem { [weak self, weak child] in
            MainActor.assumeIsolated {
                guard let self, let child, child === self.process, child.isRunning else { return }
                kill(child.processIdentifier, SIGKILL)
            }
        }
        stopTimeout = timeout
        DispatchQueue.main.asyncAfter(deadline: .now() + 12, execute: timeout)
    }

    private func finishStop() {
        stopTimeout?.cancel()
        stopTimeout = nil
        let completion = afterStop
        afterStop = nil
        status = .stopped
        completion?()
    }

    nonisolated static func portOpen(_ port: Int) -> Bool {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var address = sockaddr_in()
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = in_port_t(UInt16(port).bigEndian)
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        return withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) == 0
            }
        }
    }
}
