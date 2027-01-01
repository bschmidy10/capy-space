#if canImport(Vision)
import CoreGraphics
import CoreText
import Foundation
import Vision

/// Reads the text in a picture on this Mac with Vision.
public enum ScreenReader {
    /// Every line, with the numbers Vision missed in a table read from a closer look.
    public static func lines(_ image: CGImage) -> [ScreenLine] {
        var lines = read(image)
        for gap in ScreenText.gaps(lines).prefix(maxGaps) {
            if let word = number(in: image, at: gap) { lines = ScreenText.adding(word, to: lines) }
        }
        return lines
    }

    private static let maxGaps = 24

    /// The number in one cell. Vision often skips a lone digit, so the cell is enlarged and repeated side by side,
    /// which gives it a line to read, and only counts when every copy reads the same.
    static func number(in image: CGImage, at rect: CGRect) -> ScreenWord? {
        guard let look = closeUp(image, at: rect) else { return nil }
        // The copies may come back apart or run together: "3 3 3 3 3" or "33333".
        let text = look.text.filter { !$0.isWhitespace }
        let one = String(text.prefix(text.count / copies))
        guard ScreenText.isNumber(one), text == String(repeating: one, count: copies) else { return nil }
        return ScreenWord(text: one, box: look.box)
    }

    // Of 1, 3 or 5 copies at four distances, only these read every digit right. Further apart, a 6 can come back as 9.
    private static let copies = 5
    private static let spacing: CGFloat = 0.3

    /// What Vision reads in the cell's text enlarged and repeated, and where that text is.
    /// Nil for an empty cell.
    private static func closeUp(_ image: CGImage, at rect: CGRect) -> (text: String, box: CGRect)? {
        let area = rect.integral.intersection(CGRect(x: 0, y: 0, width: image.width, height: image.height))
        guard area.width >= 4, area.height >= 4, let cell = image.cropping(to: area), let ink = inkBox(in: cell) else { return nil }
        let tight = ink.insetBy(dx: -2, dy: -2).intersection(CGRect(x: 0, y: 0, width: cell.width, height: cell.height))
        guard let glyphs = cell.cropping(to: tight), let strip = repeated(glyphs) else { return nil }
        return (read(strip, correcting: false).map(\.text).joined(separator: " "), ink.offsetBy(dx: area.minX, dy: area.minY))
    }

    /// The same picture several times in a row, its text about 40 pixels high.
    private static func repeated(_ image: CGImage) -> CGImage? {
        let scale = max(1, 44 / CGFloat(image.height))
        let width = CGFloat(image.width) * scale, height = CGFloat(image.height) * scale, gap = height * spacing, margin: CGFloat = 40
        let size = CGSize(width: width * CGFloat(copies) + gap * CGFloat(copies - 1) + margin * 2, height: height + margin * 2)
        guard let context = CGContext(data: nil, width: Int(size.width), height: Int(size.height), bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue),
              let corner = image.cropping(to: CGRect(x: 0, y: 0, width: 1, height: 1)) else { return nil }
        context.draw(corner, in: CGRect(origin: .zero, size: size))  // the cell's own background
        context.interpolationQuality = .high
        for copy in 0..<copies {
            context.draw(image, in: CGRect(x: margin + (width + gap) * CGFloat(copy), y: margin, width: width, height: height))
        }
        return context.makeImage()
    }

    /// Temporary: what each way of enlarging a cell reads.
    static func trial(_ image: CGImage, at rect: CGRect, copies: Int, spacing: CGFloat, anchor: String) -> String {
        let area = rect.integral.intersection(CGRect(x: 0, y: 0, width: image.width, height: image.height))
        guard let cell = image.cropping(to: area), let ink = inkBox(in: cell) else { return "-" }
        let tight = ink.insetBy(dx: -2, dy: -2).intersection(CGRect(x: 0, y: 0, width: cell.width, height: cell.height))
        guard let glyphs = cell.cropping(to: tight) else { return "-" }
        let scale = max(1, 44 / CGFloat(glyphs.height))
        let width = CGFloat(glyphs.width) * scale, height = CGFloat(glyphs.height) * scale, gap = height * spacing, margin: CGFloat = 40
        let font = CTFontCreateUIFontForLanguage(.system, 54, nil) ?? CTFontCreateWithName("Helvetica" as CFString, 54, nil)
        let line = CTLineCreateWithAttributedString(NSAttributedString(string: anchor, attributes: [
            NSAttributedString.Key(kCTFontAttributeName as String): font]))
        let lead = anchor.isEmpty ? 0 : CGFloat(CTLineGetTypographicBounds(line, nil, nil, nil)) + 16
        let size = CGSize(width: lead + width * CGFloat(copies) + gap * CGFloat(copies - 1) + margin * 2, height: height + margin * 2)
        guard let context = CGContext(data: nil, width: Int(size.width), height: Int(size.height), bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue),
              let corner = glyphs.cropping(to: CGRect(x: 0, y: 0, width: 1, height: 1)) else { return "-" }
        context.draw(corner, in: CGRect(origin: .zero, size: size))
        context.textPosition = CGPoint(x: margin, y: margin + 2 * scale)
        if !anchor.isEmpty { CTLineDraw(line, context) }
        context.interpolationQuality = .high
        for copy in 0..<copies {
            context.draw(glyphs, in: CGRect(x: margin + lead + (width + gap) * CGFloat(copy), y: margin, width: width, height: height))
        }
        return context.makeImage().map { read($0, correcting: false).map(\.text).joined(separator: " ") } ?? "-"
    }

    /// The box around what stands out from the background, or nil for an empty cell.
    private static func inkBox(in image: CGImage) -> CGRect? {
        let width = image.width, height = image.height
        var pixels = [UInt8](repeating: 0, count: width * height)
        let drawn = pixels.withUnsafeMutableBytes { bytes -> Bool in
            guard let context = CGContext(data: bytes.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width,
                                          space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        guard drawn else { return nil }
        var counts = [Int](repeating: 0, count: 256)
        for pixel in pixels { counts[Int(pixel)] += 1 }
        let background = counts.indices.max { counts[$0] < counts[$1] } ?? 255
        var left = width, right = -1, top = height, bottom = -1
        for y in 0..<height {
            for x in 0..<width where abs(Int(pixels[y * width + x]) - background) > 60 {
                left = min(left, x); right = max(right, x); top = min(top, y); bottom = max(bottom, y)
            }
        }
        guard right - left >= 1, bottom - top >= 4 else { return nil }
        return CGRect(x: left, y: top, width: right - left + 1, height: bottom - top + 1)
    }

    /// Lines and words with boxes in image pixels, origin top left (Vision's are normalized, origin bottom left).
    private static func read(_ image: CGImage, correcting: Bool = true) -> [ScreenLine] {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = correcting
        request.automaticallyDetectsLanguage = true
        do {
            try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
        } catch {
            return []
        }
        let width = CGFloat(image.width), height = CGFloat(image.height)
        func pixels(_ box: CGRect) -> CGRect {
            CGRect(x: box.minX * width, y: (1 - box.maxY) * height, width: box.width * width, height: box.height * height)
        }
        let wordPattern = try? NSRegularExpression(pattern: #"\S+"#)
        return (request.results ?? []).compactMap { observation -> ScreenLine? in
            guard let candidate = observation.topCandidates(1).first else { return nil }
            let text = candidate.string
            let matches = wordPattern?.matches(in: text, range: NSRange(text.startIndex..., in: text)) ?? []
            var words: [ScreenWord] = matches.compactMap { match in
                guard let range = Range(match.range, in: text),
                      let box = try? candidate.boundingBox(for: range)?.boundingBox else { return nil }
                return ScreenWord(text: String(text[range]), box: pixels(box))
            }
            if words.isEmpty { words = [ScreenWord(text: text, box: pixels(observation.boundingBox))] }
            return ScreenLine(text: text, words: words)
        }
    }
}
#endif
