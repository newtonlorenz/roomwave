"""Offline level, stereo, marker and narrow-band detector checks for the soak source."""

import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments"))
import programme_bed as bed


def decode(data, channel):
    return [int.from_bytes(data[i:i + 3], "little", signed=True)
            for i in range(channel * 3, len(data), 6)]


class ProgrammeBed(unittest.TestCase):
    def test_lead_levels_and_repeat(self):
        rate = bed.RATE
        data = bed.make_bed(8 * rate + 99)
        start = 6 * rate * 6
        cycle = data[start:start + rate * 6]
        self.assertEqual(data[:bed.SILENT_FRAMES * 6], bytes(bed.SILENT_FRAMES * 6))
        self.assertEqual(bed.make_bed(500), bytes(500 * 6))
        self.assertEqual(cycle, data[start + rate * 6:start + 2 * rate * 6])
        self.assertEqual(data[-99 * 6:], cycle[:99 * 6])
        self.assertEqual(data, bed.make_bed(8 * rate + 99))
        left, right = [decode(cycle, c) for c in (0, 1)]
        for ch in (left, right):
            peak = max(map(abs, ch))
            self.assertEqual(peak, bed.PEAK_CODE)
            self.assertLessEqual(peak / bed.SCALE, 10 ** (-51 / 20))
            self.assertLess(peak / bed.SCALE, .003)
            self.assertLessEqual(peak >> 8, 98)
            self.assertEqual(len({code & 255 for code in ch}), 256)
            self.assertTrue(all(any(ch[i:i + 240]) for i in range(0, rate, 240)))
        energy = math.prod(sum(x * x for x in ch) for ch in (left, right))
        corr = sum(l * r for l, r in zip(left, right)) / math.sqrt(energy)
        self.assertLess(abs(corr), .01)

    def test_additive_markers_and_headroom(self):
        rate = bed.RATE
        start = 6 * rate
        length = 4800
        data = bed.make_bed(7 * rate)
        original = data.copy()
        bed.add_pulse(data, start, length)
        self.assertEqual(data[:start * 6], original[:start * 6])
        self.assertEqual(data[(start + length) * 6:], original[(start + length) * 6:])
        for channel in (0, 1):
            before = decode(original[start * 6:(start + length) * 6], channel)
            after = decode(data[start * 6:(start + length) * 6], channel)
            for i, (src, mixed) in enumerate(zip(before, after)):
                envelope = min(1, i / 240, (length - 1 - i) / 240)
                marker = round(8500 * 256 * envelope * math.sin(2 * math.pi * 1373 * i / rate))
                self.assertEqual(mixed - marker, src)
            self.assertLess(max(map(abs, after)) / bed.SCALE, .263)
        with self.assertRaises(ValueError):
            bed.add_pulse(data, -1, length)
        with self.assertRaises(ValueError):
            bed.add_pulse(data, len(data) // 6, 1)

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "macOS Swift compiler required")
    def test_real_meter_synthetic_only(self):
        # The real detector is compiled with the microphone entry point excluded.
        # Test all channels and their mono fold, several callback alignments, and
        # a known pulse added under the same conditions as the eventual trial.
        harness = r"""
import Foundation

func runMeterFixtures() {
    let path = CommandLine.arguments[1]
    let packed = [UInt8](try! Data(contentsOf: URL(fileURLWithPath: path)))
    let frames = packed.count / 6
    var channels = Array(repeating: [Float](), count: 3)
    for n in 0..<frames {
        for c in 0..<2 {
            let at = n * 6 + c * 3
            let raw = Int32(packed[at]) | (Int32(packed[at + 1]) << 8) | (Int32(packed[at + 2]) << 16)
            channels[c].append(Float((raw << 8) >> 8) / 8388608)
        }
        channels[2].append((channels[0][n] + channels[1][n]) * 0.5)
    }
    for samples in channels {
        for phase in [0, 29, 170, 345] {
            var onsets = [UInt64]()
            var assessments = [String]()
            let meter = ToneMeter(rate: 48000, detected: { t, _, _ in onsets.append(t) },
                                  measured: { p in assessments.append(p.assessment) })
            samples.withUnsafeBufferPointer { ptr in
                for pos in stride(from: phase, to: frames, by: 1024) {
                    let ts = 1_000_000_000 + UInt64(Double(pos) * 1e9 / 48000)
                    meter.process(ptr.baseAddress! + pos, frames: min(1024, frames - pos), base: ts)
                }
            }
            meter.finish()
            precondition(onsets.count == 1 && assessments == ["continuous"])
            precondition((8_190_000_000...8_220_000_000).contains(onsets[0]))
        }
    }
    print("12 detector runs: only the added marker detected")
}
"""
        data = bed.make_bed(8 * bed.RATE)
        bed.add_pulse(data, round(7.2 * bed.RATE), 4800)
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            datafile = folder / "signal.pcm"
            datafile.write_bytes(data)
            main = folder / "main.swift"
            shutil.copyfile(ROOT / "experiments/meter.swift", main)
            fixture = folder / "bed_fixture.swift"
            fixture.write_text(harness)
            binary = folder / "check"
            subprocess.run(["swiftc", "-O", "-D", "METER_FIXTURES", str(main), str(fixture), "-o", str(binary)], check=True)
            checked = subprocess.run([binary, datafile], check=True, capture_output=True, text=True)
            self.assertIn("only the added marker detected", checked.stdout)


if __name__ == "__main__":
    unittest.main()
