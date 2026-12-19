import Carbon.HIToolbox
import CapyCore

/// A system-wide shortcut through Carbon's RegisterEventHotKey: it works from any app and, unlike a CGEvent tap,
/// needs no Accessibility or Input Monitoring permission. Each instance has its own id, so several can coexist
/// (open Capy Space, open the clipboard).
final class GlobalHotKey {
    private static let signature = OSType(0x4361_7079)  // 'Capy'
    private static var nextID: UInt32 = 1

    private var hotKeyRef: EventHotKeyRef?
    private var handlerRef: EventHandlerRef?
    private let id: UInt32
    private let action: () -> Void

    /// Nil when another app already owns the shortcut or Carbon refuses it.
    convenience init?(_ spec: HotkeySpec, action: @escaping () -> Void) {
        self.init(keyCode: spec.keyCode, modifiers: spec.modifiers, action: action)
    }

    /// A raw Carbon key code and modifier mask. The window switcher uses this for keys it holds only while it is
    /// open, some with no modifier at all (Esc), which HotkeySpec rightly refuses for a standing shortcut.
    init?(keyCode: UInt32, modifiers: UInt32, action: @escaping () -> Void) {
        self.action = action
        id = Self.nextID
        Self.nextID += 1
        var eventType = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let context = Unmanaged.passUnretained(self).toOpaque()
        let installed = InstallEventHandler(GetApplicationEventTarget(), { _, event, userData in
            guard let event, let userData else { return OSStatus(eventNotHandledErr) }
            var pressed = EventHotKeyID()
            let status = GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                                           nil, MemoryLayout<EventHotKeyID>.size, nil, &pressed)
            let hotKey = Unmanaged<GlobalHotKey>.fromOpaque(userData).takeUnretainedValue()
            // Every instance's handler sees every hot key: only act on our own, and pass the rest on.
            guard status == noErr, pressed.signature == GlobalHotKey.signature, pressed.id == hotKey.id else {
                return OSStatus(eventNotHandledErr)
            }
            hotKey.action()
            return noErr
        }, 1, &eventType, context, &handlerRef)
        guard installed == noErr else { return nil }
        let hotKeyID = EventHotKeyID(signature: Self.signature, id: id)
        let registered = RegisterEventHotKey(keyCode, modifiers, hotKeyID, GetApplicationEventTarget(), 0, &hotKeyRef)
        guard registered == noErr else {
            if let handlerRef { RemoveEventHandler(handlerRef) }
            handlerRef = nil
            return nil
        }
    }

    deinit {
        if let hotKeyRef { UnregisterEventHotKey(hotKeyRef) }
        if let handlerRef { RemoveEventHandler(handlerRef) }
    }
}
