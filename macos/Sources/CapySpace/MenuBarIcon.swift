import AppKit
import CapyCore

/// The menu-bar icon as a quiet live status: Capy as a one-color template image (it follows the menu bar's tint and
/// dims with it), with one small badge when something is going on in the background. Meeting notes being taken (red
/// dot, the cue that audio is recorded, so it wins over everything but Click to Do's few seconds), a reply that
/// finished after Ask Capy closed (accent dot; the popover offers it), a reply still being written or Click to Do
/// reading the screen (accent ring), Screen Recording access missing (orange dot) and screen history paused (grey
/// dot). While the service is starting or down the icon is dimmed. The tooltip and VoiceOver label say which.
///
/// Cost: the badge is drawn only when the state changes; nothing animates. The server pushes every change over the
/// control socket (hubmac.watch_menubar); the one timer checks every 15 seconds that meeting notes are still running,
/// and only while the notes badge is on.
@MainActor
final class MenuBarIcon {
    private static let size = NSSize(width: 18, height: 18)
    private static let badge: CGFloat = 7.5

    weak var button: NSStatusBarButton? { didSet { render(force: true) } }
    /// Whether Ask Capy is on screen and in front (then it already shows the answer).
    var askOnScreen: (() -> Bool)?
    /// Asks the server whether meeting notes are still being taken.
    var checkRecording: ((@escaping (Bool) -> Void) -> Void)?
    /// The state changed (the popover's "Reply ready" row follows it).
    var onChange: (() -> Void)?

    private(set) var model = MenuBarActivityModel()
    private var shown: MenuBarActivityModel?
    private var notesTimer: Timer?

    /// The reply waiting to be read, for the popover's "Reply ready" row; nil when there is none.
    var readyPreview: String? { model.readyPreview }

    // MARK: Events

    /// Starts as the normal icon, like before the service has answered; launch passes `.starting`.
    func serviceChanged(_ state: MenuBarServiceState) { model.serviceChanged(state); render() }

    func answerStarted() {
        model.answer = .streaming
        model.askVisible = askOnScreen?() ?? true
        render()
    }

    func answerFinished(text: String) {
        model.askVisible = askOnScreen?() ?? true
        model.answer = model.askVisible ? .none : .ready(MenuBarActivityModel.preview(text))
        render()
    }

    func answerEnded() { model.answer = .none; render() }

    /// Ask Capy opened or closed: a reply still being written shows (or stops showing) on the icon.
    func askVisibilityChanged() {
        model.askVisible = askOnScreen?() ?? true
        if model.askVisible, case .ready = model.answer { model.answer = .none }
        render()
    }

    /// The popover's "Reply ready — Open" row was used: clears the badge and says whether there was a reply.
    @discardableResult
    func takeReadyAnswer() -> Bool {
        guard case .ready = model.answer else { return false }
        model.answer = .none
        render()
        return true
    }

    func clickToDoReading(_ reading: Bool) { model.clickToDoReading = reading; render() }

    func notesStarted() { model.notes = true; render() }
    func notesEnded() { model.notes = false; render() }

    func history(paused: Bool, needsPermission: Bool) {
        model.historyPaused = paused
        model.needsPermission = needsPermission
        render()
    }

    // MARK: Drawing

    private func render(force: Bool = false) {
        updateNotesCheck()
        let changed = shown != model
        if changed { onChange?() }
        guard let button else { return }
        if !force, !changed { return }
        shown = model

        let activity = model.current
        let base = Self.baseImage()
        let dimmed = model.service != .up
        if let activity {
            button.image = Self.badged(base, activity, dimmed: dimmed)
            button.appearsDisabled = false  // the badge keeps its color; the drawing dims Capy itself
        } else {
            button.image = base
            button.appearsDisabled = dimmed
        }
        button.toolTip = model.tooltip
        button.setAccessibilityLabel(model.accessibilityLabel)
    }

    /// Capy as a template image (tools/menubar_template.py), or a paw print if the resource is missing.
    private static func baseImage() -> NSImage {
        let image = Bundle.main.image(forResource: "menubar-template")
            ?? NSImage(systemSymbolName: "pawprint.fill", accessibilityDescription: nil) ?? NSImage(size: size)
        image.size = size
        image.isTemplate = true
        image.accessibilityDescription = "Capy Space"
        return image
    }

    /// Capy in the menu bar's text color with a badge in the lower right, cut out of the icon so it reads on any menu
    /// bar. Drawn at display time, so Capy, the accent and grey follow the menu bar's appearance and the system accent.
    private static func badged(_ base: NSImage, _ activity: MenuBarActivity, dimmed: Bool) -> NSImage {
        let image = NSImage(size: size, flipped: false) { rect in
            guard let context = NSGraphicsContext.current else { return false }
            // The template's shape in the menu bar's label color (a template drawn by hand is plain black).
            context.saveGraphicsState()
            context.cgContext.beginTransparencyLayer(auxiliaryInfo: nil)
            base.draw(in: rect, from: .zero, operation: .sourceOver, fraction: dimmed ? 0.45 : 1)
            NSColor.labelColor.setFill()
            rect.fill(using: .sourceIn)
            context.cgContext.endTransparencyLayer()
            context.restoreGraphicsState()

            let dot = NSRect(x: rect.maxX - badge, y: rect.minY, width: badge, height: badge)
            // A clear ring around the badge, so it doesn't blur into Capy.
            context.saveGraphicsState()
            context.compositingOperation = .clear
            NSBezierPath(ovalIn: dot.insetBy(dx: -1.5, dy: -1.5)).fill()
            context.restoreGraphicsState()
            switch activity.tone {
            case .accentRing:
                NSColor.controlAccentColor.setStroke()
                let ring = NSBezierPath(ovalIn: dot.insetBy(dx: 0.9, dy: 0.9))
                ring.lineWidth = 1.6
                ring.stroke()
            case .accent:
                NSColor.controlAccentColor.setFill()
                NSBezierPath(ovalIn: dot).fill()
            case .recording:
                NSColor.systemRed.setFill()
                NSBezierPath(ovalIn: dot).fill()
            case .warning:
                NSColor.systemOrange.setFill()
                NSBezierPath(ovalIn: dot).fill()
            case .quiet:
                NSColor.secondaryLabelColor.setFill()
                NSBezierPath(ovalIn: dot).fill()
            }
            return true
        }
        image.isTemplate = false
        image.accessibilityDescription = "Capy Space"
        return image
    }

    // MARK: Notes check

    /// Notes can stop from the hub or by themselves without telling the app: check now and then, only while badged.
    private func updateNotesCheck() {
        if model.notes, notesTimer == nil {
            let timer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.checkRecording? { recording in
                        guard let self, !recording, self.model.notes else { return }
                        self.notesEnded()
                    }
                }
            }
            timer.tolerance = 3
            notesTimer = timer
        } else if !model.notes, let timer = notesTimer {
            timer.invalidate()
            notesTimer = nil
        }
    }
}
