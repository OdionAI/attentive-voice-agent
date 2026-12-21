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
final class ApprovalAudioRecovery {
    private let logger = Logger(subsystem: "AttentiveVoice", category: "ApprovalAudio")
    private let session = AVAudioSession.sharedInstance()
    private let manager = AudioManager.shared
    private let connected: () -> Bool
    private var policy: ApprovalAudioPolicy
    private var observers = Set<AnyCancellable>()
    private var recovery: Task<Void, Never>?
    private var cancelled = false
    private let mode: AVAudioSession.Mode
    private let options: AVAudioSession.CategoryOptions

    init?(connected: @escaping () -> Bool) {
        guard manager.audioSession.isAutomaticConfigurationEnabled,
              session.category == .playAndRecord else { return nil }
        self.connected = connected
        mode = session.mode
        options = session.categoryOptions
        policy = ApprovalAudioPolicy(restoreSpeaker: session.currentRoute.outputs.first?.portType == .builtInSpeaker)
        let center = NotificationCenter.default
        center.publisher(for: AVAudioSession.interruptionNotification)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] event in
                let info = event.userInfo
                let ended = info?[AVAudioSessionInterruptionTypeKey] as? UInt == AVAudioSession.InterruptionType.ended.rawValue
                let flags = AVAudioSession.InterruptionOptions(rawValue: info?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0)
                self?.policy.interruption(resume: ended && flags.contains(.shouldResume))
            }.store(in: &observers)
        center.publisher(for: AVAudioSession.routeChangeNotification)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] event in
                guard let raw = event.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt,
                      let reason = AVAudioSession.RouteChangeReason(rawValue: raw) else { return }
                if [.newDeviceAvailable, .oldDeviceUnavailable, .override].contains(reason) {
                    self?.policy.restoreSpeaker = false
                }
            }.store(in: &observers)
    }

    func cancel() {
        cancelled = true
        recovery?.cancel()
        observers.removeAll()
    }

    func dismissed() {
        guard !cancelled, recovery == nil else { return }
        recovery = Task { [weak self] in
            defer { self?.cancel() }
            // Check again after late route changes without feeding changes back into a timer.
            for delay in [200, 500, 1000, 2000] {
                do { try await Task.sleep(for: .milliseconds(delay)) } catch { return }
                guard let self, !self.cancelled, self.connected() else { return }
                do { try self.repair() } catch {
                    self.logger.error("Audio recovery error code \((error as NSError).code, privacy: .public)")
                }
            }
        }
    }

    private func repair() throws {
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
        guard action != .wait else { return }
        if session.category != .playAndRecord {
            try session.setCategory(.playAndRecord, mode: mode, options: options)
        }
        try session.setActive(true)
        if action == .restart && !manager.isEngineRunning {
            // Preserve publications and mute state. RTC retains pending input/output requests.
            logger.notice("Restarting stopped call audio engine")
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
