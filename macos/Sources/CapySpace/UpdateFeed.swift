#if canImport(Sparkle)
import CapyCore
import Foundation
import Sparkle

/// Points Sparkle at the beta feed while Get beta updates is on (Help in the menu-bar menu). The beta feed lists the newest
/// beta and the newest regular release, so people on beta get regular releases too. Without the setting, or in a
/// build without a beta feed, Sparkle keeps SUFeedURL, the regular feed.
@MainActor
final class UpdateFeedDelegate: NSObject, SPUUpdaterDelegate {
    /// Written by build-app.sh for release builds (CapyBetaFeedURL).
    static var betaFeed: String? {
        Bundle.main.object(forInfoDictionaryKey: UpdateChannel.betaFeedKey) as? String
    }

    func feedURLString(for updater: SPUUpdater) -> String? {
        UpdateChannel.current().feedURL(betaFeed: Self.betaFeed)
    }

    /// Beta items carry <sparkle:channel>beta</sparkle:channel> (macos/merge-appcast.py); Sparkle skips them unless
    /// the channel is allowed here.
    func allowedChannels(for updater: SPUUpdater) -> Set<String> {
        UpdateChannel.current() == .beta ? ["beta"] : []
    }
}
#endif
