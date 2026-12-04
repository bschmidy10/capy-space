import Foundation

/// Where Capy Space keeps its settings and data on a Mac. The Windows install lives in %LOCALAPPDATA%\MyRecall;
/// the Mac equivalent is ~/Library/Application Support/MyRecall. CAPY_ROOT overrides it (development, tests).
public struct CapyPaths: Sendable {
    public let root: URL

    public init(root: URL) { self.root = root }

    public static func current(environment: [String: String] = ProcessInfo.processInfo.environment) -> CapyPaths {
        if let override = environment["CAPY_ROOT"], !override.isEmpty {
            return CapyPaths(root: URL(fileURLWithPath: (override as NSString).expandingTildeInPath, isDirectory: true))
        }
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library/Application Support")
        return CapyPaths(root: support.appendingPathComponent("MyRecall", isDirectory: true))
    }

    public var config: URL { root.appendingPathComponent("config.json") }
    public var token: URL { root.appendingPathComponent("data/token.txt") }
    public var log: URL { root.appendingPathComponent("data/overlay-mac.log") }

    /// The launcher token, or nil when the server hasn't written one yet (or it isn't a token_urlsafe value).
    public func readToken() -> String? {
        guard let raw = try? String(contentsOf: token, encoding: .utf8) else { return nil }
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return Self.isValidToken(value) ? value : nil
    }

    public static func isValidToken(_ value: String) -> Bool {
        !value.isEmpty && value.count <= 256 && value.unicodeScalars.allSatisfy {
            ("A"..."Z").contains($0) || ("a"..."z").contains($0) || ("0"..."9").contains($0) || $0 == "-" || $0 == "_"
        }
    }
}
