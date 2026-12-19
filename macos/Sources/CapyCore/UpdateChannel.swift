import Foundation

/// Stable or beta updates. Stable reads the feed attached to the latest release (SUFeedURL); beta reads a second feed
/// that lists the newest beta and the newest stable release, so people on beta also get each stable release once it's
/// newer than their beta. Leaving beta keeps the installed build until a newer stable release arrives (Sparkle never
/// installs an older build).
public enum UpdateChannel: String, Sendable {
    case stable
    case beta

    public static let preferenceKey = "UpdateChannel"
    /// The Info.plist key build-app.sh writes for release builds.
    public static let betaFeedKey = "CapyBetaFeedURL"
    /// The rolling GitHub release that carries the beta feed.
    public static let betaReleaseTag = "beta-channel"
    public static let betaFeedName = "beta-appcast.xml"

    public static func current(_ defaults: UserDefaults = .standard) -> UpdateChannel {
        defaults.string(forKey: preferenceKey).flatMap(UpdateChannel.init(rawValue:)) ?? .stable
    }

    public static func set(_ channel: UpdateChannel, _ defaults: UserDefaults = .standard) {
        defaults.set(channel.rawValue, forKey: preferenceKey)
    }

    /// The beta feed for a release repository ("owner/name").
    public static func betaFeed(repository: String) -> String {
        "https://github.com/\(repository)/releases/download/\(betaReleaseTag)/\(betaFeedName)"
    }

    /// The feed Sparkle should read: nil keeps the stable SUFeedURL. Only an https GitHub release URL is accepted
    /// for beta, so a tampered preference can't point the updater anywhere else (the feed is signed regardless).
    public func feedURL(betaFeed: String?) -> String? {
        guard self == .beta, let betaFeed, let url = URL(string: betaFeed), url.scheme == "https",
              url.host == "github.com", url.path.hasSuffix("/releases/download/\(Self.betaReleaseTag)/\(Self.betaFeedName)")
        else { return nil }
        return betaFeed
    }
}
