import XCTest
@testable import CapyCore

final class CompanionStepTests: XCTestCase {
    func testNoStepWithoutAnID() {
        XCTAssertNil(CompanionStep(pending: nil))
        XCTAssertNil(CompanionStep(pending: ["describe": "Press OK"]))
        XCTAssertNil(CompanionStep(pending: ["id": "", "describe": "Press OK"]))
        XCTAssertNil(CompanionStep(pending: "d1"))
    }

    func testDescribedApprovalCanBeApproved() throws {
        let step = try XCTUnwrap(CompanionStep(pending: ["id": "d1", "kind": "action", "describe": "Press Save in TextEdit"]))
        XCTAssertEqual(step, CompanionStep(id: "d1", kind: .approval, text: "Press Save in TextEdit", canApprove: true))
        let body = try XCTUnwrap(step.decision(run: "r1", approve: true))
        XCTAssertEqual(body["run_id"] as? String, "r1")
        XCTAssertEqual(body["decision_id"] as? String, "d1")
        XCTAssertEqual(body["approve"] as? Bool, true)
        XCTAssertNil(body["answer"])
        XCTAssertNil(step.decision(run: "r1", approve: true, answer: "yes"))
    }

    func testUndescribedApprovalOnlySkips() throws {
        let step = try XCTUnwrap(CompanionStep(pending: ["id": "d2"]))
        XCTAssertEqual(step.text, CompanionStep.fallbackText)
        XCTAssertFalse(step.canApprove)
        XCTAssertNil(step.decision(run: "r1", approve: true))
        XCTAssertEqual(step.decision(run: "r1", approve: false)?["approve"] as? Bool, false)
    }

    func testQuestionTakesAnAnswerNotAnApproval() throws {
        let step = try XCTUnwrap(CompanionStep(pending: ["id": "q1", "kind": "question", "question": "Which file?"]))
        XCTAssertEqual(step.kind, .question)
        XCTAssertEqual(step.text, "Which file?")
        XCTAssertFalse(step.canApprove)
        XCTAssertNil(step.decision(run: "r1", approve: true))
        XCTAssertNil(step.decision(run: "r1", approve: true, answer: "   "))
        let body = try XCTUnwrap(step.decision(run: "r1", approve: true, answer: "  notes.txt \n"))
        XCTAssertEqual(body["answer"] as? String, "notes.txt")
        let long = try XCTUnwrap(step.decision(run: "r1", approve: true, answer: String(repeating: "a", count: 900)))
        XCTAssertEqual((long["answer"] as? String)?.count, CompanionStep.maxAnswer)
        // Skipping a question sends no answer.
        XCTAssertNil(step.decision(run: "r1", approve: false, answer: "x")?["answer"])
    }
}
