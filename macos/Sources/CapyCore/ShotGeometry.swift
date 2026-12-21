import CoreGraphics
import Foundation

/// Capy Screenshot's platform-neutral rules on the Mac, the same as app/shots.py on Windows: the marks a shot
/// carries, how a measurement reads, the quick ruler that finds the edges around a point, and the conversion from
/// ScreenCaptureKit's window frames to a screen's own coordinates.
public enum ShotTool: String, CaseIterable, Sendable {
    case arrow, rect, highlight, blur, text, step, measure, pick, pen, spot, crop, erase, lens, curve

    public var title: String {
        switch self {
        case .arrow: "Arrow"
        case .rect: "Box"
        case .highlight: "Highlight"
        case .blur: "Blur"
        case .text: "Text"
        case .step: "Step"
        case .measure: "Measure"
        case .pick: "Color"
        case .pen: "Freehand"
        case .spot: "Spotlight"
        case .crop: "Crop"
        case .erase: "Remove object"
        case .lens: "Magnifier"
        case .curve: "Curved arrow"
        }
    }

    /// The key that picks the tool in the editor (the same letters as on Windows).
    public var key: String {
        switch self {
        case .arrow: "a"
        case .rect: "r"
        case .highlight: "h"
        case .blur: "b"
        case .text: "t"
        case .step: "n"
        case .measure: "m"
        case .pick: "i"
        case .pen: "f"
        case .spot: "o"
        case .crop: "c"
        case .erase: "e"
        case .lens: "l"
        case .curve: "v"
        }
    }

    public var symbol: String {
        switch self {
        case .arrow: "arrow.up.right"
        case .rect: "rectangle"
        case .highlight: "highlighter"
        case .blur: "aqi.medium"
        case .text: "textformat"
        case .step: "1.circle"
        case .measure: "ruler"
        case .pick: "eyedropper"
        case .pen: "pencil"
        case .spot: "circle.lefthalf.filled"
        case .crop: "crop"
        case .erase: "eraser"
        case .lens: "plus.magnifyingglass"
        case .curve: "arrow.turn.up.right"
        }
    }
}

/// One mark on a shot, in image pixels (origin top left). `color` is "#RRGGBB".
public struct ShotMark: Equatable, Sendable {
    public enum Kind: String, Sendable { case arrow, rect, highlight, blur, text, step, measure, pen, spot, mask, lens, curve }
    public var kind: Kind
    public var start: CGPoint
    public var end: CGPoint
    public var color: String
    public var text: String
    public var path: [CGPoint] = []
    public var number: Int

    public init(kind: Kind, start: CGPoint, end: CGPoint? = nil, color: String = "#FF3B30", text: String = "", number: Int = 0) {
        self.kind = kind
        self.start = start
        self.end = end ?? start
        self.color = color
        self.text = text
        self.number = number
    }

    /// The box from `start` to `end`, whichever way it was dragged.
    public var box: CGRect {
        CGRect(x: min(start.x, end.x), y: min(start.y, end.y), width: abs(end.x - start.x), height: abs(end.y - start.y))
    }
}

public enum ShotGeometry {
    public static func safeSize(_ size: CGSize) -> Bool {
        size.width >= 1 && size.height >= 1 && size.width <= 32000 && size.height <= 32000 &&
            size.width.rounded(.up) * size.height.rounded(.up) <= 60_000_000
    }

    public static func uploadURL(_ raw: String) -> URL? {
        guard let parts = URLComponents(string: raw), parts.scheme == "https", parts.user == nil,
              parts.password == nil, parts.port == nil, parts.fragment == nil,
              let host = parts.host, host.hasSuffix(".amazonaws.com"),
              host.split(separator: ".").contains("s3"), parts.path.count > 1,
              parts.queryItems?.contains(where: { $0.name == "X-Amz-Signature" && $0.value?.isEmpty == false }) == true
        else { return nil }
        return parts.url
    }

    public static let colors = ["#FF3B30", "#FF9F0A", "#FFD60A", "#34C759", "#0A84FF", "#BF5AF2", "#1C1C1E", "#FFFFFF"]

    /// "240 × 18 px" for a box, "312 px" along a straight line, in points when `scale` is the display's backing
    /// scale, so a measurement on a Retina shot matches what designers see. The same rule as shots.measure_label.
    public static func measureLabel(from start: CGPoint, to end: CGPoint, scale: CGFloat = 1) -> String {
        let dx = abs(end.x - start.x) / scale, dy = abs(end.y - start.y) / scale
        if dx < 1 || dy < 1 { return "\(Int(max(dx, dy).rounded())) px" }
        return "\(Int(dx.rounded())) × \(Int(dy.rounded())) px"
    }

    /// The quick ruler: along a row (or column) of gray values, how far the color at `index` runs before an edge.
    /// Returns the first and last index of the run. The same rule as shots.edge_span.
    public static func span(_ line: [UInt8], at index: Int, tolerance: Int = 24) -> ClosedRange<Int> {
        guard !line.isEmpty else { return 0...0 }
        let at = min(max(index, 0), line.count - 1)
        let base = Int(line[at])
        var first = at, last = at
        while first > 0, abs(Int(line[first - 1]) - base) <= tolerance { first -= 1 }
        while last < line.count - 1, abs(Int(line[last + 1]) - base) <= tolerance { last += 1 }
        return first...last
    }

    /// A ScreenCaptureKit window frame (global, origin at the top left of the main display) in the coordinates of
    /// one screen's frozen image view (origin at that screen's top left). `screen` is the NSScreen frame (origin
    /// bottom left) and `mainHeight` the main display's height.
    public static func viewRect(window: CGRect, screen: CGRect, mainHeight: CGFloat) -> CGRect {
        CGRect(x: window.minX - screen.minX, y: window.minY - (mainHeight - screen.maxY),
               width: window.width, height: window.height)
    }

    /// The point in a screen's view as a global CoreGraphics point (for CGWarpMouseCursorPosition and events).
    public static func globalPoint(_ point: CGPoint, screen: CGRect, mainHeight: CGFloat) -> CGPoint {
        CGPoint(x: screen.minX + point.x, y: mainHeight - screen.maxY + point.y)
    }

    /// "#RRGGBB" from 0–255 components.
    public static func hex(red: Int, green: Int, blue: Int) -> String {
        String(format: "#%02X%02X%02X", min(max(red, 0), 255), min(max(green, 0), 255), min(max(blue, 0), 255))
    }

    /// (r, g, b) in 0…1 from "#RRGGBB"; red for anything else.
    public static func components(_ hex: String) -> (CGFloat, CGFloat, CGFloat) {
        let value = hex.hasPrefix("#") ? String(hex.dropFirst()) : hex
        guard value.count == 6, let number = UInt32(value, radix: 16) else { return (1, 59 / 255, 48 / 255) }
        return (CGFloat((number >> 16) & 255) / 255, CGFloat((number >> 8) & 255) / 255, CGFloat(number & 255) / 255)
    }

    /// The next step number: one more than the highest on the shot, so undoing a step reuses its number.
    public static func nextStep(_ marks: [ShotMark]) -> Int {
        (marks.filter { $0.kind == .step }.map(\.number).max() ?? 0) + 1
    }

    /// A file name like "Capy 2026-12-18 at 19.30.12.png" (shots.file_name).
    public static func fileName(date: Date = Date(), scrolling: Bool = false) -> String {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.dateFormat = "yyyy-MM-dd 'at' HH.mm.ss"
        return "Capy \(scrolling ? "Scroll " : "")\(format.string(from: date)).png"
    }
}

public extension ShotMark {
    func transformed(_ map: (CGPoint) -> CGPoint) -> ShotMark {
        var result = self
        result.start = map(start)
        result.end = map(end)
        result.path = path.map(map)
        return result
    }

    func rotated(in size: CGSize, clockwise: Bool) -> ShotMark {
        transformed { p in clockwise ? CGPoint(x: size.height - p.y, y: p.x)
                                     : CGPoint(x: p.y, y: size.width - p.x) }
    }

    var curveControl: CGPoint {
        CGPoint(x: (start.x + end.x) / 2 - (end.y - start.y) * 0.32,
                y: (start.y + end.y) / 2 + (end.x - start.x) * 0.32)
    }

    func contains(_ point: CGPoint, scale: CGFloat) -> Bool {
        let hit = 9 * scale
        func near(_ p: CGPoint) -> Bool { hypot(p.x - point.x, p.y - point.y) <= hit }
        switch kind {
        case .text: return CGRect(origin: start, size: CGSize(width: CGFloat(max(1, text.count)) * 14 * scale,
                                                             height: 26 * scale)).contains(point)
        case .step: return hypot(start.x - point.x, start.y - point.y) < 16 * scale
        case .pen: return near(start) || path.contains(where: near)
        case .curve, .arrow:
            let middle = kind == .curve ? curveControl : CGPoint(x: box.midX, y: box.midY)
            let pieces = min(500, max(10, Int(hypot(end.x - start.x, end.y - start.y) / hit) * 2))
            for i in 0...pieces {
                let t = CGFloat(i) / CGFloat(pieces), u = 1 - t
                let a = u * u, b = 2 * u * t, c = t * t
                let x = a * start.x + b * middle.x + c * end.x
                let y = a * start.y + b * middle.y + c * end.y
                if near(CGPoint(x: x, y: y)) { return true }
            }
            return false
        default: return box.insetBy(dx: -hit, dy: -hit).contains(point)
        }
    }
}

public extension ShotGeometry {
    static func snapped(_ p: CGPoint, to marks: [ShotMark], tolerance: CGFloat) -> CGPoint {
        var result = p, dx = tolerance, dy = tolerance
        for mark in marks {
            let r = mark.box
            for x in [r.minX, r.midX, r.maxX] where abs(p.x - x) < dx {
                result.x = x
                dx = abs(p.x - x)
            }
            for y in [r.minY, r.midY, r.maxY] where abs(p.y - y) < dy {
                result.y = y
                dy = abs(p.y - y)
            }
        }
        return result
    }

    static func contrast(_ first: String, _ second: String) -> Double {
        func channel(_ x: CGFloat) -> Double {
            let c = Double(x)
            return c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4)
        }
        func brightness(_ hex: String) -> Double {
            let (r, g, b) = components(hex)
            return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
        }
        let a = brightness(first), b = brightness(second)
        return (max(a, b) + 0.05) / (min(a, b) + 0.05)
    }

    static func exportName(template: String, width: Int, height: Int, now: Date = Date()) -> String {
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "yyyy-MM-dd"
        let day = fmt.string(from: now)
        fmt.dateFormat = "HH.mm.ss"
        var name = template.replacingOccurrences(of: "{date}", with: day)
            .replacingOccurrences(of: "{time}", with: fmt.string(from: now))
            .replacingOccurrences(of: "{width}", with: String(width))
            .replacingOccurrences(of: "{height}", with: String(height))
            .components(separatedBy: CharacterSet(charactersIn: "/:\\").union(.controlCharacters)).joined(separator: "-")
            .trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: ".")))
        if name.lowercased().hasSuffix(".png") { name.removeLast(4) }
        while name.utf8.count > 220 { name.removeLast() }
        return name.isEmpty ? fileName(date: now) : name + ".png"
    }
}
