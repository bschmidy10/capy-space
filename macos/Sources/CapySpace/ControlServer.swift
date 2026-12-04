import Foundation
import Darwin
import CapyCore

/// The local server's way to show and hide the panel (app/hubmac.py): a Unix socket at data/overlay.sock.
/// The socket file is owner-only (0600, in the user's own Application Support folder) and every caller's user id is
/// checked with getpeereid, so only this macOS user's processes can drive the window. One command per connection.
final class ControlServer {
    private let path: String
    private let handler: @MainActor (OverlayCommand) -> Void
    private var listener: Int32 = -1
    private var source: DispatchSourceRead?

    init(socket url: URL, handler: @escaping @MainActor (OverlayCommand) -> Void) {
        path = url.path
        self.handler = handler
    }

    /// False when the socket can't be created (the path is too long, or the folder is missing).
    @discardableResult
    func start() -> Bool {
        stop()
        unlink(path)  // a stale socket from a previous run
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8) + [0]
        guard bytes.count <= MemoryLayout.size(ofValue: address.sun_path) else { close(fd); return false }
        withUnsafeMutableBytes(of: &address.sun_path) { raw in
            for (index, byte) in bytes.enumerated() { raw[index] = byte }
        }
        let previousMask = umask(0o077)  // the socket file is created owner-only
        let bound = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        umask(previousMask)
        guard bound == 0, listen(fd, 8) == 0 else { close(fd); return false }
        chmod(path, 0o600)
        _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK)
        listener = fd
        let source = DispatchSource.makeReadSource(fileDescriptor: fd, queue: .global(qos: .userInitiated))
        source.setEventHandler { [weak self] in self?.acceptClient() }
        source.setCancelHandler { close(fd) }
        source.resume()
        self.source = source
        return true
    }

    func stop() {
        source?.cancel()
        source = nil
        if listener >= 0 { unlink(path) }
        listener = -1
    }

    deinit { stop() }

    private func acceptClient() {
        let client = accept(listener, nil, nil)
        guard client >= 0 else { return }
        defer { close(client) }
        var uid: uid_t = 0
        var gid: gid_t = 0
        guard getpeereid(client, &uid, &gid) == 0, uid == getuid() else { return }
        _ = fcntl(client, F_SETFL, fcntl(client, F_GETFL) & ~O_NONBLOCK)  // accepted sockets inherit O_NONBLOCK
        var timeout = timeval(tv_sec: 2, tv_usec: 0)
        setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
        var received = [UInt8]()
        var chunk = [UInt8](repeating: 0, count: 128)
        while received.count <= OverlayCommand.maxLength, !received.contains(10) {
            let count = read(client, &chunk, chunk.count)
            if count <= 0 { break }
            received += chunk[0..<count]
        }
        let line = String(decoding: received.prefix { $0 != 10 }, as: UTF8.self)
        guard let command = OverlayCommand(line) else {
            _ = "error\n".withCString { write(client, $0, 6) }
            return
        }
        let handler = self.handler
        DispatchQueue.main.async { MainActor.assumeIsolated { handler(command) } }
        _ = "ok\n".withCString { write(client, $0, 3) }
    }
}
