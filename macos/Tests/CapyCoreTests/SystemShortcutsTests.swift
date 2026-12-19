import XCTest
@testable import CapyCore

final class SystemShortcutsTests: XCTestCase {
    private let quickAsk = (spec: HotkeySpec("ctrl+option+space")!, name: "Quick Ask")
    private let capy = (spec: HotkeySpec("option+space")!, name: "Open Capy Space")

    func testDefaultsApplyWhenMacOSHasNoEntries() {
        let lines = SystemShortcuts.clashes([quickAsk, capy], symbolicHotKeys: nil, voiceOver: false)
        XCTAssertEqual(lines.count, 1)
        XCTAssertTrue(lines[0].contains("Select next source in Input menu"))
    }

    func testDisabledOrMovedSystemShortcutsDontClash() {
        let off: [String: Any] = ["61": ["enabled": false]]
        XCTAssertEqual(SystemShortcuts.clashes([quickAsk], symbolicHotKeys: off, voiceOver: false), [])
        // Input source switching moved to ⌥Space: it now collides with Capy's ⌥Space instead.
        let moved: [String: Any] = ["61": ["enabled": true, "value": ["parameters": [32, 49, 0x80000], "type": "standard"]]]
        let lines = SystemShortcuts.clashes([quickAsk, capy], symbolicHotKeys: moved, voiceOver: false)
        XCTAssertEqual(lines.count, 1)
        XCTAssertTrue(lines[0].hasPrefix("⌥Space (Open Capy Space)"))
    }

    func testSpotlightKeysAreRead() {
        let spotlight = (spec: HotkeySpec("cmd+space")!, name: "Open Capy Space")
        XCTAssertEqual(SystemShortcuts.clashes([spotlight], symbolicHotKeys: [:], voiceOver: false).count, 1)
        let off: [String: Any] = ["64": ["enabled": false]]
        XCTAssertEqual(SystemShortcuts.clashes([spotlight], symbolicHotKeys: off, voiceOver: false), [])
    }

    func testVoiceOverNamesControlOptionShortcuts() {
        let clipboard = (spec: HotkeySpec("ctrl+option+v")!, name: "Clipboard")
        let lines = SystemShortcuts.clashes([capy, clipboard], symbolicHotKeys: ["61": ["enabled": false]], voiceOver: true)
        XCTAssertEqual(lines.count, 1)
        XCTAssertTrue(lines[0].contains("⌃⌥V"))
        XCTAssertFalse(lines[0].contains("⌥Space"))
    }

    func testSpecFromKeyCode() {
        XCTAssertEqual(HotkeySpec(keyCode: 49, modifiers: HotkeySpec.control | HotkeySpec.option),
                       HotkeySpec("ctrl+option+space"))
        XCTAssertNil(HotkeySpec(keyCode: 999, modifiers: 0))
    }
}
