import XCTest
@testable import CapyCore

final class ShakeGestureTests: XCTestCase {
    /// Sideways swings of `width` points, `steps` samples per swing, 60 samples a second.
    private func swings(_ count: Int, width: Double, steps: Int = 6, start: TimeInterval = 0) -> [(TimeInterval, Double)] {
        var out: [(TimeInterval, Double)] = []
        var t = start, x = 500.0, dir = 1.0
        for _ in 0..<count {
            for _ in 0..<steps {
                x += dir * width / Double(steps)
                t += 1.0 / 60
                out.append((t, x))
            }
            dir = -dir
        }
        return out
    }

    func testQuickShakeFiresOnce() {
        var shake = ShakeGesture()
        let fires = swings(10, width: 80).filter { shake.feed(time: $0.0, x: $0.1, y: 300) }
        XCTAssertEqual(fires.count, 1)
        shake.reset()
        XCTAssertEqual(swings(6, width: 80).filter { shake.feed(time: $0.0, x: $0.1, y: 300) }.count, 1)
    }

    func testVerticalShakeCounts() {
        var shake = ShakeGesture()
        XCTAssertTrue(swings(6, width: 60).contains { shake.feed(time: $0.0, x: 300, y: $0.1) })
    }

    func testSmallWobbleAndSlowSwingsDoNot() {
        var shake = ShakeGesture()
        XCTAssertFalse(swings(20, width: 12).contains { shake.feed(time: $0.0, x: $0.1, y: 300) })
        shake.reset()
        XCTAssertFalse(swings(8, width: 120, steps: 40).contains { shake.feed(time: $0.0, x: $0.1, y: 300) })
    }

    func testStraightDragDoesNot() {
        var shake = ShakeGesture()
        XCTAssertFalse((0..<200).contains { shake.feed(time: Double($0) / 60, x: Double($0) * 4, y: Double($0)) })
    }
}
