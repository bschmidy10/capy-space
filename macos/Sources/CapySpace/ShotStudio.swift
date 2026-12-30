import AppKit
import CapyCore
import ImageIO
import UniformTypeIdentifiers

/// All editing uses top-left pixel coordinates, independent of display scaling.
@MainActor
enum ShotStudio {
    static func size(_ image: CGImage) -> CGSize { CGSize(width: image.width, height: image.height) }

    static func compose(_ size: CGSize, paint: (CGRect) -> Void) -> CGImage? {
        guard ShotGeometry.safeSize(size),
              let c = CGContext(data: nil, width: Int(size.width), height: Int(size.height), bitsPerComponent: 8,
                                bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        c.translateBy(x: 0, y: size.height)
        c.scaleBy(x: 1, y: -1)
        c.interpolationQuality = .high
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSGraphicsContext.current = NSGraphicsContext(cgContext: c, flipped: true)
        paint(CGRect(origin: .zero, size: size))
        return c.makeImage()
    }

    static func draw(_ image: CGImage, _ box: CGRect, _ alpha: CGFloat = 1) {
        NSImage(cgImage: image, size: size(image)).draw(in: box, from: .zero, operation: .sourceOver,
                                                       fraction: alpha, respectFlipped: true, hints: nil)
    }

    /// Interpolate across opposite edges. Prefer the shorter gap, with no samples from inside the box.
    static func erase(_ image: CGImage, in box: CGRect) -> CGImage? {
        let full = size(image)
        let borders = [
            (CGRect(x: box.minX - 1, y: box.minY, width: 1, height: box.height), true, false),
            (CGRect(x: box.maxX, y: box.minY, width: 1, height: box.height), true, true),
            (CGRect(x: box.minX, y: box.minY - 1, width: box.width, height: 1), false, false),
            (CGRect(x: box.minX, y: box.maxY, width: box.width, height: 1), false, true)
        ]
        guard box != CGRect(origin: .zero, size: full) else { return nil }
        return compose(full) { frame in
            draw(image, frame)
            NSColor.white.setFill()
            box.fill()
            for horizontal in [box.width >= box.height, box.width < box.height] {
                var first = true
                for (region, direction, reverse) in borders where direction == horizontal && frame.contains(region) {
                    guard let edge = image.cropping(to: region) else { continue }
                    if first {
                        draw(edge, box)
                        first = false
                    } else if reverse {
                        let steps = Int(horizontal ? box.width : box.height)
                        for i in 0..<steps {
                            let strip = horizontal
                                ? CGRect(x: box.minX + CGFloat(i), y: box.minY, width: 1, height: box.height)
                                : CGRect(x: box.minX, y: box.minY + CGFloat(i), width: box.width, height: 1)
                            draw(edge, strip, CGFloat(i + 1) / CGFloat(steps + 1))
                        }
                    }
                }
            }
        }
    }

    static func framed(_ image: CGImage) -> CGImage? {
        let pad = max(12, min(150, CGFloat(min(image.width, image.height)) * 0.09)).rounded()
        return compose(CGSize(width: CGFloat(image.width) + 2 * pad, height: CGFloat(image.height) + 2 * pad)) { rect in
            NSGradient(starting: MarkRenderer.color("#586AF4"), ending: MarkRenderer.color("#95E4CA"))?.draw(in: rect, angle: 32)
            let inset = rect.insetBy(dx: pad, dy: pad)
            let path = NSBezierPath(roundedRect: inset, xRadius: pad / 3, yRadius: pad / 3)
            NSGraphicsContext.saveGraphicsState()
            let shadow = NSShadow()
            shadow.shadowBlurRadius = pad * 0.5
            shadow.shadowOffset = CGSize(width: 0, height: -pad * 0.14)
            shadow.shadowColor = NSColor.black.withAlphaComponent(0.4)
            shadow.set()
            NSColor.white.setFill()
            path.fill()
            NSGraphicsContext.restoreGraphicsState()
            path.addClip()
            draw(image, inset)
        }
    }

    static func combine(_ a: CGImage, _ b: CGImage, action: Int, opacity: CGFloat = 0.5) -> CGImage? {
        let x = action == 2 ? a.width : 0, y = action == 3 ? a.height : 0
        let both = CGSize(width: max(a.width, x + b.width), height: max(a.height, y + b.height))
        return compose(action == 4 ? size(a) : both) { frame in
            draw(a, CGRect(origin: .zero, size: size(a)))
            if action == 4 { draw(b, frame, opacity) }
            else { draw(b, CGRect(origin: CGPoint(x: x, y: y), size: size(b))) }
        }
    }

    static func gif(_ a: CGImage, _ b: CGImage) -> Data? {
        let data = NSMutableData()
        guard let second = compose(size(a), paint: { draw(b, $0) }),
              let dest = CGImageDestinationCreateWithData(data, UTType.gif.identifier as CFString, 2, nil) else { return nil }
        CGImageDestinationSetProperties(dest, [kCGImagePropertyGIFDictionary: [kCGImagePropertyGIFLoopCount: 0]] as CFDictionary)
        for frame in [a, second] {
            CGImageDestinationAddImage(dest, frame, [kCGImagePropertyGIFDictionary: [kCGImagePropertyGIFDelayTime: 1.2]] as CFDictionary)
        }
        return CGImageDestinationFinalize(dest) ? data as Data : nil
    }

    static func read(_ url: URL) -> CGImage? {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let w = props[kCGImagePropertyPixelWidth] as? Int, let h = props[kCGImagePropertyPixelHeight] as? Int,
              ShotGeometry.safeSize(CGSize(width: w, height: h)) else { return nil }
        return CGImageSourceCreateThumbnailAtIndex(source, 0, [
            kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: max(w, h)
        ] as CFDictionary)
    }
}

private final class NoShotRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

extension ShotEditorWindow {
    /// Whole-image actions, grouped by what they do. The tags are the actions in `editImage`.
    func editorMenu() -> NSPopUpButton {
        let button = NSPopUpButton(frame: .zero, pullsDown: true)
        button.addItem(withTitle: "Image")
        let groups: [[(Int, String)]] = [
            [(9, "Rotate clockwise"), (10, "Rotate counterclockwise"), (6, "Resize…"), (1, "Add gradient frame")],
            [(7, "Mask detected text"), (11, "Snap to marks")],
            [(2, "Add image to right…"), (3, "Add image below…"), (4, "Overlay image…"), (5, "Save before/after GIF…")],
            [(12, "Save As filename…"), (8, "Upload PNG to S3…")],
        ]
        for (index, group) in groups.enumerated() {
            if index > 0 { button.menu?.addItem(.separator()) }
            for (tag, title) in group {
                button.addItem(withTitle: title)
                button.lastItem?.tag = tag
                if tag == 11 { button.lastItem?.state = canvas.snapping ? .on : .off }
            }
        }
        button.target = self
        button.action = #selector(editImage(_:))
        return button
    }

    @objc private func editImage(_ button: NSPopUpButton) {
        let action = button.selectedTag()
        if action == 7 { canvas.maskText(); return }
        if action == 9 || action == 10 { canvas.rotate(clockwise: action == 9); return }
        if action == 11 {
            canvas.snapping.toggle()
            button.menu?.item(withTag: 11)?.state = canvas.snapping ? .on : .off
            return
        }
        if action == 12 {
            let template = UserDefaults.standard.string(forKey: "ShotExportName") ?? "Capy {date} at {time}"
            prompt("Save As filename", "Use {date}, {time}, {width} and {height}. Leave blank for the default.",
                   NSTextField(string: template), "Save") { [weak self] value in
                UserDefaults.standard.set(String(value.prefix(150)), forKey: "ShotExportName")
                self?.show(status: "Updated the suggested PNG filename.")
            }
            return
        }
        guard let shot = snapshot() else { return }
        switch action {
        case 1: canvas.replace(ShotStudio.framed(shot))
        case 2...5:
            let picker = NSOpenPanel()
            picker.allowedContentTypes = [.png, .jpeg, .tiff, .heic]
            picker.beginSheetModal(for: self) { [weak self] result in
                guard let self, result == .OK, let url = picker.url else { return }
                guard let image = ShotStudio.read(url) else { return self.show(status: "Cannot load that image. Try a smaller PNG.") }
                if action == 4 {
                    self.prompt("Overlay opacity", "Percentage from 1 to 100", NSTextField(string: "50"), "Overlay") { [weak self] value in
                        guard let percent = Int(value), (1...100).contains(percent) else {
                            self?.show(status: "Choose a percentage from 1 to 100.")
                            return
                        }
                        self?.canvas.replace(ShotStudio.combine(shot, image, action: 4, opacity: CGFloat(percent) / 100))
                    }
                } else if action == 5 { self.savePair(shot, image) }
                else { self.canvas.replace(ShotStudio.combine(shot, image, action: action)) }
            }
        case 6:
            let input = NSTextField(string: String(shot.width))
            prompt("Resize screenshot", "New width in pixels. The aspect ratio stays the same.", input, "Resize") { [weak self] value in
                guard let width = Int(value), (1...32000).contains(width) else { self?.show(status: "Enter a width from 1 to 32000."); return }
                let height = max(1, Int((Double(shot.height) * Double(width) / Double(shot.width)).rounded()))
                self?.canvas.replace(ShotStudio.compose(CGSize(width: width, height: height)) { ShotStudio.draw(shot, $0) })
            }
        case 8: uploadShot(shot)
        default: break
        }
    }

    private func prompt(_ title: String, _ info: String, _ field: NSTextField, _ action: String,
                        then: @escaping (String) -> Void) {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = info
        field.frame = NSRect(x: 0, y: 0, width: 340, height: 24)
        alert.accessoryView = field
        alert.addButton(withTitle: action)
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = field
        alert.beginSheetModal(for: self) { result in
            if result == .alertFirstButtonReturn { then(field.stringValue) }
            field.stringValue = ""
        }
    }

    private func savePair(_ a: CGImage, _ b: CGImage) {
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.gif]
        panel.nameFieldStringValue = "Comparison.gif"
        panel.beginSheetModal(for: self) { [weak self] result in
            guard result == .OK, let url = panel.url else { return }
            guard let data = ShotStudio.gif(a, b), (try? data.write(to: url, options: .atomic)) != nil else {
                self?.show(status: "Couldn’t save the comparison.")
                return
            }
            self?.show(status: "Saved a two-frame GIF.")
        }
    }

    private func uploadShot(_ shot: CGImage) {
        prompt("Upload this screenshot?", "The current PNG will be sent to the Amazon S3 location in your presigned PUT URL. Review the image first. No URL is saved.",
               NSSecureTextField(), "Review") { [weak self] text in
            guard let self else { return }
            guard let url = ShotGeometry.uploadURL(text), let png = ScreenshotTool.png(shot) else {
                return self.show(status: "Provide a valid HTTPS S3 presigned PUT URL.")
            }
            let confirm = NSAlert()
            confirm.messageText = "Send the PNG to \(url.host ?? "S3")?"
            confirm.informativeText = "Destination: \(url.path)\nThis may replace an existing object."
            confirm.addButton(withTitle: "Cancel")
            confirm.addButton(withTitle: "Upload")
            confirm.beginSheetModal(for: self) { [weak self] response in
                guard response == .alertSecondButtonReturn, let self else { return }
                Task {
                    guard await self.sharingAllowed?() == true else { return self.show(status: "Check Capy Shield before sharing.") }
                    var request = URLRequest(url: url, timeoutInterval: 60)
                    request.httpMethod = "PUT"
                    request.setValue("image/png", forHTTPHeaderField: "Content-Type")
                    let session = URLSession(configuration: .ephemeral, delegate: NoShotRedirect(), delegateQueue: nil)
                    defer { session.finishTasksAndInvalidate() }
                    self.show(status: "Sending PNG…")
                    let result = try? await session.upload(for: request, from: png)
                    let code = (result?.1 as? HTTPURLResponse)?.statusCode ?? 0
                    self.show(status: (200..<300).contains(code) ? "PNG uploaded." : "Upload failed. Check the URL and expiry.")
                }
            }
        }
    }
}
