import Foundation

/// `capy:<question>` links (and the older `myrecall:<question>`), as app/launch.py reads them on Windows:
/// `open "capy:what%20did%20I%20work%20on%20today"` asks Capy that question; a bare `capy:` just opens Capy Space.
public enum CapyLink {
    public static let schemes = ["capy", "myrecall"]
    public static let maxLength = 1000

    /// The question carried by the link: "" for a bare link, nil when it isn't a capy:/myrecall: link at all.
    public static func question(from link: String) -> String? {
        guard let colon = link.firstIndex(of: ":"),
              schemes.contains(link[..<colon].lowercased()) else { return nil }
        let rest = String(link[link.index(after: colon)...])
        let decoded = rest.removingPercentEncoding ?? rest
        // Same trimming as launch.py: whitespace, then slashes (capy://...), then whitespace again.
        let trimmed = decoded
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return String(trimmed.prefix(maxLength))
    }
}
