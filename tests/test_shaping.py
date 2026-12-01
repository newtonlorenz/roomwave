"""Signal-conditioned noise shaping uses one state per channel and no speakers."""

import array
import math
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import shaping as s


class Quantisation(unittest.TestCase):
    def test_exact_zero_tail_and_integer_grid(self):
        shaped = s.Shaper()
        shaped.convert([73, -89] * 475)
        self.assertEqual(shaped.convert([0, 0] * 480), array.array("h", [0, 0]) * 480)
        self.assertEqual(shaped.residual, [0, 0])
        grid = range(-32768, 32768)
        self.assertEqual(shaped.convert([x * 256 for x in grid]), array.array("h", grid))

    def test_block_boundaries_and_discontinuity_reset(self):
        codes = s.source_for(-100)
        one_block = s.Shaper().convert(codes)
        shaped = s.Shaper()
        many_blocks = array.array("h")
        for start in range(0, len(codes), 960):
            many_blocks.extend(shaped.convert(codes[start:start + 960]))
        self.assertEqual(many_blocks, one_block)
        shaped.convert([97, 49])
        shaped.reset()
        self.assertEqual(shaped.residual, [0, 0])
        with self.assertRaises(ValueError):
            shaped.convert([1, 2, 3])

    def test_independent_signal_and_random_state_per_channel(self):
        left_only = s.source_for(-108)
        left_reference = s.Shaper().convert(left_only)
        self.assertFalse(any(left_reference[1::2]))
        other = left_only[:]
        other[1::2] = s.source_for(-90)[::2]
        self.assertEqual(s.Shaper().convert(other)[::2], left_reference[::2])
        right_only = array.array("i", [0]) * len(other)
        right_only[1::2] = other[1::2]
        self.assertEqual(s.Shaper().convert(other)[1::2], s.Shaper().convert(right_only)[1::2])

    def test_saturated_transients_reset_and_match_nearest(self):
        shaped = s.Shaper()
        shaped.convert([41, 15] * 19)
        maximum = s.PCM24_SCALE
        source = [maximum + 530, -maximum - 730, maximum - 1, -maximum + 2,
                  maximum - 187, -maximum + 187, maximum // 2, -maximum // 2]
        result = shaped.convert(source)
        expected = [max(-32768, min(32767, round(x / 256))) for x in source]
        self.assertEqual(result.tolist(), expected)
        self.assertEqual(shaped.residual, [0, 0])

    def test_peak_guard_and_high_frequency_spur(self):
        # A constant fractional DC code stresses repeating high-frequency idle
        # patterns. The peak bound is per sample; separately check this fixture's spectrum.
        shaped = s.Shaper()
        codes = array.array("i", [127, -127]) * s.COUNT
        output = shaped.convert(codes)
        self.assertGreater(shaped.peak_guard_hits, 0)
        self.assertLessEqual(max(abs(y - x / 256) for x, y in zip(codes, output)), 1.5)
        metrics = s.metrics(codes, output, s.fft([127 / 256] * s.COUNT))
        self.assertLess(metrics["largest_16_to_24khz_error_bin_peak_dbfs"], -110)
        rng = random.Random(779)
        stress = [rng.randrange(-8192, 8192) for _ in range(10000)]
        limited = shaped.convert(stress)
        self.assertLessEqual(max(abs(y - x / 256) for x, y in zip(stress, limited)), 1.5)
        self.assertTrue(all(abs(v) <= 256 for v in shaped.residual))

    def test_sub_lsb_sweep_and_wideband_tradeoff(self):
        for level in (-100, -108, -114, -120):
            with self.subTest(level=level):
                trial = s.compare(level)
                shaped = trial["shaped"]
                self.assertIsNone(trial["nearest"]["fundamental_peak_dbfs"])
                self.assertAlmostEqual(shaped["fundamental_peak_dbfs"], level, delta=.5)
                self.assertLess(shaped["error_20hz_to_8khz_dbfs"], trial["tpdf"]["error_20hz_to_8khz_dbfs"])
                self.assertGreater(shaped["total_error_dbfs"], trial["nearest"]["total_error_dbfs"])
                self.assertLessEqual(shaped["peak_sample_error_lsb"], 1.5)

    def test_total_spectral_power_agrees_with_sample_error(self):
        codes = s.source_for(-90)
        output = s.Shaper().convert(codes)
        errors = [(y - x / 256) / 32768 for x, y in zip(codes[::2], output[::2])]
        time_rms = math.sqrt(sum(x * x for x in errors) / len(errors))
        metrics = s.metrics(codes, output, s.fft([x / 256 for x in codes[::2]]))
        self.assertAlmostEqual(20 * math.log10(time_rms), metrics["total_error_dbfs"], places=2)


if __name__ == "__main__":
    unittest.main()
