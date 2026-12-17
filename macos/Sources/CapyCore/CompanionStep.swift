import Foundation

/// A Do it step waiting on the person in the Active Overlay's panel: the `pending` object of /api/agent/status,
/// read with the same rules as `Overlay.action` in app/activeoverlay.py. A question takes a typed answer and can't be
/// approved; an approval needs the agent's description of what it will do, or only Skip and Stop are offered.
public struct CompanionStep: Equatable, Sendable {
    public enum Kind: Equatable, Sendable { case approval, question }

    public static let fallbackText = "Review this step in the full app."
    /// /api/agent/decide keeps the first 500 characters of an answer.
    public static let maxAnswer = 500

    public let id: String
    public let kind: Kind
    /// The question, or what the step will do.
    public let text: String
    /// Approve is offered only for a described approval step.
    public let canApprove: Bool

    public init(id: String, kind: Kind, text: String, canApprove: Bool) {
        self.id = id
        self.kind = kind
        self.text = text
        self.canApprove = canApprove
    }

    /// Nil when there is no step to decide (no pending object, or one without an id).
    public init?(pending: Any?) {
        guard let pending = pending as? [String: Any], let id = pending["id"] as? String, !id.isEmpty else { return nil }
        let describe = (pending["describe"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        let question = (pending["question"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        self.id = id
        if pending["kind"] as? String == "question" {
            kind = .question
            text = question ?? describe ?? Self.fallbackText
            canApprove = false
        } else {
            kind = .approval
            text = describe ?? question ?? Self.fallbackText
            canApprove = describe != nil
        }
    }

    /// The body for /api/agent/decide, or nil when this decision isn't allowed: approving a question or an
    /// undescribed step, or answering with nothing (or answering an approval step).
    public func decision(run: String, approve: Bool, answer: String? = nil) -> [String: Any]? {
        var body: [String: Any] = ["run_id": run, "decision_id": id, "approve": approve]
        let typed = answer?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        switch (kind, approve) {
        case (_, false):
            return body
        case (.approval, true):
            return canApprove && typed.isEmpty ? body : nil
        case (.question, true):
            guard !typed.isEmpty else { return nil }
            body["answer"] = String(typed.prefix(Self.maxAnswer))
            return body
        }
    }
}
