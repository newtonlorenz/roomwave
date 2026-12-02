import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import acoustic


class EnvelopeSummaryTests(unittest.TestCase):
    def test_relative_edges_and_unmatched_totals(self):
        records = [{"event": "acoustic_envelope", "monotonic_ns": 200_000_000,
                    "estimated_onset_ns": 118_000_000, "estimated_end_ns": 218_000_000,
                    "assessment": "full_span", "max_internal_gap_ms": 0, "private": "omit"},
                   {"monotonic_ns": 800_000_000, "assessment": "unverified", "reason": "ambiguous_background"}]
        result = acoustic.envelope_summary([1, 600, 900], [200, 800], [(0, 0), (1, 1)], records, 3)
        self.assertEqual(result["counts"], dict(full_span=1, short_span=0, interior_gap=0, unverified=2))
        self.assertEqual(result["details"][0], dict(capture_index=0, assessment="full_span", edge_delay_ms=117,
                                                    span_ms=100, max_gap_ms=0))
        self.assertEqual(result["details"][1]["reason"], "ambiguous_background")
        self.assertEqual(acoustic.envelope_summary([1], [200], [(0, 0)], records + records, 1)["counts"]["unverified"], 1)
        self.assertEqual(acoustic.envelope_summary([1], [200], [(0, 0)], [], 1)["counts"]["unverified"], 1)
        self.assertEqual(acoustic.envelope_summary([1, 2], [200], [(0, 0)], records, 1)["counts"]["unverified"], 1)

    def test_meter_flag_compatibility_and_cleanup(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled), patch.object(acoustic.subprocess, "Popen") as popen:
                pipe = io.StringIO('{"event":"microphone_ready"}\n{"event":"acoustic_tone","monotonic_ns":1000000}\n'
                                   '{"event":"acoustic_envelope","monotonic_ns":1000000}\n')
                proc = popen.return_value
                proc.stdout = pipe
                proc.poll.return_value = None
                heard, pulses, envelopes = [], [], []
                with self.assertRaisesRegex(RuntimeError, "test failure"):
                    with acoustic.meter_events("meter", 7, enabled, heard, pulses, envelopes):
                        raise RuntimeError("test failure")
                self.assertEqual(popen.call_args.args[0], ["meter", "7"] + (["--envelope-audit"] if enabled else []))
                self.assertEqual(heard, [1.0])
                self.assertEqual(len(envelopes), int(enabled))
                self.assertTrue(pipe.closed)
                proc.terminate.assert_called_once()
                proc.wait.assert_called_once()
