#if canImport(Vision)
import AppKit
import XCTest
@testable import CapyCore

/// Real pictures of tables, read with this Mac's own text recognition.
final class ScreenReaderTests: XCTestCase {
    private func picture(_ rows: [[String]], scale: CGFloat, dark: Bool = false, ruled: Bool = false,
                         x: [CGFloat] = [20, 190, 290], font: CGFloat = 14) throws -> CGImage {
        let size = CGSize(width: (x.last ?? 0) + 110, height: CGFloat(rows.count) * 30 + 20)
        let context = try XCTUnwrap(CGContext(data: nil, width: Int(size.width * scale), height: Int(size.height * scale), bitsPerComponent: 8,
                                              bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.scaleBy(x: scale, y: scale)
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSGraphicsContext.current = NSGraphicsContext(cgContext: context, flipped: false)
        (dark ? NSColor.black : .white).setFill()
        NSRect(origin: .zero, size: size).fill()
        let ink: NSColor = dark ? .white : .black
        for (index, row) in rows.enumerated() {
            let y = size.height - 35 - CGFloat(index) * 30
            for (column, text) in row.enumerated() {
                (text as NSString).draw(at: NSPoint(x: x[column], y: y), withAttributes: [.font: NSFont.systemFont(ofSize: font), .foregroundColor: ink])
            }
            if ruled {
                NSColor.gray.setFill()
                NSRect(x: 10, y: y - 6, width: 380, height: 1).fill()
                for edge: CGFloat in [10, 175, 270, 389] { NSRect(x: edge, y: y - 6, width: 1, height: 30).fill() }
            }
        }
        return try XCTUnwrap(context.makeImage())
    }

    func testLoneDigitsInATable() throws {
        let rows = [["Item", "Count", "Price"], ["Rakes", "3", "$20"], ["Shovels", "12", "$35"], ["Gloves", "7", "$9"], ["Buckets", "1", "$14"]]
        for (scale, dark, ruled) in [(CGFloat(2), false, false), (2, true, false), (2, false, true), (1, false, false)] {
            let image = try picture(rows, scale: scale, dark: dark, ruled: ruled)
            XCTAssertEqual(ScreenText.table(ScreenReader.lines(image)), rows, "scale \(scale), dark \(dark), ruled \(ruled)")
        }
    }

    /// Far apart like this, the first reading misses lone digits.
    func testLoneDigitsInAWideTable() throws {
        let rows = [["Item", "Count", "Price"], ["Rakes", "3", "$20"], ["Shovels", "12", "$35"], ["Gloves", "7", "$9"], ["Buckets", "1", "$14"]]
        for size: CGFloat in [10, 12] {
            let image = try picture(rows, scale: 2, x: [20, 500, 900], font: size)
            XCTAssertEqual(ScreenText.table(ScreenReader.lines(image)), rows, "size \(size)")
        }
    }

    func testZZDiagnostics() throws {
        for (copies, spacing, anchor) in [(5, CGFloat(0.3), ""), (3, 0.3, ""), (4, 0.3, ""), (5, 0.15, ""), (1, 0.3, "No."), (1, 0.3, "Total"), (1, 0.3, "Count:"),
                                          (3, 0.3, "Total"), (3, 0.3, "Count:"), (2, 0.3, "Total"), (1, 0.3, "$"), (1, 0.3, "1,2")] {
            var wrong: [String] = []
            for (scale, size) in [(CGFloat(1), CGFloat(11)), (1, 12), (1, 14), (2, 10), (2, 12), (2, 13), (2, 14), (2, 18)] {
                for digit in ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "12"] {
                    let image = try picture([["Rakes", digit, "$20"]], scale: scale, font: size)
                    let out = ScreenReader.trial(image, at: CGRect(x: 180 * scale, y: 5 * scale, width: 50 * scale, height: 30 * scale),
                                                 copies: copies, spacing: spacing, anchor: anchor)
                    if out.filter({ !$0.isWhitespace }) != anchor + String(repeating: digit, count: copies) {
                        wrong.append("\(scale)x\(size) \(digit)=\(out)")
                    }
                }
            }
            print("DIAG copies \(copies) spacing \(spacing) anchor '\(anchor)': \(wrong.count) wrong", wrong)
        }
    }

    func testOneCellReadClosely() throws {
        for (scale, size) in [(CGFloat(1), CGFloat(12)), (1, 14), (2, 10), (2, 12), (2, 14), (2, 18)] {
            for digit in ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "12"] {
                let image = try picture([["Rakes", digit, "$20"]], scale: scale, dark: digit == "3", font: size)
                let read = ScreenReader.number(in: image, at: CGRect(x: 180 * scale, y: 5 * scale, width: 50 * scale, height: 30 * scale))?.text
                if size == 14 { XCTAssertEqual(read, digit, "scale \(scale)") }
                XCTAssertTrue(read == nil || read == digit, "\(digit) read as \(read ?? "") at scale \(scale), size \(size)")
                if read != digit { print("CLOSEUP missed \(digit) at scale \(scale), size \(size)") }
            }
        }
        XCTAssertNil(ScreenReader.number(in: try picture([["Rakes", "", "$20"]], scale: 2), at: CGRect(x: 360, y: 10, width: 100, height: 60)))
    }
}
#endif
