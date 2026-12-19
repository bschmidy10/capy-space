import XCTest
@testable import CapyCore

final class MenuBarStatusTests: XCTestCase {
    func testStatusLineIsPlainLanguage() {
        XCTAssertEqual(MenuBarService.ready.statusLine(shortcut: "⌥Space"), "Capy Space is ready (⌥Space)")
        XCTAssertEqual(MenuBarService.external.statusLine(shortcut: nil), "Capy Space is ready")
        let all: [MenuBarService] = [.ready, .starting, .waitingForKeychain, .migratingIndexes, .stopped, .crashed,
                                     .portInUse, .notInstalled, .external]
        for service in all {
            let line = service.statusLine(shortcut: "⌥Space")
            // Diagnostics (paths, scripts) stay under Help › Troubleshooting.
            XCTAssertFalse(line.contains("/") || line.contains(".log") || line.contains(".sh"), line)
        }
        XCTAssertTrue(MenuBarService.crashed.canRestart)
        XCTAssertFalse(MenuBarService.external.canRestart)
        XCTAssertEqual(MenuBarService.crashed.iconState, .down)
        XCTAssertEqual(MenuBarService.migratingIndexes.iconState, .starting)
        XCTAssertEqual(MenuBarService.external.iconState, .up)
    }

    func testBannerOnlyWhenSomethingIsWrong() {
        XCTAssertNil(MenuBarBanner.current(service: .ready, historyPaused: false, needsPermission: false))
        XCTAssertNil(MenuBarBanner.current(service: .ready, historyPaused: nil, needsPermission: false))
        let paused = MenuBarBanner.current(service: .ready, historyPaused: true, needsPermission: false)
        XCTAssertEqual(paused?.fix, .resumeHistory)
        XCTAssertEqual(paused?.tone, .info)
        let permission = MenuBarBanner.current(service: .ready, historyPaused: true, needsPermission: true)
        XCTAssertEqual(permission?.fix, .openRecordingSettings)
        XCTAssertEqual(permission?.fix.title, "Open Settings…")
        let taken = MenuBarBanner.current(service: .ready, historyPaused: false, needsPermission: false, shortcutTaken: "⌥Space")
        XCTAssertEqual(taken?.title, "⌥Space is taken by another app")
    }

    func testTheServiceComesFirst() {
        let down = MenuBarBanner.current(service: .crashed, historyPaused: true, needsPermission: true)
        XCTAssertEqual(down?.fix, .restartService)
        XCTAssertEqual(down?.fix.title, "Restart")
        let starting = MenuBarBanner.current(service: .starting, historyPaused: true, needsPermission: true)
        XCTAssertEqual(starting?.title, "Starting Capy Space…")
        XCTAssertEqual(starting?.fix, MenuBarBanner.Fix.none)
        XCTAssertNil(starting?.fix.title)
        XCTAssertEqual(MenuBarBanner.current(service: .notInstalled, historyPaused: nil, needsPermission: false)?.fix,
                       .openReleases)
    }

    func testWindowModeIsOneChoice() {
        XCTAssertEqual(WindowMode.current(workspace: false, sidePanel: false), .overlay)
        XCTAssertEqual(WindowMode.current(workspace: true, sidePanel: false), .window)
        XCTAssertEqual(WindowMode.current(workspace: false, sidePanel: true), .sidePanel)
        XCTAssertEqual(WindowMode.allCases.map(\.title), ["Full-screen overlay", "Window", "Side panel"])
    }
}
