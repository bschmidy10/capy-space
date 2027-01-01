import XCTest
@testable import CapyCore

/// Permissions checkup, problem reports, removal and the beta update channel.
final class TrustToolsTests: XCTestCase {
    // MARK: Permissions

    func testEveryPermissionHasASettingsPaneAndPurpose() {
        for permission in MacPermission.allCases {
            XCTAssertNotNil(permission.settingsURL(), permission.rawValue)
            XCTAssertFalse(permission.purpose.isEmpty)
            XCTAssertFalse(permission.title.isEmpty)
        }
        XCTAssertEqual(MacPermission.screenRecording.settingsURL()?.absoluteString,
                       "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")
        XCTAssertEqual(MacPermission.notifications.settingsURL(bundleIdentifier: "io.example.app")?.absoluteString,
                       "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=io.example.app")
        XCTAssertTrue(MacPermission.screenRecording.isEssential)
        XCTAssertNil(MacPermission.notifications.tccService)
    }

    func testOnlyNewlyAllowedScreenOrAccessibilityRestartsTheService() {
        XCTAssertTrue(MacPermission.needsServiceRestart(before: [], after: [.screenRecording]))
        XCTAssertTrue(MacPermission.needsServiceRestart(before: [.screenRecording], after: [.screenRecording, .accessibility]))
        XCTAssertFalse(MacPermission.needsServiceRestart(before: [.screenRecording], after: [.screenRecording, .microphone]))
        XCTAssertFalse(MacPermission.needsServiceRestart(before: [.accessibility], after: []))
    }

    func testThePermissionHasTheNameThisMacUses() {
        XCTAssertEqual(AppControlPermission.name(major: 26, minor: 4), "Accessibility")
        XCTAssertEqual(AppControlPermission.name(major: 27, minor: 2), "Device Control and Data Access")
        XCTAssertEqual(AppControlPermission.name(major: 27, minor: 3), "System & App Protection Override")
        XCTAssertEqual(AppControlPermission.name(major: 28, minor: 0), "System & App Protection Override")
        XCTAssertFalse(AppControlPermission.steps(major: 27, minor: 2).contains("+"))
        XCTAssertTrue(AppControlPermission.steps(major: 27, minor: 3).hasSuffix("Override: click + and choose Capy Space."))
    }

    func testCheckupSummary() {
        let allowed = MacPermission.allCases.map { ($0, PermissionState.allowed) }
        XCTAssertEqual(allowed.checkupSummary, "All permissions allowed")
        XCTAssertEqual([(MacPermission.microphone, PermissionState.notAsked)].checkupSummary, "Microphone is off")
        XCTAssertEqual([(MacPermission.microphone, .denied), (.accessibility, .denied)].checkupSummary,
                       "2 permissions are off")
        XCTAssertEqual([(MacPermission.microphone, .denied), (.screenRecording, .denied)].checkupSummary,
                       "Screen Recording is off: screen history can’t record")
        XCTAssertTrue(PermissionState.notAsked.canPrompt)
        XCTAssertFalse(PermissionState.denied.canPrompt)
        XCTAssertEqual(PermissionState.partial("Allowed for Safari").label, "Allowed for Safari")
    }

    // MARK: Log scrubbing

    func testScrubsSecretsAndPersonalDetails() {
        let scrubber = LogScrubber(secrets: ["Zq9xServiceTokenValue"], home: "/Users/dana")
        let log = """
        GET /?t=abcDEF123&c=987654 HTTP/1.1
        token=Zq9xServiceTokenValue started
        Authorization: Bearer abc.def.ghi-123456
        {"web_brave_key": "BSAxyz123456", "password": "hunter22"}
        sk-ant-api03-AAAAAAAAAAAAAAAAAAAAAAAAAAAA used
        mail from dana.smith@example.com
        ssn 123-45-6789
        opening /Users/dana/Library/Application Support/MyRecall/data/myrecall.log
        sandbox /private/var/folders/Users/dana/x
        session Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7c
        -----BEGIN PRIVATE KEY-----
        MIIEvQIBADANBgkqhkiG9w0BAQEFAASC
        -----END PRIVATE KEY-----
        """
        let clean = scrubber.scrub(log)
        for leak in ["abcDEF123", "987654", "Zq9xServiceTokenValue", "abc.def.ghi-123456", "BSAxyz123456", "hunter22",
                     "AAAAAAAAAAAAAAAAAAAAAAAAAAAA", "dana.smith@example.com", "123-45-6789", "/Users/dana",
                     "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7c", "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"] {
            XCTAssertFalse(clean.contains(leak), "\(leak) survived:\n\(clean)")
        }
        XCTAssertTrue(clean.contains("~/Library/Application Support/MyRecall/data/myrecall.log"))
        XCTAssertTrue(clean.contains("[email]"))
        XCTAssertTrue(clean.contains("[redacted private key]"))
        XCTAssertTrue(clean.contains("GET /?t=[redacted]&c=[redacted] HTTP/1.1"))
    }

    func testKeepsUsefulDiagnostics() {
        let scrubber = LogScrubber(home: "/Users/dana")
        let log = """
        2026-12-17T10:00:00Z model sha256 9f2c4e1b7a3d5f60812c9e4b7a3d5f60812c9e4b7a3d5f60812c9e4b7a3d5f60 ok
        llm_context_tokens: 8192 tokens=512
        exit code 1, port 18200
        /Applications/Capy Space.app/Contents/Resources/capy/app/myrecall.py line 42
        """
        XCTAssertEqual(scrubber.scrub(log), log)
    }

    func testShortSecretsAreIgnored() {
        XCTAssertEqual(LogScrubber(secrets: ["ab"]).scrub("about tab"), "about tab")
    }

    // MARK: Removal

    func testRemovalPlanListsOnlyCapyFiles() throws {
        let fm = FileManager.default
        let home = fm.temporaryDirectory.appendingPathComponent("capy-home-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: home) }
        let root = home.appendingPathComponent("Library/Application Support/MyRecall", isDirectory: true)
        try fm.createDirectory(at: root.appendingPathComponent(".git"), withIntermediateDirectories: true)
        let geniex = home.appendingPathComponent(".cache/geniex/models/local", isDirectory: true)
        try fm.createDirectory(at: geniex.appendingPathComponent("capy-chat-vl"), withIntermediateDirectories: true)
        try fm.createDirectory(at: geniex.appendingPathComponent("someone-elses-model"), withIntermediateDirectories: true)
        try fm.createDirectory(at: home.appendingPathComponent("Library/Caches/io.example.capy"), withIntermediateDirectories: true)

        let plan = RemovalPlan(root: root, home: home, bundleIdentifier: "io.example.capy",
                               bundle: URL(fileURLWithPath: "/tmp/build/Capy Space.app"))
        let paths = plan.deletions.map(\.url.lastPathComponent)
        XCTAssertEqual(paths, ["MyRecall", "capy-chat-vl", "io.example.capy"])
        XCTAssertTrue(plan.dataFolderIsCheckout)
        XCTAssertNil(plan.appBundle)  // a build folder copy is never trashed
        XCTAssertTrue(plan.isSafe(home: home))
        XCTAssertEqual(plan.keychainItems.map { $0.account }, ["data-key-v2", "data-key-v1"])

        let outside = RemovalPlan(root: URL(fileURLWithPath: "/tmp"), home: home, bundleIdentifier: "io.example.capy",
                                  bundle: nil)
        XCTAssertFalse(outside.isSafe(home: home))
        let homeItself = RemovalPlan(root: home, home: home, bundleIdentifier: "io.example.capy", bundle: nil)
        XCTAssertFalse(homeItself.isSafe(home: home))
    }

    func testOnlyAnApplicationsCopyGoesToTheTrash() {
        let home = URL(fileURLWithPath: "/Users/dana")
        XCTAssertTrue(RemovalPlan.isInstalledCopy(URL(fileURLWithPath: "/Applications/Capy Space.app"), home: home))
        XCTAssertTrue(RemovalPlan.isInstalledCopy(URL(fileURLWithPath: "/Users/dana/Applications/Capy Space.app"), home: home))
        XCTAssertFalse(RemovalPlan.isInstalledCopy(URL(fileURLWithPath: "/Volumes/Capy Space/Capy Space.app"), home: home))
        XCTAssertFalse(RemovalPlan.isInstalledCopy(URL(fileURLWithPath: "/Applications"), home: home))
    }

    // MARK: Update channel

    func testBetaFeedOnlyForBetaAndOnlyOnGitHub() throws {
        let suite = "capy-tests-\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        XCTAssertEqual(UpdateChannel.current(defaults), .stable)
        UpdateChannel.set(.beta, defaults)
        XCTAssertEqual(UpdateChannel.current(defaults), .beta)
        defaults.set("nightly", forKey: UpdateChannel.preferenceKey)
        XCTAssertEqual(UpdateChannel.current(defaults), .stable)

        let feed = UpdateChannel.betaFeed(repository: "owner/capy")
        XCTAssertEqual(feed, "https://github.com/owner/capy/releases/download/beta-channel/beta-appcast.xml")
        XCTAssertEqual(UpdateChannel.beta.feedURL(betaFeed: feed), feed)
        XCTAssertNil(UpdateChannel.stable.feedURL(betaFeed: feed))
        XCTAssertNil(UpdateChannel.beta.feedURL(betaFeed: nil))
        XCTAssertNil(UpdateChannel.beta.feedURL(betaFeed: "http://github.com/owner/capy/releases/download/beta-channel/beta-appcast.xml"))
        XCTAssertNil(UpdateChannel.beta.feedURL(betaFeed: "https://example.com/owner/capy/releases/download/beta-channel/beta-appcast.xml"))
    }
}
