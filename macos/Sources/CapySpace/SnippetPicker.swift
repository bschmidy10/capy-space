import AppKit
import CapyCore

/// Type ";;" in any app: a search panel over the snippets. Type to narrow, ↑↓ to choose, Return to insert, Esc to go
/// back. It takes the keyboard without making Capy the active app, so the text goes back where you were typing.
@MainActor
final class SnippetPicker: NSObject, NSWindowDelegate, NSTextFieldDelegate {
    private static let visibleRows = 7
    private static let width: CGFloat = 520

    private let panel = MiniBarWindow(contentRect: NSRect(x: 0, y: 0, width: SnippetPicker.width, height: 120),
                                      styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
    private let entry = NSTextField()
    private let rows = NSStackView()
    private let hint = NSTextField(labelWithString: "")
    private let stack = NSStackView()
    private var all: [SnippetChoice] = []
    private var shown: [SnippetChoice] = []
    private var selected = 0
    private var firstRow = 0
    private var top: CGFloat = 0
    private var finish: ((SnippetChoice?) -> Void)?

    override init() {
        super.init()
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.level = .popUpMenu
        panel.collectionBehavior = [.canJoinAllSpaces, .transient, .ignoresCycle, .fullScreenAuxiliary]
        panel.animationBehavior = .none
        panel.hidesOnDeactivate = false
        panel.delegate = self
        panel.onCancel = { [weak self] in self?.close(nil) }
        panel.setAccessibilityLabel("Insert a snippet")

        let glass = NSVisualEffectView()
        glass.material = .popover
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.wantsLayer = true
        glass.layer?.cornerRadius = CapyDesign.Radius.large
        glass.layer?.masksToBounds = true
        panel.contentView = glass

        entry.isBordered = false
        entry.drawsBackground = false
        entry.focusRingType = .none
        entry.font = .systemFont(ofSize: 18)
        entry.placeholderString = "Search your snippets"
        entry.setAccessibilityLabel("Search your snippets")
        entry.delegate = self
        rows.orientation = .vertical
        rows.alignment = .leading
        rows.spacing = CapyDesign.Space.xxs
        hint.font = .systemFont(ofSize: CapyDesign.TextSize.caption)
        hint.textColor = .secondaryLabelColor

        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = CapyDesign.Space.md
        stack.edgeInsets = NSEdgeInsets(top: 14, left: 12, bottom: 10, right: 12)
        stack.setViews([entry, rows, hint], in: .top)
        stack.translatesAutoresizingMaskIntoConstraints = false
        glass.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: glass.leadingAnchor),
            stack.topAnchor.constraint(equalTo: glass.topAnchor),
            stack.widthAnchor.constraint(equalToConstant: Self.width),
            entry.widthAnchor.constraint(equalToConstant: Self.width - 24),
            rows.widthAnchor.constraint(equalToConstant: Self.width - 24),
        ])
    }

    /// The snippet picked, or nil when the person pressed Esc or clicked away.
    func pick(from choices: [SnippetChoice]) async -> SnippetChoice? {
        close(nil)
        all = choices
        entry.stringValue = ""
        let screen = NSScreen.screens.first { $0.frame.contains(NSEvent.mouseLocation) } ?? NSScreen.main
        let area = screen?.visibleFrame ?? .zero
        top = (area.maxY - area.height * 0.22).rounded()
        panel.setFrameOrigin(NSPoint(x: (area.midX - Self.width / 2).rounded(), y: top - panel.frame.height))
        search()
        return await withCheckedContinuation { resume in
            finish = { resume.resume(returning: $0) }
            panel.makeKeyAndOrderFront(nil)
            panel.makeFirstResponder(entry)
        }
    }

    private func close(_ choice: SnippetChoice?) {
        guard let done = finish else { return }
        finish = nil  // ordering out resigns key, which would close again
        panel.orderOut(nil)
        done(choice)
    }

    private func search() {
        shown = SnippetChoice.matching(entry.stringValue, in: all)
        selected = 0
        firstRow = 0
        layoutRows()
    }

    private func layoutRows() {
        if selected < firstRow { firstRow = selected }
        if selected >= firstRow + Self.visibleRows { firstRow = selected - Self.visibleRows + 1 }
        rows.arrangedSubviews.forEach { $0.removeFromSuperview() }
        for (index, choice) in shown.enumerated().dropFirst(firstRow).prefix(Self.visibleRows) {
            let row = SnippetRowView(choice, selected: index == selected)
            row.onClick = { [weak self] in self?.close(choice) }
            rows.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: rows.widthAnchor).isActive = true
        }
        rows.isHidden = shown.isEmpty
        hint.stringValue = shown.isEmpty ? "No snippet matches · Esc to close"
            : "\(selected + 1) of \(shown.count) · ↑↓ to choose · Return to insert · Esc to close"
        stack.layoutSubtreeIfNeeded()
        let height = stack.fittingSize.height
        panel.setFrame(NSRect(x: panel.frame.minX, y: top - height, width: Self.width, height: height), display: true)
    }

    private func move(_ step: Int) {
        guard !shown.isEmpty else { return }
        selected = min(max(selected + step, 0), shown.count - 1)
        layoutRows()
        let choice = shown[selected]
        NSAccessibility.post(element: panel, notification: .announcementRequested, userInfo: [
            .announcement: "\(choice.title), \(choice.shortcut)", .priority: NSAccessibilityPriorityLevel.high.rawValue,
        ])
    }

    func controlTextDidChange(_ notification: Notification) { search() }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
        switch selector {
        case #selector(NSResponder.moveUp(_:)): move(-1)
        case #selector(NSResponder.moveDown(_:)): move(1)
        case #selector(NSResponder.insertNewline(_:)):
            if shown.indices.contains(selected) { close(shown[selected]) } else { NSSound.beep() }
        case #selector(NSResponder.cancelOperation(_:)): close(nil)
        default: return false
        }
        return true
    }

    func windowDidResignKey(_ notification: Notification) { close(nil) }
}

/// One snippet: its name, the start of its text, and what to type next time.
final class SnippetRowView: NSView {
    var onClick: (() -> Void)?

    init(_ choice: SnippetChoice, selected: Bool, height: CGFloat = 42) {
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = CapyDesign.Radius.control
        layer?.backgroundColor = selected ? NSColor.selectedContentBackgroundColor.cgColor : NSColor.clear.cgColor
        let ink: NSColor = selected ? .alternateSelectedControlTextColor : .labelColor
        let quiet: NSColor = selected ? .alternateSelectedControlTextColor : .secondaryLabelColor
        let title = Self.label(choice.title, font: .systemFont(ofSize: CapyDesign.TextSize.body, weight: .medium), color: ink)
        let preview = Self.label(choice.preview, font: .systemFont(ofSize: CapyDesign.TextSize.footnote), color: quiet)
        let shortcut = Self.label(choice.shortcut, font: .monospacedSystemFont(ofSize: CapyDesign.TextSize.footnote, weight: .medium),
                                  color: quiet)
        shortcut.setContentCompressionResistancePriority(.required, for: .horizontal)
        shortcut.setContentHuggingPriority(.required, for: .horizontal)
        let text = NSStackView(views: choice.preview.isEmpty ? [title] : [title, preview])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 1
        text.setHuggingPriority(.defaultLow, for: .horizontal)
        for view in [text, shortcut] {
            view.translatesAutoresizingMaskIntoConstraints = false
            addSubview(view)
            view.centerYAnchor.constraint(equalTo: centerYAnchor).isActive = true
        }
        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: height),
            text.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            text.trailingAnchor.constraint(lessThanOrEqualTo: shortcut.leadingAnchor, constant: -12),
            shortcut.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -10),
        ])
        setAccessibilityElement(true)
        setAccessibilityRole(.button)
        setAccessibilityLabel(choice.shortcut.isEmpty ? choice.title : "\(choice.title), \(choice.shortcut)")
        setAccessibilitySelected(selected)
    }

    required init?(coder: NSCoder) { nil }

    private static func label(_ text: String, font: NSFont, color: NSColor) -> NSTextField {
        let label = NSTextField(labelWithString: text)
        label.font = font
        label.textColor = color
        label.lineBreakMode = .byTruncatingTail
        label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        return label
    }

    override func mouseDown(with event: NSEvent) { onClick?() }
    override func accessibilityPerformPress() -> Bool { onClick?(); return onClick != nil }
}
