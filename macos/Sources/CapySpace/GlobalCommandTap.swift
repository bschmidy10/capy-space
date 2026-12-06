import Carbon.HIToolbox
import CoreGraphics
import Dispatch
import CapyCore

/// Observes events without consuming them. Ordinary key and mouse events only
/// cancel a pending gesture; their values are never read or stored.
@MainActor
final class GlobalCommandTap {
    static var isPermitted: Bool { CGPreflightListenEventAccess() }
    var isActive: Bool { port.map { CGEvent.tapIsEnabled(tap: $0) } ?? false }

    private let action: () -> Void
    private var gesture = CommandTapGesture()
    private var port: CFMachPort?
    private var source: CFRunLoopSource?

    init?(action: @escaping () -> Void) {
        guard Self.isPermitted else { return nil }
        self.action = action
        let events: [CGEventType] = [
            .flagsChanged, .keyDown, .keyUp, .leftMouseDown, .rightMouseDown, .otherMouseDown
        ]
        let mask = events.reduce(CGEventMask(0)) { $0 | (CGEventMask(1) << $1.rawValue) }
        guard let port = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly,
                                           eventsOfInterest: mask, callback: { _, type, event, context in
            if let context {
                let observer = Unmanaged<GlobalCommandTap>.fromOpaque(context).takeUnretainedValue()
                MainActor.assumeIsolated { observer.observe(type, event: event) }
            }
            return Unmanaged.passUnretained(event)
        }, userInfo: Unmanaged.passUnretained(self).toOpaque()) else { return nil }
        self.port = port
        guard let source = CFMachPortCreateRunLoopSource(nil, port, 0) else { return nil }
        self.source = source
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
    }

    private func observe(_ type: CGEventType, event: CGEvent) {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            gesture = CommandTapGesture()
            if type == .tapDisabledByTimeout, let port, Self.isPermitted {
                CGEvent.tapEnable(tap: port, enable: true)
            }
            return
        }
        guard type == .flagsChanged else {
            gesture.interrupt()
            return
        }
        let side: CommandTapGesture.Side
        switch Int(event.getIntegerValueField(.keyboardEventKeycode)) {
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
        let flags = event.flags
        let extra = flags.intersection([.maskShift, .maskControl, .maskAlternate, .maskSecondaryFn])
        if gesture.commandChanged(side: side, held: flags.contains(.maskCommand),
                                  modifiersPresent: !extra.isEmpty, at: Double(event.timestamp) / 1_000_000_000) {
            DispatchQueue.main.async { [weak self] in self?.action() }
        }
    }

    deinit {
        if let port { CFMachPortInvalidate(port) }
        if let source { CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes) }
    }
}
