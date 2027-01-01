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

    /// The number in one cell. Vision often skips a lone digit and can take a 6 for a 9, so the cell is enlarged and
    /// set after a word, which gives it a line to read and shows which way is up.
    static func number(in image: CGImage, at rect: CGRect) -> ScreenWord? {
        let area = rect.integral.intersection(CGRect(x: 0, y: 0, width: image.width, height: image.height))
        guard area.width >= 4, area.height >= 4, let cell = image.cropping(to: area), let found = ink(in: cell) else { return nil }
        let tight = found.box.insetBy(dx: -2, dy: -2).intersection(CGRect(x: 0, y: 0, width: cell.width, height: cell.height))
        guard let digits = cell.cropping(to: tight), let line = labelled(digits, onDark: found.onDark) else { return nil }
        let text = read(line, correcting: false).map(\.text).joined().filter { !$0.isWhitespace }
        guard text.hasPrefix(label), ScreenText.isNumber(String(text.dropFirst(label.count))) else { return nil }
        return ScreenWord(text: String(text.dropFirst(label.count)), box: found.box.offsetBy(dx: area.minX, dy: area.minY))
    }

    // Of the words and repetitions tried, the one that read every digit right at every size.
    private static let label = "Count:"

    /// The label and the cell's digits on one line, the digits about 40 pixels high.
    private static func labelled(_ digits: CGImage, onDark: Bool) -> CGImage? {
        let scale = max(1, 44 / CGFloat(digits.height)), margin: CGFloat = 40
        let width = CGFloat(digits.width) * scale, height = CGFloat(digits.height) * scale
        // Capitals are about 0.7 of the font's size, and as high as the digits without the two pixels around them.
        let size = max(12, (height - 4 * scale) / 0.72)
        let font = CTFontCreateUIFontForLanguage(.system, size, nil) ?? CTFontCreateWithName("Helvetica" as CFString, size, nil)
        let word = CTLineCreateWithAttributedString(NSAttributedString(string: label, attributes: [
            NSAttributedString.Key(kCTFontAttributeName as String): font,
            NSAttributedString.Key(kCTForegroundColorAttributeName as String): CGColor(gray: onDark ? 1 : 0, alpha: 1),
        ]))
        let lead = margin + CGFloat(CTLineGetTypographicBounds(word, nil, nil, nil)) + size * 0.3
        let whole = CGSize(width: lead + width + margin, height: height + margin * 2)
        guard let context = CGContext(data: nil, width: Int(whole.width), height: Int(whole.height), bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue),
              let corner = digits.cropping(to: CGRect(x: 0, y: 0, width: 1, height: 1)) else { return nil }
        context.draw(corner, in: CGRect(origin: .zero, size: whole))  // the cell's own background
        context.textPosition = CGPoint(x: margin, y: margin + 2 * scale)
        CTLineDraw(word, context)
        context.interpolationQuality = .high
        context.draw(digits, in: CGRect(x: lead, y: margin, width: width, height: height))
        return context.makeImage()
    }

    /// The box around what stands out from the background, and whether that is dark. Nil for an empty cell.
    private static func ink(in image: CGImage) -> (box: CGRect, onDark: Bool)? {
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
        return (CGRect(x: left, y: top, width: right - left + 1, height: bottom - top + 1), background < 128)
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
