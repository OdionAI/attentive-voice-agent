import Foundation
#if os(iOS)
import AVFoundation
internal import AttentiveRTC
#endif

/// Called every two seconds. No level, transcript or remote speech is required.
struct CallAudioWatchdog {
    enum Fault: Equatable { case stopped, incompleteRoute, captureStalled }
    private var observedCapture = false
    private var previous: Fault?
    private var consecutive = 0
    private var retryAfter: TimeInterval = 0
    private var attempts = 0

    mutating func pause() {
        previous = nil
        consecutive = 0
    }

    mutating func check(now: TimeInterval, eligible: Bool, running: Bool,
                        duplex: Bool, receivedFrame: Bool) -> Fault? {
        guard eligible else { pause(); return nil }
        if receivedFrame { observedCapture = true }
        let fault: Fault
        if !running { fault = .stopped }
        else if !duplex { fault = .incompleteRoute }
        else if observedCapture && !receivedFrame { fault = .captureStalled }
        else {
            pause()
            if receivedFrame && now >= retryAfter { attempts = 0 }
            return nil
        }
        consecutive = previous == fault ? consecutive + 1 : 1
        previous = fault
        guard consecutive >= (fault == .captureStalled ? 3 : 2), now >= retryAfter else { return nil }
        attempts = min(3, attempts + 1)
        retryAfter = now + [6.0, 15.0, 60.0][attempts - 1]
        pause()
        return fault
    }
}

/// The real-time callback only records whether a frame arrived since the last poll.
final class CaptureHeartbeat: NSObject, @unchecked Sendable {
    private let lock = NSLock()
    private var received = false

    func mark() {
        guard lock.try() else { return }
        received = true
        lock.unlock()
    }

    func consume() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        let result = received
        received = false
        return result
    }
}

#if os(iOS)
extension CaptureHeartbeat: AudioRenderer {
    func render(pcmBuffer: AVAudioPCMBuffer) {
        if pcmBuffer.frameLength > 0 { mark() }
    }
}
#endif
