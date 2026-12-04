// swift-tools-version:5.9
// Capy Space for macOS: a menu-bar app that hosts the web UI (app/web) in a WKWebView.
// Build the .app with ./build-app.sh; run the logic tests with `swift test`.
import PackageDescription

let package = Package(
    name: "CapySpace",
    platforms: [.macOS(.v13)],
    targets: [
        // Platform-neutral rules (origin checks, config, capy: links, hotkey parsing): Foundation only, unit-tested.
        .target(name: "CapyCore"),
        // The menu-bar app itself: AppKit, WebKit and Carbon (for the global hotkey).
        .executableTarget(
            name: "CapySpace",
            dependencies: ["CapyCore"],
            linkerSettings: [.linkedFramework("Carbon"), .linkedFramework("WebKit")]
        ),
        .testTarget(name: "CapyCoreTests", dependencies: ["CapyCore"]),
    ]
)
