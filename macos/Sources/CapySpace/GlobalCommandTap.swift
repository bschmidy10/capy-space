import AppKit
import ApplicationServices
import CapyCore
import Carbon.HIToolbox

/// Observes events without consuming them. Ordinary key and mouse events only
/// cancel a pending gesture; their values are never read or stored.
@MainActor
final class GlobalCommandTap {
    static var isPermitted: Bool { AXIsProcessTrusted() }

    private let action: () -> Void
    private var gesture = CommandTapGesture()
    private var globalMonitor: Any?
    private var localMonitor: Any?

    init?(action: @escaping () -> Void) {
        guard Self.isPermitted else { return nil }
        self.action = action
        let events: NSEvent.EventTypeMask = [
            .flagsChanged, .keyDown, .keyUp, .leftMouseDown, .rightMouseDown, .otherMouseDown
        ]
        globalMonitor = NSEvent.addGlobalMonitorForEvents(matching: events) { [weak self] event in
            self?.observe(event)
        }
        guard globalMonitor != nil else { return nil }
        localMonitor = NSEvent.addLocalMonitorForEvents(matching: events) { [weak self] event in
            self?.observe(event)
            return event
        }
        guard localMonitor != nil else { return nil }
    }

    private func observe(_ event: NSEvent) {
        guard event.type == .flagsChanged else {
            gesture.interrupt()
            return
        }
        let side: CommandTapGesture.Side
        switch Int(event.keyCode) {
        case kVK_Command: side = .left
        case kVK_RightCommand: side = .right
        default:
            gesture.interrupt()
            return
        }
        // Secure input may withhold the key events that would cancel a chord.
        if IsSecureEventInputEnabled() {
            gesture = CommandTapGesture()
            return
        }
        let flags = event.modifierFlags
        let extra = flags.intersection([.shift, .control, .option, .function])
        if gesture.commandChanged(side: side, held: flags.contains(.command),
                                  modifiersPresent: !extra.isEmpty, at: event.timestamp) {
            action()
        }
    }

    deinit {
        if let globalMonitor { NSEvent.removeMonitor(globalMonitor) }
        if let localMonitor { NSEvent.removeMonitor(localMonitor) }
    }
}
