import Foundation
import Darwin
import CapyCore

/// Starts Capy Space's local server (app/myrecall.py in the install's venv) and keeps it running, as the scheduled
/// task and tray do on Windows. If a server is already answering (started with ./myrecall.sh), it's left alone.
/// Because the server is this app's child, macOS asks for Screen Recording and Accessibility for "Capy Space".
@MainActor
final class ServiceSupervisor {
    enum Status: Equatable {
        case starting, running, external, crashed, notInstalled, stopped
    }

    private let paths: CapyPaths
    private let port: Int
    private var process: Process?
    private var crashes: [Date] = []
    private var stopping = false
    private var pendingStart: DispatchWorkItem?
    private(set) var status: Status = .stopped { didSet { if status != oldValue { onChange?(status) } } }
    var onChange: ((Status) -> Void)?

    init(paths: CapyPaths, port: Int) {
        self.paths = paths
        self.port = port
    }

    var python: URL { paths.root.appendingPathComponent("venv/bin/python") }
    var script: URL { paths.root.appendingPathComponent("app/myrecall.py") }
    var consoleLog: URL { paths.root.appendingPathComponent("data/console.log") }
    var isInstalled: Bool {
        FileManager.default.isExecutableFile(atPath: python.path) && FileManager.default.fileExists(atPath: script.path)
    }

    func start() {
        pendingStart?.cancel()
        pendingStart = nil
        stopping = false
        guard process == nil else { return }
        if Self.portOpen(port) { status = .external; return }
        guard isInstalled else { status = .notInstalled; return }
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
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONUNBUFFERED"] = "1"
        environment["CAPY_HOST"] = "mac-app"
        environment["MYRECALL_ROOT"] = paths.root.path  // the server and this app agree on one folder (CAPY_ROOT too)
        child.environment = environment
        child.standardInput = FileHandle.nullDevice
        child.standardOutput = output ?? FileHandle.nullDevice
        child.standardError = output ?? FileHandle.nullDevice
        child.terminationHandler = { [weak self] ended in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.ended(ended) } }
        }
        do {
            try child.run()
            process = child
            status = .starting
        } catch {
            status = .crashed
        }
    }

    /// The page loaded: the server is up.
    func markRunning() {
        if process != nil { status = .running }
    }

    private func ended(_ child: Process) {
        guard child === process else { return }
        process = nil
        if stopping { status = .stopped; return }
        if Self.portOpen(port) { status = .external; return }  // another copy took over
        let now = Date()
        crashes = crashes.filter { now.timeIntervalSince($0) < 180 } + [now]
        guard crashes.count <= 4 else { status = .crashed; return }  // give up until "Restart" from the menu
        status = .starting
        let work = DispatchWorkItem { [weak self] in MainActor.assumeIsolated { self?.start() } }
        pendingStart = work
        DispatchQueue.main.asyncAfter(deadline: .now() + pow(2, Double(crashes.count)), execute: work)
    }

    func restart() {
        crashes = []
        stop { [weak self] in self?.start() }
    }

    /// SIGTERM, so the server saves meeting notes and stops its model servers; SIGKILL after 12 s.
    func stop(then completion: @escaping @MainActor () -> Void) {
        stopping = true
        pendingStart?.cancel()
        pendingStart = nil
        guard let child = process, child.isRunning else {
            process = nil
            completion()
            return
        }
        child.terminate()
        let deadline = Date().addingTimeInterval(12)
        func check() {
            if !child.isRunning {
                completion()
            } else if Date() > deadline {
                kill(child.processIdentifier, SIGKILL)
                completion()
            } else {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { MainActor.assumeIsolated { check() } }
            }
        }
        check()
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
