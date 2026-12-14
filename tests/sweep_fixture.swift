import Foundation
func runMeterFixtures() {
    let source = [UInt8](try! Data(contentsOf: URL(fileURLWithPath:CommandLine.arguments[1])))
    let n = Int(CommandLine.arguments[2])!
    func sample(_ i: Int) -> Float {
        let c = Int32(source[i]) | (Int32(source[i+1]) << 8) | (Int32(source[i+2]) << 16)
        return Float((c << 8) >> 8) / 8388608
    }
    let mono = stride(from:0,to:source.count,by:6).map { 0.65 * sample($0) + 0.35 * sample($0+3) }
    let expected = [9000,9530,10740,11480,12960,13870,14510,15690].prefix(n)
    for gain:Float in [0.1, 0.01] {
        var signal = [Float](repeating:0,count:mono.count+8160)
        var rng: UInt32 = 14427
        for i in mono.indices {
            rng = rng &* 1664525 &+ 1013904223
            signal[i+8160] = gain*(mono[i]+(i>=157 ? 0.35*mono[i-157] : 0)) + 0.0007*(Float(rng)/2147483648-1)
        }
        var detections = [Double]()
        let meter = SweepMeter { stamp,_,_ in detections.append(Double(stamp)/1e6-1000) }
        signal.withUnsafeBufferPointer { ptr in
            for i in stride(from:0,to:signal.count,by:1024) {
                let base=1000000000+UInt64(Double(i)*1e9/48000)
                meter.process(ptr.baseAddress!+i, frames:min(1024,signal.count-i), base:base)
            }
        }
        meter.finish()
        print("gain",gain, "detected",detections)
        precondition(detections.count == n)
        for (t,e) in zip(detections,expected) { precondition(abs(t-Double(e)-170) < 1.0) }
    }
}
