import AppKit
import ImageIO
import CapyCore

/// The clipboard list in the menu-bar popover: a search field and Capy's clipboard history (text, files and images,
/// pins first, then newest first), all from the same store as the Clipboard page. Type to search; ↑↓ choose; Return
/// copies; ⌥Return copies and pastes into the app you were in; ⇧ copies as plain text; ⌘1–⌘9 paste the first nine;
/// ⌥P pins; ⌥S adds a clip to the paste stack (Paste next pastes them one by one); ⌥⌫ in an empty search deletes the
/// arrowed clip, with Undo; ⌥F fixes, translates or summarizes a clip; ⌥N keeps it as a snippet. Right-click a row for the same commands.
///
/// In the full hub the search is the hub's one field at the top ("Quick Ask or search clipboard", `use(field:)`):
/// typed text filters the clips, ↓ moves into them, and Return with no clip chosen hands the text to Quick Ask.
///
/// Copying goes through the server (/api/clips/<id>/copy) like the Clipboard page, so locks, the privacy rules and
/// "copy moves the clip to the top" all stay in one place.
@MainActor
final class ClipboardMenuView: NSView, NSTableViewDataSource, NSTableViewDelegate, NSSearchFieldDelegate, NSMenuDelegate {
    private let client: HubClient
    let searchField = NSSearchField()
    /// The field whose text filters the list: `searchField`, or the hub's Quick Ask field (`use(field:)`).
    private(set) lazy var field: NSTextField = searchField
    private let table = ClipboardTableView()
    private let scroll = NSScrollView()
    private let message = NSTextField(wrappingLabelWithString: "")
    private let messageButton = NSButton(title: "", target: nil, action: nil)
    private let hint = NSTextField(labelWithString: ClipboardMenuView.defaultHint)
    private var automaticPaste = false
    private var previewEnabled = true
    private static let defaultHint = "↩ Copy    ⌘1 Paste    ⇧ Plain    ⌥P Pin    ⌥F Fix…"
    private let imagesButton = NSButton(title: "Copied images aren’t saved. Turn on in Clipboard settings…", target: nil, action: nil)
    private let undoButton = NSButton(title: "Undo", target: nil, action: nil)
    private let suggestLabel = NSTextField(wrappingLabelWithString: "")
    private let suggestRow = NSStackView()
    private var suggestion: ClipboardMenu.Suggestion?
    private var expanded = false
    private let excerpt = NSTextField(wrappingLabelWithString: "")
    private var scrollHeight: NSLayoutConstraint!

    private var entries: [ClipboardEntry] = []
    /// Clip ids queued for Paste next, in order (the hub keeps them for this unlock: /api/clips/stack).
    private var stack: [Int64] = []
    /// How the Paste next shortcut reads ("⌃⌥⇧V"), or nil when it is off; set by AppDelegate from the Toolbox.
    var pasteNextLabel: (() -> String?)?
    private var state = State.loading
    /// Why the service skipped the last copy ("…came from a private browsing window"), shown under the list.
    private var skipNotice = ""
    private var generation = 0
    private var loading = false
    private var searchWork: DispatchWorkItem?
    private var busy = false
    private let thumbnails = NSCache<NSNumber, NSImage>()
    private var thumbnailsLoading = Set<Int64>()
    /// The row ↑↓ chose. The pointer also highlights rows, but only a row chosen from the keyboard is what Return
    /// copies (in the hub, Return otherwise asks), what ⌥⌫ deletes, and what VoiceOver reads.
    private var arrowedID: Int64?
    /// A note under the list (a failed copy, "Deleted"), kept until `noteUntil` so a quiet reload doesn't wipe it.
    private var note = ""
    private var noteUntil = Date.distantPast
    private var noteTimer: Timer?
    /// A clip deleted with ⌥⌫ or the menu, hidden now and removed from the store when Undo is no longer offered.
    private var pendingDelete: ClipboardEntry?
    private var deleteTimer: Timer?
    /// Counts closings, so a reply that arrives after the popover closed is dropped.
    private var openings = 0

    private enum State: Equatable { case loading, ready, locked, off(String), unavailable }

    /// A clip was copied; `paste` asks for it to be pasted into the app that was in front.
    var onPicked: ((ClipboardMenu.Pick) -> Void)?
    /// Opens Capy Space on a page ("clipboard").
    var open: ((String) -> Void)?
    /// Fix, translate or summarize this clip's text (TextFixer).
    var onFix: ((String) -> Void)?
    /// Escape in an empty search: close the popover.
    var onCancel: (() -> Void)?
    /// The view's height changed (the popover follows it).
    var onResize: (() -> Void)?
    /// Return with typed text and no clip chosen, in the hub: ask Quick Ask (nil in the clipboard-only popover).
    var onAsk: ((String) -> Void)?
    /// The search text changed (the hub hides its tools while you type, so matches sit under the field).
    var onQueryChange: (() -> Void)?

    var query: String { field.stringValue }

    /// The tallest the list grows before it scrolls: shorter in the full menu-bar hub, taller when the clipboard
    /// shortcut opens the popover on the clipboard alone.
    var maxListHeight: CGFloat = 344 {
        didSet { if maxListHeight != oldValue { render() } }
    }

    init(client: HubClient) {
        self.client = client
        super.init(frame: .zero)
        thumbnails.countLimit = 60

        searchField.placeholderString = "Search clipboard"
        searchField.delegate = self
        searchField.sendsSearchStringImmediately = true
        searchField.focusRingType = .none
        searchField.setAccessibilityLabel("Search clipboard history")

        let column = NSTableColumn(identifier: .init("clip"))
        column.resizingMask = .autoresizingMask
        table.addTableColumn(column)
        table.headerView = nil
        table.style = .inset
        table.backgroundColor = .clear
        table.intercellSpacing = NSSize(width: 0, height: 2)
        table.usesAutomaticRowHeights = false
        table.allowsEmptySelection = true
        table.refusesFirstResponder = true  // typing stays in the search field
        table.dataSource = self
        table.delegate = self
        table.target = self
        table.action = #selector(rowClicked)
        table.setAccessibilityLabel("Clipboard history")
        let menu = NSMenu()
        menu.delegate = self
        table.menu = menu

        scroll.documentView = table
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        scroll.borderType = .noBorder

        message.font = .systemFont(ofSize: CapyDesign.TextSize.footnote)
        message.textColor = .secondaryLabelColor
        message.preferredMaxLayoutWidth = 314
        messageButton.target = self
        messageButton.action = #selector(openClipboard)
        messageButton.bezelStyle = .rounded
        messageButton.controlSize = .small
        hint.font = .systemFont(ofSize: 10.5)
        hint.textColor = .tertiaryLabelColor
        imagesButton.target = self
        imagesButton.action = #selector(openClipboard)
        imagesButton.isBordered = false
        imagesButton.font = .systemFont(ofSize: CapyDesign.TextSize.caption)
        imagesButton.contentTintColor = .linkColor
        imagesButton.isHidden = true
        undoButton.target = self
        undoButton.action = #selector(undoDelete)
        undoButton.bezelStyle = .rounded
        undoButton.controlSize = .small
        undoButton.isHidden = true
        undoButton.setAccessibilityLabel("Undo delete")

        excerpt.maximumNumberOfLines = 5
        excerpt.lineBreakMode = .byTruncatingTail
        excerpt.font = .systemFont(ofSize: CapyDesign.TextSize.footnote)
        excerpt.isSelectable = true
        excerpt.preferredMaxLayoutWidth = 314
        excerpt.isHidden = true
        suggestLabel.font = .systemFont(ofSize: CapyDesign.TextSize.footnote)
        suggestLabel.textColor = .secondaryLabelColor
        suggestLabel.preferredMaxLayoutWidth = 314
        let accept = NSButton(title: "Make a Snippet", target: self, action: #selector(acceptSuggestion))
        let decline = NSButton(title: "Not Now", target: self, action: #selector(declineSuggestion))
        for button in [accept, decline] {
            button.bezelStyle = .rounded
            button.controlSize = .small
        }
        suggestRow.setViews([accept, decline], in: .leading)
        suggestRow.spacing = CapyDesign.Space.sm
        let stack = NSStackView(views: [searchField, scroll, excerpt, suggestLabel, suggestRow, message, undoButton, messageButton, hint, imagesButton])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = CapyDesign.Space.sm
        addSubview(stack)
        stack.translatesAutoresizingMaskIntoConstraints = false
        scrollHeight = scroll.heightAnchor.constraint(equalToConstant: 0)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor),
            stack.topAnchor.constraint(equalTo: topAnchor),
            stack.bottomAnchor.constraint(equalTo: bottomAnchor),
            searchField.widthAnchor.constraint(equalTo: stack.widthAnchor),
            scroll.widthAnchor.constraint(equalTo: stack.widthAnchor),
            excerpt.widthAnchor.constraint(equalTo: stack.widthAnchor),
            suggestLabel.widthAnchor.constraint(equalTo: stack.widthAnchor),
            message.widthAnchor.constraint(equalTo: stack.widthAnchor),
            scrollHeight,
        ])
        render()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    /// Filter by `external` (the hub's Quick Ask field) instead of the list's own search field, or by the own field
    /// again with nil.
    func use(field external: NSTextField?) {
        if field !== searchField, field !== external { field.delegate = nil }
        field = external ?? searchField
        field.delegate = self
        searchField.isHidden = external != nil
        render()
    }

    // MARK: Loading

    /// The popover opened: start from an empty search at the newest clip.
    func reset() {
        searchWork?.cancel()
        field.stringValue = ""
        arrowedID = nil
        table.deselectAll(nil)
        busy = false
        if entries.isEmpty { state = .loading }
        render()
        reload()
        let requestOpening = openings
        client.call(ClipboardMenu.stackPath) { [weak self] reply in
            guard let self, self.openings == requestOpening, let ids = ClipboardMenu.stackIDs(from: reply) else { return }
            self.stack = ids
            self.refreshStack()
        }
    }

    /// The popover closed: forget the clips so nothing private lingers in memory.
    func clear() {
        expanded = false
        excerpt.stringValue = ""
        excerpt.isHidden = true
        commitDelete()
        openings += 1
        generation += 1
        loading = false
        searchWork?.cancel()
        arrowedID = nil
        clearNote()
        entries = []
        suggestion = nil
        stack = []
        thumbnails.removeAllObjects()
        thumbnailsLoading.removeAll()
        table.reloadData()
        state = .loading
    }

    /// Fetch the list for the current search. `quiet` refreshes (the popover's timer) skip a fetch already running.
    func reload(quiet: Bool = false) {
        if quiet && (loading || busy || !query.isEmpty) { return }
        generation += 1
        let request = generation
        loading = true
        client.call(ClipboardMenu.path(query: query), includeErrors: true) { [weak self] reply in
            guard let self, request == self.generation else { return }
            self.loading = false
            self.apply(reply, quiet: quiet)
        }
    }

    /// Shows a reply. A quiet refresh (the popover's 2 s timer) leaves the table alone when nothing changed, and
    /// never moves the selection or scrolls, so the list doesn't jump while you scroll it or VoiceOver reads it.
    private func apply(_ reply: [String: Any]?, quiet: Bool = false) {
        let selectedID = selectedEntry?.id
        let previous = table.selectedRow >= 0 ? table.selectedRow : nil
        let prefs = reply?["picker"] as? [String: Bool]
        automaticPaste = prefs?["auto"] ?? false
        refreshHint()
        let previewChanged = previewEnabled != (prefs?["preview"] ?? true)
        previewEnabled = prefs?["preview"] ?? true
        suggestion = ClipboardMenu.Suggestion(json: reply?["suggest"])
        let before = (entries, state)
        var fresh: [ClipboardEntry] = []
        var imagesHidden = true
        if reply?["locked"] as? Bool == true {
            expanded = false
            excerpt.stringValue = ""
            excerpt.isHidden = true
            openings += 1
            stack = []
            thumbnailsLoading.removeAll()
            thumbnails.removeAllObjects()
            state = .locked
        } else if let page = ClipboardMenu.page(from: reply) {
            fresh = ClipboardMenu.hiding(pendingDelete?.id, from: page.entries)
            state = page.historyOn ? .ready : .off(page.notice.isEmpty ? "Clipboard history is off." : page.notice)
            skipNotice = page.historyOn ? page.notice : ""
            imagesHidden = page.imagesOn || !page.historyOn
        } else {
            state = .unavailable
        }
        imagesButton.isHidden = imagesHidden
        if quiet, !previewChanged, before.0 == fresh, before.1 == state {
            render()
            return
        }
        entries = fresh
        if let id = arrowedID, !entries.contains(where: { $0.id == id }) { arrowedID = nil }
        table.reloadData()
        if quiet {
            // Keep the same clip highlighted if it is still there; never pick one or scroll for the person.
            if let id = selectedID, let row = entries.firstIndex(where: { $0.id == id }) {
                table.selectRowIndexes([row], byExtendingSelection: false)
            }
        } else if let row = ClipboardMenu.reselect(selectedID, previous: previous ?? 0, in: entries) {
            select(row)
        }
        render()
    }

    private func updateExcerpt() {
        excerpt.isHidden = !expanded || selectedEntry == nil
        guard !excerpt.isHidden, let entry = selectedEntry else { excerpt.stringValue = ""; return }
        excerpt.stringValue = String((entry.imageText.isEmpty ? entry.text : entry.imageText).prefix(1024))
    }

    func tableViewSelectionDidChange(_ notification: Notification) { updateExcerpt() }

    private func render() {
        updateExcerpt()
        let rows = entries.indices.reduce(CGFloat(0)) { $0 + rowHeight($1) + table.intercellSpacing.height }
        scrollHeight.constant = min(max(rows, 0) + (entries.isEmpty ? 0 : 6), max(64, maxListHeight - (excerpt.isHidden ? 0 : 84)))
        scroll.isHidden = entries.isEmpty
        suggestLabel.stringValue = suggestion?.question ?? ""
        suggestLabel.isHidden = suggestion == nil || !query.isEmpty
        suggestRow.isHidden = suggestLabel.isHidden
        hint.isHidden = entries.isEmpty && !(onAsk != nil && !query.isEmpty)
        refreshHint()
        messageButton.isHidden = true
        switch state {
        case .loading:
            message.stringValue = "Loading clipboard history…"
        case .locked:
            message.stringValue = "Capy Space is locked. Unlock it to see your clipboard history."
            messageButton.title = "Unlock…"
            messageButton.isHidden = false
        case .off(let reason):
            message.stringValue = reason
            messageButton.title = "Clipboard settings…"
            messageButton.isHidden = false
        case .unavailable:
            message.stringValue = "Clipboard history isn’t available until the Capy Space service is running."
        case .ready:
            message.stringValue = entries.isEmpty
                ? (query.isEmpty ? "Copy something and it shows up here." : "No clips match “\(ClipboardMenu.preview(query, limit: 40))”.")
                : ""
            if query.isEmpty, !skipNotice.isEmpty {
                message.stringValue = message.stringValue.isEmpty ? skipNotice : message.stringValue + "\n" + skipNotice
            }
        }
        if !note.isEmpty, Date() < noteUntil { message.stringValue = note }
        undoButton.isHidden = pendingDelete == nil || note.isEmpty || message.stringValue != note
        message.isHidden = message.stringValue.isEmpty
        onResize?()
    }

    /// A short note under the list (a failed copy, why paste needs Accessibility), kept for `seconds` even while
    /// the list refreshes, then the list's own message comes back.
    func show(note text: String, seconds: TimeInterval = 7) {
        note = text
        noteUntil = Date().addingTimeInterval(seconds)
        noteTimer?.invalidate()
        noteTimer = Timer.scheduledTimer(withTimeInterval: seconds, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.clearNote(); self?.render() }
        }
        render()
        NSAccessibility.post(element: message, notification: .announcementRequested,
                             userInfo: [.announcement: text, .priority: NSAccessibilityPriorityLevel.high.rawValue])
    }

    private func clearNote() {
        note = ""
        noteUntil = .distantPast
        noteTimer?.invalidate()
        noteTimer = nil
    }

    /// The hint under the list follows what Return does now.
    private func refreshHint() {
        guard stack.isEmpty else { return }  // refreshStack writes the paste stack's hint
        if onAsk != nil, !query.trimmingCharacters(in: .whitespaces).isEmpty, arrowedID == nil {
            hint.stringValue = entries.isEmpty ? "↩ Quick Ask" : "↩ Quick Ask    ↓ Choose a clip    ⌘1 Paste"
        } else {
            hint.stringValue = automaticPaste ? "↩ Paste    ⌥↩ Copy    ⇧ Plain    ⌥P Pin    ⌥F Fix…" : Self.defaultHint
        }
    }

    // MARK: Table

    func numberOfRows(in tableView: NSTableView) -> Int { entries.count }

    func tableView(_ tableView: NSTableView, heightOfRow row: Int) -> CGFloat { rowHeight(row) }

    private func rowHeight(_ row: Int) -> CGFloat {
        entries.indices.contains(row) && entries[row].kind == .image ? 58 : 38
    }

    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row: Int) -> NSView? {
        guard entries.indices.contains(row) else { return nil }
        let cell = tableView.makeView(withIdentifier: ClipboardRowView.identifier, owner: self) as? ClipboardRowView
            ?? ClipboardRowView()
        let entry = entries[row]
        cell.toolTip = previewEnabled && entry.kind != .image ? String(entry.text.prefix(1024)) : nil
        let label = entry.pinKey.map { "⌥⇧" + $0.uppercased() } ?? ClipboardMenu.shortcutLabel(row: row)
        cell.show(entry, shortcut: label, thumbnail: thumbnail(for: entry),
                  stacked: stack.firstIndex(of: entry.id).map { $0 + 1 })
        return cell
    }

    private func thumbnail(for entry: ClipboardEntry) -> NSImage? {
        guard entry.kind == .image else { return nil }
        if let image = thumbnails.object(forKey: NSNumber(value: entry.id)) { return image }
        guard !thumbnailsLoading.contains(entry.id) else { return nil }
        thumbnailsLoading.insert(entry.id)
        let request = openings
        Task { [weak self, client] in
            let data = await client.fetchData(ClipboardMenu.imagePath(entry.id))
            let small = await Task.detached(priority: .userInitiated) { data.flatMap(ClipboardMenuView.downscaled) }.value
            guard let self, request == self.openings else { return }
            self.thumbnailsLoading.remove(entry.id)
            guard self.entries.contains(where: { $0.id == entry.id }) else { return }
            guard let small else { return }
            let image = NSImage(cgImage: small, size: NSSize(width: small.width, height: small.height))
            self.thumbnails.setObject(image, forKey: NSNumber(value: entry.id))
            if let row = self.entries.firstIndex(where: { $0.id == entry.id }) {
                self.table.reloadData(forRowIndexes: [row], columnIndexes: [0])
            }
        }
        return nil
    }

    /// A small copy of the image for the row, so a large screenshot isn't kept or redrawn at full size.
    nonisolated private static func downscaled(_ data: Data) -> CGImage? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                        kCGImageSourceThumbnailMaxPixelSize: 192,
                                        kCGImageSourceCreateThumbnailWithTransform: true]
        return CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
    }

    private var selectedEntry: ClipboardEntry? {
        entries.indices.contains(table.selectedRow) ? entries[table.selectedRow] : nil
    }

    private func select(_ row: Int) {
        table.selectRowIndexes([row], byExtendingSelection: false)
        table.scrollRowToVisible(row)
    }

    /// ↑↓ chose a row: remember it as the keyboard's, and have VoiceOver read it (focus stays in the field).
    private func arrow(to row: Int) {
        guard entries.indices.contains(row) else { return }
        select(row)
        arrowedID = entries[row].id
        refreshHint()
        NSAccessibility.post(element: table, notification: .selectedRowsChanged)
        let label = (ClipboardMenu.shortcutLabel(row: row).map { "\($0), " } ?? "") + entries[row].accessibilityLabel()
        NSAccessibility.post(element: table, notification: .announcementRequested,
                             userInfo: [.announcement: label, .priority: NSAccessibilityPriorityLevel.high.rawValue])
    }

    private var arrowedRow: Int? { arrowedID.flatMap { id in entries.firstIndex { $0.id == id } } }

    @objc private func rowClicked() {
        let row = table.clickedRow
        guard entries.indices.contains(row) else { return }
        let flags = NSApp.currentEvent?.modifierFlags ?? []
        pick(row: row, ClipboardMenu.pick(option: flags.contains(.option) != automaticPaste, shift: flags.contains(.shift)))
    }

    // MARK: Keys

    func controlTextDidChange(_ obj: Notification) {
        searchWork?.cancel()
        arrowedID = nil
        refreshHint()
        onQueryChange?()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                self?.table.deselectAll(nil)
                self?.reload()
            }
        }
        searchWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12, execute: work)
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
        let flags = NSApp.currentEvent?.modifierFlags ?? []
        switch selector {
        case #selector(NSResponder.moveDown(_:)):
            if let row = ClipboardMenu.move(table.selectedRow >= 0 ? table.selectedRow : nil, by: 1, count: entries.count) { arrow(to: row) }
            return true
        case #selector(NSResponder.moveUp(_:)):
            if let row = ClipboardMenu.move(table.selectedRow >= 0 ? table.selectedRow : nil, by: -1, count: entries.count) { arrow(to: row) }
            return true
        case #selector(NSResponder.insertNewline(_:)), #selector(NSResponder.insertNewlineIgnoringFieldEditor(_:)):
            switch ClipboardMenu.returnAction(query: query, arrowed: arrowedRow, count: entries.count, asks: onAsk != nil) {
            case .pick(let row):
                pick(row: row, ClipboardMenu.pick(option: flags.contains(.option) != automaticPaste, shift: flags.contains(.shift)))
            case .ask(let text):
                onAsk?(text)
            case .nothing:
                break
            }
            return true
        case #selector(NSResponder.cancelOperation(_:)):
            if !query.isEmpty {
                guard !(control is NSSearchField) else { return false }  // a search field clears itself first
                field.stringValue = ""
                controlTextDidChange(Notification(name: NSControl.textDidChangeNotification, object: field))
                return true
            }
            onCancel?()
            return true
        case #selector(NSResponder.deleteWordBackward(_:)) where query.isEmpty && flags.contains(.option):
            // Only the clip chosen with the arrow keys: the pointer resting on a row must not decide what goes.
            if let row = arrowedRow { delete(entries[row]) } else { NSSound.beep() }
            return true
        default:
            return false
        }
    }

    /// Key presses the popover routes here before the search field sees them: ⌘1–⌘9 and ⌥ with a letter.
    func handleKeyEquivalent(_ event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags == .control, event.keyCode == 49, selectedEntry != nil {
            expanded.toggle()
            render()
            return true
        }
        if flags == [.option, .shift], let key = event.characters(byApplyingModifiers: [])?.lowercased(),
           let row = entries.firstIndex(where: { $0.pinKey == key }) {
            pick(row: row, .init(paste: true, plain: false))
            return true
        }
        if flags.contains(.command), !flags.contains(.control),
           let row = ClipboardMenu.shortcutRow(for: event.charactersIgnoringModifiers, count: entries.count) {
            pick(row: row, ClipboardMenu.numberPick(shift: flags.contains(.shift)))
            return true
        }
        if flags == .option, event.charactersIgnoringModifiers?.lowercased() == "s", let entry = selectedEntry {
            toggleStack(entry)
            return true
        }
        if flags == .option, event.charactersIgnoringModifiers?.lowercased() == "f", let entry = selectedEntry {
            fix(entry)
            return true
        }
        if flags == .option, event.charactersIgnoringModifiers?.lowercased() == "n", let entry = selectedEntry {
            keepAsSnippet(entry)
            return true
        }
        if flags == .option, event.charactersIgnoringModifiers?.lowercased() == "p", let entry = selectedEntry {
            pin(entry)
            return true
        }
        return false
    }

    // MARK: Commands

    private func pick(row: Int, _ choice: ClipboardMenu.Pick) {
        guard !busy, entries.indices.contains(row) else { return }
        busy = true
        select(row)
        let entry = entries[row]
        client.call(ClipboardMenu.copyPath(entry.id), body: ["plain": choice.plain], includeErrors: true) { [weak self] reply in
            guard let self else { return }
            self.busy = false
            if reply?["ok"] as? Bool == true {
                self.onPicked?(choice)
            } else if reply?["locked"] as? Bool == true {
                self.apply(reply)
            } else {
                self.show(note: reply?["error"] as? String ?? "Capy Space couldn’t copy that clip. Try again.")
            }
        }
    }

    private func fix(_ entry: ClipboardEntry) {
        guard let text = entry.words else { show(note: "That clip has no text to work with."); return }
        onFix?(text)
    }

    /// Capy picks the trigger; the note says what to type. It can be renamed on the Snippets page.
    private func keepAsSnippet(_ entry: ClipboardEntry) {
        guard let text = entry.words else { show(note: "That clip has no text to work with."); return }
        saveSnippet(text)
    }

    @objc private func acceptSuggestion() {
        guard let text = suggestion?.text else { return }
        suggestion = nil
        saveSnippet(text)
    }

    @objc private func declineSuggestion() {
        guard let id = suggestion?.id else { return }
        suggestion = nil
        render()
        client.call(ClipboardMenu.declineSnippetPath(id), body: [:], includeErrors: true) { [weak self] _ in self?.reload(quiet: true) }
    }

    private func saveSnippet(_ text: String) {
        guard !busy else { return }
        busy = true
        client.call("/api/snippets/quick", body: ["text": text], includeErrors: true) { [weak self] reply in
            guard let self else { return }
            self.busy = false
            if reply?["locked"] as? Bool == true { self.apply(reply) } else {
                self.show(note: ClipboardMenu.snippetNote(from: reply))
            }
        }
    }

    private func pin(_ entry: ClipboardEntry) {
        guard !busy else { return }
        busy = true
        client.call(ClipboardMenu.pinPath(entry.id), body: ["pinned": !entry.pinned], includeErrors: true) { [weak self] reply in
            guard let self else { return }
            self.busy = false
            if reply?["ok"] as? Bool != true {
                self.show(note: reply?["error"] as? String ?? "Capy Space couldn’t change that pin.")
            }
            self.reload()
        }
    }

    /// Hides the clip at once and offers Undo; the store forgets it when Undo goes away (after a few seconds, the
    /// next delete, or when the popover closes).
    private func delete(_ entry: ClipboardEntry) {
        guard !busy else { return }
        commitDelete()
        pendingDelete = entry
        let row = entries.firstIndex(of: entry)
        entries = ClipboardMenu.hiding(entry.id, from: entries)
        if arrowedID == entry.id { arrowedID = nil }
        table.reloadData()
        if let row, !entries.isEmpty {
            let next = min(row, entries.count - 1)
            select(next)
            arrowedID = entries[next].id
        }
        show(note: "Deleted “\(ClipboardMenu.preview(entry.title, limit: 40))”.", seconds: 6)
        deleteTimer = Timer.scheduledTimer(withTimeInterval: 6, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.commitDelete() }
        }
    }

    @objc private func undoDelete() {
        guard pendingDelete != nil else { return }
        deleteTimer?.invalidate()
        deleteTimer = nil
        pendingDelete = nil
        clearNote()
        reload()
        NSAccessibility.post(element: table, notification: .announcementRequested,
                             userInfo: [.announcement: "Clip restored", .priority: NSAccessibilityPriorityLevel.high.rawValue])
    }

    private func commitDelete() {
        deleteTimer?.invalidate()
        deleteTimer = nil
        guard let entry = pendingDelete else { return }
        pendingDelete = nil
        let opening = openings
        client.call(ClipboardMenu.deletePath(entry.id), body: [:], includeErrors: true) { [weak self] reply in
            // Nothing to say once the popover closed (its list is forgotten), or when the delete went through.
            guard let self, opening == self.openings, reply?["ok"] as? Bool != true else { return }
            self.show(note: reply?["error"] as? String ?? "Capy Space couldn’t delete that clip.")
            self.reload()
        }
        if note.hasPrefix("Deleted") { clearNote() }
        render()
    }

    private func toggleStack(_ entry: ClipboardEntry) {
        let ids = ClipboardMenu.toggled(stack, entry.id)
        stack = ids  // show it now, so a quick second ⌥S builds on this change rather than on a reply in flight
        refreshStack()
        client.call(ClipboardMenu.stackPath, body: ["ids": ids], includeErrors: true) { [weak self] reply in
            guard let self else { return }
            guard let saved = ClipboardMenu.stackIDs(from: reply) else {
                self.show(note: reply?["error"] as? String ?? "Capy Space couldn’t change the paste stack.")
                return
            }
            self.stack = saved
            self.refreshStack()
        }
    }

    /// Redraws the stack numbers on the rows and says how to paste the next clip.
    private func refreshStack() {
        if !entries.isEmpty { table.reloadData(forRowIndexes: IndexSet(entries.indices), columnIndexes: [0]) }
        if stack.isEmpty {
            refreshHint()
        } else if let key = pasteNextLabel?() {
            hint.stringValue = "Paste stack: \(stack.count)    \(key) pastes the next    ⌥S Remove"
        } else {
            hint.stringValue = "Paste stack: \(stack.count). Turn on Paste next in Settings › Toolbox."
        }
    }

    @objc private func openClipboard() { open?("clipboard") }

    // MARK: Context menu

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let row = table.clickedRow
        guard entries.indices.contains(row) else { return }
        let entry = entries[row]
        func add(_ title: String, _ action: Selector) {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
            item.target = self
            item.tag = row
            menu.addItem(item)
        }
        add("Copy", #selector(menuCopy(_:)))
        if !entry.imageText.isEmpty { add("Copy Image Text", #selector(copyImageText(_:))) }
        add(expanded ? "Hide Preview" : "Show Preview  ⌃Space", #selector(menuPreview(_:)))
        add("Paste", #selector(menuPaste(_:)))
        if entry.kind != .image && entry.kind != .files { add("Paste as Plain Text", #selector(menuPastePlain(_:))) }
        if entry.words != nil {
            menu.addItem(.separator())
            add("Fix, Translate or Summarize…  ⌥F", #selector(menuFix(_:)))
            add("Make a Snippet  ⌥N", #selector(menuSnippet(_:)))
        }
        menu.addItem(.separator())
        add(entry.pinned ? "Unpin" : "Pin", #selector(menuPin(_:)))
        add(stack.contains(entry.id) ? "Remove from Paste Stack" : "Add to Paste Stack", #selector(menuStack(_:)))
        add("Delete", #selector(menuDelete(_:)))
        menu.addItem(.separator())
        add("Open Clipboard in Capy Space", #selector(menuOpen(_:)))
    }

    @objc private func menuPreview(_ item: NSMenuItem) {
        guard entries.indices.contains(item.tag) else { return }
        select(item.tag)
        expanded.toggle()
        render()
    }

    @objc private func copyImageText(_ item: NSMenuItem) {
        guard !busy, entries.indices.contains(item.tag), !entries[item.tag].imageText.isEmpty else { return }
        busy = true
        client.call("/api/clips/\(entries[item.tag].id)/copy-ocr", body: [:], includeErrors: true) { [weak self] reply in
            guard let self else { return }
            self.busy = false
            if reply?["locked"] as? Bool == true { self.apply(reply) }
            else if reply?["ok"] as? Bool == true { self.onPicked?(.init(paste: false, plain: true)) }
            else { self.show(note: "Couldn’t copy image text.") }
        }
    }

    @objc private func menuCopy(_ item: NSMenuItem) { pick(row: item.tag, .init(paste: false, plain: false)) }
    @objc private func menuPaste(_ item: NSMenuItem) { pick(row: item.tag, .init(paste: true, plain: false)) }
    @objc private func menuPastePlain(_ item: NSMenuItem) { pick(row: item.tag, .init(paste: true, plain: true)) }
    @objc private func menuFix(_ item: NSMenuItem) { if entries.indices.contains(item.tag) { fix(entries[item.tag]) } }
    @objc private func menuSnippet(_ item: NSMenuItem) { if entries.indices.contains(item.tag) { keepAsSnippet(entries[item.tag]) } }
    @objc private func menuPin(_ item: NSMenuItem) { if entries.indices.contains(item.tag) { pin(entries[item.tag]) } }
    @objc private func menuDelete(_ item: NSMenuItem) { if entries.indices.contains(item.tag) { delete(entries[item.tag]) } }
    @objc private func menuOpen(_ item: NSMenuItem) { openClipboard() }
    @objc private func menuStack(_ item: NSMenuItem) { if entries.indices.contains(item.tag) { toggleStack(entries[item.tag]) } }
}

/// Highlights the row under the pointer, so the list reads like a menu.
private final class ClipboardTableView: NSTableView {
    private var tracking: NSTrackingArea?

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let tracking { removeTrackingArea(tracking) }
        let area = NSTrackingArea(rect: bounds, options: [.mouseMoved, .activeAlways, .inVisibleRect], owner: self)
        addTrackingArea(area)
        tracking = area
    }

    override func mouseMoved(with event: NSEvent) {
        super.mouseMoved(with: event)
        let row = self.row(at: convert(event.locationInWindow, from: nil))
        if row >= 0, row != selectedRow { selectRowIndexes([row], byExtendingSelection: false) }
    }
}

/// One clip: a symbol or thumbnail, the clip's first line, where and when it came from, and its ⌘ shortcut.
private final class ClipboardRowView: NSTableCellView {
    static let identifier = NSUserInterfaceItemIdentifier("ClipboardRow")

    private let icon = NSImageView()
    private let title = NSTextField(labelWithString: "")
    private let detail = NSTextField(labelWithString: "")
    private let shortcut = NSTextField(labelWithString: "")
    private var iconWidth: NSLayoutConstraint!
    private var iconHeight: NSLayoutConstraint!

    init() {
        super.init(frame: .zero)
        identifier = Self.identifier
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.wantsLayer = true
        icon.layer?.cornerRadius = 4
        icon.layer?.masksToBounds = true
        icon.contentTintColor = .secondaryLabelColor
        title.font = .systemFont(ofSize: CapyDesign.TextSize.label)
        title.lineBreakMode = .byTruncatingTail
        title.cell?.truncatesLastVisibleLine = true
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        detail.font = .systemFont(ofSize: CapyDesign.TextSize.caption)
        detail.textColor = .secondaryLabelColor
        detail.lineBreakMode = .byTruncatingTail
        detail.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        shortcut.font = .monospacedDigitSystemFont(ofSize: 11, weight: .regular)
        shortcut.textColor = .tertiaryLabelColor
        shortcut.setContentHuggingPriority(.required, for: .horizontal)
        shortcut.setContentCompressionResistancePriority(.required, for: .horizontal)
        textField = title
        imageView = icon

        let text = NSStackView(views: [title, detail])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 1
        let row = NSStackView(views: [icon, text, shortcut])
        row.alignment = .centerY
        row.spacing = CapyDesign.Space.md
        addSubview(row)
        row.translatesAutoresizingMaskIntoConstraints = false
        iconWidth = icon.widthAnchor.constraint(equalToConstant: 18)
        iconHeight = icon.heightAnchor.constraint(equalToConstant: 18)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 4),
            row.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -4),
            row.centerYAnchor.constraint(equalTo: centerYAnchor),
            iconWidth, iconHeight,
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    func show(_ entry: ClipboardEntry, shortcut label: String?, thumbnail: NSImage?, stacked: Int? = nil) {
        title.stringValue = entry.imageText.isEmpty ? (entry.title.isEmpty ? " " : entry.title)
            : String(entry.imageText.prefix(90)).replacingOccurrences(of: "\n", with: " ")
        var parts: [String] = []
        if let stacked { parts.append("Paste stack \(stacked)") }
        if entry.pinned { parts.append("Pinned") }
        if !entry.app.isEmpty { parts.append(entry.app) }
        parts.append(ClipboardMenu.age(of: entry.date))
        detail.stringValue = parts.joined(separator: " · ")
        shortcut.stringValue = label ?? ""
        shortcut.isHidden = label == nil
        if entry.kind == .image {
            iconWidth.constant = 72
            iconHeight.constant = 46
            icon.image = thumbnail ?? NSImage(systemSymbolName: "photo", accessibilityDescription: nil)
            icon.layer?.borderWidth = thumbnail == nil ? 0 : 0.5
            icon.layer?.borderColor = NSColor.separatorColor.cgColor
        } else {
            iconWidth.constant = 18
            iconHeight.constant = 18
            icon.layer?.borderWidth = 0
            let symbol: String
            switch entry.kind {
            case .files: symbol = "doc.on.doc"
            case .rich: symbol = "doc.richtext"
            default: symbol = entry.pinned ? "pin.fill" : "doc.plaintext"
            }
            icon.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
        }
        setAccessibilityLabel((stacked.map { "Paste stack \($0), " } ?? "") + entry.accessibilityLabel())
    }
}
