// swift-tools-version:5.9
// Capy Space for macOS: a menu-bar app that hosts the web UI (app/web) in a WKWebView.
// Build the .app with ./build-app.sh; run the logic tests with `swift test`.
import PackageDescription
import Foundation

let buildsUpdater = ProcessInfo.processInfo.environment["CAPY_NOTARIZE"] == "1"
let sparkle: Target = .binaryTarget(
    name: "Sparkle",
    url: "https://github.com/sparkle-project/Sparkle/releases/download/2.10.1/Sparkle-for-Swift-Package-Manager.zip",
    checksum: "4c2e48a3e50ebcc2c88a58a4c7264a1a99c3c31857ce754357afb9cdb323022a"
)

let package = Package(
    name: "CapySpace",
    platforms: [.macOS(.v14)],
    targets: [
        // Platform-neutral rules (origin checks, config, capy: links, hotkey parsing): Foundation only, unit-tested.
        .target(name: "CapyCore"),
        // The menu-bar app itself: AppKit, WebKit and Carbon (for the global hotkey).
        .executableTarget(
            name: "CapySpace",
            dependencies: buildsUpdater ? ["CapyCore", "Sparkle"] : ["CapyCore"],
            linkerSettings: [.linkedFramework("Carbon"), .linkedFramework("WebKit"), .linkedFramework("QuickLookUI")] + (
                buildsUpdater ? [.unsafeFlags(["-Xlinker", "-rpath", "-Xlinker", "@executable_path/../Frameworks"])] : []
            )
        ),
        // The desktop widget (WidgetKit extension). build-app.sh wraps it as PlugIns/CapyWidget.appex.
        .executableTarget(
            name: "CapyWidget",
            dependencies: ["CapyCore"],
            swiftSettings: [.unsafeFlags(["-application-extension"])],
            linkerSettings: [.linkedFramework("WidgetKit"), .linkedFramework("SwiftUI"),
                             .unsafeFlags(["-Xlinker", "-application_extension"])]
        ),
        .testTarget(name: "CapyCoreTests", dependencies: ["CapyCore"]),
    ] + (buildsUpdater ? [sparkle] : [])
)
