import AppKit
import CapyCore
import Security
import ServiceManagement

/// Remove Capy Space from This Mac: stops the service, turns off Open at Login, deletes the data key from Keychain
/// and every folder Capy wrote (history, notes, models, settings, caches), moves the app to the Trash, and lists the
/// permissions to turn off in System Settings. Asks first, with the list and size of what goes; the data can't be
/// recovered afterwards because its key is gone.
@MainActor
final class RemoveCapy {
    private let paths: CapyPaths
    /// Stops the server and calls back once it has exited (ServiceSupervisor.stop).
    var stopService: ((@escaping () -> Void) -> Void)?
    /// Closes Capy's windows and panels before the folders go.
    var closeWindows: (() -> Void)?
    var log: ((String) -> Void)?

    init(paths: CapyPaths) {
        self.paths = paths
    }

    private var bundleIdentifier: String { Bundle.main.bundleIdentifier ?? "io.github.bschmidy10.capyspace" }

    func run() {
        let home = URL(fileURLWithPath: NSHomeDirectory(), isDirectory: true)
        let plan = RemovalPlan(root: paths.root, home: home, bundleIdentifier: bundleIdentifier,
                               bundle: Bundle.main.bundleURL)
        NSApp.activate(ignoringOtherApps: true)
        guard plan.isSafe(home: home) else {
            let alert = NSAlert()
            alert.messageText = "Capy Space can’t remove this data folder"
            alert.informativeText = "Capy’s data folder (\(paths.root.path)) is outside your home folder, so it wasn’t "
                + "touched. Delete it yourself if you’re sure it only holds Capy’s data."
            alert.runModal()
            return
        }
        guard confirm(plan) else { return }
        log?("removing Capy Space from this Mac")
        closeWindows?()
        let finish: () -> Void = { [weak self] in
            Task { @MainActor in self?.remove(plan) }
        }
        if let stopService { stopService(finish) } else { finish() }
    }

    private func confirm(_ plan: RemovalPlan) -> Bool {
        let size = Self.size(of: plan.deletions.map(\.url))
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = "Remove Capy Space and all its data from this Mac?"
        var text = "This permanently deletes, from this Mac (\(ByteCountFormatter.string(fromByteCount: size, countStyle: .file))):\n"
        text += plan.deletions.map { "• " + $0.label }.joined(separator: "\n")
        text += "\n• The data key in your Keychain, so any copies of Capy’s encrypted data can’t be opened"
        text += "\n• Open at Login"
        if plan.appBundle != nil { text += "\n• The Capy Space app (moved to the Trash)" }
        if plan.dataFolderIsCheckout {
            text += "\n\nThe data folder is also the source checkout install-mac.sh made. Its code is deleted too."
        }
        text += "\n\nBackups you saved elsewhere aren’t touched. This can’t be undone."
        alert.informativeText = text
        alert.addButton(withTitle: "Remove Everything")
        alert.addButton(withTitle: "Cancel")
        alert.buttons.first?.hasDestructiveAction = true
        return alert.runModal() == .alertFirstButtonReturn
    }

    private func remove(_ plan: RemovalPlan) {
        var problems: [String] = []
        if SMAppService.mainApp.status == .enabled {
            do { try SMAppService.mainApp.unregister() } catch { problems.append("Open at Login: \(error.localizedDescription)") }
        }
        for (service, account) in plan.keychainItems {
            let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                        kSecAttrService as String: service,
                                        kSecAttrAccount as String: account]
            let status = SecItemDelete(query as CFDictionary)
            if status != errSecSuccess && status != errSecItemNotFound {
                problems.append("Keychain item \(account) (error \(status))")
            }
        }
        let fm = FileManager.default
        for item in plan.deletions where fm.fileExists(atPath: item.url.path) {
            do { try fm.removeItem(at: item.url) } catch { problems.append("\(item.url.path): \(error.localizedDescription)") }
        }
        UserDefaults.standard.removePersistentDomain(forName: bundleIdentifier)
        // Clear Capy's entries in the privacy lists. macOS may keep some until you switch them off by hand.
        for service in MacPermission.allCases.compactMap(\.tccService) {
            let reset = Process()
            reset.executableURL = URL(fileURLWithPath: "/usr/bin/tccutil")
            reset.arguments = ["reset", service, bundleIdentifier]
            reset.standardOutput = FileHandle.nullDevice
            reset.standardError = FileHandle.nullDevice
            try? reset.run()
            reset.waitUntilExit()
        }
        var trashed = false
        if let app = plan.appBundle {
            do { try fm.trashItem(at: app, resultingItemURL: nil); trashed = true } catch {
                problems.append("Moving the app to the Trash: \(error.localizedDescription)")
            }
        }
        finished(problems: problems, trashed: trashed)
    }

    private func finished(problems: [String], trashed: Bool) {
        let alert = NSAlert()
        alert.messageText = problems.isEmpty ? "Capy Space was removed" : "Capy Space was mostly removed"
        var text = problems.isEmpty ? "Your history, notes, models, settings and data key are gone." : "Some items couldn’t be removed:\n"
            + problems.map { "• " + $0 }.joined(separator: "\n")
        text += "\n\nLast step: in System Settings › Privacy & Security, turn off or remove Capy Space under "
            + MacPermission.allCases.filter { $0 != .notifications }.map(\.title).joined(separator: ", ")
            + ". Capy asked macOS to forget them, but some lists keep an entry until you remove it."
        if !trashed { text += "\n\nThen drag Capy Space from Applications to the Trash." }
        alert.informativeText = text
        alert.addButton(withTitle: "Open Privacy & Security")
        alert.addButton(withTitle: "Quit")
        NSApp.activate(ignoringOtherApps: true)
        if alert.runModal() == .alertFirstButtonReturn,
           let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy") {
            NSWorkspace.shared.open(url)
        }
        exit(0)  // the data folder is gone: quit without the usual shutdown, which would write logs and state again
    }

    private static func size(of urls: [URL]) -> Int64 {
        let fm = FileManager.default
        var total: Int64 = 0
        for url in urls {
            guard let walker = fm.enumerator(at: url, includingPropertiesForKeys: [.totalFileAllocatedSizeKey, .isSymbolicLinkKey],
                                             options: [], errorHandler: { _, _ in true }) else { continue }
            for case let file as URL in walker {
                let values = try? file.resourceValues(forKeys: [.totalFileAllocatedSizeKey, .isSymbolicLinkKey])
                if values?.isSymbolicLink == true { continue }
                total += Int64(values?.totalFileAllocatedSize ?? 0)
            }
        }
        return total
    }
}
