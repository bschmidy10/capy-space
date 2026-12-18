import Foundation

/// Removes secrets and personal details from log text before it goes into a problem report: keys and tokens, values
/// after "password", "token" and the like, hub sign-in codes in URLs, private keys, email addresses, ID numbers, and the
/// account name in home-folder paths. Exact values the app knows are secret (the service token, saved API keys) are
/// removed wherever they appear. What's left is meant to be read by a person before it's shared.
public struct LogScrubber: Sendable {
    public static let redacted = "[redacted]"

    private let literals: [String]
    private let home: String?
    private let user: String?

    /// `secrets`: exact values to remove (values shorter than 6 characters are ignored, they would match too much).
    /// `home`: the home folder to show as "~".
    public init(secrets: [String] = [], home: String? = nil) {
        literals = Array(Set(secrets.filter { $0.count >= 6 })).sorted { $0.count > $1.count }
        let trimmed = home.map { $0.hasSuffix("/") ? String($0.dropLast()) : $0 }
        self.home = (trimmed?.isEmpty ?? true) ? nil : trimmed
        user = self.home.flatMap { path in
            let name = (path as NSString).lastPathComponent
            return name.count >= 2 ? name : nil
        }
    }

    // Order matters: whole blocks first, then labelled values, then free-standing shapes.
    private static let rules: [(NSRegularExpression, String)] = {
        let raw: [(String, String)] = [
            // A PEM private key, with or without its END line in the same text.
            (#"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----|[\s\S]*)"#,
             "[redacted private key]"),
            // Authorization headers and bearer tokens.
            (#"(?i)\b(authorization|proxy-authorization)(["']?\s*[:=]\s*["']?)(?:bearer\s+|basic\s+)?[^\s"',;]+"#,
             "$1$2" + redacted),
            (#"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"#, "$1" + redacted),
            // Sign-in codes and tokens in URLs: ?t=…, &c=…, token=…, key=…, sig=…
            (#"(?i)([?&](?:t|c|token|access_token|code|key|api_key|apikey|sig|signature|auth|session)=)[^&\s"'#]+"#,
             "$1" + redacted),
            // Cookies Capy sets for the hub.
            (#"(?i)\b((?:set-)?cookie["']?\s*[:=]\s*["']?)[^\r\n"']+"#, "$1" + redacted),
            (#"(?i)\b(myrecall=)[^;\s"']+"#, "$1" + redacted),
            // Labelled secrets: password: x, "api_key": "x", secret=x, token = x …
            (#"(?i)(\b(?:password|passwd|pwd|passcode|pass\s?phrase|secret|client_secret|api[\s_-]?key|access[\s_-]?token|refresh[\s_-]?token|auth[\s_-]?token|token|brave_key|web_brave_key|data[\s_-]?key)["']?\s*[:=]\s*["']?)[^\s"',;}&]+"#,
             "$1" + redacted),
            // Well-known key formats (the same list as app/redact.py).
            (#"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9\-]{10,}|AIza[0-9A-Za-z_\-]{35}|glpat-[A-Za-z0-9_\-]{20}|eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})"#,
             "[redacted key]"),
            // Email addresses.
            (#"(?i)\b[A-Z0-9._%+-]{1,64}@[A-Z0-9.-]{1,253}\.[A-Z]{2,24}\b"#, "[email]"),
            // US Social Security numbers.
            (#"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b"#, "[ID number]"),
        ]
        return raw.compactMap { pattern, template in
            (try? NSRegularExpression(pattern: pattern)).map { ($0, template) }
        }
    }()

    /// Long random-looking strings (base64 or base64url keys, session tokens): 32+ characters mixing upper case, lower
    /// case and digits. Hex digests (lower case and digits only) and ordinary words are left alone.
    private static let opaque = try! NSRegularExpression(pattern: #"(?<![A-Za-z0-9_+/-])[A-Za-z0-9_+/-]{32,}={0,2}(?![A-Za-z0-9_+/=-])"#)

    public func scrub(_ text: String) -> String {
        var result = text
        for value in literals {
            result = result.replacingOccurrences(of: value, with: Self.redacted)
        }
        for (expression, template) in Self.rules {
            let range = NSRange(result.startIndex..., in: result)
            result = expression.stringByReplacingMatches(in: result, range: range, withTemplate: template)
        }
        result = Self.replaceOpaque(in: result)
        if let home {
            result = result.replacingOccurrences(of: home, with: "~")
        }
        if let user {
            // Other spellings of the home folder: /Users/name in a sandbox container path, or file:///Users/name.
            result = result.replacingOccurrences(of: "/Users/" + user, with: "/Users/[user]")
        }
        return result
    }

    private static func replaceOpaque(in text: String) -> String {
        let ns = text as NSString
        let matches = opaque.matches(in: text, range: NSRange(location: 0, length: ns.length))
        guard !matches.isEmpty else { return text }
        var output = ""
        var cursor = 0
        for match in matches {
            let candidate = ns.substring(with: match.range)
            guard looksRandom(candidate) else { continue }
            output += ns.substring(with: NSRange(location: cursor, length: match.range.location - cursor))
            output += redacted
            cursor = match.range.location + match.range.length
        }
        output += ns.substring(from: cursor)
        return output
    }

    private static func looksRandom(_ value: String) -> Bool {
        var upper = false, lower = false, digit = false
        for scalar in value.unicodeScalars {
            switch scalar {
            case "A"..."Z": upper = true
            case "a"..."z": lower = true
            case "0"..."9": digit = true
            default: break
            }
        }
        // Paths like a/b/c are not keys.
        if value.filter({ $0 == "/" }).count > 2 { return false }
        return upper && lower && digit
    }
}
