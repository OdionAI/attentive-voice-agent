#if os(iOS)
import AVFoundation
import Combine
import UIKit
import OSLog
internal import AttentiveRTC
#endif

struct ApprovalAudioPolicy {
    var restoreSpeaker: Bool
    private(set) var mayResume = true

    mutating func interruption(resume: Bool) { mayResume = resume }

    enum Action: Equatable { case wait, activate, restart, speaker }

    mutating func action(active: Bool, automatic: Bool, duplex: Bool, running: Bool,
                         receiver: Bool, external: Bool, prefersSpeaker: Bool) -> Action {
        if external || !prefersSpeaker { restoreSpeaker = false }
        guard active, automatic, mayResume else { return .wait }
        if !running { return .restart }
        if !duplex { return .activate }
        if restoreSpeaker && receiver { return .speaker }
        return .wait
    }
}

#if os(iOS)
@MainActor
final class CallAudioRecovery {
    private let logger = Logger(subsystem: "AttentiveVoice", category: "CallAudio")
    private let session = AVAudioSession.sharedInstance()
    private let manager = AudioManager.shared
    private let connected: () -> Bool
    private var policy: ApprovalAudioPolicy
    private var observers = Set<AnyCancellable>()
    private var recovery: Task<Void, Never>?
    private var monitoring: Task<Void, Never>?
    private let heartbeat = CaptureHeartbeat()
    private var watchdog = CallAudioWatchdog()
    private var approvalID: UUID?
    private var cancelled = false
    private let mode: AVAudioSession.Mode
    private let options: AVAudioSession.CategoryOptions

    init?(connected: @escaping () -> Bool) {
        guard manager.audioSession.isAutomaticConfigurationEnabled,
              session.category == .playAndRecord else { return nil }
        self.connected = connected
        mode = session.mode
        options = session.categoryOptions
        policy = ApprovalAudioPolicy(restoreSpeaker: false)
        let center = NotificationCenter.default
        center.publisher(for: AVAudioSession.interruptionNotification)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] event in
                let info = event.userInfo
                let ended = info?[AVAudioSessionInterruptionTypeKey] as? UInt == AVAudioSession.InterruptionType.ended.rawValue
                let flags = AVAudioSession.InterruptionOptions(rawValue: info?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0)
                self?.pause()
                self?.policy.interruption(resume: ended && flags.contains(.shouldResume))
            }.store(in: &observers)
        center.publisher(for: AVAudioSession.routeChangeNotification)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] event in
                guard let raw = event.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt,
                      let reason = AVAudioSession.RouteChangeReason(rawValue: raw) else { return }
                self?.pause()
                if [.newDeviceAvailable, .oldDeviceUnavailable, .override].contains(reason) {
                    self?.policy.restoreSpeaker = false
                }
            }.store(in: &observers)
        manager.add(localAudioRenderer: heartbeat)
        monitoring = Task { [weak self] in
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(2)) } catch { return }
                guard let self, !self.cancelled else { return }
                self.poll()
            }
        }
    }

    func pause() {
        watchdog.pause()
        _ = heartbeat.consume()
    }

    func cancel() {
        guard !cancelled else { return }
        cancelled = true
        monitoring?.cancel()
        recovery?.cancel()
        manager.remove(localAudioRenderer: heartbeat)
        observers.removeAll()
    }

    func beginApproval() -> (() -> Void)? {
        guard !cancelled else { return nil }
        recovery?.cancel()
        let id = UUID()
        approvalID = id
        pause()
        policy.restoreSpeaker = session.currentRoute.outputs.first?.portType == .builtInSpeaker
        return { [weak self] in self?.dismissed(id) }
    }

    private func dismissed(_ id: UUID) {
        guard !cancelled, approvalID == id else { return }
        recovery = Task { [weak self] in
            defer {
                if self?.approvalID == id {
                    self?.approvalID = nil
                    self?.policy.restoreSpeaker = false
                    self?.pause()
                }
            }
            // Check again after late route changes without feeding changes back into a timer.
            for delay in [200, 500, 1000, 2000] {
                do { try await Task.sleep(for: .milliseconds(delay)) } catch { return }
                guard let self, !self.cancelled, self.approvalID == id, self.connected() else { return }
                do { try self.repair() } catch {
                    self.logger.error("Audio recovery error code \((error as NSError).code, privacy: .public)")
                }
            }
        }
    }

    private func poll() {
        let availability = manager.engineAvailability
        let eligible = approvalID == nil && policy.mayResume && connected() &&
            UIApplication.shared.applicationState == .active &&
            manager.audioSession.isAutomaticConfigurationEnabled &&
            availability.isInputAvailable && availability.isOutputAvailable
        let route = session.currentRoute
        let duplex = session.category == .playAndRecord && !route.inputs.isEmpty && !route.outputs.isEmpty
        guard let fault = watchdog.check(now: ProcessInfo.processInfo.systemUptime, eligible: eligible,
                                         running: manager.isEngineRunning, duplex: duplex,
                                         receivedFrame: heartbeat.consume()) else { return }
        logger.notice("Call audio recovery: \(String(describing: fault), privacy: .public)")
        do { try repair(fault: fault) } catch {
            logger.error("Audio recovery error code \((error as NSError).code, privacy: .public)")
        }
    }

    private func repair(fault: CallAudioWatchdog.Fault? = nil) throws {
        let availability = manager.engineAvailability
        let route = session.currentRoute
        let output = route.outputs.first?.portType
        let automatic = manager.audioSession.isAutomaticConfigurationEnabled &&
            availability.isInputAvailable && availability.isOutputAvailable
        let action = policy.action(active: UIApplication.shared.applicationState == .active,
                                   automatic: automatic,
                                   duplex: session.category == .playAndRecord && !route.inputs.isEmpty && output != nil,
                                   running: manager.isEngineRunning, receiver: output == .builtInReceiver,
                                   external: route.outputs.contains { ![.builtInSpeaker, .builtInReceiver].contains($0.portType) },
                                   prefersSpeaker: manager.audioSession.isSpeakerOutputPreferred)
        let stalledCapture = fault == .captureStalled && automatic && policy.mayResume &&
            UIApplication.shared.applicationState == .active && !heartbeat.consume()
        guard action != .wait || stalledCapture else { return }
        if session.category != .playAndRecord {
            try session.setCategory(.playAndRecord, mode: mode, options: options)
        }
        try session.setActive(true)
        let stillMissingRoute = fault == .incompleteRoute &&
            (session.currentRoute.inputs.isEmpty || session.currentRoute.outputs.isEmpty)
        if (action == .restart && !manager.isEngineRunning) || (stalledCapture && !heartbeat.consume()) || stillMissingRoute {
            // Preserve publications and mute state. RTC retains pending input/output requests.
            logger.notice("Restarting call audio engine")
            do {
                try manager.setEngineAvailability(.none)
                try manager.setEngineAvailability(availability)
            } catch {
                // A failed transition can still have changed the global availability.
                try manager.setEngineAvailability(availability)
                throw error
            }
        }
        if action == .speaker, session.currentRoute.outputs.map(\.portType) == [.builtInReceiver] {
            logger.notice("Restoring built-in speaker after approval")
            try session.overrideOutputAudioPort(.speaker)
        }
    }
}
#endif
