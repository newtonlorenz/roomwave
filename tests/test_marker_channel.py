import array
from pathlib import Path
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import acoustic
import programme_bed as bed


class MarkerChannelTests(unittest.TestCase):
    def test_pulse_channels_leave_bed_bytes_intact(self):
        start = 6 * bed.RATE
        original = bed.make_bed(start + 4800)
        stereo = original.copy()
        bed.add_pulse(stereo, start, 4800)
        for side, index in (("left", 0), ("right", 1)):
            data = original.copy()
            bed.add_pulse(data, start, 4800, side)
            self.assertEqual(data[:start * 6], original[:start * 6])
            for byte in range(3):
                selected = slice(start*6 + index*3 + byte, None, 6)
                other = slice(start*6 + (1-index)*3 + byte, None, 6)
                self.assertEqual(data[selected], stereo[selected])
                self.assertEqual(data[other], original[other])
            self.assertTrue(acoustic.wire_tone(data[start*6:], "wav24", side))
            self.assertFalse(acoustic.wire_tone(data[start*6:], "wav24", "left" if index else "right"))

    def test_right_detection_for_raw_and_wire(self):
        for name, width, endian in (("wav16", 2, "little"), ("wav24", 3, "little"), ("wav32", 4, "little"),
                                    ("aiff16", 2, "big"), ("aiff24", 3, "big")):
            data = bytes(width) + (100 << 8*(width-2)).to_bytes(width, endian)
            self.assertTrue(acoustic.wire_tone(data, name, "right"))
            self.assertFalse(acoustic.wire_tone(data, name))
        raw = array.array("f", [0.0, 0.1] * 240).tobytes()
        self.assertGreater(max(acoustic.capture_marker_samples(raw, "right")), .003)
        for side in ("both", "left"):
            self.assertFalse(acoustic.wire_tone(raw, "float32", side))
            self.assertEqual(max(acoustic.capture_marker_samples(raw, side)), 0)
        self.assertTrue(acoustic.wire_tone(raw, "float32", "right"))

    def test_right_startup_pips_and_programme(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "probe.wav"
            acoustic.make_signal(path, [9], startup_probe=True, programme=False, marker_channel="right")
            with wave.open(str(path)) as player:
                for start in [2, 9]:
                    player.setpos(start * bed.RATE)
                    data = player.readframes(3840)
                    self.assertTrue(acoustic.wire_tone(data, "wav24", "right"))
                    self.assertFalse(acoustic.wire_tone(data, "wav24", "left"))
