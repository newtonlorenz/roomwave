import io
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if importlib.util.find_spec("numpy"):
    import numpy as np
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
    import signal_probe as probe
else:
    np = None


@unittest.skipIf(np is None, "optional NumPy is needed for signal analysis")
class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.codes, cls.sections = probe.programme()
        cls.reference = cls.codes.astype(float) / probe.SCALE
        cls.ranges = {name: (b, e) for name, b, e in cls.sections}

    def report(self, y, bits=24):
        recorded = np.pad(y, ((731, 800), (0, 0)))
        result = probe.measure(self.reference, self.sections, recorded, bits)
        self.assertEqual(result["start_index"], 731)
        return result["sections"]

    def test_exact_capture_and_packed_boundaries(self):
        edges = np.array([[-8388608, 8388607], [-1, 0]], dtype="i4")
        np.testing.assert_array_equal(probe.unpack(probe.pack24(edges), 24), edges / probe.SCALE)
        report = self.report(self.reference)
        self.assertTrue(all(r["exact_sample_pct"] == 100 for r in report.values()))
        self.assertTrue(all(r["timing"]["samples_offset"] == [0] for r in report.values()))
        self.assertTrue(all(r["timing"]["unmatched"] == 0 for r in report.values()))
        self.assertIsNone(report["left_only"]["opposite_to_driven_db"])

    def test_timing_slip_and_erasure(self):
        y = self.reference.copy()
        b, e = self.ranges["stereo_-36"]
        y[b + 960:e] = y[b + 961:e + 1]
        y[b + 4800:b + 5760] = 0
        row = self.report(y)["stereo_-36"]
        self.assertIn(-1, row["timing"]["samples_offset"])
        self.assertGreaterEqual(row["timing"]["unmatched"], 1)
        self.assertLess(row["exact_sample_pct"], 10)

    def test_channel_leakage_and_low_level_quantisation(self):
        y = self.reference.copy()
        y[:, 1] += .01 * y[:, 0]
        self.assertAlmostEqual(self.report(y)["left_only"]["opposite_to_driven_db"], -40.0, places=1)
        y = np.rint(self.reference * 32768) / 32768
        report = self.report(y, 16)
        self.assertEqual(report["stereo_-102"]["timing"]["status"], "below_two_lsb_peak")
        self.assertLess(report["stereo_-6"]["error_to_signal_db"], -80)
        self.assertEqual(report["stereo_-102"]["error_to_signal_db"], 0)

    def test_fractional_delay_and_wire_keepalive_detection(self):
        # A quarter-sample advance in a periodic band-limited signal.
        t = np.arange(480)
        frequencies = np.array([3, 10, 25, 41, 65]) * 2 * np.pi / 480
        x = np.sum(np.sin(t[:, None] * frequencies), axis=1)
        y = np.sum(np.sin((t[:, None] + .25) * frequencies), axis=1)
        frac, err, power = probe.fractional_metrics(x, y)
        self.assertAlmostEqual(frac, .25, delta=.01)
        self.assertLess(err / power, .001)
        fmt = probe.bridge.wave_format("wav16")
        native = np.full((960, 2), 1 / 8388608)
        native[:480] = .125
        native[480:] = -0.0
        decoded = native.copy()
        decoded[480:] = probe.unpack(fmt.noise[1], 16)
        metrics, summary = probe.wire_errors(native, decoded, [("sample", 0, 960)], 0, fmt)
        self.assertEqual(summary["predicted_keepalives"], 1)
        self.assertEqual(summary["blocks_differing_from_quantiser_or_keepalive"], 0)
        self.assertIsNotNone(metrics["sample"]["native_to_wire_error_rms_dbfs"])
        decoded[-1, 0] += 1 / 32768
        _, summary = probe.wire_errors(native, decoded, [("sample", 0, 960)], 0, fmt)
        self.assertEqual(summary["blocks_differing_from_quantiser_or_keepalive"], 1)

    def test_sender_keeps_sub_lsb_programme_and_signed_zero_idle_distinct(self):
        # Exercise the real capture pump and paced writer. The fake clock skips
        # only waiting; the stream still runs its full normal warmup.
        for bits in (16, 24):
            with self.subTest(bits=bits):
                cap = probe.MirroredCapture()
                try:
                    cap.wave = probe.bridge.wave_format(f"wav{bits}")
                    idle = np.zeros((480, 2), dtype="<f4")
                    idle[:, 1] = -0.0
                    sub_lsb = idle.copy()
                    sub_lsb[7, 0] = 2 ** (-bits - 2)
                    subnormal = idle.copy()
                    subnormal[15, 1] = np.nextafter(np.float32(0), np.float32(-1))
                    cap.append(idle.tobytes() + sub_lsb.tobytes() + subnormal.tobytes())
                finally:
                    cap.close()
                class FastStop:
                    def wait(self, _seconds):
                        return False
                    def is_set(self):
                        return False
                stream = probe.bridge.Stream(cap, None, FastStop(), 350, 8)
                stream.lease.renew()
                cap.wave = probe.dataclasses.replace(cap.wave, blocks=263)
                dst = io.BytesIO()
                with patch.object(probe.bridge, "emit"):
                    stream.pace(dst, 0)
                data = dst.getvalue()
                width = len(cap.wave.silence)
                audio = [data[i * width:(i + 1) * width] for i in (260, 261, 262)]
                self.assertTrue(audio[0] == cap.wave.noise[260 % len(cap.wave.noise)], "signed-zero idle keepalive")
                self.assertTrue(audio[1] == cap.wave.silence, "sub-LSB programme should quantise to zero")
                self.assertTrue(audio[2] == cap.wave.silence, "subnormal programme should quantise to zero")

    def test_missing_or_truncated_marker(self):
        with self.assertRaises(ValueError):
            probe.measure(self.reference, self.sections, self.reference[5000:])
        with self.assertRaises(ValueError):
            probe.measure(self.reference, self.sections, self.reference[:-10])
