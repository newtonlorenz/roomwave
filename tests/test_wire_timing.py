"""Instrumented pulse timing and the optional 32-bit test formats."""
import array
import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import acoustic
import wide_wave


class WireTiming(unittest.TestCase):
    def test_partial_match_preserves_each_detection_identity(self):
        onsets = [0, 530, 1740, 2480, 3960]
        heard = [123, 653, 950, 2603, 4083]
        self.assertEqual(acoustic.matched_indices(onsets, heard, 600), [(0, 0), (1, 1), (3, 3), (4, 4)])

    def test_downstream_mean_includes_only_unique_matched_writes(self):
        writes = [1000, 1530, 2740, 3480, 4960]
        heard = [1120, 1660, 2070, 3590, 5075]
        self.assertEqual(acoustic.downstream_timing(writes, heard),
                         {"matched": 4, "mean_ms": 118.8, "delays_ms": [120, 130, 110, 115]})
        self.assertEqual(acoustic.downstream_timing(writes, []),
                         {"matched": 0, "mean_ms": None, "delays_ms": []})

    def test_first_audible_pip_requires_a_unique_acoustic_match_to_first_write(self):
        first = acoustic.startup_landmark
        self.assertEqual(first([2200, 2520], [2330, 2650], 100, [130, 134]), 2230)
        self.assertIsNone(first([2200, 2520], [2650], 100, [130, 134]))
        self.assertIsNone(first([2200], [2320, 2340], 100, [130]))
        self.assertIsNone(first([2200], [2330], 100, []))

    def test_detector_uses_left_channel_at_each_depth(self):
        for name, width, order in (("wav16", 2, "little"), ("aiff16", 2, "big"),
                                   ("wav24", 3, "little"), ("aiff24", 3, "big"), ("wav32", 4, "little")):
            with self.subTest(format=name):
                peak = (1 << (width * 8 - 3)).to_bytes(width, order)
                self.assertTrue(acoustic.wire_tone(peak + bytes(width), name))
                self.assertFalse(acoustic.wire_tone(bytes(width) + peak, name))
        self.assertTrue(acoustic.wire_tone(struct.pack("<ff", .2, 0), "float32"))
        self.assertFalse(acoustic.wire_tone(struct.pack("<ff", 0, .2), "float32"))

    def test_stages_omit_partial_or_impossible_sequences(self):
        t = [i * 800 for i in range(8)]
        w = [v + 15 for v in t]
        self.assertEqual(acoustic.stages(t, w[:-1], [190]*8), {})
        self.assertEqual(acoustic.stages(t, w, [10]*8), {})
        self.assertEqual(acoustic.stages(t, w, [190]*8)["write_to_microphone_ms"], [175]*8)

    @unittest.skipUnless(shutil.which("ffmpeg"), "Independent WAV decoder required")
    def test_decoded_frames_preserve_precision_and_order(self):
        sequence = [-.25, 2**-26, 0, -.5, .25, -2**-25]
        raw = array.array("f", sequence).tobytes()
        for floating in (True, False):
            with self.subTest(floating=floating):
                data = wide_wave.header(3, floating) + wide_wave.encode(raw, floating)
                self.assertEqual(struct.unpack_from("<I", data, 4)[0], len(data)-8)
                out = subprocess.run(["ffmpeg","-v","error","-f","wav","-i","pipe:0","-f","f32le","pipe:1"],
                                     input=data, capture_output=True, check=True).stdout
                self.assertEqual(out, raw)

    def test_float_clamps_invalid_and_preserves_in_range_bits(self):
        raw = array.array("f",[math.nan, math.inf, -math.inf, 2, -2, -.0]).tobytes()
        self.assertEqual(wide_wave.encode(raw, True), struct.pack("<6f",0,1,-1,1,-1,-.0))
        self.assertEqual(struct.unpack("<6i",wide_wave.encode(raw, False)),(0,2147483647,-2147483648,2147483647,-2147483648,0))
