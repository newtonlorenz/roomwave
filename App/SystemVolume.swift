import AudioToolbox
import CoreAudio
import Foundation

struct OutputLevel: Equatable {
    let device: AudioDeviceID
    let percent: Int
    let muted: Bool?

    static func read() -> Self? {
        func readProperty<T>(_ device: AudioObjectID, _ selector: AudioObjectPropertySelector,
                             _ scope: AudioObjectPropertyScope, _ value: inout T) -> Bool {
            var address = AudioObjectPropertyAddress(mSelector: selector, mScope: scope,
                                                     mElement: kAudioObjectPropertyElementMain)
            var size = UInt32(MemoryLayout<T>.size)
            return withUnsafeMutableBytes(of: &value) { bytes in
                AudioObjectGetPropertyData(device, &address, 0, nil, &size, bytes.baseAddress!) == noErr
                    && size == bytes.count
            }
        }

        var device = AudioDeviceID(kAudioObjectUnknown)
        guard readProperty(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultOutputDevice,
                           kAudioObjectPropertyScopeGlobal, &device), device != kAudioObjectUnknown else { return nil }
        let output = kAudioDevicePropertyScopeOutput
        var gain: Float32 = 0
        guard (readProperty(device, kAudioHardwareServiceDeviceProperty_VirtualMainVolume, output, &gain)
               || readProperty(device, kAudioDevicePropertyVolumeScalar, output, &gain)),
              gain.isFinite, (0...1).contains(gain) else { return nil }
        var muted: UInt32 = 0
        let hasMute = readProperty(device, kAudioDevicePropertyMute, output, &muted)
        return Self(device: device, percent: Int((gain * 100).rounded()), muted: hasMute ? muted != 0 : nil)
    }

    func change(from prior: Self?) -> (delta: Int, mute: Bool?)? {
        guard let prior, prior.device == device else { return nil }
        let delta = percent - prior.percent
        let mute = prior.muted == muted || prior.muted == nil ? nil : muted
        return delta == 0 && mute == nil ? nil : (delta, mute)
    }
}
