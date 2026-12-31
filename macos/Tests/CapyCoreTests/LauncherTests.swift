import XCTest
@testable import CapyCore

final class LauncherTests: XCTestCase {
    private func reply(_ json: String) -> Launcher.Reply? {
        Launcher.parse(try? JSONSerialization.jsonObject(with: Data(json.utf8)))
    }

    func testParsesEveryActionKind() {
        let r = reply(#"""
        {"pending": true, "items": [
          {"id": "app:/Applications/Safari.app", "kind": "app", "title": "Safari", "subtitle": "Application",
           "action": {"type": "open", "path": "/Applications/Safari.app"}},
          {"id": "calc:2*21", "kind": "calc", "title": "42", "action": {"type": "copy", "text": "42"}},
          {"id": "clip:7", "kind": "clip", "title": "invoice", "action": {"type": "clip", "id": 7}},
          {"id": "snippet:a", "kind": "snippet", "title": "Signature", "action": {"type": "snippet", "trigger": ";sig"}},
          {"id": "capy:tools", "kind": "command", "title": "Tools", "action": {"type": "hub", "view": "tools"}},
          {"id": "tool:snap.left", "kind": "command", "title": "Left Half", "action": {"type": "tool", "tool": "snap", "command": "left"}},
          {"id": "settings:theme", "kind": "settings", "title": "Appearance",
           "action": {"type": "open", "url": "x-apple.systempreferences:com.apple.Appearance-Settings.extension"}},
          {"id": "fx", "kind": "calc", "title": "Getting exchange rates…", "action": {"type": "none"}},
          {"id": "ask", "kind": "ask", "title": "Ask Capy", "action": {"type": "ask", "q": "why"}}
        ]}
        """#)
        XCTAssertEqual(r?.pending, true)
        XCTAssertEqual(r?.items.map(\.action), [
            .open(path: "/Applications/Safari.app"), .copy("42"), .clip(id: 7), .snippet(trigger: ";sig"), .hub(view: "tools", question: nil),
            .tool(id: "snap", command: "left"),
            .openURL("x-apple.systempreferences:com.apple.Appearance-Settings.extension"), .info, .ask("why"),
        ])
        XCTAssertEqual(r?.items.first?.subtitle, "Application")
        XCTAssertEqual(r?.items[1].subtitle, "")
    }

    func testDropsActionsItCannotRunSafely() {
        let r = reply(#"""
        {"items": [
          {"id": "a", "title": "Relative", "action": {"type": "open", "path": "Applications/Evil.app"}},
          {"id": "b", "title": "Web link", "action": {"type": "open", "url": "https://example.com"}},
          {"id": "c", "title": "Script", "action": {"type": "open", "url": "file:///tmp/x.command"}},
          {"id": "d", "title": "Bad tool", "action": {"type": "tool", "tool": "../etc", "command": "x"}},
          {"id": "e", "title": "Bad clip", "action": {"type": "clip", "id": -1}},
          {"id": "e2", "title": "No trigger", "action": {"type": "snippet", "trigger": ""}},
          {"id": "f", "title": "Unknown", "action": {"type": "shell", "cmd": "rm"}},
          {"id": "g", "title": "Kept", "action": {"type": "ask", "q": "ok"}}
        ]}
        """#)
        XCTAssertEqual(r?.items.map(\.id), ["g"])
        XCTAssertNil(reply(#"{"error": "locked"}"#))
        XCTAssertNil(reply("[]"))
    }

    func testAtMostNineRows() {
        let rows = (0..<20).map { #"{"id": "\#($0)", "title": "x", "action": {"type": "ask", "q": ""}}"# }
        XCTAssertEqual(reply(#"{"items": [\#(rows.joined(separator: ","))]}"#)?.items.count, 9)
    }

    func testSelectionWraps() {
        XCTAssertEqual(Launcher.move(0, by: -1, count: 4), 3)
        XCTAssertEqual(Launcher.move(3, by: 1, count: 4), 0)
        XCTAssertEqual(Launcher.move(1, by: 1, count: 4), 2)
        XCTAssertEqual(Launcher.move(0, by: 1, count: 0), 0)
    }

    func testToolShortcutAndPath() {
        XCTAssertEqual(Launcher.toolShortcut("open"), "")
        XCTAssertEqual(Launcher.toolShortcut("left"), "left")
        XCTAssertEqual(Launcher.path(for: "100 usd & eur"), "/api/launcher?q=100%20usd%20%26%20eur")
        XCTAssertEqual(Launcher.path(for: "a+b=c?"), "/api/launcher?q=a%2Bb%3Dc%3F")
    }
}
