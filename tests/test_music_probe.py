"""Feed actual synthetic PCM into the Swift meter without opening any audio device."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments"))
import acoustic
import music_probe

FIXTURE = """
import Foundation

func runMeterFixtures() {
    let path = CommandLine.arguments[1]
    let mode = CommandLine.arguments[2]
    let bytes = [UInt8](try! Data(contentsOf: URL(fileURLWithPath: path)))
    var input = [Float]()
    for i in stride(from: 0, to: bytes.count, by: 6) {
        func sample(_ p: Int) -> Float {
            let code = Int32(bytes[p]) | (Int32(bytes[p+1]) << 8) | (Int32(bytes[p+2]) << 16)
            return Float((code << 8) >> 8) / 8388608
        }
        input.append(0.65 * sample(i) + 0.35 * sample(i+3))
    }
    let delay = 8160 // fixed 170 ms capture-to-meter offset
    let echo = 157
    var mono = [Float](repeating: 0, count: input.count + delay)
    for i in input.indices {
        if mode == "dip" && (487200..<488640).contains(i) { input[i] = 0 } // 30 ms between pips
        let reflected: Float = i >= echo ? 0.18 * input[i-echo] : 0
        mono[delay+i] = 0.18 * (input[i] + reflected)
    }
    let tones = ToneMeter(rate: 48000, isolateMarkers: mode == "isolated", detected: { t, _, _ in print("pip \\(t)") }, measured: { print("pulse \\($0.assessment)") })
    let music = MusicBandMeter(rate: 48000) { t, levels in
        print("band \\(t) \\(levels[0]) \\(levels[1]) \\(levels[2])")
    }
    mono.withUnsafeBufferPointer { ptr in
        for pos in stride(from: 0, to: mono.count, by: 1024) {
            if mode == "missing" && pos == 492544 { continue }
            let t = 1_000_000_000 + UInt64(Double(pos) * 1e9 / 48000)
            let n = min(1024, mono.count - pos)
            tones.process(ptr.baseAddress! + pos, frames: n, base: t)
            music.process(ptr.baseAddress! + pos, frames: n, base: t)
        }
    }
}
"""


class MusicProbeTests(unittest.TestCase):
    def test_stronger_music_preserves_quiet_lead_in_and_marker_amplitude(self):
        frames = music_probe.SILENT_FRAMES + 480
        standard = music_probe.make_music(frames)
        stronger = music_probe.make_music(frames, stronger=True)
        start = music_probe.SILENT_FRAMES * 6
        self.assertEqual(stronger[:start], bytes(start))
        self.assertEqual(standard, music_probe.make_music(frames))
        for i in range(start, len(stronger), 3):
            old = int.from_bytes(standard[i:i+3], "little", signed=True)
            new = int.from_bytes(stronger[i:i+3], "little", signed=True)
            self.assertLessEqual(abs(new - old * music_probe.STRONG_MUSIC_GAIN), 2)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "probe.wav"
            acoustic.make_signal(path, [9], music=True, stronger_music=True)
            with wave.open(str(path), "rb") as wav:
                wav.setpos(9 * music_probe.RATE)
                mixed = wav.readframes(480)
            bed = music_probe.make_music(9 * music_probe.RATE + 480, stronger=True)[-len(mixed):]
            for i in range(0, len(mixed), 6):
                marker = int.from_bytes(mixed[i:i+3], "little", signed=True) - int.from_bytes(bed[i:i+3], "little", signed=True)
                self.assertLessEqual(abs(marker), 8500 * 256)
            for data, expected in ((bed, False), (mixed, True)):
                samples = [int.from_bytes(data[i:i+3], "little", signed=True) / music_probe.SCALE
                           for i in range(0, len(data), 6)]
                self.assertEqual(music_probe.contains_pip(samples), expected)

    def test_alignment_and_weak_or_flat_ambient_are_unverified(self):
        onsets = acoustic.ONSETS
        heard = [1000*t + 170 for t in onsets]
        self.assertEqual(music_probe.assess([], onsets, heard[:-1])["reason"], "incomplete_marker_alignment")
        flat = [(t, (.05, .01, .02)) for t in range(int(heard[0]), int(heard[-1])+1, 5)]
        self.assertEqual(music_probe.assess(flat, onsets, heard)["reason"], "music_pattern_not_resolved")
        quiet = [(t, [b*1e-5 for b in music_probe.levels_at(t-170-5000)]) for t,_ in flat]
        self.assertEqual(music_probe.assess(quiet, onsets, heard)["reason"], "music_below_meter_floor")

    def test_isolation_requires_meter_confirmation(self):
        for rate, supported in [(44100, True), (48000, False), (48000, True)]:
            with patch.object(acoustic.subprocess, "Popen") as popen:
                hello = dict(event="microphone_ready", rate=rate, isolated_markers=supported)
                popen.return_value.stdout = io.StringIO(json.dumps(hello) + "\n")
                ctx = acoustic.meter_events("meter", 7, False, [], [], [], [], isolate_markers=True)
                if supported and rate == 48000:
                    with ctx:
                        pass
                else:
                    with self.assertRaises(RuntimeError), ctx:
                        self.fail("Incompatible meter accepted")
                self.assertIn("--isolate-markers", popen.call_args.args[0])

    def test_feature_batch_protocol_and_acoustic_quality_gate(self):
        points = [[1_005_000_000, .1, .2, .3], [0, "bad", .2, .3]]
        output = [dict(event="microphone_ready"), dict(event="music_bands", points=None),
                  dict(event="music_bands", points=points)]
        windows = []
        with patch.object(acoustic.subprocess, "Popen") as popen:
            popen.return_value.stdout = io.StringIO("\n".join(map(json.dumps, output)))
            with acoustic.meter_events("meter", 7, False, [], [], [], windows):
                pass
            self.assertIn("--music-probe", popen.call_args.args[0])
        self.assertEqual(windows, [(1005.0, [.1, .2, .3])])
        row = dict(expected=8, captured=8, heard=8, delays_ms=[170]*8, complete=True,
                   pulse_quality=dict(continuous=8, interrupted=0, unverified=0))
        for assessment in ("no_deep_dips_detected", "deep_dips_detected", "unverified"):
            row["music_probe"] = dict(assessment=assessment)
            self.assertEqual(acoustic.single_run_evidence(row)["passed"], assessment == "no_deep_dips_detected")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "macOS Swift compiler required")
    def test_clean_dip_and_missing_callback_through_actual_meter(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            wav = folder / "signal.wav"
            acoustic.make_signal(wav, acoustic.ONSETS, music=True)
            with wave.open(str(wav)) as reader:
                self.assertEqual(reader.getparams()[:3], (2, 3, 48000))
                data = reader.readframes(reader.getnframes())
            # Test the source/wire marker gate across the same samples as the Swift mic detector.
            for width in (240,480):
                markers = []
                for frame in range(0, len(data)//6 - width, width):
                    if markers and frame - markers[-1] < 12000:
                        continue
                    packed = memoryview(data)[frame*6:(frame+width)*6]
                    samples = [int.from_bytes(packed[i:i+3], "little", signed=True) / (1<<23)
                               for i in range(0, len(packed), 6)]
                    if music_probe.contains_pip(samples):
                        markers.append(frame)
                self.assertEqual(len(markers), len(acoustic.ONSETS))
                self.assertTrue(all(abs(f/48000-t) <= .011 for f,t in zip(markers, acoustic.ONSETS)))
            fixture = folder / "fixture.swift"
            fixture.write_text(FIXTURE)
            main = folder / "main.swift"
            shutil.copyfile(ROOT / "experiments/meter.swift", main)
            binary = folder / "meter-check"
            subprocess.run(["swiftc", "-O", "-D", "METER_FIXTURES", main, fixture, "-o", binary], check=True)
            pcm = folder / "signal.pcm"
            pcm.write_bytes(data)
            for mode in ("clean", "dip", "missing"):
                output = subprocess.check_output([binary, pcm, mode], text=True)
                lines = [line.split() for line in output.splitlines()]
                heard = [int(t)/1e6 for kind,t,*_ in lines if kind == "pip"]
                bands = [(int(t)/1e6, list(map(float,v))) for kind,t,*v in lines if kind == "band"]
                self.assertEqual(len(heard), len(acoustic.ONSETS))
                self.assertEqual([row[1] for row in lines if row[0] == "pulse"],
                                 ["continuous"] * len(acoustic.ONSETS))
                delays = [t-1000-1000*s for t,s in zip(heard,acoustic.ONSETS)]
                self.assertTrue(all(abs(d-170) < 15 for d in delays), delays)
                result = music_probe.assess(bands, acoustic.ONSETS, heard)
                if mode == "missing":
                    self.assertEqual(result["reason"], "insufficient_microphone_coverage")
                else:
                    self.assertGreater(result["observed_ms"], 5000)
                    self.assertEqual(result["deep_dips"], int(mode == "dip"))
                    if mode == "dip":
                        self.assertTrue(20 <= result["longest_dip_ms"] <= 30)
                    self.assertGreater(result["min_band_correlation"], .95)
                print(json.dumps(dict(fixture=mode, **result)))

            # The louder backing track can mask a weaker marker. Exercise the
            # actual 24-bit samples, reflection, 1024-frame callbacks and meter.
            acoustic.make_signal(wav, acoustic.ONSETS, music=True, stronger_music=True)
            with wave.open(str(wav)) as reader:
                frames = reader.getnframes()
                source = reader.readframes(frames)
            bed = music_probe.make_music(frames, stronger=True)
            pcm.write_bytes(bed)
            def isolated():
                lines = subprocess.check_output([binary, pcm, "isolated"], text=True).splitlines()
                return ([float(line.split()[1])/1e6 for line in lines if line.startswith("pip ")],
                        [line.split()[1] for line in lines if line.startswith("pulse ")])
            self.assertEqual(isolated(), ([], []))
            data = bytearray(bed)
            for onset in acoustic.ONSETS:
                start = round(onset * 48000) * 6
                for pos in range(start, start + 4800 * 6, 3):
                    dry = int.from_bytes(bed[pos:pos+3], "little", signed=True)
                    tone = int.from_bytes(source[pos:pos+3], "little", signed=True) - dry
                    code = dry + round(tone * 10**(-9/20))
                    data[pos:pos+3] = code.to_bytes(3, "little", signed=True)
            pcm.write_bytes(data)
            heard, quality = isolated()
            self.assertEqual(quality, ["continuous"] * 8)
            self.assertEqual(len(heard), 8)
            self.assertTrue(all(abs(t - 1170 - 1000*s) < 15 for t, s in zip(heard, acoustic.ONSETS)))
            for onset in acoustic.ONSETS:
                start = (round(onset * 48000) + 1920) * 6
                data[start:start + 720 * 6] = bytes(720 * 6)
            pcm.write_bytes(data)
            self.assertEqual(isolated()[1], ["interrupted"] * 8)
