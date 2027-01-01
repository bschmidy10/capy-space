#if canImport(Vision)
import CoreGraphics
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
        let area = rect.integral.intersection(CGRect(x: 0, y: 0, width: image.width, height: image.height))
        guard area.width >= 4, area.height >= 4, let cell = image.cropping(to: area), let ink = inkBox(in: cell) else { return nil }
        let box = ink.offsetBy(dx: area.minX, dy: area.minY)
        // Only the digits, with a little room, so the copies stand as close as words do.
        let pad = max(2, ink.height * 0.3)
        let tight = ink.insetBy(dx: -pad, dy: -pad).integral.intersection(CGRect(x: 0, y: 0, width: cell.width, height: cell.height))
        guard let glyphs = cell.cropping(to: tight), let strip = repeated(glyphs, copies: copies) else { return nil }
        let words = read(strip, correcting: false).flatMap(\.words).map(\.text)
        guard words.count == copies, let first = words.first, ScreenText.isNumber(first), words.allSatisfy({ $0 == first }) else { return nil }
        return ScreenWord(text: first, box: box)
    }

    private static let copies = 3

    /// The same picture several times in a row, its text about 40 pixels high.
    private static func repeated(_ image: CGImage, copies: Int) -> CGImage? {
        let scale = max(1, 64 / CGFloat(image.height))
        let width = CGFloat(image.width) * scale, height = CGFloat(image.height) * scale, margin: CGFloat = 32
        let size = CGSize(width: width * CGFloat(copies) + margin * 2, height: height + margin * 2)
        guard let context = CGContext(data: nil, width: Int(size.width), height: Int(size.height), bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue),
              let corner = image.cropping(to: CGRect(x: 0, y: 0, width: 1, height: 1)) else { return nil }
        context.draw(corner, in: CGRect(origin: .zero, size: size))  // the cell's own background
        context.interpolationQuality = .high
        for copy in 0..<copies {
            context.draw(image, in: CGRect(x: margin + width * CGFloat(copy), y: margin, width: width, height: height))
        }
        return context.makeImage()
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
    static func read(_ image: CGImage, correcting: Bool = true) -> [ScreenLine] {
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
