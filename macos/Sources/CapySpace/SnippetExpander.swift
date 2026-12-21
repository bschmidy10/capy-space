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
    private var usePicker = false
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
                self.usePicker = !triggers.isEmpty && !triggers.contains(where: { $0.hasPrefix(";;") })
                self.matcher.setTriggers(self.usePicker ? triggers + [";;"] : triggers)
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
        let typed = trigger
        var trigger = typed
        var picker = false
        let apps = [target?.localizedName, target?.bundleIdentifier, target?.executableURL?.lastPathComponent].compactMap { $0 }
        if usePicker, typed == ";;", let data = await client.fetchJSON("/api/snippets") as? [String: Any],
           let rows = data["snippets"] as? [[String: Any]] {
            let choices = rows.filter { row in
                guard row["enabled"] as? Bool == true else { return false }
                guard let rule = row["group"] as? [String: Any] else { return true }
                guard rule["enabled"] as? Bool != false else { return false }
                let mode = rule["mode"] as? String ?? "all"
                let names = rule["apps"] as? [String] ?? []
                let hit = names.contains { name in apps.contains { $0.caseInsensitiveCompare(name) == .orderedSame } }
                return mode == "all" || (!apps.isEmpty && (mode == "only" ? hit : !hit))
            }
            guard !choices.isEmpty, safe(target) else { return }
            let combo = NSComboBox(frame: NSRect(x: 0, y: 0, width: 345, height: 26))
            let labels = choices.map { ($0["name"] as? String ?? "") + "  ·  " + ($0["trigger"] as? String ?? "") }
            combo.addItems(withObjectValues: labels)
            combo.completes = true
            combo.placeholderString = "Type the name or abbreviation"
            let alert = NSAlert()
            alert.messageText = "Insert a snippet"
            alert.accessoryView = combo
            alert.window.initialFirstResponder = combo
            alert.addButton(withTitle: "Insert")
            alert.addButton(withTitle: "Cancel")
            NSApp.activate()
            let response = alert.runModal()
            await bringBack(target)
            let q = combo.stringValue.trimmingCharacters(in: .whitespaces)
            guard response == .alertFirstButtonReturn, !q.isEmpty,
                  let index = labels.firstIndex(where: { $0.localizedCaseInsensitiveContains(q) }),
                  let choice = choices[index]["trigger"] as? String else { return }
            trigger = choice
            picker = true
        }
        var request: [String: Any] = ["trigger": trigger, "picker": picker, "applications": apps]
        guard safe(target), var reply = await post(request), safe(target) else { return }
        var erased = false
        if reply["status"] as? String == "fields" {
            Self.press(Self.deletes(typed.count))
            erased = true
            let values = askFields(name: reply["name"] as? String ?? trigger, fields: SnippetField.parse(reply))
            await bringBack(target)
            guard let values else {
                if safe(target) { type(typed) }  // cancelled: put the trigger back
                return
            }
            request["values"] = values
            guard let filled = await post(request) else {
                if safe(target) { type(typed) }
                return
            }
            reply = filled
        }
        guard reply["status"] as? String == "ok", let text = reply["text"] as? String else {
            if reply["status"] as? String == "error" {
                NSSound.beep()
                log?("Snippets: \(reply["error"] as? String ?? "couldn’t expand")")
            }
            if erased, safe(target) { type(typed) }
            return
        }
        guard safe(target) else { return }  // the person moved on, or into a password field, while Capy worked
        if let actions = reply["steps"] as? [[String: Any]] {
            await performActions(actions, target: target, typed: typed, erased: erased)
            return
        }
        if !erased { Self.press(Self.deletes(typed.count)) }
        if let rich = reply["html"] as? String {
            await paste(text, html: rich)
        } else if SnippetMatcher.shouldPaste(text) {
            await paste(text)
        } else {
            type(text)
        }
        let back = min(reply["cursor_back"] as? Int ?? 0, 10_000)
        if back > 0, safe(target) { Self.press(Array(repeating: CGKeyCode(kVK_LeftArrow), count: back)) }
    }

    /// AI snippets can wait on the local model, so this uses the patient session.
    private func post(_ body: [String: Any]) async -> [String: Any]? {
        await withCheckedContinuation { resume in
            client.call("/api/snippets/expand", body: body.merging(["supports_actions": true]) { _, v in v }, includeErrors: true, patient: true) {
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
        var firstControl: NSView?
        let iso = DateFormatter()
        iso.locale = Locale(identifier: "en_US_POSIX")
        iso.calendar = Calendar(identifier: .gregorian)
        iso.dateFormat = "yyyy-MM-dd"
        for field in fields {
            if field.kind == "optional" {
                let toggle = NSButton(checkboxWithTitle: field.name, target: nil, action: nil)
                toggle.state = field.defaultValue == "yes" ? .on : .off
                stack.addArrangedSubview(toggle)
                readers.append((field.name, { toggle.state == .on ? "yes" : "no" }))
                firstControl = firstControl ?? toggle
                continue
            }
            let label = NSTextField(labelWithString: field.name)
            stack.addArrangedSubview(label)
            if field.kind == "multiline" {
                let scroll = NSTextView.scrollableTextView()
                guard let editor = scroll.documentView as? NSTextView else { return nil }
                editor.isRichText = false
                editor.isAutomaticQuoteSubstitutionEnabled = false
                editor.string = field.defaultValue
                editor.setAccessibilityLabel(field.name)
                scroll.borderType = .bezelBorder
                scroll.widthAnchor.constraint(equalToConstant: 312).isActive = true
                scroll.heightAnchor.constraint(equalToConstant: 82).isActive = true
                stack.addArrangedSubview(scroll)
                readers.append((field.name, { editor.string }))
                firstControl = firstControl ?? editor
            } else if field.kind == "pickdate" {
                let date = NSDatePicker()
                date.datePickerStyle = .textFieldAndStepper
                date.datePickerElements = .yearMonthDay
                date.dateValue = iso.date(from: field.defaultValue) ?? Date()
                date.setAccessibilityLabel(field.name)
                stack.addArrangedSubview(date)
                readers.append((field.name, { iso.string(from: date.dateValue) }))
                firstControl = firstControl ?? date
            } else if let options = field.options {
                let popup = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 280, height: 26), pullsDown: false)
                popup.addItems(withTitles: options)
                firstControl = firstControl ?? popup
                stack.addArrangedSubview(popup)
                readers.append((field.name, { popup.titleOfSelectedItem ?? options[0] }))
            } else {
                let input = NSTextField(string: field.defaultValue)
                firstControl = firstControl ?? input
                input.frame = NSRect(x: 0, y: 0, width: 280, height: 24)
                input.widthAnchor.constraint(equalToConstant: 280).isActive = true
                stack.addArrangedSubview(input)
                readers.append((field.name, { input.stringValue }))
            }
        }
        stack.frame = NSRect(x: 0, y: 0, width: 316, height: max(36, stack.fittingSize.height))
        if stack.frame.height > 340 {
            let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 338, height: 340))
            scroll.hasVerticalScroller = true
            scroll.documentView = stack
            stack.scrollToVisible(NSRect(x: 0, y: stack.isFlipped ? 0 : stack.bounds.maxY - 1, width: 1, height: 1))
            alert.accessoryView = scroll
        } else {
            alert.accessoryView = stack
        }
        NSApp.activate(ignoringOtherApps: true)
        alert.window.initialFirstResponder = firstControl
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
    private func paste(_ text: String, html: String? = nil) async {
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
        if let html { item.setString(html, forType: .html) }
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

extension SnippetExpander {
    /// Only a file chosen on this Mac for this insertion can run. A snippet cannot supply code or a path.
    private func localScript(_ language: String) async -> String? {
        let chooser = NSOpenPanel()
        chooser.title = "Select a trusted local \(language) file"
        chooser.message = "Running this file gives it your account’s access. Its output will be inserted as plain text."
        chooser.prompt = "Run once"
        chooser.allowsMultipleSelection = false
        guard chooser.runModal() == .OK, let file = chooser.url, file.isFileURL,
              (try? file.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true else { return nil }
        return await Task.detached(priority: .userInitiated) {
            let task = Process(), output = Pipe()
            switch language {
            case "javascript":
                task.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
                task.arguments = ["-l", "JavaScript", file.path]
            case "applescript":
                task.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
                task.arguments = [file.path]
            case "shell":
                task.executableURL = URL(fileURLWithPath: "/bin/zsh")
                task.arguments = ["-f", file.path]
            default: return nil
            }
            task.environment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": NSHomeDirectory()]
            task.standardInput = FileHandle.nullDevice
            task.standardError = FileHandle.nullDevice
            task.standardOutput = output
            do { try task.run() } catch { return nil }
            DispatchQueue.global().asyncAfter(deadline: .now() + 15) {
                if task.isRunning { task.terminate() }
            }
            var bytes = Data()
            while let chunk = try? output.fileHandleForReading.read(upToCount: 4096), !chunk.isEmpty {
                bytes.append(chunk)
                if bytes.count > 65536 { task.terminate(); return nil }
            }
            task.waitUntilExit()
            guard task.terminationStatus == 0 else { return nil }
            return String(data: bytes, encoding: .utf8)?.trimmingCharacters(in: .newlines)
        }.value
    }

    private func performActions(_ steps: [[String: Any]], target: NSRunningApplication?, typed: String, erased: Bool) async {
        guard let target, safe(target), steps.count <= 13 else { return }
        let alert = NSAlert()
        alert.messageText = "Insert in \(target.localizedName ?? "this app")?"
        alert.informativeText = "Return can send a message or submit a form. Check the sequence first."
        let preview = NSTextView(frame: NSRect(x: 0, y: 0, width: 380, height: 180))
        preview.isEditable = false
        preview.string = steps.map { step in
            let action = step["action"] as? String ?? ""
            let text = step["text"] as? String ?? ""
            return action == "finish" ? text : text + "\n→ " + action.uppercased() + " " + String(describing: step["arg"] ?? "") + "\n"
        }.joined()
        let scroll = NSScrollView(frame: preview.frame)
        scroll.documentView = preview
        scroll.hasVerticalScroller = true
        alert.accessoryView = scroll
        alert.addButton(withTitle: "Cancel")
        alert.addButton(withTitle: "Insert")
        NSApp.activate()
        var approved = alert.runModal() == .alertSecondButtonReturn
        var chunks: [String] = []
        for step in steps where approved {
            var chunk = step["text"] as? String ?? ""
            if step["action"] as? String == "script" {
                guard let language = step["arg"] as? String, let output = await localScript(language) else {
                    approved = false
                    break
                }
                chunk += output
            }
            chunks.append(chunk)
        }
        await bringBack(target)
        guard safe(target) else { return }
        guard approved else { if erased { type(typed) }; return }
        if !erased { Self.press(Self.deletes(typed.count)) }
        for (step, text) in zip(steps, chunks) {
            guard safe(target) else { return }
            if !text.isEmpty { await paste(text) }
            guard safe(target) else { return }
            switch step["action"] as? String {
            case "tab": Self.press([CGKeyCode(kVK_Tab)])
            case "return": Self.press([CGKeyCode(kVK_Return)])
            case "delay": try? await Task.sleep(for: .milliseconds(min(3000, step["arg"] as? Int ?? 0)))
            default: continue
            }
            try? await Task.sleep(for: .milliseconds(120))
        }
    }
}
