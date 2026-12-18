import CoreGraphics
import Foundation

/// Saved window layouts: where each app's windows sat for one set of displays. Plugging the same displays back in
/// puts the windows back (when `window_layouts_autorestore` is on), so a laptop that moves between a desk and a bag
/// doesn't need rearranging every time. Kept in data/window-layouts.json.

/// One connected display, identified by something stable across reboots (its UUID on the Mac).
public struct LayoutDisplay: Codable, Equatable, Sendable {
    public var id: String
    public var name: String
    /// The display's usable area in Accessibility coordinates.
    public var visible: CGRect

    public init(id: String, name: String, visible: CGRect) {
        self.id = id
        self.name = name
        self.visible = visible
    }
}

/// One window as saved: which app, which window (by title, when it has one), which display, and where on it.
public struct SavedWindow: Codable, Equatable, Sendable {
    public var app: String  // bundle id
    public var appName: String
    public var title: String
    public var display: String
    /// The frame as fractions of the display's usable area, so it survives a resolution change.
    public var frame: CGRect

    public init(app: String, appName: String, title: String, display: String, frame: CGRect) {
        self.app = app
        self.appName = appName
        self.title = title
        self.display = display
        self.frame = frame
    }
}

/// A window that is open now.
public struct LiveWindow: Equatable, Sendable {
    public var app: String
    public var appName: String
    public var title: String
    public var frame: CGRect  // Accessibility coordinates

    public init(app: String, appName: String, title: String, frame: CGRect) {
        self.app = app
        self.appName = appName
        self.title = title
        self.frame = frame
    }
}

public struct WindowLayout: Codable, Equatable, Identifiable, Sendable {
    public var id: String
    public var name: String
    /// Sorted display ids: the setup this layout belongs to.
    public var displays: [String]
    public var windows: [SavedWindow]
    public var saved: Date

    public init(id: String = UUID().uuidString, name: String, displays: [String], windows: [SavedWindow], saved: Date = Date()) {
        self.id = id
        self.name = name
        self.displays = displays
        self.windows = windows
        self.saved = saved
    }

    public var summary: String {
        let apps = Set(windows.map(\.appName)).count
        return "\(windows.count) window\(windows.count == 1 ? "" : "s") in \(apps) app\(apps == 1 ? "" : "s"), "
            + "\(displays.count) display\(displays.count == 1 ? "" : "s")"
    }
}

public struct WindowLayoutStore: Codable, Equatable, Sendable {
    public static let limit = 20
    public var layouts: [WindowLayout] = []

    public init(layouts: [WindowLayout] = []) { self.layouts = layouts }

    public static func signature(_ displays: [LayoutDisplay]) -> [String] { displays.map(\.id).sorted() }

    /// The newest layout saved for exactly these displays.
    public func layout(for displays: [LayoutDisplay]) -> WindowLayout? {
        let key = Self.signature(displays)
        return layouts.filter { $0.displays == key }.max { $0.saved < $1.saved }
    }

    /// Records the open windows for the current displays. A layout for the same displays is replaced, so each setup
    /// has one; the store keeps the newest `limit`.
    @discardableResult
    public mutating func save(windows: [LiveWindow], displays: [LayoutDisplay], name: String? = nil, at date: Date = Date()) -> WindowLayout {
        let saved = windows.compactMap { window -> SavedWindow? in
            guard let display = Self.display(for: window.frame, among: displays) else { return nil }
            return SavedWindow(app: window.app, appName: window.appName, title: window.title, display: display.id,
                               frame: WindowGeometry.relative(window.frame, in: display.visible))
        }
        let key = Self.signature(displays)
        let label = name ?? (displays.count == 1 ? displays[0].name : displays.map(\.name).joined(separator: " + "))
        let layout = WindowLayout(id: layouts.first { $0.displays == key }?.id ?? UUID().uuidString,
                                  name: label, displays: key, windows: saved, saved: date)
        layouts.removeAll { $0.displays == key }
        layouts.append(layout)
        layouts = Array(layouts.sorted { $0.saved > $1.saved }.prefix(Self.limit))
        return layout
    }

    public mutating func remove(id: String) { layouts.removeAll { $0.id == id } }

    /// The display holding most of a window (the main one, first in the list, when it is off every display).
    public static func display(for frame: CGRect, among displays: [LayoutDisplay]) -> LayoutDisplay? {
        let best = displays.max { area($0.visible.intersection(frame)) < area($1.visible.intersection(frame)) }
        if let best, area(best.visible.intersection(frame)) > 0 { return best }
        return displays.first
    }

    private static func area(_ rect: CGRect) -> CGFloat { rect.isNull ? 0 : rect.width * rect.height }

    /// Where each open window goes to match `layout`: pairs of (index into `windows`, new frame). A window matches a
    /// saved one from the same app with the same title first, then the app's remaining windows in order. Windows the
    /// layout doesn't mention stay put, and saved windows whose app isn't open are skipped. A saved display that is
    /// gone maps to the first display.
    public static func plan(_ layout: WindowLayout, windows: [LiveWindow], displays: [LayoutDisplay]) -> [(Int, CGRect)] {
        guard let fallback = displays.first else { return [] }
        var unused = Set(windows.indices)
        var pairs: [(Int, SavedWindow)] = []
        var leftovers: [SavedWindow] = []
        for saved in layout.windows {
            if !saved.title.isEmpty, let index = windows.indices.first(where: {
                unused.contains($0) && windows[$0].app == saved.app && windows[$0].title == saved.title
            }) {
                unused.remove(index)
                pairs.append((index, saved))
            } else {
                leftovers.append(saved)
            }
        }
        for saved in leftovers {
            guard let index = windows.indices.first(where: { unused.contains($0) && windows[$0].app == saved.app }) else { continue }
            unused.remove(index)
            pairs.append((index, saved))
        }
        return pairs.compactMap { pair -> (Int, CGRect)? in
            let (index, saved) = pair
            let display = displays.first { $0.id == saved.display } ?? fallback
            let frame = WindowGeometry.absolute(saved.frame, in: display.visible)
            return WindowGeometry.nearlyEqual(frame, windows[index].frame) ? nil : (index, frame)
        }.sorted { $0.0 < $1.0 }
    }

    // MARK: File

    public static func load(from url: URL) -> WindowLayoutStore {
        guard let data = try? Data(contentsOf: url) else { return WindowLayoutStore() }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return (try? decoder.decode(WindowLayoutStore.self, from: data)) ?? WindowLayoutStore()
    }

    public func write(to url: URL) throws {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try encoder.encode(self).write(to: url, options: .atomic)
    }
}
