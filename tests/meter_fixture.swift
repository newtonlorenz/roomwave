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
}
