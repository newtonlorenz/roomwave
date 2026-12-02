import Foundation

private enum Fault {
    case none, silence, attenuation, wrongFrequency, missingCallback, prematureEnd
}

private func simulate(rate: Int, phaseMS: Double, fault: Fault,
                      callbackFrames: Int = 1024) -> ([UInt64], [PulseSummary]) {
    var onsets = [UInt64]()
    var summaries = [PulseSummary]()
    let meter = ToneMeter(rate: Double(rate), detected: { ns, _, _ in onsets.append(ns) },
                          measured: { summaries.append($0) })
    let start = 0.1 + phaseMS / 1000
    let base: UInt64 = 10_000_000_000
    let audio = (0..<Int(Double(rate) * 0.4)).map { i -> Float in
        let t = Double(i) / Double(rate)
        let dt = t - start
        guard dt >= 0 && dt < 0.1 else { return 0 }
        let env = min(1.0, dt / 0.005, (0.1 - dt) / 0.005)
        var gain = 0.06
        var freq = 1373.0
        if dt >= 0.036 && dt < 0.067 {
            switch fault {
            case .silence: gain = 0
            case .attenuation: gain *= 0.05
            case .wrongFrequency: freq = 2311
            default: break
            }
        }
        if fault == .prematureEnd && dt > 0.042 { gain = 0 }
        return Float(gain * env * sin(2 * Double.pi * freq * dt))
    }
    audio.withUnsafeBufferPointer { data in
        for i in stride(from: 0, to: audio.count, by: callbackFrames) {
            let time = Double(i) / Double(rate)
            if fault == .missingCallback && time >= start + 0.025 && time < start + 0.051 { continue }
            let ns = base + UInt64(time * 1e9)
            meter.process(data.baseAddress! + i, frames: min(callbackFrames, audio.count - i), base: ns)
        }
    }
    meter.finish()
    return (onsets, summaries)
}

func runMeterFixtures() {
    var count = 0
    for rate in [44100, 48000, 96000] {
        for phase in [0.0, 1.7, 4.9, 8.3, 10.1] {
            for (fault, expected) in [(Fault.none, "continuous"), (.silence, "interrupted"),
                                      (.attenuation, "interrupted"), (.wrongFrequency, "interrupted"),
                                      (.missingCallback, "insufficient_coverage"), (.prematureEnd, "interrupted")] {
                let (onsets, pulses) = simulate(rate: rate, phaseMS: phase, fault: fault)
                precondition(onsets.count == 1 && pulses.count == 1)
                let pulse = pulses[0]
                precondition(pulse.onset == onsets[0])
                precondition(pulse.assessment == expected, "\(rate) @ \(phase): \(fault) → \(pulse.json)")
                if expected == "continuous" {
                    precondition(pulse.covered == 15 && pulse.weak == 0)
                    precondition(pulse.observedToneMS >= 85 && pulse.observedToneMS <= 110)
                }
                if fault == .silence || fault == .attenuation {
                    precondition(pulse.longestWeakMS >= 14)
                }
                var object = try! JSONSerialization.jsonObject(with: Data(pulse.json.utf8)) as! [String: Any]
                precondition(object.removeValue(forKey: "event") as? String == "acoustic_pulse")
                precondition(object["monotonic_ns"] as? UInt64 == onsets[0])
                count += 1
            }
        }
    }
    print("Passed \(count) synthetic pulse trials without microphone access.")
    runEnvelopeFixtures()
}

private enum EnvelopeCase: CaseIterable {
    case clean, delayed, masked, truncated, gap, ambient, coverage
    case coherentDecay, reflectedDecay, longDecay
}

private func auditFixture(_ kind: EnvelopeCase, rate: Int, phaseMS: Double, enabled: Bool)
    -> ([UInt64], [String], [EnvelopeReport]) {
    var markers = [UInt64]()
    var summaries = [String]()
    var audits = [EnvelopeReport]()
    let meter = ToneMeter(rate: Double(rate), detected: { ns, _, _ in markers.append(ns) },
                          measured: { summaries.append($0.json) },
                          audited: enabled ? { audits.append($0) } : nil)
    let start = 0.318 + phaseMS / 1000
    let base: UInt64 = 10_000_000_000
    let data = (0..<Int(Double(rate) * 0.65)).map { i -> Float in
        let t = Double(i) / Double(rate)
        let age = t - start - (kind == .delayed ? 0.080 : 0)
        var env = max(0, min(1, age / 0.005, (0.100 - age) / 0.005))
        if (kind == .truncated && age < 0.080) || (kind == .gap && (0.035..<0.065).contains(age)) { env = 0 }
        let other = kind == .masked && (0..<0.080).contains(age) ? 0.2 : 0.0001
        let calibration = (0.05 * env + (kind == .ambient ? 0.2 : 0.0)) * sin(2 * Double.pi * 1373 * t)
        var reflected = 0.0
        if [.coherentDecay, .reflectedDecay, .longDecay].contains(kind) {
            let delay = kind == .reflectedDecay ? 0.014 : 0.0
            let tau = kind == .longDecay ? 0.110 : (kind == .reflectedDecay ? 0.012 : 0.022)
            let gain = kind == .longDecay ? 0.1 : (kind == .reflectedDecay ? 0.039 : 0.05)
            let a = max(0, age - delay)
            let envelope = (1 - exp(-min(a, 0.100) / tau)) * exp(-max(0, a - 0.100) / tau)
            reflected = gain * envelope * sin(2 * Double.pi * 1373 * (t - delay))
        }
        return Float(calibration + reflected + other * sin(2 * Double.pi * 2347 * t))
    }
    data.withUnsafeBufferPointer { ptr in
        for i in stride(from: 0, to: data.count, by: 1024) {
            let time = Double(i) / Double(rate)
            if kind == .coverage && time >= start + 0.025 && time < start + 0.052 { continue }
            meter.process(ptr.baseAddress! + i, frames: min(1024, data.count - i), base: base + UInt64(time * 1e9))
        }
    }
    meter.finish()
    // Recompute the old +110…123 ms post-guard directly from the synthetic
    // signal, independently of the streaming detector. Quantify whether its
    // 5x amplitude-contrast gate would reject these otherwise clean tones.
    if [.coherentDecay, .reflectedDecay].contains(kind), let marker = markers.first {
        let markerSec = Double(marker - base) / 1e9
        let peak = toneAmplitude(data, rate: rate, time: markerSec + 0.082)
        let oldGuard = stride(from: 110, through: 122, by: 2).map {
            toneAmplitude(data, rate: rate, time: markerSec + Double($0)/1000)
        }.max()!
        let lateGuard = stride(from: 170, through: 218, by: 2).map {
            toneAmplitude(data, rate: rate, time: markerSec + Double($0)/1000)
        }.max()!
        precondition(oldGuard > peak * 0.20 && lateGuard < peak * 0.20)
    }
    return (markers, summaries, audits)
}

private func toneAmplitude(_ data: [Float], rate: Int, time: Double) -> Double {
    let count = Int((Double(rate) * 0.012).rounded())
    let start = Int((time * Double(rate)).rounded()) - count / 2
    var re = 0.0, im = 0.0
    for i in 0..<count {
        let w = 0.5 - 0.5 * cos(2 * Double.pi * Double(i) / Double(count - 1))
        let p = 2 * Double.pi * 1373 * Double(i) / Double(rate)
        let x = w * Double(data[start + i])
        re += x * cos(p)
        im += x * sin(p)
    }
    return hypot(re, im)
}

private func runEnvelopeFixtures() {
    var total = 0
    for rate in [44100, 48000, 96000] {
        for phase in [0.0, 3.1, 7.9] {
            for kind in EnvelopeCase.allCases {
                let (markers, summaries, reports) = auditFixture(kind, rate: rate, phaseMS: phase, enabled: true)
                let (baselineMarkers, baselineSummaries, disabled) = auditFixture(kind, rate: rate, phaseMS: phase, enabled: false)
                precondition(markers == baselineMarkers && summaries == baselineSummaries && disabled.isEmpty)
                precondition(markers == reports.map(\.marker))
                if kind == .ambient {
                    precondition(reports.allSatisfy { $0.assessment == "unverified" && $0.first == nil })
                    total += 1
                    continue
                }
                precondition(kind == .longDecay ? !reports.isEmpty : reports.count == 1, "\(kind) \(reports.count)")
                let r = reports[0]
                let object = try! JSONSerialization.jsonObject(with: Data(r.json.utf8)) as! [String: Any]
                precondition(object["event"] as? String == "acoustic_envelope")
                if kind == .longDecay {
                    precondition(r.assessment == "unverified" &&
                                 ["ambiguous_background", "ambiguous_association"].contains(r.reason), r.json)
                } else if kind == .coverage {
                    precondition(r.assessment == "unverified" && r.reason == "insufficient_coverage")
                    precondition(object["estimated_onset_ns"] is NSNull)
                } else {
                    let firstMS = (Double(r.first!) - 10e9) / 1e6
                    let expectedStart = 318 + phase + ([EnvelopeCase.delayed, .truncated].contains(kind) ? 80 : 0)
                    precondition(abs(firstMS - expectedStart) < 5, "Start: \(r.json)")
                    if [.coherentDecay, .reflectedDecay].contains(kind) {
                        precondition((105...130).contains(r.spanMS!), "Reverberant span: \(r.json)")
                    } else {
                        precondition(abs(r.spanMS! - (kind == .truncated ? 20 : 100)) < 6, "Span: \(r.json)")
                    }
                    let expected = kind == .truncated ? "short_span" : (kind == .gap ? "interior_gap" : "full_span")
                    precondition(r.assessment == expected, "\(kind) → \(r.json)")
                    if kind == .masked {
                        precondition(Double(r.marker - r.first!) / 1e6 > 65)
                    }
                }
                total += 1
            }
        }
    }
    print("Passed \(total) synthetic envelope trials; legacy output identical with audit enabled.")
}
