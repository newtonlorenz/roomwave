import Foundation
import AVFoundation
import CoreAudio
import Darwin

// Detect a narrow-band calibration tone; never save or transmit microphone PCM.
let request = CommandLine.arguments.contains("--request")
let status = AVCaptureDevice.authorizationStatus(for: .audio)
if status == .notDetermined && request {
    let gate = DispatchSemaphore(value: 0)
    AVCaptureDevice.requestAccess(for: .audio) { granted in
        print("microphone_permission=\(granted)"); fflush(stdout); gate.signal()
    }
    _ = gate.wait(timeout: .now()+12)
}
guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else {
    print("microphone_permission_required"); exit(2)
}
if request { exit(0) }

let seconds = Double(CommandLine.arguments.dropFirst().first ?? "16") ?? 16
let engine = AVAudioEngine()
let input = engine.inputNode
let format = input.outputFormat(forBus: 0)
let rate = format.sampleRate
guard rate > 0 else { print("microphone_unavailable"); exit(3) }
let n = Int(rate*0.010)
let omega = 2*Double.pi*1373/rate
let cs = (0..<n).map { cos(omega*Double($0)) }
let ss = (0..<n).map { sin(omega*Double($0)) }
var lastEvent: UInt64 = 0
var count = 0
input.installTap(onBus: 0, bufferSize: 1024, format: format) { b, t in
    guard t.isHostTimeValid, let ptr = b.floatChannelData?[0] else { return }
    let base = AudioConvertHostTimeToNanos(t.hostTime)
    let frames = Int(b.frameLength)
    guard frames >= n else { return }
    for i in stride(from: 0, through: frames-n, by: n) {
        var energy = 0.0, re = 0.0, im = 0.0
        for j in 0..<n {
            let v = Double(ptr[i+j])
            energy += v*v; re += v*cs[j]; im += v*ss[j]
        }
        let rms = sqrt(energy/Double(n))
        let score = (re*re+im*im)/(Double(n)*energy+1e-14)
        let ts = base+UInt64(Double(i)*1e9/rate)
        if rms > 0.00015 && score > 0.27 && (lastEvent == 0 || ts > lastEvent+250_000_000) {
            lastEvent=ts; count += 1
            print("{\"event\":\"acoustic_tone\",\"monotonic_ns\":\(ts),\"rms\":\(rms),\"score\":\(score)}")
            fflush(stdout)
        }
    }
}
do {
    try engine.start()
    print("{\"event\":\"microphone_ready\",\"rate\":\(rate),\"host_ns\":\(AudioConvertHostTimeToNanos(AudioGetCurrentHostTime()))}"); fflush(stdout)
    Thread.sleep(forTimeInterval: min(60,max(1,seconds)))
    input.removeTap(onBus: 0); engine.stop()
    print("{\"event\":\"microphone_done\",\"detections\":\(count)}")
} catch { print("microphone_error: \(error)"); exit(4) }
