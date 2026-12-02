import AVFoundation
import CoreAudio
import Foundation

// Envelopes stay in memory for one user-requested measurement. The microphone
// and the bridge use the Mac host clock. Times are bin centres in milliseconds.
struct MusicEnergy {
    let time: Double
    let broad: Double
    let detail: Double
}

struct MusicDelay {
    let milliseconds: Int
    let windows: Int

    private struct Shape {
        let broad: Double
        let detail: Double
    }

    private static func grid(_ points: [MusicEnergy], start: Double, count: Int) -> [Shape?] {
        let sorted = points.sorted { $0.time < $1.time }
        var level = [Shape?](repeating: nil, count: count)
        var index = 0
        for i in level.indices {
            let t = start + Double(i) * 5
            while index + 1 < sorted.count && sorted[index + 1].time < t { index += 1 }
            guard index + 1 < sorted.count else { break }
            let a = sorted[index], b = sorted[index + 1]
            let gap = b.time - a.time
            guard a.time <= t, t <= b.time, gap > 0, gap <= 16 else { continue }
            let f = (t - a.time) / gap
            level[i] = Shape(broad: a.broad + f * (b.broad - a.broad),
                             detail: a.detail + f * (b.detail - a.detail))
        }
        // Compare local energy changes, suppressing the effects of room gain
        // and slow microphone gain control. Missing time stays missing.
        return level.indices.map { i in
            guard i >= 5, let a = level[i - 5], let b = level[i] else { return nil }
            return Shape(broad: b.broad - a.broad, detail: b.detail - a.detail)
        }
    }

    private struct Correlation {
        var x = 0.0, y = 0.0, xx = 0.0, yy = 0.0, xy = 0.0

        mutating func add(_ a: Double, _ b: Double) {
            x += a
            y += b
            xx += a * a
            yy += b * b
            xy += a * b
        }

        func score(_ n: Double) -> Double? {
            let a = xx - x * x / n, b = yy - y * y / n
            guard a > n * 0.6, b > n * 0.4 else { return nil }
            return (xy - x * y / n) / sqrt(a * b)
        }
    }

    private static func window(_ section: Range<Int>, source: [Shape?], mic: [Shape?]) -> Int? {
        let maxLag = 300  // 1.5 s, including the conservative music profile.
        var scores = [Double](repeating: -1, count: maxLag + 1)
        for lag in 0...maxLag {
            var broad = Correlation(), detail = Correlation(), count = 0
            for i in section {
                guard let a = source[i], let b = mic[i + lag] else { continue }
                broad.add(a.broad, b.broad)
                detail.add(a.detail, b.detail)
                count += 1
            }
            guard count * 100 >= section.count * 88 else { continue }
            let bands = [broad.score(Double(count)), detail.score(Double(count))].compactMap { $0 }
            guard !bands.isEmpty else { continue }
            scores[lag] = bands.reduce(0, +) / Double(bands.count)
        }
        guard let best = scores.indices.max(by: { scores[$0] < scores[$1] }),
              (2..<(maxLag - 1)).contains(best), scores[best] >= 0.56 else { return nil }
        let alternative = scores.indices.filter { abs($0 - best) >= 9 }.map { scores[$0] }.max() ?? -1
        return scores[best] - alternative >= 0.10 ? best * 5 : nil
    }

    static func estimate(reference: [MusicEnergy], microphone: [MusicEnergy]) -> MusicDelay? {
        guard reference.count >= 1000, microphone.count >= 1000,
              let start = reference.first?.time, start.isFinite,
              reference.contains(where: { $0.broad > -75 }), microphone.contains(where: { $0.broad > -75 })
        else { return nil }
        // Four independent 1.4 s passages. Reserve enough microphone coverage
        // after each one to test every lag, including possible competing peaks.
        let count = 1460
        let a = grid(reference, start: start, count: count)
        let b = grid(microphone, start: start, count: count)
        let estimates = (0..<4).compactMap { index in
            let begin = 12 + index * 280
            return window(begin..<(begin + 280), source: a, mic: b)
        }
        guard estimates.count >= 3, let first = estimates.min(), let last = estimates.max(), last - first <= 30
        else { return nil }
        let average = Double(estimates.reduce(0, +)) / Double(estimates.count)
        return MusicDelay(milliseconds: Int((average / 5).rounded()) * 5, windows: estimates.count)
    }
}

final class MicrophoneEnvelope {
    private let rate: Double
    private let width: Int
    private let lock = NSLock()
    private var points: [MusicEnergy] = []
    private var count = 0
    private var broad = 0.0, detail = 0.0, previous = 0.0, first = 0.0, expected = 0.0

    init(rate: Double) {
        self.rate = rate
        self.width = Int((rate * 0.005).rounded())
    }

    func process(_ buffer: AVAudioPCMBuffer, at stamp: AVAudioTime) {
        guard stamp.isHostTimeValid, let ptr = buffer.floatChannelData?[0] else { return }
        let start = Double(AudioConvertHostTimeToNanos(stamp.hostTime)) / 1e6
        guard buffer.format.sampleRate == rate else { return }
        let stride = buffer.stride
        lock.lock()
        defer { lock.unlock() }
        if abs(start - expected) > 2 { resetBin() }
        expected = start + Double(buffer.frameLength) * 1000 / rate
        guard points.count < 1900 else { return }
        for i in 0..<Int(buffer.frameLength) {
            let sample = Double(ptr[i * stride])
            if count == 0 { first = start + Double(i) * 1000 / rate }
            else { detail += (sample - previous) * (sample - previous) }
            previous = sample
            broad += sample * sample
            count += 1
            if count == width {
                if broad.isFinite && detail.isFinite {
                    points.append(MusicEnergy(time: first + 500 * Double(width) / rate,
                                              broad: 10 * log10(max(1e-10, broad / Double(width))),
                                              detail: 10 * log10(max(1e-10, detail / Double(width)))))
                }
                resetBin()
            }
        }
    }

    private func resetBin() {
        count = 0
        broad = 0
        detail = 0
    }

    func snapshot() -> [MusicEnergy] {
        lock.lock()
        defer { lock.unlock() }
        return points
    }
}

// Called on the app's main thread. A token binds all asynchronous permission,
// bridge and analysis callbacks to one user action and one live connection.
final class PlaybackMeasurement {
    private var token: Int?
    private var engine: AVAudioEngine?
    private var microphone: MicrophoneEnvelope?
    private var reference: [MusicEnergy] = []
    private var timeout: DispatchWorkItem?
    private(set) var title = "Speaker delay · unmeasured"
    var isMeasuring: Bool { token != nil }

    func start(requestReference: @escaping (Int) -> Bool, changed: @escaping () -> Void) {
        guard !isMeasuring else { return }
        let id = Int.random(in: 1...Int(Int32.max))
        token = id
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            begin(id, requestReference, changed)
        case .notDetermined:
            title = "Waiting for microphone permission…"
            changed()
            AVCaptureDevice.requestAccess(for: .audio) { [weak self] allowed in
                DispatchQueue.main.async {
                    guard let self, self.token == id else { return }
                    if allowed { self.begin(id, requestReference, changed) }
                    else { self.finish("Speaker delay · microphone access required", changed) }
                }
            }
        default: finish("Speaker delay · microphone access required", changed)
        }
    }

    private func begin(_ id: Int, _ request: (Int) -> Bool, _ changed: @escaping () -> Void) {
        let engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.channelCount > 0, (8000...192000).contains(format.sampleRate), format.commonFormat == .pcmFormatFloat32
        else { finish("Speaker delay · microphone unavailable", changed); return }
        let mic = MicrophoneEnvelope(rate: format.sampleRate)
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { b, t in mic.process(b, at: t) }
        self.engine = engine
        self.microphone = mic
        do { try engine.start() } catch { finish("Speaker delay · microphone unavailable", changed); return }
        guard request(id) else { finish("Speaker delay · bridge unavailable", changed); return }
        title = "Measuring speaker delay · play music…"
        changed()
        let end = DispatchWorkItem { [weak self] in
            guard let self, self.token == id, let mic = self.microphone else { return }
            self.stopMicrophone()
            let a = self.reference, b = mic.snapshot()
            self.reference = []
            DispatchQueue.global(qos: .userInitiated).async {
                let result = MusicDelay.estimate(reference: a, microphone: b)
                DispatchQueue.main.async {
                    guard self.token == id else { return }
                    let label = result.map { "Last speaker delay · ~\($0.milliseconds) ms avg (\($0.windows) windows)" }
                    self.finish(label ?? "Speaker delay · no clear music match", changed)
                }
            }
        }
        timeout = end
        DispatchQueue.main.asyncAfter(deadline: .now() + 8.5, execute: end)
    }

    func receive(_ json: [String: Any]) {
        guard let token, json["id"] as? Int == token, let points = json["points"] as? [[Double]],
              points.count <= 64, reference.count + points.count <= 1800 else { return }
        for row in points where row.count == 3 && row.allSatisfy(\.isFinite) {
            reference.append(MusicEnergy(time: row[0], broad: row[1], detail: row[2]))
        }
    }

    private func stopMicrophone() {
        if let engine {
            engine.inputNode.removeTap(onBus: 0)
            engine.stop()
        }
        engine = nil
        microphone = nil
    }

    private func finish(_ message: String, _ changed: () -> Void) {
        cancel()
        title = message
        changed()
    }

    func cancel() {
        token = nil
        timeout?.cancel()
        timeout = nil
        stopMicrophone()
        reference = []
        title = "Speaker delay · unmeasured"
    }
}
