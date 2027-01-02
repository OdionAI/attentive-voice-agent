import AVFoundation
import Foundation

/// One playback per call attempt. No network, customer recording or cached token.
@MainActor
final class LocalOpening: NSObject, AVAudioPlayerDelegate {
    private let player: AVAudioPlayer
    private var completed: Bool?
    private var deadline: ContinuousClock.Instant?
    private(set) var listening = false

    static func resource(agentID: String, bundle: Bundle = .main) -> URL? {
        guard agentID.range(of: #"^agt_[a-zA-Z0-9_-]{1,80}$"#, options: .regularExpression) != nil else { return nil }
        return bundle.url(forResource: "AttentiveGreeting-" + agentID, withExtension: "wav")
    }

    init?(url: URL) {
        guard let audio = try? AVAudioPlayer(contentsOf: url),
              audio.duration > 0, audio.duration <= 6 else { return nil }
        player = audio
        super.init()
        player.delegate = self
    }

    func start() -> Bool {
        guard deadline == nil, completed == nil else { return false }
        #if os(iOS)
        let session = AVAudioSession.sharedInstance()
        do {
            if session.category != .playAndRecord {
                try session.setCategory(.playAndRecord, mode: .voiceChat,
                                        options: [.defaultToSpeaker, .allowBluetoothHFP])
            }
            try session.setActive(true)
        } catch { return false }
        #endif
        guard player.play() else { return false }
        deadline = .now + .seconds(player.duration + 0.25)
        return true
    }

    func waitForPlayback() async throws {
        guard let deadline else { return }
        while completed == nil && ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(15))
        }
        if completed == nil { stop() }
    }

    func acknowledge() {
        if completed == true { listening = true }
    }

    var signal: String {
        if completed == false { return "failed" }
        return completed == true ? "ready" : "playing"
    }

    func stop() {
        listening = false
        completed = false
        player.stop()
    }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        Task { @MainActor [weak self] in
            guard let self, self.completed == nil else { return }
            self.completed = flag
        }
    }
}
