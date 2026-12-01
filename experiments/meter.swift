import Foundation
import AVFoundation
import CoreAudio
import Darwin

// Keep only narrow-band sums for the 120 ms following each detected tone.
// Microphone PCM stays in the incoming buffer and is never saved or emitted.
private struct ToneWindow {
    var count = 0
    var energy = 0.0
    var real = 0.0
    var imaginary = 0.0

    var toneEnergy: Double { real * real + imaginary * imaginary }
    var rms: Double { sqrt(energy / Double(max(1, count))) }
    var score: Double { toneEnergy / (Double(count) * energy + 1e-14) }
}

struct PulseSummary {
    let onset: UInt64
    let assessment: String
    let windowMS: Double
    let coreWindows: Int
    let covered: Int
    let weak: Int
    let longestWeakMS: Double
    let observedToneMS: Double

    var json: String {
        """
        {"event":"acoustic_pulse","monotonic_ns":\(onset),"assessment":"\(assessment)","window_ms":\(windowMS),"core_windows":\(coreWindows),"covered_core_windows":\(covered),"weak_core_windows":\(weak),"longest_weak_run_ms":\(longestWeakMS),"observed_tone_ms":\(observedToneMS)}
        """
    }
}

private final class PulseObservation {
    private let onset: UInt64
    private let rate: Double
    private let width: Int
    private let cosine: [Double]
    private let sine: [Double]
    private var windows = [ToneWindow](repeating: ToneWindow(), count: 24)
    private var next = 0

    init(onset: UInt64, rate: Double, cosine: [Double], sine: [Double]) {
        self.onset = onset
        self.rate = rate
        self.width = cosine.count
        self.cosine = cosine
        self.sine = sine
    }

    // Index samples by the microphone's host timestamp. A gap in callback
    // coverage leaves incomplete windows, rather than fabricating silence.
    func add(_ ptr: UnsafePointer<Float>, frames: Int, base: UInt64) -> Bool {
        let start = Int(((Double(base) - Double(onset)) * rate / 1e9).rounded())
        let lower = max(0, next - start)
        let upper = min(frames, width * windows.count - start)
        if lower < upper {
            for i in lower..<upper {
                let position = start + i
                let index = position / width
                let phase = position % width
                let sample = Double(ptr[i])
                windows[index].count += 1
                windows[index].energy += sample * sample
                windows[index].real += sample * cosine[phase]
                windows[index].imaginary += sample * sine[phase]
            }
            next = start + upper
        }
        return start + frames >= width * windows.count
    }

    func summary() -> PulseSummary {
        // The generator emits 100 ms pulses with 5 ms fades at each end.
        // Leave the onset/fades outside the decision interval. Use equivalent
        // narrow-band energy across equal-length windows, avoiding a room gain
        // assumption when distinguishing a sustained signal from a deep dip.
        let core = 2..<17
        let strong = core.map { windows[$0] }.filter {
            $0.count == width && $0.rms > 0.00015 && $0.score > 0.27
        }.map(\.toneEnergy).sorted()
        let midpoint = strong.count / 2
        let median = strong.isEmpty ? 0.0 : (strong[midpoint] + strong[(strong.count - 1) / 2]) * 0.5
        let threshold = median * pow(10, -12.0 / 10)
        func present(_ window: ToneWindow) -> Bool {
            window.count == width && window.rms > 0.00015 && window.score > 0.27 && window.toneEnergy >= threshold
        }
        var weak = 0, covered = 0, run = 0, longest = 0
        for index in core {
            let window = windows[index]
            guard window.count == width else { run = 0; continue }
            covered += 1
            if present(window) {
                run = 0
            } else {
                weak += 1
                run += 1
                longest = max(longest, run)
            }
        }
        let assessment: String
        if covered != core.count {
            assessment = "insufficient_coverage"
        } else if longest >= 2 || weak >= 3 {
            assessment = "interrupted"
        } else {
            assessment = "continuous"
        }
        let ms = Double(width) * 1000 / rate
        return PulseSummary(onset: onset, assessment: assessment, windowMS: ms,
                            coreWindows: core.count, covered: covered, weak: weak,
                            longestWeakMS: Double(longest) * ms,
                            observedToneMS: Double(windows.filter(present).count) * ms)
    }
}

final class ToneMeter {
    let rate: Double
    private let onsetSize: Int
    private let cosine: [Double]
    private let sine: [Double]
    private let shortCosine: [Double]
    private let shortSine: [Double]
    private let detected: (UInt64, Double, Double) -> Void
    private let measured: (PulseSummary) -> Void
    private var lastEvent: UInt64 = 0
    private var pulse: PulseObservation?
    private(set) var count = 0

    init(rate: Double, detected: @escaping (UInt64, Double, Double) -> Void,
         measured: @escaping (PulseSummary) -> Void) {
        self.rate = rate
        self.detected = detected
        self.measured = measured
        onsetSize = max(1, Int(rate * 0.010))
        let omega = 2 * Double.pi * 1373 / rate
        cosine = (0..<onsetSize).map { cos(omega * Double($0)) }
        sine = (0..<onsetSize).map { sin(omega * Double($0)) }
        let width = max(1, Int((rate * 0.005).rounded()))
        shortCosine = Array(cosine.prefix(width))
        shortSine = Array(sine.prefix(width))
    }

    func process(_ ptr: UnsafePointer<Float>, frames: Int, base: UInt64) {
        // Preserve the existing 10 ms onset estimator and refractory interval.
        if frames >= onsetSize {
            for i in stride(from: 0, through: frames - onsetSize, by: onsetSize) {
                var window = ToneWindow()
                window.count = onsetSize
                for j in 0..<onsetSize {
                    let v = Double(ptr[i + j])
                    window.energy += v * v
                    window.real += v * cosine[j]
                    window.imaginary += v * sine[j]
                }
                let ts = base + UInt64(Double(i) * 1e9 / rate)
                if window.rms > 0.00015 && window.score > 0.27 && (lastEvent == 0 || ts > lastEvent + 250_000_000) {
                    if let previous = pulse { measured(previous.summary()) }
                    lastEvent = ts
                    count += 1
                    detected(ts, window.rms, window.score)
                    pulse = PulseObservation(onset: ts, rate: rate, cosine: shortCosine, sine: shortSine)
                }
            }
        }
        if let active = pulse, active.add(ptr, frames: frames, base: base) {
            measured(active.summary())
            pulse = nil
        }
    }

    func finish() {
        if let active = pulse { measured(active.summary()); pulse = nil }
    }
}

#if METER_FIXTURES
runMeterFixtures()
#else
func emit(_ line: String) {
    print(line)
    fflush(stdout)
}
let request = CommandLine.arguments.contains("--request")
let status = AVCaptureDevice.authorizationStatus(for: .audio)
if status == .notDetermined && request {
    let gate = DispatchSemaphore(value: 0)
    AVCaptureDevice.requestAccess(for: .audio) { granted in
        emit("microphone_permission=\(granted)")
        gate.signal()
    }
    _ = gate.wait(timeout: .now() + 12)
}
guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else {
    emit("microphone_permission_required"); exit(2)
}
if request { exit(0) }

let seconds = Double(CommandLine.arguments.dropFirst().first ?? "16") ?? 16
let engine = AVAudioEngine()
let input = engine.inputNode
let format = input.outputFormat(forBus: 0)
let rate = format.sampleRate
guard rate > 0 else { emit("microphone_unavailable"); exit(3) }
let meter = ToneMeter(rate: rate, detected: { ts, rms, score in
    emit("{\"event\":\"acoustic_tone\",\"monotonic_ns\":\(ts),\"rms\":\(rms),\"score\":\(score)}")
}, measured: { emit($0.json) })
input.installTap(onBus: 0, bufferSize: 1024, format: format) { b, t in
    guard t.isHostTimeValid, let ptr = b.floatChannelData?[0] else { return }
    meter.process(ptr, frames: Int(b.frameLength), base: AudioConvertHostTimeToNanos(t.hostTime))
}
do {
    try engine.start()
    emit("{\"event\":\"microphone_ready\",\"rate\":\(rate),\"host_ns\":\(AudioConvertHostTimeToNanos(AudioGetCurrentHostTime()))}")
    Thread.sleep(forTimeInterval: min(60, max(1, seconds)))
    input.removeTap(onBus: 0)
    engine.stop()
    meter.finish()
    emit("{\"event\":\"microphone_done\",\"detections\":\(meter.count)}")
} catch {
    emit("microphone_error: \(error)"); exit(4)
}
#endif
