import XCTest
@testable import AttentiveVoice

final class CallAudioWatchdogTests: XCTestCase {
    private var watchdog = CallAudioWatchdog()
    private var now: TimeInterval = 0

    private func tick(_ eligible: Bool = true, running: Bool = true, duplex: Bool = true,
                      frame: Bool = true) -> CallAudioWatchdog.Fault? {
        now += 2
        return watchdog.check(now: now, eligible: eligible, running: running,
                              duplex: duplex, receivedFrame: frame)
    }

    func testQuietCallWithContinuousFrames() {
        let heartbeat = CaptureHeartbeat()
        for _ in 0..<1800 {
            heartbeat.mark()
            heartbeat.mark()
            XCTAssertNil(tick(frame: heartbeat.consume()))
            XCTAssertFalse(heartbeat.consume())
        }
    }

    func testStalledCaptureWithEngineStillRunning() {
        for _ in 0..<8 { XCTAssertNil(tick(frame: false)) }
        XCTAssertNil(tick())
        XCTAssertNil(tick(frame: false))
        XCTAssertNil(tick(frame: false))
        XCTAssertEqual(tick(frame: false), .captureStalled)
        for _ in 0..<30 { XCTAssertNil(tick()) }
    }

    func testEngineStopsTwiceWithoutApproval() {
        for _ in 0..<2 {
            for _ in 0..<10 { XCTAssertNil(tick()) }
            XCTAssertNil(tick(running: false, frame: false))
            XCTAssertEqual(tick(running: false, frame: false), .stopped)
        }
    }

    func testRouteChangesAndTransientDropouts() {
        XCTAssertNil(tick())
        XCTAssertNil(tick(duplex: false))
        XCTAssertNil(tick())
        XCTAssertNil(tick(running: false))
        XCTAssertNil(tick(duplex: false))
        XCTAssertEqual(tick(duplex: false), .incompleteRoute)
    }

    func testSuspensionDiscardsOldFailures() {
        XCTAssertNil(tick())
        XCTAssertNil(tick(frame: false))
        XCTAssertNil(tick(frame: false))
        for _ in 0..<60 { XCTAssertNil(tick(false, running: false, duplex: false, frame: false)) }
        XCTAssertNil(tick(frame: false))
        XCTAssertNil(tick())
        XCTAssertNil(tick(running: false))
        watchdog.pause()
        XCTAssertNil(tick(running: false))
        XCTAssertNil(tick())
    }

    func testPersistentFailureBacksOffAndRearms() {
        var attempts: [TimeInterval] = []
        for _ in 0..<45 {
            if tick(running: false) != nil { attempts.append(now) }
        }
        XCTAssertEqual(attempts, [4, 10, 26, 86])
        for _ in 0..<35 { XCTAssertNil(tick()) }
        XCTAssertNil(tick(running: false))
        XCTAssertEqual(tick(running: false), .stopped)
        XCTAssertNil(tick(running: false))
        XCTAssertNil(tick(running: false))
        XCTAssertEqual(tick(running: false), .stopped)
    }
}
