import AppKit
import QuickLookUI

@MainActor
final class QuickLookSheet: NSObject {
    private weak var parent: NSWindow?
    private var sheet: NSWindow?

    func show(_ url: URL, in parent: NSWindow) -> Bool {
        guard self.sheet == nil, parent.attachedSheet == nil,
              (try? url.checkResourceIsReachable()) == true else { return false }
        let frame = NSRect(x: 0, y: 0, width: min(820, parent.frame.width * 0.86),
                           height: min(620, parent.frame.height * 0.86))
        guard let preview = QLPreviewView(frame: frame, style: .normal) else { return false }
        let sheet = NSWindow(contentRect: frame, styleMask: [.titled], backing: .buffered, defer: false)
        sheet.sharingType = .none
        sheet.title = url.lastPathComponent
        sheet.isReleasedWhenClosed = false
        preview.previewItem = url as NSURL
        preview.shouldCloseWithWindow = true
        preview.setAccessibilityLabel("Quick Look preview")
        let close = NSButton(title: "Done", target: self, action: #selector(dismiss))
        close.keyEquivalent = "\u{1b}"
        let footer = NSStackView(views: [NSView(), close])
        footer.edgeInsets = NSEdgeInsets(top: 8, left: 12, bottom: 10, right: 12)
        footer.distribution = .fill
        let content = NSView(frame: frame)
        content.addSubview(preview)
        content.addSubview(footer)
        for view in [preview, footer] { view.translatesAutoresizingMaskIntoConstraints = false }
        NSLayoutConstraint.activate([
            preview.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            preview.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            preview.topAnchor.constraint(equalTo: content.topAnchor),
            preview.bottomAnchor.constraint(equalTo: footer.topAnchor),
            footer.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            footer.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            footer.bottomAnchor.constraint(equalTo: content.bottomAnchor)
        ])
        sheet.contentView = content
        sheet.initialFirstResponder = close
        self.parent = parent
        self.sheet = sheet
        parent.beginSheet(sheet) { _ in sheet.close() }
        return true
    }

    @objc func dismiss() {
        guard let sheet else { return }
        self.sheet = nil
        parent?.endSheet(sheet)
        parent = nil
    }
}
