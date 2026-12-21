import XCTest
@testable import AttentiveVoice

final class ApprovalAudioRecoveryTests: XCTestCase {
    private var policy = ApprovalAudioPolicy(restoreSpeaker: true)

    private func check(active: Bool = true, automatic: Bool = true, duplex: Bool = true,
                       running: Bool = true, receiver: Bool = false, external: Bool = false,
                       prefersSpeaker: Bool = true) -> ApprovalAudioPolicy.Action {
        policy.action(active: active, automatic: automatic, duplex: duplex, running: running,
                      receiver: receiver, external: external, prefersSpeaker: prefersSpeaker)
    }

    func testTwoApprovals() {
        XCTAssertEqual(check(), .wait)
        XCTAssertEqual(check(receiver: true), .speaker)
        XCTAssertEqual(check(), .wait)
        policy = ApprovalAudioPolicy(restoreSpeaker: true)
        XCTAssertEqual(check(running: false, receiver: true), .restart)
        XCTAssertEqual(check(receiver: true), .speaker)
        XCTAssertEqual(check(), .wait)
    }

    func testNoTakeover() {
        XCTAssertEqual(check(active: false, running: false), .wait)
        XCTAssertEqual(check(automatic: false, running: false), .wait)
        XCTAssertEqual(check(external: true), .wait)
        XCTAssertEqual(check(receiver: true), .wait)
        policy = ApprovalAudioPolicy(restoreSpeaker: true)
        XCTAssertEqual(check(receiver: true, prefersSpeaker: false), .wait)
        XCTAssertEqual(check(receiver: true), .wait)
    }

    func testInterruptionAndIncompleteRoute() {
        policy.interruption(resume: false)
        XCTAssertEqual(check(running: false), .wait)
        policy.interruption(resume: true)
        XCTAssertEqual(check(duplex: false), .activate)
        XCTAssertEqual(check(), .wait)
    }
}
