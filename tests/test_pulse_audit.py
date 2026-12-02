from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import pulse_audit as audit


class PulseAuditTests(unittest.TestCase):
    def test_identical_markers_can_have_different_physical_envelopes(self):
        rows = []
        for case in ("receiver_delay", "off_tone_mask", "missing_front"):
            x = audit.signal(case)
            rows.append((audit.first_crossing(x, audit.RATE), audit.envelope(x, audit.RATE)))
        self.assertEqual(len({t for t, _ in rows}), 1)
        self.assertGreater(rows[0][0], 195)
        delayed, masked, clipped = [e for _, e in rows]
        self.assertEqual(delayed["assessment"], "full_span")
        self.assertAlmostEqual(delayed["edge_start_ms"], 198, delta=3)
        self.assertEqual(masked["assessment"], "full_span")
        self.assertAlmostEqual(masked["edge_start_ms"], 118, delta=3)
        self.assertEqual(clipped["assessment"], "short_span")
        self.assertAlmostEqual(clipped["span_ms"], 20, delta=4)

    def test_interior_and_ambiguous_cases(self):
        for rate in (44100, 48000):
            for phase in (0, 3.1, 7.9):
                with self.subTest(rate=rate, phase=phase):
                    y = audit.signal("interior_gap", phase, rate)
                    result = audit.envelope(y, rate)
                    self.assertEqual(result["assessment"], "interior_gap")
                    self.assertAlmostEqual(result["max_internal_gap_ms"], 30, delta=7)
                    result = audit.envelope(audit.signal("ambiguous_background", phase, rate), rate)
                    self.assertEqual(result["assessment"], "not_separable_from_background")

    def test_chronological_archive_is_conditional(self):
        row = {"expected": 2, "timeline": {"capture_ms": [0, 500], "write_ms": [0.2, 500.1],
                                            "microphone_ms": [117, 699]}}
        result = audit.ordinal_audit(row)
        self.assertEqual(result["pairing"], "ordinal_only")
        self.assertEqual(result["pulses"][1]["write_to_marker_ms"], 198.9)
        row["timeline"]["microphone_ms"].pop()
        with self.assertRaises(ValueError):
            audit.ordinal_audit(row)
