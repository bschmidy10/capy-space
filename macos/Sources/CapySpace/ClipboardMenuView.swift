import AppKit
import ImageIO
import CapyCore

/// The clipboard list at the top of the menu-bar popover: a search field and Capy's clipboard history (text, files
/// and images, pins first, then newest first), all from the same store as the Clipboard page. Type to search;
/// ↑↓ choose; Return copies; ⌥Return copies and pastes into the app you were in; ⇧ copies as plain text; ⌘1–⌘9 paste
/// the first nine; ⌥P pins; ⌥S adds a clip to the paste stack (Paste next pastes them one by one); ⌥⌫ in an empty
/// search deletes. Right-click a row for the same commands.
///
/// Copying goes through the server (/api/clips/<id>/copy) like the Clipboard page, so locks, the privacy rules and
/// "copy moves the clip to the top" all stay in one place.
@MainActor
final class ClipboardMenuView: NSView, NSTableViewDataSource, NSTableViewDelegate, NSSearchFieldDelegate, NSMenuDelegate {
    private let client: HubClient
    let searchField = NSSearchField()
    private let table = ClipboardTableView()
    private let scroll = NSScrollView()
    private let message = NSTextField(wrappingLabelWithString: "")
    private let messageButton = NSButton(title: "", target: nil, action: nil)
    private let hint = NSTextField(labelWithString: ClipboardMenuView.defaultHint)
    private static let defaultHint = "↩ Copy    ⌘1 Paste    ⇧ Plain    ⌥P Pin    ⌥S Stack"
    private let imagesButton = NSButton(title: "Copied images aren’t saved. Turn on in Clipboard settings…", target: nil, action: nil)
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

    private enum State: Equatable { case loading, ready, locked, off(String), unavailable }

    /// A clip was copied; `paste` asks for it to be pasted into the app that was in front.
    var onPicked: ((ClipboardMenu.Pick) -> Void)?
    /// Opens Capy Space on a page ("clipboard").
    var open: ((String) -> Void)?
    /// Escape in an empty search: close the popover.
    var onCancel: (() -> Void)?
    /// The view's height changed (the popover follows it).
    var onResize: (() -> Void)?

    var query: String { searchField.stringValue }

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

        message.font = .systemFont(ofSize: 12)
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
        imagesButton.font = .systemFont(ofSize: 11)
        imagesButton.contentTintColor = .linkColor
        imagesButton.isHidden = true

        let stack = NSStackView(views: [searchField, scroll, message, messageButton, hint, imagesButton])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6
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
            message.widthAnchor.constraint(equalTo: stack.widthAnchor),
            scrollHeight,
        ])
        render()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    // MARK: Loading

    /// The popover opened: start from an empty search at the newest clip.
    func reset() {
        searchWork?.cancel()
        searchField.stringValue = ""
        table.deselectAll(nil)
        busy = false
        if entries.isEmpty { state = .loading }
        render()
        reload()
        client.call(ClipboardMenu.stackPath) { [weak self] reply in
            guard let self, let ids = ClipboardMenu.stackIDs(from: reply) else { return }
            self.stack = ids
            self.refreshStack()
        }
    }

    /// The popover closed: forget the clips so nothing private lingers in memory.
    func clear() {
        generation += 1
        loading = false
        searchWork?.cancel()
        entries = []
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
            self.apply(reply)
        }
    }

    private func apply(_ reply: [String: Any]?) {
        let selectedID = selectedEntry?.id
        let previous = table.selectedRow >= 0 ? table.selectedRow : nil
        imagesButton.isHidden = true
        if reply?["locked"] as? Bool == true {
            entries = []
            state = .locked
        } else if let page = ClipboardMenu.page(from: reply) {
            entries = page.entries
            state = page.historyOn ? .ready : .off(page.notice.isEmpty ? "Clipboard history is off." : page.notice)
            skipNotice = page.historyOn ? page.notice : ""
            imagesButton.isHidden = page.imagesOn || !page.historyOn
        } else {
            entries = []
            state = .unavailable
        }
        table.reloadData()
        if let row = ClipboardMenu.reselect(selectedID, previous: previous ?? 0, in: entries) {
            select(row)
        }
        render()
    }

    private func render() {
        let rows = entries.indices.reduce(CGFloat(0)) { $0 + rowHeight($1) + table.intercellSpacing.height }
        scrollHeight.constant = min(max(rows, 0) + (entries.isEmpty ? 0 : 6), maxListHeight)
        scroll.isHidden = entries.isEmpty
        hint.isHidden = entries.isEmpty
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
        message.isHidden = message.stringValue.isEmpty
        onResize?()
    }

    /// A short note under the list (a failed copy, or why paste needs Accessibility), cleared by the next reload.
    func show(note: String) {
        message.stringValue = note
        message.isHidden = note.isEmpty
        onResize?()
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
        cell.show(entry, shortcut: ClipboardMenu.shortcutLabel(row: row), thumbnail: thumbnail(for: entry),
                  stacked: stack.firstIndex(of: entry.id).map { $0 + 1 })
        return cell
    }

    private func thumbnail(for entry: ClipboardEntry) -> NSImage? {
        guard entry.kind == .image else { return nil }
        if let image = thumbnails.object(forKey: NSNumber(value: entry.id)) { return image }
        guard !thumbnailsLoading.contains(entry.id) else { return nil }
        thumbnailsLoading.insert(entry.id)
        let request = generation
        Task { [weak self, client] in
            let data = await client.fetchData(ClipboardMenu.imagePath(entry.id))
            let small = await Task.detached(priority: .userInitiated) { data.flatMap(ClipboardMenuView.downscaled) }.value
            guard let self, request == self.generation else { return }
            self.thumbnailsLoading.remove(entry.id)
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

    @objc private func rowClicked() {
        let row = table.clickedRow
        guard entries.indices.contains(row) else { return }
        let flags = NSApp.currentEvent?.modifierFlags ?? []
        pick(row: row, ClipboardMenu.pick(option: flags.contains(.option), shift: flags.contains(.shift)))
    }

    // MARK: Keys

    func controlTextDidChange(_ obj: Notification) {
        searchWork?.cancel()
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
            if let row = ClipboardMenu.move(table.selectedRow >= 0 ? table.selectedRow : nil, by: 1, count: entries.count) { select(row) }
            return true
        case #selector(NSResponder.moveUp(_:)):
            if let row = ClipboardMenu.move(table.selectedRow >= 0 ? table.selectedRow : nil, by: -1, count: entries.count) { select(row) }
            return true
        case #selector(NSResponder.insertNewline(_:)), #selector(NSResponder.insertNewlineIgnoringFieldEditor(_:)):
            let row = table.selectedRow >= 0 ? table.selectedRow : 0
            if entries.indices.contains(row) {
                pick(row: row, ClipboardMenu.pick(option: flags.contains(.option), shift: flags.contains(.shift)))
            }
            return true
        case #selector(NSResponder.cancelOperation(_:)):
            guard query.isEmpty else { return false }  // the search field clears itself first
            onCancel?()
            return true
        case #selector(NSResponder.deleteWordBackward(_:)) where query.isEmpty && flags.contains(.option):
            if let entry = selectedEntry { delete(entry) }
            return true
        default:
            return false
        }
    }

    /// Key presses the popover routes here before the search field sees them: ⌘1–⌘9 and ⌥P.
    func handleKeyEquivalent(_ event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags.contains(.command), !flags.contains(.control),
           let row = ClipboardMenu.shortcutRow(for: event.charactersIgnoringModifiers, count: entries.count) {
            pick(row: row, ClipboardMenu.numberPick(shift: flags.contains(.shift)))
            return true
        }
        if flags == .option, event.charactersIgnoringModifiers?.lowercased() == "s", let entry = selectedEntry {
            toggleStack(entry)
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

    private func delete(_ entry: ClipboardEntry) {
        guard !busy else { return }
        busy = true
        client.call(ClipboardMenu.deletePath(entry.id), body: [:], includeErrors: true) { [weak self] reply in
            guard let self else { return }
            self.busy = false
            if reply?["ok"] as? Bool != true {
                self.show(note: reply?["error"] as? String ?? "Capy Space couldn’t delete that clip.")
            }
            self.reload()
        }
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
            hint.stringValue = Self.defaultHint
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
        add("Paste", #selector(menuPaste(_:)))
        if entry.kind != .image && entry.kind != .files { add("Paste as Plain Text", #selector(menuPastePlain(_:))) }
        menu.addItem(.separator())
        add(entry.pinned ? "Unpin" : "Pin", #selector(menuPin(_:)))
        add(stack.contains(entry.id) ? "Remove from Paste Stack" : "Add to Paste Stack", #selector(menuStack(_:)))
        add("Delete", #selector(menuDelete(_:)))
        menu.addItem(.separator())
        add("Open Clipboard in Capy Space", #selector(menuOpen(_:)))
    }

    @objc private func menuCopy(_ item: NSMenuItem) { pick(row: item.tag, .init(paste: false, plain: false)) }
    @objc private func menuPaste(_ item: NSMenuItem) { pick(row: item.tag, .init(paste: true, plain: false)) }
    @objc private func menuPastePlain(_ item: NSMenuItem) { pick(row: item.tag, .init(paste: true, plain: true)) }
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
        title.font = .systemFont(ofSize: 13)
        title.lineBreakMode = .byTruncatingTail
        title.cell?.truncatesLastVisibleLine = true
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        detail.font = .systemFont(ofSize: 11)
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
        row.spacing = 8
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
        title.stringValue = entry.title.isEmpty ? " " : entry.title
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
