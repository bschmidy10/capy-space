import AppKit
import ApplicationServices
import Carbon.HIToolbox
import CapyCore

/// Fix selected text (⌃⌥F, app/toolbox_tools/textfix.py): reads the text selected in the app in front, asks what to do
/// with it, shows the local model's version and, on Return, puts it in place of the selection.
///
/// The selection comes from Accessibility. Apps that don't share it that way get a ⌘C instead, with the clipboard put
/// back afterwards. Password fields and secure keyboard entry are never read. The text goes to Capy's own server on
/// this Mac and isn't saved.
@MainActor
final class TextFixer {
    private let client: HubClient
    private let panel = TextFixPanel()
    private var opening = false
    /// Accessibility isn't allowed yet.
    var onNeedsPermission: (() -> Void)?

    init(client: HubClient) {
        self.client = client
    }

    func toggle() {
        if panel.isShown { panel.close(); return }
        guard !opening else { return }
        guard AXIsProcessTrusted() else { onNeedsPermission?(); return }
        guard !IsSecureEventInputEnabled(), !SnippetExpander.focusIsPassword(),
              let target = NSWorkspace.shared.frontmostApplication else { NSSound.beep(); return }
        opening = true
        Task {
            defer { opening = false }
            let shared = Self.sharedSelection()
            var text = shared ?? ""
            if text.isEmpty { text = await Self.copiedSelection(in: target) ?? "" }
            guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                panel.showMessage("Select some text first, then try again.")
                return
            }
            show(text, put: .replace) { [weak self] result in
                self?.replace(text, with: result, in: target, shared: shared?.isEmpty == false)
            }
        }
    }

    /// The same panel for a clip from the clipboard list. Return pastes the new text into `target`, the app the list
    /// opened over, or copies it when there is none or Accessibility isn't allowed.
    func open(clip text: String, in target: NSRunningApplication?) {
        let target = AXIsProcessTrusted() ? target : nil
        show(text, put: target == nil ? .copyOnly : .paste) { [weak self] result in
            guard let self, let target else { return }
            Task {
                try? await Task.sleep(for: .milliseconds(80))
                guard !IsSecureEventInputEnabled(), !SnippetExpander.focusIsPassword(),
                      NSWorkspace.shared.frontmostApplication?.processIdentifier == target.processIdentifier else {
                    Self.copy(result)
                    self.panel.showMessage("Capy couldn’t paste there, so it copied the new text instead.")
                    return
                }
                await self.paste(result)
            }
        }
    }

    /// Pastes the new text. Text on a web page or in a PDF can be selected but not changed, and the paste then does
    /// nothing, so unless the keyboard is clearly in a text box the new text stays on the clipboard too.
    private func paste(_ result: String) async {
        let editable = Self.inTextBox()
        await SnippetExpander.paste(result)
        guard !editable else { return }
        Self.copy(result)
        panel.showMessage("Capy also copied the new text, in case this app didn’t let it paste here.")
    }

    private func show(_ text: String, put: TextFixPanel.Put, done: @escaping (String) -> Void) {
        panel.show(text: text, put: put, ask: { [client] action in
            await withCheckedContinuation { resume in
                client.call("/api/textfix", body: action.body(text: text), includeErrors: true, patient: true) {
                    resume.resume(returning: $0)
                }
            }
        }, replace: done)
    }

    private func replace(_ original: String, with result: String, in target: NSRunningApplication, shared: Bool) {
        Task {
            try? await Task.sleep(for: .milliseconds(80))  // the panel has gone and the app has the keyboard again
            let moved = shared && Self.sharedSelection() != original
            guard !moved, !IsSecureEventInputEnabled(), !SnippetExpander.focusIsPassword(),
                  NSWorkspace.shared.frontmostApplication?.processIdentifier == target.processIdentifier else {
                // Pasting now could land in the wrong place.
                Self.copy(result)
                panel.showMessage("The selection changed, so Capy copied the new text instead.")
                return
            }
            await paste(result)
        }
    }

    static func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    // MARK: Reading the selection

    /// The focused control's selected text through Accessibility; nil when the app doesn't share it.
    private static func sharedSelection() -> String? {
        guard let element = focusedElement() else { return nil }
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, kAXSelectedTextAttribute as CFString, &value) == .success else { return nil }
        return value as? String
    }

    /// Whether the focused control is one that text can be typed into. False when the app doesn't say.
    private static func inTextBox() -> Bool {
        guard let element = focusedElement() else { return false }
        var settable: DarwinBoolean = false
        return [kAXValueAttribute, kAXSelectedTextAttribute].contains {
            AXUIElementIsAttributeSettable(element, $0 as CFString, &settable) == .success && settable.boolValue
        }
    }

    private static func focusedElement() -> AXUIElement? {
        let system = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(system, 0.25)
        var focused: CFTypeRef?
        guard AXUIElementCopyAttributeValue(system, kAXFocusedUIElementAttribute as CFString, &focused) == .success,
              let focused, CFGetTypeID(focused) == AXUIElementGetTypeID() else { return nil }
        return (focused as! AXUIElement)  // swiftlint:disable:this force_cast - type checked above
    }

    /// Presses ⌘C and reads what arrives, then puts the clipboard back. Nil when nothing was copied.
    private static func copiedSelection(in target: NSRunningApplication) async -> String? {
        // The shortcut's own keys must be up first, or the app sees them along with ⌘C.
        for _ in 0..<40 where !NSEvent.modifierFlags.intersection([.control, .option, .shift, .command]).isEmpty {
            try? await Task.sleep(for: .milliseconds(25))
        }
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == target.processIdentifier else { return nil }
        let board = NSPasteboard.general
        let saved = SnippetExpander.clipboardItems()
        let before = board.changeCount
        SnippetExpander.press([CGKeyCode(kVK_ANSI_C)], flags: .maskCommand)
        for _ in 0..<20 where board.changeCount == before {
            try? await Task.sleep(for: .milliseconds(25))
        }
        guard board.changeCount != before else { return nil }
        let concealed = board.types?.contains(NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType")) == true
        let text = concealed ? nil : board.string(forType: .string)
        board.clearContents()
        if !saved.isEmpty { board.writeObjects(saved) }
        return text
    }
}

/// Keys reach `onKey` before any view in the window.
private final class TextFixWindow: NSPanel {
    var onKey: ((NSEvent) -> Bool)?
    override var canBecomeKey: Bool { true }

    override func sendEvent(_ event: NSEvent) {
        if event.type == .keyDown, onKey?(event) == true { return }
        super.sendEvent(event)
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.type == .keyDown, onKey?(event) == true { return true }
        return super.performKeyEquivalent(with: event) || editText(event)
    }
}

/// The panel: what to do, then the new text with Replace and Copy. It takes the keyboard without making Capy the
/// active app, so the selection stays where it is.
@MainActor
private final class TextFixPanel: NSObject, NSWindowDelegate, NSTextFieldDelegate {
    /// What the first button does with the new text.
    enum Put { case replace, paste, copyOnly }
    private enum Stage { case hidden, choosing, working, result, message }

    private static let visibleRows = 10
    private static let width: CGFloat = 520
    private static let inner: CGFloat = width - 24

    private let window = TextFixWindow(contentRect: NSRect(x: 0, y: 0, width: TextFixPanel.width, height: 120),
                                       styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
    private let entry = NSTextField()
    private let excerpt = NSTextField(labelWithString: "")
    private let rows = NSStackView()
    private let resultScroll = NSTextView.scrollableTextView()
    private let buttons = NSStackView()
    private let hint = NSTextField(wrappingLabelWithString: "")
    private let stack = NSStackView()
    private var resultHeight: NSLayoutConstraint?
    private var stage = Stage.hidden
    private var shown: [TextFixAction] = []
    private var selected = 0
    private var firstRow = 0
    private var shownAt = Date.distantPast
    private var top: CGFloat = 0
    private var result = ""
    private var replaces = true
    private var put = Put.replace
    private var task: Task<Void, Never>?
    private var ask: (@MainActor (TextFixAction) async -> [String: Any]?)?
    private var replace: ((String) -> Void)?

    var isShown: Bool { stage != .hidden }

    override init() {
        super.init()
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true
        window.level = .popUpMenu
        window.collectionBehavior = [.canJoinAllSpaces, .transient, .ignoresCycle, .fullScreenAuxiliary]
        window.animationBehavior = .none
        window.hidesOnDeactivate = false
        window.sharingType = .none
        window.delegate = self
        window.onKey = { [weak self] in self?.key($0) ?? false }
        window.setAccessibilityLabel("Fix selected text")

        let glass = NSVisualEffectView()
        glass.material = .popover
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.wantsLayer = true
        glass.layer?.cornerRadius = CapyDesign.Radius.large
        glass.layer?.masksToBounds = true
        window.contentView = glass

        entry.isBordered = false
        entry.drawsBackground = false
        entry.focusRingType = .none
        entry.font = .systemFont(ofSize: 18)
        entry.placeholderString = "What should Capy do with it?"
        entry.setAccessibilityLabel("What should Capy do with the selected text?")
        entry.usesSingleLineMode = true  // a long instruction scrolls sideways instead of wrapping out of sight
        entry.cell?.isScrollable = true
        entry.delegate = self
        for label in [excerpt, hint] {
            label.font = .systemFont(ofSize: CapyDesign.TextSize.caption)
            label.textColor = .secondaryLabelColor
        }
        excerpt.lineBreakMode = .byTruncatingTail
        rows.orientation = .vertical
        rows.alignment = .leading
        rows.spacing = CapyDesign.Space.xxs
        buttons.spacing = CapyDesign.Space.md
        resultScroll.drawsBackground = false
        resultScroll.borderType = .noBorder
        if let view = resultScroll.documentView as? NSTextView {
            view.isEditable = false
            view.isRichText = false
            view.drawsBackground = false
            view.font = .systemFont(ofSize: CapyDesign.TextSize.body)
            view.textColor = .labelColor
            view.setAccessibilityLabel("New text")
        }

        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = CapyDesign.Space.md
        stack.edgeInsets = NSEdgeInsets(top: 14, left: 12, bottom: 10, right: 12)
        stack.setViews([entry, excerpt, rows, resultScroll, buttons, hint], in: .top)
        stack.translatesAutoresizingMaskIntoConstraints = false
        glass.addSubview(stack)
        let height = resultScroll.heightAnchor.constraint(equalToConstant: 60)
        resultHeight = height
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: glass.leadingAnchor),
            stack.topAnchor.constraint(equalTo: glass.topAnchor),
            stack.widthAnchor.constraint(equalToConstant: Self.width),
            entry.widthAnchor.constraint(equalToConstant: Self.inner),
            excerpt.widthAnchor.constraint(equalToConstant: Self.inner),
            rows.widthAnchor.constraint(equalToConstant: Self.inner),
            resultScroll.widthAnchor.constraint(equalToConstant: Self.inner),
            hint.widthAnchor.constraint(equalToConstant: Self.inner),
            height,
        ])
    }

    func show(text: String, put: Put, ask: @escaping @MainActor (TextFixAction) async -> [String: Any]?, replace: @escaping (String) -> Void) {
        close()
        self.put = put
        self.ask = ask
        self.replace = replace
        entry.stringValue = ""
        excerpt.stringValue = TextFixAction.excerpt(text)
        stage = .choosing
        shownAt = Date()
        place()
        search()
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(entry)
    }

    /// A line on its own, gone after a few seconds. It leaves the keyboard with the app in front.
    func showMessage(_ text: String) {
        close()
        stage = .message
        hint.stringValue = text
        place()
        layout()
        window.orderFrontRegardless()
        announce(text)
        task = Task { [weak self] in
            try? await Task.sleep(for: .seconds(4))
            if !Task.isCancelled { self?.close() }
        }
    }

    func close() {
        guard stage != .hidden else { return }
        stage = .hidden  // ordering out resigns key, which would close again
        task?.cancel()
        task = nil
        ask = nil
        replace = nil
        result = ""
        (resultScroll.documentView as? NSTextView)?.string = ""
        window.orderOut(nil)
    }

    private func place() {
        let screen = NSScreen.screens.first { $0.frame.contains(NSEvent.mouseLocation) } ?? NSScreen.main
        let area = screen?.visibleFrame ?? .zero
        top = (area.maxY - area.height * 0.22).rounded()
        window.setFrameOrigin(NSPoint(x: (area.midX - Self.width / 2).rounded(), y: top - window.frame.height))
    }

    // MARK: Choosing

    private func search() {
        shown = TextFixAction.matching(entry.stringValue)
        selected = 0
        firstRow = 0
        layoutRows()
    }

    private func layoutRows() {
        if selected < firstRow { firstRow = selected }
        if selected >= firstRow + Self.visibleRows { firstRow = selected - Self.visibleRows + 1 }
        rows.arrangedSubviews.forEach { $0.removeFromSuperview() }
        for (index, action) in shown.enumerated().dropFirst(firstRow).prefix(Self.visibleRows) {
            let choice = SnippetChoice(trigger: action.id, shortcut: "", title: action.title, preview: "")
            let row = SnippetRowView(choice, selected: index == selected, height: 32)
            row.onClick = { [weak self] in self?.run(action) }
            rows.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: rows.widthAnchor).isActive = true
        }
        hint.stringValue = "↑↓ to choose · Return to see the new text · or type what you want · Esc to close"
        layout()
    }

    private func move(_ step: Int) {
        guard !shown.isEmpty else { return }
        selected = min(max(selected + step, 0), shown.count - 1)
        layoutRows()
        announce(shown[selected].title)
    }

    func controlTextDidChange(_ notification: Notification) { search() }

    private func run(_ action: TextFixAction) {
        guard stage == .choosing, let ask else { return }
        stage = .working
        hint.stringValue = "\(action.title)… · Esc to cancel"
        window.makeFirstResponder(nil)
        layout()
        task = Task { [weak self] in
            let reply = await ask(action)
            guard let self, !Task.isCancelled, self.stage == .working else { return }
            if let text = reply?["text"] as? String, !text.isEmpty {
                self.showResult(text, replaces: self.put == .paste || (self.put == .replace && action.replaces))
            } else {
                self.stage = .message
                self.hint.stringValue = reply?["error"] as? String ?? "Capy Space isn’t ready yet. Try again in a moment."
                self.layout()
                self.announce(self.hint.stringValue)
            }
        }
    }

    // MARK: The new text

    private func showResult(_ text: String, replaces: Bool) {
        result = text
        self.replaces = replaces
        stage = .result
        if let view = resultScroll.documentView as? NSTextView {
            view.string = text
            // Measured apart from the view, which is narrower when macOS always shows scroll bars.
            let bar = NSScroller.preferredScrollerStyle == .legacy ? NSScroller.scrollerWidth(for: .regular, scrollerStyle: .legacy) : 0
            let room = NSSize(width: Self.inner - 2 * (view.textContainer?.lineFragmentPadding ?? 5) - bar, height: .greatestFiniteMagnitude)
            let font = NSFont.systemFont(ofSize: CapyDesign.TextSize.body)
            let height = ceil((text as NSString).boundingRect(with: room, options: [.usesLineFragmentOrigin, .usesFontLeading],
                                                              attributes: [.font: font]).height) + 8
            resultHeight?.constant = min(max(height, 24), 260)
            view.scrollToBeginningOfDocument(nil)
        }
        let place = (replaces ? AccentButton.self : NSButton.self).init(title: put == .paste ? "Paste" : "Replace", target: self, action: #selector(replacePressed))
        let copy = (replaces ? NSButton.self : AccentButton.self).init(title: "Copy", target: self, action: #selector(copyPressed))
        (replaces ? place : copy).keyEquivalent = "\r"
        buttons.setViews(put == .copyOnly ? [copy] : replaces ? [place, copy] : [copy, place], in: .leading)
        hint.stringValue = !replaces ? "Return to copy it · Esc to close"
            : put == .paste ? "Return to paste it · ⌘C to copy · Esc to close"
            : "Return to replace your selection · ⌘C to copy · Esc to leave it as it was"
        layout()
        announce(text)
    }

    @objc private func replacePressed() {
        guard stage == .result, let replace else { return }
        let text = result
        close()
        replace(text)
    }

    @objc private func copyPressed() {
        guard stage == .result else { return }
        TextFixer.copy(result)
        close()
    }

    // MARK: Keys and layout

    /// True when the key was used.
    private func key(_ event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection([.command, .option, .control, .shift])
        switch Int(event.keyCode) {
        case kVK_Escape where flags.isEmpty:
            // An input method's own Esc (cancelling half-typed Japanese) comes first.
            if (window.firstResponder as? NSTextView)?.hasMarkedText() == true { return false }
            close()
            return true
        case kVK_Return where stage == .result && flags.isEmpty, kVK_ANSI_KeypadEnter where stage == .result && flags.isEmpty:
            guard !event.isARepeat else { return true }  // the Return that chose the action, still held
            if replaces { replacePressed() } else { copyPressed() }
            return true
        default:
            break
        }
        if stage == .working, flags.isEmpty { return true }  // a held Return would beep until the answer comes
        if stage == .result, flags == .command, event.charactersIgnoringModifiers?.lowercased() == "c" {
            copyPressed()
            return true
        }
        return false
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
        switch selector {
        case #selector(NSResponder.moveUp(_:)): move(-1)
        case #selector(NSResponder.moveDown(_:)): move(1)
        case #selector(NSResponder.insertNewline(_:)):
            if shown.indices.contains(selected) { run(shown[selected]) }
        default: return false
        }
        return true
    }

    func windowDidResignKey(_ notification: Notification) {
        // Opened from the clipboard list, the panel can lose the keyboard while the list is still closing.
        guard stage == .choosing, Date().timeIntervalSince(shownAt) < 0.5 else { return close() }
        DispatchQueue.main.async { [weak self] in
            guard let self, self.stage == .choosing, !self.window.isKeyWindow else { return }
            self.window.makeKeyAndOrderFront(nil)
            self.window.makeFirstResponder(self.entry)
        }
    }

    private func layout() {
        entry.isHidden = stage != .choosing
        rows.isHidden = stage != .choosing
        excerpt.isHidden = stage != .choosing && stage != .working
        resultScroll.isHidden = stage != .result
        buttons.isHidden = stage != .result
        stack.layoutSubtreeIfNeeded()
        let height = stack.fittingSize.height
        window.setFrame(NSRect(x: window.frame.minX, y: top - height, width: Self.width, height: height), display: true)
    }

    private func announce(_ text: String) {
        NSAccessibility.post(element: window, notification: .announcementRequested, userInfo: [
            .announcement: text, .priority: NSAccessibilityPriorityLevel.high.rawValue,
        ])
    }
}
