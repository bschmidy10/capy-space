import Carbon.HIToolbox
import CoreGraphics
import Dispatch
import Foundation
import CapyCore

/// Observes events without consuming them. Ordinary key and mouse events only cancel a pending gesture; their values
/// are never read or stored. One tap serves both Command gestures: double-tap (window context) and hold (voice mode).
@MainActor
final class GlobalCommandTap {
    static var isPermitted: Bool { CGPreflightListenEventAccess() }
    var isActive: Bool { port.map { CGEvent.tapIsEnabled(tap: $0) } ?? false }

    /// Double-tap of one Command key. Nil turns the gesture off.
    var onDoubleTap: (() -> Void)?
    /// Hold of one Command key: began, ended (released) or cancelled. Nil turns the gesture off.
    var onHold: ((CommandHoldGesture.Output) -> Void)? {
        didSet { if onHold == nil { holdTimer?.cancel(); holdTimer = nil; _ = hold.reset() } }
    }

    private var gesture = CommandTapGesture()
    private var hold = CommandHoldGesture()
    private var holdTimer: Task<Void, Never>?
    private var port: CFMachPort?
    private var source: CFRunLoopSource?

    init?() {
        guard Self.isPermitted else { return nil }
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
            deliver(hold.reset())
            if type == .tapDisabledByTimeout, let port, Self.isPermitted {
                CGEvent.tapEnable(tap: port, enable: true)
            }
            return
        }
        guard type == .flagsChanged else {
            interrupt()
            return
        }
        let side: CommandTapGesture.Side
        switch Int(event.getIntegerValueField(.keyboardEventKeycode)) {
        case kVK_Command: side = .left
        case kVK_RightCommand: side = .right
        default:
            interrupt()
            return
        }
        // Secure input may withhold the key events that would cancel a chord.
        if IsSecureEventInputEnabled() {
            gesture = CommandTapGesture()
            deliver(hold.reset())
            return
        }
        let flags = event.flags
        let extra = flags.intersection([.maskShift, .maskControl, .maskAlternate, .maskSecondaryFn])
        let held = flags.contains(.maskCommand)
        let time = Self.seconds(event.timestamp)
        if gesture.commandChanged(side: side, held: held, modifiersPresent: !extra.isEmpty, at: time),
           onDoubleTap != nil {
            DispatchQueue.main.async { [weak self] in self?.onDoubleTap?() }
        }
        guard onHold != nil else { return }
        let output = hold.commandChanged(side: side, held: held, modifiersPresent: !extra.isEmpty, at: time)
        if output == .armed {
            scheduleHold(pressedAt: time)
        } else {
            deliver(output)
        }
    }

    private func interrupt() {
        gesture.interrupt()
        if onHold != nil { deliver(hold.interrupt()) }
    }

    /// Only armed between Command going down alone and the threshold: no timer runs otherwise.
    private func scheduleHold(pressedAt pressed: TimeInterval) {
        holdTimer?.cancel()
        let delay = hold.threshold
        holdTimer = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(delay))
            guard !Task.isCancelled, let self else { return }
            self.holdTimer = nil
            if IsSecureEventInputEnabled() { self.deliver(self.hold.reset()); return }
            // Any event since the press already moved the gesture on, so the press is still the only one.
            self.deliver(self.hold.thresholdReached(at: pressed + delay))
        }
    }

    private func deliver(_ output: CommandHoldGesture.Output) {
        switch output {
        case .none, .armed:
            return
        case .began, .ended, .cancelled:
            if output != .began { holdTimer?.cancel(); holdTimer = nil }
            onHold?(output)
        }
    }

    private static func seconds(_ nanoseconds: UInt64) -> TimeInterval { Double(nanoseconds) / 1_000_000_000 }

    deinit {
        holdTimer?.cancel()
        if let port { CFMachPortInvalidate(port) }
        if let source { CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes) }
    }
}
