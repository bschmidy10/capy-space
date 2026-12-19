import XCTest
@testable import CapyCore

final class ToolboxBindingsTests: XCTestCase {
    func testParsesBindingsAndSkipsBadRows() {
        let json = #"""
        {"version": 1, "bindings": [
          {"tool": "launcher", "shortcut": "", "keys": "cmd+option+space", "page": ""},
          {"tool": "snap", "shortcut": "left", "keys": "ctrl+option+left", "page": ""},
          {"tool": "snap", "shortcut": "left", "keys": "ctrl+option+j", "page": ""},
          {"tool": "Bad Id", "keys": "ctrl+option+b"},
          {"tool": "shelf", "keys": "nonsense"},
          {"tool": "files", "shortcut": "", "keys": "ctrl+option+f", "page": "files"},
          "junk"
        ]}
        """#
        let bindings = ToolboxBindings.parse(Data(json.utf8))
        XCTAssertEqual(bindings.map(\.handlerID), ["launcher", "snap.left", "files"])
        XCTAssertEqual(bindings[1].spec.keyCode, 123)
        XCTAssertEqual(bindings[1].spec.description, "⌃⌥←")
        XCTAssertEqual(bindings[2].page, "files")
        XCTAssertEqual(ToolboxBindings.parse(nil), [])
        XCTAssertEqual(ToolboxBindings.parse(Data("{}".utf8)), [])
    }

    func testSwitchedOffClipboardHasNoShortcut() {
        let off = Data(#"{"toolbox": {"clipboard": {"on": false}}, "mac_clipboard_hotkey": "ctrl+option+v"}"#.utf8)
        XCTAssertTrue(ToolboxBindings.isSwitchedOff("clipboard", config: off))
        XCTAssertNil(HotkeySpec.clipboardFromConfig(data: off))
        let on = Data(#"{"toolbox": {"clipboard": {"on": true}}}"#.utf8)
        XCTAssertFalse(ToolboxBindings.isSwitchedOff("clipboard", config: on))
        XCTAssertEqual(HotkeySpec.clipboardFromConfig(data: on)?.description, "⌃⌥V")
    }

    func testNewKeys() {
        XCTAssertEqual(HotkeySpec("ctrl+option+return")?.description, "⌃⌥↩")
        XCTAssertEqual(HotkeySpec("ctrl+option+delete")?.keyCode, 51)
        XCTAssertEqual(ToolboxBindings.openPath("snap"), "/api/toolbox/snap/open")
    }
}
