import Foundation
import Accelerate
import AVFoundation
import CoreAudio
import Darwin

// The original tone path keeps only narrow-band sums for the 120 ms
// following each detection. The optional sweep path uses a short memory-only
// correlation window. Neither path saves or emits microphone PCM.

// The synthetic programme uses exactly these six frequencies in music_probe.py.
// Each completes an integer number of cycles in 5 and 10 ms at 48 kHz. Project
// those orthogonal components out of both the power and the 1373 Hz phasor.
// This affects marker detection only. The independent music detector stays raw.
private struct BedProjection {
    let basis: [SIMD16<Double>]
    let real: SIMD16<Double>
    let imaginary: SIMD16<Double>

    init(cosine: [Double], sine: [Double]) {
        let frequencies = [200, 400, 800, 2400, 3200, 4800]
        var vectors = [SIMD16<Double>]()
        var re = SIMD16<Double>.zero, im = SIMD16<Double>.zero
        for i in cosine.indices {
            var vector = SIMD16<Double>.zero
            for (j, frequency) in frequencies.enumerated() {
                let phase = Double(i * frequency) * (2 * Double.pi / 48000)
                vector[2 * j] = cos(phase)
                vector[2 * j + 1] = sin(phase)
            }
            vectors.append(vector)
            re += vector * cosine[i]
            im += vector * sine[i]
        }
        basis = vectors
        real = re
        imaginary = im
    }

    func subtract(from window: inout ToneWindow) {
        guard window.count == basis.count else { return }
        let coefficients = window.music * (2.0 / Double(window.count))
        window.energy = max(0, window.energy - (coefficients * window.music).sum())
        window.real -= (coefficients * real).sum()
        window.imaginary -= (coefficients * imaginary).sum()
    }
}

private struct ToneWindow {
    var music = SIMD16<Double>.zero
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
    private let bed: BedProjection?
    private var windows = [ToneWindow](repeating: ToneWindow(), count: 24)
    private var next = 0

    init(onset: UInt64, rate: Double, cosine: [Double], sine: [Double], bed: BedProjection?) {
        self.bed = bed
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
                if let bed {
                    windows[index].music += bed.basis[phase] * sample
                    if phase == width - 1 { bed.subtract(from: &windows[index]) }
                }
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

// Diagnostic only. The history contains one host timestamp and narrow-band
// projection power per 2 ms hop. Neither raw samples nor per-window power
// values are stored outside this detector or emitted.
struct EnvelopeReport: Equatable {
    let marker: UInt64
    let assessment: String
    let reason: String
    var first: UInt64?
    var end: UInt64?
    var gapMS: Double?
    var spanMS: Double? {
        guard let first, let end else { return nil }
        return Double(end - first) / 1e6
    }
    var json: String {
        let start = first.map { String($0) } ?? "null"
        let last = end.map { String($0) } ?? "null"
        let span = spanMS.map { String($0) } ?? "null"
        let gap = gapMS.map { String($0) } ?? "null"
        return """
        {"event":"acoustic_envelope","monotonic_ns":\(marker),"assessment":"\(assessment)","reason":"\(reason)","estimated_onset_ns":\(start),"estimated_end_ns":\(last),"span_ms":\(span),"max_internal_gap_ms":\(gap)}
        """
    }
}

private struct ToneProjection {
    var position = -1
    var start: UInt64 = 0
    var real = 0.0
    var imaginary = 0.0
}

private struct EnvelopePoint {
    let centre: UInt64
    let power: Double
}

private final class EnvelopeAudit {
    let rate: Double
    let hop: Int
    let width: Int
    let hopNS: UInt64
    let realBasis: [Double]
    let imagBasis: [Double]
    let emit: (EnvelopeReport) -> Void
    private var projections = [ToneProjection](repeating: ToneProjection(), count: 6)
    private var history: [EnvelopePoint?]
    private var cursor = 0
    private var nextSlot = 0
    private var untilHop = 0
    private var expectedBase: Double?
    private var marker: UInt64?
    private var checkedPre = false
    private var preNoise: Double?
    private var edgePeak: Double?
    private var outcomes: [(ceiling: Double, result: EnvelopeReport)] = []

    init(rate: Double, emit: @escaping (EnvelopeReport) -> Void) {
        self.rate = rate
        self.emit = emit
        let step = max(1, Int((rate * 0.002).rounded()))
        let size = step * 6
        hop = step
        width = size
        hopNS = UInt64((Double(step) * 1e9 / rate).rounded())
        history = Array(repeating: nil, count: max(1, Int(rate * 0.244 / Double(step))))
        let hann = (0..<size).map { 0.5 - 0.5 * cos(2 * Double.pi * Double($0) / Double(size - 1)) }
        let omega = 2 * Double.pi * 1373 / rate
        realBasis = (0..<size).map { hann[$0] * cos(omega * Double($0)) }
        imagBasis = (0..<size).map { hann[$0] * sin(omega * Double($0)) }
    }

    private func unknown(_ ts: UInt64, _ reason: String) -> EnvelopeReport {
        EnvelopeReport(marker: ts, assessment: "unverified", reason: reason)
    }

    func trigger(_ ts: UInt64) {
        if let prior = marker { emit(unknown(prior, "insufficient_coverage")) }
        marker = ts
        checkedPre = false
        preNoise = nil
        edgePeak = nil
        outcomes.removeAll(keepingCapacity: true)
    }

    func finish() {
        if let ts = marker { emit(unknown(ts, "insufficient_coverage")); marker = nil }
    }

    private func interval(_ ts: UInt64, _ low: Double, _ high: Double) -> [EnvelopePoint]? {
        let ordered = (0..<history.count).compactMap { history[(cursor + $0) % history.count] }
        func offset(_ p: EnvelopePoint) -> Double { (Double(p.centre) - Double(ts)) / 1e6 }
        let points = ordered.filter { (low...high).contains(offset($0)) }
        let tolerance = 1.15 * Double(hopNS) / 1e6
        guard let first = points.first, let last = points.last,
              offset(first) <= low + tolerance, offset(last) >= high - tolerance,
              zip(points, points.dropFirst()).allSatisfy({ a, b in
                  b.centre > a.centre && abs(Double(b.centre - a.centre) - Double(hopNS)) < Double(hopNS) * 0.15
              }) else { return nil }
        return points
    }

    private func shape(_ ts: UInt64, _ points: [EnvelopePoint], _ threshold: Double) -> EnvelopeReport {
        func offset(_ p: EnvelopePoint) -> Double { (Double(p.centre) - Double(ts)) / 1e6 }
        var groups: [[Int]] = []
        for (i, p) in points.enumerated() where p.power >= threshold {
            if let previous = groups.last?.last, previous == i - 1 {
                groups[groups.count - 1].append(i)
            } else {
                groups.append([i])
            }
        }
        groups.removeAll { $0.count < 2 }
        guard let start = groups.first?.first, let stop = groups.last?.last else {
            return unknown(ts, "no_sustained_tone")
        }
        guard groups.contains(where: { $0.contains { abs(offset(points[$0])) <= 12 } }) else {
            return unknown(ts, "ambiguous_association")
        }
        guard start > 0, stop < points.count - 1 else { return unknown(ts, "ambiguous_association") }
        let begin = points[start].centre, end = points[stop].centre + hopNS
        let span = Double(end - begin) / 1e6
        var gap = 0.0
        for (a, b) in zip(groups, groups.dropFirst()) {
            let distance = points[b[0]].centre - points[a[a.count - 1]].centre
            gap = max(gap, (Double(distance) - Double(hopNS)) / 1e6)
        }
        if span > 130 || gap > 45 { return unknown(ts, "ambiguous_association") }
        return EnvelopeReport(marker: ts, assessment: gap >= 10 ? "interior_gap" : (span < 80 ? "short_span" : "full_span"),
                              reason: "estimated", first: begin, end: end, gapMS: gap)
    }

    private func advanceAudit(_ stamp: UInt64, marker ts: UInt64) {
        let elapsed = (Double(stamp) - Double(ts)) / 1e6
        // Disjoint guards are well outside the generated 100 ms pulse. Save
        // the earlier guard's maximum, so the pretrigger history stays bounded.
        if !checkedPre && elapsed >= 20 {
            checkedPre = true
            preNoise = interval(ts, -190, -150)?.map(\.power).max()
        }
        if edgePeak == nil && elapsed >= 142 {
            guard let points = interval(ts, -96, 141), let before = preNoise,
                  let peak = points.map(\.power).max() else {
                emit(unknown(ts, "insufficient_coverage")); marker = nil; return
            }
            guard peak > max(before * 25, 1e-20) else {
                emit(unknown(ts, "ambiguous_background")); marker = nil; return
            }
            edgePeak = peak
            // The late guard sets the final edge threshold. Precompute only
            // the possible distinct timestamp assessments, then discard the
            // search windows as the ring rolls forward. For a >= threshold,
            // using the next observed power gives the identical set of hits.
            let low = max(before * 9, peak * 0.04), high = peak * 0.36
            let cuts = Set(points.map(\.power).filter { $0 >= low && $0 <= high } + [high]).sorted()
            for cut in cuts {
                let report = shape(ts, points, cut)
                if outcomes.last?.result == report { outcomes.removeLast() }
                outcomes.append((cut, report))
            }
        }
        if elapsed >= 220 {
            defer { marker = nil; outcomes.removeAll(keepingCapacity: true) }
            guard let after = interval(ts, 170, 218)?.map(\.power).max(),
                  let before = preNoise, let peak = edgePeak else {
                emit(unknown(ts, "insufficient_coverage")); return
            }
            let noise = max(before, after)
            guard peak > max(noise * 25, 1e-20) else {
                emit(unknown(ts, "ambiguous_background")); return
            }
            let threshold = max(noise * 9, peak * 0.04)
            guard let outcome = outcomes.first(where: { $0.ceiling >= threshold }) else {
                emit(unknown(ts, "ambiguous_background")); return
            }
            emit(outcome.result)
        }
    }

    func process(_ ptr: UnsafePointer<Float>, frames: Int, base: UInt64) {
        let nsPerFrame = 1e9 / rate
        if let expectedBase, abs(Double(base) - expectedBase) > 2 * nsPerFrame {
            // No projection can straddle a missing callback. The timestamp
            // gap in the history will make an affected pulse unverified.
            projections = [ToneProjection](repeating: ToneProjection(), count: 6)
            untilHop = 0
            nextSlot = 0
        }
        expectedBase = Double(base) + Double(frames) * nsPerFrame
        for i in 0..<frames {
            if untilHop == 0 {
                projections[nextSlot] = ToneProjection(position: 0, start: base + UInt64(Double(i) * nsPerFrame))
                nextSlot = (nextSlot + 1) % projections.count
                untilHop = hop
            }
            untilHop -= 1
            let sample = Double(ptr[i])
            for slot in projections.indices {
                let j = projections[slot].position
                guard j >= 0 else { continue }
                projections[slot].real += sample * realBasis[j]
                projections[slot].imaginary += sample * imagBasis[j]
                if j + 1 == width {
                    let p = projections[slot]
                    let stamp = p.start + UInt64(Double(width) * 0.5 * nsPerFrame)
                    history[cursor] = EnvelopePoint(centre: stamp, power: p.real * p.real + p.imaginary * p.imaginary)
                    cursor = (cursor + 1) % history.count
                    projections[slot].position = -1
                    if let ts = marker { advanceAudit(stamp, marker: ts) }
                } else {
                    projections[slot].position = j + 1
                }
            }
        }
    }
}

// Matched filter for the optional 80 ms sweep in the calibration programme.
// Compare the whole waveform, so a dip at a single frequency need not hide
// the marker. Only one template length of microphone history is retained.
// No samples leave this detector. Peak timing does not certify continuity.
final class SweepMeter {
    private static let n = 3840
    private static let stride = 4
    private let cosine: [Float], sine: [Float]
    private let detected: (UInt64, Double, Double) -> Void
    private var history = [Float](repeating: 0, count: 2 * n)
    private var position = 0, filled = 0
    private var energy = 0.0, end = 0.0, best = 0.0, bestRMS = 0.0
    private var peak: UInt64 = 0, until: UInt64 = 0, ignoreUntil: UInt64 = 0
    private(set) var count = 0

    init(detected: @escaping (UInt64, Double, Double) -> Void) {
        self.detected = detected
        var a = [Float](), b = [Float]()
        for i in 0..<Self.n {
            let t = Double(i) / 48000
            let phase = 2 * Double.pi * (1100 * t + 20000 * t * t)
            let fade = min(1.0, Double(min(i, Self.n-1-i))/240)
            a.append(Float(cos(phase) * fade))
            b.append(Float(sin(phase) * fade))
        }
        cosine = a
        sine = b
    }

    private func flush() {
        guard best > 0 else { return }
        count += 1
        detected(peak, bestRMS, best)
        ignoreUntil = peak + 250_000_000
        best = 0
    }

    func process(_ ptr: UnsafePointer<Float>, frames: Int, base: UInt64) {
        if abs(Double(base) - end) > 500_000 {
            position = 0
            filled = 0
            energy = 0
        }
        end = Double(base) + Double(frames) * 1e9 / 48000
        let n = Self.n
        for i in 0..<frames {
            let v = ptr[i].isFinite ? ptr[i] : 0
            let old = filled < n ? 0 : Double(history[position])
            energy += Double(v) * Double(v) - old * old
            history[position] = v
            history[position+n] = v
            position = (position+1) % n
            filled = min(n, filled+1)
            guard filled == n, position % Self.stride == 0 else { continue }
            // The waveform begins after a 20 ms source/wire timing pilot.
            let ns = Double(base) + Double(i + 1 - n - 960) * 1e9 / 48000
            guard ns > 0 else { continue }
            let start = UInt64(ns)
            if best > 0 && start > until { flush() }
            guard start > ignoreUntil, energy > Double(n) * 1e-8 else { continue }
            var re: Float = 0, im: Float = 0
            history.withUnsafeBufferPointer { ring in
                let samples = ring.baseAddress! + position
                vDSP_dotpr(samples, 1, cosine, 1, &re, vDSP_Length(n))
                vDSP_dotpr(samples, 1, sine, 1, &im, vDSP_Length(n))
            }
            let score = Double(re*re + im*im) * 2 / (Double(n) * energy)
            if score >= 0.022 && score > best {
                if best == 0 { until = start + 75_000_000 }
                best = score
                peak = start
                bestRMS = sqrt(energy / Double(n))
            }
        }
    }

    func finish() { flush() }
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
    private let onsetBed: BedProjection?
    private let pulseBed: BedProjection?
    private let audit: EnvelopeAudit?
    private var lastEvent: UInt64 = 0
    private var pulse: PulseObservation?
    private(set) var count = 0

    init(rate: Double, isolateMarkers: Bool = false, detected: @escaping (UInt64, Double, Double) -> Void,
         measured: @escaping (PulseSummary) -> Void, audited: ((EnvelopeReport) -> Void)? = nil) {
        audit = audited.map { EnvelopeAudit(rate: rate, emit: $0) }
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
        precondition(!isolateMarkers || rate == 48000)
        onsetBed = isolateMarkers ? BedProjection(cosine: cosine, sine: sine) : nil
        pulseBed = isolateMarkers ? BedProjection(cosine: shortCosine, sine: shortSine) : nil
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
                    if let onsetBed { window.music += onsetBed.basis[j] * v }
                }
                onsetBed?.subtract(from: &window)
                let ts = base + UInt64(Double(i) * 1e9 / rate)
                if window.rms > 0.00015 && window.score > 0.27 && (lastEvent == 0 || ts > lastEvent + 250_000_000) {
                    if let previous = pulse { measured(previous.summary()) }
                    lastEvent = ts
                    count += 1
                    detected(ts, window.rms, window.score)
                    audit?.trigger(ts)
                    pulse = PulseObservation(onset: ts, rate: rate, cosine: shortCosine, sine: shortSine, bed: pulseBed)
                }
            }
        }
        audit?.process(ptr, frames: frames, base: base)
        if let active = pulse, active.add(ptr, frames: frames, base: base) {
            measured(active.summary())
            pulse = nil
        }
    }

    func finish() {
        audit?.finish()
        if let active = pulse { measured(active.summary()); pulse = nil }
    }
}

// Optional synthetic music probe. Export only three narrow-band magnitudes
// per 5 ms window. A gap between callbacks invalidates the partial window.
final class MusicBandMeter {
    private let rate: Double
    private let width: Int
    private let cosine: [[Double]]
    private let sine: [[Double]]
    private let emit: (UInt64, [Double]) -> Void
    private var re = [Double](repeating: 0, count: 3)
    private var im = [Double](repeating: 0, count: 3)
    private var position = 0
    private var centre: UInt64 = 0
    private var expected: Double?

    init(rate: Double, emit: @escaping (UInt64, [Double]) -> Void) {
        self.rate = rate
        self.emit = emit
        let n = max(1, Int((rate * 0.005).rounded()))
        width = n
        let omega = [400.0, 800.0, 2400.0].map { 2 * Double.pi * $0 / rate }
        cosine = omega.map { f in (0..<n).map { cos(f * Double($0)) } }
        sine = omega.map { f in (0..<n).map { sin(f * Double($0)) } }
    }

    func process(_ ptr: UnsafePointer<Float>, frames: Int, base: UInt64) {
        let nsPerFrame = 1e9 / rate
        if let expected, abs(Double(base) - expected) > 2 * nsPerFrame { position = 0 }
        expected = Double(base) + Double(frames) * nsPerFrame
        for i in 0..<frames {
            if position == 0 {
                centre = base + UInt64((Double(i) + Double(width) / 2) * nsPerFrame)
                for j in 0..<3 { re[j] = 0; im[j] = 0 }
            }
            let v = Double(ptr[i])
            for j in 0..<3 {
                re[j] += v * cosine[j][position]
                im[j] += v * sine[j][position]
            }
            position += 1
            if position == width {
                emit(centre, (0..<3).map { 2 * hypot(re[$0], im[$0]) / Double(width) })
                position = 0
            }
        }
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

let seconds = CommandLine.arguments.dropFirst().compactMap { Double($0) }.first ?? 16
let engine = AVAudioEngine()
let input = engine.inputNode
let format = input.outputFormat(forBus: 0)
let rate = format.sampleRate
guard rate > 0 else { emit("microphone_unavailable"); exit(3) }
let useSweep = CommandLine.arguments.contains("--sweep")
let isolateMarkers = CommandLine.arguments.contains("--isolate-markers")
guard !useSweep || (rate == 48000 && !isolateMarkers && !CommandLine.arguments.contains("--envelope-audit")) else {
    emit("sweep_requires_48_khz_and_no_tone_audit"); exit(5)
}
guard !isolateMarkers || (rate == 48000 && CommandLine.arguments.contains("--music-probe")) else {
    emit("marker_isolation_requires_48_khz_music_probe"); exit(5)
}
func onset(_ ts: UInt64, _ rms: Double, _ score: Double) {
    emit("{\"event\":\"acoustic_tone\",\"monotonic_ns\":\(ts),\"rms\":\(rms),\"score\":\(score)}")
}
let sweep = useSweep ? SweepMeter(detected: onset) : nil
let meter = ToneMeter(rate: rate, isolateMarkers: isolateMarkers, detected: onset,
                      measured: { emit($0.json) },
                      audited: CommandLine.arguments.contains("--envelope-audit") ? { emit($0.json) } : nil)
// Keep pipe writes off the microphone callback. If the reader stalls, drop
// a feature batch. The Python coverage check will reject the resulting gap.
let musicOutput = DispatchQueue(label: "roomwave.meter.bands")
let outputSlots = DispatchSemaphore(value: 2)
var musicBatch = [(UInt64, [Double])]()
let musicMeter: MusicBandMeter? = CommandLine.arguments.contains("--music-probe") ? MusicBandMeter(rate: rate) { t, v in
    musicBatch.append((t, v))
    guard musicBatch.count == 20 else { return }
    let batch = musicBatch
    musicBatch.removeAll(keepingCapacity: true)
    guard outputSlots.wait(timeout: .now()) == .success else { return }
    musicOutput.async {
        let points = batch.map { t, v in "[\(t),\(v[0]),\(v[1]),\(v[2])]" }
        emit("{\"event\":\"music_bands\",\"points\":[\(points.joined(separator: ","))]}")
        outputSlots.signal()
    }
} : nil
input.installTap(onBus: 0, bufferSize: 1024, format: format) { b, t in
    guard t.isHostTimeValid, let ptr = b.floatChannelData?[0] else { return }
    let base = AudioConvertHostTimeToNanos(t.hostTime)
    if let sweep {
        sweep.process(ptr, frames: Int(b.frameLength), base: base)
    } else {
        meter.process(ptr, frames: Int(b.frameLength), base: base)
    }
    musicMeter?.process(ptr, frames: Int(b.frameLength), base: base)
}
do {
    try engine.start()
    emit("{\"event\":\"microphone_ready\",\"sweep\":\(useSweep),\"isolated_markers\":\(isolateMarkers),\"rate\":\(rate),\"host_ns\":\(AudioConvertHostTimeToNanos(AudioGetCurrentHostTime()))}")
    Thread.sleep(forTimeInterval: min(300, max(1, seconds)))
    input.removeTap(onBus: 0)
    engine.stop()
    sweep?.finish()
    meter.finish()
    emit("{\"event\":\"microphone_done\",\"detections\":\(sweep?.count ?? meter.count)}")
} catch {
    emit("microphone_error: \(error)"); exit(4)
}
#endif
