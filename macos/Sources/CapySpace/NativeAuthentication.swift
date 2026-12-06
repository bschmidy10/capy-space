import Foundation
import LocalAuthentication

/// Presents device-owner authentication from Capy Space.app, so macOS identifies this bundle in the prompt.
@MainActor
final class NativeAuthentication {
    enum Purpose: String {
        case unlock, protection
        case deviceCheck = "device-check"

        var reason: String {
            switch self {
            case .unlock: return "unlock your screen history, meeting notes and files"
            case .protection: return "confirm you want to turn off protection for your saved data"
            case .deviceCheck: return "verify your identity for the device check"
            }
        }
    }

    private var pending: (id: UUID, context: LAContext, timeout: DispatchWorkItem, reply: (Int) -> Void)?

    func evaluate(_ purpose: Purpose, reply: @escaping (Int) -> Void) {
        guard pending == nil else {
            reply(LAError.Code.notInteractive.rawValue)
            return
        }
        let id = UUID()
        let context = LAContext()
        let timeout = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                if self?.pending?.id == id { self?.cancel() }
            }
        }
        pending = (id, context, timeout, reply)
        DispatchQueue.main.asyncAfter(deadline: .now() + 145, execute: timeout)
        context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: purpose.reason) { [weak self] success, error in
            let result = success ? 0 : (error as? LAError)?.code.rawValue ?? LAError.Code.invalidContext.rawValue
            Task { @MainActor in
                guard let self, let job = self.pending, job.id == id else { return }
                self.pending = nil
                job.timeout.cancel()
                job.reply(result)
            }
        }
    }

    func cancel() {
        guard let job = pending else { return }
        pending = nil
        job.timeout.cancel()
        job.context.invalidate()
        job.reply(LAError.Code.appCancel.rawValue)
    }
}
