import AppKit
import CapyCore

/// The menu-bar icon as a quiet live status: Capy with one small badge when something is going on in the background.
/// A reply that finished after Ask Capy closed (accent dot; clicking the icon opens it), a reply still being written or
/// Click to Do reading the screen (accent ring), meeting notes being taken (red dot), and screen history paused (grey
/// dot, orange when Screen Recording access is missing). The tooltip and VoiceOver label say which.
///
/// Cost: the badge is drawn only when the state changes; nothing animates. The one timer checks every 15 seconds that
/// meeting notes are still running, and only while the notes badge is on.
@MainActor
final class MenuBarIcon {
    private static let size = NSSize(width: 18, height: 18)
    private static let badge: CGFloat = 7.5

    weak var button: NSStatusBarButton? { didSet { render(force: true) } }
    /// Whether Ask Capy is on screen and in front (then it already shows the answer).
    var askOnScreen: (() -> Bool)?
    /// Asks the server whether meeting notes are still being taken.
    var checkRecording: ((@escaping (Bool) -> Void) -> Void)?

    private(set) var model = MenuBarActivityModel()
    /// Starts as the normal icon, like before the service has answered; the starting icon shows once it is known to be down.
    private var serviceUp = true
    private var shown: (up: Bool, activity: MenuBarActivity?)?
    private var notesTimer: Timer?

    // MARK: Events

    func serviceChanged(up: Bool) { serviceUp = up; render() }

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

    /// A click on the icon while a reply is waiting: clears the badge and says so, so the click can open Ask Capy.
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
        let activity = model.current
        updateNotesCheck()
        guard let button else { return }
        if !force, let shown, shown.up == serviceUp, shown.activity == activity { return }
        shown = (serviceUp, activity)

        let base = Bundle.main.image(forResource: serviceUp ? "tray-normal" : "tray-starting")
        base?.size = Self.size
        if let activity {
            button.image = Self.badged(base, activity)
            button.toolTip = "Capy Space — " + activity.summary
            button.setAccessibilityLabel("Capy Space, " + activity.summary)
        } else {
            button.image = base ?? NSImage(systemSymbolName: "pawprint.fill", accessibilityDescription: "Capy Space")
            button.toolTip = "Capy Space"
            button.setAccessibilityLabel("Capy Space")
        }
    }

    /// Capy with a badge in the lower right, cut out of the icon so it reads on any menu bar. Drawn at display time,
    /// so the accent and grey follow the menu bar's appearance and the system accent color.
    private static func badged(_ base: NSImage?, _ activity: MenuBarActivity) -> NSImage {
        let image = NSImage(size: size, flipped: false) { rect in
            base?.draw(in: rect)
            let dot = NSRect(x: rect.maxX - badge, y: rect.minY, width: badge, height: badge)
            guard let context = NSGraphicsContext.current else { return true }
            // A clear ring around the badge, so it doesn't blur into Capy.
            context.saveGraphicsState()
            context.compositingOperation = .clear
            NSBezierPath(ovalIn: dot.insetBy(dx: -1.5, dy: -1.5)).fill()
            context.restoreGraphicsState()
            switch activity {
            case .answering, .clickToDo:
                NSColor.controlAccentColor.setStroke()
                let ring = NSBezierPath(ovalIn: dot.insetBy(dx: 0.9, dy: 0.9))
                ring.lineWidth = 1.6
                ring.stroke()
            case .answerReady:
                NSColor.controlAccentColor.setFill()
                NSBezierPath(ovalIn: dot).fill()
            case .notes:
                NSColor.systemRed.setFill()
                NSBezierPath(ovalIn: dot).fill()
            case .needsPermission:
                NSColor.systemOrange.setFill()
                NSBezierPath(ovalIn: dot).fill()
            case .paused:
                NSColor.secondaryLabelColor.setFill()
                NSBezierPath(ovalIn: dot).fill()
            }
            return true
        }
        image.isTemplate = false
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
