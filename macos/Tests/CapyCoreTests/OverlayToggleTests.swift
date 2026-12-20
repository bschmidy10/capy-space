import CoreGraphics
import XCTest
@testable import CapyCore

final class OverlayToggleTests: XCTestCase {
    func testClosingSidePanelRestoresItsSourceMode() {
        for source in [WindowMode.overlay, .window] {
            var layout = OverlayPresentation()
            layout.select(source)
            XCTAssertEqual(layout.afterClose, source)
            for _ in 0..<3 {
                layout.select(layout.dockToggle)
                XCTAssertEqual(layout.mode, .sidePanel)
                layout.select(.sidePanel)
                XCTAssertEqual(layout.dockToggle, source)
                layout.select(layout.afterClose)
                XCTAssertEqual(layout.mode, source)
            }
        }
    }

    func testEscapeFallbackOnlyForVisibleInactiveFullScreenOverlay() {
        var layout = OverlayPresentation()
        for mode in WindowMode.allCases {
            layout.select(mode)
            XCTAssertFalse(layout.needsEscapeShortcut(visible: false, active: false))
            XCTAssertFalse(layout.needsEscapeShortcut(visible: true, active: true))
            XCTAssertEqual(layout.needsEscapeShortcut(visible: true, active: false), mode == .overlay)
        }
    }

    func testHiddenHubOpensOnTheRequestedPage() {
        XCTAssertEqual(OverlayToggle.decide(requested: nil, shown: false, onScreen: false, focused: false, currentView: nil),
                       .show("home"))
        XCTAssertEqual(OverlayToggle.decide(requested: "clipboard", shown: false, onScreen: false, focused: false,
                                            currentView: "home"), .show("clipboard"))
    }

    func testShortcutHidesOnlyWhenOnScreenAndFocused() {
        XCTAssertEqual(OverlayToggle.decide(requested: nil, shown: true, onScreen: true, focused: true, currentView: "home"),
                       .hide)
        // The window behind another app, or the docked side panel while you type elsewhere: bring it to you.
        XCTAssertEqual(OverlayToggle.decide(requested: nil, shown: true, onScreen: false, focused: false, currentView: "home"),
                       .focus)
        XCTAssertEqual(OverlayToggle.decide(requested: nil, shown: true, onScreen: true, focused: false, currentView: "home"),
                       .focus)
        XCTAssertEqual(OverlayToggle.decide(requested: "home", shown: true, onScreen: true, focused: true,
                                            currentView: "home"), .hide)
    }

    func testAnotherPageSwitchesInsteadOfHiding() {
        XCTAssertEqual(OverlayToggle.decide(requested: "context", shown: true, onScreen: true, focused: true,
                                            currentView: "home"), .show("context"))
        XCTAssertEqual(OverlayToggle.decide(requested: "files", shown: true, onScreen: false, focused: false,
                                            currentView: nil), .show("files"))
        XCTAssertEqual(OverlayToggle.decide(requested: "files", shown: true, onScreen: true, focused: true,
                                            currentView: "files"), .hide)
    }

    func testDoubleTapCommandClosesAFocusedHubOnAnyPage() {
        // Opened with the Capy shortcut on Home: the first double-tap closes it instead of switching pages.
        XCTAssertEqual(OverlayToggle.decideWindowContext(shown: true, onScreen: true, focused: true, currentView: "home"),
                       .hide)
        XCTAssertEqual(OverlayToggle.decideWindowContext(shown: true, onScreen: true, focused: true, currentView: nil),
                       .hide)
        XCTAssertEqual(OverlayToggle.decideWindowContext(shown: true, onScreen: true, focused: true,
                                                         currentView: "context"), .hide)
        XCTAssertEqual(OverlayToggle.decideWindowContext(shown: false, onScreen: false, focused: false, currentView: nil),
                       .show("context"))
        // Up but behind another app: open the context page for the window in front, as before.
        XCTAssertEqual(OverlayToggle.decideWindowContext(shown: true, onScreen: true, focused: false,
                                                         currentView: "home"), .show("context"))
        XCTAssertEqual(OverlayToggle.decideWindowContext(shown: true, onScreen: false, focused: false,
                                                         currentView: "context"), .focus)
    }

    func testActiveOverlayShortcutClosesAFocusedHub() {
        XCTAssertTrue(OverlayToggle.shortcutOpensCompanion(companionEnabled: true, hubOnScreenAndFocused: false))
        XCTAssertFalse(OverlayToggle.shortcutOpensCompanion(companionEnabled: true, hubOnScreenAndFocused: true))
        XCTAssertFalse(OverlayToggle.shortcutOpensCompanion(companionEnabled: false, hubOnScreenAndFocused: false))
    }

    func testPendingShowExpiresSoonerAfterTheNotReadyAlert() {
        XCTAssertTrue(OverlayToggle.pendingShowIsFresh(age: 20, explained: false))
        XCTAssertFalse(OverlayToggle.pendingShowIsFresh(age: 31, explained: false))
        XCTAssertTrue(OverlayToggle.pendingShowIsFresh(age: 2, explained: true))
        XCTAssertFalse(OverlayToggle.pendingShowIsFresh(age: 6, explained: true))
        XCTAssertFalse(OverlayToggle.pendingShowIsFresh(age: -1, explained: false))
    }
}

final class WindowFrameTests: XCTestCase {
    private let laptop = CGRect(x: 0, y: 0, width: 1512, height: 944)
    private let external = CGRect(x: 1512, y: 0, width: 2560, height: 1415)

    func testSavedFrameStaysOnItsOwnDisplay() {
        let saved = CGRect(x: 2000, y: 300, width: 1200, height: 800)
        let frame = OverlayLayout.windowFrame(saved: saved, visibleFrames: [laptop, external], pointerVisibleFrame: laptop)
        XCTAssertEqual(frame, saved)
    }

    func testSavedFrameIsKeptInsideTheDisplayHoldingMostOfIt() {
        let saved = CGRect(x: 3500, y: 300, width: 1200, height: 800)  // hangs off the external display's right edge
        let frame = OverlayLayout.windowFrame(saved: saved, visibleFrames: [laptop, external], pointerVisibleFrame: laptop)
        XCTAssertEqual(frame, CGRect(x: external.maxX - 1200, y: 300, width: 1200, height: 800))
    }

    func testFrameFromADisplayThatIsGoneOpensOnThePointersDisplay() {
        let saved = CGRect(x: 2000, y: 300, width: 1200, height: 800)
        let frame = OverlayLayout.windowFrame(saved: saved, visibleFrames: [laptop], pointerVisibleFrame: laptop)
        XCTAssertEqual(frame.size, CGSize(width: 1200, height: 800))
        XCTAssertTrue(laptop.contains(frame))
    }

    func testNoSavedFrameOpensCenteredOnThePointersDisplay() {
        let frame = OverlayLayout.windowFrame(saved: nil, visibleFrames: [laptop, external], pointerVisibleFrame: external)
        XCTAssertTrue(external.contains(frame))
        XCTAssertEqual(frame.midX, external.midX, accuracy: 0.5)
    }
}
