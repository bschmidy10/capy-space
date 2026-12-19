import Foundation

/// Everything "Remove Capy Space from This Mac" deletes, worked out before anything is touched so the confirmation can
/// list it. The app performs the plan (RemoveCapy.swift); building it only looks at the file system.
public struct RemovalPlan: Sendable {
    public struct Item: Sendable, Equatable {
        public let url: URL
        public let label: String
        public init(url: URL, label: String) {
            self.url = url
            self.label = label
        }
    }

    /// Folders and files to delete outright (history, notes, models, settings, caches).
    public let deletions: [Item]
    /// The data folder is a git checkout (installed with install-mac.sh): deleting it deletes that source code too.
    public let dataFolderIsCheckout: Bool
    /// Keychain items (service, account) holding the data key.
    public let keychainItems: [(service: String, account: String)]
    /// The app bundle, moved to the Trash last (only when it lives in an Applications folder).
    public let appBundle: URL?

    public static let keychainService = "Capy Space"
    public static let keychainAccounts = ["data-key-v2", "data-key-v1"]

    /// `root`: Capy's data folder. `home`: the user's home folder. `bundle`: the running app.
    public init(root: URL, home: URL, bundleIdentifier: String, bundle: URL?, fileManager: FileManager = .default) {
        func exists(_ url: URL) -> Bool { fileManager.fileExists(atPath: url.path) }
        var items: [Item] = []
        items.append(Item(url: root, label: "Capy Space data: screen history, meeting notes, saved chats, models and settings"))
        // The chat models install-mac.sh puts in the GenieX model cache (llmbackend finds them there). Only Capy's own
        // folders; anything else in that cache belongs to other apps.
        let geniex = home.appendingPathComponent(".cache/geniex/models/local", isDirectory: true)
        for name in ["capy-chat-vl", "capy-chat-small"] {
            let url = geniex.appendingPathComponent(name, isDirectory: true)
            if exists(url) { items.append(Item(url: url, label: "Chat model (\(name))")) }
        }
        let library = home.appendingPathComponent("Library", isDirectory: true)
        let owned: [(String, String)] = [
            ("Caches/\(bundleIdentifier)", "App caches"),
            ("HTTPStorages/\(bundleIdentifier)", "Web storage"),
            ("HTTPStorages/\(bundleIdentifier).binarycookies", "Web cookies"),
            ("WebKit/\(bundleIdentifier)", "Web view data"),
            ("Saved Application State/\(bundleIdentifier).savedState", "Saved window state"),
            ("Preferences/\(bundleIdentifier).plist", "App preferences"),
            ("Application Support/\(bundleIdentifier)", "Update data"),
        ]
        for (path, label) in owned {
            let url = library.appendingPathComponent(path)
            if exists(url) { items.append(Item(url: url, label: label)) }
        }
        deletions = items
        dataFolderIsCheckout = exists(root.appendingPathComponent(".git"))
        keychainItems = Self.keychainAccounts.map { (Self.keychainService, $0) }
        if let bundle, Self.isInstalledCopy(bundle, home: home) {
            appBundle = bundle
        } else {
            appBundle = nil
        }
    }

    /// Only a copy in /Applications or ~/Applications goes to the Trash: never a build folder or the disk image.
    public static func isInstalledCopy(_ bundle: URL, home: URL) -> Bool {
        let parent = bundle.deletingLastPathComponent().standardizedFileURL.path
        return bundle.pathExtension == "app"
            && (parent == "/Applications" || parent == home.appendingPathComponent("Applications").standardizedFileURL.path)
    }

    /// Refuses a plan that would delete something it shouldn't: the home folder, a folder above it, or the system.
    public func isSafe(home: URL) -> Bool {
        let homePath = home.standardizedFileURL.path
        return deletions.allSatisfy { item in
            let path = item.url.standardizedFileURL.path
            let components = item.url.standardizedFileURL.pathComponents
            return path.hasPrefix(homePath + "/") && components.count > home.standardizedFileURL.pathComponents.count + 1
                && !components.contains("..")
        }
    }
}
