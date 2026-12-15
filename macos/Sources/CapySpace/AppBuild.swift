import Foundation

struct AppBuild: Encodable, Sendable {
    let version: String
    let build: String

    static let installed = AppBuild(
        version: Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "",
        build: Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? ""
    )

    var label: String {
        [version.isEmpty ? nil : "Version \(version)", build.isEmpty ? nil : "Build \(build)"]
            .compactMap { $0 }.joined(separator: " · ")
    }
}
