"""Numerical regression tests for packed native float32 audio conversion."""

import array
import math
from pathlib import Path
import random
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge


def reference(raw, width):
    scale = 1 << (8 * width - 1)
    def code(x):
        if math.isnan(x):
            return 0
        if x >= 1:
            return scale - 1
        if x <= -1:
            return -scale
        return min(scale - 1, round(x * scale))
    return b"".join(code(x).to_bytes(width, "little", signed=True) for x in memoryview(raw).cast("f"))


class PCMConversion(unittest.TestCase):
    def assert_matches(self, raw):
        for width, convert in [(2, bridge.pcm16), (3, bridge.pcm24)]:
            expected = reference(raw, width)
            self.assertEqual(convert(raw), expected)
            self.assertEqual(convert(bytearray(raw)), expected)

    def test_float32_bit_patterns_including_nonfinite_subnormals_and_signed_zero(self):
        random_bits = random.Random(48000)
        patterns = [0, 0x80000000, 1, 0x80000001, 0x007fffff, 0x00800000, 0x7f7fffff,
                    0xff7fffff, 0x7f800000, 0xff800000, 0x7fc00000, 0xffc00001,
                    0x7f800001, 0xff800001]
        patterns.extend(random_bits.getrandbits(32) for _ in range(25000))
        self.assert_matches(array.array("I", patterns).tobytes())

    def test_ties_and_adjoining_float32_values_at_both_depths(self):
        patterns = []
        rng = random.Random(960)
        for width in (2, 3):
            scale = 1 << (width * 8 - 1)
            codes = [-scale, -scale + 1, -3, -2, -1, 0, 1, 2, 3, scale - 2, scale - 1]
            codes.extend(rng.randrange(-scale, scale) for _ in range(3000))
            for n in codes:
                tie = (n + .5) / scale
                bits = struct.unpack("<I", struct.pack("<f", tie))[0]
                patterns.extend([bits - 1, bits, bits + 1])
        self.assert_matches(array.array("I", patterns).tobytes())

    def test_native_float_arrays_and_iterables_retain_their_input_semantics(self):
        values = [-1.0, -.5, 0.0, .5, 1.0]
        native = array.array("f", values)
        for width, convert in [(2, bridge.pcm16), (3, bridge.pcm24)]:
            expected = reference(native.tobytes(), width)
            self.assertEqual(convert(native), expected)
            self.assertEqual(convert(values), expected)

    def test_zero_quiet_and_empty_input(self):
        for size in (0, 480, 960):
            self.assert_matches(bytes(size * 4))
        for bits in (16, 24):
            fmt = bridge.wave_format(f"wav{bits}")
            self.assertIs(fmt.capture_block(bytes(bridge.CAPTURE_BYTES)), fmt.silence)
            quiet = struct.pack("<f", 2 ** -30) * (bridge.FRAMES * 2)
            result = fmt.capture_block(quiet)
            self.assertEqual(result, fmt.silence)
            self.assertIsNot(result, fmt.silence)


if __name__ == "__main__":
    unittest.main()
