#if canImport(Vision)
import AppKit
import XCTest
@testable import CapyCore

/// Real pictures of tables, read with this Mac's own text recognition.
final class ScreenReaderTests: XCTestCase {
    private func picture(_ rows: [[String]], scale: CGFloat, dark: Bool = false, ruled: Bool = false) throws -> CGImage {
        let x: [CGFloat] = [20, 190, 290], size = CGSize(width: 400, height: CGFloat(rows.count) * 30 + 20)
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
                (text as NSString).draw(at: NSPoint(x: x[column], y: y), withAttributes: [.font: NSFont.systemFont(ofSize: 14), .foregroundColor: ink])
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
            print("SCREENREADER scale \(scale) dark \(dark) ruled \(ruled) first:", ScreenText.table(ScreenReader.read(image)) ?? [])
            XCTAssertEqual(ScreenText.table(ScreenReader.lines(image)), rows, "scale \(scale), dark \(dark), ruled \(ruled)")
        }
    }

    func testOneCellReadClosely() throws {
        for digit in 0...9 {
            let image = try picture([["Rakes", "\(digit)", "$20"]], scale: 2)
            XCTAssertEqual(ScreenReader.number(in: image, at: CGRect(x: 360, y: 10, width: 100, height: 60))?.text, "\(digit)")
        }
        XCTAssertNil(ScreenReader.number(in: try picture([["Rakes", "", "$20"]], scale: 2), at: CGRect(x: 360, y: 10, width: 100, height: 60)))
    }
}
#endif
