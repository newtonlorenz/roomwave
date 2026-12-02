import AVFoundation
import CoreAudio
import Foundation

// Feed generated microphone buffers through the production binning and matcher.
@main
struct MusicDelayFixture {
    static func main() throws {
        let folder = URL(fileURLWithPath: CommandLine.arguments[1])
        let input = try Data(contentsOf: folder.appendingPathComponent("reference.json"))
        let points = try JSONDecoder().decode([[Double]].self, from: input)
        let reference = points.map { MusicEnergy(time: $0[0], broad: $0[1], detail: $0[2]) }
        let samples = try Data(contentsOf: folder.appendingPathComponent("microphone.f32"))
        let rate = Double(CommandLine.arguments[2])!
        let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1)!
        let mic = MicrophoneEnvelope(rate: rate)
        let audio = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 743)!
        samples.withUnsafeBytes { bytes in
            let source = bytes.bindMemory(to: Float.self)
            var base = 0
            while base < source.count {
                let size = min(Int(audio.frameCapacity), source.count - base)
                audio.frameLength = AVAudioFrameCount(size)
                audio.floatChannelData![0].update(from: source.baseAddress! + base, count: size)
                let time = UInt64(1_000_000_000 + Double(base) * 1e9 / rate)
                mic.process(audio, at: AVAudioTime(hostTime: AudioConvertNanosToHostTime(time)))
                base += size
            }
        }
        if let result = MusicDelay.estimate(reference: reference, microphone: mic.snapshot()) {
            print("\(result.milliseconds) \(result.windows)")
        } else { print("inconclusive") }
    }
}
