import Foundation

/// The only web origin the Capy Space window may load: the local hub at http://127.0.0.1:<web_port>/.
/// A port of overlay/MyRecallOverlay/HubOrigin.cs, so the Mac and Windows hosts enforce the same rules.
public struct HubOrigin: Equatable, Sendable {
    public static let defaultPort = 18200

    public let port: Int
    private let prefix: String

    public init?(port: Int) {
        guard (1...65535).contains(port) else { return nil }
        self.port = port
        prefix = "http://127.0.0.1:\(port)/"
    }

    /// Reads `web_port` from config.json. A missing file or key means the default port; a file that can't be read
    /// or parsed, or a port that isn't a whole number in range, gives nil (the app then refuses to load anything).
    public static func fromConfig(at url: URL) -> HubOrigin? {
        guard FileManager.default.fileExists(atPath: url.path) else { return HubOrigin(port: defaultPort) }
        guard let data = try? Data(contentsOf: url) else { return nil }
        return fromConfig(data: data)
    }

    public static func fromConfig(data: Data) -> HubOrigin? {
        guard let object = try? JSONSerialization.jsonObject(with: data), let dict = object as? [String: Any] else {
            return nil
        }
        guard dict["web_port"] != nil else { return HubOrigin(port: defaultPort) }
        // JSONDecoder is strict where JSONSerialization isn't: it rejects true, "18200" and 18200.5.
        struct PortOnly: Decodable { let web_port: Int }
        guard let parsed = try? JSONDecoder().decode(PortOnly.self, from: data) else { return nil }
        return HubOrigin(port: parsed.web_port)
    }

    public func contains(_ url: String?) -> Bool {
        guard let url else { return false }
        let lower = url.lowercased()
        return lower.hasPrefix(prefix) || (port == 80 && lower.hasPrefix("http://127.0.0.1/"))
    }

    /// The hub's own page (path "/"): the only document allowed to talk to the native host.
    public func isHubPage(_ url: String?) -> Bool {
        guard contains(url), let url, let components = URLComponents(string: url) else { return false }
        return components.path == "/"
    }

    /// The page the window loads: the hub home with the launcher token and the overlay flags the web UI looks for.
    /// The token is the server's `secrets.token_urlsafe` value; anything else is refused rather than escaped.
    public func startupURL(token: String) -> URL? {
        guard CapyPaths.isValidToken(token) else { return nil }
        return URL(string: "\(prefix)?t=\(token)&overlay=1&view=home")
    }

    public func startupURL(code: String) -> URL? {
        guard CapyPaths.isValidToken(code), code.count <= 64 else { return nil }
        return URL(string: "\(prefix)?c=\(code)&overlay=1&view=home")
    }

    /// Images the hub opens in a new window (created, edited and upscaled images, thumbnails). They are shown in the
    /// page's own lightbox instead of a second window.
    public func isLightboxImage(_ url: String) -> Bool {
        guard contains(url), let path = URLComponents(string: url)?.path else { return false }
        let pattern = #"^(?:/api/create/img/[\w.\-]+\.png|/api/edit/[0-9a-f]{16}/(?:image|original)\.png|/api/upscale/[0-9a-f]{16}\.png|/api/files/thumb/[0-9]+|/img/[0-9]+(?:_t)?)$"#
        return path.range(of: pattern, options: .regularExpression) != nil
    }

    /// A WebKit content rule list that blocks every load except the hub, the hub's own blobs (images, speech audio)
    /// and inline images. The same policy as the Windows host's WebResourceRequested filter.
    public var contentRuleListJSON: String {
        let hub = "^http://127\\\\.0\\\\.0\\\\.1:\(port)/"
        let blob = "^blob:http://127\\\\.0\\\\.0\\\\.1:\(port)/"
        var rules = [
            #"{"trigger":{"url-filter":".*"},"action":{"type":"block"}}"#,
            #"{"trigger":{"url-filter":"\#(hub)"},"action":{"type":"ignore-previous-rules"}}"#,
            #"{"trigger":{"url-filter":"\#(blob)","resource-type":["image","media"]},"action":{"type":"ignore-previous-rules"}}"#,
            #"{"trigger":{"url-filter":"^data:image/","resource-type":["image"]},"action":{"type":"ignore-previous-rules"}}"#,
        ]
        if port == 80 {
            rules.insert(#"{"trigger":{"url-filter":"^http://127\\.0\\.0\\.1/"},"action":{"type":"ignore-previous-rules"}}"#, at: 2)
        }
        return "[" + rules.joined(separator: ",") + "]"
    }
}
