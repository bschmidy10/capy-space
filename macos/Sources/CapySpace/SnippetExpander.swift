import AppKit
import ApplicationServices
import Carbon.HIToolbox
import CoreGraphics
import CapyCore

/// Text snippets on the Mac: type a trigger such as ";sig" in any app and Capy puts the snippet's text in its place.
///
/// A listen-only event tap feeds typed characters to `SnippetMatcher`, which keeps only the last few characters in
/// memory. Only a matched trigger goes to the Capy server (/api/snippets/expand), which renders dates, fill-ins, the
/// clipboard and AI snippets. Nothing is read or typed while secure keyboard entry is on or when the focused control
/// is a password field. Short single lines are typed; longer or multi-line text is pasted with the clipboard put
/// back afterwards, marked transient so clipboard managers (Capy's included) skip it.
@MainActor
final class SnippetExpander {
    /// Tags the key events this class posts, so its own tap ignores them.
    private static let marker: Int64 = 0x0CA9_5E17
    private static let refreshSeconds: TimeInterval = 3

    private let client: HubClient
    private var matcher = SnippetMatcher()
    private var version: String?
    private var port: CFMachPort?
    private var source: CFRunLoopSource?
    private var refreshTimer: Timer?
    private var activation: NSObjectProtocol?
    private var busy = false
    var log: ((String) -> Void)?

    init(client: HubClient) {
        self.client = client
    }

    func start() {
        guard refreshTimer == nil else { return }
        refresh()
        refreshTimer = Timer.scheduledTimer(withTimeInterval: Self.refreshSeconds, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        activation = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.matcher.reset() }
        }
    }

    func stop() {
        refreshTimer?.invalidate()
        refreshTimer = nil
        if let activation { NSWorkspace.shared.notificationCenter.removeObserver(activation) }
        activation = nil
        removeTap()
    }

    // MARK: Trigger list

    private func refresh() {
        Task { @MainActor [weak self] in
            guard let self else { return }
            guard let reply = await self.client.fetchJSON("/api/snippets/triggers") as? [String: Any] else { return }
            let triggers = (reply["enabled"] as? Bool ?? false) ? (reply["triggers"] as? [String] ?? []) : []
            let version = reply["version"] as? String
            if version != self.version || triggers.isEmpty != self.matcher.isEmpty {
                self.version = version
                self.matcher.setTriggers(triggers)
            }
            // The tap exists only while there is something to expand and macOS allows it.
            if self.matcher.isEmpty || !GlobalCommandTap.isPermitted {
                self.removeTap()
            } else if self.port.map({ !CGEvent.tapIsEnabled(tap: $0) }) ?? true {
                self.removeTap()
                self.installTap()
            }
        }
    }

    // MARK: Event tap

    private func installTap() {
        let events: [CGEventType] = [.keyDown, .leftMouseDown, .rightMouseDown, .otherMouseDown]
        let mask = events.reduce(CGEventMask(0)) { $0 | (CGEventMask(1) << $1.rawValue) }
        guard let port = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .tailAppendEventTap, options: .listenOnly,
                                           eventsOfInterest: mask, callback: { _, type, event, context in
            if let context {
                let expander = Unmanaged<SnippetExpander>.fromOpaque(context).takeUnretainedValue()
                MainActor.assumeIsolated { expander.observe(type, event: event) }
            }
            return Unmanaged.passUnretained(event)
        }, userInfo: Unmanaged.passUnretained(self).toOpaque()) else {
            log?("Snippets: the keyboard watcher couldn’t start")
            return
        }
        guard let source = CFMachPortCreateRunLoopSource(nil, port, 0) else {
            CFMachPortInvalidate(port)
            return
        }
        self.port = port
        self.source = source
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
    }

    private func removeTap() {
        if let port { CFMachPortInvalidate(port) }
        if let source { CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes) }
        port = nil
        source = nil
        matcher.reset()
    }

    private func observe(_ type: CGEventType, event: CGEvent) {
        switch type {
        case .tapDisabledByTimeout, .tapDisabledByUserInput:
            matcher.reset()
            if type == .tapDisabledByTimeout, let port { CGEvent.tapEnable(tap: port, enable: true) }
            return
        case .keyDown:
            break
        default:
            matcher.reset()  // a click can move the caret
            return
        }
        guard !busy, event.getIntegerValueField(.eventSourceUserData) != Self.marker else { return }
        // Secure keyboard entry (password fields, Terminal's Secure Keyboard Entry): look at nothing.
        if IsSecureEventInputEnabled() {
            matcher.reset()
            return
        }
        let flags = event.flags
        if flags.contains(.maskCommand) || flags.contains(.maskControl) {
            matcher.reset()  // a shortcut, not typing
            return
        }
        switch Int(event.getIntegerValueField(.keyboardEventKeycode)) {
        case kVK_Delete:
            matcher.backspace()
            return
        case kVK_Return, kVK_ANSI_KeypadEnter, kVK_Tab, kVK_Escape, kVK_ForwardDelete, kVK_LeftArrow, kVK_RightArrow,
             kVK_UpArrow, kVK_DownArrow, kVK_Home, kVK_End, kVK_PageUp, kVK_PageDown:
            matcher.reset()
            return
        default:
            break
        }
        var length = 0
        var units = [UniChar](repeating: 0, count: 8)
        event.keyboardGetUnicodeString(maxStringLength: units.count, actualStringLength: &length, unicodeString: &units)
        guard length > 0 else { return }  // a dead key: the next key makes the character
        guard let trigger = matcher.feed(String(utf16CodeUnits: units, count: length)) else { return }
        busy = true
        let target = NSWorkspace.shared.frontmostApplication
        Task { @MainActor [weak self] in
            await self?.expand(trigger, in: target)
            try? await Task.sleep(for: .milliseconds(30))
            self?.matcher.reset()
            self?.busy = false
        }
    }

    // MARK: Expanding

    private func safe(_ target: NSRunningApplication?) -> Bool {
        guard AXIsProcessTrusted(), !IsSecureEventInputEnabled() else { return false }
        if let target, NSWorkspace.shared.frontmostApplication?.processIdentifier != target.processIdentifier {
            return false
        }
        return !Self.focusIsPassword()
    }

    /// True when the focused control is a secure text field, or when Accessibility can't say.
    static func focusIsPassword() -> Bool {
        let system = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(system, 0.25)
        var focused: CFTypeRef?
        let result = AXUIElementCopyAttributeValue(system, kAXFocusedUIElementAttribute as CFString, &focused)
        if result == .noValue || result == .attributeUnsupported { return false }  // nothing focused to type into
        guard result == .success, let focused, CFGetTypeID(focused) == AXUIElementGetTypeID() else { return true }
        let element = focused as! AXUIElement  // swiftlint:disable:this force_cast - type checked above
        for attribute in [kAXRoleAttribute, kAXSubroleAttribute] {
            var value: CFTypeRef?
            if AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success,
               value as? String == kAXSecureTextFieldSubrole as String {
                return true
            }
        }
        return false
    }

    private func expand(_ trigger: String, in target: NSRunningApplication?) async {
        guard safe(target) else { return }
        guard var reply = await post(["trigger": trigger]) else { return }
        var erased = false
        if reply["status"] as? String == "fields" {
            Self.press(Self.deletes(trigger.count))
            erased = true
            let values = askFields(name: reply["name"] as? String ?? trigger, fields: SnippetField.parse(reply))
            await bringBack(target)
            guard let values else {
                if safe(target) { type(trigger) }  // cancelled: put the trigger back
                return
            }
            guard let filled = await post(["trigger": trigger, "values": values]) else { return }
            reply = filled
        }
        guard reply["status"] as? String == "ok", let text = reply["text"] as? String else {
            if reply["status"] as? String == "error" {
                NSSound.beep()
                log?("Snippets: \(reply["error"] as? String ?? "couldn’t expand")")
            }
            if erased, safe(target) { type(trigger) }
            return
        }
        guard safe(target) else { return }  // the person moved on, or into a password field, while Capy worked
        if !erased { Self.press(Self.deletes(trigger.count)) }
        if SnippetMatcher.shouldPaste(text) {
            await paste(text)
        } else {
            type(text)
        }
        let back = min(reply["cursor_back"] as? Int ?? 0, 10_000)
        if back > 0 { Self.press(Array(repeating: CGKeyCode(kVK_LeftArrow), count: back)) }
    }

    /// AI snippets can wait on the local model, so this uses the patient session.
    private func post(_ body: [String: Any]) async -> [String: Any]? {
        await withCheckedContinuation { resume in
            client.call("/api/snippets/expand", body: body, includeErrors: true, patient: true) {
                resume.resume(returning: $0)
            }
        }
    }

    private func bringBack(_ target: NSRunningApplication?) async {
        guard let target, !target.isTerminated else { return }
        target.activate(options: [])
        for _ in 0..<20 where NSWorkspace.shared.frontmostApplication?.processIdentifier != target.processIdentifier {
            try? await Task.sleep(for: .milliseconds(25))
        }
        try? await Task.sleep(for: .milliseconds(60))
    }

    /// A small form for the snippet's fill-ins. Nil when cancelled.
    private func askFields(name: String, fields: [SnippetField]) -> [String: String]? {
        let alert = NSAlert()
        alert.messageText = name
        alert.informativeText = "Fill in the blanks, then Insert."
        alert.addButton(withTitle: "Insert")
        alert.addButton(withTitle: "Cancel")
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6
        var readers: [(String, () -> String)] = []
        for field in fields {
            let label = NSTextField(labelWithString: field.name)
            stack.addArrangedSubview(label)
            if let options = field.options {
                let popup = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 280, height: 26), pullsDown: false)
                popup.addItems(withTitles: options)
                stack.addArrangedSubview(popup)
                readers.append((field.name, { popup.titleOfSelectedItem ?? options[0] }))
            } else {
                let input = NSTextField(string: field.defaultValue)
                input.frame = NSRect(x: 0, y: 0, width: 280, height: 24)
                input.widthAnchor.constraint(equalToConstant: 280).isActive = true
                stack.addArrangedSubview(input)
                readers.append((field.name, { input.stringValue }))
            }
        }
        stack.frame = NSRect(x: 0, y: 0, width: 280, height: max(30, fields.count * 52))
        alert.accessoryView = stack
        NSApp.activate(ignoringOtherApps: true)
        alert.window.initialFirstResponder = stack.arrangedSubviews.dropFirst().first
        guard alert.runModal() == .alertFirstButtonReturn else { return nil }
        return Dictionary(readers.map { ($0.0, $0.1()) }, uniquingKeysWith: { first, _ in first })
    }

    // MARK: Input

    private static func deletes(_ count: Int) -> [CGKeyCode] {
        Array(repeating: CGKeyCode(kVK_Delete), count: count)
    }

    private static func press(_ keys: [CGKeyCode], flags: CGEventFlags = []) {
        let source = CGEventSource(stateID: .privateState)
        for key in keys {
            for down in [true, false] {
                guard let event = CGEvent(keyboardEventSource: source, virtualKey: key, keyDown: down) else { continue }
                event.flags = flags
                event.setIntegerValueField(.eventSourceUserData, value: marker)
                event.post(tap: .cghidEventTap)
            }
        }
    }

    private func type(_ text: String) {
        let source = CGEventSource(stateID: .privateState)
        for chunk in SnippetMatcher.typingChunks(text) {
            let units = Array(chunk.utf16)
            for down in [true, false] {
                guard let event = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: down) else { continue }
                event.flags = []
                event.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units)
                event.setIntegerValueField(.eventSourceUserData, value: Self.marker)
                event.post(tap: .cghidEventTap)
            }
        }
    }

    /// Paste through the clipboard, then put back what was there (unless something else was copied meanwhile).
    private func paste(_ text: String) async {
        let board = NSPasteboard.general
        let saved: [NSPasteboardItem] = (board.pasteboardItems ?? []).map { item in
            let copy = NSPasteboardItem()
            for type in item.types {
                if let data = item.data(forType: type) { copy.setData(data, forType: type) }
            }
            return copy
        }
        board.clearContents()
        let item = NSPasteboardItem()
        item.setString(text, forType: .string)
        // nspasteboard.org markers: clipboard history apps (Capy's own included) don't keep this.
        item.setString("", forType: NSPasteboard.PasteboardType("org.nspasteboard.TransientType"))
        item.setString("", forType: NSPasteboard.PasteboardType("org.nspasteboard.AutoGeneratedType"))
        board.writeObjects([item])
        let ours = board.changeCount
        Self.press([CGKeyCode(kVK_ANSI_V)], flags: .maskCommand)
        try? await Task.sleep(for: .milliseconds(250))  // the app reads the clipboard when it handles ⌘V
        guard board.changeCount == ours else { return }
        board.clearContents()
        if !saved.isEmpty { board.writeObjects(saved) }
    }
}
