import XCTest
@testable import CapyCore

final class HubOriginTests: XCTestCase {
    private func origin(_ json: String) -> HubOrigin? { HubOrigin.fromConfig(data: Data(json.utf8)) }

    func testConfigPort() {
        XCTAssertEqual(origin("{}")?.port, 18200)
        XCTAssertEqual(origin(#"{"web_port": 18300, "theme": "dark"}"#)?.port, 18300)
        XCTAssertNil(origin(#"{"web_port": 0}"#))
        XCTAssertNil(origin(#"{"web_port": 70000}"#))
        XCTAssertNil(origin(#"{"web_port": "18200"}"#))
        XCTAssertNil(origin(#"{"web_port": true}"#))
        XCTAssertNil(origin(#"{"web_port": 18200.5}"#))
        XCTAssertNil(origin("[18200]"))
        XCTAssertNil(origin("not json"))
    }

    func testMissingConfigFileUsesDefault() {
        let missing = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString + ".json")
        XCTAssertEqual(HubOrigin.fromConfig(at: missing)?.port, 18200)
    }

    func testContainsOnlyTheHub() {
        let hub = HubOrigin(port: 18200)!
        XCTAssertTrue(hub.contains("http://127.0.0.1:18200/"))
        XCTAssertTrue(hub.contains("HTTP://127.0.0.1:18200/api/status"))
        XCTAssertFalse(hub.contains("http://127.0.0.1:18201/"))
        XCTAssertFalse(hub.contains("http://127.0.0.1:182000/"))
        XCTAssertFalse(hub.contains("http://localhost:18200/"))
        XCTAssertFalse(hub.contains("https://127.0.0.1:18200/"))
        XCTAssertFalse(hub.contains("http://127.0.0.1:18200@evil.example/"))
        XCTAssertFalse(hub.contains(nil))
    }

    func testHubPage() {
        let hub = HubOrigin(port: 18200)!
        XCTAssertTrue(hub.isHubPage("http://127.0.0.1:18200/?t=abc&overlay=1"))
        XCTAssertFalse(hub.isHubPage("http://127.0.0.1:18200/api/status"))
        XCTAssertFalse(hub.isHubPage("http://127.0.0.1:18201/"))
    }

    func testStartupURL() {
        let hub = HubOrigin(port: 18200)!
        XCTAssertEqual(hub.startupURL(token: "aB3_-x")?.absoluteString,
                       "http://127.0.0.1:18200/?t=aB3_-x&overlay=1&view=home")
        XCTAssertNil(hub.startupURL(token: "a&b"))
        XCTAssertNil(hub.startupURL(token: ""))
    }

    func testLightboxImages() {
        let hub = HubOrigin(port: 18200)!
        XCTAssertTrue(hub.isLightboxImage("http://127.0.0.1:18200/api/files/thumb/42"))
        XCTAssertFalse(hub.isLightboxImage("http://127.0.0.1:18200/api/create/img/cat_1.png"))
        XCTAssertTrue(hub.isLightboxImage("http://127.0.0.1:18200/img/42_t"))
        XCTAssertFalse(hub.isLightboxImage("http://127.0.0.1:18200/api/files/thumb/x"))
        XCTAssertFalse(hub.isLightboxImage("https://example.com/img/42"))
    }

    func testContentRulesAreValidJSON() throws {
        for port in [80, 18200] {
            let json = HubOrigin(port: port)!.contentRuleListJSON
            let rules = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(json.utf8)) as? [[String: Any]])
            XCTAssertEqual((rules.first?["action"] as? [String: String])?["type"], "block")
            let filters = rules.compactMap { ($0["trigger"] as? [String: Any])?["url-filter"] as? String }
            XCTAssertTrue(filters.contains(#"^http://127\.0\.0\.1:\#(port)/"#))
        }
    }
}

final class CapyLinkTests: XCTestCase {
    func testQuestions() {
        XCTAssertEqual(CapyLink.question(from: "capy:what%20did%20I%20work%20on%20today"), "what did I work on today")
        XCTAssertEqual(CapyLink.question(from: "CAPY://weather%20tomorrow/"), "weather tomorrow")
        XCTAssertEqual(CapyLink.question(from: "myrecall:hello"), "hello")
        XCTAssertEqual(CapyLink.question(from: "capy:"), "")
        XCTAssertEqual(CapyLink.question(from: "capy:%20/%20"), "")
        XCTAssertNil(CapyLink.question(from: "https://example.com"))
        XCTAssertNil(CapyLink.question(from: "nocolon"))
        XCTAssertEqual(CapyLink.question(from: "capy:" + String(repeating: "a", count: 1500))?.count, 1000)
    }
}

final class HotkeySpecTests: XCTestCase {
    func testOptionSpaceConflictsNameRunningApps() {
        let spec = HotkeySpec("option+space")!
        XCTAssertEqual(spec.conflictingApps(running: ["com.raycast.macos", "com.apple.finder", "com.openai.chat",
                                                       "com.openai.chat"]), ["ChatGPT", "Raycast"])
        XCTAssertEqual(spec.conflictingApps(running: ["com.apple.finder"]), [])
        XCTAssertEqual(HotkeySpec("ctrl+option+space")!.conflictingApps(running: ["com.openai.chat"]), [])
    }

    func testParsing() {
        let spec = HotkeySpec("option+space")
        XCTAssertEqual(spec?.keyCode, 49)
        XCTAssertEqual(spec?.modifiers, HotkeySpec.option)
        XCTAssertEqual(spec?.description, "⌥Space")
        XCTAssertEqual(HotkeySpec("Cmd + Shift + K")?.modifiers, HotkeySpec.command | HotkeySpec.shift)
        XCTAssertEqual(HotkeySpec("ctrl+alt+c")?.description, "⌃⌥C")
        XCTAssertEqual(HotkeySpec("f13")?.keyCode, 105)
        XCTAssertNil(HotkeySpec("space"))
        XCTAssertNil(HotkeySpec("k"))
        XCTAssertNil(HotkeySpec("hyper+k"))
        XCTAssertNil(HotkeySpec("option+"))
    }

    func testConfig() {
        XCTAssertEqual(HotkeySpec.fromConfig(data: Data(#"{"mac_hotkey": "cmd+shift+space"}"#.utf8)).description, "⇧⌘Space")
        XCTAssertEqual(HotkeySpec.fromConfig(data: Data(#"{"mac_hotkey": "nonsense"}"#.utf8)).description, "⌥Space")
        XCTAssertEqual(HotkeySpec.fromConfig(data: Data(#"{"mac_hotkey": 5}"#.utf8)).description, "⌥Space")
        XCTAssertEqual(HotkeySpec.fromConfig(data: nil).description, "⌥Space")
        XCTAssertEqual(HotkeySpec.fromConfig(data: Data(#"{"mac_hotkey": "off"}"#.utf8)).description, "⌥Space")
    }

    func testCaptionsHotkeyConfig() {
        XCTAssertNil(HotkeySpec.captionsFromConfig(data: nil))  // opt-in: a new install ships three shortcuts
        XCTAssertEqual(HotkeySpec.captionsFromConfig(data: Data(#"{"mac_captions_hotkey": "ctrl+option+l"}"#.utf8))?.description, "⌃⌥L")
        XCTAssertNil(HotkeySpec.captionsFromConfig(data: Data(#"{"mac_captions_hotkey": "off"}"#.utf8)))
        XCTAssertEqual(HotkeySpec.captionsFromConfig(data: Data(#"{"mac_captions_hotkey": "cmd+shift+l"}"#.utf8))?.description, "⇧⌘L")
    }

    func testMinibarHotkeyConfig() {
        XCTAssertEqual(HotkeySpec.minibarFromConfig(data: nil)?.description, "⌃⌥A")  // ⌃⌥Space is macOS's input-source switch
        XCTAssertEqual(HotkeySpec.minibarFromConfig(data: Data(#"{"mac_minibar_hotkey": "ctrl+option+a"}"#.utf8))?.description, "⌃⌥A")
        XCTAssertNil(HotkeySpec.minibarFromConfig(data: Data(#"{"mac_minibar_hotkey": "off"}"#.utf8)))
        XCTAssertEqual(HotkeySpec.minibarFromConfig(data: Data(#"{"mac_minibar_hotkey": "cmd+shift+a"}"#.utf8))?.description, "⇧⌘A")
        XCTAssertEqual(HotkeySpec.minibarFromConfig(data: Data(#"{"mac_minibar_hotkey": "a"}"#.utf8))?.description, "⌃⌥A")  // invalid: the default
        XCTAssertNil(HotkeySpec.minibarFromConfig(data: Data(#"{"toolbox": {"launcher": {"on": false}}}"#.utf8)))
    }

    func testClipboardHotkeyConfig() {
        XCTAssertEqual(HotkeySpec.clipboardFromConfig(data: nil)?.description, "⌃⌥V")
        XCTAssertEqual(HotkeySpec.clipboardFromConfig(data: Data(#"{"mac_clipboard_hotkey": "cmd+shift+c"}"#.utf8))?.description, "⇧⌘C")
        XCTAssertNil(HotkeySpec.clipboardFromConfig(data: Data(#"{"mac_clipboard_hotkey": "off"}"#.utf8)))
        XCTAssertEqual(HotkeySpec.clipboardFromConfig(data: Data(#"{"mac_clipboard_hotkey": "v"}"#.utf8))?.description, "⌃⌥V")
    }

    func testOverlayCommands() {
        XCTAssertEqual(OverlayCommand("show"), OverlayCommand(verb: .show))
        XCTAssertEqual(OverlayCommand("show prefs\n"), OverlayCommand(verb: .show, view: "prefs"))
        XCTAssertEqual(OverlayCommand("toggle clipboard"), OverlayCommand(verb: .toggle, view: "clipboard"))
        XCTAssertEqual(OverlayCommand("captions")?.verb, .captions)
        XCTAssertNil(OverlayCommand("promise-found"))  // removed with promise tracking
        XCTAssertNil(OverlayCommand("recap-ready Send the deck"))
        XCTAssertEqual(OverlayCommand("recap-ready")?.verb, .recapReady)
        XCTAssertEqual(OverlayCommand("alert-ready")?.verb, .alertReady)
        XCTAssertEqual(OverlayCommand("show alerts")?.view, "alerts")
        XCTAssertEqual(OverlayCommand("show recap")?.view, "recap")
        XCTAssertNil(OverlayCommand("captions home"))
        XCTAssertNil(OverlayCommand("companion"))  // removed with the cursor companion
        XCTAssertEqual(OverlayCommand("dock"), OverlayCommand(verb: .dock))
        XCTAssertNil(OverlayCommand("dock home"))
        XCTAssertEqual(OverlayCommand("dropshelf"), OverlayCommand(verb: .dropShelf))
        XCTAssertNil(OverlayCommand("dropshelf home"))
        XCTAssertEqual(OverlayCommand("textfix"), OverlayCommand(verb: .textFix))
        XCTAssertEqual(OverlayCommand("show filefix"), OverlayCommand(verb: .show, view: "filefix"))
        XCTAssertEqual(OverlayCommand("hide"), OverlayCommand(verb: .hide))
        XCTAssertNil(OverlayCommand("hide prefs"))
        XCTAssertNil(OverlayCommand("show https://example.com"))
        XCTAssertNil(OverlayCommand("show prefs extra"))
        XCTAssertNil(OverlayCommand("rm -rf"))
        XCTAssertNil(OverlayCommand(""))
        XCTAssertNil(OverlayCommand(String(repeating: "x", count: 100)))
    }

    func testCallCommands() {
        XCTAssertEqual(OverlayCommand("callprompt Zoom\n"), OverlayCommand(verb: .callPrompt, app: "Zoom"))
        XCTAssertEqual(OverlayCommand("callprompt GoTo Meeting")?.app, "GoTo Meeting")
        XCTAssertEqual(OverlayCommand("callended Teams")?.verb, .callEnded)
        XCTAssertEqual(OverlayCommand("callstarted Amazon Chime")?.app, "Amazon Chime")
        XCTAssertNil(OverlayCommand("callprompt"))
        XCTAssertNil(OverlayCommand("callprompt  "))
        XCTAssertNil(OverlayCommand("callprompt -Zoom"))
        XCTAssertNil(OverlayCommand("callprompt Zoom\u{202E}"))
        XCTAssertNil(OverlayCommand("callprompt Zoöm"))
        XCTAssertNil(OverlayCommand("callprompt " + String(repeating: "a", count: 41)))
        XCTAssertNil(OverlayCommand("show Zoom"))
    }

    func testMenuBarStateCommands() {
        XCTAssertEqual(OverlayCommand("history paused\n"), OverlayCommand(verb: .history, state: "paused"))
        XCTAssertEqual(OverlayCommand("permission missing")?.state, "missing")
        XCTAssertEqual(OverlayCommand("notes on"), OverlayCommand(verb: .notes, state: "on"))
        XCTAssertEqual(OverlayCommand("service stopping")?.verb, .service)
        XCTAssertNil(OverlayCommand("history"))
        XCTAssertNil(OverlayCommand("notes maybe"))
        XCTAssertNil(OverlayCommand("history on extra"))
        XCTAssertNil(OverlayCommand("service home"))
        XCTAssertNil(OverlayCommand("show history"))
        XCTAssertNil(OverlayCommand("show")?.state)
    }
}

final class CapyPathsTests: XCTestCase {
    func testRootOverrideAndToken() throws {
        let dir = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString)
        let paths = CapyPaths.current(environment: ["CAPY_ROOT": dir.path])
        XCTAssertEqual(paths.root.standardizedFileURL.path, dir.standardizedFileURL.path)
        XCTAssertNil(paths.readToken())
        try FileManager.default.createDirectory(at: paths.token.deletingLastPathComponent(), withIntermediateDirectories: true)
        try "Ab-_09\n".write(to: paths.token, atomically: true, encoding: .utf8)
        XCTAssertEqual(paths.readToken(), "Ab-_09")
        try "bad token".write(to: paths.token, atomically: true, encoding: .utf8)
        XCTAssertNil(paths.readToken())
        try? FileManager.default.removeItem(at: dir)
    }
}
